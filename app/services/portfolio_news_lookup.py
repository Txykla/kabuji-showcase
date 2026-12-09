"""Contract between the stock-news MCP tool and the digest worker."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.portfolio_news import (
    MAX_CATEGORY_LEN,
    MAX_HEADLINE_LEN,
    MAX_PORTFOLIO_CONTEXT_TH_LEN,
    MAX_PUBLISHER_LEN,
    MAX_SUMMARY_TH_LEN,
    MAX_URL_LEN,
    NewsEvent,
    parse_report_date_bkk,
)


DEFAULT_MODEL = "gemini-3.8-flash"
TOOL_NAME = "search_portfolio_news"
TICKER_PATTERN = r"^[A-Z0-9][A-Z0-9._-]{0,19}$"
MODEL_PATTERN = r"^gemini-[a-z0-9][a-z0-9.-]{1,100}$"
PROVIDERS = {"edgar": "Google Gemini + SEC EDGAR", "grounding": "Google Search Grounding + Gemini"}

ERROR_MESSAGES = {
    "rate_limited": "Gemini API ตอบ 429 กำลังรอโควตา",
    "source_limited": "SEC EDGAR ตอบ 429 กำลังรอให้แหล่งข้อมูลรับคำขอได้อีกครั้ง",
    "temporary": "ผู้ให้บริการค้นข่าวตอบช้าหรือไม่พร้อม",
    "provider_error": "ผู้ให้บริการข่าวปฏิเสธคำขอ ตรวจการตั้งค่าโมเดลและสิทธิ์",
    "invalid_response": "ข้อมูลที่ได้ไม่ครบ หรือตรวจวันและแหล่งข่าวไม่ได้",
    "no_grounding": "ไม่มีหลักฐานว่า Google Search ค้นสำเร็จพร้อมแหล่งอ้างอิง",
    "ticker_unmapped": "ไม่พบรหัสหุ้นในรายการบริษัทของ SEC EDGAR",
    "window_unavailable": "ข้อมูลที่เข้าถึงได้ไม่ครอบคลุมวันรายงาน",
    "call_budget": "ถึงจำนวนครั้งค้นสูงสุดของรอบนี้",
    "mcp_unavailable": "ระบบ MCP สำหรับค้นข่าวไม่พร้อม",
}


class NewsConfigError(ValueError):
    pass


@dataclass(frozen=True)
class SearchSettings:
    provider: str
    model: str
    gemini_key: str = field(repr=False)
    sec_user_agent: str = field(default="", repr=False)

    @classmethod
    def from_env(cls, env):
        provider = env.get("PORTFOLIO_NEWS_PROVIDER", "edgar").strip()
        model = env.get("PORTFOLIO_NEWS_GEMINI_MODEL", DEFAULT_MODEL).strip()
        key = env.get("GEMINI_API_KEY", "").strip()
        user_agent = env.get("PORTFOLIO_NEWS_SEC_USER_AGENT", "").strip()
        if provider not in PROVIDERS:
            raise NewsConfigError("PORTFOLIO_NEWS_PROVIDER must be edgar or grounding")
        if re.fullmatch(MODEL_PATTERN, model) is None:
            raise NewsConfigError("Invalid PORTFOLIO_NEWS_GEMINI_MODEL")
        if not key or any(char.isspace() for char in key):
            raise NewsConfigError("Set the existing GEMINI_API_KEY in the worker environment")
        if provider == "grounding" and env.get("PORTFOLIO_NEWS_GROUNDING_STORAGE_AUTHORIZED") != "1":
            raise NewsConfigError("Scheduled Grounding storage requires an applicable Google agreement")
        if provider == "edgar" and ("@" not in user_agent or not user_agent.isascii() or not user_agent.isprintable()):
            raise NewsConfigError("PORTFOLIO_NEWS_SEC_USER_AGENT must identify the app and a SEC contact e-mail")
        return cls(provider, model, key, user_agent)

    def mcp_environment(self) -> dict[str, str]:
        # The child needs Gemini and public-source settings only.
        env = {
            "PORTFOLIO_NEWS_PROVIDER": self.provider,
            "PORTFOLIO_NEWS_GEMINI_MODEL": self.model,
            "GEMINI_API_KEY": self.gemini_key,
        }
        if self.provider == "edgar":
            env["PORTFOLIO_NEWS_SEC_USER_AGENT"] = self.sec_user_agent
        else:
            env["PORTFOLIO_NEWS_GROUNDING_STORAGE_AUTHORIZED"] = "1"
        return env


class Brief(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    headline: str = Field(min_length=1, max_length=MAX_HEADLINE_LEN)
    summary_th: str = Field(min_length=1, max_length=MAX_SUMMARY_TH_LEN)
    portfolio_context_th: str = Field(min_length=1, max_length=MAX_PORTFOLIO_CONTEXT_TH_LEN)
    category: str = Field(pattern=r"^[a-z][a-z0-9_-]+$", max_length=MAX_CATEGORY_LEN)
    claim_status: Literal["reported", "unconfirmed", "conflicting"]


class Citation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    url: str = Field(min_length=1, max_length=MAX_URL_LEN)
    publisher: str = Field(min_length=1, max_length=MAX_PUBLISHER_LEN)
    published_at: str | None = None
    updated_at: str | None = None


class LookupResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["news_found", "checked_no_major_news", "failed"]
    brief: Brief | None = None
    sources: list[Citation] = Field(default_factory=list, max_length=3)
    news_event: NewsEvent | None = None
    error: str | None = None
    retry_after: int | None = Field(default=None, ge=0, le=86400)

    @model_validator(mode="after")
    def check_outcome(self):
        if self.status == "news_found":
            if not self.brief or not self.sources or self.error or self.retry_after is not None:
                raise ValueError("A news brief requires citations")
        elif self.brief is not None or self.sources or self.news_event is not None:
            raise ValueError("Only news_found can include a brief")
        if self.status == "failed":
            if self.error not in ERROR_MESSAGES:
                raise ValueError("Unknown lookup failure")
        elif self.error is not None or self.retry_after is not None:
            raise ValueError("Only a failed lookup can include an error")
        return self

    @classmethod
    def failure(cls, error: str, retry_after: int | None = None):
        return cls(status="failed", error=error, retry_after=retry_after)


def lookup_window(ticker: str, report_date: str, now: datetime):
    if re.fullmatch(TICKER_PATTERN, ticker) is None:
        raise NewsConfigError("Invalid ticker format")
    _, clean_date, starts, ends = parse_report_date_bkk(report_date)
    if starts > now.astimezone(timezone.utc):
        raise NewsConfigError("Report date is in the future in Asia/Bangkok")
    return clean_date, starts, ends
