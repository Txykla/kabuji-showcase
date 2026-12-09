"""Compose the dashboard from trusted source files without a frontend build step."""

from functools import lru_cache
from html import escape
from pathlib import Path

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.dashboard_workspace import configured_origin, dashboard_workspace


FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
_VIEWS = ("overview", "trade", "ai", "settings", "news")
DASHBOARD_SOURCE_ASSETS = frozenset(
    f"/dashboard/workspaces/{name}"
    for name in ("shell.css", "account.js", "activity.js", "trade.js", "ai.js", "news.js", "session.js", "app.js")
)


@lru_cache(maxsize=8)
def dashboard_html(workspace: str, playground_href: str, account_href: str) -> str:
    layout = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    layout = layout.replace('data-workspace="combined"', f'data-workspace="{workspace}"')
    layout = layout.replace('data-playground-href="/dashboard/playground"',
                            f'data-playground-href="{escape(playground_href, quote=True)}"')
    layout = layout.replace('data-account-href="/dashboard/"',
                            f'data-account-href="{escape(account_href, quote=True)}"')
    for view in _VIEWS:
        marker = f"<!-- dashboard-view:{view} -->"
        if layout.count(marker) != 1:
            raise ValueError(f"Dashboard layout must contain one {view} view")
        content = ""
        if workspace != "playground" or view not in {"overview", "trade"}:
            content = (FRONTEND_DIR / "workspaces" / "views" / f"{view}.html").read_text(encoding="utf-8")
        layout = layout.replace(marker, content.rstrip())
    return layout


def dashboard_page(request: Request) -> Response:
    workspace = dashboard_workspace()
    playground_origin = configured_origin("KABUJI_PLAYGROUND_ORIGIN") if workspace != "playground" else None
    if request.url.path == "/dashboard/playground" and playground_origin:
        return RedirectResponse(f"{playground_origin}/dashboard/", status_code=307,
                                headers={"Cache-Control": "no-store"})
    account_origin = configured_origin("KABUJI_ACCOUNT_ORIGIN") if workspace == "playground" else None
    if request.url.path == "/dashboard/playground":
        workspace = "playground"
    page = dashboard_html(
        workspace,
        f"{playground_origin}/dashboard/" if playground_origin else "/dashboard/playground",
        f"{account_origin}/dashboard/" if account_origin else "/dashboard/",
    )
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})
