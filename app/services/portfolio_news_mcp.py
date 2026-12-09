"""Serve one read-only stock news search tool over MCP stdio."""

from datetime import datetime, timezone
import os
import sys
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from app.services.portfolio_news_edgar import EdgarNews
from app.services.portfolio_news_gemini import GeminiNews
from app.services.portfolio_news_lookup import (
    LookupResult,
    NewsConfigError,
    SearchSettings,
    TICKER_PATTERN,
    TOOL_NAME,
    lookup_window,
)


def make_server(lookup) -> FastMCP:
    server = FastMCP("Kabuji Portfolio News", log_level="WARNING")

    @server.tool(
        name=TOOL_NAME,
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True),
        structured_output=True,
    )
    def search(
        ticker: Annotated[str, Field(pattern=TICKER_PATTERN)],
        report_date: Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")],
    ) -> LookupResult:
        """Return a cited brief, checked-empty result, or a sanitized failure for one Bangkok day."""
        now = datetime.now(timezone.utc)
        try:
            lookup_window(ticker, report_date, now)
        except ValueError:
            return LookupResult.failure("invalid_response")
        return lookup(ticker, report_date, now)

    return server


def main() -> int:
    try:
        settings = SearchSettings.from_env(os.environ)
        gemini = GeminiNews(settings.gemini_key, settings.model)
    except NewsConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    lookup = gemini.grounded_lookup if settings.provider == "grounding" else EdgarNews(gemini, settings.sec_user_agent).lookup
    make_server(lookup).run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
