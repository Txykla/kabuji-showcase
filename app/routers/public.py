import json
import math
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth import verify_owner_read_or_human_auth
from app.database import OrderHistory, PositionRecord, SessionLocal
from app.services.account_overview import read_nav_history, read_portfolio
from app.services.agent_live_orders import list_recent_live_orders
from app.services.portfolio_snapshots import latest_snapshot

router = APIRouter(prefix="/api/v1/public", tags=["Public Read-Only"])

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

@router.get("/ai-live-orders", dependencies=[Depends(verify_owner_read_or_human_auth)])
def get_ai_live_orders(db: Session = Depends(get_db)):
    """Read the owner's main LIVE order history without calling the broker."""
    return {"status": "success", "orders": list_recent_live_orders(db)}

@router.get("/portfolio", dependencies=[Depends(verify_owner_read_or_human_auth)])
def get_public_portfolio(db: Session = Depends(get_db)):
    return read_portfolio(db)


@router.get("/nav-history", dependencies=[Depends(verify_owner_read_or_human_auth)])
def get_nav_history(db: Session = Depends(get_db)):
    return read_nav_history(db)

@router.get("/trade-markers/{symbol}", dependencies=[Depends(verify_owner_read_or_human_auth)])
def get_symbol_trade_markers(symbol: str, db: Session = Depends(get_db)):
    orders = db.query(OrderHistory).filter(OrderHistory.symbol == symbol.upper()).all()
    return [
        {
            "time": o.executed_at.isoformat(),
            "side": o.side,
            "price": float(o.price) if o.price else 0.0,
            "quantity": float(o.quantity)
        } for o in orders
    ]


@router.get("/quote", dependencies=[Depends(verify_owner_read_or_human_auth)])
def get_quote(symbol: str, db: Session = Depends(get_db)):
    sym = (symbol or "").strip().upper()
    if not sym:
        return {"status": "error", "message": "Symbol is required"}

    # 1. First check if it is in our current holdings snapshot
    snapshot = latest_snapshot(db)
    if snapshot:
        pos = db.query(PositionRecord).filter(
            PositionRecord.snapshot_id == snapshot.id,
            PositionRecord.symbol == sym
        ).first()
        if pos and pos.last_price and float(pos.last_price) > 0:
            return {
                "status": "success",
                "symbol": sym,
                "price": round(float(pos.last_price), 4),
                "currency": pos.currency or "USD",
                "name": pos.symbol,
                "source": "holdings"
            }

    # 2. Try fetching from Yahoo Finance chart API
    candidates = [sym]
    # If it is a Thai DR like RKLB23, also try underlying ticker RKLB
    dr_match = re.match(r"^([A-Z]+)\d{2}[A-Z]?$", sym)
    if dr_match:
        candidates.append(dr_match.group(1))

    for target_sym in candidates:
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{target_sym}"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            with urllib.request.urlopen(req, timeout=4) as resp:
                data = json.loads(resp.read().decode())
                chart = data.get("chart", {})
                results = chart.get("result")
                if results and len(results) > 0:
                    meta = results[0].get("meta", {})
                    price = meta.get("regularMarketPrice")
                    currency = meta.get("currency", "USD")
                    prev_close = meta.get("chartPreviousClose")
                    effective_price = price if (price is not None and price > 0) else prev_close
                    if effective_price is not None:
                        return {
                            "status": "success",
                            "symbol": sym,
                            "price": round(float(effective_price), 4),
                            "currency": currency,
                            "name": meta.get("shortName") or sym,
                            "source": "market"
                        }
        except Exception as e:
            pass

    return {
        "status": "not_found",
        "symbol": sym,
        "message": f"Could not find market price for {sym}"
    }


_LEADERS_CACHE = {
    "data": None,
    "timestamp": 0
}

@router.get("/performance-leaders", dependencies=[Depends(verify_owner_read_or_human_auth)])
def get_performance_leaders(db: Session = Depends(get_db)):
    global _LEADERS_CACHE
    now_epoch = time.time()
    
    portfolio = read_portfolio(db)
    if "summary" not in portfolio:
        return {"status": "empty", "timeframes": {}}
    summary = portfolio["summary"]
    pos_list = portfolio["holdings"]
    # Invalidate on a new snapshot or a changed personal/AI sub-ledger split.
    cache_key = (summary["snapshot_id"], tuple((p["symbol"], p["quantity"], p["theme"]) for p in pos_list))
    if (_LEADERS_CACHE.get("key") == cache_key and _LEADERS_CACHE["data"]
            and now_epoch - _LEADERS_CACHE["timestamp"] < 300):
        return _LEADERS_CACHE["data"]

    def fetch_chart(item):
        sym = item["symbol"]
        target = sym
        dr_m = re.match(r"^([A-Z]+)\d{2}[A-Z]?$", sym)
        if dr_m:
            target = dr_m.group(1)
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{target}?range=1y&interval=1d"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        try:
            with urllib.request.urlopen(req, timeout=4) as r:
                d = json.loads(r.read().decode())
                res = d["chart"]["result"][0]
                meta = res.get("meta", {})
                timestamps = res.get("timestamp", [])
                closes = res.get("indicators", {}).get("quote", [{}])[0].get("close", [])
                return sym, {"meta": meta, "timestamps": timestamps, "closes": closes}
        except Exception:
            return sym, None

    with ThreadPoolExecutor(max_workers=10) as ex:
        charts = dict(ex.map(fetch_chart, pos_list))

    def sparkline(symbol):
        chart = charts.get(symbol) or {}
        points = [(ts, close) for ts, close in zip(chart.get("timestamps", []), chart.get("closes", []))
                  if close is not None and math.isfinite(float(close)) and float(close) > 0]
        if not points:
            return []
        cutoff = points[-1][0] - 7 * 86400
        return [{"timestamp": ts, "close": float(close)} for ts, close in points if ts >= cutoff]

    def get_start_price(chart_data, days_back):
        if not chart_data:
            return None
        timestamps = chart_data.get("timestamps", [])
        closes = chart_data.get("closes", [])
        if not timestamps or not closes:
            return None
        valid_closes = [c for c in closes if c is not None]
        if not valid_closes:
            return None
        if days_back == 1:
            # สำหรับ 1D: ใช้ราคาปิดของวันก่อนหน้า (Yesterday / Previous Trading Session Close)
            # กรณีวันเสาร์-อาทิตย์-จันทร์ valid_closes[-1] จะเป็นศุกร์ และ valid_closes[-2] จะเป็นพฤหัสบดี
            if len(valid_closes) >= 2:
                return float(valid_closes[-2])
            return float(valid_closes[-1])

        now_ts = timestamps[-1]
        target_ts = now_ts - (days_back * 86400)
        idx = 0
        for i, ts in enumerate(timestamps):
            if ts <= target_ts:
                idx = i
            else:
                break
        c = closes[idx]
        while c is None and idx < len(closes) - 1:
            idx += 1
            c = closes[idx]
        return float(c) if c else float(valid_closes[0])

    tf_specs = [
        ("1d", 1, "วันนี้"),
        ("1w", 7, "สัปดาห์นี้"),
        ("1m", 30, "1 เดือน"),
        ("3m", 90, "3 เดือน"),
        ("1y", 365, "1 ปี"),
    ]

    def aggregate_themes(stocks):
        groups = {}
        for stock in stocks:
            groups.setdefault(stock["theme"], []).append(stock)
        results = []
        for theme, items in groups.items():
            complete = all(s["market_value_usd"] is not None and s["unrealized_pnl_usd"] is not None for s in items)
            value = sum(s["market_value_usd"] for s in items) if complete else None
            change = sum(s["unrealized_pnl_usd"] for s in items) if complete else None
            start = value - change if complete else 0
            results.append({"theme": theme, "stock_count": len(items),
                            "market_value_usd": round(value, 2) if complete else None,
                            "unrealized_pnl_usd": round(change, 2) if complete else None,
                            "pnl_percent": round(change / start * 100, 2) if complete and start > 0 else None})
        return results

    def ranked(items, reverse):
        return sorted((item for item in items if item["pnl_percent"] is not None),
                      key=lambda item: item["pnl_percent"], reverse=reverse)[:3]

    timeframes = {}

    for tf_key, days_back, tf_name in tf_specs:
        stock_stats = []
        for item in pos_list:
            chart = charts.get(item["symbol"])
            if chart:
                closes = [c for c in chart.get("closes", []) if c is not None]
                if days_back == 1:
                    # สำหรับ 1D ใช้ราคาปิดของเซสชันล่าสุด (เช่น วันศุกร์) เทียบกับวันก่อนหน้า
                    cur_px = closes[-1] if closes else item["last_price"]
                else:
                    cur_px = chart.get("meta", {}).get("regularMarketPrice") or (closes[-1] if closes else item["last_price"])
                start_px = get_start_price(chart, days_back)
                if start_px and start_px > 0:
                    pct = round(((cur_px - start_px) / start_px) * 100, 2)
                    diff_usd = round(item["market_value_usd"] - (item["market_value_usd"] / (1 + pct / 100)), 2) if item["market_value_usd"] is not None and (1 + pct / 100) > 0 else None
                else:
                    pct = None
                    diff_usd = None
            else:
                pct = None
                diff_usd = None
            stock_stats.append({
                "symbol": item["symbol"],
                "theme": item["theme"],
                "price": item["last_price"],
                "currency": item["currency"],
                "sparkline_7d": sparkline(item["symbol"]),
                "pnl_percent": pct,
                "unrealized_pnl_usd": diff_usd,
                "market_value_usd": item["market_value_usd"]
            })

        theme_stats = aggregate_themes(stock_stats)

        timeframes[tf_key] = {
            "label": tf_name,
            "stocks": stock_stats,
            "themes": theme_stats,
            "top_stock_gainers": ranked(stock_stats, True),
            "top_stock_losers": ranked(stock_stats, False),
            "top_theme_gainers": ranked(theme_stats, True),
            "top_theme_losers": ranked(theme_stats, False)
        }

    # ALL timeframe (All-time unrealized from purchase price)
    all_stocks = [{
        "symbol": item["symbol"],
        "theme": item["theme"],
        "price": item["last_price"],
        "currency": item["currency"],
        "sparkline_7d": sparkline(item["symbol"]),
        "pnl_percent": item["pnl_percent"],
        "unrealized_pnl_usd": item["unrealized_pnl_usd"],
        "market_value_usd": item["market_value_usd"]
    } for item in pos_list]

    theme_all_stats = aggregate_themes(all_stocks)

    timeframes["all"] = {
        "label": "สะสม (All-Time)",
        "stocks": all_stocks,
        "themes": theme_all_stats,
        "top_stock_gainers": ranked(all_stocks, True),
        "top_stock_losers": ranked(all_stocks, False),
        "top_theme_gainers": ranked(theme_all_stats, True),
        "top_theme_losers": ranked(theme_all_stats, False)
    }

    result = {
        "status": "success",
        "timeframes": timeframes,
        "snapshot_id": summary["snapshot_id"],
        "fx_rate": summary["fx_rate"],
        "cached_at": datetime.now(timezone.utc).isoformat()
    }
    _LEADERS_CACHE = {
        "data": result,
        "key": cache_key,
        "timestamp": now_epoch
    }
    return result
