"""Official, reusable filing metadata for the scheduled news report."""

from datetime import date, datetime, timezone
import json
import re

import httpx

from app.schemas.portfolio_news import DigestValidationError, NewsEvent, parse_aware_timestamp_utc
from app.services.portfolio_news_gemini import GeminiNews, retry_after_seconds
from app.services.portfolio_news_lookup import Citation, LookupResult, lookup_window


TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
MATERIAL_FORMS = {
    "8-K": "current report of material events",
    "6-K": "report of a foreign private issuer",
    "10-K": "annual report",
    "10-Q": "quarterly report",
    "20-F": "annual report of a foreign private issuer",
    "40-F": "annual report of a Canadian issuer",
    "S-1": "securities registration statement",
    "F-1": "foreign issuer registration statement",
}
MAX_SEC_BYTES = 6 * 1024 * 1024
_ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")


def _filing_event(records, report_dates, index, published):
    form, _, accession = records[index]
    if not form.endswith("/A"):
        return NewsEvent(key=f"sec:{accession.replace('-', '')}", kind="new")
    if not isinstance(report_dates, list) or len(report_dates) != len(records):
        return None
    try:
        date.fromisoformat(report_dates[index])
    except (TypeError, ValueError):
        return None

    originals = [
        original_accession
        for (original_form, accepted_at, original_accession), period in zip(records, report_dates, strict=True)
        if original_form == form.removesuffix("/A") and period == report_dates[index]
        and isinstance(original_accession, str) and _ACCESSION.fullmatch(original_accession)
        and parse_aware_timestamp_utc(accepted_at, "acceptanceDateTime") < published
    ]
    if len(originals) == 1:
        return NewsEvent(
            key=f"sec:{originals[0].replace('-', '')}", kind="update",
            material_fact=f"SEC รับแบบ {form} ฉบับแก้ไข เลขเอกสาร {accession}",
        )
    return None


class EdgarNews:
    def __init__(self, gemini: GeminiNews, user_agent: str, *, client=None):
        self.gemini = gemini
        self.client = client if client is not None else httpx.Client(
            timeout=15,
            follow_redirects=False,
            trust_env=False,
            headers={"Accept": "application/json", "User-Agent": user_agent},
        )
        self.tickers: dict | None = None
        self.submissions: dict[int, dict] = {}

    def _json(self, url: str) -> dict:
        with self.client.stream("GET", url) as response:
            response.raise_for_status()
            if response.headers.get("content-type", "").split(";", 1)[0].strip() != "application/json":
                raise ValueError("SEC response was not JSON")
            body = bytearray()
            for chunk in response.iter_bytes():
                if len(body) + len(chunk) > MAX_SEC_BYTES:
                    raise ValueError("SEC response too large")
                body.extend(chunk)
        document = json.loads(body)
        if not isinstance(document, dict):
            raise ValueError("SEC response is not an object")
        return document

    def _issuer(self, ticker: str):
        if self.tickers is None:
            tickers = {}
            for row in self._json(TICKERS_URL).values():
                cik, symbol, title = row["cik_str"], row["ticker"], row["title"]
                if type(cik) is not int or not 0 < cik < 10**10 or not isinstance(title, str):
                    raise ValueError("Invalid SEC issuer mapping")
                symbol = symbol.upper().replace(".", "-")
                previous = tickers.get(symbol, (cik, title))
                tickers[symbol] = (cik, title[:140]) if previous and previous[0] == cik else None
            self.tickers = tickers
        return self.tickers.get(ticker.replace(".", "-"))

    def lookup(self, ticker: str, report_date: str, now: datetime | None = None) -> LookupResult:
        now = now or datetime.now(timezone.utc)
        _, starts, ends = lookup_window(ticker, report_date, now)
        try:
            issuer = self._issuer(ticker)
            if issuer is None:
                return LookupResult.failure("ticker_unmapped")
            cik, company = issuer
            if cik not in self.submissions:
                self.submissions[cik] = self._json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
            filings = self.submissions[cik]["filings"]
            recent = filings["recent"]
            records = list(zip(recent["form"], recent["acceptanceDateTime"], recent["accessionNumber"], strict=True))
            found = []
            earliest = None
            for index, (raw_form, stamp, accession) in enumerate(records):
                published = parse_aware_timestamp_utc(stamp, "acceptanceDateTime")
                earliest = published if earliest is None else min(earliest, published)
                form = raw_form.removesuffix("/A")
                if form in MATERIAL_FORMS and starts <= published < ends and published <= now:
                    if not _ACCESSION.fullmatch(accession):
                        raise ValueError("Invalid filing accession number")
                    found.append((published, accession, raw_form, MATERIAL_FORMS[form], index))
            if not found:
                if filings.get("files") and (earliest is None or earliest > starts):
                    return LookupResult.failure("window_unavailable")
                return LookupResult(status="checked_no_major_news")
        except httpx.HTTPStatusError as exc:
            retry_after = retry_after_seconds(exc.response.headers.get("retry-after"), now)
            if exc.response.status_code == 429:
                return LookupResult.failure("source_limited", retry_after)
            if exc.response.status_code in (408, 500, 502, 503, 504):
                return LookupResult.failure("temporary", retry_after)
            return LookupResult.failure("provider_error")
        except httpx.TransportError:
            return LookupResult.failure("temporary")
        except (AttributeError, KeyError, TypeError, ValueError, DigestValidationError):
            return LookupResult.failure("invalid_response")

        published, accession, form, filing_type, index = max(found)
        source = Citation(
            url=f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{accession}-index.htm",
            publisher="SEC EDGAR",
            published_at=published.isoformat(),
        )
        facts = {"form": form, "company": company, "accepted_at": published.isoformat(), "filing_type": filing_type}
        result = self.gemini.summarize_filing(ticker, report_date, facts, source, now)
        if result.status == "news_found":
            event = _filing_event(records, recent.get("reportDate"), index, published)
            return result.model_copy(update={"news_event": event})
        return result
