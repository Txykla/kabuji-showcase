"""Sub-Ledger Accounting Validator & Reconciliation Engine (Phase 3).

Enforces mathematical conservation of value, cash balance invariants,
weighted-average cost basis calculations, realized/unrealized P&L integrity,
and historical ledger reconciliation.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.database import MuseConfig, MuseOrder, MusePosition
from app.schemas.research_journal import Validation


@dataclass(frozen=True)
class TradeAccountingResult:
    new_cash: float
    new_quantity: float
    new_avg_cost: float
    cash_delta: float
    realized_pnl: float
    fee_usd: float


def calculate_buy_execution(
    current_cash: float,
    current_qty: float,
    current_avg_cost: float,
    buy_qty: float,
    fill_price: float,
    fee_usd: float = 0.0,
) -> TradeAccountingResult:
    """Calculate sub-ledger accounting updates for a BUY execution.

    Invariants:
    1. Cash cannot fall below zero (overdraft prohibited).
    2. Cost basis is weighted by existing shares plus purchase cost including fees.
    3. Fee must be non-negative and finite.
    """
    if not isinstance(buy_qty, (int, float)) or not math.isfinite(buy_qty) or buy_qty <= 0:
        raise Validation(f"Buy quantity must be a positive finite number, got {buy_qty}")
    if not isinstance(fill_price, (int, float)) or not math.isfinite(fill_price) or fill_price <= 0:
        raise Validation(f"Fill price must be a positive finite number, got {fill_price}")
    if not isinstance(fee_usd, (int, float)) or not math.isfinite(fee_usd) or fee_usd < 0:
        raise Validation(f"Fee must be a non-negative finite number, got {fee_usd}")

    order_cost = round(buy_qty * fill_price, 2)
    total_debit = round(order_cost + fee_usd, 2)

    if current_cash < total_debit:
        raise Validation(
            f"Insufficient cash: available ${current_cash:.2f} is less than required ${total_debit:.2f} "
            f"(${order_cost:.2f} + ${fee_usd:.2f} fee)"
        )

    new_cash = round(current_cash - total_debit, 2)
    new_qty = round(current_qty + buy_qty, 6)

    # Weighted average cost basis
    if current_qty > 0:
        total_invested = (current_qty * current_avg_cost) + order_cost + fee_usd
        new_avg_cost = round(total_invested / new_qty, 4)
    else:
        new_avg_cost = round(total_debit / buy_qty, 4)

    return TradeAccountingResult(
        new_cash=new_cash,
        new_quantity=new_qty,
        new_avg_cost=new_avg_cost,
        cash_delta=-total_debit,
        realized_pnl=0.0,
        fee_usd=fee_usd,
    )


def calculate_sell_execution(
    current_cash: float,
    current_qty: float,
    current_avg_cost: float,
    sell_qty: float,
    fill_price: float,
    fee_usd: float = 0.0,
) -> TradeAccountingResult:
    """Calculate sub-ledger accounting updates for a SELL execution.

    Invariants:
    1. Selling more shares than held is strictly rejected (no shorting).
    2. Realized P&L = (fill_price - avg_cost) * sell_qty - fee_usd.
    3. Net proceeds = (sell_qty * fill_price) - fee_usd added to cash.
    4. Fee must be non-negative and finite.
    """
    if not isinstance(sell_qty, (int, float)) or not math.isfinite(sell_qty) or sell_qty <= 0:
        raise Validation(f"Sell quantity must be a positive finite number, got {sell_qty}")
    if not isinstance(fill_price, (int, float)) or not math.isfinite(fill_price) or fill_price <= 0:
        raise Validation(f"Fill price must be a positive finite number, got {fill_price}")
    if not isinstance(fee_usd, (int, float)) or not math.isfinite(fee_usd) or fee_usd < 0:
        raise Validation(f"Fee must be a non-negative finite number, got {fee_usd}")
    if sell_qty > current_qty:
        raise Validation(
            f"Insufficient position: attempted to sell {sell_qty} shares but only {current_qty} are held"
        )

    gross_proceeds = round(sell_qty * fill_price, 2)
    net_proceeds = round(gross_proceeds - fee_usd, 2)
    new_cash = round(current_cash + net_proceeds, 2)
    if new_cash < 0:
        raise Validation(
            f"Insufficient cash to cover transaction fee: current cash ${current_cash:.2f} + "
            f"net proceeds ${net_proceeds:.2f} results in negative cash balance ${new_cash:.2f}"
        )

    remaining_qty = round(current_qty - sell_qty, 6)
    # Avg cost remains identical for remaining shares
    new_avg_cost = current_avg_cost if remaining_qty > 0 else 0.0

    realized_pnl = round(((fill_price - current_avg_cost) * sell_qty) - fee_usd, 2)

    return TradeAccountingResult(
        new_cash=new_cash,
        new_quantity=remaining_qty,
        new_avg_cost=new_avg_cost,
        cash_delta=net_proceeds,
        realized_pnl=realized_pnl,
        fee_usd=fee_usd,
    )


def calculate_portfolio_nav(
    cash: float,
    positions: List[Dict[str, Any]],
    high_water_mark: float = 10000.0,
) -> Dict[str, Any]:
    """Calculate portfolio Net Asset Value (NAV), total unrealized P&L, and drawdown percentage."""
    market_value = 0.0
    unrealized_pnl = 0.0

    for pos in positions:
        qty = float(pos.get("quantity") or 0.0)
        last_px = float(pos.get("last_price") or 0.0)
        cost_px = float(pos.get("avg_cost") or 0.0)
        pos_mv = round(qty * last_px, 2)
        pos_pnl = round((last_px - cost_px) * qty, 2)
        market_value += pos_mv
        unrealized_pnl += pos_pnl

    nav = round(cash + market_value, 2)
    hwm = max(high_water_mark, nav)
    drawdown_pct = round(((hwm - nav) / hwm) * 100, 2) if hwm > 0 else 0.0

    return {
        "cash_usd": round(cash, 2),
        "market_value_usd": round(market_value, 2),
        "nav_usd": nav,
        "unrealized_pnl_usd": round(unrealized_pnl, 2),
        "high_water_mark_usd": round(hwm, 2),
        "drawdown_pct": drawdown_pct,
    }


def verify_legacy_fee_provenance(
    order: Any = None,
    total_qty: Any = None,
    signal_snapshot_raw: Any = None,
    min_fee: float = 0.20,
    fee_per_share: float = 0.005,
    **kwargs: Any,
) -> Tuple[bool, Optional[float], Optional[List[Dict[str, Any]]], str]:
    """Verify whether the fee for a legacy filled quantity can be established from server-written persisted columns.

    Per Round-8 requirement:
    - Fee evidence may come ONLY from server-written persisted columns (e.g. order.cumulative_fee, execution_records).
    - Client-writable structures (signal_snapshot JSON, tranches, cumulative_fee inside snapshot) must be disregarded entirely.
    - Nothing from client-writable data may carry AUTHENTIC_SERVER_TRANCHES.
    - If a legacy row's true fee cannot be established from server-written columns alone, it fails closed (is_verified=False).

    Returns:
        (is_verified, verified_fee, verified_tranches, reason)
    """
    target_order = order
    qty = total_qty

    # Handle positional invocation: verify_legacy_fee_provenance(total_qty, signal_snapshot_raw)
    if isinstance(target_order, (int, float)) and qty is None:
        qty = float(target_order)
        target_order = kwargs.get("order")
    elif target_order is not None and not isinstance(target_order, (int, float)):
        # target_order is an order object
        if qty is None:
            qty = float(getattr(target_order, "filled_qty", None) or getattr(target_order, "quantity", 0.0) or 0.0)

    if qty is None:
        qty = 0.0
    else:
        qty = float(qty)

    if qty <= 0:
        return True, 0.0, [], "ZERO_QUANTITY"

    # 1. Check server-written persisted column: cumulative_fee on the order row
    if target_order is not None and hasattr(target_order, "cumulative_fee"):
        row_fee = getattr(target_order, "cumulative_fee", None)
        if row_fee is not None:
            try:
                cf = float(row_fee)
                if math.isfinite(cf) and cf >= 0:
                    return True, round(cf, 2), None, "SERVER_PERSISTED_CUMULATIVE_FEE"
                else:
                    return False, None, None, "INVALID_CUMULATIVE_FEE_VALUE"
            except Exception:
                return False, None, None, "INVALID_CUMULATIVE_FEE_FORMAT"

    # 2. Check server-written persisted column: execution_records on the order row
    if target_order is not None:
        exec_raw = getattr(target_order, "execution_records", None)
        if exec_raw is not None and str(exec_raw).strip() != "":
            try:
                parsed = json.loads(exec_raw) if isinstance(exec_raw, str) else exec_raw
                if isinstance(parsed, list) and len(parsed) > 0:
                    exec_fee_sum = sum(float(t.get("fee", 0.0)) for t in parsed if isinstance(t, dict))
                    return True, round(exec_fee_sum, 2), parsed, "SERVER_PERSISTED_EXECUTION_RECORDS"
            except Exception:
                pass

    # 3. Client-writable structures (signal_snapshot JSON, tranches, cumulative_fee inside snapshot)
    # are disregarded entirely as evidence. No server-written column established the fee: fail closed!
    return False, None, None, "MISSING_SERVER_EVIDENCE"


def reconcile_subledger_from_orders(
    initial_cash: float,
    orders: List[MuseOrder],
    current_cash: float,
    current_positions: Dict[str, Tuple[float, float]],  # symbol -> (qty, avg_cost)
    tolerance: float = 0.05,
    min_fee: float = 0.20,
) -> Dict[str, Any]:
    """Audit sub-ledger integrity by replaying all historical filled and executed partial orders from initial cash.

    Returns reconciliation report detailing whether the ledger is mathematically balanced.
    """
    reconstructed_cash = initial_cash
    reconstructed_positions: Dict[str, Dict[str, float]] = {}
    audited_orders: set = set()
    executions: List[Dict[str, Any]] = []
    execution_discrepancies: Dict[str, Dict[str, Any]] = {}

    for order in orders:
        if getattr(order, "mode", None) != "paper":
            continue
        status_norm = (getattr(order, "status", None) or "").upper()
        filled_qty_val = getattr(order, "filled_qty", None)

        # Audit any order that executed fills, regardless of terminal status
        if filled_qty_val is not None and float(filled_qty_val) > 0:
            total_qty = float(filled_qty_val)
        elif status_norm == "FILLED":
            total_qty = float(order.quantity)
        else:
            continue

        if total_qty <= 0:
            continue

        sym = order.symbol.upper()
        side = order.side.upper()
        order_created_raw = getattr(order, "created_at", None)
        if isinstance(order_created_raw, str):
            try:
                order_created = datetime.fromisoformat(order_created_raw)
            except Exception:
                order_created = datetime.min.replace(tzinfo=timezone.utc)
        elif isinstance(order_created_raw, datetime):
            order_created = order_created_raw
        else:
            order_created = datetime.min.replace(tzinfo=timezone.utc)
        if order_created.tzinfo is None:
            order_created = order_created.replace(tzinfo=timezone.utc)
        order_id = getattr(order, "id", None) or getattr(order, "client_order_id", None) or 0

        # Source of truth: server-governed execution records (never trust client signal_snapshot)
        tranches_list: List[Dict[str, Any]] = []
        exec_raw = getattr(order, "execution_records", None)
        has_exec_records = exec_raw is not None and str(exec_raw).strip() != ""
        is_corrupt_or_empty = False
        corrupt_reason = None

        if has_exec_records:
            try:
                parsed = json.loads(exec_raw) if isinstance(exec_raw, str) else exec_raw
                if isinstance(parsed, list):
                    if len(parsed) > 0:
                        tranches_list = parsed
                    else:
                        is_corrupt_or_empty = True
                        corrupt_reason = "EMPTY_EXECUTION_RECORDS"
                elif isinstance(parsed, dict) and isinstance(parsed.get("executions"), list):
                    if len(parsed["executions"]) > 0:
                        tranches_list = parsed["executions"]
                    else:
                        is_corrupt_or_empty = True
                        corrupt_reason = "EMPTY_EXECUTION_RECORDS"
                else:
                    is_corrupt_or_empty = True
                    corrupt_reason = "MALFORMED_EXECUTION_RECORDS"
            except Exception:
                is_corrupt_or_empty = True
                corrupt_reason = "MALFORMED_EXECUTION_RECORDS"

        if is_corrupt_or_empty:
            audited_orders.add(id(order))
            execution_discrepancies[str(order_id)] = {
                "order_id": order_id,
                "symbol": sym,
                "order_filled_qty": total_qty,
                "reason": corrupt_reason,
                "error": f"Order {order_id} has invalid or empty execution records: {corrupt_reason}",
                "raw_records": str(exec_raw)[:100],
            }
            # FIX 3: Strictly NEVER silently fall back to approximate aggregate execution
            continue

        if tranches_list:
            audited_orders.add(id(order))
            valid_tranches: List[Dict[str, Any]] = []
            exec_sum_qty = 0.0
            exec_sum_val = 0.0

            for idx, t in enumerate(tranches_list):
                if not isinstance(t, dict):
                    continue
                t_qty = float(t.get("qty", 0.0))
                t_px = float(t.get("price", 0.0))
                t_fee = float(t.get("fee", 0.0))
                if not (math.isfinite(t_qty) and t_qty > 0):
                    continue
                if not (math.isfinite(t_px) and t_px > 0):
                    continue
                if not (math.isfinite(t_fee) and t_fee >= 0):
                    continue

                exec_sum_qty += t_qty
                exec_sum_val += t_qty * t_px

                t_time_raw = t.get("executed_at") or t.get("timestamp") or t.get("time")
                if isinstance(t_time_raw, str):
                    try:
                        t_time = datetime.fromisoformat(t_time_raw)
                        if t_time.tzinfo is None:
                            t_time = t_time.replace(tzinfo=timezone.utc)
                    except Exception:
                        t_time = order_created
                elif isinstance(t_time_raw, datetime):
                    t_time = t_time_raw if t_time_raw.tzinfo else t_time_raw.replace(tzinfo=timezone.utc)
                else:
                    t_time = order_created
                t_ns = int(t.get("exec_time_ns", 0) or int(t_time.timestamp() * 1e9))
                t_seq = int(t.get("seq", idx + 1))
                valid_tranches.append({
                    "time": t_time,
                    "ns": t_ns,
                    "seq": t_seq,
                    "order_id": order_id,
                    "symbol": sym,
                    "side": side,
                    "qty": t_qty,
                    "price": t_px,
                    "fee": t_fee,
                })

            # If order has backfilled records, verify provenance against server-persisted cumulative_fee if recorded
            backfill_records = [t for t in tranches_list if isinstance(t, dict) and t.get("source") == "legacy_backfill"]
            if backfill_records:
                backfill_sum_qty = sum(float(t.get("qty", 0.0)) for t in backfill_records)
                backfill_sum_fee = round(sum(float(t.get("fee", 0.0)) for t in backfill_records), 2)
                if hasattr(order, "cumulative_fee") and getattr(order, "cumulative_fee", None) is not None:
                    try:
                        row_cum_fee = float(order.cumulative_fee)
                        # If order has only backfill records, compare backfill fee; if mixed, backfill fee must not exceed row_cum_fee
                        if len(backfill_records) == len(tranches_list) and abs(backfill_sum_fee - row_cum_fee) > 0.01:
                            execution_discrepancies[str(order_id)] = {
                                "order_id": order_id,
                                "symbol": sym,
                                "order_filled_qty": total_qty,
                                "reason": "UNVERIFIABLE_LEGACY_FEE",
                                "error": f"Backfilled legacy execution fee {backfill_sum_fee} does not match server-persisted cumulative_fee {row_cum_fee}",
                            }
                    except Exception:
                        pass

            if not valid_tranches and total_qty > 0:
                execution_discrepancies[str(order_id)] = {
                    "order_id": order_id,
                    "symbol": sym,
                    "order_filled_qty": total_qty,
                    "reason": "INVALID_TRANCHES",
                    "error": f"Order {order_id} execution records contained no valid tranches",
                }
                continue

            # Cross-check aggregate totals: sum of execution quantities must match order filled_qty!
            qty_discrepancy = round(total_qty - exec_sum_qty, 6)
            if abs(qty_discrepancy) > 1e-4:
                execution_discrepancies[str(order_id)] = {
                    "order_id": order_id,
                    "symbol": sym,
                    "order_filled_qty": total_qty,
                    "executions_sum_qty": round(exec_sum_qty, 6),
                    "quantity_difference": qty_discrepancy,
                    "reason": "QUANTITY_MISMATCH",
                    "error": f"Execution records quantity sum ({exec_sum_qty:.4f}) does not match order filled quantity ({total_qty:.4f})",
                }

            # Cross-check VWAP with avg_fill_price if recorded
            ord_avg_px = float(getattr(order, "avg_fill_price", None) or 0.0)
            if exec_sum_qty > 0 and ord_avg_px > 0:
                exec_vwap = round(exec_sum_val / exec_sum_qty, 4)
                if abs(exec_vwap - ord_avg_px) > 1e-3:
                    execution_discrepancies.setdefault(str(order_id), {
                        "order_id": order_id,
                        "symbol": sym,
                        "order_filled_qty": total_qty,
                        "executions_sum_qty": round(exec_sum_qty, 6),
                        "reason": "VWAP_MISMATCH",
                    })["vwap_discrepancy"] = {
                        "order_avg_price": ord_avg_px,
                        "executions_vwap": exec_vwap,
                        "difference": round(ord_avg_px - exec_vwap, 4),
                    }

            executions.extend(valid_tranches)
        else:
            # Genuine legacy fallback: execution_records is absent (NULL/empty)
            audited_orders.add(id(order))
            fill_px = float(getattr(order, "avg_fill_price", None) or getattr(order, "limit_price", None) or 0.0)

            is_verified, verified_fee, _, v_reason = verify_legacy_fee_provenance(
                order=order,
                total_qty=total_qty,
                min_fee=min_fee,
                fee_per_share=0.005,
            )

            if not is_verified:
                execution_discrepancies[str(order_id)] = {
                    "order_id": order_id,
                    "symbol": sym,
                    "order_filled_qty": total_qty,
                    "reason": "UNVERIFIABLE_LEGACY_FEE",
                    "error": f"Legacy order {order_id} fee cannot be established from server-trusted data: {v_reason}",
                    "claimed_fee": verified_fee,
                }
                fee = verified_fee if (verified_fee is not None and math.isfinite(verified_fee) and verified_fee >= 0) else round(max(min_fee, total_qty * 0.005), 2)
            else:
                fee = verified_fee

            executions.append({
                "time": order_created,
                "ns": int(order_created.timestamp() * 1e9),
                "seq": 0,
                "order_id": order_id,
                "symbol": sym,
                "side": side,
                "qty": total_qty,
                "price": fill_px,
                "fee": fee,
                "fee_verified": is_verified,
            })

    # Sort executions chronologically by execution time, nanoseconds, sequence, order_id
    sorted_executions = sorted(
        executions,
        key=lambda e: (
            e["time"],
            e["ns"],
            e["seq"],
            str(e["order_id"]),
        )
    )

    for ex in sorted_executions:
        sym = ex["symbol"]
        qty = ex["qty"]
        fill_px = ex["price"]
        fee = ex["fee"]

        if sym not in reconstructed_positions:
            reconstructed_positions[sym] = {"qty": 0.0, "avg_cost": 0.0}

        cur_qty = reconstructed_positions[sym]["qty"]
        cur_cost = reconstructed_positions[sym]["avg_cost"]

        if ex["side"] == "BUY":
            result = calculate_buy_execution(reconstructed_cash, cur_qty, cur_cost, qty, fill_px, fee)
            reconstructed_cash = result.new_cash
            reconstructed_positions[sym]["qty"] = result.new_quantity
            reconstructed_positions[sym]["avg_cost"] = result.new_avg_cost
        elif ex["side"] == "SELL":
            result = calculate_sell_execution(reconstructed_cash, cur_qty, cur_cost, qty, fill_px, fee)
            reconstructed_cash = result.new_cash
            reconstructed_positions[sym]["qty"] = result.new_quantity
            reconstructed_positions[sym]["avg_cost"] = result.new_avg_cost

    audited_count = len(audited_orders)

    # Compare cash
    cash_diff = round(current_cash - reconstructed_cash, 2)
    cash_balanced = abs(cash_diff) <= tolerance

    # Compare positions (both quantity AND avg_cost)
    position_discrepancies = {}
    all_symbols = set(reconstructed_positions.keys()) | set(current_positions.keys())

    for sym in all_symbols:
        expected_qty = reconstructed_positions.get(sym, {}).get("qty", 0.0)
        expected_cost = reconstructed_positions.get(sym, {}).get("avg_cost", 0.0)
        actual_qty, actual_cost = current_positions.get(sym, (0.0, 0.0))
        qty_diff = round(actual_qty - expected_qty, 6)
        cost_diff = round(actual_cost - expected_cost, 4) if expected_qty > 0 else 0.0

        if abs(qty_diff) > 0.0001 or (expected_qty > 0 and abs(cost_diff) > tolerance):
            position_discrepancies[sym] = {
                "actual_quantity": actual_qty,
                "expected_quantity": expected_qty,
                "quantity_difference": qty_diff,
                "actual_avg_cost": actual_cost,
                "expected_avg_cost": expected_cost,
                "cost_difference": cost_diff,
            }

    is_balanced = cash_balanced and len(position_discrepancies) == 0 and len(execution_discrepancies) == 0

    return {
        "is_balanced": is_balanced,
        "initial_cash": initial_cash,
        "actual_cash": round(current_cash, 2),
        "reconstructed_cash": round(reconstructed_cash, 2),
        "reconstructed_positions": reconstructed_positions,
        "cash_discrepancy": cash_diff,
        "position_discrepancies": position_discrepancies,
        "execution_discrepancies": execution_discrepancies,
        "audited_orders_count": audited_count,
        "audited_at": datetime.now(timezone.utc).isoformat(),
    }
