"""DB-Derived Daily Briefing Service for Personal Alpha Research Journal.

Synthesizes daily operational, research, decision, freshness, and paper order metrics
strictly from the database, accompanied by verifiable evidence links.
"""

from datetime import date, datetime, time, timezone
import json
import re
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.database import MuseOrder, MusePosition, ResearchDecision, ResearchRun
from app.schemas.research_journal import Validation
from app.services.data_freshness import evaluate_portfolio_freshness
from app.services.trading_calendar import (
    classify_run_schedule,
    get_market_session,
    is_nyse_holiday,
)

_DATE_REGEX = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_briefing_date(date_str: Optional[str] = None) -> date:
    """Parse or resolve the target date for the daily briefing.

    If date_str is provided, it must be YYYY-MM-DD.
    If date_str is omitted, returns the current date in US Eastern Time.
    """
    if date_str is not None:
        if not _DATE_REGEX.match(date_str):
            raise Validation(f"Invalid date format '{date_str}', expected YYYY-MM-DD")
        try:
            return datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError as err:
            raise Validation(f"Invalid calendar date '{date_str}': {err}")

    # Default to current US Eastern date
    try:
        eastern_now = datetime.now(ZoneInfo("America/New_York"))
        return eastern_now.date()
    except Exception:
        return datetime.now(timezone.utc).date()


def generate_daily_briefing(
    db: Session,
    portfolio: str,
    date_str: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate a fully DB-derived daily briefing for a portfolio on a given date.

    Invariants:
    1. Zero hallucination: all metrics, counts, and summaries are derived from DB rows.
    2. Tenant isolation: strictly filtered by portfolio.
    3. Paper-only: only paper mode orders are referenced.
    4. Evidence provenance: every key entity is linked in evidence_links.
    """
    if not portfolio or not portfolio.strip():
        raise Validation("portfolio parameter is required")
    portfolio = portfolio.strip()

    target_date = parse_briefing_date(date_str)
    date_formatted = target_date.strftime("%Y-%m-%d")

    start_dt = datetime.combine(target_date, time.min).replace(tzinfo=timezone.utc)
    end_dt = datetime.combine(target_date, time.max).replace(tzinfo=timezone.utc)

    # 1. Market Calendar Context
    # Check session at noon on target date
    midday_dt = datetime.combine(target_date, time(12, 0, 0)).replace(tzinfo=timezone.utc)
    session_info = get_market_session(midday_dt)
    market_session = session_info.get("session", "REGULAR")
    holiday_flag, holiday_name = is_nyse_holiday(target_date)

    # 2. Query Research Runs for this portfolio on target date
    runs = (
        db.query(ResearchRun)
        .filter(
            ResearchRun.portfolio == portfolio,
            (
                ((ResearchRun.created_at >= start_dt) & (ResearchRun.created_at <= end_dt))
                | ((ResearchRun.started_at >= start_dt) & (ResearchRun.started_at <= end_dt))
                | ((ResearchRun.scheduled_at >= start_dt) & (ResearchRun.scheduled_at <= end_dt))
            ),
        )
        .order_by(ResearchRun.created_at.asc())
        .all()
    )

    run_ids = [r.run_id for r in runs]

    # Classify schedule for each run
    run_schedules = {}
    schedule_counts = {
        "on_time": 0,
        "early": 0,
        "late": 0,
        "missed": 0,
        "unscheduled": 0,
    }
    for r in runs:
        sched_res = classify_run_schedule(r.scheduled_at, r.started_at)
        sched = sched_res.get("schedule_status", "UNSCHEDULED") if isinstance(sched_res, dict) else str(sched_res)
        run_schedules[r.run_id] = sched
        key = sched.lower()
        if key in schedule_counts:
            schedule_counts[key] += 1
        else:
            schedule_counts["unscheduled"] += 1

    # 3. Query Research Decisions
    decisions_query = db.query(ResearchDecision).filter(ResearchDecision.portfolio == portfolio)
    if run_ids:
        decisions = (
            decisions_query.filter(
                (ResearchDecision.run_id.in_(run_ids))
                | ((ResearchDecision.created_at >= start_dt) & (ResearchDecision.created_at <= end_dt))
            )
            .order_by(ResearchDecision.created_at.asc())
            .all()
        )
    else:
        decisions = (
            decisions_query.filter(
                (ResearchDecision.created_at >= start_dt) & (ResearchDecision.created_at <= end_dt)
            )
            .order_by(ResearchDecision.created_at.asc())
            .all()
        )

    # Decisions aggregation
    action_counts: Dict[str, int] = {}
    unique_tickers = set()
    order_refs = []
    decision_docs = []

    for d in decisions:
        act = (d.action or "UNKNOWN").upper()
        action_counts[act] = action_counts.get(act, 0) + 1
        if d.ticker:
            unique_tickers.add(d.ticker.upper())
        if d.order_ref:
            order_refs.append(d.order_ref)

        try:
            doc = json.loads(d.document_json) if isinstance(d.document_json, str) else d.document_json
        except Exception:
            doc = {
                "decision_id": d.decision_id,
                "run_id": d.run_id,
                "portfolio": d.portfolio,
                "action": d.action,
                "ticker": d.ticker,
                "market_ts": d.market_ts.isoformat() if d.market_ts else None,
                "source_ts": d.source_ts.isoformat() if d.source_ts else None,
                "observed_ts": d.observed_ts.isoformat() if d.observed_ts else None,
            }
        decision_docs.append(doc)

    run_docs = []
    for r in runs:
        try:
            rdoc = json.loads(r.document_json) if isinstance(r.document_json, str) else r.document_json
        except Exception:
            rdoc = {"run_id": r.run_id, "status": r.status}
        run_docs.append(rdoc)

    # 4. Data Freshness Evaluation
    freshness_summary = evaluate_portfolio_freshness(run_docs, decision_docs, now_utc=end_dt)

    # 5. Query Paper Orders (strictly mode == 'paper')
    orders_query = db.query(MuseOrder).filter(
        MuseOrder.portfolio == portfolio,
        MuseOrder.mode == "paper",
    )
    if order_refs:
        orders = (
            orders_query.filter(
                (MuseOrder.client_order_id.in_(order_refs))
                | ((MuseOrder.created_at >= start_dt) & (MuseOrder.created_at <= end_dt))
            )
            .order_by(MuseOrder.created_at.asc())
            .all()
        )
    else:
        orders = (
            orders_query.filter(
                (MuseOrder.created_at >= start_dt) & (MuseOrder.created_at <= end_dt)
            )
            .order_by(MuseOrder.created_at.asc())
            .all()
        )

    order_status_counts = {
        "FILLED": 0,
        "PENDING": 0,
        "SUBMITTED": 0,
        "CANCELLED": 0,
        "REJECTED": 0,
    }
    total_filled_val = 0.0
    for o in orders:
        st = (o.status or "PENDING").upper()
        order_status_counts[st] = order_status_counts.get(st, 0) + 1
        if st == "FILLED" and o.filled_qty and o.avg_fill_price:
            total_filled_val += float(o.filled_qty) * float(o.avg_fill_price)

    # 6. Current Holdings / Positions
    positions = (
        db.query(MusePosition)
        .filter(
            MusePosition.portfolio == portfolio,
            MusePosition.mode == "paper",
        )
        .all()
    )

    # 7. Construct Evidence Links
    evidence_links: List[Dict[str, str]] = []

    for r in runs:
        evidence_links.append({
            "type": "run",
            "id": r.run_id,
            "label": f"Run {r.run_id}: {r.status} ({run_schedules.get(r.run_id, 'UNSCHEDULED')})",
            "url": f"/api/muse/journal/runs?portfolio={portfolio}&run_id={r.run_id}",
        })

    for d in decisions:
        lbl = f"Decision {d.decision_id}: {d.action}"
        if d.ticker:
            lbl += f" {d.ticker}"
        if d.order_ref:
            lbl += f" -> order:{d.order_ref}"
        evidence_links.append({
            "type": "decision",
            "id": d.decision_id,
            "label": lbl,
            "url": f"/api/muse/journal/decisions/{d.decision_id}?portfolio={portfolio}",
        })

    for o in orders:
        evidence_links.append({
            "type": "order",
            "id": o.client_order_id,
            "label": f"Paper Order {o.client_order_id}: {o.status} {o.side} {o.quantity} {o.symbol}",
            "url": f"/api/muse/journal/decisions/{o.client_order_id}/outcome?portfolio={portfolio}",
        })

    # 8. Factual Summary Narrative
    if not runs and not decisions and not orders:
        narrative = (
            f"Daily Briefing for portfolio '{portfolio}' on {date_formatted}: "
            f"No research runs or trading decisions were recorded. "
            f"Market session: {market_session}."
        )
        if holiday_flag:
            narrative += " Today is an official NYSE market holiday."
    else:
        completed_count = sum(1 for r in runs if (r.status or "").lower() in ("succeeded", "completed"))
        failed_count = sum(1 for r in runs if (r.status or "").lower() == "failed")
        actions_str = ", ".join(f"{cnt} {act}" for act, cnt in sorted(action_counts.items())) or "None"
        tickers_str = ", ".join(sorted(unique_tickers)) or "None"
        filled_count = order_status_counts.get("FILLED", 0)
        freshness_label = freshness_summary.get("overall_status", "UNKNOWN")
        med_lat = freshness_summary.get("median_latency_seconds")
        lat_str = f"{med_lat:.1f}s" if isinstance(med_lat, (int, float)) else "N/A"

        narrative = (
            f"Daily Briefing for portfolio '{portfolio}' on {date_formatted}: "
            f"{len(runs)} research runs executed ({completed_count} completed, {failed_count} failed). "
            f"{len(decisions)} decisions recorded ({actions_str}) for tickers: {tickers_str}. "
            f"{len(orders)} paper orders tracked ({filled_count} filled). "
            f"Data freshness: {freshness_label} (median latency: {lat_str}). "
            f"Market session: {market_session}."
        )
        if holiday_flag:
            narrative += " Notice: NYSE market holiday observance in effect."

    return {
        "portfolio": portfolio,
        "date": date_formatted,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "is_db_derived": True,
        "market_session": market_session,
        "is_holiday": holiday_flag,
        "summary_narrative": narrative,
        "runs_summary": {
            "total": len(runs),
            "completed": sum(1 for r in runs if (r.status or "").lower() in ("succeeded", "completed")),
            "failed": sum(1 for r in runs if (r.status or "").lower() == "failed"),
            "running": sum(1 for r in runs if (r.status or "").lower() == "running"),
            "schedules": schedule_counts,
            "runs": [
                {
                    "run_id": r.run_id,
                    "status": r.status,
                    "summary": r.summary,
                    "schedule_status": run_schedules.get(r.run_id, "UNSCHEDULED"),
                    "scheduled_at": r.scheduled_at.isoformat() if r.scheduled_at else None,
                    "started_at": r.started_at.isoformat() if r.started_at else None,
                    "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                }
                for r in runs
            ],
        },
        "decisions_summary": {
            "total": len(decisions),
            "actions": action_counts,
            "tickers": sorted(unique_tickers),
            "linked_orders_count": len(order_refs),
            "decisions": [
                {
                    "decision_id": d.decision_id,
                    "run_id": d.run_id,
                    "action": d.action,
                    "ticker": d.ticker,
                    "thesis": d.thesis,
                    "order_ref": d.order_ref,
                }
                for d in decisions
            ],
        },
        "freshness_summary": freshness_summary,
        "orders_summary": {
            "total_orders": len(orders),
            "filled_orders": order_status_counts.get("FILLED", 0),
            "pending_orders": order_status_counts.get("PENDING", 0) + order_status_counts.get("SUBMITTED", 0),
            "cancelled_orders": order_status_counts.get("CANCELLED", 0),
            "rejected_orders": order_status_counts.get("REJECTED", 0),
            "total_filled_value_usd": round(total_filled_val, 2),
            "orders": [
                {
                    "client_order_id": o.client_order_id,
                    "symbol": o.symbol,
                    "side": o.side,
                    "status": o.status,
                    "quantity": float(o.quantity) if o.quantity is not None else 0.0,
                    "filled_qty": float(o.filled_qty) if o.filled_qty is not None else 0.0,
                    "avg_fill_price": float(o.avg_fill_price) if o.avg_fill_price is not None else None,
                }
                for o in orders
            ],
        },
        "positions_summary": [
            {
                "symbol": p.symbol,
                "quantity": float(p.quantity) if p.quantity is not None else 0.0,
                "market_value": float(p.market_value) if p.market_value is not None else 0.0,
                "unrealized_pnl": float(p.unrealized_pnl) if p.unrealized_pnl is not None else 0.0,
            }
            for p in positions
        ],
        "evidence_links": evidence_links,
    }
