
from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
import yfinance as yf
import pandas as pd
import requests
import io
import time

app = FastAPI(title="Nexus Alpha Pro Live Server")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

MASTER_STOCKS_CACHE = []
LAST_STOCKS_FETCH = 0

def load_all_indian_stocks():
    global MASTER_STOCKS_CACHE, LAST_STOCKS_FETCH
    if MASTER_STOCKS_CACHE and (time.time() - LAST_STOCKS_FETCH < 43200):
        return MASTER_STOCKS_CACHE

    stocks_map = {}

    # Source 1: Official NSE Equity Archive
    try:
        session = requests.Session()
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Accept": "text/csv,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Referer": "https://www.nseindia.com/"
        }
        session.get("https://www.nseindia.com", headers=headers, timeout=5)
        res = session.get("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv", headers=headers, timeout=10)
        if res.status_code == 200 and "SYMBOL" in res.text:
            df = pd.read_csv(io.StringIO(res.text))
            for _, row in df.iterrows():
                sym = str(row.get("SYMBOL", "")).strip().upper()
                name = str(row.get("NAME OF COMPANY", sym)).strip()
                if sym and sym != "NAN":
                    stocks_map[sym] = {"symbol": sym, "name": name, "exchange": "NSE"}
    except Exception:
        pass

    # Source 2: Public NSE-BSE Equity Mirror Fallback (Ensures 2,200+ stocks)
    if len(stocks_map) < 500:
        try:
            ind_mirror = "https://raw.githubusercontent.com/akashgarg07/NSE-Stock-List/main/EQUITY_L.csv"
            r2 = requests.get(ind_mirror, timeout=8)
            if r2.status_code == 200 and "SYMBOL" in r2.text:
                df2 = pd.read_csv(io.StringIO(r2.text))
                for _, row in df2.iterrows():
                    sym = str(row.get("SYMBOL", "")).strip().upper()
                    name = str(row.get("NAME OF COMPANY", sym)).strip()
                    if sym and sym != "NAN" and sym not in stocks_map:
                        stocks_map[sym] = {"symbol": sym, "name": name, "exchange": "NSE"}
        except Exception:
            pass

    if stocks_map:
        MASTER_STOCKS_CACHE = list(stocks_map.values())
        LAST_STOCKS_FETCH = time.time()

    return MASTER_STOCKS_CACHE

@app.get("/")
@app.get("/ping")
def ping():
    return {"status": "online", "service": "nexus-live-server", "ts": int(time.time())}

@app.get("/api/stocks")
def get_all_stocks():
    return load_all_indian_stocks()

@app.get("/api/stock")
def get_live_stock(
    symbol: str = Query("SUZLON"),
    exchange: str = Query("NSE"),
    interval: str = Query("5m")
):
    sym = symbol.strip().upper().replace(".NS", "").replace(".BO", "")
    exch = exchange.strip().upper()
    suffix = ".BO" if exch == "BSE" else ".NS"

    period_map = {
        "1m": "1d",
        "5m": "5d",
        "15m": "5d",
        "1h": "1mo",
        "1d": "6mo"
    }
    yf_interval = interval if interval in period_map else "5m"
    yf_period = period_map[yf_interval]

    try:
        ticker = yf.Ticker(f"{sym}{suffix}")
        hist = ticker.history(period=yf_period, interval=yf_interval, prepost=False)

        if hist.empty and suffix == ".NS":
            exch = "BSE"
            ticker = yf.Ticker(f"{sym}.BO")
            hist = ticker.history(period=yf_period, interval=yf_interval, prepost=False)

        if hist.empty:
            return {"error": f"No exchange data for {sym}", "price": 0}

        candles = []
        for ts, row in hist.iterrows():
            candles.append({
                "time": int(ts.timestamp()),
                "open": round(float(row["Open"]), 2),
                "high": round(float(row["High"]), 2),
                "low": round(float(row["Low"]), 2),
                "close": round(float(row["Close"]), 2),
                "volume": int(row.get("Volume", 0))
            })

        last_price = round(float(hist.iloc[-1]["Close"]), 2)
        open_price = round(float(hist.iloc[0]["Open"]), 2)

        daily = ticker.history(period="5d", interval="1d")
        if len(daily) >= 2:
            prev_close = round(float(daily.iloc[-2]["Close"]), 2)
            today_open = round(float(daily.iloc[-1]["Open"]), 2)
        else:
            prev_close = open_price
            today_open = open_price

        return {
            "symbol": sym,
            "exchange": exch,
            "price": last_price,
            "open": today_open,
            "prev_close": prev_close,
            "candles": candles[-120:]
        }
    except Exception as e:
        return {"error": str(e), "price": 0}
