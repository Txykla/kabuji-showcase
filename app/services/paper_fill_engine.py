"""Paper Order Fill Simulation Engine for Personal Alpha Validation (Phase 3).

Simulates realistic execution mechanics for paper trading:
- Limit order fill criteria (spread-aware, market-price matching)
- Market order execution with spread & slippage models
- Multi-tranche partial fill accumulation and weighted average fill price calculation
- Price band and sanity checks (fat-finger protection, non-positive quantity/price rejections)
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from app.schemas.research_journal import Validation


@dataclass(frozen=True)
class FillResult:
    status: str            # "FILLED", "PARTIAL", "PENDING", "REJECTED"
    filled_qty: float
    remaining_qty: float
    avg_fill_price: Optional[float]
    estimated_fee: float
    reason: Optional[str] = None


import math

def validate_order_parameters(
    quantity: float,
    limit_price: Optional[float] = None,
    market_price: Optional[float] = None,
    order_type: str = "LIMIT",
    max_band_pct: float = 0.20,
    side: Optional[str] = None,
) -> None:
    """Validate order inputs against baseline sanity, finite number constraints, and price-band rules."""
    if not isinstance(quantity, (int, float)) or not math.isfinite(quantity) or quantity <= 0:
        raise Validation(f"Order quantity must be a finite positive number, got {quantity}")

    if side is not None:
        side_norm = str(side).strip().upper()
        if side_norm not in ("BUY", "SELL"):
            raise Validation(f"Unsupported order side '{side}', must be BUY or SELL")

    type_norm = str(order_type).strip().upper()
    if type_norm == "LIMIT":
        if limit_price is None or not isinstance(limit_price, (int, float)) or not math.isfinite(limit_price) or limit_price <= 0:
            raise Validation(f"Limit price must be a finite positive number for LIMIT order, got {limit_price}")
        if market_price is not None:
            if not isinstance(market_price, (int, float)) or not math.isfinite(market_price) or market_price <= 0:
                raise Validation(f"Market price must be a finite positive number, got {market_price}")
            deviation = abs(limit_price - market_price) / market_price
            if deviation > max_band_pct:
                raise Validation(
                    f"Limit price ${limit_price:.2f} deviates by {deviation:.1%} from market price "
                    f"${market_price:.2f}, exceeding maximum allowable band of {max_band_pct:.1%}"
                )
    elif type_norm == "MARKET":
        if market_price is None or not isinstance(market_price, (int, float)) or not math.isfinite(market_price) or market_price <= 0:
            raise Validation(f"Market price must be a finite positive number for MARKET order, got {market_price}")
    else:
        raise Validation(f"Unsupported order type '{order_type}'")


def compute_slippage(
    quantity: float,
    market_price: float,
    side: str,
    base_spread_pct: float = 0.0005,  # 5 bps half-spread
    impact_coef: float = 0.00001,     # 1 bp per 1,000 shares
) -> float:
    """Compute realistic execution slippage and spread impact in price points."""
    half_spread = market_price * base_spread_pct
    market_impact = market_price * impact_coef * (quantity / 100.0)
    total_slip = half_spread + market_impact
    return total_slip if side.upper() == "BUY" else -total_slip


def aggregate_fill_tranches(
    tranches: List[Tuple[float, float]],
) -> Tuple[float, Optional[float]]:
    """Aggregate a sequence of (filled_qty, fill_price) tranches into total qty and weighted average price.

    Returns:
        (total_quantity, weighted_average_price)
    """
    if not tranches:
        return 0.0, None
    for t in tranches:
        if not isinstance(t, (tuple, list)) or len(t) != 2:
            raise Validation(f"Invalid tranche format: {t}")
        q, p = t
        if not isinstance(q, (int, float)) or not math.isfinite(q) or q <= 0:
            raise Validation(f"Tranche quantity must be a finite positive number, got {q}")
        if not isinstance(p, (int, float)) or not math.isfinite(p) or p <= 0:
            raise Validation(f"Tranche price must be a finite positive number, got {p}")
    total_qty = sum(qty for qty, _ in tranches)
    if total_qty <= 0:
        return 0.0, None
    total_value = sum(qty * px for qty, px in tranches)
    weighted_avg = round(total_value / total_qty, 4)
    return total_qty, weighted_avg


def simulate_paper_fill(
    order_type: str,
    side: str,
    quantity: float,
    market_price: float,
    limit_price: Optional[float] = None,
    partial_ratio: float = 1.0,
    fee_per_share: float = 0.005,
    min_fee: float = 0.20,
) -> FillResult:
    """Simulate execution for a single paper order.

    Rules:
    - BUY LIMIT: fills if limit_price >= market_price. Fill price is min(limit_price, market_price + slippage).
      If limit_price < market_price, does not fill (returns PENDING).
    - SELL LIMIT: fills if limit_price <= market_price. Fill price is max(limit_price, market_price - slippage).
      If limit_price > market_price, does not fill (returns PENDING).
    - MARKET: fills immediately with slippage.
    - partial_ratio < 1.0: results in a PARTIAL fill with remaining_qty > 0.
    """
    validate_order_parameters(quantity, limit_price, market_price, order_type, side=side)

    if not isinstance(partial_ratio, (int, float)) or not math.isfinite(partial_ratio):
        raise Validation(f"partial_ratio must be a finite number, got {partial_ratio}")

    side_norm = side.upper()
    type_norm = order_type.upper()

    # Check LIMIT fill conditions
    if type_norm == "LIMIT":
        assert limit_price is not None
        if side_norm == "BUY" and limit_price < market_price:
            return FillResult(
                status="PENDING",
                filled_qty=0.0,
                remaining_qty=quantity,
                avg_fill_price=None,
                estimated_fee=0.0,
                reason=f"BUY limit ${limit_price:.2f} is below market price ${market_price:.2f}",
            )
        if side_norm == "SELL" and limit_price > market_price:
            return FillResult(
                status="PENDING",
                filled_qty=0.0,
                remaining_qty=quantity,
                avg_fill_price=None,
                estimated_fee=0.0,
                reason=f"SELL limit ${limit_price:.2f} is above market price ${market_price:.2f}",
            )

    # Calculate fill price with slippage
    slip = compute_slippage(quantity, market_price, side_norm)
    raw_fill_px = market_price + slip

    if type_norm == "LIMIT" and limit_price is not None:
        if side_norm == "BUY":
            fill_px = min(limit_price, raw_fill_px)
        else:
            fill_px = max(limit_price, raw_fill_px)
    else:
        fill_px = raw_fill_px

    fill_px = round(max(0.01, fill_px), 4)

    # Determine filled quantity
    clamped_ratio = max(0.0, min(1.0, partial_ratio))
    filled_qty = round(quantity * clamped_ratio, 6)
    remaining_qty = round(quantity - filled_qty, 6)

    # Fee calculation
    est_fee = round(max(min_fee, filled_qty * fee_per_share), 2) if filled_qty > 0 else 0.0

    if filled_qty == 0.0:
        status = "PENDING"
        avg_px = None
    elif remaining_qty > 0:
        status = "PARTIAL"
        avg_px = fill_px
    else:
        status = "FILLED"
        avg_px = fill_px

    return FillResult(
        status=status,
        filled_qty=filled_qty,
        remaining_qty=remaining_qty,
        avg_fill_price=avg_px,
        estimated_fee=est_fee,
        reason=f"Executed {filled_qty}/{quantity} @ ${fill_px:.4f}",
    )


def process_paper_fill_tranche(
    order: Any,
    tranche_qty: float,
    tranche_price: float,
    fee_per_share: float = 0.005,
    min_fee: float = 0.20,
) -> FillResult:
    """Advance a paper order by applying an incremental fill tranche.

    Tracks cumulative filled quantity, remaining quantity, and updates
    weighted-average fill price across all tranches.
    Transitions status:
    - PENDING -> PARTIAL (if remaining_qty > 0)
    - PARTIAL -> FILLED (if remaining_qty == 0)
    - PENDING -> FILLED (if single tranche fills entire quantity)
    """
    if not isinstance(tranche_qty, (int, float)) or not math.isfinite(tranche_qty) or tranche_qty <= 0:
        raise Validation(f"Tranche quantity must be a finite positive number, got {tranche_qty}")
    if not isinstance(tranche_price, (int, float)) or not math.isfinite(tranche_price) or tranche_price <= 0:
        raise Validation(f"Tranche price must be a finite positive number, got {tranche_price}")
    if not isinstance(fee_per_share, (int, float)) or not math.isfinite(fee_per_share) or fee_per_share < 0:
        raise Validation(f"fee_per_share must be a finite non-negative number, got {fee_per_share}")
    if not isinstance(min_fee, (int, float)) or not math.isfinite(min_fee) or min_fee < 0:
        raise Validation(f"min_fee must be a finite non-negative number, got {min_fee}")

    # Enforce limit price and price band rules if limit order
    order_type = (getattr(order, "order_type", None) or getattr(order, "type", None) or "").upper()
    side = (getattr(order, "side", None) or "").upper()
    limit_px_val = getattr(order, "limit_price", None) or getattr(order, "price", None)
    if order_type == "LIMIT" and limit_px_val is not None:
        lim_px = float(limit_px_val)
        if side == "BUY" and tranche_price > lim_px + 1e-6:
            raise Validation(f"BUY LIMIT price exceeded: tranche price ${tranche_price:.2f} > limit ${lim_px:.2f}")
        if side == "SELL" and tranche_price < lim_px - 1e-6:
            raise Validation(f"SELL LIMIT price violated: tranche price ${tranche_price:.2f} < limit ${lim_px:.2f}")
        if lim_px > 0:
            dev = abs(tranche_price - lim_px) / lim_px
            if dev > 0.20 + 1e-6:
                raise Validation(f"Tranche price ${tranche_price:.2f} exceeds 20% price band from limit ${lim_px:.2f}")

    total_order_qty = float(order.quantity)
    cur_filled_qty = float(getattr(order, "filled_qty", 0.0) or 0.0)
    cur_avg_px = float(getattr(order, "avg_fill_price", 0.0) or 0.0)

    if cur_filled_qty + tranche_qty > total_order_qty + 1e-6:
        raise Validation(
            f"Tranche fill quantity {tranche_qty} exceeds remaining quantity "
            f"{total_order_qty - cur_filled_qty:.6f} for order {getattr(order, 'client_order_id', '')}"
        )

    new_filled_qty = round(cur_filled_qty + tranche_qty, 6)
    rem_qty = round(total_order_qty - new_filled_qty, 6)
    if rem_qty <= 1e-6:
        rem_qty = 0.0

    # Aggregate weighted average fill price across tranches
    if cur_filled_qty > 0:
        total_value = (cur_filled_qty * cur_avg_px) + (tranche_qty * tranche_price)
        new_avg_px = round(total_value / new_filled_qty, 4)
    else:
        new_avg_px = round(tranche_price, 4)

    # Calculate fee for this tranche
    tranche_fee = round(max(min_fee, tranche_qty * fee_per_share), 2)

    new_status = "FILLED" if rem_qty == 0.0 else "PARTIAL"

    order.filled_qty = new_filled_qty
    order.avg_fill_price = new_avg_px
    order.status = new_status

    return FillResult(
        status=new_status,
        filled_qty=new_filled_qty,
        remaining_qty=rem_qty,
        avg_fill_price=new_avg_px,
        estimated_fee=tranche_fee,
        reason=f"Tranche fill {tranche_qty} @ ${tranche_price:.4f}; total filled {new_filled_qty}/{total_order_qty} VWAP ${new_avg_px:.4f}",
    )
