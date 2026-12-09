import os
import gzip
import json
import time
import urllib.request
from datetime import datetime, timedelta
import requests
import yfinance as yf
from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

UPSTOX_TOKEN = (
    os.getenv("UPSTOCK_ACCESS_TOKEN", "").strip()
    or os.getenv("UPSTOX_ACCESS_TOKEN", "").strip()
)
INSTRUMENT_MAP = {}
INSTRUMENT_LIST = []
NSE_COUNT = 0
BSE_COUNT = 0
LAST_MAP_LOAD = 0

# प्रमुख इंडेक्स व टॉप लिक्विड इंट्राडे स्टॉक्स का पूल (रियल-टाइम स्कैनिंग के लिए)
INDEX_KEYS = {
    "NIFTY 50": "NSE_INDEX|Nifty 50",
    "BANK NIFTY": "NSE_INDEX|Nifty Bank",
    "SENSEX": "BSE_INDEX|SENSEX",
    "INDIA VIX": "NSE_INDEX|India VIX",
}

INTRADAY_SCAN_SYMBOLS = [
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY", "SBIN", "BHARTIARTL",
    "ITC", "LT", "AXISBANK", "KOTAKBANK", "TATAMOTORS", "TATASTEEL", "HINDUNILVR",
    "BAJFINANCE", "SUNPHARMA", "MARUTI", "NTPC", "POWERGRID", "ONGC", "COALINDIA",
    "ADANIENT", "ADANIPORTS", "BEL", "HAL", "RVNL", "IRFC", "IRCTC", "SUZLON",
    "RBLBANK", "PNB", "BANKBARODA", "CANBK", "IDEA", "YESBANK", "RPOWER",
    "ZOMATO", "PAYTM", "JIOFIN", "TRENT", "DLF", "CHOLAFIN", "INDIGO",
    "TECHM", "WIPRO", "HCLTECH", "BAJAJFINSV", "JSWSTEEL", "VEDL", "NMDC",
    "BHEL", "SAIL", "GAIL", "IOC", "BPCL", "HUDCO", "NBCC", "NHPC", "SJVN"
]


def load_upstox_instruments():
    global INSTRUMENT_MAP, INSTRUMENT_LIST, NSE_COUNT, BSE_COUNT, LAST_MAP_LOAD
    if INSTRUMENT_MAP and (time.time() - LAST_MAP_LOAD < 43200):
        return INSTRUMENT_MAP

    urls = [
        "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz",
        "https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz",
    ]
    new_map = {}
    new_list = []
    seen = set()
    nse_c = 0
    bse_c = 0

    for url in urls:
        try:
            req = urllib.request.urlopen(url, timeout=15)
            raw = gzip.decompress(req.read()).decode("utf-8")
            items = json.loads(raw)
            for item in items:
                seg = item.get("segment")
                itype = item.get("instrument_type")
                if seg in ("NSE_EQ", "BSE_EQ") and itype in ("EQ", "BE", "SM", "A", "B", "X", "XT"):
                    sym = str(item.get("trading_symbol", "")).upper().strip()
                    name = str(item.get("name", sym)).strip()
                    ikey = item.get("instrument_key")
                    exch = "NSE" if seg == "NSE_EQ" else "BSE"
                    if sym and ikey:
                        if exch == "NSE":
                            nse_c += 1
                        else:
                            bse_c += 1
                        if sym not in new_map or seg == "NSE_EQ":
                            new_map[sym] = ikey
                        key_pair = f"{sym}:{exch}"
                        if key_pair not in seen:
                            seen.add(key_pair)
                            new_list.append({
                                "symbol": sym,
                                "name": name,
                                "exchange": exch,
                                "instrument_key": ikey,
                            })
        except Exception as e:
            print(f"Instrument load warning ({url}): {e}")

    if new_map:
        INSTRUMENT_MAP = new_map
        INSTRUMENT_LIST = new_list
        NSE_COUNT = nse_c
        BSE_COUNT = bse_c
        LAST_MAP_LOAD = time.time()
    return INSTRUMENT_MAP


def to_unix_ts(iso_str: str) -> int:
    try:
        return int(datetime.fromisoformat(iso_str).timestamp())
    except Exception:
        return int(time.time())


def fetch_upstox_stock(clean_symbol: str, tf: str = "1D"):
    if not UPSTOX_TOKEN:
        return None

    inst_map = load_upstox_instruments()
    ikey = inst_map.get(clean_symbol)
    if not ikey:
        return None

    exchange_name = "BSE" if ikey.startswith("BSE_EQ") else "NSE"
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {UPSTOX_TOKEN}",
    }

    quote_url = f"https://api.upstox.com/v2/market-quote/quotes?instrument_key={ikey}"
    q_res = requests.get(quote_url, headers=headers, timeout=8)
    if q_res.status_code != 200:
        return None

    q_data = q_res.json().get("data", {})
    if not q_data:
        return None

    stock_info = next(iter(q_data.values()))
    ohlc = stock_info.get("ohlc", {})
    ltp = round(float(stock_info.get("last_price") or ohlc.get("close") or 0), 2)
    prev_close = round(float(ohlc.get("close") or ltp), 2)
    today_open = round(float(ohlc.get("open") or ltp), 2)
    today_high = round(float(ohlc.get("high") or ltp), 2)
    today_low = round(float(ohlc.get("low") or ltp), 2)

    if ltp <= 0:
        return None

    two_day_high = today_high
    two_day_low = today_low
    try:
        to_date = datetime.now().strftime("%Y-%m-%d")
        from_date = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        hist_url = f"https://api.upstox.com/v2/historical-candle/{ikey}/day/{to_date}/{from_date}"
        h_res = requests.get(hist_url, headers=headers, timeout=6).json()
        candles = h_res.get("data", {}).get("candles", [])
        if candles:
            prev_candle = candles[0]
            prev_close = round(float(prev_candle[4]), 2)
            two_day_high = round(max(today_high, float(prev_candle[2])), 2)
            two_day_low = round(min(today_low, float(prev_candle[3])), 2)
    except Exception:
        pass

    chart_candles = []
    tf_upper = tf.upper().strip()
    try:
        if tf_upper == "1D":
            intra_url = f"https://api.upstox.com/v2/historical-candle/intraday/{ikey}/1minute"
            i_res = requests.get(intra_url, headers=headers, timeout=6).json()
            raw_intra = i_res.get("data", {}).get("candles", [])
            for c in reversed(raw_intra):
                chart_candles.append({
                    "time": to_unix_ts(c[0]),
                    "open": round(float(c[1]), 2),
                    "high": round(float(c[2]), 2),
                    "low": round(float(c[3]), 2),
                    "close": round(float(c[4]), 2),
                    "volume": int(c[5]),
                })

        if len(chart_candles) < 5 or tf_upper in ("5D", "1M", "3M"):
            days_back = 7 if tf_upper in ("1D", "5D") else (35 if tf_upper == "1M" else 95)
            interval_str = "30minute" if tf_upper in ("1D", "5D") else "day"
            to_d = datetime.now().strftime("%Y-%m-%d")
            from_d = (datetime.now() - timedelta(days=days_back)).strftime("%Y-%m-%d")
            h_intra = f"https://api.upstox.com/v2/historical-candle/{ikey}/{interval_str}/{to_d}/{from_d}"
            hi_res = requests.get(h_intra, headers=headers, timeout=6).json()
            raw_hi = hi_res.get("data", {}).get("candles", [])
            chart_candles = []
            for c in reversed(raw_hi):
                chart_candles.append({
                    "time": to_unix_ts(c[0]),
                    "open": round(float(c[1]), 2),
                    "high": round(float(c[2]), 2),
                    "low": round(float(c[3]), 2),
                    "close": round(float(c[4]), 2),
                    "volume": int(c[5]),
                })
    except Exception:
        pass

    return {
        "symbol": clean_symbol,
        "exchange": exchange_name,
        "source": "UPSTOX_LIVE",
        "price": ltp,
        "open": today_open,
        "high": today_high,
        "low": today_low,
        "prev_close": prev_close,
        "two_day_high": two_day_high,
        "two_day_low": two_day_low,
        "candles": chart_candles,
    }


def fetch_fallback_stock(symbol: str, tf: str = "1D"):
    clean = symbol.upper().strip().replace(".NS", "").replace(".BO", "")
    is_bse = symbol.upper().endswith(".BO")
    yf_sym = f"{clean}.BO" if is_bse else f"{clean}.NS"
    ticker = yf.Ticker(yf_sym)
    hist = ticker.history(period="5d", interval="1d")
    if hist.empty and not is_bse:
        is_bse = True
        yf_sym = f"{clean}.BO"
        ticker = yf.Ticker(yf_sym)
        hist = ticker.history(period="5d", interval="1d")

    if hist.empty:
        return {"error": f"Symbol {clean} not found"}

    last_row = hist.iloc[-1]
    prev_close = round(float(hist.iloc[-2]["Close"]), 2) if len(hist) >= 2 else round(float(last_row["Open"]), 2)
    ltp = round(float(last_row["Close"]), 2)
    today_high = round(float(last_row["High"]), 2)
    today_low = round(float(last_row["Low"]), 2)

    tf_upper = tf.upper().strip()
    p_map = {"1D": ("2d", "5m"), "5D": ("5d", "15m"), "1M": ("1mo", "1d"), "3M": ("3mo", "1d")}
    per, inter = p_map.get(tf_upper, ("2d", "5m"))
    intra = ticker.history(period=per, interval=inter)
    candles = []
    for idx, row in intra.iterrows():
        candles.append({
            "time": int(idx.timestamp()),
            "open": round(float(row["Open"]), 2),
            "high": round(float(row["High"]), 2),
            "low": round(float(row["Low"]), 2),
            "close": round(float(row["Close"]), 2),
            "volume": int(row["Volume"]),
        })

    return {
        "symbol": clean,
        "exchange": "BSE" if is_bse else "NSE",
        "source": "FALLBACK_BACKUP",
        "price": ltp,
        "open": round(float(last_row["Open"]), 2),
        "high": today_high,
        "low": today_low,
        "prev_close": prev_close,
        "two_day_high": round(float(hist.tail(2)["High"].max()), 2),
        "two_day_low": round(float(hist.tail(2)["Low"].min()), 2),
        "candles": candles,
    }


@app.get("/")
@app.get("/ping")
def ping():
    load_upstox_instruments()
    return {
        "status": "alive",
        "upstox_configured": bool(UPSTOX_TOKEN),
        "nse_stocks": NSE_COUNT,
        "bse_stocks": BSE_COUNT,
    }


@app.get("/api/ticker")
def get_live_ticker():
    """NIFTY 50, BANK NIFTY, SENSEX, NSE/BSE कुल संख्या और टॉप इंट्राडे हाई-वॉल्यूम व गेनर्स"""
    inst_map = load_upstox_instruments()
    indices_out = []
    movers_out = []

    if UPSTOX_TOKEN:
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {UPSTOX_TOKEN}",
        }
        # 1. Indices Fetch
        try:
            idx_keys_str = ",".join(INDEX_KEYS.values())
            ir = requests.get(
                f"https://api.upstox.com/v2/market-quote/quotes?instrument_key={idx_keys_str}",
                headers=headers,
                timeout=8,
            )
            if ir.status_code == 200:
                idata = ir.json().get("data", {})
                for label, ikey in INDEX_KEYS.items():
                    matched = None
                    for k, v in idata.items():
                        if v.get("instrument_token") == ikey or label.replace(" ", "").lower() in k.replace(":", "").lower():
                            matched = v
                            break
                    if matched:
                        ohlc = matched.get("ohlc", {})
                        ltp = float(matched.get("last_price") or ohlc.get("close") or 0)
                        prev = float(ohlc.get("close") or ltp)
                        chg = round(ltp - prev, 2)
                        pct = round((chg / prev) * 100, 2) if prev else 0.0
                        indices_out.append({
                            "name": label,
                            "price": round(ltp, 2),
                            "change": chg,
                            "pct": pct,
                        })
        except Exception as e:
            print(f"Index ticker error: {e}")

        # 2. Top Trending Intraday Stocks (Gainers + Most Active Volume)
        try:
            valid_keys = []
            key_to_sym = {}
            for sym in INTRADAY_SCAN_SYMBOLS:
                ik = inst_map.get(sym)
                if ik:
                    valid_keys.append(ik)
                    key_to_sym[ik] = sym

            if valid_keys:
                sr = requests.get(
                    f"https://api.upstox.com/v2/market-quote/quotes?instrument_key={','.join(valid_keys)}",
                    headers=headers,
                    timeout=10,
                )
                if sr.status_code == 200:
                    sdata = sr.json().get("data", {})
                    for k, v in sdata.items():
                        ik = v.get("instrument_token", "")
                        sym = key_to_sym.get(ik) or str(v.get("symbol", "")).split("-")[0]
                        ohlc = v.get("ohlc", {})
                        ltp = float(v.get("last_price") or ohlc.get("close") or 0)
                        prev = float(ohlc.get("close") or ltp)
                        vol = int(v.get("volume") or 0)
                        if ltp > 0 and prev > 0 and sym:
                            pct = round(((ltp - prev) / prev) * 100, 2)
                            movers_out.append({
                                "symbol": sym,
                                "price": round(ltp, 2),
                                "pct": pct,
                                "volume": vol,
                            })
        except Exception as e:
            print(f"Stocks ticker error: {e}")

    # यदि Upstox टोकन एक्सपायर हो तो yfinance से इंडेक्स बैकअप
    if not indices_out:
        for label, ysym in [("NIFTY 50", "^NSEI"), ("BANK NIFTY", "^NSEBANK"), ("SENSEX", "^BSESN")]:
            try:
                h = yf.Ticker(ysym).history(period="2d", interval="1d")
                if len(h) >= 1:
                    ltp = float(h.iloc[-1]["Close"])
                    prev = float(h.iloc[-2]["Close"]) if len(h) >= 2 else float(h.iloc[-1]["Open"])
                    chg = round(ltp - prev, 2)
                    pct = round((chg / prev) * 100, 2) if prev else 0.0
                    indices_out.append({"name": label, "price": round(ltp, 2), "change": chg, "pct": pct})
            except Exception:
                pass

    # टॉप गेनर्स और सबसे ज़्यादा इंट्राडे वॉल्यूम वाले स्टॉक्स को मिलाकर टॉप 25 चुनें
    top_gainers = sorted(movers_out, key=lambda x: x["pct"], reverse=True)[:15]
    top_volume = sorted(movers_out, key=lambda x: x["volume"], reverse=True)[:15]
    combined = []
    seen_syms = set()
    for item in (top_gainers + top_volume):
        if item["symbol"] not in seen_syms:
            seen_syms.add(item["symbol"])
            combined.append(item)

    return {
        "nse_total": NSE_COUNT,
        "bse_total": BSE_COUNT,
        "indices": indices_out,
        "trending": combined[:25],
    }


@app.get("/api/search")
def search_stocks(q: str = Query(..., min_length=1)):
    load_upstox_instruments()
    query = q.upper().strip()
    exact = []
    starts = []
    contains = []
    for item in INSTRUMENT_LIST:
        sym = item["symbol"]
        name = item["name"].upper()
        if sym == query:
            exact.append(item)
        elif sym.startswith(query):
            starts.append(item)
        elif query in sym or query in name:
            contains.append(item)
    return {"results": (exact + starts + contains)[:30]}


@app.get("/api/stock")
def get_stock(symbol: str = Query(...), tf: str = Query("1D")):
    clean_symbol = symbol.upper().strip().replace(".NS", "").replace(".BO", "")
    upstox_data = fetch_upstox_stock(clean_symbol, tf=tf)
    if upstox_data:
        return upstox_data
    return fetch_fallback_stock(symbol, tf=tf)
