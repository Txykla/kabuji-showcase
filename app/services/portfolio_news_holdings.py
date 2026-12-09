"""Read-only cached personal holdings adapter for Portfolio News V1.

Reads strictly from cached `PortfolioSnapshot`, `PositionRecord`, and active `MusePosition`
(mode='live') rows inside the local database — matching `app/routers/public.py:get_public_portfolio`
without issuing HTTP self-calls, broker API calls, external price lookups, theme writes, or ledger writes.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.database import MusePosition, PortfolioSnapshot, PositionRecord
from app.services.portfolio_fx import convert, snapshot_fx
from app.services.portfolio_snapshots import latest_snapshot


PORTFOLIO_NEWS_SOURCE = "personal_primary"
PORTFOLIO_NEWS_SOURCE_KIND = "broker_cached_personal"
DEFAULT_HOLDINGS_STALE_HOURS = 48.0
FUTURE_SKEW_TOLERANCE_SECONDS = 300  # 5 minutes tolerance for wall-clock jitter


def _aware_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None or not isinstance(dt, datetime):
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _finite_number(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return num


def _check_single_account_invariant(db: Session) -> Tuple[str, Optional[str]]:
    """Verify cached personal snapshots come from a single non-corrupt broker account.

    Returns `(status, account_id_or_none)` where `status` is one of:
    `'ok'`, `'no_snapshot'`, `'ambiguous_account'`, `'corrupt_snapshot'`.
    Never returns raw account IDs to external callers.
    """
    rows = db.query(PortfolioSnapshot.account_id).distinct().all()
    if not rows:
        return "no_snapshot", None

    accounts = set()
    for row in rows:
        acc = (row[0] or "").strip() if row else ""
        if not acc:
            return "corrupt_snapshot", None
        accounts.add(acc)

    if len(accounts) > 1:
        return "ambiguous_account", None
    return "ok", next(iter(accounts))


def _evaluate_snapshot(
    db: Session,
    snapshot: PortfolioSnapshot,
    *,
    now_utc: datetime,
    stale_hours: float,
) -> Dict[str, Any]:
    """Compute sanitized read-only holdings summary & positions for a specific snapshot."""
    captured_iso = now_utc.isoformat()
    recorded_at = _aware_utc(snapshot.recorded_at)
    if recorded_at is None:
        return {
            "source": PORTFOLIO_NEWS_SOURCE,
            "source_kind": PORTFOLIO_NEWS_SOURCE_KIND,
            "state": "holdings_unavailable",
            "freshness": "corrupt",
            "reason": "corrupt_snapshot",
            "snapshot_id": str(snapshot.id),
            "holdings_as_of": None,
            "captured_at": captured_iso,
            "age_hours": None,
            "stale_threshold_hours": stale_hours,
            "positions": [],
            "summary": None,
        }

    total_mv = _finite_number(snapshot.total_market_value)
    total_cash = _finite_number(snapshot.total_cash_balance)
    total_pnl = _finite_number(snapshot.total_unrealized_pnl)
    snap_currency = (snapshot.currency or "").strip().upper()
    if (
        total_mv is None
        or total_cash is None
        or total_pnl is None
        or total_mv < 0
        or not snap_currency
    ):
        return {
            "source": PORTFOLIO_NEWS_SOURCE,
            "source_kind": PORTFOLIO_NEWS_SOURCE_KIND,
            "state": "holdings_unavailable",
            "freshness": "corrupt",
            "reason": "corrupt_snapshot",
            "snapshot_id": str(snapshot.id),
            "holdings_as_of": recorded_at.isoformat(),
            "captured_at": captured_iso,
            "age_hours": None,
            "stale_threshold_hours": stale_hours,
            "positions": [],
            "summary": None,
        }

    age_seconds = (now_utc - recorded_at).total_seconds()
    age_hours = round(max(0.0, age_seconds) / 3600.0, 2)
    if recorded_at > now_utc + timedelta(seconds=FUTURE_SKEW_TOLERANCE_SECONDS):
        return {
            "source": PORTFOLIO_NEWS_SOURCE,
            "source_kind": PORTFOLIO_NEWS_SOURCE_KIND,
            "state": "holdings_unavailable",
            "freshness": "future",
            "reason": "future_timestamp",
            "snapshot_id": str(snapshot.id),
            "holdings_as_of": recorded_at.isoformat(),
            "captured_at": captured_iso,
            "age_hours": None,
            "stale_threshold_hours": stale_hours,
            "positions": [],
            "summary": None,
        }

    # Strict relational lookup bound exclusively to `snapshot.id`
    positions = (
        db.query(PositionRecord)
        .filter(PositionRecord.snapshot_id == snapshot.id)
        .order_by(PositionRecord.id.asc())
        .all()
    )
    for p in positions:
        sym = (p.symbol or "").strip().upper()
        cur = (p.currency or "").strip().upper()
        qty = _finite_number(p.quantity)
        cost = _finite_number(p.cost_price)
        last_px = _finite_number(p.last_price)
        mv = _finite_number(p.market_value)
        pnl = _finite_number(p.unrealized_pnl)
        if (
            not sym
            or len(sym) > 20
            or not cur
            or qty is None
            or qty < 0
            or cost is None
            or cost < 0
            or last_px is None
            or last_px < 0
            or mv is None
            or pnl is None
        ):
            return {
                "source": PORTFOLIO_NEWS_SOURCE,
                "source_kind": PORTFOLIO_NEWS_SOURCE_KIND,
                "state": "holdings_unavailable",
                "freshness": "corrupt",
                "reason": "corrupt_snapshot",
                "snapshot_id": str(snapshot.id),
                "holdings_as_of": recorded_at.isoformat(),
                "captured_at": captured_iso,
                "age_hours": None,
                "stale_threshold_hours": stale_hours,
                "positions": [],
                "summary": None,
            }

    # Subtract Muse LIVE positions cleanly (exact parity with `public.py:get_public_portfolio`)
    muse_live_positions = (
        db.query(MusePosition)
        .filter(MusePosition.mode == "live", MusePosition.quantity > 0)
        .all()
    )
    muse_live_qty_map: Dict[str, float] = {}
    for mp in muse_live_positions:
        sym = (mp.symbol or "").strip().upper()
        mqty = _finite_number(mp.quantity)
        if not sym or mqty is None or mqty < 0:
            continue
        muse_live_qty_map[sym] = muse_live_qty_map.get(sym, 0.0) + mqty

    usd_to_thb_rate = snapshot_fx(snapshot, positions)
    if usd_to_thb_rate is not None and not math.isfinite(usd_to_thb_rate):
        usd_to_thb_rate = None

    personal_rows: List[Dict[str, Any]] = []
    by_symbol: Dict[str, Dict[str, Any]] = {}
    for p in positions:
        sym_upper = (p.symbol or "").strip().upper()
        raw_qty = float(p.quantity)
        muse_qty = muse_live_qty_map.get(sym_upper, 0.0)
        personal_qty = round(raw_qty - muse_qty, 6)
        if personal_qty <= 1e-6:
            continue

        ratio = (personal_qty / raw_qty) if raw_qty > 0 else 1.0
        val = round(float(p.market_value) * ratio, 2)
        cur_upper = (p.currency or "USD").strip().upper()
        val_usd = convert(val, cur_upper, "USD", usd_to_thb_rate)
        if val_usd is not None and not math.isfinite(val_usd):
            val_usd = None

        if sym_upper in by_symbol:
            existing = by_symbol[sym_upper]
            existing["quantity"] = round(existing["quantity"] + personal_qty, 6)
            if existing["_val_usd"] is not None and val_usd is not None:
                existing["_val_usd"] = round(existing["_val_usd"] + val_usd, 6)
            else:
                existing["_val_usd"] = None
        else:
            entry = {
                "symbol": sym_upper,
                "quantity": personal_qty,
                "currency": cur_upper,
                "weight_pct": None,
                "_val_usd": val_usd,
            }
            by_symbol[sym_upper] = entry
            personal_rows.append(entry)

    all_usd_known = all(item["_val_usd"] is not None for item in personal_rows)
    if personal_rows:
        total_personal_usd = (
            round(sum(float(item["_val_usd"]) for item in personal_rows), 2)
            if all_usd_known
            else None
        )
    else:
        total_personal_usd = 0.0

    positions_out: List[Dict[str, Any]] = []
    for item in personal_rows:
        v_usd = item["_val_usd"]
        weight_pct = None
        if (
            v_usd is not None
            and total_personal_usd is not None
            and total_personal_usd > 0
            and math.isfinite(total_personal_usd)
        ):
            w = round((float(v_usd) / total_personal_usd) * 100.0, 2)
            if math.isfinite(w):
                weight_pct = w
        positions_out.append(
            {
                "symbol": item["symbol"],
                "quantity": item["quantity"],
                "currency": item["currency"],
                "weight_pct": weight_pct,
            }
        )

    cash_usd = convert(total_cash, snap_currency, "USD", usd_to_thb_rate)
    if cash_usd is not None:
        if not math.isfinite(cash_usd):
            cash_usd = None
        else:
            cash_usd = round(cash_usd, 2)

    freshness = "stale" if age_hours > stale_hours else "fresh"
    state = "empty_holdings" if len(positions_out) == 0 else "ready"
    reason = None
    if state == "empty_holdings":
        reason = "no_personal_positions"
    elif freshness == "stale":
        reason = "stale_snapshot"

    return {
        "source": PORTFOLIO_NEWS_SOURCE,
        "source_kind": PORTFOLIO_NEWS_SOURCE_KIND,
        "state": state,
        "freshness": freshness,
        "reason": reason,
        "snapshot_id": str(snapshot.id),
        "holdings_as_of": recorded_at.isoformat(),
        "captured_at": captured_iso,
        "age_hours": age_hours,
        "stale_threshold_hours": stale_hours,
        "positions": positions_out,
        "summary": {
            "market_value_usd": total_personal_usd,
            "cash_usd": cash_usd,
            "fx_rate": round(usd_to_thb_rate, 6) if usd_to_thb_rate is not None else None,
            "fx_as_of": recorded_at.isoformat() if usd_to_thb_rate is not None else None,
            "positions_count": len(positions_out),
        },
    }


def get_cached_personal_holdings(
    db: Session,
    *,
    now: Optional[datetime] = None,
    stale_after_hours: Optional[float] = None,
) -> Dict[str, Any]:
    """Read the latest cached personal holdings snapshot cleanly in one read transaction.

    Strictly read-only: performs zero SQL writes, zero broker API calls, and omits
    account_id, cost basis, broker identifiers, credentials, and trade history.
    """
    now_utc = _aware_utc(now) or datetime.now(timezone.utc)
    stale_hours = DEFAULT_HOLDINGS_STALE_HOURS if stale_after_hours is None else float(stale_after_hours)
    captured_iso = now_utc.isoformat()

    inv_status, only_account = _check_single_account_invariant(db)
    if inv_status != "ok":
        freshness = "corrupt" if inv_status == "corrupt_snapshot" else "unavailable"
        return {
            "source": PORTFOLIO_NEWS_SOURCE,
            "source_kind": PORTFOLIO_NEWS_SOURCE_KIND,
            "state": "holdings_unavailable",
            "freshness": freshness,
            "reason": inv_status,
            "snapshot_id": None,
            "holdings_as_of": None,
            "captured_at": captured_iso,
            "age_hours": None,
            "stale_threshold_hours": stale_hours,
            "positions": [],
            "summary": None,
        }

    snapshot = latest_snapshot(db)
    if snapshot is None:
        return {
            "source": PORTFOLIO_NEWS_SOURCE,
            "source_kind": PORTFOLIO_NEWS_SOURCE_KIND,
            "state": "holdings_unavailable",
            "freshness": "unavailable",
            "reason": "no_snapshot",
            "snapshot_id": None,
            "holdings_as_of": None,
            "captured_at": captured_iso,
            "age_hours": None,
            "stale_threshold_hours": stale_hours,
            "positions": [],
            "summary": None,
        }
    if (snapshot.account_id or "").strip() != only_account:
        return {
            "source": PORTFOLIO_NEWS_SOURCE,
            "source_kind": PORTFOLIO_NEWS_SOURCE_KIND,
            "state": "holdings_unavailable",
            "freshness": "unavailable",
            "reason": "ambiguous_account",
            "snapshot_id": None,
            "holdings_as_of": None,
            "captured_at": captured_iso,
            "age_hours": None,
            "stale_threshold_hours": stale_hours,
            "positions": [],
            "summary": None,
        }

    return _evaluate_snapshot(db, snapshot, now_utc=now_utc, stale_hours=stale_hours)


def get_personal_holdings_for_snapshot(
    db: Session,
    snapshot_id: int,
    *,
    now: Optional[datetime] = None,
    stale_after_hours: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Read a specific cached personal snapshot by ID while still enforcing single-account invariant."""
    now_utc = _aware_utc(now) or datetime.now(timezone.utc)
    stale_hours = DEFAULT_HOLDINGS_STALE_HOURS if stale_after_hours is None else float(stale_after_hours)
    captured_iso = now_utc.isoformat()

    inv_status, only_account = _check_single_account_invariant(db)
    if inv_status != "ok":
        freshness = "corrupt" if inv_status == "corrupt_snapshot" else "unavailable"
        return {
            "source": PORTFOLIO_NEWS_SOURCE,
            "source_kind": PORTFOLIO_NEWS_SOURCE_KIND,
            "state": "holdings_unavailable",
            "freshness": freshness,
            "reason": inv_status,
            "snapshot_id": None,
            "holdings_as_of": None,
            "captured_at": captured_iso,
            "age_hours": None,
            "stale_threshold_hours": stale_hours,
            "positions": [],
            "summary": None,
        }

    snapshot = db.query(PortfolioSnapshot).filter(PortfolioSnapshot.id == snapshot_id).first()
    if snapshot is None:
        return None
    if (snapshot.account_id or "").strip() != only_account:
        return {
            "source": PORTFOLIO_NEWS_SOURCE,
            "source_kind": PORTFOLIO_NEWS_SOURCE_KIND,
            "state": "holdings_unavailable",
            "freshness": "unavailable",
            "reason": "ambiguous_account",
            "snapshot_id": None,
            "holdings_as_of": None,
            "captured_at": captured_iso,
            "age_hours": None,
            "stale_threshold_hours": stale_hours,
            "positions": [],
            "summary": None,
        }
    return _evaluate_snapshot(db, snapshot, now_utc=now_utc, stale_hours=stale_hours)
