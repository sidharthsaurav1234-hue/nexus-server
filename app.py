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

UPSTOX_TOKEN = os.getenv("UPSTOX_ACCESS_TOKEN", "").strip()
INSTRUMENT_MAP = {}
LAST_MAP_LOAD = 0


def load_upstox_instruments():
    """NSE और BSE के सभी सिंबल्स को Upstox instrument_key से मैप करता है"""
    global INSTRUMENT_MAP, LAST_MAP_LOAD
    if INSTRUMENT_MAP and (time.time() - LAST_MAP_LOAD < 43200):
        return INSTRUMENT_MAP

    urls = [
        "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz",
        "https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz",
    ]
    new_map = {}
    for url in urls:
        try:
            req = urllib.request.urlopen(url, timeout=15)
            raw = gzip.decompress(req.read()).decode("utf-8")
            items = json.loads(raw)
            for item in items:
                if item.get("segment") in ("NSE_EQ", "BSE_EQ") and item.get("instrument_type") in ("EQ", "BE", "SM", "A", "B", "X", "XT"):
                    sym = str(item.get("trading_symbol", "")).upper().strip()
                    ikey = item.get("instrument_key")
                    if sym and ikey:
                        # NSE को प्राथमिकता दें, फिर BSE
                        if sym not in new_map or item.get("segment") == "NSE_EQ":
                            new_map[sym] = ikey
        except Exception as e:
            print(f"Instrument load warning ({url}): {e}")

    if new_map:
        INSTRUMENT_MAP = new_map
        LAST_MAP_LOAD = time.time()
    return INSTRUMENT_MAP


def fetch_upstox_stock(clean_symbol: str):
    """Upstox API से लाइव LTP, 2-Day High/Low और 1-मिनट/5-मिनट कैंडल्स लाता है"""
    if not UPSTOX_TOKEN:
        return None

    inst_map = load_upstox_instruments()
    ikey = inst_map.get(clean_symbol)
    if not ikey:
        return None

    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {UPSTOX_TOKEN}",
    }

    # 1. लाइव कोट (LTP, OHLC, Volume)
    quote_url = f"https://api.upstox.com/v2/market-quote/quotes?instrument_key={ikey}"
    q_res = requests.get(quote_url, headers=headers, timeout=8)
    if q_res.status_code != 200:
        return None

    q_data = q_res.json().get("data", {})
    if not q_data:
        return None

    stock_info = next(iter(q_data.values()))
    ohlc = stock_info.get("ohlc", {})
    ltp = float(stock_info.get("last_price") or ohlc.get("close") or 0)
    prev_close = float(ohlc.get("close") or ltp)
    today_high = float(ohlc.get("high") or ltp)
    today_low = float(ohlc.get("low") or ltp)
    today_open = float(ohlc.get("open") or ltp)
    volume = int(stock_info.get("volume") or 0)

    if ltp <= 0:
        return None

    # 2. 2-Day High/Low के लिए पिछला डेली कैंडल
    two_day_high = today_high
    two_day_low = today_low
    try:
        to_date = datetime.now().strftime("%Y-%m-%d")
        from_date = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        hist_url = f"https://api.upstox.com/v2/historical-candle/{ikey}/day/{to_date}/{from_date}"
        h_res = requests.get(hist_url, headers=headers, timeout=6).json()
        candles = h_res.get("data", {}).get("candles", [])
        if candles:
            prev_candle = candles[0]  # [timestamp, open, high, low, close, vol, oi]
            prev_close = float(prev_candle[4])
            two_day_high = max(today_high, float(prev_candle[2]))
            two_day_low = min(today_low, float(prev_candle[3]))
    except Exception:
        pass

    # 3. इंट्राडे चार्ट के लिए 1-मिनट कैंडल्स
    chart_candles = []
    try:
        intra_url = f"https://api.upstox.com/v2/historical-candle/intraday/{ikey}/1minute"
        i_res = requests.get(intra_url, headers=headers, timeout=6).json()
        raw_intra = i_res.get("data", {}).get("candles", [])
        for c in reversed(raw_intra):
            chart_candles.append({
                "time": c[0],
                "open": float(c[1]),
                "high": float(c[2]),
                "low": float(c[3]),
                "close": float(c[4]),
                "volume": int(c[5]),
            })
    except Exception:
        pass

    change = round(ltp - prev_close, 2)
    change_pct = round((change / prev_close) * 100, 2) if prev_close else 0.0

    return {
        "status": "ok",
        "source": "UPSTOX_LIVE",
        "symbol": clean_symbol,
        "instrument_key": ikey,
        "price": ltp,
        "ltp": ltp,
        "open": today_open,
        "high": today_high,
        "low": today_low,
        "prev_close": prev_close,
        "two_day_high": round(two_day_high, 2),
        "two_day_low": round(two_day_low, 2),
        "change": change,
        "change_percent": change_pct,
        "volume": volume,
        "candles": chart_candles,
        "timestamp": datetime.now().isoformat(),
    }


def fetch_fallback_stock(symbol: str):
    """यदि Upstox में कोई सिंबल न मिले या टोकन एक्सपायर हो, तो ऑटोमैटिक बैकअप"""
    yf_sym = symbol if (symbol.endswith(".NS") or symbol.endswith(".BO")) else f"{symbol}.NS"
    ticker = yf.Ticker(yf_sym)
    hist = ticker.history(period="5d", interval="1d")
    if hist.empty and not symbol.endswith(".BO"):
        yf_sym = f"{symbol}.BO"
        ticker = yf.Ticker(yf_sym)
        hist = ticker.history(period="5d", interval="1d")

    if hist.empty:
        return {"status": "error", "message": f"Symbol {symbol} not found"}

    last_row = hist.iloc[-1]
    prev_close = float(hist.iloc[-2]["Close"]) if len(hist) >= 2 else float(last_row["Open"])
    ltp = round(float(last_row["Close"]), 2)
    today_high = round(float(last_row["High"]), 2)
    today_low = round(float(last_row["Low"]), 2)
    two_day_high = round(float(hist.tail(2)["High"].max()), 2)
    two_day_low = round(float(hist.tail(2)["Low"].min()), 2)
    change = round(ltp - prev_close, 2)
    change_pct = round((change / prev_close) * 100, 2) if prev_close else 0.0

    intra = ticker.history(period="1d", interval="5m")
    candles = []
    for idx, row in intra.iterrows():
        candles.append({
            "time": idx.isoformat(),
            "open": round(float(row["Open"]), 2),
            "high": round(float(row["High"]), 2),
            "low": round(float(row["Low"]), 2),
            "close": round(float(row["Close"]), 2),
            "volume": int(row["Volume"]),
        })

    return {
        "status": "ok",
        "source": "FALLBACK_BACKUP",
        "symbol": symbol.replace(".NS", "").replace(".BO", ""),
        "price": ltp,
        "ltp": ltp,
        "open": round(float(last_row["Open"]), 2),
        "high": today_high,
        "low": today_low,
        "prev_close": round(prev_close, 2),
        "two_day_high": two_day_high,
        "two_day_low": two_day_low,
        "change": change,
        "change_percent": change_pct,
        "volume": int(last_row["Volume"]),
        "candles": candles,
        "timestamp": datetime.now().isoformat(),
    }


@app.get("/")
@app.get("/ping")
def ping():
    return {
        "status": "alive",
        "upstox_configured": bool(UPSTOX_TOKEN),
        "timestamp": datetime.now().isoformat(),
    }


@app.get("/api/stock")
def get_stock(symbol: str = Query(..., description="NSE or BSE stock symbol")):
    clean_symbol = symbol.upper().strip().replace(".NS", "").replace(".BO", "")
    upstox_data = fetch_upstox_stock(clean_symbol)
    if upstox_data:
        return upstox_data
    return fetch_fallback_stock(symbol.upper().strip())
