"""Phase 5 server-derived resource ownership & tenant isolation (Workstream 5.2).

Enforces the trust boundary:
`authenticated principal -> server-derived BetaPortfolioGrant ownership -> paper-only ledger/journal/job data`.

Query params (`?portfolio=`) and headers (`X-Muse-Portfolio`) are strictly untrusted target selectors
that must match an active server-side ownership grant for beta principals.
"""

import contextlib
import re
import secrets
import threading
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import HTTPException, Request, status
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.auth import Role
from app.beta_database import (
    BetaPortfolioGrant,
    BetaUser,
    beta_tables_exist,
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
from app.services.beta_auth import (
    AuthPrincipal,
    SCOPE_AGENT_READ,
    SCOPE_BETA_USER,
    record_audit_event,
    role_to_legacy_principal,
)


RESERVED_SYSTEM_PORTFOLIOS = frozenset({"main", "playground", "all", "system", "admin", "default"})
_PORTFOLIO_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,49}$", re.ASCII)
_SQLITE_STATIC_POOL_LOCK = threading.RLock()


def is_static_pool_bind(db_or_engine: Any) -> bool:
    if db_or_engine is None:
        return False
    try:
        bind = db_or_engine.get_bind() if hasattr(db_or_engine, "get_bind") else db_or_engine
    except Exception:
        return False
    return isinstance(getattr(bind, "pool", None), StaticPool)


def get_sqlite_static_pool_lock() -> threading.RLock:
    return _SQLITE_STATIC_POOL_LOCK


def static_pool_guard(db_or_engine: Any):
    if is_static_pool_bind(db_or_engine):
        return _SQLITE_STATIC_POOL_LOCK
    return contextlib.nullcontext()


def validate_portfolio_slug_strict(raw: Optional[str]) -> str:
    clean = (raw or "").strip().lower()
    if not _PORTFOLIO_RE.fullmatch(clean):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid portfolio identifier '{clean}'. Use 2-50 lowercase letters, digits, hyphens, or underscores.",
        )
    return clean


def resolve_principal_from_context(
    auth_role: Role,
    *,
    request: Optional[Request] = None,
    db: Optional[Session] = None,
) -> AuthPrincipal:
    """Resolve `AuthPrincipal` attached by auth dependencies onto `request.state`."""
    req = request
    if req is None and db is not None:
        info = getattr(db, "info", None)
        if isinstance(info, dict):
            req = info.get("request")
    if req is not None:
        principal = getattr(getattr(req, "state", None), "auth_principal", None)
        if isinstance(principal, AuthPrincipal):
            return principal
    return role_to_legacy_principal(auth_role)


def get_beta_owned_portfolio_set(db: Session, user_id: str, *, active_only: bool = True) -> List[str]:
    with static_pool_guard(db):
        if not beta_tables_exist(db):
            return []
        q = db.query(BetaPortfolioGrant).filter(BetaPortfolioGrant.user_id == user_id)
        if active_only:
            q = q.filter(BetaPortfolioGrant.status == "active", BetaPortfolioGrant.mode == "paper")
        rows = q.order_by(BetaPortfolioGrant.created_at.asc()).all()
        return [r.portfolio for r in rows]


def get_all_beta_registered_portfolios(db: Session) -> Set[str]:
    with static_pool_guard(db):
        if not beta_tables_exist(db):
            return set()
        rows = db.query(BetaPortfolioGrant.portfolio).all()
        return {r[0] for r in rows if r and r[0]}


def get_portfolio_owner_grant(db: Session, portfolio: str) -> Optional[BetaPortfolioGrant]:
    pf = (portfolio or "").strip().lower()
    if not pf:
        return None
    with static_pool_guard(db):
        if not beta_tables_exist(db):
            return None
        return db.query(BetaPortfolioGrant).filter(BetaPortfolioGrant.portfolio == pf).first()


def authorize_portfolio_access(
    db: Session,
    principal: AuthPrincipal,
    portfolio: str,
    *,
    required_scope: str = SCOPE_AGENT_READ,
    require_write: bool = False,
) -> str:
    """Enforce server-derived ownership and scope permissions for `portfolio`.

    Raises HTTP 403 cleanly if access is denied (fails closed).
    """
    pf = (portfolio or "main").strip().lower()
    if not pf:
        pf = "main"

    if principal.is_beta:
        if not principal.has_scope(required_scope):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Forbidden: Credential lacks required scope '{required_scope}'",
            )
        if pf in RESERVED_SYSTEM_PORTFOLIOS:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Beta principals cannot access reserved system portfolios",
            )
        with static_pool_guard(db):
            grant = get_portfolio_owner_grant(db, pf)
            if (
                not grant
                or grant.user_id != principal.user_id
                or grant.status != "active"
                or grant.mode != "paper"
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Forbidden: Authenticated principal does not own an active paper grant for this portfolio",
                )
            # Paper-only invariant check if config row already exists
            cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == pf).first()
            if cfg is not None and (cfg.mode or "paper").strip().lower() != "paper":
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Forbidden: Live mode portfolios are strictly unreachable for beta principals",
                )
        return pf

    # Reserved system portfolios ('main', 'playground', etc.) and legacy HUMAN never belong to private beta grants
    if principal.is_legacy_human or pf in RESERVED_SYSTEM_PORTFOLIOS:
        return pf

    # Legacy personal tokens: `legacy_muse` and `legacy_muse_read` cannot read/write private beta-owned portfolios
    grant = get_portfolio_owner_grant(db, pf)
    if grant is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Legacy service tokens cannot access private beta tenant portfolios",
        )
    return pf


def authorize_muse_portfolio_request(
    db: Session,
    portfolio: str,
    auth_role: Role,
    *,
    required_scope: str = SCOPE_AGENT_READ,
    require_write: bool = False,
    request: Optional[Request] = None,
) -> Tuple[str, AuthPrincipal]:
    principal = resolve_principal_from_context(auth_role, request=request, db=db)
    verified_pf = authorize_portfolio_access(
        db,
        principal,
        portfolio,
        required_scope=required_scope,
        require_write=require_write,
    )
    return verified_pf, principal


def require_beta_principal(
    request: Optional[Request],
    *,
    db: Optional[Session] = None,
    required_scope: Optional[str] = None,
    allow_human_admin: bool = False,
) -> AuthPrincipal:
    """Require an authenticated `BetaPrincipal` (or optionally `legacy_human` admin)."""
    req = request
    if req is None and db is not None:
        info = getattr(db, "info", None)
        if isinstance(info, dict):
            req = info.get("request")
    principal = getattr(getattr(req, "state", None), "auth_principal", None) if req is not None else None
    if not isinstance(principal, AuthPrincipal):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Authentication required")
    if principal.is_legacy_human and allow_human_admin:
        return principal
    if not principal.is_beta:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Beta principal authentication required",
        )
    if required_scope and not principal.has_scope(required_scope):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Forbidden: Credential lacks required scope '{required_scope}'",
        )
    return principal


def grant_beta_portfolio(
    db: Session,
    *,
    user_id: str,
    portfolio: str,
    initial_cash_usd: float = 10000.0,
    max_positions: int = 10,
    max_order_usd: float = 500.0,
    max_drawdown_pct: float = 0.0,
    is_starter: bool = False,
    actor_type: str = "BETA_USER",
    client_ip: Optional[str] = None,
    commit: bool = True,
) -> Dict[str, Any]:
    """Create a paper-only portfolio + atomic ownership grant for a beta user."""
    pf = validate_portfolio_slug_strict(portfolio)
    if pf in RESERVED_SYSTEM_PORTFOLIOS:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Cannot claim reserved portfolio '{pf}'",
        )

    user = db.query(BetaUser).filter(BetaUser.user_id == user_id, BetaUser.status == "active").first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active beta user not found")

    existing_grant = db.query(BetaPortfolioGrant).filter(BetaPortfolioGrant.portfolio == pf).first()
    if existing_grant:
        if existing_grant.user_id == user_id and existing_grant.status == "active":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Portfolio '{pf}' already exists")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Portfolio '{pf}' is unavailable")

    existing_cfg = db.query(MuseConfig).filter(MuseConfig.portfolio == pf).first()
    if existing_cfg:
        # Fail closed on existing unowned/historical ledger data
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Portfolio '{pf}' is unavailable")

    grant = BetaPortfolioGrant(
        grant_id=f"bg_{secrets.token_hex(10)}",
        user_id=user.user_id,
        portfolio=pf,
        mode="paper",
        access_level="owner",
        is_starter=is_starter,
        status="active",
        created_at=utc_now(),
    )
    cfg = MuseConfig(
        portfolio=pf,
        mode="paper",
        trading_halted=False,
        paper_cash_usd=initial_cash_usd,
        live_allocated_cash_usd=0.00,
        max_positions=max_positions,
        max_position_pct_nav=round(100.0 / max_positions * 1.2, 2) if max_positions > 0 else 12.0,
        max_total_invested_pct=100.00,
        max_order_usd=max_order_usd,
        max_daily_turnover_usd=max_order_usd * 4,
        max_drawdown_pct=max_drawdown_pct,
        paper_high_water_mark_usd=initial_cash_usd,
        live_high_water_mark_usd=0.00,
    )
    db.add(grant)
    db.add(cfg)
    record_audit_event(
        db,
        actor_type=actor_type,
        actor_user_id=user.user_id,
        action="BETA_PORTFOLIO_GRANTED",
        outcome="SUCCESS",
        target_type="portfolio",
        target_id=pf,
        client_ip=client_ip,
        detail={"portfolio": pf, "is_starter": is_starter, "mode": "paper"},
    )
    if commit:
        db.commit()
        db.refresh(grant)
        db.refresh(cfg)
    else:
        db.flush()

    return {
        "grant_id": grant.grant_id,
        "portfolio": pf,
        "mode": "paper",
        "is_starter": is_starter,
        "paper_cash_usd": float(cfg.paper_cash_usd),
        "max_positions": cfg.max_positions,
        "max_order_usd": float(cfg.max_order_usd),
        "max_drawdown_pct": float(cfg.max_drawdown_pct),
    }


def purge_portfolio_ledger_data(db: Session, portfolio: str) -> None:
    """Remove all domain ledger & research journal rows strictly for `portfolio`."""
    pf = (portfolio or "").strip().lower()
    if not pf or pf in ("main", "playground"):
        return
    # Delete ResearchDecision before ResearchRun because of Restrict FK
    db.query(ResearchDecision).filter(ResearchDecision.portfolio == pf).delete(synchronize_session=False)
    db.query(ResearchRun).filter(ResearchRun.portfolio == pf).delete(synchronize_session=False)
    db.query(MusePosition).filter(MusePosition.portfolio == pf).delete(synchronize_session=False)
    db.query(MuseOrder).filter(MuseOrder.portfolio == pf).delete(synchronize_session=False)
    db.query(MuseOrderPreview).filter(MuseOrderPreview.portfolio == pf).delete(synchronize_session=False)
    db.query(MuseAlertEvent).filter(MuseAlertEvent.portfolio == pf).delete(synchronize_session=False)
    db.query(MuseAlert).filter(MuseAlert.portfolio == pf).delete(synchronize_session=False)
    db.query(MuseNavSnapshot).filter(MuseNavSnapshot.portfolio == pf).delete(synchronize_session=False)
    db.query(MuseConfig).filter(MuseConfig.portfolio == pf).delete(synchronize_session=False)
