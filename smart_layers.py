import time
from datetime import datetime, timezone
import yfinance as yf

# Simple in-memory caches so Render stays fast
_FUND_CACHE = {}
_NEWS_CACHE = {}

FUND_TTL_SEC = 24 * 3600   # 24 hours
NEWS_TTL_SEC = 30 * 60     # 30 minutes


def _to_yf_symbol(symbol: str, exchange: str = "NSE") -> str:
    s = (symbol or "").strip().upper()
    if s.endswith(".NS") or s.endswith(".BO"):
        return s
    # Skip F&O / index symbols cleanly
    if " " in s or s.startswith("^"):
        return ""
    suffix = ".BO" if (exchange or "").upper() == "BSE" else ".NS"
    return f"{s}{suffix}"


def get_fundamental_health(symbol: str, exchange: str = "NSE") -> dict:
    yf_sym = _to_yf_symbol(symbol, exchange)
    if not yf_sym:
        return {"status": "WAIT", "label": "N/A", "detail": "Equity stock only", "score": 0}

    now = time.time()
    cached = _FUND_CACHE.get(yf_sym)
    if cached and (now - cached["ts"]) < FUND_TTL_SEC:
        return cached["data"]

    try:
        info = yf.Ticker(yf_sym).info or {}
        roe = info.get("returnOnEquity")
        debt_to_eq = info.get("debtToEquity")
        profit_margin = info.get("profitMargins")
        rev_growth = info.get("revenueGrowth")

        score = 0
        notes = []

        if roe is not None:
            roe_pct = round(roe * 100, 1)
            if roe_pct >= 12:
                score += 1
            notes.append(f"ROE {roe_pct}%")

        if debt_to_eq is not None:
            dte = round(debt_to_eq, 1)
            if dte <= 100:
                score += 1
            notes.append(f"D/E {dte}")

        if profit_margin is not None:
            pm_pct = round(profit_margin * 100, 1)
            if pm_pct >= 5:
                score += 1
            notes.append(f"PM {pm_pct}%")

        if rev_growth is not None:
            rg_pct = round(rev_growth * 100, 1)
            if rg_pct > 0:
                score += 1
            notes.append(f"Rev {rg_pct:+}%")

        if not notes:
            data = {"status": "WAIT", "label": "NO DATA", "detail": "Fundamentals unavailable", "score": 0}
        elif score >= 3:
            data = {"status": "PASS", "label": "STRONG", "detail": " • ".join(notes[:3]), "score": score}
        elif score == 2:
            data = {"status": "WAIT", "label": "AVG", "detail": " • ".join(notes[:3]), "score": score}
        else:
            data = {"status": "RISK", "label": "WEAK", "detail": " • ".join(notes[:3]), "score": score}
    except Exception:
        data = {"status": "WAIT", "label": "MANUAL", "detail": "Check balance sheet", "score": 0}

    _FUND_CACHE[yf_sym] = {"ts": now, "data": data}
    return data


def get_news_and_earnings(symbol: str, exchange: str = "NSE") -> dict:
    yf_sym = _to_yf_symbol(symbol, exchange)
    if not yf_sym:
        return {"status": "WAIT", "label": "N/A", "detail": "No event feed", "headlines": []}

    now = time.time()
    cached = _NEWS_CACHE.get(yf_sym)
    if cached and (now - cached["ts"]) < NEWS_TTL_SEC:
        return cached["data"]

    try:
        tk = yf.Ticker(yf_sym)
        # 1. Upcoming earnings check (next 3 days)
        earnings_alert = ""
        try:
            cal = tk.calendar
            if isinstance(cal, dict) and cal.get("Earnings Date"):
                ed = cal["Earnings Date"][0]
                if hasattr(ed, "year"):
                    ed_dt = datetime(ed.year, ed.month, ed.day, tzinfo=timezone.utc)
                    days_left = (ed_dt - datetime.now(timezone.utc)).days
                    if 0 <= days_left <= 3:
                        earnings_alert = f"Earnings in {days_left}d"
        except Exception:
            pass

        # 2. Recent headlines
        raw_news = tk.news or []
        headlines = []
        for item in raw_news[:3]:
            title = item.get("title") or (item.get("content") or {}).get("title")
            if title:
                headlines.append(title)

        if earnings_alert:
            data = {"status": "RISK", "label": "EVENT", "detail": earnings_alert, "headlines": headlines}
        elif headlines:
            data = {"status": "PASS", "label": "CLEAR", "detail": f"{len(headlines)} recent headlines", "headlines": headlines}
        else:
            data = {"status": "PASS", "label": "CLEAR", "detail": "No major alert found", "headlines": []}
    except Exception:
        data = {"status": "WAIT", "label": "MANUAL", "detail": "Check NSE news", "headlines": []}

    _NEWS_CACHE[yf_sym] = {"ts": now, "data": data}
    return data
