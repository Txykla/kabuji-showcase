import logging
from typing import Optional, List, Dict, Any
from sqlalchemy.orm import Session
from app.database import MuseConfig, MuseOrder, MusePosition
from app.services.webull_service import WebullService

logger = logging.getLogger("muse.reconciliation")

def reconcile_single_order(
    db: Session,
    order: MuseOrder,
    service: Optional[WebullService] = None,
    force: bool = False,
    assume_cancelled: bool = False
) -> Dict[str, Any]:
    """
    Reconciles an individual MuseOrder against Webull OpenAPI V3 in live trading mode.
    Syncs actual broker fill status, executed shares, execution price, and
    performs mathematical sub-ledger cash/position corrections (e.g. price improvement refund,
    or cancellation refund of unexecuted shares + fee).
    """
    if order.mode != "live":
        return {
            "client_order_id": order.client_order_id,
            "status": order.status,
            "reconciled": False,
            "reason": "Order is not in live mode (paper trade)"
        }

    # Never double-refund an order that is already in a terminal state
    if order.status in ("FILLED", "CANCELLED", "REJECTED"):
        return {
            "client_order_id": order.client_order_id,
            "status": order.status,
            "reconciled": False,
            "reason": f"Order already in terminal state {order.status}"
        }

    if service is None:
        try:
            service = WebullService()
        except Exception as e:
            logger.error(f"Failed to instantiate WebullService: {e}")
            return {
                "client_order_id": order.client_order_id,
                "status": order.status,
                "reconciled": False,
                "error": str(e)
            }

    orders_list = []
    try:
        wb_res = service.get_order_detail(order.client_order_id)
        orders_list = wb_res.get("orders") if isinstance(wb_res, dict) else []
    except Exception as e:
        logger.error(f"Error querying order detail for {order.client_order_id}: {e}")
        if not assume_cancelled:
            return {
                "client_order_id": order.client_order_id,
                "status": order.status,
                "reconciled": False,
                "error": str(e)
            }

    if not orders_list and not assume_cancelled:
        # If detail has no records, check open orders
        try:
            open_res = service.get_open_orders()
            open_list = open_res.get("orders") if isinstance(open_res, dict) else (open_res if isinstance(open_res, list) else [])
            for op in open_list:
                if isinstance(op, dict) and op.get("client_order_id") == order.client_order_id:
                    orders_list = [op]
                    break
        except Exception:
            pass

    if not orders_list:
        if assume_cancelled:
            wb_order = {"status": "CANCELLED", "filled_quantity": float(order.filled_qty or 0.0)}
        else:
            return {
                "client_order_id": order.client_order_id,
                "status": order.status,
                "reconciled": False,
                "reason": "Order record not found in Webull OpenAPI yet"
            }
    else:
        wb_order = orders_list[0]

    wb_status = str(wb_order.get("status") or "").upper().strip()
    if assume_cancelled and wb_status in ("", "SUBMITTED", "PENDING", "PENDING_CANCEL", "CANCELING"):
        wb_status = "CANCELLED"

    filled_qty = float(wb_order.get("filled_quantity") or wb_order.get("filled_qty") or 0.0)
    filled_px = float(wb_order.get("filled_price") or wb_order.get("avg_price") or 0.0)
    broker_id = wb_order.get("order_id")

    if broker_id and not order.broker_order_id:
        order.broker_order_id = str(broker_id)

    cfg = db.query(MuseConfig).filter(MuseConfig.id == 1).first()  # live is main-only
    sym = order.symbol
    qty = float(order.quantity)
    orig_px = float(order.limit_price or order.avg_fill_price or 0.0)
    est_fee = round(max(0.20, qty * 0.005), 2)

    # 1. Fully FILLED State
    if wb_status in ("FILLED", "SUCCESS"):
        order.status = "FILLED"
        order.filled_qty = filled_qty if filled_qty > 0 else qty
        actual_px = filled_px if filled_px > 0 else orig_px
        if actual_px > 0:
            order.avg_fill_price = actual_px

        pos = db.query(MusePosition).filter(MusePosition.portfolio == "main", MusePosition.mode == "live", MusePosition.symbol == sym).first()

        if order.side == "BUY" and filled_px > 0 and cfg:
            # Price improvement refund (if actual filled_px is lower than estimated limit price)
            reserved_subtotal = round(qty * orig_px, 2)
            actual_subtotal = round(float(order.filled_qty) * filled_px, 2)
            diff = round(reserved_subtotal - actual_subtotal, 2)
            if diff != 0:
                cfg.live_allocated_cash_usd = round(max(0.0, float(cfg.live_allocated_cash_usd) + diff), 2)

            if pos and float(pos.quantity) > 0:
                pos.last_price = filled_px
                # If this order represents the entire position, set avg_cost directly; otherwise adjust proportionally
                if abs(float(pos.quantity) - float(order.filled_qty)) <= 1e-6:
                    pos.avg_cost = filled_px
                else:
                    old_total_cost = float(pos.quantity) * float(pos.avg_cost)
                    new_total_cost = max(0.0, old_total_cost - diff)
                    pos.avg_cost = round(new_total_cost / float(pos.quantity), 4)
                pos.market_value = round(float(pos.quantity) * float(pos.last_price), 2)
                pos.unrealized_pnl = round(float(pos.market_value) - (float(pos.quantity) * float(pos.avg_cost)), 2)

        elif order.side == "SELL" and filled_px > 0 and cfg:
            # Price improvement on SELL (if sold at higher price than estimated)
            expected_subtotal = round(qty * orig_px, 2)
            actual_subtotal = round(float(order.filled_qty) * filled_px, 2)
            extra_proceeds = round(actual_subtotal - expected_subtotal, 2)
            if extra_proceeds != 0:
                cfg.live_allocated_cash_usd = round(max(0.0, float(cfg.live_allocated_cash_usd) + extra_proceeds), 2)

            if pos and float(pos.quantity) > 0:
                pos.last_price = filled_px
                pos.market_value = round(float(pos.quantity) * filled_px, 2)
                pos.unrealized_pnl = round(float(pos.market_value) - (float(pos.quantity) * float(pos.avg_cost)), 2)

    # 2. CANCELLED / EXPIRED / REJECTED State
    elif wb_status in ("CANCELLED", "CANCELED", "EXPIRED", "FAILED", "REJECTED"):
        terminal_status = "CANCELLED" if wb_status in ("CANCELLED", "CANCELED", "EXPIRED") else "REJECTED"
        order.status = terminal_status
        order.filled_qty = filled_qty
        unfilled_qty = round(max(0.0, qty - filled_qty), 6)
        fee_refund = est_fee if filled_qty <= 1e-6 else 0.0

        if order.side == "BUY" and cfg:
            # Refund unspent cash for unfilled portion (plus fee if 0 filled)
            refund_amount = round(unfilled_qty * orig_px + fee_refund, 2)
            cfg.live_allocated_cash_usd = round(float(cfg.live_allocated_cash_usd) + refund_amount, 2)

            # Reduce position in sub-ledger to actual filled quantity
            pos = db.query(MusePosition).filter(MusePosition.portfolio == "main", MusePosition.mode == "live", MusePosition.symbol == sym).first()
            if pos:
                rem_qty = round(max(0.0, float(pos.quantity) - unfilled_qty), 6)
                if rem_qty <= 1e-6:
                    pos.quantity = 0.0
                    pos.market_value = 0.0
                    pos.unrealized_pnl = 0.0
                else:
                    pos.quantity = rem_qty
                    pos.market_value = round(rem_qty * float(pos.last_price or pos.avg_cost), 2)
                    pos.unrealized_pnl = round(float(pos.market_value) - (rem_qty * float(pos.avg_cost)), 2)

        elif order.side == "SELL" and cfg:
            # Shares that were not sold get returned to the Sub-Ledger position
            pos = db.query(MusePosition).filter(MusePosition.portfolio == "main", MusePosition.mode == "live", MusePosition.symbol == sym).first()
            if pos:
                pos.quantity = round(float(pos.quantity) + unfilled_qty, 6)
                pos.market_value = round(float(pos.quantity) * float(pos.last_price or pos.avg_cost), 2)
                pos.unrealized_pnl = round(float(pos.market_value) - (float(pos.quantity) * float(pos.avg_cost)), 2)

            # Deduct unearned cash proceeds that were credited upon submission
            unearned_cash = round(max(0.0, unfilled_qty * orig_px - fee_refund), 2)
            cfg.live_allocated_cash_usd = round(max(0.0, float(cfg.live_allocated_cash_usd) - unearned_cash), 2)

    # 3. PARTIAL FILLED State
    elif wb_status in ("PARTIAL_FILLED", "PARTIAL FILLED", "PARTIAL"):
        order.status = "PARTIAL"
        order.filled_qty = filled_qty
        if filled_px > 0:
            order.avg_fill_price = filled_px

    db.commit()

    return {
        "client_order_id": order.client_order_id,
        "symbol": order.symbol,
        "side": order.side,
        "webull_status": wb_status,
        "reconciled_status": order.status,
        "filled_qty": float(order.filled_qty),
        "avg_fill_price": float(order.avg_fill_price or 0.0),
        "reconciled": True
    }

def reconcile_all_pending_live_orders(db: Session, service: Optional[WebullService] = None) -> List[Dict[str, Any]]:
    """
    Finds and reconciles all active / pending live orders in the database.
    """
    pending_orders = db.query(MuseOrder).filter(
        MuseOrder.mode == "live",
        MuseOrder.status.in_(["SUBMITTED", "PENDING", "PARTIAL", "PARTIAL_FILLED"])
    ).all()

    if not pending_orders:
        return []

    if service is None:
        try:
            service = WebullService()
        except Exception as e:
            logger.error(f"Failed to instantiate WebullService: {e}")
            return []

    results = []
    for order in pending_orders:
        res = reconcile_single_order(db, order, service=service)
        results.append(res)

    return results
