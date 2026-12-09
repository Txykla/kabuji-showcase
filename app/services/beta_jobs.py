"""Phase 5 durable job scheduler, retry/backoff engine, crash recovery, and concurrency guard (Workstream 5.3)."""

from datetime import datetime, timedelta, timezone
import json
import math
import re
import secrets
import time
from typing import Any, Dict, FrozenSet, Iterable, List, Optional

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import Role
from app.beta_database import (
    BETA_SCHEMA_NAME,
    BetaJobRun,
    BetaPortfolioGrant,
    utc_now,
)
from app.database import MuseConfig, MuseOrder, MusePosition
from app.schemas.research_journal import Policy
from app.services.agent_positions import build_server_attribution, sign_order_attribution
from app.services.beta_auth import (
    ALLOWED_AGENT_SCOPES,
    FULL_BETA_USER_SCOPES,
    SCOPE_BETA_USER,
    SCOPE_JOURNAL_WRITE,
    SCOPE_PAPER_EXECUTE,
    record_audit_event,
)
from app.services.beta_ownership import (
    authorize_portfolio_access,
    static_pool_guard,
    validate_portfolio_slug_strict,
)
from app.services.journal_postgres import PostgresResearchJournal
from app.services.paper_fill_engine import simulate_paper_fill


JOB_STATUS_SCHEDULED = "SCHEDULED"
JOB_STATUS_RUNNING = "RUNNING"
JOB_STATUS_RETRY_WAIT = "RETRY_WAIT"
JOB_STATUS_SUCCEEDED = "SUCCEEDED"
JOB_STATUS_FAILED = "FAILED"
JOB_STATUS_MISSED = "MISSED"
JOB_STATUS_CANCELLED = "CANCELLED"

ALL_JOB_STATUSES = frozenset({
    JOB_STATUS_SCHEDULED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_RETRY_WAIT,
    JOB_STATUS_SUCCEEDED,
    JOB_STATUS_FAILED,
    JOB_STATUS_MISSED,
    JOB_STATUS_CANCELLED,
})

ALLOWED_JOB_ACTIONS = frozenset({"NO_ACTION", "BUY", "SELL"})
TRADE_JOB_ACTIONS = frozenset({"BUY", "SELL"})
ALLOWED_JOB_SCOPES = frozenset({SCOPE_BETA_USER, *ALLOWED_AGENT_SCOPES})

_SCHEDULE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_.:-]{1,63}$", re.ASCII)
_EXPECTED_RUN_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{1,127}$", re.ASCII)
_SYMBOL_RE = re.compile(r"^[A-Z0-9._-]{1,20}$", re.ASCII)
_DEFAULT_QUOTE_MAX_AGE_SECONDS = 300
_DEFAULT_WINDOW_GRACE_SECONDS = 3600


def _norm_dt(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _parse_scope_set(raw_scopes: Optional[Any]) -> FrozenSet[str]:
    if raw_scopes is None:
        return frozenset()
    parts = raw_scopes.split(",") if isinstance(raw_scopes, str) else raw_scopes
    return frozenset(
        str(s).strip().lower()
        for s in parts
        if str(s).strip().lower() in ALLOWED_JOB_SCOPES
    )


def _has_journal_job_capability(scopes: FrozenSet[str]) -> bool:
    return (
        SCOPE_BETA_USER in scopes
        or SCOPE_JOURNAL_WRITE in scopes
        or SCOPE_PAPER_EXECUTE in scopes
    )


def _has_paper_execute_capability(scopes: FrozenSet[str]) -> bool:
    return SCOPE_PAPER_EXECUTE in scopes


def _extract_job_order_spec(payload: Dict[str, Any]) -> Dict[str, Any]:
    raw_action = str(payload.get("action") or "NO_ACTION").strip().upper()
    if raw_action not in ALLOWED_JOB_ACTIONS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unsupported job action '{raw_action}'; must be one of BUY, SELL, NO_ACTION.",
        )
    scenario = str(payload.get("scenario") or "normal").strip().lower()
    symbol = str(payload.get("symbol") or payload.get("ticker") or "SPY").strip().upper()
    raw_order_type = str(payload.get("order_type") or payload.get("type") or "MARKET").strip().upper()
    if raw_order_type not in ("MARKET", "LIMIT"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unsupported order_type '{raw_order_type}'; must be MARKET or LIMIT.",
        )

    qty_val: float = 0.0
    market_px_val: Optional[float] = None
    limit_px_val: Optional[float] = None

    if raw_action in TRADE_JOB_ACTIONS:
        if not symbol or not _SYMBOL_RE.fullmatch(symbol):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Trade job requires a valid symbol.",
            )
        try:
            qty_val = float(payload.get("qty"))
        except Exception:
            qty_val = -1.0
        if not math.isfinite(qty_val) or qty_val <= 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Trade job quantity (qty) must be a finite positive number.",
            )

        p_val: Optional[float] = None
        if payload.get("price") is not None:
            try:
                p_val = float(payload.get("price"))
            except Exception:
                p_val = -1.0
            if not math.isfinite(p_val) or p_val <= 0:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Job price must be a finite positive number when supplied.",
                )

        lp_val: Optional[float] = None
        if payload.get("limit_price") is not None:
            try:
                lp_val = float(payload.get("limit_price"))
            except Exception:
                lp_val = -1.0
            if not math.isfinite(lp_val) or lp_val <= 0:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Job limit_price must be a finite positive number when supplied.",
                )

        if raw_order_type == "LIMIT":
            if lp_val is not None:
                limit_px_val = lp_val
                market_px_val = p_val
            elif p_val is not None:
                limit_px_val = p_val
                market_px_val = None
            elif scenario != "stale_quote":
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="LIMIT trade job requires positive limit_price or price.",
                )
        else:
            market_px_val = p_val

    return {
        "action": raw_action,
        "scenario": scenario,
        "symbol": symbol,
        "order_type": raw_order_type,
        "qty": qty_val,
        "market_price": market_px_val,
        "limit_price": limit_px_val,
    }


def _classify_risk_failure_code(reasons: List[str], order_status: str) -> str:
    joined = " | ".join(reasons)
    if any(str(r).startswith("TRADING_HALTED") for r in reasons) or order_status == "SKIPPED_TRADING_HALTED":
        return "TRADING_HALTED"
    if any(str(r).startswith("PRICE_BAND_EXCEEDED") for r in reasons) or "PRICE_BAND_EXCEEDED" in joined:
        return "PRICE_BAND_EXCEEDED"
    if order_status.startswith("REJECTED_INSUFFICIENT_CASH"):
        return "INSUFFICIENT_CASH"
    if order_status == "REJECTED_INSUFFICIENT_POSITION":
        return "INSUFFICIENT_POSITION"
    return "RISK_LIMIT_EXCEEDED"


def _fence_update_job(
    db: Session,
    *,
    job_id: str,
    expected_generation: int,
    lease_token: str,
    values: Dict[Any, Any],
) -> bool:
    updated = (
        db.query(BetaJobRun)
        .filter(
            BetaJobRun.job_id == job_id,
            BetaJobRun.status == JOB_STATUS_RUNNING,
            BetaJobRun.claim_generation == expected_generation,
            BetaJobRun.lease_token == lease_token,
        )
        .update(values, synchronize_session=False)
    )
    return updated == 1


def _reload_job(db: Session, job_id: str) -> Optional[BetaJobRun]:
    """Expire stale identity-map state before loading `BetaJobRun` after conditional `UPDATE`s."""
    db.expire_all()
    return db.query(BetaJobRun).filter(BetaJobRun.job_id == job_id).first()


def serialize_beta_job(job: BetaJobRun) -> Dict[str, Any]:
    try:
        payload = json.loads(job.payload_json) if job.payload_json else {}
    except Exception:
        payload = {}
    try:
        result = json.loads(job.result_json) if job.result_json else None
    except Exception:
        result = None
    return {
        "job_id": job.job_id,
        "user_id": job.user_id,
        "portfolio": job.portfolio,
        "schedule_key": job.schedule_key,
        "scheduled_for": _norm_dt(job.scheduled_for).isoformat() if job.scheduled_for else None,
        "expected_run_key": job.expected_run_key,
        "status": job.status,
        "authorized_scopes": sorted(_parse_scope_set(getattr(job, "authorized_scopes", ""))),
        "attempt": int(job.attempt or 0),
        "max_attempts": int(job.max_attempts or 1),
        "backoff_seconds": int(job.backoff_seconds or 0),
        "claim_generation": int(getattr(job, "claim_generation", 0) or 0),
        "next_retry_at": _norm_dt(job.next_retry_at).isoformat() if job.next_retry_at else None,
        "locked_by": job.locked_by,
        "started_at": _norm_dt(job.started_at).isoformat() if job.started_at else None,
        "heartbeat_at": _norm_dt(job.heartbeat_at).isoformat() if job.heartbeat_at else None,
        "finished_at": _norm_dt(job.finished_at).isoformat() if job.finished_at else None,
        "failure_code": job.failure_code,
        "last_error": job.last_error,
        "run_id": job.run_id,
        "payload": payload,
        "result": result,
        "created_at": _norm_dt(job.created_at).isoformat() if job.created_at else None,
        "updated_at": _norm_dt(job.updated_at).isoformat() if job.updated_at else None,
    }


def schedule_beta_job(
    db: Session,
    *,
    user_id: str,
    portfolio: str,
    schedule_key: str,
    scheduled_for: Optional[datetime] = None,
    expected_run_key: Optional[str] = None,
    max_attempts: int = 3,
    backoff_seconds: int = 15,
    window_grace_seconds: int = _DEFAULT_WINDOW_GRACE_SECONDS,
    payload: Optional[Dict[str, Any]] = None,
    principal_scopes: Optional[Iterable[str]] = None,
    client_ip: Optional[str] = None,
) -> Dict[str, Any]:
    """Schedule a durable paper job bound uniquely by `(portfolio, expected_run_key)`."""
    pf = validate_portfolio_slug_strict(portfolio)
    clean_sched = (schedule_key or "").strip().lower()
    if not _SCHEDULE_KEY_RE.fullmatch(clean_sched):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="schedule_key must be 2-64 alphanumeric/._:- characters starting with alphanumeric.",
        )

    grant = (
        db.query(BetaPortfolioGrant)
        .filter(
            BetaPortfolioGrant.portfolio == pf,
            BetaPortfolioGrant.user_id == user_id,
            BetaPortfolioGrant.status == "active",
            BetaPortfolioGrant.mode == "paper",
        )
        .first()
    )
    if not grant:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Portfolio is not actively owned in paper mode by authenticated principal",
        )

    job_payload = dict(payload or {})
    raw_action = str(job_payload.get("action") or "NO_ACTION").strip().upper()
    if raw_action not in ALLOWED_JOB_ACTIONS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unsupported job action '{raw_action}'; must be one of BUY, SELL, NO_ACTION.",
        )

    # P5R-01: Fail-closed server-side capability enforcement BEFORE idempotency hit or DB insert
    scope_set = _parse_scope_set(principal_scopes)
    if raw_action in TRADE_JOB_ACTIONS:
        if not _has_paper_execute_capability(scope_set):
            record_audit_event(
                db,
                actor_type="BETA_USER",
                actor_user_id=user_id,
                action="BETA_JOB_SCOPE_DENIED",
                outcome="DENY",
                target_type="beta_job_schedule",
                target_id=pf,
                client_ip=client_ip,
                detail={"action": raw_action, "scopes": sorted(scope_set), "required": SCOPE_PAPER_EXECUTE},
                commit=True,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Credential lacks required scope 'paper_execute' to schedule BUY/SELL paper jobs",
            )
    elif not _has_journal_job_capability(scope_set):
        record_audit_event(
            db,
            actor_type="BETA_USER",
            actor_user_id=user_id,
            action="BETA_JOB_SCOPE_DENIED",
            outcome="DENY",
            target_type="beta_job_schedule",
            target_id=pf,
            client_ip=client_ip,
            detail={"action": raw_action, "scopes": sorted(scope_set), "required": SCOPE_JOURNAL_WRITE},
            commit=True,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Principal lacks scope to schedule durable jobs",
        )

    order_spec = _extract_job_order_spec(job_payload)

    now = utc_now()
    sched_dt = _norm_dt(scheduled_for) or now
    run_key = (expected_run_key or f"{clean_sched}:{sched_dt.strftime('%Y-%m-%dT%H:%M')}").strip()
    if not _EXPECTED_RUN_KEY_RE.fullmatch(run_key):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="expected_run_key must be 2-128 safe identifier characters.",
        )

    existing = (
        db.query(BetaJobRun)
        .filter(BetaJobRun.portfolio == pf, BetaJobRun.expected_run_key == run_key)
        .first()
    )
    if existing:
        if existing.user_id != user_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden: Job inaccessible")
        return {
            "created": False,
            "idempotent_hit": True,
            "job": serialize_beta_job(existing),
        }

    scenario = order_spec["scenario"]
    missed = scenario == "missed_window" or (
        window_grace_seconds >= 0 and (now - sched_dt).total_seconds() > float(window_grace_seconds)
    )

    bounded_attempts = max(1, min(int(max_attempts), 10))
    bounded_backoff = max(1, min(int(backoff_seconds), 3600))
    initial_status = JOB_STATUS_MISSED if missed else JOB_STATUS_SCHEDULED

    job = BetaJobRun(
        job_id=f"job_{secrets.token_hex(10)}",
        user_id=user_id,
        portfolio=pf,
        schedule_key=clean_sched,
        scheduled_for=sched_dt,
        expected_run_key=run_key,
        status=initial_status,
        authorized_scopes=",".join(sorted(scope_set)),
        attempt=0,
        max_attempts=bounded_attempts,
        backoff_seconds=bounded_backoff,
        next_retry_at=None,
        locked_by=None,
        claim_generation=0,
        lease_token=None,
        started_at=None,
        heartbeat_at=None,
        finished_at=now if missed else None,
        failure_code="MISSED_SCHEDULE_WINDOW" if missed else None,
        last_error="Configured scheduled window elapsed before job pickup" if missed else None,
        run_id=None,
        payload_json=json.dumps(job_payload, sort_keys=True),
        result_json=None,
        created_at=now,
        updated_at=now,
    )
    db.add(job)
    record_audit_event(
        db,
        actor_type="BETA_USER",
        actor_user_id=user_id,
        action="BETA_JOB_SCHEDULED",
        outcome=initial_status,
        target_type="beta_job",
        target_id=job.job_id,
        client_ip=client_ip,
        detail={
            "portfolio": pf,
            "schedule_key": clean_sched,
            "expected_run_key": run_key,
            "action": order_spec["action"],
        },
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        dup = (
            db.query(BetaJobRun)
            .filter(BetaJobRun.portfolio == pf, BetaJobRun.expected_run_key == run_key)
            .first()
        )
        if dup and dup.user_id == user_id:
            return {
                "created": False,
                "idempotent_hit": True,
                "job": serialize_beta_job(dup),
            }
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden: Conflicting job identity")

    db.refresh(job)
    return {
        "created": True,
        "idempotent_hit": False,
        "job": serialize_beta_job(job),
    }


def _execute_internal_paper_order(
    db: Session,
    *,
    job: BetaJobRun,
    symbol: str,
    side: str,
    qty: float,
    order_type: str = "MARKET",
    limit_price: Optional[float] = None,
    market_price: Optional[float] = None,
    principal_role: Role,
    authorized_scopes: FrozenSet[str] = frozenset(),
    provider: Optional[str],
    model: Optional[str],
) -> Dict[str, Any]:
    """Execute a strict paper-only simulated order under portfolio risk limits and `job_id` idempotency."""

    # P5R-01 belt-and-suspenders capability guard
    if not _has_paper_execute_capability(authorized_scopes):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Credential or job lacks required scope 'paper_execute'",
        )

    client_order_id = f"job_{job.job_id}"
    sym = symbol.strip().upper()
    s_side = side.strip().upper()
    ord_type = (order_type or "MARKET").strip().upper()
    if s_side not in ("BUY", "SELL"):
        raise ValueError(f"Unsupported paper job action side '{side}'")
    if ord_type not in ("MARKET", "LIMIT"):
        raise ValueError(f"Unsupported paper job order_type '{order_type}'")
    if not math.isfinite(qty) or qty <= 0:
        raise ValueError("Paper job quantity must be finite positive")
    if market_price is not None and (not math.isfinite(float(market_price)) or float(market_price) <= 0):
        raise ValueError("Paper job price must be finite positive when supplied")
    if ord_type == "LIMIT" and (limit_price is None or not math.isfinite(float(limit_price)) or float(limit_price) <= 0):
        raise ValueError("Paper LIMIT job limit_price must be finite positive")

    from app.routers.muse import _evaluate_order_risk, _get_portfolio_lock

    with _get_portfolio_lock(job.portfolio):
        cfg = (
            db.query(MuseConfig)
            .filter(MuseConfig.portfolio == job.portfolio)
            .populate_existing()
            .with_for_update()
            .first()
        )
        if cfg is None:
            raise RuntimeError(f"Portfolio '{job.portfolio}' config missing")
        db.refresh(cfg)
        if (cfg.mode or "paper").strip().lower() != "paper":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Durable beta jobs cannot run on live portfolios",
            )

        existing_order = (
            db.query(MuseOrder)
            .filter(MuseOrder.portfolio == job.portfolio, MuseOrder.client_order_id == client_order_id)
            .first()
        )
        if existing_order:
            return {
                "order_status": existing_order.status,
                "client_order_id": existing_order.client_order_id,
                "idempotent_reuse": True,
                "filled_qty": float(existing_order.filled_qty),
                "avg_fill_price": float(existing_order.avg_fill_price) if existing_order.avg_fill_price else None,
            }

        # P5R-02: Enforce centralized portfolio risk evaluator (order size, concentration, positions, turnover, band, halt)
        eff_limit_px = float(limit_price) if (ord_type == "LIMIT" and limit_price is not None) else None
        eff_market_override = float(market_price) if market_price is not None else None
        risk_res = _evaluate_order_risk(
            db,
            cfg,
            sym,
            s_side,
            float(qty),
            ord_type,
            eff_limit_px,
            portfolio=job.portfolio,
            market_price_override=eff_market_override,
            use_stored_position_prices=True,
            commit_on_halt=False,
        )
        if not risk_res.get("passed"):
            reasons = list(risk_res.get("reasons") or ["Order rejected by server risk limits"])
            return {
                "order_status": "REJECTED_RISK_LIMIT",
                "client_order_id": client_order_id,
                "failure_code": _classify_risk_failure_code(reasons, "REJECTED_RISK_LIMIT"),
                "passed": False,
                "reasons": reasons,
                "violations": list(risk_res.get("violations") or reasons),
            }

        eval_market_px = float(risk_res["current_price"])
        fill_res = simulate_paper_fill(
            order_type=ord_type,
            side=s_side,
            quantity=float(qty),
            market_price=eval_market_px,
            limit_price=eff_limit_px,
            fee_per_share=0.005,
            min_fee=0.20,
        )
        if fill_res.status == "REJECTED":
            reasons = [fill_res.reason or "Paper order rejected by fill engine"]
            return {
                "order_status": "REJECTED_RISK_LIMIT",
                "client_order_id": client_order_id,
                "failure_code": _classify_risk_failure_code(reasons, "REJECTED"),
                "passed": False,
                "reasons": reasons,
                "violations": reasons,
            }

        initiated_by = "muse"
        attr = build_server_attribution(Role.MUSE, provider=provider, model=model)
        signed_attr = sign_order_attribution(
            attr,
            portfolio=job.portfolio,
            client_order_id=client_order_id,
            mode="paper",
            symbol=sym,
            side=s_side,
            initiated_by=initiated_by,
        )
        snap_doc = {
            "scheduled_job_id": job.job_id,
            "expected_run_key": job.expected_run_key,
            "agent_attribution": signed_attr,
        }

        if fill_res.status == "PENDING":
            db.add(
                MuseOrder(
                    portfolio=job.portfolio,
                    client_order_id=client_order_id,
                    broker_order_id=f"beta_paper_{job.job_id}",
                    mode="paper",
                    symbol=sym,
                    side=s_side,
                    order_type=ord_type,
                    limit_price=eff_limit_px,
                    quantity=float(qty),
                    filled_qty=0.0,
                    avg_fill_price=None,
                    status="PENDING",
                    reason=f"Durable job {job.expected_run_key}",
                    signal_snapshot=json.dumps(snap_doc),
                    execution_records=None,
                    cumulative_fee=0.0,
                    initiated_by=initiated_by,
                )
            )
            db.flush()
            return {
                "order_status": "PENDING",
                "client_order_id": client_order_id,
                "filled_qty": 0.0,
                "avg_fill_price": None,
                "fee_usd": 0.0,
            }

        actual_px = float(fill_res.avg_fill_price)
        actual_qty = float(fill_res.filled_qty)
        actual_fee = float(fill_res.estimated_fee)
        order_val = round(actual_qty * actual_px, 2)
        order_status = "FILLED" if fill_res.status == "FILLED" else "PARTIAL"

        pos = (
            db.query(MusePosition)
            .filter(
                MusePosition.portfolio == job.portfolio,
                MusePosition.mode == "paper",
                MusePosition.symbol == sym,
            )
            .first()
        )
        if s_side == "BUY":
            total_cost = round(order_val + actual_fee, 2)
            updated = (
                db.query(MuseConfig)
                .filter(MuseConfig.portfolio == job.portfolio, MuseConfig.paper_cash_usd >= total_cost)
                .update({MuseConfig.paper_cash_usd: MuseConfig.paper_cash_usd - total_cost}, synchronize_session=False)
            )
            if updated != 1:
                return {
                    "order_status": "REJECTED_INSUFFICIENT_CASH",
                    "client_order_id": client_order_id,
                    "failure_code": "INSUFFICIENT_CASH",
                    "passed": False,
                    "reasons": [f"INSUFFICIENT_CASH: required ${total_cost:.2f}"],
                    "violations": [f"INSUFFICIENT_CASH: required ${total_cost:.2f}"],
                }
            if pos:
                old_qty = float(pos.quantity)
                old_cost = float(pos.avg_cost)
                new_qty = round(old_qty + actual_qty, 6)
                new_cost = round(((old_qty * old_cost) + order_val + actual_fee) / new_qty, 4)
                pos.quantity = new_qty
                pos.avg_cost = new_cost
                pos.last_price = actual_px
                pos.market_value = round(new_qty * actual_px, 2)
                pos.unrealized_pnl = round((new_qty * actual_px) - (new_qty * new_cost), 2)
            else:
                db.add(
                    MusePosition(
                        portfolio=job.portfolio,
                        mode="paper",
                        symbol=sym,
                        quantity=actual_qty,
                        avg_cost=round((order_val + actual_fee) / actual_qty, 4),
                        last_price=actual_px,
                        market_value=order_val,
                        unrealized_pnl=round(-actual_fee, 2),
                        currency="USD",
                    )
                )
        else:
            if not pos or float(pos.quantity) < actual_qty:
                held = float(pos.quantity) if pos else 0.0
                return {
                    "order_status": "REJECTED_INSUFFICIENT_POSITION",
                    "client_order_id": client_order_id,
                    "failure_code": "INSUFFICIENT_POSITION",
                    "passed": False,
                    "reasons": [f"INSUFFICIENT_POSITION: selling {actual_qty} shares, holding {held:.4f}"],
                    "violations": [f"INSUFFICIENT_POSITION: selling {actual_qty} shares, holding {held:.4f}"],
                }
            net_proceeds = round(order_val - actual_fee, 2)
            if net_proceeds < 0:
                shortfall = round(-net_proceeds, 2)
                updated = (
                    db.query(MuseConfig)
                    .filter(MuseConfig.portfolio == job.portfolio, MuseConfig.paper_cash_usd >= shortfall)
                    .update({MuseConfig.paper_cash_usd: MuseConfig.paper_cash_usd + net_proceeds}, synchronize_session=False)
                )
                if updated != 1:
                    return {
                        "order_status": "REJECTED_INSUFFICIENT_CASH_FOR_FEE",
                        "client_order_id": client_order_id,
                        "failure_code": "INSUFFICIENT_CASH",
                        "passed": False,
                        "reasons": [f"INSUFFICIENT_CASH_FOR_FEE: shortfall ${shortfall:.2f}"],
                        "violations": [f"INSUFFICIENT_CASH_FOR_FEE: shortfall ${shortfall:.2f}"],
                    }
            else:
                db.query(MuseConfig).filter(MuseConfig.portfolio == job.portfolio).update(
                    {MuseConfig.paper_cash_usd: MuseConfig.paper_cash_usd + net_proceeds},
                    synchronize_session=False,
                )
            rem_qty = round(float(pos.quantity) - actual_qty, 6)
            if rem_qty <= 1e-6:
                pos.quantity = 0.0
                pos.avg_cost = 0.0
                pos.market_value = 0.0
                pos.unrealized_pnl = 0.0
            else:
                pos.quantity = rem_qty
                pos.last_price = actual_px
                pos.market_value = round(rem_qty * actual_px, 2)
                pos.unrealized_pnl = round((rem_qty * actual_px) - (rem_qty * float(pos.avg_cost)), 2)

        exec_rec = [{
            "qty": actual_qty,
            "price": actual_px,
            "fee": actual_fee,
            "executed_at": utc_now().isoformat(),
            "exec_time_ns": time.time_ns(),
            "seq": 1,
        }]
        db.add(
            MuseOrder(
                portfolio=job.portfolio,
                client_order_id=client_order_id,
                broker_order_id=f"beta_paper_{job.job_id}",
                mode="paper",
                symbol=sym,
                side=s_side,
                order_type=ord_type,
                limit_price=eff_limit_px,
                quantity=float(qty),
                filled_qty=actual_qty,
                avg_fill_price=actual_px,
                status=order_status,
                reason=f"Durable job {job.expected_run_key}",
                signal_snapshot=json.dumps(snap_doc),
                execution_records=json.dumps(exec_rec),
                cumulative_fee=actual_fee,
                initiated_by=initiated_by,
            )
        )
        db.flush()
        return {
            "order_status": order_status,
            "client_order_id": client_order_id,
            "filled_qty": actual_qty,
            "avg_fill_price": actual_px,
            "fee_usd": actual_fee,
        }


def _after_run_checkpoint(job_id: str) -> None:
    """Lifecycle boundary immediately after Step 2 `create_run` commits with zero locks held."""
    return None


def execute_beta_job(
    db: Session,
    *,
    job_id: str,
    worker_id: str = "worker-1",
    user_id: Optional[str] = None,
    force_retry_now: bool = False,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    caller_scopes: Optional[Iterable[str]] = None,
    client_ip: Optional[str] = None,
) -> Dict[str, Any]:
    """Claim and execute a durable job using DB row locks, scope checks, and `(claim_generation, lease_token)` fencing."""
    with static_pool_guard(db):
        job = db.query(BetaJobRun).filter(BetaJobRun.job_id == job_id).first()
        if not job:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN if user_id else status.HTTP_404_NOT_FOUND,
                detail="Forbidden: Job inaccessible" if user_id else "Job not found",
            )
        if user_id is not None and job.user_id != user_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden: Job inaccessible")

        grant = (
            db.query(BetaPortfolioGrant)
            .filter(
                BetaPortfolioGrant.portfolio == job.portfolio,
                BetaPortfolioGrant.user_id == job.user_id,
                BetaPortfolioGrant.status == "active",
                BetaPortfolioGrant.mode == "paper",
            )
            .first()
        )
        if not grant:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Portfolio grant is inactive or non-paper",
            )

        try:
            payload = json.loads(job.payload_json) if job.payload_json else {}
        except Exception:
            payload = {}

        # P5R-01: Validate effective capability (job.authorized_scopes intersected with caller_scopes if HTTP/caller supplied)
        job_scopes = _parse_scope_set(getattr(job, "authorized_scopes", ""))
        effective_scopes = job_scopes if caller_scopes is None else (job_scopes & _parse_scope_set(caller_scopes))
        raw_action = str(payload.get("action") or "NO_ACTION").strip().upper()
        if raw_action in TRADE_JOB_ACTIONS:
            if not _has_paper_execute_capability(effective_scopes):
                record_audit_event(
                    db,
                    actor_type="BETA_JOB_WORKER" if caller_scopes is None else "BETA_USER",
                    actor_user_id=job.user_id,
                    action="BETA_JOB_SCOPE_DENIED",
                    outcome="DENY",
                    target_type="beta_job",
                    target_id=job.job_id,
                    client_ip=client_ip,
                    detail={"action": raw_action, "effective_scopes": sorted(effective_scopes), "required": SCOPE_PAPER_EXECUTE},
                    commit=True,
                )
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Forbidden: Principal or job lacks required scope 'paper_execute'",
                )
        elif not _has_journal_job_capability(effective_scopes):
            record_audit_event(
                db,
                actor_type="BETA_JOB_WORKER" if caller_scopes is None else "BETA_USER",
                actor_user_id=job.user_id,
                action="BETA_JOB_SCOPE_DENIED",
                outcome="DENY",
                target_type="beta_job",
                target_id=job.job_id,
                client_ip=client_ip,
                detail={"action": raw_action, "effective_scopes": sorted(effective_scopes), "required": SCOPE_JOURNAL_WRITE},
                commit=True,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Principal or job lacks required scope to execute job",
            )

        order_spec = _extract_job_order_spec(payload)

        now = utc_now()

        # Step 1: Atomic DB-backed claim with SELECT ... FOR UPDATE + lease generation minting
        db.expire_all()
        locked_job = (
            db.query(BetaJobRun)
            .filter(BetaJobRun.job_id == job_id)
            .populate_existing()
            .with_for_update()
            .first()
        )
        if not locked_job or locked_job.status not in (JOB_STATUS_SCHEDULED, JOB_STATUS_RETRY_WAIT):
            db.rollback()
            return {
                "claimed": False,
                "reason": f"Job already in state {locked_job.status if locked_job else 'unknown'}",
                "job": serialize_beta_job(locked_job) if locked_job else None,
            }

        if (
            locked_job.status == JOB_STATUS_RETRY_WAIT
            and not force_retry_now
            and locked_job.next_retry_at is not None
            and _norm_dt(locked_job.next_retry_at) > now
        ):
            db.rollback()
            return {
                "claimed": False,
                "reason": "BACKOFF_PENDING",
                "job": serialize_beta_job(locked_job),
            }

        current_gen = int(getattr(locked_job, "claim_generation", 0) or 0)
        next_gen = current_gen + 1
        lease_tok = f"lease_{secrets.token_hex(12)}"
        next_attempt = int(locked_job.attempt or 0) + 1
        max_attempts_val = int(locked_job.max_attempts or 1)
        backoff_val = int(locked_job.backoff_seconds or 15)
        job_user_id = locked_job.user_id
        job_portfolio = locked_job.portfolio
        job_schedule_key = locked_job.schedule_key
        job_expected_run_key = locked_job.expected_run_key

        claim_updated = (
            db.query(BetaJobRun)
            .filter(
                BetaJobRun.job_id == job_id,
                BetaJobRun.status.in_([JOB_STATUS_SCHEDULED, JOB_STATUS_RETRY_WAIT]),
                BetaJobRun.attempt == locked_job.attempt,
                BetaJobRun.claim_generation == current_gen,
            )
            .update(
                {
                    BetaJobRun.status: JOB_STATUS_RUNNING,
                    BetaJobRun.attempt: next_attempt,
                    BetaJobRun.locked_by: worker_id[:128],
                    BetaJobRun.claim_generation: next_gen,
                    BetaJobRun.lease_token: lease_tok,
                    BetaJobRun.started_at: locked_job.started_at or now,
                    BetaJobRun.heartbeat_at: now,
                    BetaJobRun.next_retry_at: None,
                    BetaJobRun.updated_at: now,
                },
                synchronize_session=False,
            )
        )
        if claim_updated != 1:
            db.rollback()
            latest = _reload_job(db, job_id)
            return {
                "claimed": False,
                "reason": f"Claim lost race (status={latest.status if latest else 'unknown'})",
                "job": serialize_beta_job(latest) if latest else None,
            }

        db.commit()

        scenario = order_spec["scenario"]
        quote_age = payload.get("quote_age_seconds")
        max_quote_age = int(payload.get("max_quote_age_seconds") or _DEFAULT_QUOTE_MAX_AGE_SECONDS)

        # Stale-data guard: fenced fail-closed transition with zero order placement
        if scenario == "stale_quote" or (quote_age is not None and float(quote_age) > float(max_quote_age)):
            finish_now = utc_now()
            fenced = _fence_update_job(
                db,
                job_id=job_id,
                expected_generation=next_gen,
                lease_token=lease_tok,
                values={
                    BetaJobRun.status: JOB_STATUS_FAILED,
                    BetaJobRun.failure_code: "STALE_QUOTE",
                    BetaJobRun.last_error: f"Refused execution due to stale market data (age={quote_age}, max={max_quote_age}s)",
                    BetaJobRun.locked_by: None,
                    BetaJobRun.lease_token: None,
                    BetaJobRun.claim_generation: next_gen + 1,
                    BetaJobRun.finished_at: finish_now,
                    BetaJobRun.updated_at: finish_now,
                },
            )
            if not fenced:
                db.rollback()
                latest = _reload_job(db, job_id)
                return {
                    "claimed": True,
                    "executed": False,
                    "lease_lost": True,
                    "reason": f"LEASE_LOST_OR_CANCELLED (status={latest.status if latest else 'unknown'})",
                    "job": serialize_beta_job(latest) if latest else None,
                }
            record_audit_event(
                db,
                actor_type="BETA_JOB_WORKER",
                actor_user_id=job_user_id,
                action="BETA_JOB_STALE_ABORTED",
                outcome="FAILED",
                target_type="beta_job",
                target_id=job_id,
                client_ip=client_ip,
                detail={"failure_code": "STALE_QUOTE", "portfolio": job_portfolio},
            )
            db.commit()
            latest = _reload_job(db, job_id)
            return {"claimed": True, "executed": False, "job": serialize_beta_job(latest)}

        # Mid-job crash simulation on first attempt so recovery endpoint can detect stale heartbeat and re-queue
        if scenario == "crash_mid_job" and next_attempt == 1:
            fenced = _fence_update_job(
                db,
                job_id=job_id,
                expected_generation=next_gen,
                lease_token=lease_tok,
                values={
                    BetaJobRun.heartbeat_at: now - timedelta(minutes=15),
                    BetaJobRun.updated_at: now,
                },
            )
            if not fenced:
                db.rollback()
                latest = _reload_job(db, job_id)
                return {
                    "claimed": True,
                    "executed": False,
                    "lease_lost": True,
                    "reason": f"LEASE_LOST_OR_CANCELLED (status={latest.status if latest else 'unknown'})",
                    "job": serialize_beta_job(latest) if latest else None,
                }
            db.commit()
            latest = _reload_job(db, job_id)
            return {
                "claimed": True,
                "executed": False,
                "simulated_crash": True,
                "job": serialize_beta_job(latest),
            }

        # Transient retry scenarios with exponential backoff
        should_retry_fail = (
            (scenario == "timeout_once" and next_attempt == 1)
            or scenario == "always_fail"
            or (payload.get("fail_until_attempt") is not None and next_attempt <= int(payload["fail_until_attempt"]))
        )
        if should_retry_fail:
            fail_now = utc_now()
            if next_attempt < max_attempts_val:
                delay_sec = backoff_val * (2 ** max(0, next_attempt - 1))
                target_status = JOB_STATUS_RETRY_WAIT
                f_code = "TRANSIENT_EXECUTION_ERROR"
                f_err = f"Simulated transient failure on attempt {next_attempt}; retry scheduled in {delay_sec}s"
                update_vals: Dict[Any, Any] = {
                    BetaJobRun.status: target_status,
                    BetaJobRun.next_retry_at: fail_now + timedelta(seconds=delay_sec),
                    BetaJobRun.failure_code: f_code,
                    BetaJobRun.last_error: f_err,
                    BetaJobRun.locked_by: None,
                    BetaJobRun.lease_token: None,
                    BetaJobRun.claim_generation: next_gen + 1,
                    BetaJobRun.updated_at: fail_now,
                }
            else:
                target_status = JOB_STATUS_FAILED
                f_code = "MAX_ATTEMPTS_EXCEEDED"
                f_err = f"Exhausted max_attempts={max_attempts_val}"
                update_vals = {
                    BetaJobRun.status: target_status,
                    BetaJobRun.next_retry_at: None,
                    BetaJobRun.failure_code: f_code,
                    BetaJobRun.last_error: f_err,
                    BetaJobRun.locked_by: None,
                    BetaJobRun.lease_token: None,
                    BetaJobRun.claim_generation: next_gen + 1,
                    BetaJobRun.finished_at: fail_now,
                    BetaJobRun.updated_at: fail_now,
                }
            fenced = _fence_update_job(
                db,
                job_id=job_id,
                expected_generation=next_gen,
                lease_token=lease_tok,
                values=update_vals,
            )
            if not fenced:
                db.rollback()
                latest = _reload_job(db, job_id)
                return {
                    "claimed": True,
                    "executed": False,
                    "lease_lost": True,
                    "reason": f"LEASE_LOST_OR_CANCELLED (status={latest.status if latest else 'unknown'})",
                    "job": serialize_beta_job(latest) if latest else None,
                }
            record_audit_event(
                db,
                actor_type="BETA_JOB_WORKER",
                actor_user_id=job_user_id,
                action="BETA_JOB_RETRY_OR_FAIL",
                outcome=target_status,
                target_type="beta_job",
                target_id=job_id,
                client_ip=client_ip,
                detail={"attempt": next_attempt, "failure_code": f_code},
            )
            db.commit()
            latest = _reload_job(db, job_id)
            return {"claimed": True, "executed": False, "job": serialize_beta_job(latest)}

    # Step 2: Journal ResearchRun creation (commits run cleanly; note external hook may pause RIGHT AFTER create_run commits!)
    run_id = f"run_{job_id}"
    dec_id = f"dec_{job_id}"
    journal = PostgresResearchJournal(db)
    policy = Policy(paper=True, read_portfolios=frozenset({job_portfolio}), write_portfolios=frozenset({job_portfolio}))
    attribution = build_server_attribution(Role.MUSE, provider=provider, model=model).model_dump()

    run_payload = {
        "run_id": run_id,
        "idempotency_key": f"idem_run_{job_id}",
        "portfolio": job_portfolio,
        "status": "succeeded",
        "strategy_version": "beta_paper_v1",
        "rule_version": "phase5_durable_v1",
        "summary": f"Durable beta paper run for schedule {job_schedule_key}",
    }
    with static_pool_guard(db):
        journal.create_run(policy, run_payload, attribution=attribution)

    _after_run_checkpoint(job_id)

    # Step 3: Post-create_run fenced re-verification -> order risk/execution -> fenced terminal transition + decision in ONE transaction
    with static_pool_guard(db):
        db.expire_all()
        locked_after_run = (
            db.query(BetaJobRun)
            .filter(BetaJobRun.job_id == job_id)
            .populate_existing()
            .with_for_update()
            .first()
        )
        if (
            not locked_after_run
            or locked_after_run.status != JOB_STATUS_RUNNING
            or int(getattr(locked_after_run, "claim_generation", 0) or 0) != next_gen
            or locked_after_run.lease_token != lease_tok
        ):
            db.rollback()
            latest = _reload_job(db, job_id)
            return {
                "claimed": True,
                "executed": False,
                "lease_lost": True,
                "reason": f"LEASE_LOST_OR_CANCELLED (status={latest.status if latest else 'unknown'})",
                "job": serialize_beta_job(latest) if latest else None,
            }

        action = order_spec["action"]
        ticker = order_spec["symbol"]
        qty = float(order_spec["qty"])
        ord_type = order_spec["order_type"]
        lim_px = order_spec["limit_price"]
        mkt_px = order_spec["market_price"]

        order_summary: Optional[Dict[str, Any]] = None
        if action in TRADE_JOB_ACTIONS and qty > 0:
            order_summary = _execute_internal_paper_order(
                db,
                job=locked_after_run,
                symbol=ticker,
                side=action,
                qty=qty,
                order_type=ord_type,
                limit_price=lim_px,
                market_price=mkt_px,
                principal_role=Role.MUSE,
                authorized_scopes=effective_scopes,
                provider=provider,
                model=model,
            )

        if order_summary is None:
            job_succeeded = True
            dec_action = "NO_ACTION"
            order_ref = None
            term_failure_code = None
            term_last_error = None
        elif order_summary.get("order_status") in ("FILLED", "PARTIAL", "PENDING"):
            job_succeeded = True
            dec_action = action
            order_ref = order_summary.get("client_order_id")
            term_failure_code = None
            term_last_error = None
        else:
            job_succeeded = False
            dec_action = "NO_ACTION"
            order_ref = None
            reasons = list(order_summary.get("reasons") or [str(order_summary.get("order_status") or "RISK_LIMIT_EXCEEDED")])
            term_failure_code = str(order_summary.get("failure_code") or _classify_risk_failure_code(reasons, str(order_summary.get("order_status") or "")))
            term_last_error = "; ".join(str(r) for r in reasons)[:1000]

        done_now = utc_now()
        result_doc = {
            "run_id": run_id,
            "decision_id": dec_id,
            "order": order_summary,
            "mode": "paper",
        }
        fenced_done = _fence_update_job(
            db,
            job_id=job_id,
            expected_generation=next_gen,
            lease_token=lease_tok,
            values={
                BetaJobRun.status: JOB_STATUS_SUCCEEDED if job_succeeded else JOB_STATUS_FAILED,
                BetaJobRun.run_id: run_id,
                BetaJobRun.finished_at: done_now,
                BetaJobRun.heartbeat_at: done_now,
                BetaJobRun.locked_by: None,
                BetaJobRun.lease_token: None,
                BetaJobRun.claim_generation: next_gen + 1,
                BetaJobRun.failure_code: term_failure_code,
                BetaJobRun.last_error: term_last_error,
                BetaJobRun.updated_at: done_now,
                BetaJobRun.result_json: json.dumps(result_doc, sort_keys=True),
            },
        )
        if not fenced_done:
            db.rollback()
            latest = _reload_job(db, job_id)
            return {
                "claimed": True,
                "executed": False,
                "lease_lost": True,
                "reason": f"LEASE_LOST_BEFORE_COMMIT (status={latest.status if latest else 'unknown'})",
                "job": serialize_beta_job(latest) if latest else None,
            }

        record_audit_event(
            db,
            actor_type="BETA_JOB_WORKER",
            actor_user_id=job_user_id,
            action="BETA_JOB_SUCCEEDED" if job_succeeded else "BETA_JOB_REJECTED_BY_RISK",
            outcome="SUCCEEDED" if job_succeeded else "FAILED",
            target_type="beta_job",
            target_id=job_id,
            client_ip=client_ip,
            detail={
                "portfolio": job_portfolio,
                "run_id": run_id,
                **({} if job_succeeded else {"failure_code": term_failure_code}),
            },
            commit=False,
        )

        dec_payload = {
            "decision_id": dec_id,
            "idempotency_key": f"idem_dec_{job_id}",
            "run_id": run_id,
            "portfolio": job_portfolio,
            "action": dec_action,
            "ticker": ticker,
            "thesis": payload.get("thesis") or f"Scheduled paper check {job_expected_run_key}",
            "rule_version": "phase5_durable_v1",
            "source_urls": [],
            **({"order_ref": order_ref} if order_ref else {}),
        }
        dec_res = journal.create_decision(policy, dec_payload, attribution=attribution)
        if not dec_res.get("created"):
            db.commit()

        final_job = _reload_job(db, job_id)
        return {"claimed": True, "executed": job_succeeded, "job": serialize_beta_job(final_job)}


def recover_stalled_jobs(
    db: Session,
    *,
    stale_after_seconds: int = 120,
    user_id: Optional[str] = None,
    client_ip: Optional[str] = None,
) -> Dict[str, Any]:
    """Transition stalled `RUNNING` jobs (stale heartbeat) to `RETRY_WAIT` or `FAILED` while invalidating old leases."""
    with static_pool_guard(db):
        db.expire_all()
        now = utc_now()
        cutoff = now - timedelta(seconds=max(1, int(stale_after_seconds)))
        bind = db.get_bind() if hasattr(db, "get_bind") else None
        is_sqlite = bind is not None and getattr(bind.dialect, "name", "") == "sqlite"
        sql_cutoff = cutoff.astimezone(timezone.utc).replace(tzinfo=None) if is_sqlite else cutoff
        q = db.query(BetaJobRun).filter(
            BetaJobRun.status == JOB_STATUS_RUNNING,
            BetaJobRun.heartbeat_at < sql_cutoff,
        )
        if user_id is not None:
            q = q.filter(BetaJobRun.user_id == user_id)

        if bind is not None and getattr(bind.dialect, "name", "") == "postgresql":
            q = q.populate_existing().with_for_update(skip_locked=True)

        stalled = q.all()
        recovered: List[Dict[str, Any]] = []
        for job in stalled:
            attempt = int(job.attempt or 1)
            cur_gen = int(getattr(job, "claim_generation", 0) or 0)
            if attempt < int(job.max_attempts or 1):
                delay_sec = int(job.backoff_seconds or 15) * (2 ** max(0, attempt - 1))
                new_status = JOB_STATUS_RETRY_WAIT
                f_code = "STALLED_HEARTBEAT_RECOVERED"
                f_err = f"Worker '{job.locked_by}' stalled; scheduled recovery retry (backoff={delay_sec}s)"
                vals: Dict[Any, Any] = {
                    BetaJobRun.status: new_status,
                    BetaJobRun.next_retry_at: now,
                    BetaJobRun.failure_code: f_code,
                    BetaJobRun.last_error: f_err,
                    BetaJobRun.locked_by: None,
                    BetaJobRun.lease_token: None,
                    BetaJobRun.claim_generation: cur_gen + 1,
                    BetaJobRun.updated_at: now,
                }
            else:
                new_status = JOB_STATUS_FAILED
                f_code = "STALLED_MAX_ATTEMPTS"
                f_err = f"Worker '{job.locked_by}' stalled at max_attempts={job.max_attempts}"
                vals = {
                    BetaJobRun.status: new_status,
                    BetaJobRun.finished_at: now,
                    BetaJobRun.failure_code: f_code,
                    BetaJobRun.last_error: f_err,
                    BetaJobRun.locked_by: None,
                    BetaJobRun.lease_token: None,
                    BetaJobRun.claim_generation: cur_gen + 1,
                    BetaJobRun.updated_at: now,
                }

            fenced = _fence_update_job(
                db,
                job_id=job.job_id,
                expected_generation=cur_gen,
                lease_token=job.lease_token,
                values=vals,
            ) if job.lease_token is not None else (
                db.query(BetaJobRun)
                .filter(
                    BetaJobRun.job_id == job.job_id,
                    BetaJobRun.status == JOB_STATUS_RUNNING,
                    BetaJobRun.claim_generation == cur_gen,
                )
                .update(vals, synchronize_session=False) == 1
            )
            if not fenced:
                continue

            record_audit_event(
                db,
                actor_type="SYSTEM_RECOVERY",
                actor_user_id=job.user_id,
                action="BETA_JOB_STALLED_RECOVERED",
                outcome=new_status,
                target_type="beta_job",
                target_id=job.job_id,
                client_ip=client_ip,
                detail={"failure_code": f_code, "superseded_generation": cur_gen},
            )
            db.flush()
            db.expire(job)
            refreshed = db.query(BetaJobRun).filter(BetaJobRun.job_id == job.job_id).first()
            recovered.append(serialize_beta_job(refreshed))

        if recovered:
            db.commit()
        else:
            db.rollback()
        return {"status": "success", "recovered_count": len(recovered), "jobs": recovered}


def cancel_beta_job(
    db: Session,
    *,
    job_id: str,
    user_id: Optional[str] = None,
    caller_scopes: Optional[Iterable[str]] = None,
    client_ip: Optional[str] = None,
) -> Dict[str, Any]:
    with static_pool_guard(db):
        job = _reload_job(db, job_id)
        if not job or (user_id is not None and job.user_id != user_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN if user_id else status.HTTP_404_NOT_FOUND,
                detail="Forbidden: Job inaccessible" if user_id else "Job not found",
            )

        if caller_scopes is not None:
            try:
                payload = json.loads(job.payload_json) if job.payload_json else {}
            except Exception:
                payload = {}
            caller_set = _parse_scope_set(caller_scopes)
            raw_action = str(payload.get("action") or "NO_ACTION").strip().upper()
            if raw_action in TRADE_JOB_ACTIONS and not _has_paper_execute_capability(caller_set):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Forbidden: Credential lacks required scope 'paper_execute' to cancel BUY/SELL jobs",
                )
            if not _has_journal_job_capability(caller_set):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Forbidden: Principal lacks required scope to cancel job",
                )

        locked = (
            db.query(BetaJobRun)
            .filter(BetaJobRun.job_id == job_id)
            .populate_existing()
            .with_for_update()
            .first()
        )
        if not locked or locked.status not in (JOB_STATUS_SCHEDULED, JOB_STATUS_RETRY_WAIT):
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot cancel job in state '{locked.status if locked else 'unknown'}'",
            )

        cur_gen = int(getattr(locked, "claim_generation", 0) or 0)
        now = utc_now()
        updated = (
            db.query(BetaJobRun)
            .filter(
                BetaJobRun.job_id == job_id,
                BetaJobRun.status.in_([JOB_STATUS_SCHEDULED, JOB_STATUS_RETRY_WAIT]),
                BetaJobRun.claim_generation == cur_gen,
            )
            .update(
                {
                    BetaJobRun.status: JOB_STATUS_CANCELLED,
                    BetaJobRun.finished_at: now,
                    BetaJobRun.updated_at: now,
                    BetaJobRun.locked_by: None,
                    BetaJobRun.lease_token: None,
                    BetaJobRun.claim_generation: cur_gen + 1,
                },
                synchronize_session=False,
            )
        )
        if updated != 1:
            db.rollback()
            latest = _reload_job(db, job_id)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot cancel job in state '{latest.status if latest else 'unknown'}'",
            )

        record_audit_event(
            db,
            actor_type="BETA_USER" if user_id else "HUMAN_ADMIN",
            actor_user_id=job.user_id,
            action="BETA_JOB_CANCELLED",
            outcome="CANCELLED",
            target_type="beta_job",
            target_id=job.job_id,
            client_ip=client_ip,
        )
        db.commit()
        final_job = _reload_job(db, job_id)
        return {"status": "success", "job": serialize_beta_job(final_job)}


def list_beta_jobs(
    db: Session,
    *,
    user_id: Optional[str] = None,
    portfolio: Optional[str] = None,
    status_filter: Optional[str] = None,
) -> List[Dict[str, Any]]:
    q = db.query(BetaJobRun)
    if user_id is not None:
        q = q.filter(BetaJobRun.user_id == user_id)
    if portfolio:
        pf = validate_portfolio_slug_strict(portfolio)
        q = q.filter(BetaJobRun.portfolio == pf)
    if status_filter:
        sf = status_filter.strip().upper()
        if sf not in ALL_JOB_STATUSES:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f"Invalid job status '{sf}'")
        q = q.filter(BetaJobRun.status == sf)
    rows = q.order_by(BetaJobRun.created_at.desc()).limit(100).all()
    return [serialize_beta_job(r) for r in rows]


def get_beta_job(
    db: Session,
    *,
    job_id: str,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    job = db.query(BetaJobRun).filter(BetaJobRun.job_id == job_id).first()
    if not job or (user_id is not None and job.user_id != user_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN if user_id else status.HTTP_404_NOT_FOUND,
            detail="Forbidden: Job inaccessible" if user_id else "Job not found",
        )
    return serialize_beta_job(job)
