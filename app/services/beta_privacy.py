"""Phase 5 Closed Beta onboarding, structured privacy export, and atomic cascade deletion (Workstream 5.4)."""

from datetime import datetime, timezone
import json
import math
import re
import secrets
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.auth import Role
from app.beta_database import (
    BetaAgentCredential,
    BetaAuditEvent,
    BetaJobRun,
    BetaPortfolioGrant,
    BetaRecoveryToken,
    BetaSession,
    BetaUser,
    utc_now,
)
from app.database import (
    MuseAlert,
    MuseAlertEvent,
    MuseConfig,
    MuseNavSnapshot,
    MuseOrder,
    MuseOrderPreview,
    MusePosition,
    ResearchDecision,
    ResearchRun,
)
from app.schemas.research_journal import Policy
from app.services.agent_positions import build_server_attribution, extract_order_attribution, strip_internal_attribution_proof
from app.services.beta_auth import record_audit_event, serialize_beta_user, sha256_hex
from app.services.beta_ownership import grant_beta_portfolio, purge_portfolio_ledger_data, validate_portfolio_slug_strict
from app.services.journal_postgres import PostgresResearchJournal
from app.services.subledger_validator import verify_legacy_fee_provenance


BETA_DISCLOSURES: Dict[str, Any] = {
    "beta_mode": "paper_only",
    "real_money_access": False,
    "real_brokerage_connected": False,
    "simulation_assumptions": {
        "starting_paper_cash_usd": 10000.00,
        "estimated_fee_model": "Simulated US equity fee = max($0.20, $0.005 * shares) per fill tranche",
        "price_band_limit": "20% fat-finger price band enforcement on limit/tranche executions",
        "execution_venue": "Server-side local paper ledger only (never routed to live brokerage)",
        "data_source_note": "Starter sample artifacts use synthetic walkthrough values unless live market quotes are fetched",
    },
    "degraded_and_fail_closed_states": [
        {
            "code": "STALE_QUOTE",
            "severity": "blocking",
            "explanation": "Quote age exceeded configured freshness window or market data was unavailable.",
            "recommended_action": "Do not force execution on stale/unknown data; inspect freshness status before retrying.",
        },
        {
            "code": "UNVERIFIABLE_LEGACY_FEE",
            "severity": "blocking",
            "explanation": "Server refused incremental tranche fill because prior partial fill fee provenance could not be verified from trusted server records.",
            "recommended_action": "Audit the order ledger or start a fresh paper order instead of trusting unverified legacy totals.",
        },
        {
            "code": "UNVERIFIABLE_EXECUTION_FEE",
            "severity": "blocking",
            "explanation": "Execution record(s) omitted explicit finite nonnegative fee evidence; privacy export refused to fabricate a verified zero fee.",
            "recommended_action": "Inspect the stored execution ledger records before relying on aggregated fee totals.",
        },
        {
            "code": "corrupt_execution_records",
            "severity": "blocking",
            "explanation": "Stored execution records failed schema, numeric, sequence/timestamp, or quantity/VWAP reconciliation checks and were suppressed fail-closed.",
            "recommended_action": "Inspect persisted order and execution tranches for ledger inconsistency.",
        },
        {
            "code": "unknown_legacy",
            "severity": "informational",
            "explanation": "Historical record lacks a valid server-signed attribution HMAC proof bound to server-owned order fields; agent/provider metadata is suppressed fail-closed.",
            "recommended_action": "Only rely on attribution records where attribution_source == 'server_derived'.",
        },
        {
            "code": "TRADING_HALTED",
            "severity": "warning",
            "explanation": "Close-only kill switch is active on the paper portfolio; BUY entries are blocked while SELL exits remain permitted.",
            "recommended_action": "Review drawdown metrics and explicitly re-enable paper trading in portfolio settings when safe.",
        },
    ],
}

_SAFE_SLUG_PART_RE = re.compile(r"[^a-z0-9_-]+")
_STRICT_NONNEG_INT_RE = re.compile(r"^[0-9]+$", re.ASCII)


def _norm_dt(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _build_starter_portfolio_slug(user: BetaUser) -> str:
    clean_u = _SAFE_SLUG_PART_RE.sub("_", (user.username or "user").lower()).strip("_-") or "user"
    suffix = (user.user_id or "0000")[-4:].lower()
    slug = f"beta_{clean_u[:28]}_{suffix}"
    return slug[:48]


def provision_starter_portfolio(
    db: Session,
    *,
    user_id: str,
    requested_portfolio: Optional[str] = None,
    initial_cash_usd: float = 10000.0,
    client_ip: Optional[str] = None,
) -> Dict[str, Any]:
    """Idempotently provision a starter paper portfolio + synthetic journal walkthrough for `user_id`."""
    user = db.query(BetaUser).filter(BetaUser.user_id == user_id, BetaUser.status == "active").first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active beta user not found")

    now = utc_now()
    if user.onboarding_started_at is None:
        user.onboarding_started_at = now

    existing_starter = (
        db.query(BetaPortfolioGrant)
        .filter(
            BetaPortfolioGrant.user_id == user.user_id,
            BetaPortfolioGrant.is_starter == True,
            BetaPortfolioGrant.status == "active",
        )
        .first()
    )
    if existing_starter:
        if user.onboarding_completed_at is None:
            user.onboarding_completed_at = now
            user.updated_at = now
        cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == existing_starter.portfolio).first()
        runs = db.query(ResearchRun).filter(ResearchRun.portfolio == existing_starter.portfolio).order_by(ResearchRun.run_id.asc()).all()
        decisions = db.query(ResearchDecision).filter(ResearchDecision.portfolio == existing_starter.portfolio).order_by(ResearchDecision.decision_id.asc()).all()
        db.commit()
        return {
            "status": "success",
            "created": False,
            "portfolio": existing_starter.portfolio,
            "mode": "paper",
            "paper_cash_usd": float(cfg.paper_cash_usd) if cfg else float(initial_cash_usd),
            "starter_run_id": runs[0].run_id if runs else None,
            "starter_decision_id": decisions[0].decision_id if decisions else None,
            "onboarding_started_at": _norm_dt(user.onboarding_started_at).isoformat() if user.onboarding_started_at else None,
            "onboarding_completed_at": _norm_dt(user.onboarding_completed_at).isoformat() if user.onboarding_completed_at else None,
            "disclosures": BETA_DISCLOSURES,
        }

    if requested_portfolio:
        pf = validate_portfolio_slug_strict(requested_portfolio)
    else:
        pf = _build_starter_portfolio_slug(user)

    grant_info = grant_beta_portfolio(
        db,
        user_id=user.user_id,
        portfolio=pf,
        initial_cash_usd=initial_cash_usd,
        max_positions=10,
        max_order_usd=1000.0,
        max_drawdown_pct=15.0,
        is_starter=True,
        actor_type="BETA_USER",
        client_ip=client_ip,
        commit=False,
    )

    journal = PostgresResearchJournal(db)
    policy = Policy(paper=True, read_portfolios=frozenset({pf}), write_portfolios=frozenset({pf}))
    attribution = build_server_attribution(Role.MUSE, provider="internal", model="beta-starter-v1").model_dump()
    starter_run_id = f"run_starter_{secrets.token_hex(6)}"
    starter_dec_id = f"dec_starter_{secrets.token_hex(6)}"

    journal.create_run(
        policy,
        {
            "run_id": starter_run_id,
            "idempotency_key": f"idem_{starter_run_id}",
            "portfolio": pf,
            "status": "succeeded",
            "strategy_version": "beta_starter_v1",
            "rule_version": "paper_walkthrough_v1",
            "summary": "Synthetic starter onboarding run: verified paper portfolio limits and zero live broker access.",
        },
        attribution=attribution,
    )
    journal.create_decision(
        policy,
        {
            "decision_id": starter_dec_id,
            "idempotency_key": f"idem_{starter_dec_id}",
            "run_id": starter_run_id,
            "portfolio": pf,
            "action": "NO_ACTION",
            "ticker": "SPY",
            "thesis": "Starter onboarding walkthrough (synthetic): observe paper risk limits before submitting simulated orders.",
            "rule_version": "paper_walkthrough_v1",
            "source_urls": [],
        },
        attribution=attribution,
    )

    user.onboarding_completed_at = user.onboarding_completed_at or utc_now()
    user.updated_at = utc_now()
    record_audit_event(
        db,
        actor_type="BETA_USER",
        actor_user_id=user.user_id,
        action="BETA_ONBOARDING_COMPLETED",
        outcome="SUCCESS",
        target_type="portfolio",
        target_id=pf,
        client_ip=client_ip,
        detail={"portfolio": pf, "starter_run_id": starter_run_id},
    )
    db.commit()

    return {
        "status": "success",
        "created": True,
        "portfolio": pf,
        "mode": "paper",
        "paper_cash_usd": grant_info["paper_cash_usd"],
        "starter_run_id": starter_run_id,
        "starter_decision_id": starter_dec_id,
        "onboarding_started_at": _norm_dt(user.onboarding_started_at).isoformat() if user.onboarding_started_at else None,
        "onboarding_completed_at": _norm_dt(user.onboarding_completed_at).isoformat() if user.onboarding_completed_at else None,
        "disclosures": BETA_DISCLOSURES,
    }


def record_core_flow_completion(
    db: Session,
    *,
    user_id: str,
    unaided: bool = True,
    portfolio: Optional[str] = None,
    client_ip: Optional[str] = None,
) -> Dict[str, Any]:
    user = db.query(BetaUser).filter(BetaUser.user_id == user_id, BetaUser.status == "active").first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active beta user not found")

    if portfolio:
        pf = validate_portfolio_slug_strict(portfolio)
        grant = (
            db.query(BetaPortfolioGrant)
            .filter(
                BetaPortfolioGrant.user_id == user_id,
                BetaPortfolioGrant.portfolio == pf,
                BetaPortfolioGrant.status == "active",
            )
            .first()
        )
        if not grant:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden: Portfolio not owned by principal")

    now = utc_now()
    if user.onboarding_started_at is None:
        user.onboarding_started_at = now
    if user.onboarding_completed_at is None:
        user.onboarding_completed_at = now
    user.core_flow_completions = int(user.core_flow_completions or 0) + 1
    if unaided and user.unaided_core_flow_at is None:
        user.unaided_core_flow_at = now
    user.updated_at = now

    record_audit_event(
        db,
        actor_type="BETA_USER",
        actor_user_id=user.user_id,
        action="BETA_CORE_FLOW_COMPLETED",
        outcome="SUCCESS",
        target_type="beta_user",
        target_id=user.user_id,
        client_ip=client_ip,
        detail={"unaided": bool(unaided), "completions": user.core_flow_completions},
    )
    db.commit()
    db.refresh(user)
    return {
        "status": "success",
        "user_id": user.user_id,
        "core_flow_completions": int(user.core_flow_completions),
        "unaided_core_flow_at": _norm_dt(user.unaided_core_flow_at).isoformat() if user.unaided_core_flow_at else None,
    }


def _parse_strict_finite_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, str) and not val.strip():
        return None
    try:
        parsed = float(val)
    except Exception:
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def _parse_strict_nonneg_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if val >= 0 else None
    if isinstance(val, float):
        if math.isfinite(val) and val >= 0 and val.is_integer():
            return int(val)
        return None
    if isinstance(val, str):
        s = val.strip()
        if not s or not _STRICT_NONNEG_INT_RE.fullmatch(s):
            return None
        return int(s)
    return None


def _validate_execution_timestamp(tr: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    chosen_ts: Optional[str] = None
    for key in ("executed_at", "timestamp", "time"):
        if key in tr and tr[key] is not None:
            raw_val = tr[key]
            if not isinstance(raw_val, str):
                return False, None
            s = raw_val.strip()
            if not s:
                return False, None
            s_iso = f"{s[:-1]}+00:00" if s.endswith(("Z", "z")) else s
            try:
                datetime.fromisoformat(s_iso)
            except Exception:
                return False, None
            if chosen_ts is None:
                chosen_ts = raw_val
    return True, chosen_ts


def _serialize_export_order(o: MuseOrder) -> Dict[str, Any]:
    sig_snap = None
    if o.signal_snapshot:
        try:
            sig_snap = strip_internal_attribution_proof(json.loads(o.signal_snapshot))
        except Exception:
            sig_snap = None

    sanitized_recs: List[Dict[str, Any]] = []
    total_fee_usd: Optional[float] = None
    fee_provenance_status = "none"

    exec_raw = getattr(o, "execution_records", None)
    has_exec_raw = exec_raw is not None and str(exec_raw).strip() != ""
    filled_qty_val = _parse_strict_finite_float(getattr(o, "filled_qty", None))
    filled_qty_out = filled_qty_val if filled_qty_val is not None else 0.0
    order_qty_val = _parse_strict_finite_float(getattr(o, "quantity", None))
    limit_px_val = _parse_strict_finite_float(getattr(o, "limit_price", None))
    avg_fill_px_val = _parse_strict_finite_float(getattr(o, "avg_fill_price", None))

    if has_exec_raw:
        try:
            parsed = json.loads(exec_raw) if isinstance(exec_raw, str) else exec_raw
            if isinstance(parsed, dict) and isinstance(parsed.get("executions"), list):
                raw_list = parsed["executions"]
            elif isinstance(parsed, list):
                raw_list = parsed
            else:
                raw_list = None
        except Exception:
            raw_list = None

        if raw_list is None:
            fee_provenance_status = "corrupt_execution_records"
            total_fee_usd = None
        elif len(raw_list) == 0:
            if filled_qty_val is not None and filled_qty_val == 0 and (o.status or "").upper() != "FILLED":
                fee_provenance_status = "none"
                total_fee_usd = 0.0
            else:
                fee_provenance_status = "corrupt_execution_records"
                total_fee_usd = None
        else:
            corrupt = False
            missing_fee = False
            candidate_recs: List[Dict[str, Any]] = []
            exec_sum_qty = 0.0
            exec_sum_val = 0.0

            for idx, tr in enumerate(raw_list):
                if not isinstance(tr, dict):
                    corrupt = True
                    break

                t_qty = _parse_strict_finite_float(tr.get("qty"))
                t_px = _parse_strict_finite_float(tr.get("price"))
                if t_qty is None or t_qty <= 0 or t_px is None or t_px <= 0:
                    corrupt = True
                    break

                if "fee" not in tr or tr["fee"] is None:
                    missing_fee = True
                    t_fee: Optional[float] = None
                else:
                    t_fee = _parse_strict_finite_float(tr["fee"])
                    if t_fee is None or t_fee < 0:
                        corrupt = True
                        break

                if "seq" not in tr:
                    seq_val = idx + 1
                else:
                    parsed_seq = _parse_strict_nonneg_int(tr["seq"])
                    if parsed_seq is None:
                        corrupt = True
                        break
                    seq_val = parsed_seq

                ns_val: Optional[int] = None
                if "exec_time_ns" in tr and tr["exec_time_ns"] is not None:
                    ns_val = _parse_strict_nonneg_int(tr["exec_time_ns"])
                    if ns_val is None:
                        corrupt = True
                        break

                ts_ok, ts_val = _validate_execution_timestamp(tr)
                if not ts_ok:
                    corrupt = True
                    break

                exec_sum_qty += t_qty
                exec_sum_val += t_qty * t_px
                item: Dict[str, Any] = {
                    "seq": seq_val,
                    "qty": t_qty,
                    "price": t_px,
                    "fee": round(t_fee, 4) if t_fee is not None else None,
                    "executed_at": ts_val,
                }
                if ns_val is not None:
                    item["exec_time_ns"] = ns_val
                if tr.get("source") is not None:
                    item["source"] = str(tr["source"])
                candidate_recs.append(item)

            if corrupt or not candidate_recs:
                sanitized_recs = []
                total_fee_usd = None
                fee_provenance_status = "corrupt_execution_records"
            else:
                qty_ok = (
                    filled_qty_val is not None
                    and filled_qty_val > 0
                    and abs(filled_qty_val - exec_sum_qty) <= 1e-4
                )
                exec_vwap = round(exec_sum_val / exec_sum_qty, 4) if exec_sum_qty > 0 else None
                vwap_ok = (
                    avg_fill_px_val is not None
                    and avg_fill_px_val > 0
                    and exec_vwap is not None
                    and abs(exec_vwap - avg_fill_px_val) <= 1e-3
                )
                if not (qty_ok and vwap_ok):
                    sanitized_recs = []
                    total_fee_usd = None
                    fee_provenance_status = "corrupt_execution_records"
                elif missing_fee:
                    sanitized_recs = []
                    total_fee_usd = None
                    fee_provenance_status = "UNVERIFIABLE_EXECUTION_FEE"
                else:
                    computed_fee = round(sum(float(r["fee"]) for r in candidate_recs), 2)
                    backfills = [r for r in candidate_recs if r.get("source") == "legacy_backfill"]
                    raw_cum_fee = getattr(o, "cumulative_fee", None)
                    if len(backfills) == len(candidate_recs) and raw_cum_fee is not None:
                        row_cum_fee = _parse_strict_finite_float(raw_cum_fee)
                        if row_cum_fee is None or abs(computed_fee - row_cum_fee) > 0.01:
                            sanitized_recs = []
                            total_fee_usd = None
                            fee_provenance_status = "UNVERIFIABLE_LEGACY_FEE"
                        else:
                            sanitized_recs = candidate_recs
                            total_fee_usd = computed_fee
                            fee_provenance_status = "verified_execution_records"
                    else:
                        sanitized_recs = candidate_recs
                        total_fee_usd = computed_fee
                        fee_provenance_status = "verified_execution_records"
    else:
        if filled_qty_val is not None and filled_qty_val == 0 and (o.status or "").upper() != "FILLED":
            fee_provenance_status = "none"
            total_fee_usd = 0.0
        else:
            is_verified, verified_fee, _, _ = verify_legacy_fee_provenance(
                order=o,
                total_qty=filled_qty_val or float(order_qty_val or 0.0),
            )
            verified_fee_val = _parse_strict_finite_float(verified_fee)
            if is_verified and verified_fee_val is not None and verified_fee_val >= 0:
                total_fee_usd = round(verified_fee_val, 2)
                fee_provenance_status = "verified_legacy_column"
            else:
                total_fee_usd = None
                fee_provenance_status = "UNVERIFIABLE_LEGACY_FEE"

    return {
        "client_order_id": o.client_order_id,
        "broker_order_id": o.broker_order_id,
        "mode": o.mode,
        "symbol": o.symbol,
        "side": o.side,
        "order_type": o.order_type,
        "limit_price": limit_px_val,
        "quantity": order_qty_val,
        "filled_qty": filled_qty_out,
        "avg_fill_price": avg_fill_px_val if (avg_fill_px_val is not None and avg_fill_px_val > 0) else None,
        "status": o.status,
        "reason": o.reason,
        "execution_records": sanitized_recs,
        "total_fee_usd": total_fee_usd,
        "fee_provenance_status": fee_provenance_status,
        "signal_snapshot": sig_snap,
        "agent_attribution": extract_order_attribution(o).model_dump(),
        "created_at": _norm_dt(o.created_at).isoformat() if o.created_at else None,
    }


def export_beta_user_data(
    db: Session,
    *,
    user_id: str,
    actor_type: str = "BETA_USER",
    client_ip: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a strictly self-scoped, secret-free JSON export of a beta user's entire data footprint."""
    user = db.query(BetaUser).filter(BetaUser.user_id == user_id).first()
    if not user or user.status == "deleted":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Beta user not found")

    grants = (
        db.query(BetaPortfolioGrant)
        .filter(BetaPortfolioGrant.user_id == user.user_id)
        .order_by(BetaPortfolioGrant.created_at.asc())
        .all()
    )
    owned_portfolios = [g.portfolio for g in grants]

    agent_creds = (
        db.query(BetaAgentCredential)
        .filter(BetaAgentCredential.user_id == user.user_id)
        .order_by(BetaAgentCredential.created_at.asc())
        .all()
    )
    sessions = (
        db.query(BetaSession)
        .filter(BetaSession.user_id == user.user_id)
        .order_by(BetaSession.created_at.asc())
        .all()
    )
    jobs = (
        db.query(BetaJobRun)
        .filter(BetaJobRun.user_id == user.user_id)
        .order_by(BetaJobRun.created_at.asc())
        .all()
    )
    audit_rows = (
        db.query(BetaAuditEvent)
        .filter(BetaAuditEvent.actor_user_id == user.user_id)
        .order_by(BetaAuditEvent.created_at.asc())
        .all()
    )

    portfolios_bundle: Dict[str, Any] = {}
    for pf in owned_portfolios:
        cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == pf).first()
        positions = db.query(MusePosition).filter(MusePosition.portfolio == pf).all()
        orders = db.query(MuseOrder).filter(MuseOrder.portfolio == pf).order_by(MuseOrder.created_at.asc()).all()
        previews = db.query(MuseOrderPreview).filter(MuseOrderPreview.portfolio == pf).order_by(MuseOrderPreview.created_at.asc()).all()
        alerts = db.query(MuseAlert).filter(MuseAlert.portfolio == pf).order_by(MuseAlert.created_at.asc()).all()
        alert_events = db.query(MuseAlertEvent).filter(MuseAlertEvent.portfolio == pf).order_by(MuseAlertEvent.triggered_at.asc()).all()
        nav_snaps = db.query(MuseNavSnapshot).filter(MuseNavSnapshot.portfolio == pf).order_by(MuseNavSnapshot.created_at.asc()).all()
        runs = db.query(ResearchRun).filter(ResearchRun.portfolio == pf).order_by(ResearchRun.run_id.asc()).all()
        decisions = db.query(ResearchDecision).filter(ResearchDecision.portfolio == pf).order_by(ResearchDecision.decision_id.asc()).all()

        portfolios_bundle[pf] = {
            "config": {
                "portfolio": cfg.portfolio,
                "mode": cfg.mode,
                "trading_halted": bool(cfg.trading_halted),
                "paper_cash_usd": float(cfg.paper_cash_usd),
                "max_positions": cfg.max_positions,
                "max_order_usd": float(cfg.max_order_usd),
                "max_drawdown_pct": float(cfg.max_drawdown_pct or 0.0),
                "paper_high_water_mark_usd": float(cfg.paper_high_water_mark_usd or 0.0),
            } if cfg else None,
            "positions": [
                {
                    "symbol": p.symbol,
                    "mode": p.mode,
                    "quantity": float(p.quantity),
                    "avg_cost": float(p.avg_cost),
                    "last_price": float(p.last_price),
                    "market_value": float(p.market_value),
                    "unrealized_pnl": float(p.unrealized_pnl),
                    "currency": p.currency,
                }
                for p in positions
            ],
            "orders": [
                _serialize_export_order(o)
                for o in orders
            ],
            "order_previews": [
                {
                    "preview_id": pv.preview_id,
                    "client_order_id": pv.client_order_id,
                    "symbol": pv.symbol,
                    "side": pv.side,
                    "quantity": float(pv.quantity),
                    "status": pv.status,
                    "created_at": _norm_dt(pv.created_at).isoformat() if pv.created_at else None,
                }
                for pv in previews
            ],
            "alerts": [
                {
                    "id": a.id,
                    "symbol": a.symbol,
                    "condition": a.condition,
                    "price": float(a.price),
                    "active": bool(a.active),
                }
                for a in alerts
            ],
            "alert_events": [
                {
                    "id": ev.id,
                    "alert_id": ev.alert_id,
                    "symbol": ev.symbol,
                    "condition": ev.condition,
                    "price_at_trigger": float(ev.price_at_trigger),
                    "acknowledged": bool(ev.acknowledged),
                }
                for ev in alert_events
            ],
            "nav_snapshots": [
                {
                    "total_nav_usd": float(n.total_nav_usd),
                    "cash_usd": float(n.cash_usd),
                    "drawdown_pct": float(n.drawdown_pct),
                    "created_at": _norm_dt(n.created_at).isoformat() if n.created_at else None,
                }
                for n in nav_snaps
            ],
            "research_runs": [json.loads(r.document_json) for r in runs],
            "research_decisions": [json.loads(d.document_json) for d in decisions],
        }

    return {
        "export_version": "phase5-v1",
        "exported_at": utc_now().isoformat(),
        "user": serialize_beta_user(user),
        "portfolio_grants": [
            {
                "grant_id": g.grant_id,
                "portfolio": g.portfolio,
                "mode": g.mode,
                "access_level": g.access_level,
                "is_starter": bool(g.is_starter),
                "status": g.status,
                "created_at": _norm_dt(g.created_at).isoformat() if g.created_at else None,
                "revoked_at": _norm_dt(g.revoked_at).isoformat() if g.revoked_at else None,
            }
            for g in grants
        ],
        "agent_credentials": [
            {
                "cred_id": c.cred_id,
                "agent_name": c.agent_name,
                "provider": c.provider,
                "model": c.model,
                "scopes": [s for s in (c.scopes or "").split(",") if s],
                "token_prefix": c.token_prefix,
                "created_at": _norm_dt(c.created_at).isoformat() if c.created_at else None,
                "expires_at": _norm_dt(c.expires_at).isoformat() if c.expires_at else None,
                "revoked_at": _norm_dt(c.revoked_at).isoformat() if c.revoked_at else None,
            }
            for c in agent_creds
        ],
        "sessions": [
            {
                "session_id": s.session_id,
                "scopes": [sc for sc in (s.scopes or "").split(",") if sc],
                "created_at": _norm_dt(s.created_at).isoformat() if s.created_at else None,
                "expires_at": _norm_dt(s.expires_at).isoformat() if s.expires_at else None,
                "revoked_at": _norm_dt(s.revoked_at).isoformat() if s.revoked_at else None,
            }
            for s in sessions
        ],
        "portfolios": portfolios_bundle,
        "durable_jobs": [
            {
                "job_id": j.job_id,
                "portfolio": j.portfolio,
                "schedule_key": j.schedule_key,
                "expected_run_key": j.expected_run_key,
                "status": j.status,
                "attempt": int(j.attempt or 0),
                "failure_code": j.failure_code,
                "run_id": j.run_id,
                "created_at": _norm_dt(j.created_at).isoformat() if j.created_at else None,
            }
            for j in jobs
        ],
        "audit_events": [
            {
                "event_id": e.event_id,
                "actor_type": e.actor_type,
                "action": e.action,
                "outcome": e.outcome,
                "target_type": e.target_type,
                "target_id": e.target_id,
                "detail": json.loads(e.detail_json or "{}"),
                "created_at": _norm_dt(e.created_at).isoformat() if e.created_at else None,
            }
            for e in audit_rows
        ],
    }


def delete_beta_user_data(
    db: Session,
    *,
    user_id: str,
    actor_type: str = "BETA_USER",
    client_ip: Optional[str] = None,
) -> Dict[str, Any]:
    """Atomically cascade-delete a beta user, their credentials, grants, jobs, and owned ledgers.

    Leaves other tenants completely untouched and emits only a non-identifying redacted deletion tombstone.
    """
    user = db.query(BetaUser).filter(BetaUser.user_id == user_id).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Beta user not found")

    grants = db.query(BetaPortfolioGrant).filter(BetaPortfolioGrant.user_id == user.user_id).all()
    owned_portfolios = [g.portfolio for g in grants]

    for pf in owned_portfolios:
        purge_portfolio_ledger_data(db, pf)

    jobs_deleted = db.query(BetaJobRun).filter(BetaJobRun.user_id == user.user_id).delete(synchronize_session=False)
    grants_deleted = db.query(BetaPortfolioGrant).filter(BetaPortfolioGrant.user_id == user.user_id).delete(synchronize_session=False)
    creds_deleted = db.query(BetaAgentCredential).filter(BetaAgentCredential.user_id == user.user_id).delete(synchronize_session=False)
    rec_deleted = db.query(BetaRecoveryToken).filter(BetaRecoveryToken.user_id == user.user_id).delete(synchronize_session=False)
    sess_deleted = db.query(BetaSession).filter(BetaSession.user_id == user.user_id).delete(synchronize_session=False)
    db.query(BetaAuditEvent).filter(
        (BetaAuditEvent.actor_user_id == user.user_id) | (BetaAuditEvent.target_id == user.user_id)
    ).delete(synchronize_session=False)

    redacted_ref = f"redacted_{sha256_hex(user.user_id)[:12]}"
    db.delete(user)
    db.flush()

    record_audit_event(
        db,
        actor_type=actor_type,
        actor_user_id=None,
        action="BETA_USER_CASCADE_DELETED",
        outcome="DELETED",
        target_type="beta_user_redacted",
        target_id=redacted_ref,
        client_ip=client_ip,
        detail={
            "portfolios_purged": len(owned_portfolios),
            "jobs_deleted": int(jobs_deleted or 0),
            "credentials_deleted": int(creds_deleted or 0),
            "sessions_deleted": int(sess_deleted or 0),
        },
    )
    db.commit()

    return {
        "status": "deleted",
        "redacted_reference": redacted_ref,
        "portfolios_purged": len(owned_portfolios),
        "jobs_deleted": int(jobs_deleted or 0),
        "grants_deleted": int(grants_deleted or 0),
        "credentials_deleted": int(creds_deleted or 0),
        "recovery_tokens_deleted": int(rec_deleted or 0),
        "sessions_deleted": int(sess_deleted or 0),
    }
