"""Isolated FastAPI router for Portfolio News V1 (`/api/portfolio-news`).

Endpoints:
- `GET  /api/portfolio-news/holdings`               (owner read or `holdings:read`)
- `GET  /api/portfolio-news/digests`                (owner read or `news:read`)
- `POST /api/portfolio-news/digests`                (owner action or `news:write`)
- `GET  /api/portfolio-news/access-tokens`          (owner read/action only; 0 writes; metadata only)
- `POST /api/portfolio-news/access-tokens`          (owner action only; returns `pn_` secret once)
- `DELETE /api/portfolio-news/access-tokens/{id}`   (owner action only; idempotent revoke)
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.portfolio_news_database import open_portfolio_news_session
from app.schemas.portfolio_news import (
    FIXED_SOURCE,
    MAX_PAYLOAD_BYTES,
    DigestPayloadTooLargeError,
    DigestValidationError,
    parse_json_body_strict,
)
from app.services.portfolio_news import (
    DigestConflictError,
    DigestNotFoundError,
    HoldingsSnapshotInvalidError,
    get_digest_for_date,
    submit_digest,
)
from app.services.portfolio_news_auth import (
    SCOPE_HOLDINGS_READ,
    SCOPE_NEWS_READ,
    SCOPE_NEWS_WRITE,
    TokenNotFoundError,
    TokenValidationError,
    authenticate_portfolio_news_request,
    issue_access_token,
    list_access_tokens,
    revoke_access_token,
)
from app.services.portfolio_news_holdings import get_cached_personal_holdings


router = APIRouter(prefix="/api/portfolio-news", tags=["Portfolio News"])

_NO_STORE_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
}
_TOKEN_REQ_KEYS = frozenset({"label", "scopes", "ttl_days"})


def get_news_db():
    db = open_portfolio_news_session()
    try:
        yield db
    finally:
        db.close()


def _reject_spoofed_target_selectors(request: Request) -> None:
    """Block attempts to redirect Portfolio News V1 to alternate accounts or paper portfolios."""
    for bad_q in ("account_id", "portfolio"):
        if bad_q in request.query_params:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Selector parameter '{bad_q}' is not permitted; Portfolio News V1 is bound to '{FIXED_SOURCE}'",
            )
    if "source" in request.query_params:
        val = (request.query_params.get("source") or "").strip()
        if val != FIXED_SOURCE:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid source '{val}'; only '{FIXED_SOURCE}' is supported",
            )
    hdr_src = request.headers.get("x-portfolio-news-source")
    if hdr_src is not None and hdr_src.strip() != FIXED_SOURCE:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Header X-Portfolio-News-Source must match '{FIXED_SOURCE}'",
        )
    if request.headers.get("x-account-id") is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Header X-Account-Id is not permitted for Portfolio News V1",
        )


def _check_content_length_cap(request: Request, cap_bytes: int = MAX_PAYLOAD_BYTES) -> None:
    raw_len = request.headers.get("content-length")
    if raw_len is not None:
        try:
            clen = int(raw_len.strip())
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Malformed Content-Length header",
            )
        if clen > cap_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Payload exceeds maximum allowed size of {cap_bytes} bytes",
            )


@router.get("/holdings")
def get_holdings(
    request: Request,
    db: Session = Depends(get_news_db),
):
    authenticate_portfolio_news_request(
        request, db, required_scope=SCOPE_HOLDINGS_READ, require_owner=False
    )
    _reject_spoofed_target_selectors(request)
    data = get_cached_personal_holdings(db)
    return JSONResponse(status_code=status.HTTP_200_OK, content=data, headers=_NO_STORE_HEADERS)


@router.get("/digests")
def get_daily_digest(
    request: Request,
    date: Optional[str] = Query(None, max_length=16),
    revision: Optional[int] = Query(None),
    db: Session = Depends(get_news_db),
):
    authenticate_portfolio_news_request(
        request, db, required_scope=SCOPE_NEWS_READ, require_owner=False
    )
    _reject_spoofed_target_selectors(request)
    try:
        data = get_digest_for_date(db, report_date_str=date, revision=revision)
    except DigestValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))
    except DigestNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return JSONResponse(status_code=status.HTTP_200_OK, content=data, headers=_NO_STORE_HEADERS)


@router.post("/digests")
async def create_or_replay_digest(
    request: Request,
    db: Session = Depends(get_news_db),
):
    principal = authenticate_portfolio_news_request(
        request, db, required_scope=SCOPE_NEWS_WRITE, require_owner=False
    )
    _reject_spoofed_target_selectors(request)
    _check_content_length_cap(request, MAX_PAYLOAD_BYTES)

    raw_bytes = await request.body()
    try:
        payload = parse_json_body_strict(raw_bytes)
        result, created = submit_digest(db, principal=principal, payload=payload)
    except DigestPayloadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc))
    except (DigestValidationError, HoldingsSnapshotInvalidError) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))
    except DigestConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return JSONResponse(status_code=code, content=result, headers=_NO_STORE_HEADERS)


@router.get("/access-tokens")
def list_tokens(
    request: Request,
    db: Session = Depends(get_news_db),
):
    authenticate_portfolio_news_request(
        request, db, required_scope=SCOPE_NEWS_READ, require_owner=True
    )
    _reject_spoofed_target_selectors(request)
    tokens = list_access_tokens(db)
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={"source": FIXED_SOURCE, "tokens": tokens},
        headers=_NO_STORE_HEADERS,
    )


@router.post("/access-tokens")
async def create_token(
    request: Request,
    db: Session = Depends(get_news_db),
):
    principal = authenticate_portfolio_news_request(
        request, db, required_scope=SCOPE_NEWS_WRITE, require_owner=True
    )
    _reject_spoofed_target_selectors(request)
    _check_content_length_cap(request, 16 * 1024)

    raw_bytes = await request.body()
    try:
        body = parse_json_body_strict(raw_bytes)
    except DigestPayloadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc))
    except DigestValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))

    extra_keys = set(body.keys()) - _TOKEN_REQ_KEYS
    if extra_keys:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unknown properties in access-token request: {', '.join(sorted(extra_keys))}",
        )
    if "label" not in body or "scopes" not in body:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Fields 'label' and 'scopes' are required",
        )

    try:
        issued = issue_access_token(
            db,
            label=body["label"],
            scopes=body["scopes"],
            ttl_days=body.get("ttl_days"),
            created_by=principal.submitter_identity,
        )
    except TokenValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))

    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=issued,
        headers=_NO_STORE_HEADERS,
    )


@router.delete("/access-tokens/{token_id}")
def delete_token(
    token_id: str,
    request: Request,
    db: Session = Depends(get_news_db),
):
    authenticate_portfolio_news_request(
        request, db, required_scope=SCOPE_NEWS_WRITE, require_owner=True
    )
    _reject_spoofed_target_selectors(request)
    try:
        res = revoke_access_token(db, token_id=token_id)
    except TokenValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))
    except TokenNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return JSONResponse(status_code=status.HTTP_200_OK, content=res, headers=_NO_STORE_HEADERS)
