"""Single-owner Google OIDC authentication, opaque server sessions, portfolio binding, and action grants."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hmac
import json
import os
import secrets
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import HTTPException, Request, Response, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.dashboard_workspace import dashboard_workspace
from app.owner_auth_database import (
    OwnerActionGrant,
    OwnerAuthEvent,
    OwnerOidcState,
    OwnerPortfolioBinding,
    OwnerProviderIdentity,
    OwnerSession,
    OwnerUser,
    initialize_owner_auth_database,
    owner_auth_tables_exist,
    utc_now,
)
from app.services.beta_ownership import static_pool_guard
from app.services.google_oidc import (
    DEFAULT_OIDC_STATE_TTL_SECONDS,
    GOOGLE_DEFAULT_ISSUER,
    JwksFetcher,
    OwnerCookiePolicy,
    TokenFetcher,
    VerifiedGoogleIdentity,
    build_google_authorization_url,
    decrypt_code_verifier,
    derive_session_csrf_token,
    encrypt_code_verifier,
    exchange_authorization_code,
    generate_pkce_pair,
    get_google_oidc_config,
    resolve_client_ip,
    resolve_owner_cookie_policy,
    sha256_hex,
    try_resolve_owner_cookie_policy,
    validate_return_to,
    verify_google_id_token,
    verify_same_origin,
)

OWNER_SESSION_ABSOLUTE_TTL_SECONDS = 12 * 60 * 60
OWNER_SESSION_IDLE_TTL_SECONDS = 60 * 60
OWNER_ACTION_GRANT_TTL_SECONDS = 15 * 60
OWNER_SESSION_PREFIX = "ows_"
OWNER_ACTION_PREFIX = "oag_"
OWNER_PROVIDER = "google"
OWNER_PORTFOLIO_KEY = "personal_primary"
OWNER_MUSE_PORTFOLIO = "main"
OWNER_BINDING_MODE = "cached_snapshot"

OWNER_AUTH_RATE_WINDOW_SECONDS = 60
OWNER_AUTH_RATE_MAX_ATTEMPTS = 20

_RATE_LOCK = threading.Lock()
_RATE_BUCKETS: Dict[str, List[float]] = {}

_SENSITIVE_DETAIL_SUBSTRINGS = (
    "secret",
    "token",
    "cookie",
    "verifier",
    "nonce",
    "auth",
    "csrf",
    "password",
    "credential",
    "hash",
    "email_raw",
)


def current_utc_now() -> datetime:
    """Clock hook wrapped cleanly for unit/integration clock-expiry tests."""
    return utc_now()


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def reset_owner_auth_rate_limits() -> None:
    with _RATE_LOCK:
        _RATE_BUCKETS.clear()


def _enforce_rate_limit(bucket_key: str, *, limit: int = OWNER_AUTH_RATE_MAX_ATTEMPTS) -> None:
    if not bucket_key or bucket_key.endswith(":global"):
        return
    now_ts = time.monotonic()
    with _RATE_LOCK:
        hits = [t for t in _RATE_BUCKETS.get(bucket_key, []) if now_ts - t < OWNER_AUTH_RATE_WINDOW_SECONDS]
        hits.append(now_ts)
        _RATE_BUCKETS[bucket_key] = hits
        if len(hits) > limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many authentication attempts. Please wait before retrying.",
            )


def redact_email_for_audit(raw_email: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    if not raw_email or not isinstance(raw_email, str) or "@" not in raw_email:
        return None, None
    clean = raw_email.strip().lower()
    local, domain = clean.split("@", 1)
    prefix = (local[0] + "***") if len(local) > 1 else "*"
    return f"{prefix}@{domain}", sha256_hex(clean)


def _redact_event_detail(detail: Optional[Dict[str, Any]]) -> str:
    if not isinstance(detail, dict):
        return "{}"
    cleaned: Dict[str, Any] = {}
    safe_keys = {"session_id", "identity_id", "binding_id", "grant_id", "state_id", "event_count"}
    for key, val in detail.items():
        lk = str(key).lower()
        if lk not in safe_keys and any(bad in lk for bad in _SENSITIVE_DETAIL_SUBSTRINGS):
            cleaned[key] = "[REDACTED]"
        elif isinstance(val, str) and "@" in val and lk not in ("issuer",):
            redacted, _ = redact_email_for_audit(val)
            cleaned[key] = redacted or "[REDACTED]"
        elif isinstance(val, str):
            cleaned[key] = val[:240]
        else:
            cleaned[key] = val
    return json.dumps(cleaned, sort_keys=True, default=str)


def record_owner_auth_event(
    db: Session,
    *,
    event_type: str,
    outcome: str,
    reason: Optional[str] = None,
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
    client_ip: Optional[str] = None,
    detail: Optional[Dict[str, Any]] = None,
    commit: bool = False,
) -> Optional[OwnerAuthEvent]:
    if not owner_auth_tables_exist(db):
        return None
    evt = OwnerAuthEvent(
        event_id=f"oae_{secrets.token_hex(12)}",
        user_id=user_id[:64] if user_id else None,
        session_id=session_id[:64] if session_id else None,
        event_type=event_type[:64],
        outcome=outcome[:32],
        reason=reason[:160] if reason else None,
        client_ip=(client_ip or "")[:64] or None,
        detail_json=_redact_event_detail(detail),
        created_at=current_utc_now(),
    )
    db.add(evt)
    if commit:
        db.commit()
    return evt


def _ua_hash(request: Optional[Request]) -> Optional[str]:
    if request is None:
        return None
    ua = (request.headers.get("user-agent") or "").strip()
    return sha256_hex(ua) if ua else None


def _get_current_human_master_digest(
    db: Optional[Session] = None,
    *,
    init_vault: bool = True,
) -> Optional[str]:
    from app.auth import SERVICE_HUMAN, ensure_auth_vault_initialized
    from app.database import ApiTokenVault, SessionLocal
    try:
        if init_vault:
            ensure_auth_vault_initialized()
        if db is None:
            with SessionLocal() as current_db:
                return _get_current_human_master_digest(current_db, init_vault=False)
        # Select the scalar afresh, bypassing both the process cache and an ORM
        # identity-map copy. A missing/unreadable vault can never validate a grant.
        value = db.query(ApiTokenVault.access_token).filter(ApiTokenVault.service_name == SERVICE_HUMAN).scalar()
        if value and value.startswith("pbkdf2_sha256$"):
            return sha256_hex(value)
    except Exception:
        return None
    return None


def _format_session_out(
    sess: OwnerSession,
    *,
    action_grant: Optional[OwnerActionGrant],
    now: datetime,
) -> Dict[str, Any]:
    action_exp = _aware(action_grant.expires_at) if action_grant else None
    sess_exp = _aware(sess.expires_at)
    idle_exp = _aware(sess.idle_expires_at)
    action_active = bool(action_grant and action_exp and now < action_exp and action_grant.revoked_at is None)
    return {
        "session_id": sess.session_id,
        "auth_method": sess.auth_method,
        "scope": sess.scope,
        "created_at": _aware(sess.created_at).isoformat(),
        "last_activity_at": _aware(sess.last_activity_at).isoformat(),
        "idle_expires_at": idle_exp.isoformat() if idle_exp else "",
        "expires_at": sess_exp.isoformat() if sess_exp else "",
        "action_unlocked": action_active,
        "action_expires_at": action_exp.isoformat() if action_active and action_exp else None,
    }


@dataclass(frozen=True)
class OwnerAuthContext:
    user: OwnerUser
    identity: OwnerProviderIdentity
    binding: OwnerPortfolioBinding
    session: OwnerSession
    csrf_token: str
    policy: OwnerCookiePolicy
    action_grant: Optional[OwnerActionGrant] = None


def extract_owner_session_cookie_value(request: Optional[Request]) -> Tuple[Optional[str], Optional[OwnerCookiePolicy], bool]:
    """Return `(raw_token, cookie_policy, rejected_cookie_present)` safely."""
    if request is None:
        return None, None, False
    cookies = getattr(request, "cookies", None) or {}
    host_cookie = cookies.get("__Host-webool_owner")
    plain_cookie = cookies.get("webool_owner")
    policy = try_resolve_owner_cookie_policy()

    if policy is None:
        return None, None, bool((host_cookie and host_cookie.strip()) or (plain_cookie and plain_cookie.strip()))

    if policy.cookie_name == "__Host-webool_owner":
        if host_cookie and host_cookie.strip():
            return host_cookie.strip(), policy, False
        if plain_cookie and plain_cookie.strip():
            return None, policy, True
        return None, policy, False

    if plain_cookie and plain_cookie.strip():
        return plain_cookie.strip(), policy, False
    if host_cookie and host_cookie.strip():
        return None, policy, True
    return None, policy, False


def _active_action_grant_for_session(
    db: Session,
    *,
    session_id: str,
    user_id: str,
    now: datetime,
    master_digest: Optional[str],
) -> Optional[OwnerActionGrant]:
    if not master_digest:
        return None
    grants = (
        db.query(OwnerActionGrant)
        .filter(
            OwnerActionGrant.session_id == session_id,
            OwnerActionGrant.user_id == user_id,
            OwnerActionGrant.revoked_at.is_(None),
        )
        .order_by(OwnerActionGrant.created_at.desc())
        .all()
    )
    for grant in grants:
        exp = _aware(grant.expires_at)
        if exp and now < exp and hmac.compare_digest(grant.master_credential_hash, master_digest):
            return grant
    return None


def _owner_artifact_hash(value: str, policy: OwnerCookiePolicy) -> str:
    """Bind Playground sessions and OIDC state to its origin in a shared auth store."""
    if dashboard_workspace() == "playground":
        return sha256_hex(f"playground\0{policy.public_origin}\0{value}")
    return sha256_hex(value)


def authenticate_owner_session_optional(
    db: Session,
    request: Request,
    *,
    require_csrf_and_origin: bool = False,
    now_fn: Optional[Callable[[], datetime]] = None,
) -> Optional[OwnerAuthContext]:
    """Read-only verification of active owner session cookie (ZERO DB writes)."""
    raw_token, policy, rejected_cookie = extract_owner_session_cookie_value(request)
    if rejected_cookie:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Rejected owner session cookie",
        )
    if not raw_token:
        return None

    if policy is None or not raw_token.startswith(OWNER_SESSION_PREFIX):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Invalid owner session cookie",
        )
    if not owner_auth_tables_exist(db):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Owner authentication store unavailable",
        )

    now = (now_fn or current_utc_now)()
    sess = db.query(OwnerSession).filter(OwnerSession.token_hash == _owner_artifact_hash(raw_token, policy)).first()
    if not sess:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Invalid owner session")
    if sess.revoked_at is not None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Owner session revoked")

    abs_exp = _aware(sess.expires_at)
    idle_exp = _aware(sess.idle_expires_at)
    if not abs_exp or now >= abs_exp or not idle_exp or now >= idle_exp:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Owner session expired")

    user = db.query(OwnerUser).filter(OwnerUser.user_id == sess.user_id).first()
    if not user or user.status != "active" or user.role != "owner":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Owner account inactive")

    identity = db.query(OwnerProviderIdentity).filter(OwnerProviderIdentity.identity_id == sess.identity_id).first()
    if not identity or identity.user_id != user.user_id or identity.provider != OWNER_PROVIDER:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Owner identity binding missing")

    configured_sub = os.getenv("GOOGLE_OWNER_SUB", "").strip()
    if configured_sub and not hmac.compare_digest(identity.subject, configured_sub):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Owner identity mismatch")

    binding = (
        db.query(OwnerPortfolioBinding)
        .filter(
            OwnerPortfolioBinding.user_id == user.user_id,
            OwnerPortfolioBinding.portfolio_key == OWNER_PORTFOLIO_KEY,
            OwnerPortfolioBinding.status == "active",
        )
        .first()
    )
    if not binding or binding.muse_portfolio_name != OWNER_MUSE_PORTFOLIO:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Owner portfolio binding inactive")

    try:
        expected_csrf = derive_session_csrf_token(sess.session_id, sess.token_hash)
    except HTTPException:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Owner session signing key mismatch") from None
    if not hmac.compare_digest(sha256_hex(expected_csrf), sess.csrf_token_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Owner session CSRF binding invalid")

    if require_csrf_and_origin:
        verify_same_origin(request, policy)
        csrf_hdr = (request.headers.get("x-csrf-token") or "").strip()
        if not csrf_hdr or not hmac.compare_digest(sha256_hex(csrf_hdr), sess.csrf_token_hash):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Missing or invalid X-CSRF-Token header",
            )

    master_digest = _get_current_human_master_digest(db=db, init_vault=False)
    active_grant = _active_action_grant_for_session(
        db,
        session_id=sess.session_id,
        user_id=user.user_id,
        now=now,
        master_digest=master_digest,
    )
    return OwnerAuthContext(
        user=user,
        identity=identity,
        binding=binding,
        session=sess,
        csrf_token=expected_csrf,
        policy=policy,
        action_grant=active_grant,
    )


def authenticate_owner_session_required(
    db: Session,
    request: Request,
    *,
    require_csrf_and_origin: bool = False,
    now_fn: Optional[Callable[[], datetime]] = None,
) -> OwnerAuthContext:
    ctx = authenticate_owner_session_optional(
        db,
        request,
        require_csrf_and_origin=require_csrf_and_origin,
        now_fn=now_fn,
    )
    if ctx is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Owner Google login required",
        )
    return ctx


def authenticate_owner_action_from_request(
    db: Session,
    request: Request,
    *,
    now_fn: Optional[Callable[[], datetime]] = None,
) -> OwnerAuthContext:
    """Verify active owner session cookie + CSRF/Origin (for mutations) + valid bound Master Action grant."""
    is_mutation = request.method.upper() not in ("GET", "HEAD", "OPTIONS")
    ctx = authenticate_owner_session_required(
        db,
        request,
        require_csrf_and_origin=is_mutation,
        now_fn=now_fn,
    )
    raw_action = (request.headers.get("x-owner-action-token") or "").strip()
    if not raw_action or not raw_action.startswith(OWNER_ACTION_PREFIX):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Owner Master Action confirmation required",
        )

    master_digest = _get_current_human_master_digest(db=db, init_vault=True)
    if not master_digest:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication vault unavailable",
        )

    now = (now_fn or current_utc_now)()
    grant = (
        db.query(OwnerActionGrant)
        .filter(OwnerActionGrant.token_hash == sha256_hex(raw_action))
        .first()
    )
    if (
        not grant
        or grant.session_id != ctx.session.session_id
        or grant.user_id != ctx.user.user_id
        or grant.revoked_at is not None
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Invalid or revoked Owner Action grant",
        )

    grant_exp = _aware(grant.expires_at)
    if not grant_exp or now >= grant_exp:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Owner Action grant expired",
        )

    if not hmac.compare_digest(grant.master_credential_hash, master_digest):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Owner Action grant invalidated by credential rotation",
        )

    return OwnerAuthContext(
        user=ctx.user,
        identity=ctx.identity,
        binding=ctx.binding,
        session=ctx.session,
        csrf_token=ctx.csrf_token,
        policy=ctx.policy,
        action_grant=grant,
    )


def build_me_payload(ctx: OwnerAuthContext, *, now_fn: Optional[Callable[[], datetime]] = None) -> Dict[str, Any]:
    now = (now_fn or current_utc_now)()
    return {
        "authenticated": True,
        "principal_type": "owner_google_read",
        "owner": {
            "user_id": ctx.user.user_id,
            "role": ctx.user.role,
            "display_name": ctx.user.display_name,
            "email_masked": ctx.user.primary_email_redacted,
            "portfolio_key": ctx.binding.portfolio_key,
            "portfolio": ctx.binding.muse_portfolio_name,
            "binding_mode": ctx.binding.binding_mode,
        },
        "session": _format_session_out(ctx.session, action_grant=ctx.action_grant, now=now),
        "csrf_token": ctx.csrf_token,
    }


def _set_cookie_with_policy(
    response: Response,
    *,
    key: str,
    value: str,
    max_age: int,
    secure: bool,
) -> None:
    response.set_cookie(
        key=key,
        value=value,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )


def clear_owner_cookies(response: Response, policy: Optional[OwnerCookiePolicy] = None) -> None:
    for cookie_name, secure_flag in (
        ("__Host-webool_owner", True if policy is None else policy.secure),
        ("webool_owner", False),
        ("__Host-webool_oidc_bind", True if policy is None else policy.secure),
        ("webool_oidc_bind", False),
        ("webool_session", False),
    ):
        response.delete_cookie(key=cookie_name, path="/", secure=secure_flag, httponly=True, samesite="lax")


def start_google_oidc_login(
    db: Session,
    *,
    request: Request,
    response: Response,
    next_path: Optional[str] = None,
    prompt_select_account: bool = False,
    now_fn: Optional[Callable[[], datetime]] = None,
) -> str:
    """Create one-time OIDC PKCE state, set HttpOnly bind cookie, and return Google auth redirect URL."""
    client_ip = resolve_client_ip(request)
    _enforce_rate_limit(f"oidc_start:{client_ip}")
    config = get_google_oidc_config()
    return_to = validate_return_to(next_path, strict=True)
    if not owner_auth_tables_exist(db):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Owner authentication schema not initialized",
        )

    now = (now_fn or current_utc_now)()
    raw_state = f"ost_{secrets.token_urlsafe(32)}"
    raw_nonce = f"non_{secrets.token_urlsafe(32)}"
    raw_bind = f"obd_{secrets.token_urlsafe(32)}"
    code_verifier, code_challenge = generate_pkce_pair()
    enc_verifier = encrypt_code_verifier(code_verifier)

    with static_pool_guard(db):
        # Clean up stale expired OIDC state rows (best-effort housekeeping inside auth write)
        cutoff = now - timedelta(hours=24)
        db.query(OwnerOidcState).filter(OwnerOidcState.expires_at < cutoff).delete(synchronize_session=False)

        row = OwnerOidcState(
            state_id=f"st_{secrets.token_hex(10)}",
            state_hash=_owner_artifact_hash(raw_state, config.cookie_policy),
            nonce_hash=sha256_hex(raw_nonce),
            code_verifier_enc=enc_verifier,
            browser_bind_hash=sha256_hex(raw_bind),
            return_to=return_to,
            client_ip=client_ip[:64] if client_ip else None,
            user_agent_hash=_ua_hash(request),
            created_at=now,
            expires_at=now + timedelta(seconds=DEFAULT_OIDC_STATE_TTL_SECONDS),
        )
        db.add(row)
        record_owner_auth_event(
            db,
            event_type="OWNER_OIDC_STARTED",
            outcome="ALLOW",
            client_ip=client_ip,
            detail={"state_id": row.state_id},
        )
        db.commit()

    _set_cookie_with_policy(
        response,
        key=config.cookie_policy.bind_cookie_name,
        value=raw_bind,
        max_age=DEFAULT_OIDC_STATE_TTL_SECONDS,
        secure=config.cookie_policy.secure,
    )
    response.headers["Cache-Control"] = "no-store"
    return build_google_authorization_url(
        config,
        state=raw_state,
        nonce=raw_nonce,
        code_challenge=code_challenge,
        prompt_select_account=prompt_select_account,
    )


def _resolve_or_bootstrap_single_owner(
    db: Session,
    verified: VerifiedGoogleIdentity,
    *,
    owner_sub_cfg: Optional[str],
    owner_email_cfg: Optional[str],
    client_ip: str,
    now: datetime,
) -> Tuple[OwnerUser, OwnerProviderIdentity, OwnerPortfolioBinding, str]:
    """Bind or verify the single allowed Google owner atomically without side-creating $10k/paper accounts."""
    email_redacted, email_hash = redact_email_for_audit(verified.email)

    existing_identity = (
        db.query(OwnerProviderIdentity)
        .filter(OwnerProviderIdentity.provider == OWNER_PROVIDER)
        .first()
    )
    if existing_identity is not None:
        if owner_sub_cfg and not hmac.compare_digest(existing_identity.subject, owner_sub_cfg):
            record_owner_auth_event(
                db,
                event_type="OWNER_LOGIN_DENIED",
                outcome="DENY",
                reason="configured_sub_mismatch_bound_identity",
                client_ip=client_ip,
                commit=True,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This Google account is not authorized to access this dashboard.",
            )

        if not (
            hmac.compare_digest(existing_identity.issuer, verified.issuer)
            and hmac.compare_digest(existing_identity.subject, verified.subject)
        ):
            record_owner_auth_event(
                db,
                event_type="OWNER_LOGIN_DENIED",
                outcome="DENY",
                reason="non_owner_google_subject",
                client_ip=client_ip,
                commit=True,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This Google account is not authorized to access this dashboard.",
            )

        user = db.query(OwnerUser).filter(OwnerUser.user_id == existing_identity.user_id).first()
        binding = (
            db.query(OwnerPortfolioBinding)
            .filter(
                OwnerPortfolioBinding.user_id == existing_identity.user_id,
                OwnerPortfolioBinding.portfolio_key == OWNER_PORTFOLIO_KEY,
                OwnerPortfolioBinding.status == "active",
            )
            .first()
        )
        if not user or user.status != "active" or not binding or binding.muse_portfolio_name != OWNER_MUSE_PORTFOLIO:
            record_owner_auth_event(
                db,
                event_type="OWNER_LOGIN_DENIED",
                outcome="DENY",
                reason="owner_user_or_binding_inactive",
                user_id=existing_identity.user_id,
                client_ip=client_ip,
                commit=True,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Owner access is disabled or unconfigured.",
            )

        existing_identity.last_verified_at = now
        existing_identity.email_redacted = email_redacted
        existing_identity.email_hash = email_hash
        existing_identity.email_verified = True
        if verified.display_name:
            user.display_name = verified.display_name
        user.primary_email_redacted = email_redacted
        user.primary_email_hash = email_hash
        user.updated_at = now
        return user, existing_identity, binding, existing_identity.bound_via

    # First-time atomic binding: strict allowlist check BEFORE creating any owner records
    bound_via: str
    if owner_sub_cfg:
        if not hmac.compare_digest(verified.subject, owner_sub_cfg):
            record_owner_auth_event(
                db,
                event_type="OWNER_LOGIN_DENIED",
                outcome="DENY",
                reason="subject_not_in_owner_allowlist",
                client_ip=client_ip,
                commit=True,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This Google account is not authorized to access this dashboard.",
            )
        bound_via = "explicit_sub"
    elif owner_email_cfg:
        if not (verified.email_verified and hmac.compare_digest(verified.email, owner_email_cfg)):
            record_owner_auth_event(
                db,
                event_type="OWNER_LOGIN_DENIED",
                outcome="DENY",
                reason="email_not_in_owner_bootstrap_allowlist",
                client_ip=client_ip,
                commit=True,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This Google account is not authorized to access this dashboard.",
            )
        bound_via = "email_bootstrap"
    else:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Owner allowlist not configured",
        )

    user = OwnerUser(
        user_id=f"ou_{secrets.token_hex(10)}",
        role="owner",
        status="active",
        display_name=verified.display_name or "Owner",
        primary_email_redacted=email_redacted,
        primary_email_hash=email_hash,
        created_at=now,
        updated_at=now,
    )
    identity = OwnerProviderIdentity(
        identity_id=f"opi_{secrets.token_hex(10)}",
        user_id=user.user_id,
        provider=OWNER_PROVIDER,
        issuer=verified.issuer,
        subject=verified.subject,
        email_redacted=email_redacted,
        email_hash=email_hash,
        email_verified=True,
        bound_via=bound_via,
        bound_at=now,
        last_verified_at=now,
    )
    binding = OwnerPortfolioBinding(
        binding_id=f"opb_{secrets.token_hex(10)}",
        user_id=user.user_id,
        portfolio_key=OWNER_PORTFOLIO_KEY,
        muse_portfolio_name=OWNER_MUSE_PORTFOLIO,
        binding_mode=OWNER_BINDING_MODE,
        status="active",
        created_at=now,
        updated_at=now,
    )
    try:
        db.add(user)
        db.flush()
        db.add(identity)
        db.flush()
        db.add(binding)
        db.flush()
    except IntegrityError:
        db.rollback()
        winner = (
            db.query(OwnerProviderIdentity)
            .filter(OwnerProviderIdentity.provider == OWNER_PROVIDER)
            .first()
        )
        if (
            winner is not None
            and hmac.compare_digest(winner.issuer, verified.issuer)
            and hmac.compare_digest(winner.subject, verified.subject)
        ):
            win_user = db.query(OwnerUser).filter(OwnerUser.user_id == winner.user_id, OwnerUser.status == "active").first()
            win_binding = (
                db.query(OwnerPortfolioBinding)
                .filter(
                    OwnerPortfolioBinding.user_id == winner.user_id,
                    OwnerPortfolioBinding.portfolio_key == OWNER_PORTFOLIO_KEY,
                    OwnerPortfolioBinding.status == "active",
                )
                .first()
            )
            if win_user and win_binding:
                return win_user, winner, win_binding, winner.bound_via
        record_owner_auth_event(
            db,
            event_type="OWNER_BOOTSTRAP_RACE_DENIED",
            outcome="DENY",
            reason="concurrent_single_owner_conflict",
            client_ip=client_ip,
            commit=True,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This Google account is not authorized to access this dashboard.",
        ) from None

    record_owner_auth_event(
        db,
        event_type="OWNER_IDENTITY_BOUND",
        outcome="SUCCESS",
        reason=bound_via,
        user_id=user.user_id,
        client_ip=client_ip,
        detail={"identity_id": identity.identity_id, "binding_id": binding.binding_id, "bound_via": bound_via},
    )
    return user, identity, binding, bound_via


def complete_google_oidc_callback(
    db: Session,
    *,
    request: Request,
    response: Response,
    code: Optional[str],
    state: Optional[str],
    oauth_error: Optional[str] = None,
    token_fetcher: Optional[TokenFetcher] = None,
    jwks_fetcher: Optional[JwksFetcher] = None,
    now_fn: Optional[Callable[[], datetime]] = None,
) -> Dict[str, Any]:
    """Complete OIDC callback: consume single-use state, verify PKCE & ID token, enforce allowlist, rotate session."""
    client_ip = resolve_client_ip(request)
    _enforce_rate_limit(f"oidc_cb:{client_ip}")
    config = get_google_oidc_config()
    now = (now_fn or current_utc_now)()
    response.headers["Cache-Control"] = "no-store"

    # Always clear transient bind cookie after callback attempt
    response.delete_cookie(
        key=config.cookie_policy.bind_cookie_name,
        path="/",
        secure=config.cookie_policy.secure,
        httponly=True,
        samesite="lax",
    )

    if not owner_auth_tables_exist(db):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Owner authentication schema not initialized",
        )

    if oauth_error:
        record_owner_auth_event(
            db,
            event_type="OWNER_CALLBACK_REJECTED",
            outcome="DENY",
            reason=f"provider_error:{str(oauth_error)[:64]}",
            client_ip=client_ip,
            commit=True,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Google authentication was cancelled or denied",
        )

    clean_code = (code or "").strip()
    clean_state = (state or "").strip()
    if not clean_code or not clean_state:
        record_owner_auth_event(
            db,
            event_type="OWNER_CALLBACK_REJECTED",
            outcome="DENY",
            reason="missing_code_or_state",
            client_ip=client_ip,
            commit=True,
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing OIDC code or state")

    bind_cookie = (request.cookies.get(config.cookie_policy.bind_cookie_name) or "").strip()
    if not bind_cookie:
        record_owner_auth_event(
            db,
            event_type="OWNER_CALLBACK_REJECTED",
            outcome="DENY",
            reason="missing_bind_cookie",
            client_ip=client_ip,
            commit=True,
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing browser OIDC binding cookie")

    bind = db.get_bind() if hasattr(db, "get_bind") else None
    is_sqlite = bind is not None and getattr(bind.dialect, "name", "") == "sqlite"
    sql_now = now.astimezone(timezone.utc).replace(tzinfo=None) if is_sqlite else now

    with static_pool_guard(db):
        state_row = (
            db.query(OwnerOidcState)
            .filter(OwnerOidcState.state_hash == _owner_artifact_hash(clean_state, config.cookie_policy))
            .first()
        )
        if not state_row:
            record_owner_auth_event(
                db,
                event_type="OWNER_CALLBACK_REJECTED",
                outcome="DENY",
                reason="unknown_state",
                client_ip=client_ip,
                commit=True,
            )
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or unknown OIDC state")

        if state_row.consumed_at is not None:
            record_owner_auth_event(
                db,
                event_type="OWNER_CALLBACK_REJECTED",
                outcome="DENY",
                reason="replayed_state",
                client_ip=client_ip,
                detail={"state_id": state_row.state_id},
                commit=True,
            )
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="OIDC state already consumed")

        state_exp = _aware(state_row.expires_at)
        if not state_exp or now >= state_exp:
            record_owner_auth_event(
                db,
                event_type="OWNER_CALLBACK_REJECTED",
                outcome="DENY",
                reason="expired_state",
                client_ip=client_ip,
                detail={"state_id": state_row.state_id},
                commit=True,
            )
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="OIDC state expired")

        if not hmac.compare_digest(sha256_hex(bind_cookie), state_row.browser_bind_hash):
            record_owner_auth_event(
                db,
                event_type="OWNER_CALLBACK_REJECTED",
                outcome="DENY",
                reason="browser_bind_mismatch",
                client_ip=client_ip,
                detail={"state_id": state_row.state_id},
                commit=True,
            )
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Browser session mismatch for OIDC state")

        code_verifier = decrypt_code_verifier(state_row.code_verifier_enc)
        nonce_hash = state_row.nonce_hash
        return_to = validate_return_to(state_row.return_to, strict=False)

        updated = (
            db.query(OwnerOidcState)
            .filter(
                OwnerOidcState.state_id == state_row.state_id,
                OwnerOidcState.consumed_at.is_(None),
                OwnerOidcState.expires_at > sql_now,
            )
            .update(
                {OwnerOidcState.consumed_at: now, OwnerOidcState.code_verifier_enc: ""},
                synchronize_session=False,
            )
        )
        if updated != 1:
            db.rollback()
            record_owner_auth_event(
                db,
                event_type="OWNER_CALLBACK_REJECTED",
                outcome="DENY",
                reason="concurrent_state_replay",
                client_ip=client_ip,
                detail={"state_id": state_row.state_id},
                commit=True,
            )
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="OIDC state already consumed")
        db.commit()

    # Perform authorization code exchange & JWKS signature verification cleanly
    try:
        token_payload = exchange_authorization_code(
            config,
            code=clean_code,
            code_verifier=code_verifier,
            token_fetcher=token_fetcher,
        )
        verified = verify_google_id_token(
            token_payload["id_token"],
            config,
            expected_nonce_hash=nonce_hash,
            jwks_fetcher=jwks_fetcher,
            now_fn=lambda: now,
        )
    except HTTPException as exc:
        record_owner_auth_event(
            db,
            event_type="OWNER_OIDC_VERIFICATION_FAILED",
            outcome="DENY",
            reason=str(exc.detail)[:160],
            client_ip=client_ip,
            commit=True,
        )
        raise

    # Atomic single-owner allowlist check / binding + session rotation (fixation defense)
    prior_cookie, _, _ = extract_owner_session_cookie_value(request)
    raw_session = f"{OWNER_SESSION_PREFIX}{secrets.token_urlsafe(36)}"
    token_hash = _owner_artifact_hash(raw_session, config.cookie_policy)
    session_id = f"os_{secrets.token_hex(12)}"
    raw_csrf = derive_session_csrf_token(session_id, token_hash)

    with static_pool_guard(db):
        user, identity, binding, bound_via = _resolve_or_bootstrap_single_owner(
            db,
            verified,
            owner_sub_cfg=config.owner_sub,
            owner_email_cfg=config.owner_email,
            client_ip=client_ip,
            now=now,
        )

        # Session fixation defense: always revoke any pre-existing presented session + linked grants on new login
        if prior_cookie and prior_cookie.startswith(OWNER_SESSION_PREFIX):
            prior_hash = _owner_artifact_hash(prior_cookie, config.cookie_policy)
            old_sess = db.query(OwnerSession).filter(OwnerSession.token_hash == prior_hash).first()
            if old_sess and old_sess.revoked_at is None:
                old_sess.revoked_at = now
                old_sess.revoked_reason = "rotated_on_login"
                db.query(OwnerActionGrant).filter(
                    OwnerActionGrant.session_id == old_sess.session_id,
                    OwnerActionGrant.revoked_at.is_(None),
                ).update(
                    {OwnerActionGrant.revoked_at: now, OwnerActionGrant.revoked_reason: "session_rotated"},
                    synchronize_session=False,
                )

        new_sess = OwnerSession(
            session_id=session_id,
            user_id=user.user_id,
            identity_id=identity.identity_id,
            token_hash=token_hash,
            csrf_token_hash=sha256_hex(raw_csrf),
            auth_method="google_oidc",
            scope="owner_read",
            created_at=now,
            last_activity_at=now,
            idle_expires_at=now + timedelta(seconds=OWNER_SESSION_IDLE_TTL_SECONDS),
            expires_at=now + timedelta(seconds=OWNER_SESSION_ABSOLUTE_TTL_SECONDS),
            client_ip=client_ip[:64] if client_ip else None,
            user_agent_hash=_ua_hash(request),
        )
        db.add(new_sess)
        record_owner_auth_event(
            db,
            event_type="OWNER_LOGIN_SUCCEEDED",
            outcome="ALLOW",
            reason=bound_via,
            user_id=user.user_id,
            session_id=session_id,
            client_ip=client_ip,
            detail={"identity_id": identity.identity_id, "binding_id": binding.binding_id, "session_id": session_id},
        )
        db.commit()

    # Clear legacy cookie just in case browser still holds an obsolete role cookie
    response.delete_cookie(key="webool_session", path="/", httponly=True, samesite="lax")
    _set_cookie_with_policy(
        response,
        key=config.cookie_policy.cookie_name,
        value=raw_session,
        max_age=OWNER_SESSION_ABSOLUTE_TTL_SECONDS,
        secure=config.cookie_policy.secure,
    )
    return {
        "status": "success",
        "return_to": return_to,
        "session_id": session_id,
        "user_id": user.user_id,
    }


def keepalive_owner_session(
    db: Session,
    *,
    request: Request,
    response: Response,
    now_fn: Optional[Callable[[], datetime]] = None,
) -> Dict[str, Any]:
    """Extend idle_expires_at via CSRF+Origin verified POST without extending abs TTL or action grants."""
    ctx = authenticate_owner_session_required(db, request, require_csrf_and_origin=True, now_fn=now_fn)
    now = (now_fn or current_utc_now)()
    abs_exp = _aware(ctx.session.expires_at)
    new_idle = min(abs_exp, now + timedelta(seconds=OWNER_SESSION_IDLE_TTL_SECONDS))

    with static_pool_guard(db):
        row = db.query(OwnerSession).filter(OwnerSession.session_id == ctx.session.session_id).one()
        row.last_activity_at = now
        row.idle_expires_at = new_idle
        db.commit()
        db.refresh(row)

    response.headers["Cache-Control"] = "no-store"
    return {
        "status": "success",
        "session": _format_session_out(row, action_grant=ctx.action_grant, now=now),
    }


def logout_owner_session(
    db: Session,
    *,
    request: Request,
    response: Response,
    now_fn: Optional[Callable[[], datetime]] = None,
) -> Dict[str, Any]:
    """Revoke current owner session and all bound action grants via CSRF+Origin verified POST."""
    ctx = authenticate_owner_session_required(db, request, require_csrf_and_origin=True, now_fn=now_fn)
    now = (now_fn or current_utc_now)()
    client_ip = resolve_client_ip(request)

    with static_pool_guard(db):
        sess = db.query(OwnerSession).filter(OwnerSession.session_id == ctx.session.session_id).one()
        if sess.revoked_at is None:
            sess.revoked_at = now
            sess.revoked_reason = "user_logout"
        db.query(OwnerActionGrant).filter(
            OwnerActionGrant.session_id == ctx.session.session_id,
            OwnerActionGrant.revoked_at.is_(None),
        ).update(
            {OwnerActionGrant.revoked_at: now, OwnerActionGrant.revoked_reason: "session_logout"},
            synchronize_session=False,
        )
        record_owner_auth_event(
            db,
            event_type="OWNER_LOGOUT",
            outcome="REVOKED",
            user_id=ctx.user.user_id,
            session_id=ctx.session.session_id,
            client_ip=client_ip,
            detail={"session_id": ctx.session.session_id},
        )
        db.commit()

    clear_owner_cookies(response, ctx.policy)
    response.headers["Cache-Control"] = "no-store"
    return {"status": "success", "message": "Owner session revoked"}


def unlock_owner_actions(
    db: Session,
    *,
    request: Request,
    response: Response,
    secret: str,
    now_fn: Optional[Callable[[], datetime]] = None,
) -> Dict[str, Any]:
    """Verify existing HUMAN_MASTER_SECRET and bind a 15m OwnerActionGrant to the active owner session."""
    from app.auth import Role, authenticate_credential

    ctx = authenticate_owner_session_required(db, request, require_csrf_and_origin=True, now_fn=now_fn)
    client_ip = resolve_client_ip(request)
    _enforce_rate_limit(f"action_unlock:{client_ip}", limit=10)
    now = (now_fn or current_utc_now)()
    response.headers["Cache-Control"] = "no-store"

    role, verified_hash = authenticate_credential(secret, client_ip=client_ip)
    if role != Role.HUMAN:
        record_owner_auth_event(
            db,
            event_type="OWNER_ACTION_UNLOCK_FAILED",
            outcome="DENY",
            reason="invalid_master_secret",
            user_id=ctx.user.user_id,
            session_id=ctx.session.session_id,
            client_ip=client_ip,
            commit=True,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Valid Master Human secret required for trading actions",
        )

    current_digest = _get_current_human_master_digest(db=db, init_vault=False)
    if not current_digest:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Authentication vault unavailable")
    master_digest = sha256_hex(verified_hash)
    if not hmac.compare_digest(master_digest, current_digest):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Unauthorized: Master Human secret changed; confirm the current key again")

    raw_grant = f"{OWNER_ACTION_PREFIX}{secrets.token_urlsafe(32)}"
    abs_exp = _aware(ctx.session.expires_at)
    grant_exp = min(abs_exp, now + timedelta(seconds=OWNER_ACTION_GRANT_TTL_SECONDS))
    ttl_seconds = max(0, int((grant_exp - now).total_seconds()))

    grant = OwnerActionGrant(
        grant_id=f"oag_{secrets.token_hex(10)}",
        session_id=ctx.session.session_id,
        user_id=ctx.user.user_id,
        token_hash=sha256_hex(raw_grant),
        master_credential_hash=master_digest,
        created_at=now,
        expires_at=grant_exp,
    )
    with static_pool_guard(db):
        db.add(grant)
        record_owner_auth_event(
            db,
            event_type="OWNER_ACTION_UNLOCKED",
            outcome="ALLOW",
            user_id=ctx.user.user_id,
            session_id=ctx.session.session_id,
            client_ip=client_ip,
            detail={"grant_id": grant.grant_id, "session_id": ctx.session.session_id},
        )
        db.commit()
        db.refresh(grant)

    return {
        "status": "success",
        "action_token": raw_grant,
        "action_expires_at": grant_exp.isoformat(),
        "ttl_seconds": ttl_seconds,
        "session": _format_session_out(ctx.session, action_grant=grant, now=now),
    }


def lock_owner_actions(
    db: Session,
    *,
    request: Request,
    response: Response,
    now_fn: Optional[Callable[[], datetime]] = None,
) -> Dict[str, Any]:
    """Revoke active OwnerActionGrants tied to the current owner session."""
    ctx = authenticate_owner_session_required(db, request, require_csrf_and_origin=True, now_fn=now_fn)
    now = (now_fn or current_utc_now)()
    client_ip = resolve_client_ip(request)
    with static_pool_guard(db):
        db.query(OwnerActionGrant).filter(
            OwnerActionGrant.session_id == ctx.session.session_id,
            OwnerActionGrant.revoked_at.is_(None),
        ).update(
            {OwnerActionGrant.revoked_at: now, OwnerActionGrant.revoked_reason: "user_action_lock"},
            synchronize_session=False,
        )
        record_owner_auth_event(
            db,
            event_type="OWNER_ACTION_LOCKED",
            outcome="REVOKED",
            user_id=ctx.user.user_id,
            session_id=ctx.session.session_id,
            client_ip=client_ip,
        )
        db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"status": "success", "message": "Trading action unlock cleared", "action_unlocked": False}


def revoke_all_owner_action_grants(db: Session, *, reason: str = "master_secret_rotated") -> int:
    """Invalidate all active OwnerActionGrants immediately (called when HUMAN_MASTER rotates)."""
    if not owner_auth_tables_exist(db):
        return 0
    now = current_utc_now()
    with static_pool_guard(db):
        count = (
            db.query(OwnerActionGrant)
            .filter(OwnerActionGrant.revoked_at.is_(None))
            .update(
                {OwnerActionGrant.revoked_at: now, OwnerActionGrant.revoked_reason: reason[:120]},
                synchronize_session=False,
            )
        )
        if count:
            record_owner_auth_event(
                db,
                event_type="OWNER_ACTION_GRANTS_REVOKED",
                outcome="REVOKED",
                reason=reason[:160],
                detail={"event_count": count},
            )
        db.commit()
    return int(count or 0)


def revoke_all_owner_sessions(db: Session, *, reason: str = "admin_revoked") -> Dict[str, int]:
    """Revoke every active owner session, action grant, and pending OIDC state."""
    if not owner_auth_tables_exist(db):
        return {"sessions_revoked": 0, "action_grants_revoked": 0, "oidc_states_invalidated": 0}
    now = current_utc_now()
    with static_pool_guard(db):
        sess_count = (
            db.query(OwnerSession)
            .filter(OwnerSession.revoked_at.is_(None))
            .update(
                {OwnerSession.revoked_at: now, OwnerSession.revoked_reason: reason[:120]},
                synchronize_session=False,
            )
        )
        grant_count = (
            db.query(OwnerActionGrant)
            .filter(OwnerActionGrant.revoked_at.is_(None))
            .update(
                {OwnerActionGrant.revoked_at: now, OwnerActionGrant.revoked_reason: reason[:120]},
                synchronize_session=False,
            )
        )
        state_count = (
            db.query(OwnerOidcState)
            .filter(OwnerOidcState.consumed_at.is_(None))
            .update(
                {OwnerOidcState.consumed_at: now, OwnerOidcState.code_verifier_enc: ""},
                synchronize_session=False,
            )
        )
        record_owner_auth_event(
            db,
            event_type="OWNER_SESSIONS_REVOKED_ALL",
            outcome="REVOKED",
            reason=reason[:160],
            detail={"event_count": int(sess_count or 0)},
        )
        db.commit()
    return {
        "sessions_revoked": int(sess_count or 0),
        "action_grants_revoked": int(grant_count or 0),
        "oidc_states_invalidated": int(state_count or 0),
    }


def reset_owner_identity_binding(db: Session, *, reason: str = "admin_identity_reset") -> Dict[str, Any]:
    """Revoke all sessions/grants and remove bound Google provider identity so operator can re-bind cleanly."""
    if not owner_auth_tables_exist(db):
        return {"identities_removed": 0, "sessions_revoked": 0, "action_grants_revoked": 0}
    revoked = revoke_all_owner_sessions(db, reason=reason)
    with static_pool_guard(db):
        removed = db.query(OwnerProviderIdentity).delete(synchronize_session=False)
        record_owner_auth_event(
            db,
            event_type="OWNER_IDENTITY_RESET",
            outcome="REVOKED",
            reason=reason[:160],
            detail={"event_count": int(removed or 0)},
        )
        db.commit()
    return {
        "identities_removed": int(removed or 0),
        **revoked,
    }


def get_owner_auth_status_summary(db: Session) -> Dict[str, Any]:
    """Read-only redacted summary for CLI diagnostics (never returns secrets, tokens, or raw emails)."""
    if not owner_auth_tables_exist(db):
        return {"initialized": False}
    now = current_utc_now()
    users = db.query(OwnerUser).all()
    identities = db.query(OwnerProviderIdentity).all()
    bindings = db.query(OwnerPortfolioBinding).all()
    sessions = db.query(OwnerSession).all()
    grants = db.query(OwnerActionGrant).all()
    active_sessions = [
        s for s in sessions if s.revoked_at is None and _aware(s.expires_at) > now and _aware(s.idle_expires_at) > now
    ]
    active_grants = [g for g in grants if g.revoked_at is None and _aware(g.expires_at) > now]
    return {
        "initialized": True,
        "owner_users": len(users),
        "bound_identities": [
            {
                "identity_id": i.identity_id,
                "provider": i.provider,
                "issuer": i.issuer,
                "subject_prefix": f"{i.subject[:6]}..." if i.subject else None,
                "email_redacted": i.email_redacted,
                "bound_via": i.bound_via,
                "bound_at": _aware(i.bound_at).isoformat() if i.bound_at else None,
            }
            for i in identities
        ],
        "portfolio_bindings": [
            {
                "binding_id": b.binding_id,
                "portfolio_key": b.portfolio_key,
                "portfolio": b.muse_portfolio_name,
                "binding_mode": b.binding_mode,
                "status": b.status,
            }
            for b in bindings
        ],
        "active_sessions": len(active_sessions),
        "active_action_grants": len(active_grants),
    }
