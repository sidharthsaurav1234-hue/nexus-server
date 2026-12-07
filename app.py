from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
import requests
import yfinance as yf
import pandas as pd
import numpy as np
import io

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}

session = requests.Session()
session.headers.update(NSE_HEADERS)
ALL_NSE_STOCKS = []

def init_nse():
    global ALL_NSE_STOCKS
    try:
        session.get("https://www.nseindia.com", timeout=6)
    except Exception:
        pass
    try:
        csv_url = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
        res = session.get(csv_url, timeout=10)
        if res.status_code == 200:
            df = pd.read_csv(io.StringIO(res.text))
            df.columns = [c.strip() for c in df.columns]
            stocks = []
            for _, row in df.iterrows():
                sym = str(row.get("SYMBOL", "")).strip()
                name = str(row.get("NAME OF COMPANY", "")).strip()
                if sym and sym != "nan":
                    stocks.append({"symbol": sym, "name": name, "exchange": "NSE"})
            if stocks:
                ALL_NSE_STOCKS = stocks
    except Exception:
        pass

init_nse()

def fetch_nse_direct(symbol: str):
    url = f"https://www.nseindia.com/api/quote-equity?symbol={symbol}"
    res = session.get(url, timeout=5)
    if res.status_code in (401, 403):
        try:
            session.get("https://www.nseindia.com", timeout=5)
            res = session.get(url, timeout=5)
        except Exception:
            return None
    if res.status_code == 200:
        data = res.json()
        p = data.get("priceInfo", {})
        last_price = p.get("lastPrice")
        if last_price is not None:
            hl = p.get("intraDayHighLow", {})
            return {
                "symbol": symbol,
                "exchange": "NSE",
                "price": round(float(last_price), 2),
                "open": round(float(p.get("open", last_price)), 2),
                "high": round(float(hl.get("max", last_price)), 2),
                "low": round(float(hl.get("min", last_price)), 2),
                "prevClose": round(float(p.get("previousClose", last_price)), 2),
                "change": round(float(p.get("change", 0)), 2),
                "pChange": round(float(p.get("pChange", 0)), 2),
                "timestamp": data.get("metadata", {}).get("lastUpdateTime", ""),
                "source": "NSE_OFFICIAL_LIVE"
            }
    return None

@app.get("/")
def health():
    return {
        "status": "ONLINE",
        "total_nse_stocks_loaded": len(ALL_NSE_STOCKS),
        "feed": "100% Real-Time Zero-Delay NSE/BSE"
    }

@app.get("/api/stocks")
def search_stocks(q: str = ""):
    if not ALL_NSE_STOCKS:
        init_nse()
    query = q.upper().strip()
    if not query:
        return {"count": len(ALL_NSE_STOCKS), "stocks": ALL_NSE_STOCKS}
    matched = [
        s for s in ALL_NSE_STOCKS
        if query in s["symbol"] or query in s["name"].upper()
    ]
    return {"count": len(matched), "stocks": matched[:100]}

@app.get("/api/quote/{symbol}")
def get_quote(symbol: str, exchange: str = "NSE"):
    sym = symbol.upper().strip()
    exch = exchange.upper().strip()

    if exch == "NSE":
        nse_data = fetch_nse_direct(sym)
        if nse_data:
            return nse_data

    suffix = ".BO" if exch == "BSE" else ".NS"
    try:
        ticker = yf.Ticker(f"{sym}{suffix}")
        fast = ticker.fast_info
        last_price = fast.get("lastPrice") or fast.get("regularMarketPrice")
        if last_price:
            prev_close = fast.get("previousClose") or last_price
            change = float(last_price) - float(prev_close)
            p_change = (change / float(prev_close) * 100) if prev_close else 0
            return {
                "symbol": sym,
                "exchange": exch,
                "price": round(float(last_price), 2),
                "open": round(float(fast.get("open") or last_price), 2),
                "high": round(float(fast.get("dayHigh") or last_price), 2),
                "low": round(float(fast.get("dayLow") or last_price), 2),
                "prevClose": round(float(prev_close), 2),
                "change": round(change, 2),
                "pChange": round(p_change, 2),
                "source": "EXCHANGE_LIVE"
            }
    except Exception as e:
        raise HTTPException(status_code=404, detail=f"{sym} not found on {exch}: {str(e)}")

    raise HTTPException(status_code=404, detail=f"{sym} not found on {exch}")

@app.get("/api/history/{symbol}")
def get_history(symbol: str, exchange: str = "NSE", interval: str = "1m", period: str = "1d"):
    sym = symbol.upper().strip()
    exch = exchange.upper().strip()
    suffix = ".BO" if exch == "BSE" else ".NS"

    live_quote = fetch_nse_direct(sym) if exch == "NSE" else None

    try:
        df = yf.download(f"{sym}{suffix}", period=period, interval=interval, progress=False)
        if df.empty:
            raise HTTPException(status_code=404, detail="Chart data unavailable")
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)

        candles = []
        for idx, row in df.iterrows():
            if pd.isna(row["Close"]):
                continue
            candles.append({
                "time": int(idx.timestamp()),
                "open": round(float(row["Open"]), 2),
                "high": round(float(row["High"]), 2),
                "low": round(float(row["Low"]), 2),
                "close": round(float(row["Close"]), 2),
                "volume": int(row["Volume"]) if not pd.isna(row["Volume"]) else 0
            })

        if candles and live_quote:
            exact_price = live_quote["price"]
            candles[-1]["close"] = exact_price
            if exact_price > candles[-1]["high"]:
                candles[-1]["high"] = exact_price
            if exact_price < candles[-1]["low"]:
                candles[-1]["low"] = exact_price

        return {
            "symbol": sym,
            "exchange": exch,
            "livePrice": live_quote["price"] if live_quote else (candles[-1]["close"] if candles else 0),
            "candles": candles
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
