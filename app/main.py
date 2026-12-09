import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

from dotenv import load_dotenv
from app.dashboard_workspace import configured_origin, dashboard_workspace, enforce_playground_route, load_shared_environment

# โหลด Environment Variables จากไฟล์ .env ทันที
if load_shared_environment():
    load_dotenv(".env", override=False)

# กู้คืน conf/token.txt อัตโนมัติจาก Environment Secret WEBULL_TOKEN_CONTENT หากยังไม่มีไฟล์บนคลาวด์
conf_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "conf")
token_file = os.path.join(conf_dir, "token.txt")

def restore_runtime_token():
    if os.getenv("APP_ENV", "development").lower() == "test":
        return
    token_content = os.getenv("WEBULL_TOKEN_CONTENT")
    if token_content and not os.path.exists(token_file):
        os.makedirs(conf_dir, exist_ok=True)
        with open(token_file, "w", encoding="utf-8") as f:
            f.write(token_content.replace("\\n", "\n").strip() + "\n")

import posixpath
import re
from contextlib import asynccontextmanager
import asyncio
import logging
from urllib.parse import unquote, urlencode, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.auth import verify_owner_read_or_human_auth
from app.database import SessionLocal, initialize_database
from app.beta_database import initialize_beta_database
from app.capital_drive_database import initialize_capital_drive_database
from app.dashboard_database import initialize_dashboard_database
from app.dashboard_pages import DASHBOARD_SOURCE_ASSETS, dashboard_page
from app.owner_auth_database import initialize_owner_auth_database
from app.routers import public, trade, muse, visitor, journal, agent_positions, beta, owner_auth, cash_flows, portfolio_news
from app.services.alert_evaluator import alert_evaluator_loop, stop_alert_evaluator
from app.services.beta_ownership import static_pool_guard
from app.services.capital_drive_schedule import capital_drive_schedule_loop
from app.services.google_oidc import try_resolve_owner_cookie_policy, validate_return_to
from app.services.owner_auth import authenticate_owner_session_optional, clear_owner_cookies


def _get_cors_allowed_origins() -> list[str]:
    if dashboard_workspace() == "playground":
        return []
    playground_origin = configured_origin("KABUJI_PLAYGROUND_ORIGIN")
    raw = os.getenv("CORS_ALLOW_ORIGINS", "").strip()
    if raw:
        origins = [o.strip() for o in raw.split(",") if o.strip() not in ("", "*", playground_origin)]
        if origins:
            return origins
    # Safe explicit loopback allowlist when credentials are enabled (never wildcard '*')
    return [origin for origin in (
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:3000",
        "http://localhost:3000",
    ) if origin != playground_origin]


@asynccontextmanager
async def lifespan(app: FastAPI):
    if os.getenv("APP_ENV", "development").lower() == "test":
        yield
        return
    if dashboard_workspace() == "playground":
        # The account service owns schema setup and the alert evaluator.
        yield
        return
    restore_runtime_token()
    initialize_database()
    initialize_beta_database()
    initialize_dashboard_database()
    initialize_owner_auth_database()
    tasks = [asyncio.create_task(alert_evaluator_loop(interval_seconds=60))]
    try:
        initialize_capital_drive_database()
    except SQLAlchemyError:
        logging.getLogger(__name__).error('Capital Drive setup requires access to the capital_sync schema')
    else:
        tasks.append(asyncio.create_task(capital_drive_schedule_loop()))
    try:
        yield
    finally:
        stop_alert_evaluator()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(
    title="Webull Automated Portfolio & Trading Engine",
    description="Backend architecture separating public views from private trading APIs",
    version="2.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)

# Webool_api — FastAPI backend

app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_get_cors_allowed_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_PUBLIC_LOGIN_SUPPORT_ASSETS = frozenset({
    "/dashboard/components/owner_login.js",
    "/dashboard/components/owner_login.css",
})
_PUBLIC_DASHBOARD_SHELL_PATHS = frozenset({
    "/dashboard", "/dashboard/", "/dashboard/index.html", "/dashboard/playground",
    "/dashboard/components/dashboard.css",
    "/dashboard/components/research_journal_panel.js",
    "/dashboard/components/research_journal_panel.css",
    "/dashboard/components/portfolio_news_panel.js",
    "/dashboard/components/portfolio_news_panel.css",
}) | DASHBOARD_SOURCE_ASSETS
_PLAYGROUND_PUBLIC_FILES = _PUBLIC_DASHBOARD_SHELL_PATHS | _PUBLIC_LOGIN_SUPPORT_ASSETS | frozenset({
    "/", "/health", "/privacy",
    *(f"{prefix}/{filename}" for prefix in ("/assets", "/dashboard/assets")
      for filename in ("brand.css", "browser-preferences.js", "kabuji-logo.svg", "kabuji-mascot.svg",
                       "privacy.css", "ui-language.js", "ui-icons.svg")),
})
_NO_STORE_PREFIXES = ("/api/", "/auth/", "/docs", "/redoc", "/openapi.json", "/login", "/sandbox", "/dashboard")


def _analyze_request_path(request: Request) -> tuple[str, bool, bool]:
    """Return `(normalized_path, suspicious_traversal, targets_guarded_prefix)`."""
    raw_bytes = request.scope.get("raw_path") or b""
    raw_str = raw_bytes.decode("latin-1").split("?", 1)[0] if raw_bytes else (request.url.path or "/")
    scope_path = request.url.path or "/"
    decoded_once = unquote(raw_str)
    decoded_twice = unquote(decoded_once)
    lowered_raw = raw_str.lower()

    suspicious = any(
        token in lowered_raw for token in ("\\", "\x00", "%2f", "%5c", "%2e", "%25", "%00")
    ) or any(
        seg in (".", "..")
        for candidate in (raw_str, decoded_once, decoded_twice, scope_path)
        for seg in candidate.split("/")
        if seg
    )

    collapsed = re.sub(r"/+", "/", scope_path)
    normalized = posixpath.normpath(collapsed)
    if not normalized.startswith("/"):
        normalized = "/" + normalized

    guarded_prefixes = ("/dashboard", "/sandbox", "/assets", "/login", "/auth", "/api")
    candidates = [normalized]
    for candidate in (raw_str, decoded_once, decoded_twice, scope_path):
        c = re.sub(r"/+", "/", candidate)
        if c:
            candidates.append(c)
    targets_guarded = any(
        c == prefix or c.startswith(prefix + "/") or c.startswith(prefix)
        for c in candidates
        for prefix in guarded_prefixes
    )
    return normalized, suspicious, targets_guarded


def _is_public_brand_asset(clean_path: str, method: str) -> bool:
    if method not in ("GET", "HEAD"):
        return False
    if clean_path.startswith("/assets/") or clean_path.startswith("/dashboard/assets/"):
        return True
    return clean_path in _PUBLIC_LOGIN_SUPPORT_ASSETS


def _is_protected_ui_path(clean_path: str, method: str) -> bool:
    if _is_public_brand_asset(clean_path, method):
        return False
    # Only the empty shell and its static support files are public. Private
    # account APIs and all other protected UI paths keep their existing gates.
    if method in ("GET", "HEAD") and clean_path in _PUBLIC_DASHBOARD_SHELL_PATHS:
        return False
    return (
        clean_path == "/dashboard"
        or clean_path.startswith("/dashboard/")
        or clean_path == "/sandbox"
        or clean_path.startswith("/sandbox/")
    )


def _client_prefers_html(request: Request) -> bool:
    accept = (request.headers.get("accept") or "").lower()
    if request.method.upper() not in ("GET", "HEAD"):
        return False
    if "application/json" in accept or request.headers.get("x-requested-with"):
        return False
    return "text/html" in accept


def _attach_security_and_cache_headers(
    response: Response,
    clean_path: str,
    *,
    method: str = "GET",
    force_no_store: bool = False,
) -> None:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if (
        not force_no_store
        and method.upper() in ("GET", "HEAD")
        and response.status_code == 200
        and (clean_path.startswith("/assets/") or clean_path.startswith("/dashboard/assets/"))
    ):
        response.headers["Cache-Control"] = "public, max-age=3600, stale-while-revalidate=86400"
        return
    if force_no_store or clean_path in ("/docs", "/redoc", "/openapi.json", "/login", "/health") or any(
        clean_path == p or clean_path.startswith(p) for p in _NO_STORE_PREFIXES
    ):
        response.headers["Cache-Control"] = "no-store"


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    clean_path, suspicious_traversal, targets_guarded = _analyze_request_path(request)
    method = request.method.upper()

    # Reject dot-segment / encoded-slash traversal targeting static UI, assets, auth, or API routes
    if suspicious_traversal and targets_guarded:
        resp = JSONResponse({"detail": "Invalid request path"}, status_code=400)
        _attach_security_and_cache_headers(resp, clean_path, method=method, force_no_store=True)
        return resp

    try:
        if dashboard_workspace() == "playground":
            enforce_playground_route(request, clean_path, _PLAYGROUND_PUBLIC_FILES)
        else:
            playground_origin = configured_origin("KABUJI_PLAYGROUND_ORIGIN")
            if playground_origin and request.headers.get("host", "").lower() == urlsplit(playground_origin).netloc:
                raise HTTPException(421, "Route this host to the Playground service")
    except HTTPException as exc:
        resp = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        _attach_security_and_cache_headers(resp, clean_path, method=method, force_no_store=True)
        return resp
    except ValueError:
        resp = JSONResponse({"detail": "Invalid workspace configuration"}, status_code=503)
        _attach_security_and_cache_headers(resp, clean_path, method=method, force_no_store=True)
        return resp

    is_protected_ui = _is_protected_ui_path(clean_path, method)
    if is_protected_ui:
        auth_ctx = None
        expired_or_rejected = False
        db = SessionLocal()
        with static_pool_guard(db):
            try:
                auth_ctx = authenticate_owner_session_optional(db, request, require_csrf_and_origin=False)
            except HTTPException:
                auth_ctx = None
                expired_or_rejected = True
            finally:
                db.close()

        if auth_ctx is None:
            if _client_prefers_html(request):
                raw_target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
                safe_next = validate_return_to(raw_target, strict=False)
                params = {"next": safe_next}
                if expired_or_rejected:
                    params["error"] = "expired"
                redirect = RedirectResponse(url=f"/login?{urlencode(params)}", status_code=303)
                clear_owner_cookies(redirect, try_resolve_owner_cookie_policy())
                _attach_security_and_cache_headers(redirect, clean_path, method=method, force_no_store=True)
                return redirect
            unauth_resp = JSONResponse({"detail": "Unauthorized: Owner Google login required"}, status_code=401)
            _attach_security_and_cache_headers(unauth_resp, clean_path, method=method, force_no_store=True)
            return unauth_resp

    response = await call_next(request)
    _attach_security_and_cache_headers(response, clean_path, method=method, force_no_store=is_protected_ui)
    return response


app.include_router(owner_auth.router)
app.include_router(cash_flows.router)
app.include_router(public.router)
app.include_router(trade.router)
app.include_router(muse.router)
app.include_router(visitor.router)
app.include_router(journal.router)
app.include_router(agent_positions.router)
app.include_router(beta.router)
app.include_router(portfolio_news.router)


@app.get("/openapi.json", include_in_schema=False, dependencies=[Depends(verify_owner_read_or_human_auth)])
def custom_openapi():
    return JSONResponse(app.openapi(), headers={"Cache-Control": "no-store"})


@app.get("/docs", include_in_schema=False, dependencies=[Depends(verify_owner_read_or_human_auth)])
def custom_swagger_ui():
    resp = get_swagger_ui_html(openapi_url="/openapi.json", title=f"{app.title} - Docs")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/redoc", include_in_schema=False, dependencies=[Depends(verify_owner_read_or_human_auth)])
def custom_redoc_ui():
    resp = get_redoc_html(openapi_url="/openapi.json", title=f"{app.title} - ReDoc")
    resp.headers["Cache-Control"] = "no-store"
    return resp


frontend_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend")
sandbox_dir = os.path.join(frontend_dir, "sandbox")
if os.path.exists(frontend_dir):
    @app.api_route("/privacy", methods=["GET", "HEAD"], include_in_schema=False)
    def privacy_policy():
        return FileResponse(os.path.join(frontend_dir, "privacy.html"), media_type="text/html")

    for dashboard_path in ("/dashboard/", "/dashboard/index.html", "/dashboard/playground"):
        app.add_api_route(dashboard_path, dashboard_page, methods=["GET", "HEAD"], include_in_schema=False)
    app.mount("/dashboard", StaticFiles(directory=frontend_dir, html=True), name="frontend")
    app.mount("/assets", StaticFiles(directory=os.path.join(frontend_dir, "assets")), name="frontend-assets")
if os.path.exists(sandbox_dir):
    app.mount("/sandbox", StaticFiles(directory=sandbox_dir, html=True), name="sandbox")


@app.get("/")
def health_check():
    if dashboard_workspace() == "playground":
        return RedirectResponse("/dashboard/", status_code=307)
    return {"status": "online", "region": "th", "service": "webull-cloud-engine", "dashboard": "/dashboard"}


@app.get("/health")
def health(response: Response):
    response.headers["Cache-Control"] = "no-store"
    db = SessionLocal()
    try:
        db.execute(text("SELECT 1"))
        return {"status": "ok"}
    except Exception:
        return JSONResponse({"status": "unavailable"}, status_code=503, headers={"Cache-Control": "no-store"})
    finally:
        db.close()
