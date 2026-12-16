import os
import gzip
import json
import time
import urllib.request
import urllib.parse
from datetime import datetime, timedelta, timezone
from flask import Flask, request, jsonify
from flask_cors import CORS

app = Flask(__name__)
CORS(app)

UPSTOX_TOKEN = os.environ.get("UPSTOX_ACCESS_TOKEN", "").strip()
IST = timezone(timedelta(hours=5, minutes=30))

# In-memory cache for Upstox complete NSE & BSE Master Instruments
MASTER_CACHE = {
    "loaded_at": 0,
    "eq_list": [],        # NSE_EQ & BSE_EQ
    "index_list": [],     # NSE_INDEX & BSE_INDEX
    "fo_list": [],        # NSE_FO & BSE_FO (All Index & Stock Options + Futures)
    "by_key": {},         # instrument_key -> dict
    "by_symbol": {},      # trading_symbol -> dict
    "fo_by_underlying": {}  # underlying_symbol -> list of FO contracts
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
    # Refresh master list every 6 hours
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
                # Prefer NSE_EQ as primary symbol lookup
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

    # Direct instrument_key (e.g. NSE_EQ|INE002A01018 or NSE_FO|54321 or NSE_INDEX|Nifty 50)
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

    # Index aliases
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

    # Partial fallback search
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
        url = f"https://api.upstox.com/v2/historical-candle/intraday/{encoded_key}/1minute"
    elif tf == "5D":
        from_date = (today - timedelta(days=7)).strftime("%Y-%m-%d")
        url = f"https://api.upstox.com/v2/historical-candle/{encoded_key}/15minute/{to_date}/{from_date}"
    elif tf == "1M":
        from_date = (today - timedelta(days=32)).strftime("%Y-%m-%d")
        url = f"https://api.upstox.com/v2/historical-candle/{encoded_key}/day/{to_date}/{from_date}"
    else:
        from_date = (today - timedelta(days=95)).strftime("%Y-%m-%d")
        url = f"https://api.upstox.com/v2/historical-candle/{encoded_key}/day/{to_date}/{from_date}"

    candles = []
    try:
        res = upstox_get(url)
        raw_candles = res.get("data", {}).get("candles", [])
        # If intraday is empty (before market open / weekend), fallback to last 5 days 1-min/15-min
        if not raw_candles and tf == "1D":
            from_date = (today - timedelta(days=5)).strftime("%Y-%m-%d")
            fb_url = f"https://api.upstox.com/v2/historical-candle/{encoded_key}/15minute/{to_date}/{from_date}"
            res = upstox_get(fb_url)
            raw_candles = res.get("data", {}).get("candles", [])

        for c in reversed(raw_candles):
            # Format: [timestamp_iso, open, high, low, close, volume, oi]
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
    except Exception:
        pass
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

    # 1. Indices first
    if seg_filter in ("ALL", "INDEX"):
        for rec in MASTER_CACHE["index_list"]:
            if matches(rec):
                results.append(rec)
                if len(results) >= 12:
                    break

    # 2. Cash Equities (NSE_EQ & BSE_EQ)
    if seg_filter in ("ALL", "EQ"):
        # Exact/prefix matches first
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

    # 3. F&O Contracts (NSE_FO & BSE_FO: Options CE/PE & Futures)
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
            prev_close = float(ohlc.get("close") or item.get("net_change") and (price - float(item.get("net_change"))) or price)
            oi = int(item.get("oi") or 0)
            volume = int(item.get("volume") or 0)
            if price > 0:
                source = "UPSTOX_LIVE"
    except Exception:
        pass

    candles = fetch_upstox_candles(ikey, tf)
    two_h, two_l, hist_prev_c = fetch_upstox_daily_2d(ikey)

    if price <= 0 and candles:
        last_c = candles[-1]
        price = last_c["close"]
        open_p = candles[0]["open"]
        high_p = max(c["high"] for c in candles)
        low_p = min(c["low"] for c in candles)
        prev_close = hist_prev_c or candles[0]["open"]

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

    return jsonify({
        "source": source,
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
        "candles": candles
    })


@app.route("/api/fo-chain")
def get_fo_chain():
    """Returns all Expiries, Futures, and Live Option Chain (CE/PE Strikes + Lot Size) for any Index or F&O Stock."""
    raw_sym = str(request.args.get("symbol", "")).upper().strip()
    req_expiry = str(request.args.get("expiry", "")).strip()
    load_upstox_instruments()

    und_sym = UNDERLYING_ALIAS.get(raw_sym, raw_sym)
    contracts = MASTER_CACHE["fo_by_underlying"].get(und_sym, [])

    if not contracts:
        # Try resolving symbol first
        rec = resolve_instrument(raw_sym)
        if rec and rec.get("underlying_symbol"):
            und_sym = rec["underlying_symbol"]
            contracts = MASTER_CACHE["fo_by_underlying"].get(und_sym, [])

    if not contracts:
        return jsonify({"has_fo": False, "underlying": und_sym, "expiries": [], "futures": [], "options": []})

    expiries = sorted({c["expiry"] for c in contracts if c["expiry"]})
    active_expiry = req_expiry if req_expiry in expiries else (expiries[0] if expiries else "")
    lot_size = contracts[0]["lot_size"]

    # Get underlying spot price to center ATM strikes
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

    # Pick up to 24 strikes closest to Spot Price so live quotes load super fast
    if spot_price > 0 and len(strikes) > 24:
        strikes_by_dist = sorted(strikes, key=lambda s: abs(s - spot_price))[:24]
        selected_strikes = sorted(strikes_by_dist)
    else:
        selected_strikes = strikes[:30]

    filtered_opts = [c for c in exp_options if c["strike_price"] in selected_strikes]

    # Batch fetch live LTP + OI for Futures and Selected Options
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


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
