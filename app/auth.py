import os
import time
import hmac
import hashlib
import secrets
from threading import RLock
from enum import Enum
from datetime import datetime, timezone
from typing import Optional, Dict, List, Tuple
from fastapi import Header, HTTPException, Query, Request, status
from cryptography.fernet import Fernet
from dotenv import load_dotenv
from sqlalchemy.exc import IntegrityError

from app.database import SessionLocal, ApiTokenVault
from app.dashboard_workspace import load_shared_environment

_ENV_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
if load_shared_environment():
    load_dotenv(_ENV_PATH, override=False)

# -------------------------------------------------------------
# 1. Cryptographic Primitives: PBKDF2-HMAC-SHA256 + Fernet AES
# -------------------------------------------------------------
PBKDF2_ITERATIONS = 600_000

def _get_fernet() -> Fernet:
    key = os.getenv("VAULT_ENCRYPTION_KEY", "").strip()
    if not key:
        # Deterministic fallback derived from app_secret if VAULT_ENCRYPTION_KEY not set
        import base64
        seed_value = os.getenv("WEBULL_APP_SECRET", "").strip()
        if not seed_value:
            raise RuntimeError("VAULT_ENCRYPTION_KEY or legacy WEBULL_APP_SECRET is required")
        seed = seed_value.encode("utf-8")
        derived = hashlib.sha256(seed).digest()
        key = base64.urlsafe_b64encode(derived).decode("utf-8")
    return Fernet(key.encode("utf-8"))

def hash_secret(secret: str) -> str:
    """แฮชรหัสผ่าน/โทเคนด้วย PBKDF2-HMAC-SHA256 (600,000 รอบ) พร้อม Random Salt 16 ไบต์"""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"

def verify_secret_hash(secret: str, stored_hash: str) -> bool:
    """ตรวจสอบรหัสผ่านกับค่า Hash แบบ Constant-Time ป้องกัน Timing Attack"""
    if not secret or not stored_hash:
        return False
    try:
        parts = stored_hash.split("$")
        if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
            return False
        iterations = int(parts[1])
        salt = bytes.fromhex(parts[2])
        expected_dk = bytes.fromhex(parts[3])
        candidate_dk = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(candidate_dk, expected_dk)
    except Exception:
        return False

def encrypt_vault_value(plaintext: str) -> str:
    """เข้ารหัสข้อมูลด้วย Fernet (AES-128-CBC + HMAC-SHA256) ก่อนบันทึกลงฐานข้อมูล"""
    if not plaintext:
        return ""
    f = _get_fernet()
    return f.encrypt(plaintext.encode("utf-8")).decode("utf-8")

def decrypt_vault_value(ciphertext: str) -> str:
    """ถอดรหัสข้อมูลจากฐานข้อมูลด้วย Fernet"""
    if not ciphertext:
        return ""
    try:
        f = _get_fernet()
        return f.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except Exception:
        return ""

def mask_secret(secret: str) -> str:
    """ซ่อนค่าโทเคน แสดงเฉพาะ 4 ตัวแรกและ 4 ตัวท้าย"""
    if not secret or len(secret) <= 8:
        return "********"
    return f"{secret[:4]}...{secret[-4:]}"

# -------------------------------------------------------------
# 2. Encrypted Database Key Vault & In-Memory Cache
# -------------------------------------------------------------
class Role(str, Enum):
    HUMAN = "HUMAN"
    MUSE = "MUSE"
    MUSE_READ = "MUSE_READ"

SERVICE_HUMAN = "AUTH_HUMAN_MASTER"
SERVICE_MUSE = "AUTH_MUSE_TRADER"
SERVICE_MUSE_READ = "AUTH_MUSE_READER"

_VAULT_HASH_CACHE: Dict[str, str] = {}
_VAULT_INITIALIZED = False
_VAULT_LOCK = RLock()

# Brute-Force Protection (Rate Limiter)
_FAILED_ATTEMPTS: Dict[str, List[float]] = {}
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_WINDOW_SEC = 60

def reset_auth_rate_limits() -> None:
    """Clear in-memory failed-attempt buckets (for isolated test fixtures)."""
    _FAILED_ATTEMPTS.clear()

def _extract_client_ip(request: Optional[Request]) -> str:
    if request is not None and getattr(request, "client", None) is not None:
        host = getattr(request.client, "host", None)
        if host:
            return str(host)
    return "global"

def _check_rate_limit(client_ip: str = "global"):
    if not client_ip or client_ip == "global":
        return
    now = time.time()
    attempts = _FAILED_ATTEMPTS.get(client_ip, [])
    attempts = [t for t in attempts if now - t < LOCKOUT_WINDOW_SEC]
    _FAILED_ATTEMPTS[client_ip] = attempts
    if len(attempts) >= MAX_FAILED_ATTEMPTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Please wait 60 seconds before trying again."
        )

def _record_failed_attempt(client_ip: str = "global"):
    if not client_ip or client_ip == "global":
        return
    now = time.time()
    attempts = _FAILED_ATTEMPTS.get(client_ip, [])
    attempts = [t for t in attempts if now - t < LOCKOUT_WINDOW_SEC]
    attempts.append(now)
    _FAILED_ATTEMPTS[client_ip] = attempts

def _clear_failed_attempts(client_ip: str = "global"):
    if client_ip and client_ip != "global":
        _FAILED_ATTEMPTS.pop(client_ip, None)

def ensure_auth_vault_initialized():
    """Return committed credential hashes, refreshed from the shared vault.

    The process cache is only a mirror, never an authorization authority. Cold
    workers may race to insert the same defaults; the losing transaction retries
    and reads the winner, without publishing any uncommitted hashes.
    """
    global _VAULT_INITIALIZED
    with _VAULT_LOCK:
        services = (SERVICE_HUMAN, SERVICE_MUSE, SERVICE_MUSE_READ)
        for attempt in range(3):
            db = None
            try:
                db = SessionLocal()
                rows = db.query(ApiTokenVault).filter(ApiTokenVault.service_name.in_(services)).all()
                hashes = {row.service_name: row.access_token for row in rows}
                if len(hashes) != len(services) or any(
                    not value or not value.startswith("pbkdf2_sha256$") for value in hashes.values()
                ):
                    defaults = [
                        (SERVICE_HUMAN, os.getenv("HUMAN_MASTER_SECRET", ""), False),
                        (SERVICE_MUSE, os.getenv("MUSE_API_TOKEN", ""), True),
                        (SERVICE_MUSE_READ, os.getenv("MUSE_ALERT_READ_TOKEN", ""), True),
                    ]
                    hashes = {}
                    for svc_name, initial_secret, encrypted in defaults:
                        rec = db.query(ApiTokenVault).filter(
                            ApiTokenVault.service_name == svc_name
                        ).populate_existing().with_for_update().first()
                        if rec is None:
                            if not initial_secret:
                                raise RuntimeError("Missing configured credential")
                            rec = ApiTokenVault(
                                service_name=svc_name, access_token=hash_secret(initial_secret),
                                refresh_token=encrypt_vault_value(initial_secret) if encrypted else None,
                                updated_at=datetime.now(timezone.utc),
                            )
                            db.add(rec)
                        elif not rec.access_token.startswith("pbkdf2_sha256$"):
                            plain = rec.access_token
                            rec.access_token = hash_secret(plain)
                            if encrypted:
                                rec.refresh_token = encrypt_vault_value(plain)
                            rec.updated_at = datetime.now(timezone.utc)
                        hashes[svc_name] = rec.access_token
                    db.commit()
                # Publish one complete, committed snapshot, including on warm workers.
                _VAULT_HASH_CACHE.update(hashes)
                if not _VAULT_INITIALIZED:
                    _FAILED_ATTEMPTS.clear()
                _VAULT_INITIALIZED = True
                return hashes
            except IntegrityError:
                if db is not None:
                    db.rollback()
                if attempt < 2:
                    continue
            except Exception:
                if db is not None:
                    db.rollback()
            finally:
                if db is not None:
                    db.close()
            _VAULT_HASH_CACHE.clear()
            _VAULT_INITIALIZED = False
            raise RuntimeError("Authentication vault unavailable or misconfigured") from None

def _update_env_file_var(key_name: str, new_val: str):
    """อัปเดตค่าในไฟล์ .env เพื่อให้สคริปต์ภายนอก (เช่น muse_hook.py) ใช้งานต่อได้"""
    if os.getenv("APP_ENV", "development").lower() == "test":
        os.environ[key_name] = new_val
        return
    env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    if not os.path.exists(env_path):
        return
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        found = False
        new_lines = []
        for line in lines:
            if line.strip().startswith(f"{key_name}="):
                new_lines.append(f"{key_name}={new_val}\n")
                found = True
            else:
                new_lines.append(line)
        if not found:
            new_lines.append(f"{key_name}={new_val}\n")
        with open(env_path, "w", encoding="utf-8") as f:
            f.writelines(new_lines)
        os.environ[key_name] = new_val
    except Exception as e:
        print(f"! Warning updating .env: {e}")

def update_vault_credential(service_name: str, new_secret: str) -> dict:
    """
    เปลี่ยนรหัสผ่านหรือโทเคนใหม่:
    - แฮชด้วย PBKDF2-HMAC-SHA256 (600,000 รอบ + Salt ใหม่)
    - เข้ารหัสด้วย Fernet AES ลงตาราง api_token_vault
    - อัปเดต Memory Cache ทันทีโดยไม่ต้องรีสตาร์ตเซิร์ฟเวอร์
    """
    ensure_auth_vault_initialized()
    clean_secret = new_secret.strip()
    if len(clean_secret) < 8:
        raise ValueError("รหัสผ่านหรือโทเคนต้องมีความยาวอย่างน้อย 8 ตัวอักษร")

    hashed = hash_secret(clean_secret)
    store_enc = service_name in (SERVICE_MUSE, SERVICE_MUSE_READ)
    enc_copy = encrypt_vault_value(clean_secret) if store_enc else None

    db = SessionLocal()
    try:
        rec = db.query(ApiTokenVault).filter(ApiTokenVault.service_name == service_name).first()
        if not rec:
            rec = ApiTokenVault(
                service_name=service_name,
                access_token=hashed,
                refresh_token=enc_copy,
                updated_at=datetime.now(timezone.utc)
            )
            db.add(rec)
        else:
            rec.access_token = hashed
            rec.refresh_token = enc_copy
            rec.updated_at = datetime.now(timezone.utc)
        db.commit()
        _VAULT_HASH_CACHE[service_name] = hashed

        # Sync env for external CLI tools if applicable
        if service_name == SERVICE_HUMAN:
            _update_env_file_var("HUMAN_MASTER_SECRET", clean_secret)
            from app.services.owner_auth import revoke_all_owner_action_grants
            revoke_all_owner_action_grants(db, reason="human_master_secret_rotated")
        elif service_name == SERVICE_MUSE:
            _update_env_file_var("MUSE_API_TOKEN", clean_secret)
        elif service_name == SERVICE_MUSE_READ:
            _update_env_file_var("MUSE_ALERT_READ_TOKEN", clean_secret)

        return {
            "service_name": service_name,
            "hash_algorithm": "PBKDF2-HMAC-SHA256 (600,000 iterations)",
            "encryption": "Fernet AES-128-CBC + HMAC-SHA256" if store_enc else "One-Way Zero-Knowledge Salted Hash",
            "masked_preview": mask_secret(clean_secret),
            "updated_at": datetime.now(timezone.utc).isoformat()
        }
    finally:
        db.close()

def get_vault_security_summary() -> dict:
    """คืนค่าสถานะความปลอดภัยของ Key Vault โดยไม่เปิดเผยรหัสผ่านจริง"""
    ensure_auth_vault_initialized()
    db = SessionLocal()
    try:
        rows = db.query(ApiTokenVault).filter(
            ApiTokenVault.service_name.in_([SERVICE_HUMAN, SERVICE_MUSE, SERVICE_MUSE_READ])
        ).all()
        info = {}
        for r in rows:
            dec = decrypt_vault_value(r.refresh_token) if r.refresh_token else ""
            info[r.service_name] = {
                "is_hashed": r.access_token.startswith("pbkdf2_sha256$"),
                "hash_prefix": r.access_token[:28] + "...",
                "is_encrypted_vault": bool(r.refresh_token),
                "masked_token": mask_secret(dec) if dec else "[One-Way Hashed (Zero-Knowledge)]",
                "updated_at": r.updated_at.isoformat() if r.updated_at else None
            }
        # ตรวจสอบว่ายังใช้รหัสผ่านพื้นฐานอยู่หรือไม่
        return {
            "vault_status": "ENCRYPTED_ACTIVE",
            "using_default_master_key": None,
            "credentials": info
        }
    finally:
        db.close()

# -------------------------------------------------------------
# 3. FastAPI Dependencies & Role Verification
# -------------------------------------------------------------
def extract_token(
    authorization=None,
    x_admin_token=None,
    x_muse_token=None,
    token=None
) -> Optional[str]:
    """ดึง Token จาก Header Authorization (Bearer), X-Muse-Token หรือ X-Admin-Token เท่านั้น (ปิดการรับทาง Query string)"""
    if isinstance(authorization, str) and authorization.strip():
        parts = authorization.strip().split()
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1].strip()
        return authorization.strip()
    if isinstance(x_muse_token, str) and x_muse_token.strip():
        return x_muse_token.strip()
    if isinstance(x_admin_token, str) and x_admin_token.strip():
        return x_admin_token.strip()
    return None

def authenticate_credential(token_str: str, client_ip: str = "global"):
    """Return the role AND the exact committed hash that authenticated this input."""
    if not token_str or not token_str.strip():
        return None, None
    _check_rate_limit(client_ip)
    hashes = ensure_auth_vault_initialized()
    clean_token = token_str.strip()
    for service, role in ((SERVICE_HUMAN, Role.HUMAN), (SERVICE_MUSE, Role.MUSE), (SERVICE_MUSE_READ, Role.MUSE_READ)):
        if verify_secret_hash(clean_token, hashes[service]):
            _clear_failed_attempts(client_ip)
            return role, hashes[service]
    _record_failed_attempt(client_ip)
    return None, None


def get_auth_role(token_str: str, client_ip: str = "global") -> Optional[Role]:
    return authenticate_credential(token_str, client_ip)[0]

def get_request_role(token_str, request=None):
    from app.services.dashboard_sessions import PREFIX, authenticate_session
    if token_str and token_str.startswith(PREFIX):
        require_action = request is None or request.method not in ("GET", "HEAD", "OPTIONS")
        return authenticate_session(token_str, require_action=require_action)[0]
    return get_auth_role(token_str, client_ip=_extract_client_ip(request)) if token_str else None


def _reject_query_token(request: Optional[Request], token: Optional[str]) -> None:
    query_tok = token if isinstance(token, str) and token.strip() else None
    if query_tok is None and request is not None:
        qp = getattr(request, "query_params", None)
        if qp is not None:
            raw_qp = qp.get("token")
            if isinstance(raw_qp, str) and raw_qp.strip():
                query_tok = raw_qp.strip()
    if query_tok is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Query parameter '?token=' authentication is retired; pass credentials via headers or session cookie",
        )


def _extract_explicit_beta_token(request: Optional[Request]) -> Tuple[Optional[str], Optional[str]]:
    if request is None:
        return None, None
    from app.services.beta_auth import BETA_AGENT_PREFIX, BETA_SESSION_PREFIX, _extract_bearer_value

    x_beta = request.headers.get("x-beta-token")
    if x_beta and x_beta.strip():
        return x_beta.strip(), "header"

    auth_bearer = _extract_bearer_value(request.headers.get("authorization"))
    if auth_bearer and (auth_bearer.startswith(BETA_SESSION_PREFIX) or auth_bearer.startswith(BETA_AGENT_PREFIX)):
        return auth_bearer, "header"

    for hdr in ("x-muse-token", "x-admin-token"):
        val = request.headers.get(hdr)
        if val and (val.strip().startswith(BETA_SESSION_PREFIX) or val.strip().startswith(BETA_AGENT_PREFIX)):
            return val.strip(), "header"
    return None, None


def _extract_beta_cookie_token(request: Optional[Request]) -> Tuple[Optional[str], Optional[str]]:
    if request is None:
        return None, None
    from app.services.beta_auth import BETA_SESSION_COOKIE

    cookies = getattr(request, "cookies", None) or {}
    cookie_val = cookies.get(BETA_SESSION_COOKIE)
    if cookie_val and cookie_val.strip():
        return cookie_val.strip(), "cookie"
    return None, None


def _owner_cookie_present(request: Optional[Request]) -> bool:
    if request is None:
        return False
    from app.services.owner_auth import extract_owner_session_cookie_value

    raw_tok, _, rejected = extract_owner_session_cookie_value(request)
    return bool(rejected or (raw_tok is not None))


def _authenticate_beta_request(
    request: Request,
    beta_tok: str,
    beta_src: str,
    *,
    policy: str,
) -> Role:
    from app.services.beta_auth import (
        SCOPE_AGENT_READ,
        SCOPE_BETA_USER,
        SCOPE_JOURNAL_WRITE,
        SCOPE_PAPER_EXECUTE,
        authenticate_beta_credential,
    )
    from app.services.beta_ownership import static_pool_guard

    db = SessionLocal()
    with static_pool_guard(db):
        try:
            principal = authenticate_beta_credential(db, beta_tok, source=beta_src or "header", request=request)
        finally:
            db.close()

    if policy == "human":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Beta credentials cannot access Master Human or live brokerage routes",
        )
    if policy == "muse_write":
        if not (
            principal.has_scope(SCOPE_BETA_USER)
            or principal.has_scope(SCOPE_PAPER_EXECUTE)
            or principal.has_scope(SCOPE_JOURNAL_WRITE)
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Beta credential lacks write execution scope",
            )
    elif policy == "muse_read":
        if not (principal.has_scope(SCOPE_AGENT_READ) or principal.has_scope(SCOPE_BETA_USER)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Beta credential lacks required 'agent_read' scope",
            )
    request.state.auth_principal = principal
    return principal.role


def _authenticate_owner_google_for_dependency(request: Request, *, require_action: bool) -> Role:
    from app.services.beta_auth import AuthPrincipal, SCOPE_AGENT_READ, SCOPE_JOURNAL_WRITE, SCOPE_PAPER_EXECUTE
    from app.services.beta_ownership import static_pool_guard
    from app.services.owner_auth import (
        authenticate_owner_action_from_request,
        authenticate_owner_session_required,
    )

    is_mutation = request.method.upper() not in ("GET", "HEAD", "OPTIONS")
    must_enforce_action = require_action or is_mutation
    db = SessionLocal()
    with static_pool_guard(db):
        try:
            if must_enforce_action:
                ctx = authenticate_owner_action_from_request(db, request)
                principal = AuthPrincipal(
                    principal_type="owner_google_action",
                    role=Role.HUMAN,
                    user_id=ctx.user.user_id,
                    username=ctx.user.primary_email_redacted,
                    session_id=ctx.session.session_id,
                    scopes=frozenset({
                        "owner_google_read",
                        "owner_google_action",
                        SCOPE_AGENT_READ,
                        SCOPE_JOURNAL_WRITE,
                        SCOPE_PAPER_EXECUTE,
                    }),
                    auth_mechanism="owner_google_action",
                )
            else:
                ctx = authenticate_owner_session_required(db, request, require_csrf_and_origin=False)
                principal = AuthPrincipal(
                    principal_type="owner_google_read",
                    role=Role.MUSE_READ,
                    user_id=ctx.user.user_id,
                    username=ctx.user.primary_email_redacted,
                    session_id=ctx.session.session_id,
                    scopes=frozenset({"owner_google_read", SCOPE_AGENT_READ}),
                    auth_mechanism="owner_google_cookie",
                )
        finally:
            db.close()

    request.state.auth_principal = principal
    return principal.role


_BETA_SERVICE_ADMIN_PREFIXES = ("/api/beta/admin/", "/api/beta/cohort/")


def _is_beta_service_admin_request(request: Optional[Request]) -> bool:
    """Allow legacy Role.HUMAN machine headers strictly on isolated Beta governance routes."""
    if request is None:
        return False
    scope = getattr(request, "scope", None)
    if not isinstance(scope, dict):
        return False
    url_path = (getattr(getattr(request, "url", None), "path", None) or "").strip()
    raw_bytes = scope.get("raw_path") or b""
    raw_path = raw_bytes.decode("latin-1").split("?", 1)[0] if raw_bytes else url_path
    lowered_raw = raw_path.lower()
    if any(tok in lowered_raw for tok in ("\\", "\x00", "%2f", "%5c", "%2e", "%25", "%00", "..")):
        return False
    route = scope.get("route")
    route_path = (getattr(route, "path", None) or "").strip()
    return (
        url_path.startswith(_BETA_SERVICE_ADMIN_PREFIXES)
        and raw_path.startswith(_BETA_SERVICE_ADMIN_PREFIXES)
        and route_path.startswith(_BETA_SERVICE_ADMIN_PREFIXES)
    )


def _resolve_request_authorization(
    *,
    request: Optional[Request],
    authorization: Optional[str],
    x_admin_token: Optional[str],
    x_muse_token: Optional[str],
    token: Optional[str],
    policy: str,
    allow_owner_read: bool,
    require_owner_action: bool,
) -> Role:
    from app.services.beta_auth import BETA_AGENT_PREFIX, BETA_SESSION_PREFIX, role_to_legacy_principal

    _reject_query_token(request, token)
    if getattr(getattr(request, "state", None), "playground_api", False):
        return _authenticate_owner_google_for_dependency(request, require_action=not allow_owner_read)
    is_beta_service_admin = _is_beta_service_admin_request(request)
    allow_raw_human_header = (
        policy == "human"
        and not allow_owner_read
        and require_owner_action
        and is_beta_service_admin
    )

    if request is not None:
        beta_tok, beta_src = _extract_explicit_beta_token(request)
        if beta_tok is not None:
            return _authenticate_beta_request(request, beta_tok, beta_src or "header", policy=policy)

    auth_hdr = authorization if authorization is not None else (request.headers.get("authorization") if request is not None else None)
    admin_hdr = x_admin_token if x_admin_token is not None else (request.headers.get("x-admin-token") if request is not None else None)
    muse_hdr = x_muse_token if x_muse_token is not None else (request.headers.get("x-muse-token") if request is not None else None)
    extracted = extract_token(auth_hdr, admin_hdr, muse_hdr)

    if extracted:
        if extracted.startswith(("ows_", "oag_")):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: Owner tokens cannot be submitted via standalone machine auth headers",
            )
        if extracted.startswith(BETA_SESSION_PREFIX) or extracted.startswith(BETA_AGENT_PREFIX):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: Beta credentials must be passed via headers or session cookie, not URL query parameters",
            )
        role = get_request_role(extracted, request)
        if role == Role.HUMAN and not allow_raw_human_header:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: Master Human credentials cannot be used via standalone headers on owner or Muse routes; sign in via /login and unlock actions via /auth/action-unlock",
            )
        if policy == "human":
            if role != Role.HUMAN:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Unauthorized: Master Human credentials required",
                )
        elif policy == "muse_write":
            if role not in (Role.MUSE,):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Forbidden: Invalid Muse trading token",
                )
        else:
            if role not in (Role.MUSE, Role.MUSE_READ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Forbidden: Invalid token for alert reader",
                )
        if request is not None:
            request.state.auth_principal = role_to_legacy_principal(role)
        return role

    if request is not None and _owner_cookie_present(request):
        if allow_owner_read:
            return _authenticate_owner_google_for_dependency(request, require_action=False)
        if require_owner_action:
            resolved_role = _authenticate_owner_google_for_dependency(request, require_action=True)
            if is_beta_service_admin:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Forbidden: Owner Google session cannot access isolated beta service admin routes",
                )
            return resolved_role
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Owner Google session is not permitted on this endpoint without Master Action confirmation",
        )

    if request is not None:
        beta_cookie_tok, beta_cookie_src = _extract_beta_cookie_token(request)
        if beta_cookie_tok is not None:
            return _authenticate_beta_request(request, beta_cookie_tok, beta_cookie_src or "cookie", policy=policy)

    if policy == "human":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Master Human credentials required",
        )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Unauthorized: Missing authentication token",
    )


def verify_human_auth(
    request: Request = None,
    authorization: Optional[str] = Header(None),
    x_admin_token: Optional[str] = Header(None),
    x_muse_token: Optional[str] = Header(None),
    token: Optional[str] = Query(None)
) -> Role:
    """ตรวจสอบสิทธิ์ระดับ Master Admin: Owner Session + Master Action Grant (ยกเว้น Beta Service Admin/Cohort ใช้ HUMAN Service Header)"""
    return _resolve_request_authorization(
        request=request,
        authorization=authorization,
        x_admin_token=x_admin_token,
        x_muse_token=x_muse_token,
        token=token,
        policy="human",
        allow_owner_read=False,
        require_owner_action=True,
    )


def verify_owner_read_or_human_auth(
    request: Request = None,
    authorization: Optional[str] = Header(None),
    x_admin_token: Optional[str] = Header(None),
    x_muse_token: Optional[str] = Header(None),
    token: Optional[str] = Query(None)
) -> Role:
    """อนุญาต Owner Google Read Session (เฉพาะ GET) หรือ Owner Session + Master Action Grant บนเส้นทางข้อมูลพอร์ตเจ้าของ"""
    return _resolve_request_authorization(
        request=request,
        authorization=authorization,
        x_admin_token=x_admin_token,
        x_muse_token=x_muse_token,
        token=token,
        policy="human",
        allow_owner_read=True,
        require_owner_action=True,
    )


def verify_muse_auth(
    request: Request = None,
    authorization: Optional[str] = Header(None),
    x_admin_token: Optional[str] = Header(None),
    x_muse_token: Optional[str] = Header(None),
    token: Optional[str] = Query(None)
) -> Role:
    """ตรวจสอบสิทธิ์สำหรับ Muse Trading Agent: Machine/Beta Write หรือ Owner Session + Master Action Grant (ไม่รับ Raw Master Key Header)"""
    return _resolve_request_authorization(
        request=request,
        authorization=authorization,
        x_admin_token=x_admin_token,
        x_muse_token=x_muse_token,
        token=token,
        policy="muse_write",
        allow_owner_read=False,
        require_owner_action=True,
    )


def verify_owner_read_or_muse_auth(
    request: Request = None,
    authorization: Optional[str] = Header(None),
    x_admin_token: Optional[str] = Header(None),
    x_muse_token: Optional[str] = Header(None),
    token: Optional[str] = Query(None)
) -> Role:
    """อนุญาต Owner Google Read Session (เฉพาะ GET) หรือ Muse Write Credentials บนเส้นทางอ่านของ Muse (ไม่รับ Raw Master Key Header)"""
    return _resolve_request_authorization(
        request=request,
        authorization=authorization,
        x_admin_token=x_admin_token,
        x_muse_token=x_muse_token,
        token=token,
        policy="muse_write",
        allow_owner_read=True,
        require_owner_action=True,
    )


def verify_muse_read_auth(
    request: Request = None,
    authorization: Optional[str] = Header(None),
    x_admin_token: Optional[str] = Header(None),
    x_muse_token: Optional[str] = Header(None),
    token: Optional[str] = Query(None)
) -> Role:
    """ตรวจสอบสิทธิ์ระดับ Read-only สำหรับ Machine Reader หรือ Scoped Beta Reader (ไม่รับ Raw Master Key Header)"""
    return _resolve_request_authorization(
        request=request,
        authorization=authorization,
        x_admin_token=x_admin_token,
        x_muse_token=x_muse_token,
        token=token,
        policy="muse_read",
        allow_owner_read=False,
        require_owner_action=False,
    )


def verify_owner_read_or_muse_read_auth(
    request: Request = None,
    authorization: Optional[str] = Header(None),
    x_admin_token: Optional[str] = Header(None),
    x_muse_token: Optional[str] = Header(None),
    token: Optional[str] = Query(None)
) -> Role:
    """อนุญาต Owner Google Read Session (เฉพาะ GET) หรือ Machine/Beta Read Credentials (ไม่รับ Raw Master Key Header)"""
    return _resolve_request_authorization(
        request=request,
        authorization=authorization,
        x_admin_token=x_admin_token,
        x_muse_token=x_muse_token,
        token=token,
        policy="muse_read",
        allow_owner_read=True,
        require_owner_action=False,
    )
