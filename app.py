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
LAST_MAP_LOAD = 0


def load_upstox_instruments():
    global INSTRUMENT_MAP, INSTRUMENT_LIST, LAST_MAP_LOAD
    if INSTRUMENT_MAP and (time.time() - LAST_MAP_LOAD < 43200):
        return INSTRUMENT_MAP

    urls = [
        "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz",
        "https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz",
    ]
    new_map = {}
    new_list = []
    seen = set()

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
        LAST_MAP_LOAD = time.time()
    return INSTRUMENT_MAP


def to_unix_ts(iso_str: str) -> int:
    try:
        return int(datetime.fromisoformat(iso_str).timestamp())
    except Exception:
        return int(time.time())


def fetch_upstox_stock(clean_symbol: str):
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
    try:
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
    except Exception:
        pass

    # यदि मार्केट बंद होने पर आज की इंट्राडे कैंडल खाली हों तो पिछले 5 दिनों के 15-मिनट कैंडल भरें ताकि चार्ट कभी खाली न रहे
    if len(chart_candles) < 5:
        try:
            to_d = datetime.now().strftime("%Y-%m-%d")
            from_d = (datetime.now() - timedelta(days=5)).strftime("%Y-%m-%d")
            h_intra = f"https://api.upstox.com/v2/historical-candle/{ikey}/30minute/{to_d}/{from_d}"
            hi_res = requests.get(h_intra, headers=headers, timeout=6).json()
            raw_hi = hi_res.get("data", {}).get("candles", [])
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


def fetch_fallback_stock(symbol: str):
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

    intra = ticker.history(period="2d", interval="5m")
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
        "total_instruments": len(INSTRUMENT_LIST),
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
def get_stock(symbol: str = Query(...)):
    clean_symbol = symbol.upper().strip().replace(".NS", "").replace(".BO", "")
    upstox_data = fetch_upstox_stock(clean_symbol)
    if upstox_data:
        return upstox_data
    return fetch_fallback_stock(symbol)
