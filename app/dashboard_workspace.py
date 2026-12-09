"""Runtime boundary for a separately hosted paper workspace."""

import os
import re
from urllib.parse import urlsplit

from fastapi import HTTPException, Request


_AUTH_ROUTES = {
    "GET": {"/login", "/auth/google/start", "/auth/google/callback", "/auth/me"},
    "POST": {"/auth/keepalive", "/auth/logout", "/auth/action-unlock", "/auth/action-lock"},
}
_PORTFOLIO_LIST = "/api/muse/portfolios"
_MUSE_READS = frozenset({
    "/api/muse/status", "/api/muse/portfolio", "/api/muse/orders", "/api/muse/equity-curve",
    "/api/muse/alerts", "/api/muse/alerts/triggered",
})
_JOURNAL_READS = re.compile(r"/api/muse/journal/(?:calendar|freshness|briefing|runs(?:/[^/]+)?|decisions(?:/[^/]+(?:/outcome)?)?)")
_PORTFOLIO_SLUG = re.compile(r"[a-z0-9_-]{2,50}")
_PORTFOLIO_PATH = re.compile(r"/api/muse/portfolios/([a-zA-Z0-9_-]{2,50})(/reset)?")
_ALERT_DELETE = re.compile(r"/api/muse/alerts/[0-9]+")
_ALERT_ACK = re.compile(r"/api/muse/alerts/[0-9]+/ack")


def dashboard_workspace() -> str:
    workspace = os.getenv("KABUJI_WORKSPACE", "account").strip().lower()
    if workspace not in {"account", "playground", "combined"}:
        raise ValueError("KABUJI_WORKSPACE must be account, playground, or combined")
    return workspace


def load_shared_environment() -> bool:
    return (
        os.getenv("KABUJI_LOAD_SHARED_ENV", "1") != "0"
        and os.getenv("APP_ENV", "development").lower() != "test"
        and dashboard_workspace() != "playground"
    )


def configured_origin(name: str) -> str | None:
    """Only fixed HTTPS origins or loopback HTTP are accepted as workspace links."""
    value = os.getenv(name, "").strip()
    if not value:
        return None
    parsed = urlsplit(value)
    loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        (parsed.scheme != "https" and not (parsed.scheme == "http" and loopback))
        or not parsed.hostname or parsed.username is not None or parsed.password is not None
        or parsed.path not in ("", "/") or parsed.query or parsed.fragment
        or any(char.isspace() or char in "\\\"<>" for char in value)
    ):
        raise ValueError(f"{name} must be an explicit workspace origin")
    # Accessing port also rejects malformed port values.
    parsed.port
    return f"{parsed.scheme}://{parsed.netloc.lower()}"


def _is_paper_slug(value: str) -> bool:
    return bool(_PORTFOLIO_SLUG.fullmatch(value)) and value not in {"main", "all"}


def _require_paper_scope(request: Request) -> None:
    selectors = [*request.query_params.getlist("portfolio"), *request.headers.getlist("x-muse-portfolio")]
    scopes = {selector.strip().lower() for selector in selectors}
    if len(scopes) != 1 or not _is_paper_slug(next(iter(scopes))):
        raise HTTPException(403, "Select a single paper portfolio in Playground")


def enforce_playground_route(request: Request, path: str, public_files: frozenset[str]) -> None:
    """Reject other APIs before their handlers, then let Muse enforce existing owner grants."""
    origin = configured_origin("OWNER_AUTH_PUBLIC_ORIGIN")
    if not origin:
        raise HTTPException(503, "Playground requires its own owner origin")
    if [host.lower() for host in request.headers.getlist("host")] != [urlsplit(origin).netloc]:
        raise HTTPException(421, "Playground request has the wrong host")

    method = request.method.upper()
    if method in ("GET", "HEAD") and path in public_files:
        return
    if path in _AUTH_ROUTES.get(method, ()):
        return
    if path == _PORTFOLIO_LIST and method in ("GET", "POST"):
        request.state.playground_api = True
        return
    target = _PORTFOLIO_PATH.fullmatch(path)
    if target and ((method == "POST" and target[2]) or (method == "DELETE" and not target[2])):
        if not _is_paper_slug(target[1].lower()):
            raise HTTPException(403, "Playground only manages paper portfolios")
    elif (
        (method == "GET" and (path in _MUSE_READS or _JOURNAL_READS.fullmatch(path)))
        or (method == "PUT" and path == "/api/muse/config")
        or (method == "POST" and (path == "/api/muse/alerts" or _ALERT_ACK.fullmatch(path)))
        or (method == "DELETE" and _ALERT_DELETE.fullmatch(path))
    ):
        _require_paper_scope(request)
    else:
        raise HTTPException(404, "Route unavailable in Playground")
    request.state.playground_api = True
