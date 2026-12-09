"""FastAPI router for Personal Alpha: Autonomous Research Journal."""

from typing import Any, Dict, Optional, Tuple
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.auth import Role, verify_muse_auth, verify_owner_read_or_muse_read_auth
from app.database import SessionLocal
from app.schemas.research_journal import (
    Conflict,
    Forbidden,
    JournalError,
    NotFound,
    Policy,
    Validation,
)
from app.services.agent_positions import build_server_attribution
from app.services.beta_auth import AuthPrincipal, SCOPE_AGENT_READ, SCOPE_JOURNAL_WRITE
from app.services.beta_ownership import authorize_muse_portfolio_request
from app.services.journal_postgres import PostgresResearchJournal
from app.services.trading_calendar import get_market_session


router = APIRouter(prefix="/api/muse/journal", tags=["Muse Research Journal"])


def get_db(request: Request = None):
    db = SessionLocal()
    if request is not None:
        db.info["request"] = request
    try:
        yield db
    finally:
        db.close()


def get_target_portfolio(
    portfolio: Optional[str] = Query(None, description="Target portfolio identifier"),
    x_muse_portfolio: Optional[str] = Header(None, alias="X-Muse-Portfolio"),
) -> str:
    target = (x_muse_portfolio or portfolio or "").strip()
    if not target:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Explicit portfolio is required via X-Muse-Portfolio header or portfolio query parameter",
        )
    return target


def _authorize_journal_read(
    request: Request,
    auth_role: Role = Depends(verify_owner_read_or_muse_read_auth),
    portfolio: str = Depends(get_target_portfolio),
    db: Session = Depends(get_db),
) -> Tuple[str, AuthPrincipal]:
    return authorize_muse_portfolio_request(
        db,
        portfolio,
        auth_role,
        required_scope=SCOPE_AGENT_READ,
        require_write=False,
        request=request,
    )


def _authorize_journal_write(
    request: Request,
    auth_role: Role = Depends(verify_muse_auth),
    portfolio: str = Depends(get_target_portfolio),
    db: Session = Depends(get_db),
) -> Tuple[str, AuthPrincipal]:
    return authorize_muse_portfolio_request(
        db,
        portfolio,
        auth_role,
        required_scope=SCOPE_JOURNAL_WRITE,
        require_write=True,
        request=request,
    )


def _make_policy(portfolio: str, can_write: bool) -> Policy:
    write_set = frozenset({portfolio}) if can_write else frozenset()
    read_set = frozenset({portfolio})
    try:
        return Policy(paper=True, read_portfolios=read_set, write_portfolios=write_set)
    except Validation as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None


def _handle_journal_error(exc: Exception, *, is_beta: bool = False):
    if isinstance(exc, Validation):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None
    if isinstance(exc, Forbidden):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from None
    if isinstance(exc, NotFound):
        if is_beta:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Requested journal record is inaccessible to authenticated principal",
            ) from None
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from None
    if isinstance(exc, Conflict):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    if isinstance(exc, JournalError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
    raise exc


@router.post("/runs")
def create_run(
    payload: Dict[str, Any],
    response: Response,
    auth_ctx: Tuple[str, AuthPrincipal] = Depends(_authorize_journal_write),
    x_agent_provider: Optional[str] = Header(None, alias="X-Agent-Provider"),
    x_agent_model: Optional[str] = Header(None, alias="X-Agent-Model"),
    db: Session = Depends(get_db),
):
    """Create a research run snapshot. Idempotent retries return existing record."""
    portfolio, principal = auth_ctx
    policy = _make_policy(portfolio, can_write=True)
    journal = PostgresResearchJournal(db)
    attribution = build_server_attribution(
        principal.role,
        provider=x_agent_provider or principal.provider,
        model=x_agent_model or principal.model,
    ).model_dump()
    try:
        result = journal.create_run(policy, payload, attribution=attribution)
        response.status_code = status.HTTP_201_CREATED if result["created"] else status.HTTP_200_OK
        return result
    except Exception as exc:
        _handle_journal_error(exc, is_beta=principal.is_beta)


@router.get("/runs")
def list_runs(
    limit: int = Query(50, ge=1, le=100),
    after_id: Optional[str] = Query(None),
    auth_ctx: Tuple[str, AuthPrincipal] = Depends(_authorize_journal_read),
    db: Session = Depends(get_db),
):
    """List research runs for the specified portfolio with cursor pagination."""
    portfolio, principal = auth_ctx
    policy = _make_policy(portfolio, can_write=False)
    journal = PostgresResearchJournal(db)
    try:
        return journal.list_runs(policy, portfolio, limit=limit, after_id=after_id)
    except Exception as exc:
        _handle_journal_error(exc, is_beta=principal.is_beta)


@router.get("/runs/{run_id}")
def get_run(
    run_id: str,
    auth_ctx: Tuple[str, AuthPrincipal] = Depends(_authorize_journal_read),
    db: Session = Depends(get_db),
):
    """Get research run detail by run_id."""
    portfolio, principal = auth_ctx
    policy = _make_policy(portfolio, can_write=False)
    journal = PostgresResearchJournal(db)
    try:
        return journal.get_run(policy, portfolio, run_id)
    except Exception as exc:
        _handle_journal_error(exc, is_beta=principal.is_beta)


@router.post("/decisions")
def create_decision(
    payload: Dict[str, Any],
    response: Response,
    auth_ctx: Tuple[str, AuthPrincipal] = Depends(_authorize_journal_write),
    x_agent_provider: Optional[str] = Header(None, alias="X-Agent-Provider"),
    x_agent_model: Optional[str] = Header(None, alias="X-Agent-Model"),
    db: Session = Depends(get_db),
):
    """Create a research decision linked to parent run. Idempotent retries return existing record."""
    portfolio, principal = auth_ctx
    policy = _make_policy(portfolio, can_write=True)
    journal = PostgresResearchJournal(db)
    attribution = build_server_attribution(
        principal.role,
        provider=x_agent_provider or principal.provider,
        model=x_agent_model or principal.model,
    ).model_dump()
    try:
        result = journal.create_decision(policy, payload, attribution=attribution)
        response.status_code = status.HTTP_201_CREATED if result["created"] else status.HTTP_200_OK
        return result
    except Exception as exc:
        _handle_journal_error(exc, is_beta=principal.is_beta)


@router.get("/decisions")
def list_decisions(
    run_id: str = Query(..., description="Parent run identifier"),
    limit: int = Query(50, ge=1, le=100),
    after_id: Optional[str] = Query(None),
    auth_ctx: Tuple[str, AuthPrincipal] = Depends(_authorize_journal_read),
    db: Session = Depends(get_db),
):
    """List research decisions for a parent run with cursor pagination."""
    portfolio, principal = auth_ctx
    policy = _make_policy(portfolio, can_write=False)
    journal = PostgresResearchJournal(db)
    try:
        return journal.list_decisions(policy, portfolio, run_id, limit=limit, after_id=after_id)
    except Exception as exc:
        _handle_journal_error(exc, is_beta=principal.is_beta)


@router.get("/calendar")
def get_calendar(
    auth_role: Role = Depends(verify_owner_read_or_muse_read_auth),
):
    """Get current US trading calendar, market session, and holiday status."""
    return get_market_session()


@router.get("/freshness")
def get_freshness(
    auth_ctx: Tuple[str, AuthPrincipal] = Depends(_authorize_journal_read),
    db: Session = Depends(get_db),
):
    """Evaluate data freshness across the portfolio's journal records."""
    portfolio, principal = auth_ctx
    policy = _make_policy(portfolio, can_write=False)
    journal = PostgresResearchJournal(db)
    try:
        return journal.evaluate_freshness(policy, portfolio)
    except Exception as exc:
        _handle_journal_error(exc, is_beta=principal.is_beta)


@router.get("/decisions/{decision_id}")
def get_decision(
    decision_id: str,
    auth_ctx: Tuple[str, AuthPrincipal] = Depends(_authorize_journal_read),
    db: Session = Depends(get_db),
):
    """Get single decision detail by decision_id."""
    portfolio, principal = auth_ctx
    policy = _make_policy(portfolio, can_write=False)
    journal = PostgresResearchJournal(db)
    try:
        return journal.get_decision(policy, portfolio, decision_id)
    except Exception as exc:
        _handle_journal_error(exc, is_beta=principal.is_beta)


@router.get("/decisions/{decision_id}/outcome")
def get_decision_outcome(
    decision_id: str,
    auth_ctx: Tuple[str, AuthPrincipal] = Depends(_authorize_journal_read),
    db: Session = Depends(get_db),
):
    """Get decision along with its resolved paper execution outcome."""
    portfolio, principal = auth_ctx
    policy = _make_policy(portfolio, can_write=False)
    journal = PostgresResearchJournal(db)
    try:
        return journal.get_decision_outcome(policy, portfolio, decision_id)
    except Exception as exc:
        _handle_journal_error(exc, is_beta=principal.is_beta)


@router.get("/briefing")
def get_daily_briefing(
    date: Optional[str] = Query(None, description="Target briefing date in YYYY-MM-DD format (defaults to current date)"),
    auth_ctx: Tuple[str, AuthPrincipal] = Depends(_authorize_journal_read),
    db: Session = Depends(get_db),
):
    """Get DB-derived daily briefing for the portfolio on the specified calendar date."""
    portfolio, principal = auth_ctx
    policy = _make_policy(portfolio, can_write=False)
    journal = PostgresResearchJournal(db)
    try:
        return journal.get_daily_briefing(policy, portfolio, date)
    except Exception as exc:
        _handle_journal_error(exc, is_beta=principal.is_beta)
