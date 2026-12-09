"""Phase 5 Closed Beta authentication, sessions, scoped agent credentials, recovery, and audit logging.

Extends the existing PBKDF2-HMAC-SHA256 / SHA-256 vault design without external identity vendors.
Beta principals (`beta_user`, `beta_agent`) are strictly separated from `Role.HUMAN` master credentials
and can never access live brokerage routes or another tenant's resources.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Tuple

from fastapi import HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.auth import Role, hash_secret, verify_secret_hash
from app.beta_database import (
    BetaAgentCredential,
    BetaAuditEvent,
    BetaPortfolioGrant,
    BetaRecoveryToken,
    BetaSession,
    BetaUser,
    beta_tables_exist,
    utc_now,
)


BETA_SESSION_COOKIE = "webool_beta_session"
BETA_SESSION_PREFIX = "wbs_"
BETA_AGENT_PREFIX = "wba_"
BETA_RECOVERY_PREFIX = "wbr_"

SCOPE_BETA_USER = "beta_user"
SCOPE_AGENT_READ = "agent_read"
SCOPE_JOURNAL_WRITE = "journal_write"
SCOPE_PAPER_EXECUTE = "paper_execute"

ALLOWED_AGENT_SCOPES: FrozenSet[str] = frozenset({
    SCOPE_AGENT_READ,
    SCOPE_JOURNAL_WRITE,
    SCOPE_PAPER_EXECUTE,
})
FULL_BETA_USER_SCOPES: FrozenSet[str] = frozenset({
    SCOPE_BETA_USER,
    SCOPE_AGENT_READ,
    SCOPE_JOURNAL_WRITE,
    SCOPE_PAPER_EXECUTE,
})

SESSION_IDLE_TTL_SECONDS = 900       # 15 minutes sliding idle window
SESSION_ABSOLUTE_TTL_SECONDS = 86400  # 24 hours absolute maximum
RECOVERY_TOKEN_TTL_SECONDS = 1800    # 30 minutes
MAX_AGENT_CRED_TTL_DAYS = 90

_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,47}$", re.ASCII)
_PORTFOLIO_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,49}$", re.ASCII)
_AGENT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{1,63}$", re.ASCII)

# Sliding-window brute-force limiter (IP + username keyed)
_BETA_FAILED_ATTEMPTS: Dict[str, List[float]] = {}
BETA_MAX_FAILED_ATTEMPTS = 5
BETA_LOCKOUT_WINDOW_SEC = 60


def is_beta_feature_enabled() -> bool:
    """Operator feature-disable switch for rapid incident containment (Workstream 5.5)."""
    return os.getenv("BETA_FEATURE_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")


def require_beta_feature_enabled() -> None:
    if not is_beta_feature_enabled():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Beta features temporarily disabled by operator kill switch",
        )


def reset_beta_rate_limits() -> None:
    """Clear in-memory beta brute-force rate-limit buckets (for isolated test fixtures)."""
    _BETA_FAILED_ATTEMPTS.clear()


def _check_beta_rate_limit(key: str) -> None:
    if not key:
        return
    now = time.time()
    attempts = [t for t in _BETA_FAILED_ATTEMPTS.get(key, []) if now - t < BETA_LOCKOUT_WINDOW_SEC]
    _BETA_FAILED_ATTEMPTS[key] = attempts
    if len(attempts) >= BETA_MAX_FAILED_ATTEMPTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed authentication attempts. Please try again later.",
        )


def _record_beta_failed_attempt(key: str) -> None:
    if not key:
        return
    now = time.time()
    attempts = [t for t in _BETA_FAILED_ATTEMPTS.get(key, []) if now - t < BETA_LOCKOUT_WINDOW_SEC]
    attempts.append(now)
    _BETA_FAILED_ATTEMPTS[key] = attempts


def _clear_beta_failed_attempt(key: str) -> None:
    if key:
        _BETA_FAILED_ATTEMPTS.pop(key, None)


def sha256_hex(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _normalize_dt(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def sanitize_username(username: str) -> str:
    clean = (username or "").strip().lower()
    if not _USERNAME_RE.fullmatch(clean):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Username must be 3-48 lowercase alphanumeric, '.', '_', or '-' characters starting with alphanumeric.",
        )
    if clean in ("main", "playground", "system", "admin", "root", "muse", "human"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Reserved username cannot be used for beta accounts.",
        )
    return clean


def redact_email(email: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    if not email or not email.strip():
        return None, None
    clean = email.strip().lower()
    if "@" not in clean:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Invalid email format")
    local, domain = clean.split("@", 1)
    if not local or "." not in domain:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Invalid email format")
    prefix = local[0] + "***" if len(local) > 1 else "*"
    return f"{prefix}@{domain}", sha256_hex(clean)


def validate_agent_scopes(raw_scopes: Iterable[str]) -> List[str]:
    cleaned = sorted({str(s).strip().lower() for s in raw_scopes if str(s).strip()})
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="At least one agent scope is required (agent_read, journal_write, paper_execute).",
        )
    invalid = [s for s in cleaned if s not in ALLOWED_AGENT_SCOPES]
    if invalid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Disallowed or privileged scope(s) rejected for beta agent credential: {invalid}",
        )
    return cleaned


def _redact_audit_detail(detail: Optional[Dict[str, Any]]) -> str:
    if not isinstance(detail, dict):
        return "{}"
    redacted: Dict[str, Any] = {}
    safe_key_whitelist = {"expected_run_key", "schedule_key", "token_id", "key_prefix", "token_prefix"}
    for k, v in detail.items():
        lk = str(k).lower()
        if lk not in safe_key_whitelist and any(
            bad in lk for bad in ("password", "secret", "token", "cookie", "auth", "csrf", "hash", "credential")
        ):
            redacted[k] = "[REDACTED]"
        elif isinstance(v, str):
            redacted[k] = v[:256]
        else:
            redacted[k] = v
    return json.dumps(redacted, sort_keys=True, default=str)


def record_audit_event(
    db: Session,
    *,
    actor_type: str,
    action: str,
    outcome: str,
    actor_user_id: Optional[str] = None,
    target_type: Optional[str] = None,
    target_id: Optional[str] = None,
    client_ip: Optional[str] = None,
    detail: Optional[Dict[str, Any]] = None,
    commit: bool = False,
) -> Optional[BetaAuditEvent]:
    if not beta_tables_exist(db):
        return None
    evt = BetaAuditEvent(
        event_id=f"evt_{secrets.token_hex(12)}",
        actor_type=actor_type[:32],
        actor_user_id=actor_user_id[:64] if actor_user_id else None,
        action=action[:64],
        target_type=target_type[:64] if target_type else None,
        target_id=target_id[:128] if target_id else None,
        outcome=outcome[:32],
        client_ip=(client_ip or "")[:64] or None,
        detail_json=_redact_audit_detail(detail),
        created_at=utc_now(),
    )
    db.add(evt)
    if commit:
        db.commit()
    return evt


@dataclass(frozen=True)
class AuthPrincipal:
    principal_type: str  # legacy_human | legacy_muse | legacy_muse_read | beta_user | beta_agent
    role: Role
    user_id: Optional[str] = None
    username: Optional[str] = None
    session_id: Optional[str] = None
    cred_id: Optional[str] = None
    agent_name: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    scopes: FrozenSet[str] = frozenset()
    auth_mechanism: str = "legacy_header"

    @property
    def is_beta(self) -> bool:
        return self.principal_type in ("beta_user", "beta_agent")

    @property
    def is_legacy(self) -> bool:
        return not self.is_beta

    @property
    def is_legacy_human(self) -> bool:
        return self.principal_type == "legacy_human"

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes


def role_to_legacy_principal(role: Role, auth_mechanism: str = "legacy_header") -> AuthPrincipal:
    if role == Role.HUMAN:
        return AuthPrincipal(
            principal_type="legacy_human",
            role=Role.HUMAN,
            scopes=frozenset({"human_admin", SCOPE_BETA_USER, SCOPE_AGENT_READ, SCOPE_JOURNAL_WRITE, SCOPE_PAPER_EXECUTE}),
            auth_mechanism=auth_mechanism,
        )
    if role == Role.MUSE:
        return AuthPrincipal(
            principal_type="legacy_muse",
            role=Role.MUSE,
            scopes=frozenset({SCOPE_AGENT_READ, SCOPE_JOURNAL_WRITE, SCOPE_PAPER_EXECUTE}),
            auth_mechanism=auth_mechanism,
        )
    return AuthPrincipal(
        principal_type="legacy_muse_read",
        role=Role.MUSE_READ,
        scopes=frozenset({SCOPE_AGENT_READ}),
        auth_mechanism=auth_mechanism,
    )


def _extract_bearer_value(authorization: Optional[str]) -> Optional[str]:
    if not isinstance(authorization, str) or not authorization.strip():
        return None
    parts = authorization.strip().split()
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return authorization.strip()


def extract_beta_credential_from_request(request: Request) -> Tuple[Optional[str], Optional[str]]:
    """Inspect request headers/cookies and return (token_value, source) iff it is a beta credential.

    Explicit Beta headers (`X-Beta-Token`, Bearer/X-Muse-Token with `wbs_`/`wba_`) take precedence
    over the browser cookie `webool_beta_session`. If an explicit non-beta auth header is sent
    (`Authorization`, `X-Muse-Token`, `X-Admin-Token`), do not fall back to the beta cookie.
    """
    if request is None:
        return None, None
    x_beta = request.headers.get("x-beta-token")
    if x_beta and x_beta.strip():
        return x_beta.strip(), "header"

    auth_bearer = _extract_bearer_value(request.headers.get("authorization"))
    if auth_bearer and (auth_bearer.startswith(BETA_SESSION_PREFIX) or auth_bearer.startswith(BETA_AGENT_PREFIX)):
        return auth_bearer, "header"

    x_muse = request.headers.get("x-muse-token")
    if x_muse and (x_muse.strip().startswith(BETA_SESSION_PREFIX) or x_muse.strip().startswith(BETA_AGENT_PREFIX)):
        return x_muse.strip(), "header"

    x_admin = request.headers.get("x-admin-token")
    if x_admin and (x_admin.strip().startswith(BETA_SESSION_PREFIX) or x_admin.strip().startswith(BETA_AGENT_PREFIX)):
        return x_admin.strip(), "header"

    query_tok = request.query_params.get("token") if getattr(request, "query_params", None) else None

    # Explicit non-beta credential headers or query token must stay on legacy auth path instead of ambient cookie fallback
    if (
        (auth_bearer and auth_bearer.strip())
        or (x_muse and x_muse.strip())
        or (x_admin and x_admin.strip())
        or (query_tok and str(query_tok).strip())
    ):
        return None, None

    cookie_val = request.cookies.get(BETA_SESSION_COOKIE)
    if cookie_val and cookie_val.strip():
        return cookie_val.strip(), "cookie"

    return None, None


def _map_scopes_to_role(scopes: FrozenSet[str]) -> Role:
    # NEVER returns Role.HUMAN for any beta principal.
    if SCOPE_PAPER_EXECUTE in scopes or SCOPE_JOURNAL_WRITE in scopes or SCOPE_BETA_USER in scopes:
        return Role.MUSE
    return Role.MUSE_READ


def authenticate_beta_credential(
    db: Session,
    token_str: str,
    *,
    source: str,
    request: Optional[Request] = None,
) -> AuthPrincipal:
    """Authenticate an opaque beta session or scoped agent credential against `beta_platform`."""
    require_beta_feature_enabled()
    if not token_str or not beta_tables_exist(db):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Beta session or token unavailable",
        )

    clean = token_str.strip()
    now = utc_now()
    digest = sha256_hex(clean)

    # 1. Agent credentials (wba_...) — never valid via session cookie
    if clean.startswith(BETA_AGENT_PREFIX) and source != "cookie":
        cred = db.query(BetaAgentCredential).filter(BetaAgentCredential.token_hash == digest).first()
        if not cred:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Invalid beta agent credential")
        if cred.revoked_at is not None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Beta agent credential revoked")
        if now >= _normalize_dt(cred.expires_at):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Beta agent credential expired")

        user = db.query(BetaUser).filter(BetaUser.user_id == cred.user_id).first()
        if not user or user.status != "active":
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Account is disabled or revoked")

        scopes = frozenset(s.strip() for s in (cred.scopes or "").split(",") if s.strip() in ALLOWED_AGENT_SCOPES)
        if not scopes:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden: Agent credential has no active scopes")

        return AuthPrincipal(
            principal_type="beta_agent",
            role=_map_scopes_to_role(scopes),
            user_id=user.user_id,
            username=user.username,
            cred_id=cred.cred_id,
            agent_name=cred.agent_name,
            provider=cred.provider,
            model=cred.model,
            scopes=scopes,
            auth_mechanism="beta_bearer",
        )

    # 2. User sessions (wbs_...) via header OR cookie
    if clean.startswith(BETA_SESSION_PREFIX):
        sess = db.query(BetaSession).filter(BetaSession.token_hash == digest).first()
        if not sess:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Invalid beta session")
        if sess.revoked_at is not None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Beta session revoked")
        if now >= _normalize_dt(sess.expires_at) or now >= _normalize_dt(sess.idle_expires_at):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Beta session expired")

        user = db.query(BetaUser).filter(BetaUser.user_id == sess.user_id).first()
        if not user or user.status != "active":
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Account is disabled or revoked")

        # Cookie-authenticated state mutations MUST include valid X-CSRF-Token header
        if source == "cookie" and request is not None and request.method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            csrf_header = (request.headers.get("x-csrf-token") or "").strip()
            if not csrf_header or not hmac.compare_digest(sha256_hex(csrf_header), sess.csrf_token_hash):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Forbidden: Missing or invalid CSRF token for cookie-authenticated mutation",
                )

        scopes = frozenset(
            s.strip()
            for s in (sess.scopes or "").split(",")
            if s.strip() in FULL_BETA_USER_SCOPES
        )
        return AuthPrincipal(
            principal_type="beta_user",
            role=_map_scopes_to_role(scopes),
            user_id=user.user_id,
            username=user.username,
            session_id=sess.session_id,
            scopes=scopes,
            auth_mechanism="cookie" if source == "cookie" else "beta_bearer",
        )

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Invalid beta credential format")


# -------------------------------------------------------------
# User, Session, Agent Credential & Recovery Management Helpers
# -------------------------------------------------------------

def create_beta_user(
    db: Session,
    *,
    username: str,
    password: str,
    display_name: Optional[str] = None,
    email: Optional[str] = None,
    cohort: Optional[str] = None,
    actor_ip: Optional[str] = None,
) -> Dict[str, Any]:
    clean_user = sanitize_username(username)
    if not password or len(password) < 10:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Beta password must be at least 10 characters long.",
        )
    if db.query(BetaUser).filter(BetaUser.username == clean_user).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Username '{clean_user}' already exists")

    email_red, email_hash = redact_email(email)
    user = BetaUser(
        user_id=f"bu_{secrets.token_hex(10)}",
        username=clean_user,
        display_name=(display_name or clean_user).strip()[:120] or clean_user,
        email_redacted=email_red,
        email_hash=email_hash,
        password_hash=hash_secret(password),
        status="active",
        cohort=(cohort or "").strip()[:64] or None,
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db.add(user)
    record_audit_event(
        db,
        actor_type="HUMAN_ADMIN",
        action="BETA_USER_CREATED",
        outcome="SUCCESS",
        target_type="beta_user",
        target_id=user.user_id,
        client_ip=actor_ip,
        detail={"username": user.username, "cohort": user.cohort},
    )
    db.commit()
    db.refresh(user)
    return serialize_beta_user(user)


def serialize_beta_user(user: BetaUser) -> Dict[str, Any]:
    return {
        "user_id": user.user_id,
        "username": user.username,
        "display_name": user.display_name,
        "email_redacted": user.email_redacted,
        "status": user.status,
        "cohort": user.cohort,
        "onboarding_started_at": user.onboarding_started_at.isoformat() if user.onboarding_started_at else None,
        "onboarding_completed_at": user.onboarding_completed_at.isoformat() if user.onboarding_completed_at else None,
        "core_flow_completions": int(user.core_flow_completions or 0),
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "disabled_at": user.disabled_at.isoformat() if user.disabled_at else None,
        "revoked_at": user.revoked_at.isoformat() if user.revoked_at else None,
    }


def _revoke_user_credentials_and_sessions(db: Session, user_id: str, reason: str) -> None:
    now = utc_now()
    db.query(BetaSession).filter(
        BetaSession.user_id == user_id,
        BetaSession.revoked_at.is_(None),
    ).update({"revoked_at": now, "revoked_reason": reason[:120]}, synchronize_session=False)
    db.query(BetaAgentCredential).filter(
        BetaAgentCredential.user_id == user_id,
        BetaAgentCredential.revoked_at.is_(None),
    ).update({"revoked_at": now, "revoked_reason": reason[:120]}, synchronize_session=False)
    db.query(BetaRecoveryToken).filter(
        BetaRecoveryToken.user_id == user_id,
        BetaRecoveryToken.used_at.is_(None),
    ).update({"used_at": now}, synchronize_session=False)


def set_beta_user_status(
    db: Session,
    user_id: str,
    *,
    new_status: str,
    reason: str,
    actor_ip: Optional[str] = None,
) -> Dict[str, Any]:
    user = db.query(BetaUser).filter(BetaUser.user_id == user_id).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Beta user not found")
    now = utc_now()
    user.status = new_status
    user.updated_at = now
    if new_status == "disabled":
        user.disabled_at = now
    elif new_status == "revoked":
        user.revoked_at = now
        db.query(BetaPortfolioGrant).filter(
            BetaPortfolioGrant.user_id == user_id,
            BetaPortfolioGrant.status == "active",
        ).update({"status": "revoked", "revoked_at": now}, synchronize_session=False)
    _revoke_user_credentials_and_sessions(db, user_id, reason)
    record_audit_event(
        db,
        actor_type="HUMAN_ADMIN",
        action=f"BETA_USER_{new_status.upper()}",
        outcome="REVOKED",
        target_type="beta_user",
        target_id=user.user_id,
        client_ip=actor_ip,
        detail={"reason": reason},
    )
    db.commit()
    db.refresh(user)
    return serialize_beta_user(user)


def login_beta_user(
    db: Session,
    *,
    username: str,
    password: str,
    client_ip: str,
    request: Request,
    response: Response,
) -> Dict[str, Any]:
    require_beta_feature_enabled()
    clean_user = (username or "").strip().lower()
    ip_key = f"login_ip:{client_ip}"
    user_key = f"login_user:{clean_user}" if clean_user else ""
    _check_beta_rate_limit(ip_key)
    if user_key:
        _check_beta_rate_limit(user_key)

    user = db.query(BetaUser).filter(BetaUser.username == clean_user).first() if clean_user else None
    valid = bool(user and user.status == "active" and verify_secret_hash(password or "", user.password_hash))
    if not valid:
        _record_beta_failed_attempt(ip_key)
        if user_key:
            _record_beta_failed_attempt(user_key)
        record_audit_event(
            db,
            actor_type="ANONYMOUS",
            action="BETA_LOGIN_FAILED",
            outcome="DENY",
            actor_user_id=user.user_id if user else None,
            client_ip=client_ip,
            detail={"username": clean_user or "empty"},
            commit=True,
        )
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")

    _clear_beta_failed_attempt(ip_key)
    _clear_beta_failed_attempt(user_key)

    raw_session = f"{BETA_SESSION_PREFIX}{secrets.token_urlsafe(32)}"
    raw_csrf = f"csrf_{secrets.token_urlsafe(24)}"
    now = utc_now()
    sess = BetaSession(
        session_id=f"bs_{secrets.token_hex(12)}",
        user_id=user.user_id,
        token_hash=sha256_hex(raw_session),
        csrf_token_hash=sha256_hex(raw_csrf),
        scopes=",".join(sorted(FULL_BETA_USER_SCOPES)),
        created_at=now,
        last_seen_at=now,
        idle_expires_at=now + timedelta(seconds=SESSION_IDLE_TTL_SECONDS),
        expires_at=now + timedelta(seconds=SESSION_ABSOLUTE_TTL_SECONDS),
    )
    db.add(sess)
    record_audit_event(
        db,
        actor_type="BETA_USER",
        actor_user_id=user.user_id,
        action="BETA_LOGIN_SUCCEEDED",
        outcome="ALLOW",
        target_type="beta_session",
        target_id=sess.session_id,
        client_ip=client_ip,
        detail={"username": user.username},
    )
    db.commit()

    is_secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(
        key=BETA_SESSION_COOKIE,
        value=raw_session,
        max_age=SESSION_IDLE_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"

    return {
        "status": "success",
        "principal_type": "beta_user",
        "session_id": sess.session_id,
        "session_token": raw_session,
        "csrf_token": raw_csrf,
        "expires_at": sess.expires_at.isoformat(),
        "idle_expires_at": sess.idle_expires_at.isoformat(),
        "scopes": sorted(FULL_BETA_USER_SCOPES),
        "user": serialize_beta_user(user),
    }


def logout_beta_session(
    db: Session,
    principal: AuthPrincipal,
    response: Response,
    *,
    client_ip: Optional[str] = None,
) -> Dict[str, Any]:
    if principal.session_id:
        sess = db.query(BetaSession).filter(BetaSession.session_id == principal.session_id).first()
        if sess and sess.revoked_at is None:
            sess.revoked_at = utc_now()
            sess.revoked_reason = "user_logout"
        record_audit_event(
            db,
            actor_type="BETA_USER",
            actor_user_id=principal.user_id,
            action="BETA_LOGOUT",
            outcome="REVOKED",
            target_type="beta_session",
            target_id=principal.session_id,
            client_ip=client_ip,
        )
        db.commit()
    response.delete_cookie(key=BETA_SESSION_COOKIE, path="/")
    return {"status": "success", "message": "Beta session revoked"}


def issue_recovery_token(
    db: Session,
    user_id: str,
    *,
    issued_by: str = "HUMAN_ADMIN",
    ttl_seconds: int = RECOVERY_TOKEN_TTL_SECONDS,
    client_ip: Optional[str] = None,
) -> Dict[str, Any]:
    user = db.query(BetaUser).filter(BetaUser.user_id == user_id).first()
    if not user or user.status == "deleted":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Beta user not found")

    raw_token = f"{BETA_RECOVERY_PREFIX}{secrets.token_urlsafe(24)}"
    now = utc_now()
    rec = BetaRecoveryToken(
        token_id=f"rec_{secrets.token_hex(10)}",
        user_id=user.user_id,
        token_hash=sha256_hex(raw_token),
        issued_by=issued_by,
        created_at=now,
        expires_at=now + timedelta(seconds=max(60, int(ttl_seconds))),
    )
    db.add(rec)
    record_audit_event(
        db,
        actor_type="HUMAN_ADMIN",
        action="BETA_RECOVERY_ISSUED",
        outcome="SUCCESS",
        target_type="beta_user",
        target_id=user.user_id,
        client_ip=client_ip,
        detail={"token_id": rec.token_id},
    )
    db.commit()
    return {
        "status": "success",
        "token_id": rec.token_id,
        "user_id": user.user_id,
        "recovery_token": raw_token,
        "expires_at": rec.expires_at.isoformat(),
    }


def complete_account_recovery(
    db: Session,
    *,
    username: str,
    recovery_token: str,
    new_password: str,
    client_ip: str,
) -> Dict[str, Any]:
    require_beta_feature_enabled()
    clean_user = (username or "").strip().lower()
    rate_key = f"recover_ip:{client_ip}"
    _check_beta_rate_limit(rate_key)

    if not new_password or len(new_password) < 10:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="New password must be at least 10 characters long.",
        )

    from app.services.beta_ownership import static_pool_guard

    clean_tok = (recovery_token or "").strip()
    tok_digest = sha256_hex(clean_tok) if clean_tok.startswith(BETA_RECOVERY_PREFIX) else ""
    now = utc_now()
    target_user_id: Optional[str] = None
    target_token_id: Optional[str] = None
    rec_expires_at: Optional[datetime] = None

    # Pre-validate without holding FOR UPDATE row locks across expensive PBKDF2 hashing
    with static_pool_guard(db):
        user = db.query(BetaUser).filter(BetaUser.username == clean_user).first() if clean_user else None
        rec = None
        if user and tok_digest:
            rec = (
                db.query(BetaRecoveryToken)
                .filter(
                    BetaRecoveryToken.user_id == user.user_id,
                    BetaRecoveryToken.token_hash == tok_digest,
                )
                .first()
            )
        if (
            not user
            or user.status != "active"
            or not rec
            or rec.used_at is not None
            or now >= _normalize_dt(rec.expires_at)
        ):
            user_id_for_audit = user.user_id if user else None
            db.rollback()
            _record_beta_failed_attempt(rate_key)
            record_audit_event(
                db,
                actor_type="ANONYMOUS",
                action="BETA_RECOVERY_FAILED",
                outcome="DENY",
                actor_user_id=user_id_for_audit,
                client_ip=client_ip,
                detail={"username": clean_user or "unknown"},
                commit=True,
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid or expired recovery token",
            )
        target_user_id = user.user_id
        target_token_id = rec.token_id
        rec_expires_at = _normalize_dt(rec.expires_at)
        # End implicit read-only transaction before hashing so PG write transaction acquires a fresh snapshot
        db.rollback()

    # Compute password hash outside any lock/transaction so concurrent requests never deadlock
    new_pw_hash = hash_secret(new_password)

    # Atomic conditional single-use token consumption + password rotation + revocation in one transaction
    with static_pool_guard(db):
        consume_now = utc_now()
        bind = db.get_bind() if hasattr(db, "get_bind") else None
        is_sqlite = bind is not None and getattr(bind.dialect, "name", "") == "sqlite"
        if rec_expires_at is None or consume_now >= rec_expires_at:
            _record_beta_failed_attempt(rate_key)
            record_audit_event(
                db,
                actor_type="ANONYMOUS",
                action="BETA_RECOVERY_FAILED",
                outcome="EXPIRED",
                actor_user_id=target_user_id,
                client_ip=client_ip,
                detail={"username": clean_user or "unknown"},
                commit=True,
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid or expired recovery token",
            )

        sql_now = consume_now.astimezone(timezone.utc).replace(tzinfo=None) if is_sqlite else consume_now
        consumed = (
            db.query(BetaRecoveryToken)
            .filter(
                BetaRecoveryToken.token_id == target_token_id,
                BetaRecoveryToken.user_id == target_user_id,
                BetaRecoveryToken.token_hash == tok_digest,
                BetaRecoveryToken.used_at.is_(None),
                BetaRecoveryToken.expires_at > sql_now,
            )
            .update({BetaRecoveryToken.used_at: consume_now}, synchronize_session=False)
        )
        if consumed != 1:
            db.rollback()
            _record_beta_failed_attempt(rate_key)
            record_audit_event(
                db,
                actor_type="ANONYMOUS",
                action="BETA_RECOVERY_FAILED",
                outcome="REPLAY_OR_EXPIRED",
                actor_user_id=target_user_id,
                client_ip=client_ip,
                detail={"username": clean_user or "unknown", "token_id": target_token_id},
                commit=True,
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid or expired recovery token",
            )

        user_updated = (
            db.query(BetaUser)
            .filter(
                BetaUser.user_id == target_user_id,
                BetaUser.status == "active",
            )
            .update(
                {
                    BetaUser.password_hash: new_pw_hash,
                    BetaUser.updated_at: consume_now,
                },
                synchronize_session=False,
            )
        )
        if user_updated != 1:
            db.rollback()
            _record_beta_failed_attempt(rate_key)
            record_audit_event(
                db,
                actor_type="ANONYMOUS",
                action="BETA_RECOVERY_FAILED",
                outcome="USER_UNAVAILABLE",
                actor_user_id=target_user_id,
                client_ip=client_ip,
                detail={"username": clean_user or "unknown"},
                commit=True,
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid or expired recovery token",
            )

        _revoke_user_credentials_and_sessions(db, target_user_id, "password_reset_recovery")
        record_audit_event(
            db,
            actor_type="BETA_USER",
            actor_user_id=target_user_id,
            action="BETA_RECOVERY_COMPLETED",
            outcome="SUCCESS",
            target_type="beta_user",
            target_id=target_user_id,
            client_ip=client_ip,
            detail={"token_id": target_token_id},
        )
        db.commit()
    return {"status": "success", "message": "Password reset complete; prior sessions invalidated."}


def create_agent_credential(
    db: Session,
    *,
    user_id: str,
    agent_name: str,
    scopes: Iterable[str],
    provider: Optional[str] = None,
    model: Optional[str] = None,
    ttl_days: int = 30,
    client_ip: Optional[str] = None,
) -> Dict[str, Any]:
    clean_name = (agent_name or "").strip().lower()
    if not _AGENT_NAME_RE.fullmatch(clean_name):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="agent_name must be 2-64 lowercase alphanumeric, '.', '_', or '-' characters.",
        )
    user = db.query(BetaUser).filter(BetaUser.user_id == user_id, BetaUser.status == "active").first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active beta user not found")

    validated_scopes = validate_agent_scopes(scopes)
    bounded_days = max(1, min(int(ttl_days), MAX_AGENT_CRED_TTL_DAYS))
    raw_token = f"{BETA_AGENT_PREFIX}{secrets.token_urlsafe(32)}"
    now = utc_now()
    cred = BetaAgentCredential(
        cred_id=f"ba_{secrets.token_hex(10)}",
        user_id=user.user_id,
        agent_name=clean_name,
        provider=(provider or "").strip()[:64] or None,
        model=(model or "").strip()[:120] or None,
        scopes=",".join(validated_scopes),
        token_hash=sha256_hex(raw_token),
        token_prefix=f"{raw_token[:10]}...",
        created_at=now,
        expires_at=now + timedelta(days=bounded_days),
    )
    db.add(cred)
    record_audit_event(
        db,
        actor_type="BETA_USER",
        actor_user_id=user.user_id,
        action="BETA_AGENT_CREDENTIAL_CREATED",
        outcome="SUCCESS",
        target_type="beta_agent_credential",
        target_id=cred.cred_id,
        client_ip=client_ip,
        detail={"agent_name": cred.agent_name, "scopes": validated_scopes},
    )
    db.commit()
    db.refresh(cred)
    return {
        "cred_id": cred.cred_id,
        "agent_name": cred.agent_name,
        "provider": cred.provider,
        "model": cred.model,
        "scopes": validated_scopes,
        "token": raw_token,  # Shown ONCE on issuance
        "token_prefix": cred.token_prefix,
        "expires_at": cred.expires_at.isoformat(),
        "created_at": cred.created_at.isoformat(),
    }


def list_agent_credentials(db: Session, *, user_id: str) -> List[Dict[str, Any]]:
    rows = (
        db.query(BetaAgentCredential)
        .filter(BetaAgentCredential.user_id == user_id)
        .order_by(BetaAgentCredential.created_at.desc())
        .all()
    )
    return [
        {
            "cred_id": r.cred_id,
            "agent_name": r.agent_name,
            "provider": r.provider,
            "model": r.model,
            "scopes": [s for s in (r.scopes or "").split(",") if s],
            "token_prefix": r.token_prefix,
            "expires_at": r.expires_at.isoformat() if r.expires_at else None,
            "revoked_at": r.revoked_at.isoformat() if r.revoked_at else None,
            "revoked_reason": r.revoked_reason,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


def list_beta_users(
    db: Session,
    *,
    cohort: Optional[str] = None,
    status_filter: Optional[str] = None,
) -> List[Dict[str, Any]]:
    q = db.query(BetaUser)
    if cohort:
        q = q.filter(BetaUser.cohort == cohort.strip().lower())
    if status_filter:
        q = q.filter(BetaUser.status == status_filter.strip().lower())
    rows = q.order_by(BetaUser.created_at.desc()).limit(200).all()
    return [serialize_beta_user(u) for u in rows]


def revoke_agent_credential(
    db: Session,
    *,
    user_id: str,
    cred_id: str,
    reason: str = "owner_revoked",
    client_ip: Optional[str] = None,
) -> Dict[str, Any]:
    cred = (
        db.query(BetaAgentCredential)
        .filter(BetaAgentCredential.cred_id == cred_id, BetaAgentCredential.user_id == user_id)
        .first()
    )
    if not cred:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden: Agent credential inaccessible")
    if cred.revoked_at is None:
        cred.revoked_at = utc_now()
        cred.revoked_reason = reason[:120]
    record_audit_event(
        db,
        actor_type="BETA_USER",
        actor_user_id=user_id,
        action="BETA_AGENT_CREDENTIAL_REVOKED",
        outcome="REVOKED",
        target_type="beta_agent_credential",
        target_id=cred.cred_id,
        client_ip=client_ip,
        detail={"reason": reason},
    )
    db.commit()
    return {
        "status": "success",
        "cred_id": cred.cred_id,
        "revoked_at": cred.revoked_at.isoformat(),
    }
