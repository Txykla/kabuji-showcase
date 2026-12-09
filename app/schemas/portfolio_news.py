"""Strict typed envelope validation, SSRF-hardened URL rules, and canonicalization for Portfolio News V1.

Separates untrusted external producer inputs cleanly from server-controlled metadata
(`submitter_identity`, `received_at`, `revision`, `content_hash`, `verification="agent_reported"`).
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, FrozenSet, List, Literal, Optional, Set, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


SCHEMA_VERSION = 1
FIXED_SOURCE = "personal_primary"
REPORT_TIMEZONE = "Asia/Bangkok"
BKK_TZ = ZoneInfo(REPORT_TIMEZONE)

MAX_PAYLOAD_BYTES = 256 * 1024  # 256 KiB
MAX_ITEMS = 50
MAX_SOURCES_PER_ITEM = 10
MAX_SYMBOLS_PER_ITEM = 20

MAX_IDEMPOTENCY_KEY_LEN = 128
MAX_SNAPSHOT_ID_LEN = 64
MAX_SYMBOL_LEN = 20
MAX_HEADLINE_LEN = 300
MAX_SUMMARY_TH_LEN = 1200
MAX_PORTFOLIO_CONTEXT_TH_LEN = 600
MAX_CATEGORY_LEN = 40
MAX_PUBLISHER_LEN = 120
MAX_PROVIDER_LEN = 64
MAX_MODEL_LEN = 128
MAX_ERROR_SUMMARY_LEN = 500
MAX_URL_LEN = 2048

OBSERVED_FUTURE_TOLERANCE_SECONDS = 300

ALLOWED_ENVELOPE_STATUSES = frozenset({"completed", "partial", "failed"})
NO_NEW_UPDATES = "checked_no_new_updates"
ALLOWED_COVERAGE_RESULTS = frozenset({"news_found", "checked_no_major_news", NO_NEW_UPDATES, "failed"})
ALLOWED_CLAIM_STATUSES = frozenset({"reported", "unconfirmed", "conflicting"})
SERVER_VERIFICATION = "agent_reported"
ALLOWED_PRODUCER_KINDS = frozenset({"external_agent", "manual", "gemini_v2"})

_TOP_KEYS = frozenset(
    {
        "schema_version",
        "source",
        "snapshot_id",
        "report_date",
        "report_timezone",
        "idempotency_key",
        "status",
        "producer",
        "coverage",
        "items",
    }
)
_PRODUCER_KEYS = frozenset({"kind", "provider", "model"})
_COVERAGE_KEYS = frozenset({"symbol", "result", "error_summary"})
_ITEM_KEYS = frozenset(
    {
        "symbols",
        "headline",
        "summary_th",
        "portfolio_context_th",
        "category",
        "claim_status",
        "sources",
        "observed_at",
        "updated_at",
        "news_event",
    }
)
_SOURCE_KEYS = frozenset({"url", "publisher", "published_at", "updated_at"})

_REPORT_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SNAPSHOT_ID_RE = re.compile(r"^[1-9][0-9]{0,19}$")
_SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9._-]{0,19}$")
_CATEGORY_RE = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")
_HOSTNAME_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_TLD_RE = re.compile(r"^[a-z]{2,24}$")

_FORBIDDEN_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "broadcasthost",
        "metadata",
        "metadata.google.internal",
    }
)
_FORBIDDEN_HOST_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".arpa",
    ".localdomain",
    ".lan",
    ".home",
    ".corp",
    ".intranet",
)
_TRACKING_QUERY_PREFIXES = ("utm_",)
_TRACKING_QUERY_KEYS = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "gbraid",
        "wbraid",
        "mc_cid",
        "mc_eid",
        "igshid",
        "si",
        "spm",
        "_ga",
        "_gl",
        "ref",
        "ref_src",
        "ocid",
    }
)


class DigestValidationError(ValueError):
    """Raised when a submitted news digest fails schema, time, URL, or consistency checks."""


class DigestPayloadTooLargeError(DigestValidationError):
    """Raised when a raw digest request body exceeds `MAX_PAYLOAD_BYTES`."""


class NewsEvent(BaseModel):
    """A producer's structured description of the public event behind a citation."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    key: str = Field(pattern=r"^[a-z0-9][a-z0-9:-]{0,119}$")
    kind: Literal["new", "duplicate", "update"]
    material_fact: str | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode="after")
    def require_update_fact(self):
        if self.kind == "update" and self.material_fact is None:
            raise ValueError("An update requires a specific new fact")
        return self


@dataclass(frozen=True)
class NormalizedDigestEnvelope:
    schema_version: int
    source: str
    snapshot_id: str
    snapshot_id_int: int
    report_date: str
    report_timezone: str
    window_start_utc: datetime
    window_end_utc: datetime
    idempotency_key: str
    status: str
    producer: Dict[str, Optional[str]]
    coverage: List[Dict[str, Optional[str]]]
    items: List[Dict[str, Any]]
    content_hash: str


def _reject_non_finite(token: str) -> None:
    raise DigestValidationError(f"Non-finite numeric literal '{token}' is not permitted")


def parse_json_body_strict(raw_bytes: bytes) -> Dict[str, Any]:
    """Enforce hard byte cap and parse JSON without allowing NaN/Infinity."""
    if len(raw_bytes) > MAX_PAYLOAD_BYTES:
        raise DigestPayloadTooLargeError(
            f"Payload exceeds maximum allowed size of {MAX_PAYLOAD_BYTES} bytes"
        )
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DigestValidationError("Request body must be valid UTF-8 JSON") from exc

    try:
        parsed = json.loads(text, parse_constant=_reject_non_finite)
    except DigestValidationError:
        raise
    except (json.JSONDecodeError, ValueError) as exc:
        raise DigestValidationError("Malformed JSON payload") from exc

    if not isinstance(parsed, dict):
        raise DigestValidationError("Top-level digest payload must be a JSON object")
    return parsed


def _scan_no_nonfinite(value: Any, path: str = "root") -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise DigestValidationError(f"Non-finite number at '{path}' is not permitted")
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise DigestValidationError(f"Non-string key at '{path}'")
            _scan_no_nonfinite(v, f"{path}.{k}")
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _scan_no_nonfinite(item, f"{path}[{idx}]")


def _clean_text(
    val: Any,
    field: str,
    *,
    max_len: int,
    allow_newlines: bool = False,
    required: bool = True,
) -> Optional[str]:
    if val is None:
        if required:
            raise DigestValidationError(f"Field '{field}' is required and must be a string")
        return None
    if not isinstance(val, str):
        raise DigestValidationError(f"Field '{field}' must be a string")
    clean = val.strip()
    if not clean:
        if required:
            raise DigestValidationError(f"Field '{field}' cannot be empty")
        return None
    if len(clean) > max_len:
        raise DigestValidationError(f"Field '{field}' exceeds maximum length of {max_len}")
    for ch in clean:
        code = ord(ch)
        if code == 0 or code == 127:
            raise DigestValidationError(f"Field '{field}' contains disallowed control characters")
        if code < 32:
            if allow_newlines and ch in ("\n", "\r"):
                continue
            raise DigestValidationError(f"Field '{field}' contains disallowed control characters")
    if allow_newlines:
        clean = clean.replace("\r\n", "\n").replace("\r", "\n")
    return clean


def parse_report_date_bkk(raw_date: Any) -> Tuple[date, str, datetime, datetime]:
    """Parse strict `YYYY-MM-DD` Asia/Bangkok date and derive UTC window boundaries."""
    if not isinstance(raw_date, str):
        raise DigestValidationError("Field 'report_date' must be a YYYY-MM-DD string")
    clean = raw_date.strip()
    m = _REPORT_DATE_RE.fullmatch(clean)
    if not m:
        raise DigestValidationError("Field 'report_date' must use YYYY-MM-DD format")
    try:
        day = date.fromisoformat(clean)
    except ValueError as exc:
        raise DigestValidationError("Field 'report_date' is not a valid calendar date") from exc
    if not (2000 <= day.year <= 2100):
        raise DigestValidationError("Field 'report_date' year out of supported bounds (2000..2100)")

    start_bkk = datetime(day.year, day.month, day.day, 0, 0, 0, tzinfo=BKK_TZ)
    end_bkk = start_bkk + timedelta(days=1)
    return day, clean, start_bkk.astimezone(timezone.utc), end_bkk.astimezone(timezone.utc)


def parse_aware_timestamp_utc(raw: Any, field: str) -> datetime:
    """Parse timezone-aware ISO-8601 timestamp into UTC; reject naive or malformed dates."""
    if not isinstance(raw, str):
        raise DigestValidationError(f"Timestamp field '{field}' must be an ISO-8601 string")
    clean = raw.strip()
    if not clean or ("T" not in clean and "t" not in clean) or len(clean) > 64:
        raise DigestValidationError(f"Timestamp field '{field}' must be a valid ISO-8601 datetime")
    normalized = clean[:-1] + "+00:00" if clean.endswith(("Z", "z")) else clean
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise DigestValidationError(f"Timestamp field '{field}' has invalid date or time") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise DigestValidationError(f"Timestamp field '{field}' must include an explicit timezone offset")
    utc_dt = dt.astimezone(timezone.utc)
    if not (2000 <= utc_dt.year <= 2100):
        raise DigestValidationError(f"Timestamp field '{field}' year out of supported bounds")
    return utc_dt


def validate_and_canonicalize_https_url(raw: Any, field: str = "sources.url") -> Tuple[str, str]:
    """Validate strictly HTTPS URL excluding userinfo, controls, localhost, internal hosts, and IP literals.

    Returns `(validated_url, canonical_url)` where `canonical_url` strips `#fragment` and
    tracking query params while keeping meaningful query parameters in canonical order.
    """
    if not isinstance(raw, str):
        raise DigestValidationError(f"Field '{field}' must be a string URL")
    clean = raw.strip()
    if not clean or len(clean) > MAX_URL_LEN:
        raise DigestValidationError(f"Field '{field}' must be 1-{MAX_URL_LEN} characters")
    if clean != raw or "\\" in clean or any(ord(ch) <= 32 or ord(ch) == 127 for ch in clean):
        raise DigestValidationError(f"Field '{field}' contains invalid whitespace or control characters")

    try:
        parts = urlsplit(clean)
    except ValueError as exc:
        raise DigestValidationError(f"Field '{field}' could not be parsed as URL") from exc

    if parts.scheme.lower() != "https":
        raise DigestValidationError(f"Field '{field}' must use https:// scheme")
    if "@" in parts.netloc or parts.username is not None or parts.password is not None:
        raise DigestValidationError(f"Field '{field}' must not contain URL credentials")

    try:
        port = parts.port
    except ValueError as exc:
        raise DigestValidationError(f"Field '{field}' has invalid port") from exc
    if port is not None and port != 443:
        raise DigestValidationError(f"Field '{field}' must not specify non-443 port")

    host = (parts.hostname or "").lower()
    if not host or len(host) > 253 or host.startswith(".") or host.endswith(".") or ".." in host:
        raise DigestValidationError(f"Field '{field}' has invalid hostname")
    if host in _FORBIDDEN_HOSTNAMES or any(host.endswith(sfx) for sfx in _FORBIDDEN_HOST_SUFFIXES):
        raise DigestValidationError(f"Field '{field}' targets a forbidden internal or local host")

    # Reject IPv4 / IPv6 literals cleanly (loopback, private, link-local, or raw public IP)
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        raise DigestValidationError(f"Field '{field}' must use a domain name, not an IP address literal")

    labels = host.split(".")
    if len(labels) < 2:
        raise DigestValidationError(f"Field '{field}' must have a multi-label public domain name")
    if any(not _HOSTNAME_LABEL_RE.fullmatch(lbl) for lbl in labels):
        raise DigestValidationError(f"Field '{field}' has malformed domain labels")
    if not _TLD_RE.fullmatch(labels[-1]):
        raise DigestValidationError(f"Field '{field}' must end with an alphabetic public TLD")
    if any(lbl.startswith("0x") for lbl in labels):
        raise DigestValidationError(f"Field '{field}' hostname format not permitted")

    # Preserve meaningful query params while stripping tracking noise & fragment for deduplication
    kept_query_pairs = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not any(k.lower().startswith(pfx) for pfx in _TRACKING_QUERY_PREFIXES)
        and k.lower() not in _TRACKING_QUERY_KEYS
    ]
    kept_query_pairs.sort(key=lambda kv: (kv[0], kv[1]))
    canonical_query = urlencode(kept_query_pairs, doseq=True)
    canonical_path = parts.path or "/"
    canonical_url = urlunsplit(("https", host, canonical_path, canonical_query, ""))
    return clean, canonical_url


def _reject_unknown_keys(obj: Dict[str, Any], allowed: FrozenSet[str], section: str) -> None:
    extra = set(obj.keys()) - allowed
    if extra:
        ordered = ", ".join(sorted(extra))
        raise DigestValidationError(f"Unknown property(s) in {section}: {ordered}")


def _validate_producer(raw_producer: Any) -> Dict[str, Optional[str]]:
    if not isinstance(raw_producer, dict):
        raise DigestValidationError("Field 'producer' must be an object")
    _reject_unknown_keys(raw_producer, _PRODUCER_KEYS, "producer")
    kind = _clean_text(raw_producer.get("kind"), "producer.kind", max_len=32, required=True)
    if kind not in ALLOWED_PRODUCER_KINDS:
        raise DigestValidationError(
            f"Unsupported producer.kind; allowed: {', '.join(sorted(ALLOWED_PRODUCER_KINDS))}"
        )
    provider = _clean_text(
        raw_producer.get("provider"), "producer.provider", max_len=MAX_PROVIDER_LEN, required=False
    )
    model = _clean_text(
        raw_producer.get("model"), "producer.model", max_len=MAX_MODEL_LEN, required=False
    )
    return {"kind": kind, "provider": provider, "model": model}


def validate_digest_envelope(
    payload: Any,
    *,
    snapshot_symbols: Set[str],
    received_at: Optional[datetime] = None,
) -> NormalizedDigestEnvelope:
    """Validate and normalize a raw parsed JSON digest against `snapshot_symbols` and UTC clock."""
    if not isinstance(payload, dict):
        raise DigestValidationError("Digest payload must be a JSON object")
    _scan_no_nonfinite(payload)
    _reject_unknown_keys(payload, _TOP_KEYS, "envelope")

    schema_ver = payload.get("schema_version")
    if isinstance(schema_ver, bool) or schema_ver != SCHEMA_VERSION:
        raise DigestValidationError(f"Field 'schema_version' must equal {SCHEMA_VERSION}")

    source = _clean_text(payload.get("source"), "source", max_len=32, required=True)
    if source != FIXED_SOURCE:
        raise DigestValidationError(f"Field 'source' must equal '{FIXED_SOURCE}'")

    snapshot_id = _clean_text(
        payload.get("snapshot_id"), "snapshot_id", max_len=MAX_SNAPSHOT_ID_LEN, required=True
    )
    if not _SNAPSHOT_ID_RE.fullmatch(snapshot_id):
        raise DigestValidationError("Field 'snapshot_id' must be a positive integer string")
    snapshot_id_int = int(snapshot_id)

    report_tz = _clean_text(payload.get("report_timezone"), "report_timezone", max_len=32, required=True)
    if report_tz != REPORT_TIMEZONE:
        raise DigestValidationError(f"Field 'report_timezone' must equal '{REPORT_TIMEZONE}'")

    _, report_date_str, window_start_utc, window_end_utc = parse_report_date_bkk(
        payload.get("report_date")
    )
    now_utc = (received_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if window_start_utc > now_utc:
        raise DigestValidationError("Field 'report_date' cannot be a future day in Asia/Bangkok")

    idempotency_key = _clean_text(
        payload.get("idempotency_key"), "idempotency_key", max_len=MAX_IDEMPOTENCY_KEY_LEN, required=True
    )
    if not _IDEMPOTENCY_RE.fullmatch(idempotency_key):
        raise DigestValidationError(
            "Field 'idempotency_key' must start with alphanumeric and contain only [A-Za-z0-9_.:-]"
        )

    status = _clean_text(payload.get("status"), "status", max_len=16, required=True)
    if status not in ALLOWED_ENVELOPE_STATUSES:
        raise DigestValidationError(
            f"Field 'status' must be one of: {', '.join(sorted(ALLOWED_ENVELOPE_STATUSES))}"
        )

    producer = _validate_producer(payload.get("producer"))

    raw_coverage = payload.get("coverage")
    if not isinstance(raw_coverage, list):
        raise DigestValidationError("Field 'coverage' must be an array")

    coverage_map: Dict[str, Dict[str, Optional[str]]] = {}
    for idx, cov in enumerate(raw_coverage):
        if not isinstance(cov, dict):
            raise DigestValidationError(f"coverage[{idx}] must be an object")
        _reject_unknown_keys(cov, _COVERAGE_KEYS, f"coverage[{idx}]")
        sym = _clean_text(cov.get("symbol"), f"coverage[{idx}].symbol", max_len=MAX_SYMBOL_LEN, required=True)
        sym = sym.upper()
        if not _SYMBOL_RE.fullmatch(sym):
            raise DigestValidationError(f"coverage[{idx}].symbol has invalid symbol format")
        if sym in coverage_map:
            raise DigestValidationError(f"Duplicate coverage symbol '{sym}'")
        if sym not in snapshot_symbols:
            raise DigestValidationError(
                f"coverage[{idx}].symbol '{sym}' is not held in referenced personal snapshot"
            )
        result = _clean_text(cov.get("result"), f"coverage[{idx}].result", max_len=32, required=True)
        if result not in ALLOWED_COVERAGE_RESULTS:
            raise DigestValidationError(f"coverage[{idx}].result is invalid")
        err_sum = _clean_text(
            cov.get("error_summary"),
            f"coverage[{idx}].error_summary",
            max_len=MAX_ERROR_SUMMARY_LEN,
            allow_newlines=True,
            required=False,
        )
        if result == "failed" and not err_sum:
            raise DigestValidationError(
                f"coverage[{idx}].error_summary is required when result is 'failed'"
            )
        if result != "failed" and err_sum is not None:
            raise DigestValidationError(
                f"coverage[{idx}].error_summary is only permitted when result is 'failed'"
            )
        coverage_map[sym] = {"symbol": sym, "result": result, "error_summary": err_sum}

    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        raise DigestValidationError("Field 'items' must be an array")
    if len(raw_items) > MAX_ITEMS:
        raise DigestValidationError(f"Field 'items' cannot contain more than {MAX_ITEMS} entries")

    max_observed_utc = now_utc + timedelta(seconds=OBSERVED_FUTURE_TOLERANCE_SECONDS)

    deduped_items: List[Dict[str, Any]] = []
    seen_batch_keys: Set[Tuple[FrozenSet[str], FrozenSet[str]]] = set()

    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise DigestValidationError(f"items[{idx}] must be an object")
        _reject_unknown_keys(item, _ITEM_KEYS, f"items[{idx}]")

        raw_syms = item.get("symbols")
        if not isinstance(raw_syms, list) or not raw_syms or len(raw_syms) > MAX_SYMBOLS_PER_ITEM:
            raise DigestValidationError(
                f"items[{idx}].symbols must be a non-empty array of at most {MAX_SYMBOLS_PER_ITEM} symbols"
            )
        norm_syms: List[str] = []
        for s_idx, s_val in enumerate(raw_syms):
            sym_s = _clean_text(
                s_val, f"items[{idx}].symbols[{s_idx}]", max_len=MAX_SYMBOL_LEN, required=True
            ).upper()
            if not _SYMBOL_RE.fullmatch(sym_s):
                raise DigestValidationError(f"items[{idx}].symbols[{s_idx}] has invalid symbol format")
            if sym_s not in snapshot_symbols:
                raise DigestValidationError(
                    f"items[{idx}].symbols[{s_idx}] '{sym_s}' is not held in referenced personal snapshot"
                )
            if sym_s not in norm_syms:
                norm_syms.append(sym_s)
        norm_syms.sort()

        headline = _clean_text(
            item.get("headline"), f"items[{idx}].headline", max_len=MAX_HEADLINE_LEN, required=True
        )
        summary_th = _clean_text(
            item.get("summary_th"),
            f"items[{idx}].summary_th",
            max_len=MAX_SUMMARY_TH_LEN,
            allow_newlines=True,
            required=True,
        )
        context_th = _clean_text(
            item.get("portfolio_context_th"),
            f"items[{idx}].portfolio_context_th",
            max_len=MAX_PORTFOLIO_CONTEXT_TH_LEN,
            allow_newlines=True,
            required=True,
        )
        category = _clean_text(
            item.get("category"), f"items[{idx}].category", max_len=MAX_CATEGORY_LEN, required=True
        ).lower()
        if not _CATEGORY_RE.fullmatch(category):
            raise DigestValidationError(
                f"items[{idx}].category must be lowercase alphanumeric/underscore/hyphen"
            )

        claim_status = _clean_text(
            item.get("claim_status"), f"items[{idx}].claim_status", max_len=24, required=True
        )
        if claim_status not in ALLOWED_CLAIM_STATUSES:
            raise DigestValidationError(
                f"items[{idx}].claim_status must be one of: {', '.join(sorted(ALLOWED_CLAIM_STATUSES))}"
            )

        news_event = None
        if item.get("news_event") is not None:
            try:
                news_event = NewsEvent.model_validate(item["news_event"]).model_dump()
            except ValidationError:
                raise DigestValidationError(f"items[{idx}].news_event is invalid") from None
            if news_event["material_fact"] is not None:
                news_event["material_fact"] = _clean_text(
                    news_event["material_fact"], f"items[{idx}].news_event.material_fact",
                    max_len=500, required=True,
                )

        observed_at = parse_aware_timestamp_utc(item.get("observed_at"), f"items[{idx}].observed_at")
        if observed_at > max_observed_utc:
            raise DigestValidationError(
                f"items[{idx}].observed_at cannot exceed server receive time by more than 5 minutes"
            )

        item_updated_at = (
            parse_aware_timestamp_utc(item.get("updated_at"), f"items[{idx}].updated_at")
            if item.get("updated_at") is not None
            else None
        )
        if item_updated_at is not None and item_updated_at > observed_at:
            raise DigestValidationError(
                f"items[{idx}].updated_at cannot be later than observed_at"
            )

        raw_sources = item.get("sources")
        if (
            not isinstance(raw_sources, list)
            or len(raw_sources) < 1
            or len(raw_sources) > MAX_SOURCES_PER_ITEM
        ):
            raise DigestValidationError(
                f"items[{idx}].sources must contain 1 to {MAX_SOURCES_PER_ITEM} citation entries"
            )

        norm_sources: List[Dict[str, Optional[str]]] = []
        canonical_urls: List[str] = []
        seen_item_canon_urls: Set[str] = set()
        published_times: List[datetime] = []
        updated_times: List[datetime] = []
        if item_updated_at is not None:
            updated_times.append(item_updated_at)

        for src_idx, src in enumerate(raw_sources):
            if not isinstance(src, dict):
                raise DigestValidationError(f"items[{idx}].sources[{src_idx}] must be an object")
            _reject_unknown_keys(src, _SOURCE_KEYS, f"items[{idx}].sources[{src_idx}]")
            if "published_at" not in src:
                raise DigestValidationError(
                    f"items[{idx}].sources[{src_idx}].published_at is required (use null if unknown)"
                )

            validated_url, canonical_url = validate_and_canonicalize_https_url(
                src.get("url"), f"items[{idx}].sources[{src_idx}].url"
            )
            publisher = _clean_text(
                src.get("publisher"),
                f"items[{idx}].sources[{src_idx}].publisher",
                max_len=MAX_PUBLISHER_LEN,
                required=True,
            )

            raw_pub = src.get("published_at")
            pub_dt = (
                parse_aware_timestamp_utc(raw_pub, f"items[{idx}].sources[{src_idx}].published_at")
                if raw_pub is not None
                else None
            )
            raw_src_upd = src.get("updated_at")
            src_upd_dt = (
                parse_aware_timestamp_utc(raw_src_upd, f"items[{idx}].sources[{src_idx}].updated_at")
                if raw_src_upd is not None
                else None
            )

            if pub_dt is not None:
                if pub_dt > observed_at:
                    raise DigestValidationError(
                        f"items[{idx}].sources[{src_idx}].published_at cannot exceed observed_at"
                    )
                if pub_dt >= window_end_utc:
                    raise DigestValidationError(
                        f"items[{idx}].sources[{src_idx}].published_at falls after the report_date window"
                    )
                published_times.append(pub_dt)

            if src_upd_dt is not None:
                if src_upd_dt > observed_at:
                    raise DigestValidationError(
                        f"items[{idx}].sources[{src_idx}].updated_at cannot exceed observed_at"
                    )
                if src_upd_dt >= window_end_utc:
                    raise DigestValidationError(
                        f"items[{idx}].sources[{src_idx}].updated_at falls after the report_date window"
                    )
                if pub_dt is not None and src_upd_dt < pub_dt:
                    raise DigestValidationError(
                        f"items[{idx}].sources[{src_idx}].updated_at cannot precede published_at"
                    )
                updated_times.append(src_upd_dt)

            if canonical_url not in seen_item_canon_urls:
                seen_item_canon_urls.add(canonical_url)
                canonical_urls.append(canonical_url)
                norm_sources.append(
                    {
                        "url": validated_url,
                        "canonical_url": canonical_url,
                        "publisher": publisher,
                        "published_at": pub_dt.isoformat() if pub_dt is not None else None,
                        "updated_at": src_upd_dt.isoformat() if src_upd_dt is not None else None,
                    }
                )

        if item_updated_at is not None and item_updated_at >= window_end_utc:
            raise DigestValidationError(f"items[{idx}].updated_at falls after the report_date window")

        # Validate report window membership & updated/unknown flags
        has_before_window_pub = any(dt < window_start_utc for dt in published_times)
        has_in_window_update = any(window_start_utc <= dt < window_end_utc for dt in updated_times)
        has_any_in_window_pub = any(window_start_utc <= dt < window_end_utc for dt in published_times)

        is_updated_news = False
        is_time_unknown = False
        if has_before_window_pub:
            if not has_in_window_update:
                raise DigestValidationError(
                    f"items[{idx}] has published_at before the report_date window without an in-window updated_at"
                )
            is_updated_news = True
        elif not published_times:
            if updated_times:
                if not has_in_window_update:
                    raise DigestValidationError(
                        f"items[{idx}] updated_at falls outside the report_date window"
                    )
                is_updated_news = True
            else:
                if observed_at < window_start_utc:
                    raise DigestValidationError(
                        f"items[{idx}].observed_at cannot precede report_date window when published_at is null"
                    )
                is_time_unknown = True
        else:
            if not has_any_in_window_pub:
                raise DigestValidationError(
                    f"items[{idx}] has no source timestamp inside the report_date window"
                )

        if not norm_sources:
            raise DigestValidationError(f"items[{idx}] must have at least one valid source")

        primary_pub = min(published_times) if published_times else None
        primary_upd = max(updated_times) if updated_times else None
        if primary_pub is not None and primary_upd is not None and primary_upd < primary_pub:
            raise DigestValidationError(f"items[{idx}] updated_at cannot precede published_at")

        # Within-batch deduplication strictly on (canonical_urls, symbols), never merging different URLs by headline
        canon_urls_sorted = sorted(seen_item_canon_urls)
        batch_dedup_key = (frozenset(canon_urls_sorted), frozenset(norm_syms))
        if batch_dedup_key in seen_batch_keys:
            continue
        seen_batch_keys.add(batch_dedup_key)

        deduped_items.append(
            {
                "symbols": norm_syms,
                "headline": headline,
                "summary_th": summary_th,
                "portfolio_context_th": context_th,
                "category": category,
                "claim_status": claim_status,
                "verification": SERVER_VERIFICATION,
                "is_updated_news": is_updated_news,
                "is_time_unknown": is_time_unknown,
                "published_at": primary_pub.isoformat() if primary_pub is not None else None,
                "updated_at": primary_upd.isoformat() if primary_upd is not None else None,
                "observed_at": observed_at.isoformat(),
                "sources": norm_sources,
                "canonical_urls": canon_urls_sorted,
                **({"news_event": news_event} if news_event else {}),
            }
        )

    # Validate consistency between envelope status, coverage, and items
    symbols_with_items: Set[str] = set()
    for it in deduped_items:
        for sym in it["symbols"]:
            symbols_with_items.add(sym)
            cov_entry = coverage_map.get(sym)
            if cov_entry is None or cov_entry["result"] != "news_found":
                raise DigestValidationError(
                    f"Symbol '{sym}' referenced by news item must have coverage result 'news_found'"
                )

    for sym, cov_entry in coverage_map.items():
        if cov_entry["result"] == "news_found" and sym not in symbols_with_items:
            raise DigestValidationError(
                f"Coverage marks '{sym}' as 'news_found' but no news item references '{sym}'"
            )

    failed_syms = [s for s, c in coverage_map.items() if c["result"] == "failed"]
    news_found_syms = [s for s, c in coverage_map.items() if c["result"] == "news_found"]
    missing_cov_syms = snapshot_symbols - set(coverage_map.keys())

    if status == "completed":
        if missing_cov_syms:
            raise DigestValidationError(
                "Envelope status 'completed' requires coverage for every symbol in the referenced snapshot"
            )
        if failed_syms:
            raise DigestValidationError(
                "Envelope status 'completed' cannot contain failed symbol coverage entries"
            )
    elif status == "failed":
        if deduped_items or news_found_syms:
            raise DigestValidationError(
                "Envelope status 'failed' cannot include news items or 'news_found' coverage"
            )
        if not failed_syms and snapshot_symbols and not missing_cov_syms:
            raise DigestValidationError(
                "Envelope status 'failed' cannot report all holdings as 'checked_no_major_news'"
            )

    ordered_coverage = [coverage_map[s] for s in sorted(coverage_map.keys())]

    canonical_hash_doc = {
        "schema_version": SCHEMA_VERSION,
        "source": FIXED_SOURCE,
        "snapshot_id": snapshot_id,
        "report_date": report_date_str,
        "report_timezone": REPORT_TIMEZONE,
        "status": status,
        "producer": producer,
        "coverage": ordered_coverage,
        "items": [
            {
                "symbols": it["symbols"],
                "headline": it["headline"],
                "summary_th": it["summary_th"],
                "portfolio_context_th": it["portfolio_context_th"],
                "category": it["category"],
                "claim_status": it["claim_status"],
                "is_updated_news": it["is_updated_news"],
                "is_time_unknown": it["is_time_unknown"],
                "published_at": it["published_at"],
                "updated_at": it["updated_at"],
                "observed_at": it["observed_at"],
                "sources": it["sources"],
                **({"news_event": it["news_event"]} if "news_event" in it else {}),
            }
            for it in deduped_items
        ],
    }
    content_hash = hashlib.sha256(
        json.dumps(
            canonical_hash_doc,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()

    return NormalizedDigestEnvelope(
        schema_version=SCHEMA_VERSION,
        source=FIXED_SOURCE,
        snapshot_id=snapshot_id,
        snapshot_id_int=snapshot_id_int,
        report_date=report_date_str,
        report_timezone=REPORT_TIMEZONE,
        window_start_utc=window_start_utc,
        window_end_utc=window_end_utc,
        idempotency_key=idempotency_key,
        status=status,
        producer=producer,
        coverage=ordered_coverage,
        items=deduped_items,
        content_hash=content_hash,
    )
