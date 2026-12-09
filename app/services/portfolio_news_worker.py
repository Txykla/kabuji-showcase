"""Collect one Bangkok day of cited news and publish through the existing API."""

import asyncio
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import re

from app.schemas.portfolio_news import (
    BKK_TZ,
    FIXED_SOURCE,
    MAX_ITEMS,
    MAX_PAYLOAD_BYTES,
    NO_NEW_UPDATES,
    REPORT_TIMEZONE,
    SCHEMA_VERSION,
    DigestValidationError,
    parse_aware_timestamp_utc,
    parse_report_date_bkk,
    validate_digest_envelope,
)
from app.services.portfolio_news_delivery import DeliveryError
from app.services.portfolio_news_lookup import ERROR_MESSAGES, LookupResult, TICKER_PATTERN


PENDING = "pending.json"
COOLDOWN = "cooldown.json"
_WIRE_ITEM_FIELDS = (
    "symbols", "headline", "summary_th", "portfolio_context_th", "category", "claim_status",
    "observed_at", "updated_at", "news_event",
)
_WIRE_SOURCE_FIELDS = ("url", "publisher", "published_at", "updated_at")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def latest_closed_day(now: datetime) -> str:
    return (now.astimezone(BKK_TZ).date() - timedelta(days=1)).isoformat()


def _snapshot(holdings: dict) -> tuple[str, set[str]]:
    try:
        snapshot_id = holdings["snapshot_id"]
        positions = holdings["positions"]
        if holdings["source"] != FIXED_SOURCE or not isinstance(positions, list):
            raise ValueError
        if not isinstance(snapshot_id, str) or re.fullmatch(r"[1-9][0-9]{0,19}", snapshot_id) is None:
            raise ValueError
        symbols = {position["symbol"] for position in positions}
        if not symbols or any(re.fullmatch(TICKER_PATTERN, symbol) is None for symbol in symbols):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise DeliveryError("News API returned invalid holdings") from None
    return snapshot_id, symbols


def _digest_meta(data: dict, day: str) -> dict | None:
    if data.get("source") != FIXED_SOURCE or data.get("report_date") != day:
        raise DeliveryError("News API returned a different report scope")
    if data.get("has_digest") is False and data.get("status") == "not_checked":
        return None
    meta = data.get("digest")
    if data.get("has_digest") is True and isinstance(meta, dict) and isinstance(meta.get("idempotency_key"), str):
        return meta
    raise DeliveryError("News API returned an invalid report state")


def _matches_producer(meta: dict, producer: dict) -> bool:
    recorded = meta.get("producer")
    return isinstance(recorded, dict) and all(recorded.get(key) == value for key, value in producer.items())


def _wire_item(item: dict) -> dict:
    result = {key: item[key] for key in _WIRE_ITEM_FIELDS if key in item}
    result["sources"] = [
        {key: source[key] for key in _WIRE_SOURCE_FIELDS if key in source} for source in item["sources"]
    ]
    return result


def _cached_results(previous: dict, symbols: set[str]) -> tuple[dict, list[dict]]:
    """Reuse successful lookups from the same producer and day, even after holdings sync."""
    items = []
    for item in previous.get("items", []):
        retained = symbols.intersection(item["symbols"])
        if retained:
            items.append({**_wire_item(item), "symbols": sorted(retained)})
    item_symbols = {symbol for item in items for symbol in item["symbols"]}
    covered = {
        row["symbol"]: {"symbol": row["symbol"], "result": row["result"]}
        for row in previous.get("coverage", []) if row["symbol"] in symbols
        and (row["result"] in {"checked_no_major_news", NO_NEW_UPDATES}
             or (row["result"] == "news_found" and row["symbol"] in item_symbols))
    }
    return covered, [item for item in items if all(symbol in covered for symbol in item["symbols"])]


def _status(coverage: dict) -> str:
    failures = sum(row["result"] == "failed" for row in coverage.values())
    if failures == 0:
        return "completed"
    return "failed" if failures == len(coverage) else "partial"


def _envelope(day, snapshot_id, producer, coverage, items) -> dict:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "source": FIXED_SOURCE,
        "snapshot_id": snapshot_id,
        "report_date": day,
        "report_timezone": REPORT_TIMEZONE,
        "status": _status(coverage),
        "producer": producer,
        "coverage": [coverage[symbol] for symbol in sorted(coverage)],
        "items": sorted(items, key=lambda item: item["symbols"]),
    }
    fingerprint = sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    payload["idempotency_key"] = f"gemini-v2:{day}:{fingerprint}"
    return payload


def _failed(symbol: str, error: str) -> dict:
    return {"symbol": symbol, "result": "failed", "error_summary": ERROR_MESSAGES[error]}


def _item_from_result(result, symbol, now, day, snapshot_id, producer) -> dict:
    item = {
        **result.brief.model_dump(),
        "symbols": [symbol],
        "observed_at": now.isoformat(),
        "sources": [source.model_dump(exclude_none=True) for source in result.sources],
    }
    if result.news_event:
        item["news_event"] = result.news_event.model_dump()
    _, _, starts, ends = parse_report_date_bkk(day)
    timestamps = [source.get("updated_at") or source.get("published_at") for source in item["sources"]]
    dates = [parse_aware_timestamp_utc(value, "citation timestamp") for value in timestamps if value]
    if not dates or any(not starts <= date < ends or date > now for date in dates):
        raise DigestValidationError("Cited item has no verified in-window timestamp")
    envelope = _envelope(day, snapshot_id, producer, {symbol: {"symbol": symbol, "result": "news_found"}}, [item])
    validate_digest_envelope(envelope, snapshot_symbols={symbol}, received_at=now)
    return item


def _stored_result(data):
    return {
        "outcome": "stored",
        "published": len(data.get("items") or []),
        "duplicates_skipped": data.get("duplicates_skipped", 0),
        "duplicate_reasons": data.get("duplicate_reasons") or {},
    }


async def _deliver(api, state, pending, producer, now) -> dict:
    """Recover a lost POST without replacing a more recent report from another publisher."""
    try:
        payload = pending["payload"]
        day = payload["report_date"]
        expected_key = pending["base_key"]
        own_key = payload["idempotency_key"]
        if payload["producer"] != producer:
            raise ValueError
        coverage_symbols = {row["symbol"] for row in payload["coverage"]}
        validate_digest_envelope(payload, snapshot_symbols=coverage_symbols, received_at=now)
    except (KeyError, TypeError, ValueError):
        raise DeliveryError("Pending report is incompatible with the current worker configuration") from None

    current = await api.digest(day)
    meta = _digest_meta(current, day)
    remote_key = meta.get("idempotency_key") if meta else None
    if remote_key == own_key:
        state.clear(PENDING)
        return _stored_result(current)
    if any(row.get("idempotency_key") == own_key for row in current.get("revisions", [])):
        state.clear(PENDING)
        return {"outcome": "stored"}
    if remote_key != expected_key:
        state.clear(PENDING)
        return {"outcome": "newer_report_preserved"}
    data = await api.submit(payload)
    stored = _digest_meta(data, day)
    if not stored or stored.get("idempotency_key") != own_key or stored.get("snapshot_id") != payload["snapshot_id"]:
        raise DeliveryError("News API did not confirm the submitted report")
    state.clear(PENDING)
    return _stored_result(data)


async def collect_day(
    api, state, lookup, day: str, producer: dict, *, max_calls=40, spacing=2.0,
    clock=utc_now, sleep=asyncio.sleep,
) -> dict:
    now = clock()
    _, day, _, ends = parse_report_date_bkk(day)
    if ends > now:
        raise DigestValidationError("Report day must already be complete in Asia/Bangkok")
    if not 1 <= max_calls <= 100 or not 0 <= spacing <= 60:
        raise ValueError("Invalid news call budget")
    stats = {"report_date": day, "calls": 0, "cached": 0}

    pending = state.read(PENDING)
    if pending:
        delivery = await _deliver(api, state, pending, producer, now)
        if pending["payload"]["report_date"] == day:
            return {**stats, **delivery, "status": pending["payload"]["status"]}

    holdings = await api.holdings()
    if holdings.get("source") != FIXED_SOURCE or holdings.get("freshness") != "fresh" or holdings.get("state") != "ready":
        skipped = "empty_holdings" if holdings.get("state") == "empty_holdings" else "holdings_unavailable"
        return {**stats, "outcome": skipped}
    snapshot_id, symbols = _snapshot(holdings)
    previous = await api.digest(day)
    meta = _digest_meta(previous, day)
    if meta and not _matches_producer(meta, producer):
        return {**stats, "outcome": "other_producer_preserved"}
    coverage, items = _cached_results(previous, symbols) if meta else ({}, [])
    stats["cached"] = len(coverage)
    if meta and meta.get("snapshot_id") == snapshot_id and meta.get("status") == "completed" and coverage.keys() == symbols:
        return {**stats, "outcome": "already_stored", "status": "completed"}

    cooldown = state.read(COOLDOWN)
    if cooldown:
        retry_at = parse_aware_timestamp_utc(cooldown["retry_not_before"], "retry_not_before")
        if retry_at > now:
            return {**stats, "outcome": "quota_cooldown", "retry_not_before": retry_at.isoformat()}
    if cooldown:
        state.clear(COOLDOWN)

    stopped_by = None
    for symbol in sorted(symbols - coverage.keys()):
        if stopped_by:
            coverage[symbol] = _failed(symbol, stopped_by)
            continue
        if stats["calls"] == max_calls or len(items) == MAX_ITEMS:
            coverage[symbol] = _failed(symbol, "call_budget")
            continue
        if stats["calls"]:
            await sleep(spacing)
        result = await lookup(symbol, day)
        stats["calls"] += 1
        if (result.error == "temporary" and stats["calls"] < max_calls
                and (result.retry_after is None or result.retry_after <= 30)):
            await sleep(max(2.0, spacing, result.retry_after or 0))
            result = await lookup(symbol, day)
            stats["calls"] += 1

        if result.error in ("rate_limited", "source_limited"):
            stopped_by = result.error
            cooldown = {"retry_not_before": (clock() + timedelta(seconds=max(60, result.retry_after or 900))).isoformat()}
            state.write(COOLDOWN, cooldown)
        elif result.error in ("mcp_unavailable", "provider_error"):
            stopped_by = result.error
        if result.status == "news_found":
            try:
                items.append(_item_from_result(result, symbol, clock(), day, snapshot_id, producer))
            except DigestValidationError:
                result = LookupResult.failure("invalid_response")
        coverage[symbol] = _failed(symbol, result.error) if result.status == "failed" else {"symbol": symbol, "result": result.status}

    stats["status"] = _status(coverage)
    stats["found"] = len(items)
    stats["failed"] = sum(row["result"] == "failed" for row in coverage.values())
    rate_limited = stopped_by in ("rate_limited", "source_limited")
    if meta and rate_limited:
        return {**stats, "outcome": "quota_previous_report_preserved", **cooldown}
    if meta and stats["failed"] and (
        meta.get("status") == "completed" or len(coverage) - stats["failed"] == stats["cached"]
    ):
        return {**stats, "outcome": "previous_report_preserved"}

    payload = _envelope(day, snapshot_id, producer, coverage, items)
    validate_digest_envelope(payload, snapshot_symbols=symbols, received_at=clock())
    if len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()) > MAX_PAYLOAD_BYTES:
        raise DeliveryError("Validated portfolio news digest exceeds the size limit")
    pending = {"payload": payload, "base_key": meta.get("idempotency_key") if meta else None}
    state.write(PENDING, pending)
    delivery = await _deliver(api, state, pending, producer, clock())
    result = {**stats, **delivery, "quota_limited": rate_limited}
    if rate_limited:
        result.update(cooldown)
    return result
