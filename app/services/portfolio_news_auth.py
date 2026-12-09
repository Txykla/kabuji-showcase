"""Isolated owner & scoped capability token authentication for Portfolio News V1.

Design invariants:
- Uses Google owner cookie authentication for reads and a session-bound Master Action grant for mutations.
- Supports `pn_` opaque >=256-bit capability tokens stored ONLY as SHA-256 hashes, bound server-side
  to `personal_primary` and explicit scopes (`holdings:read`, `news:read`, `news:write`),
  default 7-day TTL and hard 30-day maximum.
- Rejects URL query credentials, conflicting/ambiguous credentials, PUBLIC, MUSE/MUSE_READ, and beta tokens.
- Zero SQL writes/commits/cleanups during GET requests or token verification.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from fastapi import HTTPException, Request, status
from sqlalchemy.orm import Session

from app.auth import Role, _owner_cookie_present, verify_human_auth, verify_owner_read_or_human_auth
from app.portfolio_news_database import (
    PortfolioNewsAccessToken,
    ensure_news_session_bind,
    portfolio_news_tables_exist,
)


PORTFOLIO_NEWS_TOKEN_PREFIX = "pn_"
PORTFOLIO_NEWS_SOURCE = "personal_primary"

SCOPE_HOLDINGS_READ = "holdings:read"
SCOPE_NEWS_READ = "news:read"
SCOPE_NEWS_WRITE = "news:write"
VALID_NEWS_SCOPES = frozenset({SCOPE_HOLDINGS_READ, SCOPE_NEWS_READ, SCOPE_NEWS_WRITE})

DEFAULT_TOKEN_TTL_DAYS = 7
MAX_TOKEN_TTL_DAYS = 30

_TOKEN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_QUERY_CREDENTIAL_KEYS = ("token", "access_token", "api_key", "news_token", "auth")


class TokenValidationError(ValueError):
    """Raised when access token issuance/revocation input is malformed."""


class TokenNotFoundError(LookupError):
    """Raised when an access token ID cannot be found."""


@dataclass(frozen=True)
class NewsPrincipal:
    kind: str  # "owner" | "capability_token"
    submitter_identity: str
    source: str
    scopes: FrozenSet[str]
    token_id: Optional[str] = None
    label: Optional[str] = None

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes


def hash_news_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _aware_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _validate_label(label: Any) -> str:
    if not isinstance(label, str):
        raise TokenValidationError("Token label must be a string")
    clean = label.strip()
    if not clean or len(clean) > 120 or _has_control_chars(clean):
        raise TokenValidationError("Token label must be 1-120 printable characters")
    return clean


def _validate_scopes(scopes: Any) -> List[str]:
    if not isinstance(scopes, (list, tuple, set, frozenset)) or not scopes:
        raise TokenValidationError("Scopes must be a non-empty list of permitted portfolio-news scopes")
    if not all(isinstance(scope, str) for scope in scopes):
        raise TokenValidationError("Each portfolio-news scope must be a string")
    canonical = sorted({scope.strip() for scope in scopes})
    if any(not s or s not in VALID_NEWS_SCOPES for s in canonical):
        raise TokenValidationError(
            "Invalid scope requested; allowed scopes: holdings:read, news:read, news:write"
        )
    return canonical


def _validate_ttl_days(ttl_days: Any) -> int:
    if ttl_days is None:
        return DEFAULT_TOKEN_TTL_DAYS
    if isinstance(ttl_days, bool) or not isinstance(ttl_days, int):
        raise TokenValidationError("ttl_days must be an integer between 1 and 30")
    if ttl_days < 1 or ttl_days > MAX_TOKEN_TTL_DAYS:
        raise TokenValidationError(f"ttl_days must be between 1 and {MAX_TOKEN_TTL_DAYS} days")
    return ttl_days


def issue_access_token(
    db: Session,
    *,
    label: str,
    scopes: Any,
    ttl_days: Optional[int] = None,
    created_by: str = "HUMAN",
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Create a new hashed `pn_` capability token bound to `personal_primary`."""
    ensure_news_session_bind(db)
    clean_label = _validate_label(label)
    canonical_scopes = _validate_scopes(scopes)
    days = _validate_ttl_days(ttl_days)

    now_utc = _aware_utc(now) if now is not None else datetime.now(timezone.utc)
    expires_at = now_utc + timedelta(days=days)
    raw_secret = PORTFOLIO_NEWS_TOKEN_PREFIX + secrets.token_urlsafe(32)  # >= 256 bits entropy
    token_id = f"pnt_{secrets.token_hex(12)}"
    token_hash = hash_news_token(raw_secret)
    token_prefix = raw_secret[:10] + "..."

    row = PortfolioNewsAccessToken(
        token_id=token_id,
        label=clean_label,
        source=PORTFOLIO_NEWS_SOURCE,
        scopes=",".join(canonical_scopes),
        token_hash=token_hash,
        token_prefix=token_prefix,
        created_by=created_by,
        created_at=now_utc,
        expires_at=expires_at,
        revoked_at=None,
        revoked_reason=None,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    return {
        "token": raw_secret,
        "token_id": row.token_id,
        "label": row.label,
        "source": row.source,
        "scopes": canonical_scopes,
        "token_prefix": row.token_prefix,
        "created_by": row.created_by,
        "created_at": _aware_utc(row.created_at).isoformat(),
        "expires_at": _aware_utc(row.expires_at).isoformat(),
        "status": "active",
        "warning": "Store this capability token securely now; it cannot be displayed again.",
    }


def list_access_tokens(
    db: Session,
    *,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """List non-secret token metadata with zero SQL writes."""
    ensure_news_session_bind(db)
    now_utc = _aware_utc(now) if now is not None else datetime.now(timezone.utc)
    rows = (
        db.query(PortfolioNewsAccessToken)
        .order_by(PortfolioNewsAccessToken.created_at.desc(), PortfolioNewsAccessToken.token_id.desc())
        .all()
    )
    output: List[Dict[str, Any]] = []
    for row in rows:
        exp = _aware_utc(row.expires_at)
        rev = _aware_utc(row.revoked_at) if row.revoked_at is not None else None
        if rev is not None:
            tok_status = "revoked"
        elif now_utc >= exp:
            tok_status = "expired"
        else:
            tok_status = "active"
        output.append(
            {
                "token_id": row.token_id,
                "label": row.label,
                "source": row.source,
                "scopes": [s for s in (row.scopes or "").split(",") if s],
                "token_prefix": row.token_prefix,
                "created_by": row.created_by,
                "created_at": _aware_utc(row.created_at).isoformat(),
                "expires_at": exp.isoformat(),
                "revoked_at": rev.isoformat() if rev is not None else None,
                "revoked_reason": row.revoked_reason,
                "status": tok_status,
            }
        )
    return output


def revoke_access_token(
    db: Session,
    *,
    token_id: str,
    reason: str = "revoked_by_owner",
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Idempotently revoke a capability token by `token_id`."""
    ensure_news_session_bind(db)
    clean_id = (token_id or "").strip()
    if not _TOKEN_ID_RE.fullmatch(clean_id):
        raise TokenValidationError("Invalid token_id format")

    row = (
        db.query(PortfolioNewsAccessToken)
        .filter(PortfolioNewsAccessToken.token_id == clean_id)
        .first()
    )
    if row is None:
        raise TokenNotFoundError("Access token not found")

    if row.revoked_at is not None:
        return {
            "token_id": row.token_id,
            "revoked": True,
            "already_revoked": True,
            "revoked_at": _aware_utc(row.revoked_at).isoformat(),
            "revoked_reason": row.revoked_reason,
            "status": "revoked",
        }

    now_utc = _aware_utc(now) if now is not None else datetime.now(timezone.utc)
    clean_reason = (reason or "revoked_by_owner").strip()[:120] or "revoked_by_owner"
    row.revoked_at = now_utc
    row.revoked_reason = clean_reason
    db.commit()
    db.refresh(row)

    return {
        "token_id": row.token_id,
        "revoked": True,
        "already_revoked": False,
        "revoked_at": _aware_utc(row.revoked_at).isoformat(),
        "revoked_reason": row.revoked_reason,
        "status": "revoked",
    }


def _extract_authorization_header(raw_header: Optional[str]) -> Optional[str]:
    if raw_header is None:
        return None
    clean = raw_header.strip()
    if not clean:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Empty Authorization header",
        )
    parts = clean.split()
    if len(parts) == 2 and parts[0].lower() == "bearer":
        tok = parts[1].strip()
        if not tok:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: Empty Bearer token",
            )
        return tok
    if len(parts) == 1:
        return parts[0]
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Unauthorized: Malformed Authorization header",
    )


def authenticate_capability_token(
    db: Session,
    raw_token: str,
    *,
    required_scope: str,
    now: Optional[datetime] = None,
) -> NewsPrincipal:
    """Verify a `pn_` capability token in read-only mode (0 SQL writes)."""
    ensure_news_session_bind(db)
    if not raw_token.startswith(PORTFOLIO_NEWS_TOKEN_PREFIX) or len(raw_token) < 20:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Invalid portfolio news token format",
        )

    candidate_hash = hash_news_token(raw_token)
    row = (
        db.query(PortfolioNewsAccessToken)
        .filter(PortfolioNewsAccessToken.token_hash == candidate_hash)
        .first()
    )
    if row is None or not hmac.compare_digest(row.token_hash, candidate_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Portfolio news token is invalid",
        )
    if row.revoked_at is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Portfolio news token has been revoked",
        )
    now_utc = _aware_utc(now) if now is not None else datetime.now(timezone.utc)
    if now_utc >= _aware_utc(row.expires_at):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Portfolio news token has expired",
        )
    if row.source != PORTFOLIO_NEWS_SOURCE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Token source binding mismatch",
        )

    scopes = frozenset(s for s in (row.scopes or "").split(",") if s in VALID_NEWS_SCOPES)
    if required_scope not in scopes:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Forbidden: Portfolio news token lacks required scope '{required_scope}'",
        )

    label_safe = "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in (row.label or "agent"))[:48]
    return NewsPrincipal(
        kind="capability_token",
        submitter_identity=f"token:{row.token_id}:{label_safe}",
        source=row.source,
        scopes=scopes,
        token_id=row.token_id,
        label=row.label,
    )


def authenticate_portfolio_news_request(
    request: Request,
    db: Session,
    *,
    required_scope: str,
    require_owner: bool = False,
) -> NewsPrincipal:
    """Authenticate either a Google owner cookie/action grant or a scoped `pn_` capability token.

    Rejects query-string tokens, mixed/conflicting credentials, PUBLIC, MUSE/MUSE_READ,
    and beta credentials without fallback. Returns 503 when schema tables do not exist yet.
    """
    ensure_news_session_bind(db)

    # 1. Reject any credential supplied via URL query string
    for qk in _QUERY_CREDENTIAL_KEYS:
        if qk in request.query_params and str(request.query_params.get(qk) or "").strip():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: Query string credentials are not permitted",
            )

    # 2. Collect all supplied header/cookie credentials to reject mixed/ambiguous channels
    auth_hdr = request.headers.get("authorization")
    x_admin = request.headers.get("x-admin-token")
    x_muse = request.headers.get("x-muse-token")
    x_pn = request.headers.get("x-portfolio-news-token")
    x_beta = request.headers.get("x-beta-token")
    beta_cookie = request.cookies.get("webool_beta_session")

    channels: List[Tuple[str, str]] = []
    if auth_hdr is not None:
        channels.append(("authorization", _extract_authorization_header(auth_hdr) or ""))
    if x_pn is not None:
        clean_pn = x_pn.strip()
        if not clean_pn:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: Empty X-Portfolio-News-Token header",
            )
        channels.append(("x-portfolio-news-token", clean_pn))
    if x_admin is not None:
        clean_adm = x_admin.strip()
        if not clean_adm:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: Empty X-Admin-Token header",
            )
        channels.append(("x-admin-token", clean_adm))
    if x_muse is not None:
        clean_muse = x_muse.strip()
        if not clean_muse:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: Empty X-Muse-Token header",
            )
        channels.append(("x-muse-token", clean_muse))
    if x_beta is not None:
        clean_beta = x_beta.strip()
        if clean_beta:
            channels.append(("x-beta-token", clean_beta))
    if beta_cookie is not None:
        clean_cookie = beta_cookie.strip()
        if clean_cookie:
            channels.append(("beta_cookie", clean_cookie))

    distinct_values = {val for _, val in channels if val}
    if len(distinct_values) > 1:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Mixed or conflicting authentication credentials are not allowed",
        )

    # Reject beta credentials immediately with 403 (never fallback)
    if any(ch in ("x-beta-token", "beta_cookie") for ch, _ in channels) or any(
        val.startswith(("wbs_", "wba_")) for _, val in channels
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Beta credentials cannot access personal portfolio news",
        )

    if not distinct_values and not _owner_cookie_present(request):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Missing authentication credentials",
        )

    token_val = next(iter(distinct_values), "")

    # Validate channel placement rules for `pn_` vs `X-Portfolio-News-Token`
    if x_pn is not None and not token_val.startswith(PORTFOLIO_NEWS_TOKEN_PREFIX):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: X-Portfolio-News-Token must contain a scoped 'pn_' token",
        )
    if token_val.startswith(PORTFOLIO_NEWS_TOKEN_PREFIX):
        if any(ch in ("x-admin-token", "x-muse-token") for ch, _ in channels):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: Scoped news tokens cannot be submitted via X-Admin-Token or X-Muse-Token",
            )
        if not portfolio_news_tables_exist(db):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Portfolio news database schema is not initialized",
            )
        if require_owner:
            # Verify token first so revoked/invalid pn_ gets 401 while valid pn_ gets 403
            authenticate_capability_token(db, token_val, required_scope=required_scope)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Only owner credentials can manage portfolio news access tokens",
            )
        return authenticate_capability_token(db, token_val, required_scope=required_scope)

    # Browser owner reads use the Google cookie; mutations additionally require
    # CSRF/Origin and the session-bound action grant. Scoped pn_ remains separate.
    is_read = request.method.upper() in ("GET", "HEAD", "OPTIONS")
    owner_dependency = verify_owner_read_or_human_auth if is_read else verify_human_auth
    role = owner_dependency(
        request=request,
        authorization=auth_hdr,
        x_admin_token=x_admin,
        x_muse_token=x_muse,
        token=None,
    )
    principal = getattr(request.state, "auth_principal", None)
    owner_read = is_read and getattr(principal, "principal_type", None) == "owner_google_read"
    if role != Role.HUMAN and not owner_read:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Owner credentials required",
        )

    if not portfolio_news_tables_exist(db):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Portfolio news database schema is not initialized",
        )

    return NewsPrincipal(
        kind="owner",
        submitter_identity="owner:HUMAN",
        source=PORTFOLIO_NEWS_SOURCE,
        scopes=VALID_NEWS_SCOPES,
        token_id=None,
        label="owner",
    )
