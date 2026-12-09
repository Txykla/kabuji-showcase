"""Paper Order Outcome Linker for Personal Alpha Research Journal.

Enforces strict paper-only boundary and portfolio tenant isolation when linking decisions to executed orders.
"""

from typing import Any, Dict, Optional
from sqlalchemy.orm import Session

from app.database import MuseOrder
from app.schemas.research_journal import Forbidden, NotFound, Validation


def resolve_paper_order_outcome(
    db: Session,
    portfolio: str,
    order_ref: Optional[str],
) -> Dict[str, Any]:
    """Resolve paper execution details for a given decision's order_ref.

    Invariants:
    1. Order must belong strictly to the given portfolio (cross-portfolio forbidden).
    2. Order must be in 'paper' mode (live orders are never linked).
    """
    if not order_ref:
        return {
            "linked": False,
            "order_ref": None,
            "portfolio": portfolio,
            "reason": "NO_ORDER_REF",
        }

    order = (
        db.query(MuseOrder)
        .filter(
            MuseOrder.portfolio == portfolio,
            MuseOrder.client_order_id == order_ref,
        )
        .first()
    )

    if not order:
        # Check if the order exists in another portfolio (leak detection)
        foreign_order = (
            db.query(MuseOrder)
            .filter(MuseOrder.client_order_id == order_ref)
            .first()
        )
        if foreign_order:
            raise Validation(
                f"Order '{order_ref}' belongs to portfolio '{foreign_order.portfolio}', "
                f"not requested portfolio '{portfolio}' (cross-portfolio link rejected)"
            )
        return {
            "linked": False,
            "order_ref": order_ref,
            "portfolio": portfolio,
            "reason": "ORDER_NOT_FOUND",
        }

    if order.mode != "paper":
        raise Forbidden(
            f"Order '{order_ref}' is in '{order.mode}' mode. "
            "Only paper orders can be linked to Personal Alpha research decisions."
        )

    return {
        "linked": True,
        "order_ref": order.client_order_id,
        "portfolio": order.portfolio,
        "mode": order.mode,
        "symbol": order.symbol,
        "side": order.side,
        "order_type": order.order_type,
        "quantity": float(order.quantity) if order.quantity is not None else 0.0,
        "filled_qty": float(order.filled_qty) if order.filled_qty is not None else 0.0,
        "avg_fill_price": float(order.avg_fill_price) if order.avg_fill_price is not None else None,
        "limit_price": float(order.limit_price) if order.limit_price is not None else None,
        "status": order.status,
        "reason": order.reason,
        "created_at": order.created_at.isoformat() if order.created_at else None,
        "updated_at": order.updated_at.isoformat() if order.updated_at else None,
    }


def validate_paper_order_for_decision(
    db: Session,
    portfolio: str,
    order_ref: Optional[str],
) -> None:
    """Validate that order_ref is eligible to be linked to a new decision.

    Raises Validation or Forbidden if the order exists in wrong tenant or mode.
    """
    if not order_ref:
        return
    outcome = resolve_paper_order_outcome(db, portfolio, order_ref)
    if not outcome["linked"] and outcome.get("reason") == "ORDER_NOT_FOUND":
        # Allow referencing pending paper orders that might arrive asynchronously,
        # but cross-portfolio and non-paper were already rejected by resolve_paper_order_outcome.
        pass
