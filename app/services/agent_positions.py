"""Neutral Agent Positions service layered over existing `muse_positions` storage.

Positions and cash remain portfolio-owned. Runs, decisions, and orders can be
attributed to a stable server-derived agent identity with provider/model
recorded separately as metadata.
"""

from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
import re
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy.orm import Session

from app.auth import Role
from app.database import MuseAlertEvent, MuseConfig, MusePosition, get_muse_config
from app.schemas.agent_positions import (
    AgentAttribution,
    AgentPosition,
    AgentPositionsResponse,
)

_MAX_META_LEN = 128
_AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$", re.ASCII)
_PROOF_HEX_RE = re.compile(r"^[0-9a-f]{64}$", re.ASCII)
_ATTRIBUTION_PROOF_VERSION = "v1"


class PortfolioNotFoundError(LookupError):
    """Raised when reading a portfolio that has not been initialized."""


def _clean_metadata_value(value: Optional[str]) -> Optional[str]:
    if value is None or not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    return cleaned[:_MAX_META_LEN]


def _get_attribution_hmac_key() -> Optional[bytes]:
    """Return the server-only purpose-scoped HMAC key, or None if unavailable.

    Never returns a hardcoded fallback secret so unconfigured environments
    fail closed rather than accepting trivially forgeable proofs.
    """
    secret = (
        os.getenv("VAULT_ENCRYPTION_KEY", "").strip()
        or os.getenv("WEBULL_APP_SECRET", "").strip()
    )
    if not secret:
        return None
    return hashlib.sha256(f"agent_attribution_{_ATTRIBUTION_PROOF_VERSION}:{secret}".encode("utf-8")).digest()


def _expected_initiated_by(agent_id: str) -> Optional[str]:
    if agent_id == "muse":
        return "muse"
    if agent_id == "human":
        return "user"
    return None


def _compute_order_attribution_hmac(
    key: bytes,
    *,
    portfolio: str,
    client_order_id: str,
    mode: str,
    symbol: str,
    side: str,
    initiated_by: str,
    agent_id: str,
    provider: Optional[str],
    model: Optional[str],
    attribution_source: str,
    metadata_source: Optional[str],
    approved_agent_decision: Optional[Dict[str, str]] = None,
) -> str:
    fields = [
        _ATTRIBUTION_PROOF_VERSION,
        (portfolio or "main").strip().lower(),
        (client_order_id or "").strip(),
        (mode or "paper").strip().lower(),
        (symbol or "").strip().upper(),
        (side or "").strip().upper(),
        (initiated_by or "").strip().lower(),
        agent_id,
        provider,
        model,
        attribution_source,
        metadata_source,
    ]
    # Orders without a linked decision keep the original proof format.
    if approved_agent_decision is not None:
        fields.append(["approved_agent_decision", approved_agent_decision["run_id"], approved_agent_decision["decision_id"]])
    canonical = json.dumps(fields, separators=(",", ":")).encode("utf-8")
    return hmac.new(key, canonical, hashlib.sha256).hexdigest()


def derive_server_agent_identity(
    auth_role: Role,
    configured_agent_id: Optional[str] = None,
) -> str:
    """Derive a stable server-side agent_id from the authenticated role.

    `agent_id` is attribution metadata only and never an authorization principal.
    Client-supplied `agent_id` values must never be used to grant access.
    """
    if configured_agent_id is not None:
        candidate = str(configured_agent_id).strip().lower()
        if _AGENT_ID_RE.fullmatch(candidate):
            return candidate
    if auth_role == Role.MUSE:
        return "muse"
    if auth_role == Role.HUMAN:
        return "human"
    if auth_role == Role.MUSE_READ:
        return "muse_read"
    return "unknown"


def build_server_attribution(
    auth_role: Role,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    configured_agent_id: Optional[str] = None,
) -> AgentAttribution:
    """Construct server-derived attribution with separately recorded descriptive provider/model."""
    cleaned_provider = _clean_metadata_value(provider)
    cleaned_model = _clean_metadata_value(model)
    return AgentAttribution(
        agent_id=derive_server_agent_identity(
            auth_role, configured_agent_id=configured_agent_id
        ),
        provider=cleaned_provider,
        model=cleaned_model,
        attribution_source="server_derived",
        metadata_source="client_reported" if (cleaned_provider or cleaned_model) else None,
    )


def sign_order_attribution(
    attribution: AgentAttribution,
    *,
    portfolio: str,
    client_order_id: str,
    mode: str,
    symbol: str,
    side: str,
    initiated_by: str,
    approved_agent_decision: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Attach a server-keyed HMAC proof bound to immutable server-owned order fields."""
    key = _get_attribution_hmac_key()
    if key is None:
        raise RuntimeError("VAULT_ENCRYPTION_KEY or WEBULL_APP_SECRET is required to sign order attribution")
    if not attribution.agent_id:
        raise ValueError("Cannot sign attribution without a server-derived agent_id")

    proof = _compute_order_attribution_hmac(
        key,
        portfolio=portfolio,
        client_order_id=client_order_id,
        mode=mode,
        symbol=symbol,
        side=side,
        initiated_by=initiated_by,
        agent_id=attribution.agent_id,
        provider=attribution.provider,
        model=attribution.model,
        attribution_source=attribution.attribution_source,
        metadata_source=attribution.metadata_source,
        approved_agent_decision=approved_agent_decision,
    )
    payload = attribution.model_dump()
    payload["_proof"] = proof
    if approved_agent_decision is not None:
        payload["approved_agent_decision"] = approved_agent_decision
    return payload


def _unknown_legacy_attribution() -> AgentAttribution:
    return AgentAttribution(
        agent_id=None,
        provider=None,
        model=None,
        attribution_source="unknown_legacy",
        metadata_source=None,
    )


def strip_internal_attribution_proof(parsed_snap: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return a copy of parsed_snap with internal HMAC proof keys omitted for API output."""
    if not isinstance(parsed_snap, dict):
        return parsed_snap
    out = dict(parsed_snap)
    attr = out.get("agent_attribution")
    if isinstance(attr, dict) and "_proof" in attr:
        attr_copy = dict(attr)
        attr_copy.pop("_proof", None)
        out["agent_attribution"] = attr_copy
    return out


def _is_valid_proof_format(proof: Any) -> bool:
    """Return True iff proof matches the exact 64-char lowercase ASCII hex digest shape."""
    return isinstance(proof, str) and bool(_PROOF_HEX_RE.fullmatch(proof))


def extract_recorded_attribution(
    payload: Optional[Dict[str, Any]],
    *,
    binding: Optional[Dict[str, Any]] = None,
) -> AgentAttribution:
    """Read attribution only when backed by verifiable server-owned proof; otherwise fail closed.

    Historical/pre-stage client snapshots could contain arbitrary keys including self-declared
    `agent_attribution` or `attribution_source="server_derived"`. Without a valid server-keyed
    HMAC bound to server-owned order attributes (and matching `initiated_by`), this helper
    strictly returns `unknown_legacy` with `agent_id=None`, `provider=None`, `model=None`.
    """
    if not isinstance(payload, dict) or not isinstance(binding, dict):
        return _unknown_legacy_attribution()

    raw = payload.get("agent_attribution")
    if not isinstance(raw, dict):
        return _unknown_legacy_attribution()

    agent_id = _clean_metadata_value(raw.get("agent_id"))
    attr_source = _clean_metadata_value(raw.get("attribution_source"))
    proof = raw.get("_proof")
    if (
        not agent_id
        or not _AGENT_ID_RE.fullmatch(agent_id)
        or attr_source != "server_derived"
        or not _is_valid_proof_format(proof)
    ):
        return _unknown_legacy_attribution()

    expected_init = _expected_initiated_by(agent_id)
    row_initiated_by = str(binding.get("initiated_by") or "").strip().lower()
    if expected_init is None or row_initiated_by != expected_init:
        return _unknown_legacy_attribution()

    key = _get_attribution_hmac_key()
    if key is None:
        return _unknown_legacy_attribution()

    provider = _clean_metadata_value(raw.get("provider"))
    model = _clean_metadata_value(raw.get("model"))
    metadata_source = _clean_metadata_value(raw.get("metadata_source"))
    expected_metadata_source = "client_reported" if (provider or model) else None
    if metadata_source != expected_metadata_source:
        return _unknown_legacy_attribution()

    approved_agent_decision = raw.get("approved_agent_decision")
    if "approved_agent_decision" in raw and (
        agent_id != "human" or binding.get("portfolio") != "main" or binding.get("mode") != "live"
        or not isinstance(approved_agent_decision, dict)
        or approved_agent_decision.keys() != {"run_id", "decision_id"}
        or not all(isinstance(value, str) and 0 < len(value) <= 128 for value in approved_agent_decision.values())
    ):
        return _unknown_legacy_attribution()

    expected_proof = _compute_order_attribution_hmac(
        key,
        portfolio=str(binding.get("portfolio") or "main"),
        client_order_id=str(binding.get("client_order_id") or ""),
        mode=str(binding.get("mode") or "paper"),
        symbol=str(binding.get("symbol") or ""),
        side=str(binding.get("side") or ""),
        initiated_by=row_initiated_by,
        agent_id=agent_id,
        provider=provider,
        model=model,
        attribution_source="server_derived",
        metadata_source=metadata_source,
        approved_agent_decision=approved_agent_decision,
    )
    if not hmac.compare_digest(expected_proof, proof):
        return _unknown_legacy_attribution()

    return AgentAttribution(
        agent_id=agent_id,
        provider=provider,
        model=model,
        attribution_source="server_derived",
        metadata_source=metadata_source,
    )


def extract_order_attribution(
    order: Any,
    parsed_snap: Optional[Dict[str, Any]] = None,
) -> AgentAttribution:
    """Verify and extract server-certified attribution for a MuseOrder row."""
    if parsed_snap is None:
        raw_snap = getattr(order, "signal_snapshot", None)
        if raw_snap:
            try:
                parsed = json.loads(raw_snap) if isinstance(raw_snap, str) else raw_snap
                if isinstance(parsed, dict):
                    parsed_snap = parsed
            except Exception:
                parsed_snap = None
    return extract_recorded_attribution(
        parsed_snap,
        binding={
            "portfolio": getattr(order, "portfolio", "main"),
            "client_order_id": getattr(order, "client_order_id", ""),
            "mode": getattr(order, "mode", "paper"),
            "symbol": getattr(order, "symbol", ""),
            "side": getattr(order, "side", ""),
            "initiated_by": getattr(order, "initiated_by", ""),
        },
    )


def _resolve_config_for_positions(
    db: Session,
    portfolio: str,
    allow_write: bool,
) -> MuseConfig:
    if allow_write:
        return get_muse_config(db, portfolio=portfolio)
    cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == portfolio).first()
    if not cfg:
        raise PortfolioNotFoundError(f"Portfolio '{portfolio}' not found")
    return cfg


def get_agent_positions(
    db: Session,
    portfolio: str = "main",
    mode: Optional[str] = None,
    update_cache: bool = False,
    allow_write: bool = False,
    price_lookup: Optional[Callable[[str], float]] = None,
) -> List[AgentPosition]:
    """Return portfolio-owned positions from `muse_positions` as neutral AgentPosition DTOs.

    By default (`update_cache=False`, `allow_write=False`), this read path performs zero writes
    and fails closed with `PortfolioNotFoundError` if `portfolio` does not exist.
    """
    effective_update_cache = bool(update_cache and allow_write)
    if mode is not None and not allow_write and not effective_update_cache:
        # Pure read with explicit mode still enforces portfolio existence when initialized via standard config
        cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == portfolio).first()
        if not cfg:
            raise PortfolioNotFoundError(f"Portfolio '{portfolio}' not found")
        resolved_mode = mode
    else:
        cfg = _resolve_config_for_positions(db, portfolio=portfolio, allow_write=allow_write)
        resolved_mode = mode or ("paper" if portfolio == "playground" else cfg.mode)

    pos_records = (
        db.query(MusePosition)
        .filter(
            MusePosition.portfolio == portfolio,
            MusePosition.mode == resolved_mode,
            MusePosition.quantity > 0,
        )
        .all()
    )

    positions: List[AgentPosition] = []
    for p in pos_records:
        qty = float(p.quantity)
        avg_cost = float(p.avg_cost)
        current_px = float(price_lookup(p.symbol)) if price_lookup else 0.0
        if current_px <= 0:
            current_px = float(p.last_price) if float(p.last_price) > 0 else avg_cost

        mv = round(qty * current_px, 2)
        cost_basis = qty * avg_cost
        unrealized = round(mv - cost_basis, 2)

        if effective_update_cache:
            p.last_price = current_px
            p.market_value = mv
            p.unrealized_pnl = unrealized

        positions.append(
            AgentPosition(
                symbol=p.symbol,
                qty=qty,
                avg_cost=avg_cost,
                last_price=current_px,
                market_value=mv,
                unrealized_pnl=unrealized,
                currency=p.currency or "USD",
                portfolio=portfolio,
                mode=resolved_mode,
                ownership="portfolio",
            )
        )

    if effective_update_cache:
        db.commit()

    return positions


def get_agent_portfolio_snapshot(
    db: Session,
    portfolio: str = "main",
    price_lookup: Optional[Callable[[str], float]] = None,
    legacy_compatible: bool = False,
    allow_write: bool = False,
) -> Dict[str, Any]:
    """Build portfolio-owned balance, risk state, and positions over `muse_positions`.

    When `allow_write=False` (default / read-only token path), this performs ZERO SQL writes:
    it raises `PortfolioNotFoundError` for missing portfolios, leaves `muse_positions` caches
    untouched, and never mutates `high_water_mark_usd`, `trading_halted`, or `muse_alert_events`.
    """
    cfg = _resolve_config_for_positions(db, portfolio=portfolio, allow_write=allow_write)
    mode = "paper" if portfolio == "playground" else cfg.mode
    cash = (
        float(cfg.live_allocated_cash_usd)
        if mode == "live"
        else float(cfg.paper_cash_usd)
    )

    positions = get_agent_positions(
        db=db,
        portfolio=portfolio,
        mode=mode,
        update_cache=allow_write,
        allow_write=allow_write,
        price_lookup=price_lookup,
    )
    total_market_value = round(sum(p.market_value for p in positions), 2)
    nav = round(cash + total_market_value, 2)

    if mode == "live":
        hwm = float(cfg.live_high_water_mark_usd or 0.0)
        if nav > hwm:
            hwm = nav
            if allow_write:
                cfg.live_high_water_mark_usd = hwm
    else:
        hwm = float(cfg.paper_high_water_mark_usd or 10000.0)
        if nav > hwm:
            hwm = nav
            if allow_write:
                cfg.paper_high_water_mark_usd = hwm

    if hwm > 0 and nav > 0:
        dd_pct = round(((hwm - nav) / hwm) * 100, 2)
    else:
        dd_pct = 0.0

    max_dd_limit = float(cfg.max_drawdown_pct) if cfg.max_drawdown_pct is not None else 0.0
    if allow_write:
        if max_dd_limit > 0 and dd_pct >= max_dd_limit and not cfg.trading_halted and nav > 0:
            cfg.trading_halted = True
            ev = MuseAlertEvent(
                portfolio=portfolio,
                symbol="PORTFOLIO_NAV",
                condition="DRAWDOWN_BREACH",
                target_price=max_dd_limit,
                price_at_trigger=dd_pct,
                triggered_at=datetime.now(timezone.utc),
                acknowledged=False,
            )
            db.add(ev)
            print(
                f"[MUSE AUTO-KILL-SWITCH] ({portfolio}) Drawdown {dd_pct}% >= limit {max_dd_limit}%. Trading halted!"
            )
        db.commit()

    label: Optional[str] = None
    if portfolio == "playground":
        label = "Muse Playground"
    elif portfolio != "main":
        label = f"Muse Sub-Portfolio ({portfolio})"

    updated_at = datetime.now(timezone.utc).isoformat()
    account_id = f"muse_{portfolio}_{mode}_portfolio"

    if legacy_compatible:
        resp: Dict[str, Any] = {
            "status": "success",
            "portfolio": portfolio,
            "mode": mode,
            "account_id": account_id,
            "cash": round(cash, 2),
            "total_market_value": total_market_value,
            "nav": nav,
            "high_water_mark_usd": hwm,
            "drawdown_pct": dd_pct,
            "max_drawdown_limit_pct": max_dd_limit,
            "auto_drawdown_halt_enabled": max_dd_limit > 0,
            "trading_halted": bool(cfg.trading_halted),
            "kill_switch_policy": "CLOSE_ONLY_BUY_BLOCKED",
            "currency": "USD",
            "position_count": len(positions),
            "positions": [p.to_legacy_dict() for p in positions],
            "updated_at": updated_at,
        }
        if label is not None:
            resp["label"] = label
        return resp

    return AgentPositionsResponse(
        status="success",
        portfolio=portfolio,
        mode=mode,
        ownership="portfolio",
        account_id=account_id,
        cash=round(cash, 2),
        total_market_value=total_market_value,
        nav=nav,
        high_water_mark_usd=hwm,
        drawdown_pct=dd_pct,
        max_drawdown_limit_pct=max_dd_limit,
        auto_drawdown_halt_enabled=max_dd_limit > 0,
        trading_halted=bool(cfg.trading_halted),
        kill_switch_policy="CLOSE_ONLY_BUY_BLOCKED",
        currency="USD",
        position_count=len(positions),
        positions=positions,
        updated_at=updated_at,
        label=label,
    ).model_dump(exclude_none=True)
