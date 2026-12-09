"""Account snapshot reads shared by the dashboard's portfolio and NAV endpoints."""
import copy
from datetime import datetime, timedelta, timezone
import os
import threading
import time

from sqlalchemy.orm import Session

from app.database import MusePosition, PortfolioSnapshot, PositionRecord
from app.services.portfolio_fx import convert, snapshot_fx
from app.services.portfolio_snapshots import latest_snapshot

_PUBLIC_READ_CACHE_TTL_SECONDS = 15.0
_PUBLIC_READ_CACHE_LOCK = threading.Lock()
_PUBLIC_READ_CACHE: dict[tuple, tuple[float, dict]] = {}


def _is_cache_bypassed() -> bool:
    return os.getenv("APP_ENV", "development").lower() == "test"


def _compute_portfolio_cache_key(snapshot: PortfolioSnapshot, muse_rows) -> tuple:
    muse_live_fingerprint = tuple(
        (
            row.id,
            (row.symbol or "").strip().upper(),
            float(row.quantity),
            row.updated_at.isoformat() if row.updated_at else None,
        )
        for row in muse_rows
    )
    return ("portfolio", snapshot.id, muse_live_fingerprint)


def _compute_nav_history_cache_key(db: Session, snapshot: PortfolioSnapshot) -> tuple:
    snapshot_count = db.query(PortfolioSnapshot.id).filter(PortfolioSnapshot.account_id == snapshot.account_id).count()
    return ("nav_history", snapshot.id, snapshot_count)


def _get_cached_read(key: tuple | None):
    if key is None:
        return None
    now = time.monotonic()
    with _PUBLIC_READ_CACHE_LOCK:
        entry = _PUBLIC_READ_CACHE.get(key)
        if entry is None:
            return None
        if (now - entry[0]) >= _PUBLIC_READ_CACHE_TTL_SECONDS:
            _PUBLIC_READ_CACHE.pop(key, None)
            return None
    return copy.deepcopy(entry[1])


def _set_cached_read(key: tuple | None, payload: dict) -> dict:
    if key is not None:
        cached_payload = copy.deepcopy(payload)
        now = time.monotonic()
        with _PUBLIC_READ_CACHE_LOCK:
            stale_keys = [
                k for k, (ts, _) in _PUBLIC_READ_CACHE.items()
                if (now - ts) >= _PUBLIC_READ_CACHE_TTL_SECONDS or (k[0] == key[0] and k != key)
            ]
            for k in stale_keys:
                _PUBLIC_READ_CACHE.pop(k, None)
            _PUBLIC_READ_CACHE[key] = (now, cached_payload)
    return payload

def read_portfolio(db: Session) -> dict:
    """Read the personal holdings and values at the latest account snapshot."""
    snapshot = latest_snapshot(db)
    if not snapshot:
        return {"status": "empty", "message": "No snapshot data recorded yet"}

    muse_live_positions = (
        db.query(MusePosition.id, MusePosition.symbol, MusePosition.quantity, MusePosition.updated_at)
        .filter(MusePosition.mode == "live", MusePosition.quantity > 0)
        .order_by(MusePosition.id.asc())
        .all()
    )
    cache_key = None if _is_cache_bypassed() else _compute_portfolio_cache_key(snapshot, muse_live_positions)
    cached = _get_cached_read(cache_key)
    if cached is not None:
        return cached

    positions = db.query(
        PositionRecord.symbol,
        PositionRecord.currency,
        PositionRecord.quantity,
        PositionRecord.cost_price,
        PositionRecord.last_price,
        PositionRecord.market_value,
        PositionRecord.unrealized_pnl,
        PositionRecord.investment_theme,
    ).filter(PositionRecord.snapshot_id == snapshot.id).all()

    # แยกหุ้นที่ Muse ถือในโหมด LIVE ออกจากพอร์ตส่วนตัว (Sub-Ledger Two-Way Isolation)
    # เพื่อให้ตารางพอร์ตส่วนตัวและปุ่ม "ขายตาม Theme" ขายเฉพาะหุ้นส่วนตัวของเจ้าของพอร์ตเท่านั้น
    muse_live_qty_map = {}
    for mp in muse_live_positions:
        symbol = mp.symbol.strip().upper()
        muse_live_qty_map[symbol] = muse_live_qty_map.get(symbol, 0) + float(mp.quantity)

    # คำนวณอัตราแลกเปลี่ยน THB/USD จากสัดส่วนมูลค่าที่ Webull บันทึกไว้ใน Snapshot
    usd_to_thb_rate = snapshot_fx(snapshot, positions)
    thb_to_usd_rate = 1.0 / usd_to_thb_rate if usd_to_thb_rate else None

    theme_distribution = {}
    holdings = []
    total_val_usd = 0.0

    for p in positions:
        sym_upper = (p.symbol or "").strip().upper()
        raw_qty = float(p.quantity)
        muse_qty = muse_live_qty_map.get(sym_upper, 0.0)
        personal_qty = round(raw_qty - muse_qty, 6)

        # หากหุ้นตัวนี้เป็นของ Muse Live ทั้งหมด ไม่นำมาปนในพอร์ตส่วนตัวหรือปุ่มขายตาม Theme
        if personal_qty <= 1e-6:
            continue

        ratio = (personal_qty / raw_qty) if raw_qty > 0 else 1.0
        val = round(float(p.market_value) * ratio, 2)
        theme = p.investment_theme or "General"

        pnl_val = round(float(p.unrealized_pnl) * ratio, 2)
        total_cost = float(p.cost_price) * personal_qty
        pnl_pct = round((pnl_val / total_cost * 100), 2) if total_cost > 0 else 0.0

        # แปลงมูลค่าตลาดและ P&L เป็นสกุล USD เสมอ เพื่อการเปรียบเทียบและจัดเรียงที่แม่นยำ
        val_usd = convert(val, p.currency, "USD", usd_to_thb_rate)
        pnl_usd = convert(pnl_val, p.currency, "USD", usd_to_thb_rate)
        total_val_usd += val_usd or 0
        if val_usd is not None:
            theme_distribution[theme] = theme_distribution.get(theme, 0.0) + val_usd

        holdings.append({
            "symbol": p.symbol,
            "currency": p.currency,
            "quantity": personal_qty,
            "cost_price": float(p.cost_price),
            "last_price": float(p.last_price),
            "market_value": val,
            "market_value_usd": val_usd,
            "unrealized_pnl": pnl_val,
            "unrealized_pnl_usd": pnl_usd,
            "pnl_percent": pnl_pct,
            "theme": theme
        })

    # คำนวณสัดส่วน % ของแต่ละ Theme ในรูป USD
    theme_percentages = {}
    if total_val_usd > 0:
        for theme, val_usd in theme_distribution.items():
            theme_percentages[theme] = round((val_usd / total_val_usd) * 100, 2)

    def holding_total(field, target):
        values = [convert(h[field], h["currency"], target, usd_to_thb_rate) for h in holdings]
        return round(sum(values), 2) if all(v is not None for v in values) else None

    return _set_cached_read(cache_key, {
        "summary": {
            "total_market_value": holding_total("market_value", "THB"),
            "total_market_value_usd": holding_total("market_value", "USD"),
            "total_cash_balance": convert(snapshot.total_cash_balance, snapshot.currency, "THB", usd_to_thb_rate),
            "total_cash_balance_usd": convert(snapshot.total_cash_balance, snapshot.currency, "USD", usd_to_thb_rate),
            "total_unrealized_pnl": holding_total("unrealized_pnl", "THB"),
            "total_unrealized_pnl_usd": holding_total("unrealized_pnl", "USD"),
            "currency": "THB",
            "snapshot_id": snapshot.id,
            "fx_rate": usd_to_thb_rate,
            "fx_source": "snapshot_implied" if usd_to_thb_rate else "unavailable",
            "updated_at": snapshot.recorded_at.isoformat(),
            "exchange_rate": {
                "usd_to_thb": usd_to_thb_rate,
                "thb_to_usd": thb_to_usd_rate
            }
        },
        "themes": {key: round(value, 2) for key, value in theme_distribution.items()},
        "theme_percentages": theme_percentages,
        "holdings": holdings
    })

def read_nav_history(db: Session) -> dict:
    """Read daily closing snapshots and timeframe totals for the current account."""
    latest = latest_snapshot(db)
    if latest is None:
        return {"snapshots": [], "timeframes": {}}
    cache_key = None if _is_cache_bypassed() else _compute_nav_history_cache_key(db, latest)
    cached = _get_cached_read(cache_key)
    if cached is not None:
        return cached
    snaps = db.query(
        PortfolioSnapshot.id,
        PortfolioSnapshot.recorded_at,
        PortfolioSnapshot.total_market_value,
        PortfolioSnapshot.total_unrealized_pnl,
        PortfolioSnapshot.currency,
    ).filter(
        PortfolioSnapshot.account_id == latest.account_id,
        PortfolioSnapshot.recorded_at.isnot(None),
    ).order_by(PortfolioSnapshot.recorded_at.asc(), PortfolioSnapshot.id.asc()).all()

    # รวม Snapshot เป็นระดับรายวัน (Daily Closing Snapshot) โดยใช้เวลาโซน UTC+7 (เวลาไทย)
    # หากวันเดียวกันมีการกด Sync ซ้ำหลายรอบ จะคัดเลือกเฉพาะ Snapshot ล่าสุดของวันนั้น
    tz_bkk = timezone(timedelta(hours=7))
    daily_map = {}
    for s in snaps:
        # แปลงเป็นเวลาไทย UTC+7 เพื่อตัดรอบวันให้ตรงกับเวลาทำการ/ปิดตลาดไทย
        day_key = s.recorded_at.astimezone(tz_bkk).date().isoformat()
        daily_map[day_key] = s

    # เรียงลำดับตามวันที่จากอดีตไปหาปัจจุบัน
    daily_snaps = sorted(daily_map.items())

    items = []
    prev_mv = None
    for day, s in daily_snaps:
        mv = float(s.total_market_value)
        pnl = float(s.total_unrealized_pnl)
        cost_basis = mv - pnl if (mv - pnl) > 0 else mv
        pnl_pct = round((pnl / cost_basis) * 100, 2) if cost_basis > 0 else None

        diff_val = round(mv - prev_mv, 2) if prev_mv is not None else 0.0
        diff_pct = round((diff_val / prev_mv) * 100, 2) if prev_mv and prev_mv > 0 else 0.0
        prev_mv = mv

        items.append({
            "id": s.id,
            "timestamp": s.recorded_at.isoformat(),
            "date": day,
            "market_value": mv,
            "unrealized_pnl": pnl,
            "pnl_pct": pnl_pct,
            "diff_val": diff_val,
            "diff_pct": diff_pct,
            "currency": s.currency or "THB"
        })

    # คำนวณการเปลี่ยนแปลงตาม Timeframe ต่างๆ (7D, 30D, 6M, 1Y, ALL)
    if not items:
        return {"snapshots": [], "timeframes": {}}
    latest_val = items[-1]["market_value"]
    latest_time = daily_snaps[-1][1].recorded_at

    def get_timeframe_stat(days: int):
        target_date = latest_time - timedelta(days=days)
        window_snaps = [s for s in items if datetime.fromisoformat(s["timestamp"]) >= target_date]
        if not window_snaps:
            window_snaps = items
        start_snap = window_snaps[0]
        start_val = start_snap["market_value"]
        diff_amt = round(latest_val - start_val, 2)
        diff_pct = round((diff_amt / start_val) * 100, 2) if start_val > 0 else 0.0
        return {
            "start_val": start_val,
            "latest_val": latest_val,
            "diff_amount": diff_amt,
            "diff_pct": diff_pct,
            "start_date": start_snap["timestamp"],
            "data_count": len(window_snaps)
        }

    timeframes = {
        "7d": get_timeframe_stat(7),
        "30d": get_timeframe_stat(30),
        "6m": get_timeframe_stat(180),
        "1y": get_timeframe_stat(365),
        "all": {
            "start_val": items[0]["market_value"],
            "latest_val": latest_val,
            "diff_amount": round(latest_val - items[0]["market_value"], 2),
            "diff_pct": round(((latest_val - items[0]["market_value"]) / items[0]["market_value"]) * 100, 2) if items[0]["market_value"] > 0 else 0.0,
            "start_date": items[0]["timestamp"],
            "data_count": len(items)
        }
    }

    return _set_cached_read(cache_key, {
        "snapshots": items,
        "timeframes": timeframes
    })
