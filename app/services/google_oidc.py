"""Google OIDC Authorization Code + PKCE (S256) and PyJWT JWKS verification helpers.

Security properties enforced here:
- Uses `PyJWT` for asymmetric ID token verification (`RS256`, `ES256` only — never `none` or `HS*`).
- Requests strictly `openid email profile` scopes (no Drive/Gmail/offline scopes or Google refresh tokens).
- Validates HTTPS public origin, strict local-only cookie downgrade opt-in, same-origin CSRF origin checks,
  and relative allowlisted `return_to` paths (zero open redirects).
- Fail-closed when configuration is missing or malformed; never falls back to anonymous or email-trusted identity.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import ipaddress
import json
import os
import posixpath
import re
import secrets
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote, urlencode, urlparse, urlsplit
import urllib.error
import urllib.request

from cryptography.fernet import Fernet
from fastapi import HTTPException, Request, status
import jwt


GOOGLE_DEFAULT_ISSUER = "https://accounts.google.com"
GOOGLE_DEFAULT_AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_DEFAULT_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
GOOGLE_DEFAULT_JWKS_URI = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_REQUIRED_SCOPE = "openid email profile"

ALLOWED_OIDC_ALGORITHMS = ("RS256", "ES256")
ALLOWED_LOCAL_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1"})
DEFAULT_OIDC_STATE_TTL_SECONDS = 600
DEFAULT_CLOCK_SKEW_SECONDS = 30
OWNER_RETURN_TO_DEFAULT = "/dashboard/"

TokenFetcher = Callable[[str, Dict[str, str], float], Dict[str, Any]]
JwksFetcher = Callable[[str, float], Dict[str, Any]]


@dataclass(frozen=True)
class OwnerCookiePolicy:
    public_origin: str
    cookie_name: str
    bind_cookie_name: str
    secure: bool
    local_insecure_test_mode: bool


@dataclass(frozen=True)
class GoogleOidcConfig:
    client_id: str
    client_secret: str
    owner_sub: Optional[str]
    owner_email: Optional[str]
    public_origin: str
    redirect_uri: str
    issuer: str
    accepted_issuers: Tuple[str, ...]
    auth_endpoint: str
    token_endpoint: str
    jwks_uri: str
    clock_skew_seconds: int
    cookie_policy: OwnerCookiePolicy


@dataclass(frozen=True)
class VerifiedGoogleIdentity:
    issuer: str
    subject: str
    email: str
    email_verified: bool
    display_name: Optional[str]


def _normalize_origin(raw_origin: str) -> str:
    clean = (raw_origin or "").strip()
    if not clean or any(c.isspace() for c in clean):
        raise ValueError("OWNER_AUTH_PUBLIC_ORIGIN must be set without whitespace")
    parsed = urlsplit(clean)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise ValueError("OWNER_AUTH_PUBLIC_ORIGIN must be an explicit http/https origin")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("OWNER_AUTH_PUBLIC_ORIGIN must not contain a path, query, or fragment")
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def resolve_owner_cookie_policy() -> OwnerCookiePolicy:
    """Resolve cookie security policy strictly from server config (never headers/X-Forwarded-Proto)."""
    raw_origin = os.getenv("OWNER_AUTH_PUBLIC_ORIGIN", "").strip()
    allow_insecure = os.getenv("OWNER_AUTH_ALLOW_INSECURE_LOCAL_COOKIE", "false").strip().lower() == "true"

    if not raw_origin:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Owner Google authentication is unavailable: OWNER_AUTH_PUBLIC_ORIGIN not configured",
        )
    try:
        origin = _normalize_origin(raw_origin)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Owner Google authentication misconfigured: {exc}",
        ) from None

    parsed = urlsplit(origin)
    if parsed.scheme == "https":
        return OwnerCookiePolicy(
            public_origin=origin,
            cookie_name="__Host-webool_owner",
            bind_cookie_name="__Host-webool_oidc_bind",
            secure=True,
            local_insecure_test_mode=False,
        )

    if (
        allow_insecure
        and parsed.scheme == "http"
        and (parsed.hostname or "").lower() in ALLOWED_LOCAL_LOOPBACK_HOSTS
    ):
        return OwnerCookiePolicy(
            public_origin=origin,
            cookie_name="webool_owner",
            bind_cookie_name="webool_oidc_bind",
            secure=False,
            local_insecure_test_mode=True,
        )

    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=(
            "Owner Google authentication requires HTTPS OWNER_AUTH_PUBLIC_ORIGIN "
            "(HTTP is allowed only with explicit OWNER_AUTH_ALLOW_INSECURE_LOCAL_COOKIE=true on localhost/127.0.0.1)"
        ),
    )


def try_resolve_owner_cookie_policy() -> Optional[OwnerCookiePolicy]:
    try:
        return resolve_owner_cookie_policy()
    except HTTPException:
        return None


def get_google_oidc_config() -> GoogleOidcConfig:
    """Load and validate fail-closed Google OIDC runtime configuration."""
    cookie_policy = resolve_owner_cookie_policy()
    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    owner_sub = os.getenv("GOOGLE_OWNER_SUB", "").strip() or None
    raw_email = os.getenv("GOOGLE_OWNER_EMAIL", "").strip().lower() or None

    if not client_id or not client_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Owner Google authentication is unavailable: OAuth client is not configured",
        )
    if not owner_sub and not raw_email:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Owner Google authentication is unavailable: owner allowlist is not configured",
        )

    issuer = os.getenv("GOOGLE_OIDC_ISSUER", GOOGLE_DEFAULT_ISSUER).strip() or GOOGLE_DEFAULT_ISSUER
    auth_endpoint = os.getenv("GOOGLE_OIDC_AUTH_ENDPOINT", GOOGLE_DEFAULT_AUTH_ENDPOINT).strip() or GOOGLE_DEFAULT_AUTH_ENDPOINT
    token_endpoint = os.getenv("GOOGLE_OIDC_TOKEN_ENDPOINT", GOOGLE_DEFAULT_TOKEN_ENDPOINT).strip() or GOOGLE_DEFAULT_TOKEN_ENDPOINT
    jwks_uri = os.getenv("GOOGLE_OIDC_JWKS_URI", GOOGLE_DEFAULT_JWKS_URI).strip() or GOOGLE_DEFAULT_JWKS_URI

    try:
        skew = int(os.getenv("GOOGLE_OIDC_CLOCK_SKEW_SECONDS", str(DEFAULT_CLOCK_SKEW_SECONDS)))
    except ValueError:
        skew = DEFAULT_CLOCK_SKEW_SECONDS
    skew = max(0, min(skew, 120))

    return GoogleOidcConfig(
        client_id=client_id,
        client_secret=client_secret,
        owner_sub=owner_sub,
        owner_email=raw_email,
        public_origin=cookie_policy.public_origin,
        redirect_uri=f"{cookie_policy.public_origin}/auth/google/callback",
        issuer=issuer,
        accepted_issuers=(issuer,),
        auth_endpoint=auth_endpoint,
        token_endpoint=token_endpoint,
        jwks_uri=jwks_uri,
        clock_skew_seconds=skew,
        cookie_policy=cookie_policy,
    )


def get_csrf_hmac_key() -> bytes:
    """Derive server-side HMAC key for deterministic CSRF verification (never hardcoded)."""
    seed = (
        os.getenv("OWNER_AUTH_CSRF_SECRET", "").strip()
        or os.getenv("VAULT_ENCRYPTION_KEY", "").strip()
        or os.getenv("WEBULL_APP_SECRET", "").strip()
        or os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    )
    if not seed:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Owner session signing key is unavailable",
        )
    return hashlib.sha256(f"webool-owner-csrf-v1:{seed}".encode("utf-8")).digest()


def _get_pkce_fernet() -> Fernet:
    seed = (
        os.getenv("OWNER_AUTH_CSRF_SECRET", "").strip()
        or os.getenv("VAULT_ENCRYPTION_KEY", "").strip()
        or os.getenv("WEBULL_APP_SECRET", "").strip()
        or os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    )
    if not seed:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Owner OIDC encryption key is unavailable",
        )
    digest = hashlib.sha256(f"webool-owner-pkce-v1:{seed}".encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_code_verifier(code_verifier: str) -> str:
    return _get_pkce_fernet().encrypt(code_verifier.encode("utf-8")).decode("utf-8")


def decrypt_code_verifier(encrypted: str) -> str:
    if not encrypted:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing or already consumed OIDC PKCE verifier")
    try:
        return _get_pkce_fernet().decrypt(encrypted.encode("utf-8")).decode("utf-8")
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Corrupted or invalid OIDC PKCE verifier") from None


def sha256_hex(value: str) -> str:
    return hashlib.sha256((value or "").encode("utf-8")).hexdigest()


def derive_session_csrf_token(session_id: str, token_hash: str) -> str:
    """Derive deterministic per-session CSRF token without writing to DB on read."""
    key = get_csrf_hmac_key()
    msg = f"csrf:{session_id}:{token_hash}".encode("utf-8")
    return "oc_" + hmac.new(key, msg, hashlib.sha256).hexdigest()


def generate_pkce_pair() -> Tuple[str, str]:
    """Generate RFC 7636 PKCE verifier and S256 challenge."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def compute_pkce_s256_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256((code_verifier or "").encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


_SAFE_DASHBOARD_PATH_RE = re.compile(r"^/dashboard(?:/[a-zA-Z0-9._-]*)*/?$")
_SAFE_QUERY_RE = re.compile(r"^[a-zA-Z0-9_=&%.-]{0,200}$")


def validate_return_to(raw_next: Optional[str], *, strict: bool = True) -> str:
    """Allowlist strictly safe relative `/dashboard/...` paths; reject open redirects."""
    if raw_next is None or not str(raw_next).strip():
        return OWNER_RETURN_TO_DEFAULT

    candidate = str(raw_next).strip()
    lowered = candidate.lower()
    if (
        len(candidate) > 255
        or any(ord(c) < 32 or ord(c) == 127 for c in candidate)
        or any(c.isspace() for c in candidate)
        or any(bad in candidate for bad in ("\\", "@", "#", "<", ">", "'", '"', "`"))
        or "%2f" in lowered
        or "%5c" in lowered
        or "%00" in lowered
        or "%3c" in lowered
        or "%3e" in lowered
        or "%22" in lowered
        or "%27" in lowered
        or candidate.startswith("//")
    ):
        if strict:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid return path")
        return OWNER_RETURN_TO_DEFAULT

    parsed = urlparse(candidate)
    if parsed.scheme or parsed.netloc or parsed.params or parsed.fragment:
        if strict:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="External return path is forbidden")
        return OWNER_RETURN_TO_DEFAULT

    raw_path = unquote(parsed.path or "")
    if "\\" in raw_path or "//" in raw_path or ".." in raw_path.split("/"):
        if strict:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid relative return path")
        return OWNER_RETURN_TO_DEFAULT

    normalized_path = posixpath.normpath(raw_path)
    if raw_path.endswith("/") and normalized_path != "/":
        normalized_path += "/"

    if not _SAFE_DASHBOARD_PATH_RE.fullmatch(normalized_path):
        if strict:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Return path outside allowlisted dashboard routes")
        return OWNER_RETURN_TO_DEFAULT

    if normalized_path == "/dashboard":
        normalized_path = "/dashboard/"

    if parsed.query and not _SAFE_QUERY_RE.fullmatch(parsed.query):
        if strict:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid query string in return path")
        return OWNER_RETURN_TO_DEFAULT

    return f"{normalized_path}?{parsed.query}" if parsed.query else normalized_path


def resolve_client_ip(request: Optional[Request]) -> str:
    """Resolve client IP without trusting spoofable X-Forwarded-For unless proxy is explicitly trusted."""
    if request is None or getattr(request, "client", None) is None:
        return "global"
    peer_host = str(getattr(request.client, "host", "") or "").strip()
    if not peer_host:
        return "global"

    trusted_raw = os.getenv("OWNER_AUTH_TRUSTED_PROXY", "").strip()
    if not trusted_raw or trusted_raw.lower() in ("false", "0", "no"):
        return peer_host

    is_trusted_peer = False
    if trusted_raw.lower() in ("true", "1", "yes"):
        try:
            ip_obj = ipaddress.ip_address(peer_host)
            is_trusted_peer = ip_obj.is_loopback or ip_obj.is_private
        except ValueError:
            is_trusted_peer = False
    else:
        allowed_proxies = {item.strip() for item in trusted_raw.split(",") if item.strip()}
        is_trusted_peer = peer_host in allowed_proxies

    if not is_trusted_peer:
        return peer_host

    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if not xff:
        return peer_host
    first_hop = xff.split(",")[0].strip()
    try:
        ipaddress.ip_address(first_hop)
        return first_hop
    except ValueError:
        return peer_host


def verify_same_origin(request: Request, policy: Optional[OwnerCookiePolicy] = None) -> None:
    """Require an exact `Origin` match against `OWNER_AUTH_PUBLIC_ORIGIN` for cookie mutations."""
    active_policy = policy or resolve_owner_cookie_policy()
    raw_origin = (request.headers.get("origin") or "").strip()
    if not raw_origin or raw_origin.lower() == "null":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Missing or null Origin header for cookie-authenticated mutation",
        )
    try:
        normalized = _normalize_origin(raw_origin)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Malformed Origin header",
        ) from None
    if not hmac.compare_digest(normalized, active_policy.public_origin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Origin mismatch for cookie-authenticated mutation",
        )


def build_google_authorization_url(
    config: GoogleOidcConfig,
    *,
    state: str,
    nonce: str,
    code_challenge: str,
    prompt_select_account: bool = False,
) -> str:
    params = {
        "client_id": config.client_id,
        "redirect_uri": config.redirect_uri,
        "response_type": "code",
        "scope": GOOGLE_REQUIRED_SCOPE,
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    if prompt_select_account:
        params["prompt"] = "select_account"
    return f"{config.auth_endpoint}?{urlencode(params)}"


def default_token_fetcher(token_endpoint: str, form_data: Dict[str, str], timeout: float = 10.0) -> Dict[str, Any]:
    encoded = urlencode(form_data).encode("utf-8")
    req = urllib.request.Request(
        token_endpoint,
        data=encoded,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("Token response was not a JSON object")
            return parsed
    except urllib.error.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"OIDC token exchange rejected (HTTP {exc.code})",
        ) from None
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="OIDC token endpoint unreachable",
        ) from None


def default_jwks_fetcher(jwks_uri: str, timeout: float = 10.0) -> Dict[str, Any]:
    req = urllib.request.Request(jwks_uri, method="GET", headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict) or not isinstance(parsed.get("keys"), list):
                raise ValueError("JWKS response missing keys array")
            return parsed
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="OIDC JWKS endpoint unreachable",
        ) from None


def exchange_authorization_code(
    config: GoogleOidcConfig,
    *,
    code: str,
    code_verifier: str,
    token_fetcher: Optional[TokenFetcher] = None,
) -> Dict[str, Any]:
    fetcher = token_fetcher or default_token_fetcher
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": config.redirect_uri,
        "client_id": config.client_id,
        "client_secret": config.client_secret,
        "code_verifier": code_verifier,
    }
    payload = fetcher(config.token_endpoint, form, 10.0)
    if not isinstance(payload, dict) or not isinstance(payload.get("id_token"), str) or not payload["id_token"].strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="OIDC token response did not include a valid id_token",
        )
    return payload


def _select_jwk_key(jwks: Dict[str, Any], kid: Optional[str]) -> Tuple[Any, str]:
    keys = jwks.get("keys") if isinstance(jwks, dict) else None
    if not isinstance(keys, list) or not keys:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OIDC JWKS contains no signing keys")
    matched: Optional[Dict[str, Any]] = None
    for entry in keys:
        if not isinstance(entry, dict):
            continue
        if kid is not None and entry.get("kid") == kid:
            matched = entry
            break
    if matched is None and kid is None and len(keys) == 1 and isinstance(keys[0], dict):
        matched = keys[0]
    if matched is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OIDC signing key not found for token kid")
    try:
        jwk_obj = jwt.PyJWK.from_dict(matched)
    except Exception:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OIDC signing JWK invalid") from None
    expected_alg = str(matched.get("alg") or "").upper()
    return jwk_obj.key, expected_alg


def verify_google_id_token(
    id_token: str,
    config: GoogleOidcConfig,
    *,
    expected_nonce: Optional[str] = None,
    expected_nonce_hash: Optional[str] = None,
    jwks_fetcher: Optional[JwksFetcher] = None,
    now_fn: Optional[Callable[[], datetime]] = None,
) -> VerifiedGoogleIdentity:
    """Verify OIDC ID token signature and claims using PyJWT."""
    if not expected_nonce and not expected_nonce_hash:
        raise ValueError("expected_nonce or expected_nonce_hash is required")
    if not id_token or not isinstance(id_token, str):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing OIDC id_token")

    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Malformed OIDC id_token header") from None

    alg = str(header.get("alg") or "")
    if alg not in ALLOWED_OIDC_ALGORITHMS:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unsupported or disallowed OIDC signing algorithm",
        )
    kid = header.get("kid")
    fetcher = jwks_fetcher or default_jwks_fetcher
    jwks = fetcher(config.jwks_uri, 10.0)
    public_key, jwk_alg = _select_jwk_key(jwks, str(kid) if kid is not None else None)
    if jwk_alg and jwk_alg != alg:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OIDC JWK algorithm mismatch")

    try:
        claims = jwt.decode(
            id_token,
            key=public_key,
            algorithms=[alg],
            audience=config.client_id,
            issuer=list(config.accepted_issuers),
            leeway=config.clock_skew_seconds,
            options={
                "require": ["exp", "iat", "iss", "aud", "sub"],
                "verify_signature": True,
                "verify_exp": True,
                "verify_iat": True,
                "verify_iss": True,
                "verify_aud": True,
            },
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OIDC id_token expired") from None
    except jwt.ImmatureSignatureError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OIDC id_token not yet valid") from None
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=f"Invalid OIDC id_token: {exc}") from None

    now_epoch = int((now_fn() if now_fn else datetime.now(timezone.utc)).timestamp())
    try:
        iat_val = int(claims.get("iat"))
        exp_val = int(claims.get("exp"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid iat/exp claim format") from None
    if exp_val + config.clock_skew_seconds <= now_epoch:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OIDC id_token expired")
    if iat_val - config.clock_skew_seconds > now_epoch:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OIDC id_token iat is in the future")

    token_nonce = claims.get("nonce")
    if not isinstance(token_nonce, str) or not token_nonce:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OIDC nonce missing")
    nonce_ok = True
    if expected_nonce:
        nonce_ok = hmac.compare_digest(token_nonce, expected_nonce)
    if nonce_ok and expected_nonce_hash:
        nonce_ok = hmac.compare_digest(sha256_hex(token_nonce), expected_nonce_hash)
    if not nonce_ok:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OIDC nonce mismatch")

    aud_claim = claims.get("aud")
    azp_claim = claims.get("azp")
    if isinstance(aud_claim, list) and len(aud_claim) > 1 and not azp_claim:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OIDC multi-audience token missing azp")
    if azp_claim is not None and (not isinstance(azp_claim, str) or not hmac.compare_digest(azp_claim, config.client_id)):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OIDC authorized party (azp) mismatch")

    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject.strip() or len(subject.strip()) > 255:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OIDC token missing valid sub")

    email_verified = claims.get("email_verified")
    if email_verified is not True:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Google account email is not verified")

    email = claims.get("email")
    if not isinstance(email, str) or "@" not in email or not email.strip():
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OIDC token missing verified email")

    name = claims.get("name")
    clean_name = name.strip()[:160] if isinstance(name, str) and name.strip() else None

    return VerifiedGoogleIdentity(
        issuer=str(claims["iss"]).strip(),
        subject=subject.strip(),
        email=email.strip().lower(),
        email_verified=True,
        display_name=clean_name,
    )
