"""Owner overview of the main LIVE order ledger and verified Muse decisions."""

from datetime import timezone
import json

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.database import MuseOrder, ResearchDecision
from app.schemas.research_journal import Validation, validate_identifier
from app.services.agent_positions import extract_order_attribution


OVERVIEW_LIMIT = 10


def _json_object(raw):
    try:
        value = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def resolve_live_agent_decision(db: Session, decision_id: str | None, *, portfolio: str, mode: str,
                                symbol: str, side: str) -> dict[str, str] | None:
    """Resolve a matching, machine-authored proposal selected by the owner."""
    if decision_id is None:
        return None
    if portfolio != "main" or mode != "live":
        raise HTTPException(400, "Agent proposals can only be linked to main LIVE orders")
    try:
        validate_identifier(decision_id, "agent_decision_id")
    except Validation:
        raise HTTPException(422, "Invalid agent decision identifier") from None

    decision = db.get(ResearchDecision, decision_id)
    if (decision is not None and decision.portfolio == "main" and decision.action == side
            and (decision.ticker or "").strip().upper() == symbol and decision.order_ref is None):
        attribution = _json_object(decision.document_json).get("agent_attribution")
        if (isinstance(attribution, dict) and attribution.get("agent_id") == "muse"
                and attribution.get("attribution_source") == "server_derived"):
            return {"run_id": decision.run_id, "decision_id": decision.decision_id}
    raise HTTPException(422, "No matching Muse proposal for this main LIVE order")


def _iso_time(value):
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def list_recent_live_orders(db: Session) -> list[dict]:
    """Read stored status only. The active mode and the broker are irrelevant to this query."""
    records = (db.query(MuseOrder)
               .filter(MuseOrder.portfolio == "main", MuseOrder.mode == "live")
               .order_by(MuseOrder.created_at.desc().nulls_last(), MuseOrder.id.desc())
               .limit(OVERVIEW_LIMIT).all())
    result = []
    for record in records:
        snapshot = _json_object(record.signal_snapshot)
        attribution = extract_order_attribution(record, parsed_snap=snapshot)
        proposal = snapshot["agent_attribution"].get("approved_agent_decision") if attribution.agent_id == "human" else None
        source = {"muse": "muse_agent", "human": "owner"}.get(attribution.agent_id, "unverified")
        if proposal:
            source = "owner_approved_agent"
        result.append({
            "client_order_id": record.client_order_id,
            "symbol": record.symbol,
            "side": record.side,
            "quantity": float(record.quantity),
            "filled_qty": float(record.filled_qty),
            "status": record.status,
            "created_at": _iso_time(record.created_at),
            "updated_at": _iso_time(record.updated_at),
            "origin": source,
            "agent_decision": proposal,
        })
    return result
