import os
import gzip
import json
import math
import time
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timedelta, timezone
from flask import Flask, request, jsonify

try:
    from smart_layers import get_fundamental_health, get_news_and_earnings
except Exception:
    def get_fundamental_health(symbol, exchange="NSE"):
        return {"status": "WAIT", "label": "MANUAL", "detail": "Module not loaded", "score": 0}
    def get_news_and_earnings(symbol, exchange="NSE"):
        return {"status": "WAIT", "label": "MANUAL", "detail": "Module not loaded", "headlines": []}

app = Flask(__name__)


@app.after_request
def add_cors_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type,Authorization"
    response.headers["Access-Control-Allow-Methods"] = "GET,POST,OPTIONS"
    return response


UPSTOX_TOKEN = os.environ.get("UPSTOX_ACCESS_TOKEN", "").strip()
IST = timezone(timedelta(hours=5, minutes=30))

MASTER_CACHE = {
    "loaded_at": 0,
    "eq_list": [],
    "index_list": [],
    "fo_list": [],
    "by_key": {},
    "by_symbol": {},
    "fo_by_underlying": {}
}

INDEX_KEY_MAP = {
    "NIFTY": "NSE_INDEX|Nifty 50",
    "NIFTY 50": "NSE_INDEX|Nifty 50",
    "NIFTY50": "NSE_INDEX|Nifty 50",
    "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "BANK NIFTY": "NSE_INDEX|Nifty Bank",
    "NIFTY BANK": "NSE_INDEX|Nifty Bank",
    "FINNIFTY": "NSE_INDEX|Nifty Fin Service",
    "FIN NIFTY": "NSE_INDEX|Nifty Fin Service",
    "MIDCPNIFTY": "NSE_INDEX|NIFTY MID SELECT",
    "MIDCAP NIFTY": "NSE_INDEX|NIFTY MID SELECT",
    "SENSEX": "BSE_INDEX|SENSEX",
    "BANKEX": "BSE_INDEX|BANKEX",
    "INDIA VIX": "NSE_INDEX|India VIX"
}

UNDERLYING_ALIAS = {
    "NIFTY 50": "NIFTY",
    "NIFTY50": "NIFTY",
    "NIFTY BANK": "BANKNIFTY",
    "BANK NIFTY": "BANKNIFTY",
    "NIFTY FIN SERVICE": "FINNIFTY",
    "FIN NIFTY": "FINNIFTY",
    "NIFTY MID SELECT": "MIDCPNIFTY",
    "MIDCAP NIFTY": "MIDCPNIFTY"
}


def upstox_get(url):
    token = os.environ.get("UPSTOX_ACCESS_TOKEN", UPSTOX_TOKEN).strip()
    headers = {
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0"
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=12) as resp:
        return json.loads(resp.read().decode("utf-8"))


def format_expiry_ms(exp_val):
    if not exp_val:
        return ""
    try:
        if isinstance(exp_val, (int, float)):
            ts = exp_val / 1000.0 if exp_val > 1e11 else float(exp_val)
            return datetime.fromtimestamp(ts, tz=IST).strftime("%Y-%m-%d")
        return str(exp_val)[:10]
    except Exception:
        return str(exp_val)


def load_upstox_instruments(force=False):
    now = time.time()
    if not force and MASTER_CACHE["loaded_at"] > 0 and (now - MASTER_CACHE["loaded_at"]) < 21600:
        return

    urls = [
        "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz",
        "https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz"
    ]

    eq_list = []
    index_list = []
    fo_list = []
    by_key = {}
    by_symbol = {}
    fo_by_underlying = {}

    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                raw_gz = resp.read()
            items = json.loads(gzip.decompress(raw_gz).decode("utf-8"))
        except Exception:
            continue

        for it in items:
            seg = it.get("segment", "")
            ikey = it.get("instrument_key", "")
            tsym = str(it.get("trading_symbol", "")).upper().strip()
            name = str(it.get("name", tsym)).strip()
            itype = str(it.get("instrument_type", "")).upper().strip()
            lot = int(it.get("lot_size") or 1)
            strike = float(it.get("strike_price") or 0)
            exp_str = format_expiry_ms(it.get("expiry"))
            und_sym = str(it.get("underlying_symbol") or it.get("asset_symbol") or "").upper().strip()
            und_key = str(it.get("underlying_key") or it.get("asset_key") or "").strip()

            if not ikey or not tsym:
                continue

            rec = {
                "instrument_key": ikey,
                "symbol": tsym,
                "name": name,
                "exchange": "BSE" if seg.startswith("BSE") else "NSE",
                "segment": seg,
                "instrument_type": itype,
                "lot_size": lot,
                "strike_price": strike,
                "expiry": exp_str,
                "underlying_symbol": und_sym,
                "underlying_key": und_key
            }

            by_key[ikey] = rec

            if seg in ("NSE_EQ", "BSE_EQ") and itype == "EQ":
                eq_list.append(rec)
                if tsym not in by_symbol or seg == "NSE_EQ":
                    by_symbol[tsym] = rec

            elif seg in ("NSE_INDEX", "BSE_INDEX"):
                index_list.append(rec)
                by_symbol[tsym] = rec
                by_symbol[name.upper()] = rec

            elif seg in ("NSE_FO", "BSE_FO") and itype in ("CE", "PE", "FUT"):
                fo_list.append(rec)
                by_symbol[tsym] = rec
                if und_sym:
                    fo_by_underlying.setdefault(und_sym, []).append(rec)

    if eq_list or fo_list:
        MASTER_CACHE["loaded_at"] = now
        MASTER_CACHE["eq_list"] = eq_list
        MASTER_CACHE["index_list"] = index_list
        MASTER_CACHE["fo_list"] = fo_list
        MASTER_CACHE["by_key"] = by_key
        MASTER_CACHE["by_symbol"] = by_symbol
        MASTER_CACHE["fo_by_underlying"] = fo_by_underlying


def resolve_instrument(symbol_or_key):
    load_upstox_instruments()
    raw = str(symbol_or_key or "").strip()
    upper = raw.upper()

    if "|" in raw:
        if raw in MASTER_CACHE["by_key"]:
            return MASTER_CACHE["by_key"][raw]
        parts = raw.split("|", 1)
        return {
            "instrument_key": raw,
            "symbol": parts[1].upper(),
            "name": parts[1],
            "exchange": "BSE" if parts[0].startswith("BSE") else "NSE",
            "segment": parts[0],
            "instrument_type": "FO" if "_FO" in parts[0] else ("INDEX" if "_INDEX" in parts[0] else "EQ"),
            "lot_size": 1,
            "strike_price": 0,
            "expiry": "",
            "underlying_symbol": parts[1].upper(),
            "underlying_key": raw
        }

    if upper in INDEX_KEY_MAP:
        ikey = INDEX_KEY_MAP[upper]
        if ikey in MASTER_CACHE["by_key"]:
            return MASTER_CACHE["by_key"][ikey]
        return {
            "instrument_key": ikey,
            "symbol": upper,
            "name": upper,
            "exchange": "BSE" if ikey.startswith("BSE") else "NSE",
            "segment": ikey.split("|")[0],
            "instrument_type": "INDEX",
            "lot_size": 1,
            "strike_price": 0,
            "expiry": "",
            "underlying_symbol": UNDERLYING_ALIAS.get(upper, upper),
            "underlying_key": ikey
        }

    if upper in MASTER_CACHE["by_symbol"]:
        return MASTER_CACHE["by_symbol"][upper]

    for rec in MASTER_CACHE["eq_list"]:
        if rec["symbol"] == upper:
            return rec
    for rec in MASTER_CACHE["fo_list"]:
        if rec["symbol"] == upper:
            return rec

    return None


def fetch_upstox_candles(instrument_key, tf):
    encoded_key = urllib.parse.quote(instrument_key, safe="")
    today = datetime.now(IST).date()
    to_date = today.strftime("%Y-%m-%d")

    if tf == "1D":
        candidate_urls = [
            f"https://api.upstox.com/v2/historical-candle/intraday/{encoded_key}/1minute",
            f"https://api.upstox.com/v2/historical-candle/{encoded_key}/15minute/{to_date}/{(today - timedelta(days=10)).strftime('%Y-%m-%d')}",
            f"https://api.upstox.com/v2/historical-candle/{encoded_key}/30minute/{to_date}/{(today - timedelta(days=15)).strftime('%Y-%m-%d')}",
            f"https://api.upstox.com/v2/historical-candle/{encoded_key}/day/{to_date}/{(today - timedelta(days=30)).strftime('%Y-%m-%d')}"
        ]
    elif tf == "5D":
        from_date = (today - timedelta(days=10)).strftime("%Y-%m-%d")
        candidate_urls = [
            f"https://api.upstox.com/v2/historical-candle/{encoded_key}/15minute/{to_date}/{from_date}",
            f"https://api.upstox.com/v2/historical-candle/{encoded_key}/day/{to_date}/{(today - timedelta(days=30)).strftime('%Y-%m-%d')}"
        ]
    elif tf == "1M":
        from_date = (today - timedelta(days=32)).strftime("%Y-%m-%d")
        candidate_urls = [
            f"https://api.upstox.com/v2/historical-candle/{encoded_key}/day/{to_date}/{from_date}"
        ]
    else:
        from_date = (today - timedelta(days=95)).strftime("%Y-%m-%d")
        candidate_urls = [
            f"https://api.upstox.com/v2/historical-candle/{encoded_key}/day/{to_date}/{from_date}"
        ]

    candles = []
    for url in candidate_urls:
        try:
            res = upstox_get(url)
            raw_candles = res.get("data", {}).get("candles", [])
            if raw_candles:
                for c in reversed(raw_candles):
                    dt = datetime.fromisoformat(c[0])
                    ts = int(dt.timestamp())
                    candles.append({
                        "time": ts,
                        "open": float(c[1]),
                        "high": float(c[2]),
                        "low": float(c[3]),
                        "close": float(c[4]),
                        "volume": int(c[5] or 0)
                    })
                if candles:
                    break
        except Exception:
            continue
    return candles


def fetch_upstox_daily_2d(instrument_key):
    encoded_key = urllib.parse.quote(instrument_key, safe="")
    today = datetime.now(IST).date()
    to_date = today.strftime("%Y-%m-%d")
    from_date = (today - timedelta(days=10)).strftime("%Y-%m-%d")
    url = f"https://api.upstox.com/v2/historical-candle/{encoded_key}/day/{to_date}/{from_date}"
    try:
        res = upstox_get(url)
        raw = res.get("data", {}).get("candles", [])
        if len(raw) >= 2:
            h2 = max(float(raw[0][2]), float(raw[1][2]))
            l2 = min(float(raw[0][3]), float(raw[1][3]))
            prev_c = float(raw[1][4])
            return h2, l2, prev_c
        elif len(raw) == 1:
            return float(raw[0][2]), float(raw[0][3]), float(raw[0][4])
    except Exception:
        pass
    return 0.0, 0.0, 0.0


# ==============================================================================
# NEXUS ALPHA PRO - 10-IN-1 INSTITUTIONAL & TECHNICAL ENGINE (PURE PYTHON)
# ==============================================================================

def _ema_series(values, period):
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append((v * k) + (out[-1] * (1.0 - k)))
    return out


def _sma_series(values, period):
    out = []
    running = 0.0
    for i, v in enumerate(values):
        running += v
        if i >= period:
            running -= values[i - period]
        denom = period if i >= period - 1 else (i + 1)
        out.append(running / denom)
    return out


def _rsi_series(closes, period=14):
    n = len(closes)
    if n == 0:
        return []
    rsis = [50.0] * n
    if n <= period:
        return rsis
    gains = []
    losses = []
    for i in range(1, period + 1):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    rsis[period] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + (avg_gain / avg_loss)))
    for i in range(period + 1, n):
        diff = closes[i] - closes[i - 1]
        g = max(diff, 0.0)
        l = max(-diff, 0.0)
        avg_gain = ((avg_gain * (period - 1)) + g) / period
        avg_loss = ((avg_loss * (period - 1)) + l) / period
        rsis[i] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + (avg_gain / avg_loss)))
    return rsis


def _find_swings(candles, left=3, right=3):
    highs = []
    lows = []
    n = len(candles)
    for i in range(left, n - right):
        h = candles[i]["high"]
        l = candles[i]["low"]
        if all(h >= candles[j]["high"] for j in range(i - left, i + right + 1) if j != i):
            highs.append((i, candles[i]["time"], h))
        if all(l <= candles[j]["low"] for j in range(i - left, i + right + 1) if j != i):
            lows.append((i, candles[i]["time"], l))
    return highs, lows


def compute_pro_analysis(candles):
    if not candles or len(candles) < 5:
        return {
            "ready": False,
            "verdict": "WAIT",
            "score": 0,
            "summary": "Insufficient candle history for institutional scan."
        }

    closes = [c["close"] for c in candles]
    highs = [c["high"] for c in candles]
    lows = [c["low"] for c in candles]
    last = candles[-1]
    curr_price = last["close"]

    # 1. VWAP (Resets per IST trading date)
    vwap_line = []
    cum_pv = 0.0
    cum_vol = 0.0
    active_day = None
    for c in candles:
        c_day = datetime.fromtimestamp(c["time"], tz=IST).date()
        if c_day != active_day:
            active_day = c_day
            cum_pv = 0.0
            cum_vol = 0.0
        typical = (c["high"] + c["low"] + c["close"]) / 3.0
        v = c["volume"] if c["volume"] > 0 else 1
        cum_pv += typical * v
        cum_vol += v
        vwap_val = round(cum_pv / cum_vol, 2)
        vwap_line.append({"time": c["time"], "value": vwap_val})

    curr_vwap = vwap_line[-1]["value"]
    vwap_bias = "BUY" if curr_price >= curr_vwap else "SELL"

    # 2. MA CROSSOVER (EMA 9 / EMA 21 + SMA 50 / SMA 200)
    ema9 = _ema_series(closes, 9)
    ema21 = _ema_series(closes, 21)
    sma50 = _sma_series(closes, 50)
    sma200 = _sma_series(closes, 200)

    ema9_line = [{"time": candles[i]["time"], "value": round(ema9[i], 2)} for i in range(len(candles))]
    ema21_line = [{"time": candles[i]["time"], "value": round(ema21[i], 2)} for i in range(len(candles))]

    ma_cross_event = "NONE"
    if len(candles) >= 3:
        if ema9[-2] <= ema21[-2] and ema9[-1] > ema21[-1]:
            ma_cross_event = "GOLDEN_BULLISH_CROSS"
        elif ema9[-2] >= ema21[-2] and ema9[-1] < ema21[-1]:
            ma_cross_event = "DEATH_BEARISH_CROSS"
    ma_bias = "BUY" if ema9[-1] > ema21[-1] else "SELL"

    # 3. SWING HIGHS & LOWS (Foundation for SMC, Fib, Trendlines)
    swing_highs, swing_lows = _find_swings(candles, left=3, right=2)
    win_highs = highs[-60:]
    win_lows = lows[-60:]
    recent_high = max(win_highs)
    recent_low = min(win_lows)
    last_sh = swing_highs[-1][2] if swing_highs else recent_high
    last_sl = swing_lows[-1][2] if swing_lows else recent_low

    # 4. SMC (Structure BOS / CHoCH + Liquidity Pools BSL / SSL)
    smc_structure = "RANGE"
    if curr_price > last_sh:
        smc_structure = "BULLISH_BOS"
    elif curr_price < last_sl:
        smc_structure = "BEARISH_BOS"
    elif len(swing_highs) >= 2 and len(swing_lows) >= 2:
        if swing_highs[-1][2] > swing_highs[-2][2] and swing_lows[-1][2] > swing_lows[-2][2]:
            smc_structure = "UPTREND_HH_HL"
        elif swing_highs[-1][2] < swing_highs[-2][2] and swing_lows[-1][2] < swing_lows[-2][2]:
            smc_structure = "DOWNTREND_LH_LL"
        else:
            smc_structure = "CHOCH_TRANSITION"

    smc_bias = "BUY" if smc_structure in ("BULLISH_BOS", "UPTREND_HH_HL") else (
        "SELL" if smc_structure in ("BEARISH_BOS", "DOWNTREND_LH_LL") else "NEUTRAL"
    )

    # 5. ICT (Killzones in IST + Fair Value Gaps FVG)
    now_ist = datetime.now(IST)
    hm = now_ist.hour * 60 + now_ist.minute
    if 555 <= hm <= 630:       # 09:15 - 10:30 IST
        ict_session = "NSE_OPEN_KILLZONE"
    elif 750 <= hm <= 870:     # 12:30 - 14:30 IST
        ict_session = "LONDON_KILLZONE"
    elif 870 < hm <= 930:      # 14:30 - 15:30 IST
        ict_session = "NY_OVERLAP_CLOSE_KZ"
    else:
        ict_session = "OFF_SESSION"

    fvgs = []
    for i in range(2, len(candles)):
        c0 = candles[i - 2]
        c2 = candles[i]
        if c2["low"] > c0["high"] and curr_price >= c0["high"]:
            fvgs.append({
                "type": "BULLISH_FVG",
                "top": round(c2["low"], 2),
                "bottom": round(c0["high"], 2),
                "time": candles[i - 1]["time"]
            })
        elif c2["high"] < c0["low"] and curr_price <= c0["low"]:
            fvgs.append({
                "type": "BEARISH_FVG",
                "top": round(c0["low"], 2),
                "bottom": round(c2["high"], 2),
                "time": candles[i - 1]["time"]
            })
    active_fvgs = fvgs[-4:]
    ict_bias = "BUY" if (active_fvgs and active_fvgs[-1]["type"] == "BULLISH_FVG") else (
        "SELL" if (active_fvgs and active_fvgs[-1]["type"] == "BEARISH_FVG") else "NEUTRAL"
    )

    # 6. ORDER BLOCKS (Last opposite candle before impulsive move)
    order_blocks = []
    for i in range(1, len(candles) - 2):
        c = candles[i]
        nxt = candles[i + 1]
        body_c = abs(c["close"] - c["open"])
        body_nxt = abs(nxt["close"] - nxt["open"])
        if body_c > 0 and body_nxt > body_c * 1.8:
            if c["close"] < c["open"] and nxt["close"] > nxt["open"] and curr_price >= c["low"]:
                order_blocks.append({
                    "type": "BULLISH_OB",
                    "top": round(c["high"], 2),
                    "bottom": round(c["low"], 2),
                    "time": c["time"]
                })
            elif c["close"] > c["open"] and nxt["close"] < nxt["open"] and curr_price <= c["high"]:
                order_blocks.append({
                    "type": "BEARISH_OB",
                    "top": round(c["high"], 2),
                    "bottom": round(c["low"], 2),
                    "time": c["time"]
                })
    active_obs = order_blocks[-4:]
    ob_bias = "BUY" if (active_obs and active_obs[-1]["type"] == "BULLISH_OB") else (
        "SELL" if (active_obs and active_obs[-1]["type"] == "BEARISH_OB") else "NEUTRAL"
    )

    # 7. FIBONACCI RETRACEMENT (Consistent 60-candle window)
    fib_diff = max(recent_high - recent_low, 0.01)
    is_upswing = win_highs.index(recent_high) >= win_lows.index(recent_low)
    if is_upswing:
        fib_levels = {
            "0.0": round(recent_high, 2),
            "23.6": round(recent_high - 0.236 * fib_diff, 2),
            "38.2": round(recent_high - 0.382 * fib_diff, 2),
            "50.0": round(recent_high - 0.500 * fib_diff, 2),
            "61.8": round(recent_high - 0.618 * fib_diff, 2),
            "78.6": round(recent_high - 0.786 * fib_diff, 2),
            "100.0": round(recent_low, 2)
        }
    else:
        fib_levels = {
            "0.0": round(recent_low, 2),
            "23.6": round(recent_low + 0.236 * fib_diff, 2),
            "38.2": round(recent_low + 0.382 * fib_diff, 2),
            "50.0": round(recent_low + 0.500 * fib_diff, 2),
            "61.8": round(recent_low + 0.618 * fib_diff, 2),
            "78.6": round(recent_low + 0.786 * fib_diff, 2),
            "100.0": round(recent_high, 2)
        }
    fib_bias = "BUY" if curr_price >= fib_levels["50.0"] else "SELL"

    # 8. BREAKOUTS (20-candle range + volume surge)
    lookback = candles[-21:-1] if len(candles) >= 21 else candles[:-1]
    res_level = max(c["high"] for c in lookback)
    sup_level = min(c["low"] for c in lookback)
    avg_vol = sum(c["volume"] for c in lookback) / max(len(lookback), 1)
    vol_ratio = round((last["volume"] / avg_vol), 2) if avg_vol > 0 else 1.0

    if curr_price > res_level:
        breakout_status = "BULLISH_BREAKOUT"
        breakout_bias = "BUY"
    elif curr_price < sup_level:
        breakout_status = "BEARISH_BREAKDOWN"
        breakout_bias = "SELL"
    else:
        breakout_status = "INSIDE_RANGE"
        breakout_bias = "NEUTRAL"

    # 9. RSI DIVERGENCE (RSI 14 + Pivot Comparison)
    rsi_vals = _rsi_series(closes, 14)
    curr_rsi = round(rsi_vals[-1], 2)
    rsi_div = "NONE"
    if len(swing_lows) >= 2:
        idx1, _, p1 = swing_lows[-2]
        idx2, _, p2 = swing_lows[-1]
        if p2 < p1 and rsi_vals[idx2] > rsi_vals[idx1]:
            rsi_div = "BULLISH_DIVERGENCE"
    if rsi_div == "NONE" and len(swing_highs) >= 2:
        idx1, _, p1 = swing_highs[-2]
        idx2, _, p2 = swing_highs[-1]
        if p2 > p1 and rsi_vals[idx2] < rsi_vals[idx1]:
            rsi_div = "BEARISH_DIVERGENCE"

    if rsi_div == "BULLISH_DIVERGENCE" or curr_rsi < 35:
        rsi_bias = "BUY"
    elif rsi_div == "BEARISH_DIVERGENCE" or curr_rsi > 70:
        rsi_bias = "SELL"
    else:
        rsi_bias = "BUY" if curr_rsi >= 52 else ("SELL" if curr_rsi <= 48 else "NEUTRAL")

    # 10. LONDON BREAKOUT (11:30 - 13:30 IST Pre-London Box vs Current Price)
    today_date = datetime.fromtimestamp(last["time"], tz=IST).date()
    london_box_candles = []
    for c in candles:
        dt = datetime.fromtimestamp(c["time"], tz=IST)
        if dt.date() == today_date:
            mins = dt.hour * 60 + dt.minute
            if 690 <= mins <= 810:
                london_box_candles.append(c)

    if london_box_candles:
        lon_high = round(max(c["high"] for c in london_box_candles), 2)
        lon_low = round(min(c["low"] for c in london_box_candles), 2)
        if curr_price > lon_high:
            lon_status = "LONDON_BULL_BREAKOUT"
            lon_bias = "BUY"
        elif curr_price < lon_low:
            lon_status = "LONDON_BEAR_BREAKOUT"
            lon_bias = "SELL"
        else:
            lon_status = "LONDON_CONSOLIDATION"
            lon_bias = "NEUTRAL"
    else:
        lon_high = round(res_level, 2)
        lon_low = round(sup_level, 2)
        lon_status = "PENDING_SESSION"
        lon_bias = "NEUTRAL"

    # 11. TRENDLINES (Projected Support & Resistance Diagonal Rays)
    trendlines = {"support": [], "resistance": []}
    if len(swing_lows) >= 2:
        i1, t1, p1 = swing_lows[-2]
        i2, t2, p2 = swing_lows[-1]
        slope = (p2 - p1) / max(i2 - i1, 1)
        p_end = round(p2 + slope * ((len(candles) - 1) - i2), 2)
        trendlines["support"] = [
            {"time": t1, "value": round(p1, 2)},
            {"time": last["time"], "value": p_end}
        ]
    if len(swing_highs) >= 2:
        i1, t1, p1 = swing_highs[-2]
        i2, t2, p2 = swing_highs[-1]
        slope = (p2 - p1) / max(i2 - i1, 1)
        p_end = round(p2 + slope * ((len(candles) - 1) - i2), 2)
        trendlines["resistance"] = [
            {"time": t1, "value": round(p1, 2)},
            {"time": last["time"], "value": p_end}
        ]
    tl_bias = "NEUTRAL"
    if trendlines["support"] and curr_price > trendlines["support"][-1]["value"]:
        tl_bias = "BUY"
    if trendlines["resistance"] and curr_price < trendlines["resistance"][-1]["value"] and tl_bias == "NEUTRAL":
        tl_bias = "SELL"

    # UNIFIED 10-MODULE CONFLUENCE SCORE
    signals = [
        ("SMC", smc_bias, smc_structure),
        ("ICT", ict_bias, f"{ict_session} | {len(active_fvgs)} FVG"),
        ("FIBONACCI", fib_bias, f"50%: {fib_levels['50.0']} | 61.8%: {fib_levels['61.8']}"),
        ("ORDER_BLOCKS", ob_bias, active_obs[-1]["type"] if active_obs else "NONE"),
        ("BREAKOUTS", breakout_bias, f"{breakout_status} ({vol_ratio}x Vol)"),
        ("RSI_DIVERGENCE", rsi_bias, f"RSI {curr_rsi} | {rsi_div}"),
        ("MA_CROSSOVER", ma_bias, f"EMA9 {round(ema9[-1], 2)} / EMA21 {round(ema21[-1], 2)}"),
        ("LONDON_BREAKOUT", lon_bias, f"{lon_status} ({lon_low}-{lon_high})"),
        ("VWAP", vwap_bias, f"VWAP {curr_vwap}"),
        ("TRENDLINES", tl_bias, "ACTIVE_RAYS")
    ]

    buy_votes = sum(1 for _, b, _ in signals if b == "BUY")
    sell_votes = sum(1 for _, b, _ in signals if b == "SELL")

    if buy_votes >= 6 and buy_votes > sell_votes:
        verdict = "STRONG BUY"
    elif buy_votes > sell_votes:
        verdict = "BUY"
    elif sell_votes >= 6 and sell_votes > buy_votes:
        verdict = "STRONG SELL"
    elif sell_votes > buy_votes:
        verdict = "SELL"
    else:
        verdict = "WAIT"

    return {
        "ready": True,
        "verdict": verdict,
        "buy_votes": buy_votes,
        "sell_votes": sell_votes,
        "modules": [{"name": n, "bias": b, "detail": d} for n, b, d in signals],
        "smc": {
            "structure": smc_structure,
            "bsl": round(last_sh, 2),
            "ssl": round(last_sl, 2),
            "bias": smc_bias
        },
        "ict": {
            "killzone": ict_session,
            "fvgs": active_fvgs,
            "bias": ict_bias
        },
        "fibonacci": {
            "levels": fib_levels,
            "bias": fib_bias
        },
        "order_blocks": {
            "zones": active_obs,
            "bias": ob_bias
        },
        "breakouts": {
            "status": breakout_status,
            "resistance": round(res_level, 2),
            "support": round(sup_level, 2),
            "volume_ratio": vol_ratio,
            "bias": breakout_bias
        },
        "rsi_divergence": {
            "rsi": curr_rsi,
            "divergence": rsi_div,
            "bias": rsi_bias
        },
        "ma_crossover": {
            "ema9": round(ema9[-1], 2),
            "ema21": round(ema21[-1], 2),
            "sma50": round(sma50[-1], 2),
            "sma200": round(sma200[-1], 2),
            "event": ma_cross_event,
            "ema9_line": ema9_line,
            "ema21_line": ema21_line,
            "bias": ma_bias
        },
        "london_breakout": {
            "status": lon_status,
            "high": lon_high,
            "low": lon_low,
            "bias": lon_bias
        },
        "vwap": {
            "current": curr_vwap,
            "line": vwap_line,
            "bias": vwap_bias
        },
        "trendlines": trendlines
    }


@app.route("/")
def health():
    load_upstox_instruments()
    return jsonify({
        "status": "NEXUS ALPHA PRO LIVE SERVER",
        "nse_eq": len([x for x in MASTER_CACHE["eq_list"] if x["exchange"] == "NSE"]),
        "bse_eq": len([x for x in MASTER_CACHE["eq_list"] if x["exchange"] == "BSE"]),
        "fo_contracts": len(MASTER_CACHE["fo_list"]),
        "indices": len(MASTER_CACHE["index_list"])
    })


@app.route("/api/search")
def search_instruments():
    q = str(request.args.get("q", "")).upper().strip()
    seg_filter = str(request.args.get("segment", "ALL")).upper().strip()
    if not q:
        return jsonify({"results": []})

    load_upstox_instruments()
    tokens = q.split()
    results = []

    def matches(rec):
        hay = f"{rec['symbol']} {rec['name']} {rec['underlying_symbol']} {rec['expiry']} {int(rec['strike_price']) if rec['strike_price'] else ''} {rec['instrument_type']}".upper()
        return all(t in hay for t in tokens)

    if seg_filter in ("ALL", "INDEX"):
        for rec in MASTER_CACHE["index_list"]:
            if matches(rec):
                results.append(rec)
                if len(results) >= 12:
                    break

    if seg_filter in ("ALL", "EQ"):
        for rec in MASTER_CACHE["eq_list"]:
            if rec["symbol"].startswith(tokens[0]) and matches(rec):
                results.append(rec)
                if len(results) >= 35:
                    break
        if len(results) < 35:
            for rec in MASTER_CACHE["eq_list"]:
                if not rec["symbol"].startswith(tokens[0]) and matches(rec):
                    results.append(rec)
                    if len(results) >= 35:
                        break

    if seg_filter in ("ALL", "FO") and len(results) < 60:
        for rec in MASTER_CACHE["fo_list"]:
            if matches(rec):
                results.append(rec)
                if len(results) >= 60:
                    break

    return jsonify({"results": results[:60]})


@app.route("/api/stock")
def get_stock_quote():
    sym_param = request.args.get("ikey") or request.args.get("symbol") or ""
    tf = str(request.args.get("tf", "1D")).upper().strip()
    rec = resolve_instrument(sym_param)
    if not rec:
        return jsonify({"error": f"Instrument '{sym_param}' not found in Upstox NSE/BSE/F&O master."}), 404

    ikey = rec["instrument_key"]
    encoded_key = urllib.parse.quote(ikey, safe="")
    quote_url = f"https://api.upstox.com/v2/market-quote/quotes?instrument_key={encoded_key}"

    source = "BACKUP_FEED"
    quote_error = ""
    price = 0.0
    open_p = 0.0
    high_p = 0.0
    low_p = 0.0
    prev_close = 0.0
    oi = 0
    volume = 0

    try:
        qres = upstox_get(quote_url)
        qdata = qres.get("data", {})
        item = qdata.get(ikey) or (list(qdata.values())[0] if qdata else None)
        if item:
            ohlc = item.get("ohlc") or {}
            price = float(item.get("last_price") or 0)
            open_p = float(ohlc.get("open") or price)
            high_p = float(ohlc.get("high") or price)
            low_p = float(ohlc.get("low") or price)
            prev_close = float(ohlc.get("close") or (price - float(item.get("net_change") or 0)) or price)
            oi = int(item.get("oi") or 0)
            volume = int(item.get("volume") or 0)
            if price > 0:
                source = "UPSTOX_LIVE"
        else:
            quote_error = "EMPTY_QUOTE_DATA"
    except urllib.error.HTTPError as e:
        quote_error = f"HTTP_{e.code}"
    except Exception as e:
        quote_error = type(e).__name__

    candles = fetch_upstox_candles(ikey, tf)
    two_h, two_l, hist_prev_c = fetch_upstox_daily_2d(ikey)

    if price <= 0 and candles:
        last_c = candles[-1]
        price = last_c["close"]
        open_p = candles[0]["open"]
        high_p = max(c["high"] for c in candles)
        low_p = min(c["low"] for c in candles)
        prev_close = hist_prev_c or candles[0]["open"]
        if source == "BACKUP_FEED":
            source = "UPSTOX_HISTORICAL"
    elif price <= 0 and hist_prev_c > 0:
        price = hist_prev_c
        open_p = hist_prev_c
        high_p = two_h if two_h > 0 else hist_prev_c
        low_p = two_l if two_l > 0 else hist_prev_c
        prev_close = hist_prev_c
        if source == "BACKUP_FEED":
            source = "UPSTOX_HISTORICAL"

    if high_p <= 0:
        high_p = price
    if low_p <= 0:
        low_p = price
    if prev_close <= 0:
        prev_close = hist_prev_c or price

    two_day_high = max(high_p, two_h) if two_h > 0 else high_p
    two_day_low = min(low_p, two_l) if two_l > 0 else low_p

    und_sym = rec.get("underlying_symbol") or UNDERLYING_ALIAS.get(rec["symbol"], rec["symbol"])
    has_fo = und_sym in MASTER_CACHE["fo_by_underlying"] and len(MASTER_CACHE["fo_by_underlying"][und_sym]) > 0
    pro_analysis = compute_pro_analysis(candles)

    return jsonify({
        "source": source,
        "quote_error": quote_error,
        "instrument_key": ikey,
        "symbol": rec["symbol"],
        "name": rec["name"],
        "exchange": rec["exchange"],
        "segment": rec["segment"],
        "instrument_type": rec["instrument_type"],
        "lot_size": rec["lot_size"],
        "strike_price": rec["strike_price"],
        "expiry": rec["expiry"],
        "underlying_symbol": und_sym,
        "has_fo": has_fo,
        "price": round(price, 2),
        "open": round(open_p, 2),
        "high": round(high_p, 2),
        "low": round(low_p, 2),
        "prev_close": round(prev_close, 2),
        "two_day_high": round(two_day_high, 2),
        "two_day_low": round(two_day_low, 2),
        "oi": oi,
        "volume": volume,
        "candles": candles,
        "pro_analysis": pro_analysis
    })


@app.route("/api/fo-chain")
def get_fo_chain():
    raw_sym = str(request.args.get("symbol", "")).upper().strip()
    req_expiry = str(request.args.get("expiry", "")).strip()
    load_upstox_instruments()

    und_sym = UNDERLYING_ALIAS.get(raw_sym, raw_sym)
    contracts = MASTER_CACHE["fo_by_underlying"].get(und_sym, [])

    if not contracts:
        rec = resolve_instrument(raw_sym)
        if rec and rec.get("underlying_symbol"):
            und_sym = rec["underlying_symbol"]
            contracts = MASTER_CACHE["fo_by_underlying"].get(und_sym, [])

    if not contracts:
        return jsonify({
            "has_fo": False,
            "underlying": und_sym,
            "expiries": [],
            "futures": [],
            "chain": []
        })

    expiries = sorted({c["expiry"] for c in contracts if c["expiry"]})
    active_expiry = req_expiry if req_expiry in expiries else (expiries[0] if expiries else "")
    lot_size = contracts[0]["lot_size"]

    spot_price = 0.0
    und_rec = resolve_instrument(und_sym)
    if und_rec:
        try:
            enc_u = urllib.parse.quote(und_rec["instrument_key"], safe="")
            ures = upstox_get(f"https://api.upstox.com/v2/market-quote/ltp?instrument_key={enc_u}")
            udata = ures.get("data", {})
            uitem = list(udata.values())[0] if udata else {}
            spot_price = float(uitem.get("last_price") or 0)
        except Exception:
            pass

    futures = [c for c in contracts if c["instrument_type"] == "FUT"]
    futures.sort(key=lambda x: x["expiry"])

    exp_options = [c for c in contracts if c["instrument_type"] in ("CE", "PE") and c["expiry"] == active_expiry]
    strikes = sorted({c["strike_price"] for c in exp_options})

    if spot_price > 0 and len(strikes) > 24:
        strikes_by_dist = sorted(strikes, key=lambda s: abs(s - spot_price))[:24]
        selected_strikes = sorted(strikes_by_dist)
    else:
        selected_strikes = strikes[:30]

    filtered_opts = [c for c in exp_options if c["strike_price"] in selected_strikes]

    keys_to_quote = [f["instrument_key"] for f in futures[:3]] + [o["instrument_key"] for o in filtered_opts]
    live_quotes = {}
    if keys_to_quote:
        try:
            joined = urllib.parse.quote(",".join(keys_to_quote), safe="")
            qres = upstox_get(f"https://api.upstox.com/v2/market-quote/quotes?instrument_key={joined}")
            for k, val in (qres.get("data") or {}).items():
                live_quotes[k] = {
                    "ltp": float(val.get("last_price") or 0),
                    "oi": int(val.get("oi") or 0),
                    "volume": int(val.get("volume") or 0)
                }
        except Exception:
            pass

    fut_out = []
    for f in futures[:3]:
        q = live_quotes.get(f["instrument_key"], {})
        fut_out.append({
            **f,
            "ltp": q.get("ltp", 0),
            "oi": q.get("oi", 0)
        })

    chain_rows = {}
    for o in filtered_opts:
        st = o["strike_price"]
        row = chain_rows.setdefault(st, {"strike": st, "lot_size": o["lot_size"], "CE": None, "PE": None})
        q = live_quotes.get(o["instrument_key"], {})
        row[o["instrument_type"]] = {
            **o,
            "ltp": q.get("ltp", 0),
            "oi": q.get("oi", 0)
        }

    ordered_chain = [chain_rows[s] for s in sorted(chain_rows.keys())]

    return jsonify({
        "has_fo": True,
        "underlying": und_sym,
        "spot_price": spot_price,
        "lot_size": lot_size,
        "expiries": expiries,
        "active_expiry": active_expiry,
        "futures": fut_out,
        "chain": ordered_chain
    })


@app.route("/api/ticker")
def get_top_ticker():
    load_upstox_instruments()
    nse_count = len([x for x in MASTER_CACHE["eq_list"] if x["exchange"] == "NSE"])
    bse_count = len([x for x in MASTER_CACHE["eq_list"] if x["exchange"] == "BSE"])

    idx_keys = [
        ("NIFTY 50", "NSE_INDEX|Nifty 50"),
        ("BANK NIFTY", "NSE_INDEX|Nifty Bank"),
        ("FIN NIFTY", "NSE_INDEX|Nifty Fin Service"),
        ("SENSEX", "BSE_INDEX|SENSEX")
    ]
    movers_syms = ["RELIANCE", "HDFCBANK", "ICICIBANK", "SBIN", "INFY", "TCS", "TATAMOTORS", "AXISBANK", "BHARTIARTL", "LT", "BAJFINANCE", "MARUTI"]

    query_keys = [k for _, k in idx_keys]
    sym_by_ikey = {}
    for s in movers_syms:
        rec = resolve_instrument(s)
        if rec:
            query_keys.append(rec["instrument_key"])
            sym_by_ikey[rec["instrument_key"]] = s

    quotes = {}
    try:
        joined = urllib.parse.quote(",".join(query_keys), safe="")
        res = upstox_get(f"https://api.upstox.com/v2/market-quote/quotes?instrument_key={joined}")
        quotes = res.get("data", {})
    except Exception:
        pass

    indices_out = []
    for name, ikey in idx_keys:
        item = quotes.get(ikey)
        if item:
            lp = float(item.get("last_price") or 0)
            prev_c = float((item.get("ohlc") or {}).get("close") or lp)
            pct = round(((lp - prev_c) / prev_c) * 100, 2) if prev_c else 0
            indices_out.append({"name": name, "symbol": name, "price": lp, "pct": pct})

    trending_out = []
    for ikey, sym in sym_by_ikey.items():
        item = quotes.get(ikey)
        if item:
            lp = float(item.get("last_price") or 0)
            prev_c = float((item.get("ohlc") or {}).get("close") or lp)
            pct = round(((lp - prev_c) / prev_c) * 100, 2) if prev_c else 0
            vol = int(item.get("volume") or 0)
            if lp > 0:
                trending_out.append({"symbol": sym, "price": lp, "pct": pct, "volume": vol})

    return jsonify({
        "nse_total": nse_count,
        "bse_total": bse_count,
        "fo_total": len(MASTER_CACHE["fo_list"]),
        "indices": indices_out,
        "trending": trending_out
    })


@app.route("/api/smart-layers")
def api_smart_layers():
    symbol = str(request.args.get("symbol", "")).strip().upper()
    exchange = str(request.args.get("exchange", "NSE")).strip().upper()
    if not symbol:
        return jsonify({"error": "symbol required"}), 400
    return jsonify({
        "symbol": symbol,
        "fundamentals": get_fundamental_health(symbol, exchange),
        "news": get_news_and_earnings(symbol, exchange),
    })


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
