"""FastAPI router for single-owner Google OIDC login, session lifecycle, and Master Action unlock."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.schemas.owner_auth import (
    ActionLockResponse,
    ActionUnlockRequest,
    ActionUnlockResponse,
    KeepaliveResponse,
    LogoutResponse,
    OwnerMeResponse,
)
from app.services.beta_ownership import static_pool_guard
from app.services.google_oidc import try_resolve_owner_cookie_policy, validate_return_to
from app.services.owner_auth import (
    authenticate_owner_session_required,
    build_me_payload,
    clear_owner_cookies,
    complete_google_oidc_callback,
    keepalive_owner_session,
    lock_owner_actions,
    logout_owner_session,
    start_google_oidc_login,
    unlock_owner_actions,
)

router = APIRouter(tags=["Owner Authentication"])

_FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"


def get_db():
    db = SessionLocal()
    with static_pool_guard(db):
        try:
            yield db
        finally:
            db.close()


def _prefers_html(request: Request) -> bool:
    accept = (request.headers.get("accept") or "").lower()
    return "text/html" in accept and "application/json" not in accept


def _safe_callback_error_code(exc: HTTPException) -> str:
    if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
        return "unavailable"
    if exc.status_code == status.HTTP_403_FORBIDDEN:
        return "not_authorized"
    if exc.status_code == status.HTTP_400_BAD_REQUEST:
        return "invalid_state"
    if exc.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
        return "rate_limited"
    return "auth_failed"


@router.get("/login", include_in_schema=False)
def login_page(response: Response):
    login_html = _FRONTEND_DIR / "login.html"
    if not login_html.exists():
        raise HTTPException(status_code=404, detail="Login page not found")
    return FileResponse(
        login_html,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/auth/google/start")
def google_login_start(
    request: Request,
    next_path: Optional[str] = Query(None, alias="next"),
    prompt: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    redirect_probe = Response()
    select_account = (prompt or "").strip().lower() == "select_account"
    try:
        auth_url = start_google_oidc_login(
            db,
            request=request,
            response=redirect_probe,
            next_path=next_path,
            prompt_select_account=select_account,
        )
    except HTTPException as exc:
        if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE and _prefers_html(request):
            safe_next = validate_return_to(next_path, strict=False)
            target = f"/login?{urlencode({'error': 'unavailable', 'next': safe_next})}"
            return RedirectResponse(url=target, status_code=303, headers={"Cache-Control": "no-store"})
        raise

    redirect = RedirectResponse(url=auth_url, status_code=302, headers={"Cache-Control": "no-store"})
    for hdr_name, hdr_val in redirect_probe.raw_headers:
        if hdr_name.lower() == b"set-cookie":
            redirect.raw_headers.append((hdr_name, hdr_val))
    return redirect


@router.get("/auth/google/callback")
def google_login_callback(
    request: Request,
    code: Optional[str] = Query(None),
    state: Optional[str] = Query(None),
    error: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    probe = Response()
    try:
        result = complete_google_oidc_callback(
            db,
            request=request,
            response=probe,
            code=code,
            state=state,
            oauth_error=error,
        )
    except HTTPException as exc:
        if _prefers_html(request):
            err_code = _safe_callback_error_code(exc)
            fail_redirect = RedirectResponse(
                url=f"/login?{urlencode({'error': err_code})}",
                status_code=303,
                headers={"Cache-Control": "no-store"},
            )
            policy = try_resolve_owner_cookie_policy()
            clear_owner_cookies(fail_redirect, policy)
            for hdr_name, hdr_val in probe.raw_headers:
                if hdr_name.lower() == b"set-cookie":
                    fail_redirect.raw_headers.append((hdr_name, hdr_val))
            return fail_redirect
        raise

    safe_target = validate_return_to(result.get("return_to"), strict=False)
    redirect = RedirectResponse(url=safe_target, status_code=303, headers={"Cache-Control": "no-store"})
    for hdr_name, hdr_val in probe.raw_headers:
        if hdr_name.lower() == b"set-cookie":
            redirect.raw_headers.append((hdr_name, hdr_val))
    return redirect


@router.get("/auth/me", response_model=OwnerMeResponse)
def get_owner_me(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    ctx = authenticate_owner_session_required(db, request, require_csrf_and_origin=False)
    return build_me_payload(ctx)


@router.post("/auth/keepalive", response_model=KeepaliveResponse)
def post_owner_keepalive(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    return keepalive_owner_session(db, request=request, response=response)


@router.post("/auth/logout", response_model=LogoutResponse)
def post_owner_logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    return logout_owner_session(db, request=request, response=response)


def _require_owner_session_precheck(
    request: Request,
    db: Session = Depends(get_db),
):
    return authenticate_owner_session_required(db, request, require_csrf_and_origin=False)


@router.post("/auth/action-unlock", response_model=ActionUnlockResponse, dependencies=[Depends(_require_owner_session_precheck)])
def post_owner_action_unlock(
    payload: ActionUnlockRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    return unlock_owner_actions(db, request=request, response=response, secret=payload.secret)


@router.post("/auth/action-lock", response_model=ActionLockResponse)
def post_owner_action_lock(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    return lock_owner_actions(db, request=request, response=response)
