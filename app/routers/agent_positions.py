"""Neutral Agent Positions API router."""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.auth import Role, verify_owner_read_or_muse_read_auth
from app.routers.muse import get_current_price, get_db, resolve_muse_portfolio
from app.services.agent_positions import PortfolioNotFoundError, get_agent_portfolio_snapshot
from app.services.beta_auth import SCOPE_AGENT_READ, SCOPE_PAPER_EXECUTE
from app.services.beta_ownership import authorize_muse_portfolio_request

router = APIRouter(prefix="/api/agent", tags=["Agent Positions"])


@router.get("/positions")
def get_agent_positions_endpoint(
    request: Request,
    portfolio: str = Depends(resolve_muse_portfolio),
    auth_role: Role = Depends(verify_owner_read_or_muse_read_auth),
    db: Session = Depends(get_db),
):
    """
    GET /api/agent/positions
    Neutral portfolio-owned Agent Positions view layered over `muse_positions`.
    Access is strictly derived from authenticated role and portfolio scoping.
    Read-only tokens (`Role.MUSE_READ`, `owner_google_read`, or beta credentials without `paper_execute`)
    are strictly side-effect-free.
    """
    verified_pf, principal = authorize_muse_portfolio_request(
        db,
        portfolio,
        auth_role,
        required_scope=SCOPE_AGENT_READ,
        request=request,
    )
    is_owner_read = principal.principal_type == "owner_google_read"
    allow_write = (auth_role in (Role.MUSE, Role.HUMAN)) and (not is_owner_read) and (
        not principal.is_beta or principal.has_scope(SCOPE_PAPER_EXECUTE)
    )
    try:
        return get_agent_portfolio_snapshot(
            db=db,
            portfolio=verified_pf,
            price_lookup=None if is_owner_read else get_current_price,
            legacy_compatible=False,
            allow_write=allow_write,
        )
    except PortfolioNotFoundError:
        raise HTTPException(status_code=404, detail="Portfolio not found")
