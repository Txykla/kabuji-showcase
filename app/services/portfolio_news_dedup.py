"""Select publishable news using the saved history within a news write transaction."""

from collections import Counter
from datetime import timezone
import json
import re
import unicodedata
from urllib.parse import urlsplit

from sqlalchemy import or_

from app.portfolio_news_database import PortfolioNewsDigest, PortfolioNewsItem
from app.schemas.portfolio_news import MAX_SYMBOLS_PER_ITEM, NO_NEW_UPDATES, parse_aware_timestamp_utc


_SEC_ACCESSION = re.compile(r"^/Archives/edgar/data/\d+/(\d{18}|\d{10}-\d{2}-\d{6})(?:/|[-.]|$)")


def _source_identity(url):
    parts = urlsplit(url)
    if parts.hostname in {"sec.gov", "www.sec.gov"}:
        accession = _SEC_ACCESSION.match(parts.path)
        if accession:
            return "sec", accession[1].replace("-", "")
    return "url", url


def _primary_url(sources):
    return sources[0]["canonical_url"]


def _source_time(source):
    value = source.get("updated_at") or source.get("published_at")
    return parse_aware_timestamp_utc(value, "source timestamp") if value else None


def _fact_key(text):
    return " ".join(unicodedata.normalize("NFKC", text or "").casefold().split()).strip(" .!?")


def _history(db, env, *, has_metadata):
    matches = []
    source_ids = {_source_identity(_primary_url(item["sources"])) for item in env.items}
    event_keys = {item["news_event"]["key"] for item in env.items if "news_event" in item}
    source_ids.update(("sec", key[4:]) for key in event_keys if re.fullmatch(r"sec:\d{18}", key))
    for kind, key in source_ids:
        if kind == "sec":
            hyphenated = f"{key[:10]}-{key[10:12]}-{key[12:]}"
            matches.extend(PortfolioNewsItem.canonical_urls_json.contains(value, autoescape=True)
                           for value in (key, hyphenated))
        else:
            matches.append(PortfolioNewsItem.canonical_urls_json.contains(json.dumps(key, ensure_ascii=False), autoescape=True))

    if has_metadata:
        for key in event_keys:
            matches.append(PortfolioNewsItem.news_event_json.contains(json.dumps(key), autoescape=True))

    columns = [
        PortfolioNewsItem.sources_json,
        PortfolioNewsItem.observed_at,
        PortfolioNewsItem.symbols_json,
        PortfolioNewsItem.summary_th,
        PortfolioNewsItem.position_index,
        PortfolioNewsDigest.report_date,
        PortfolioNewsDigest.revision,
    ]
    if has_metadata:
        columns.append(PortfolioNewsItem.news_event_json)
    rows = (
        db.query(*columns)
        .join(PortfolioNewsDigest, PortfolioNewsItem.digest_id == PortfolioNewsDigest.id)
        .filter(PortfolioNewsDigest.source == env.source, PortfolioNewsDigest.report_date != env.report_date, or_(*matches))
        .order_by(PortfolioNewsDigest.report_date.desc(), PortfolioNewsDigest.revision.desc(), PortfolioNewsItem.id.desc())
    )
    history = []
    for row in rows:
        source = json.loads(row.sources_json)[0]
        story = json.loads(row.news_event_json) if has_metadata and row.news_event_json else {}
        event = story.get("event") or {}
        time = _source_time(source) or row.observed_at
        source_id = _source_identity(source["canonical_url"])
        legacy_key = f"sec:{source_id[1]}" if source_id[0] == "sec" else None
        history.append({
            "source": source_id,
            "symbols": set(json.loads(row.symbols_json)),
            "key": event.get("key") or legacy_key,
            "facts": {_fact_key(event.get("material_fact")), _fact_key(row.summary_th)},
            "time": time if time.tzinfo else time.replace(tzinfo=timezone.utc),
            "original": story.get("previous") or {
                "report_date": row.report_date, "revision": row.revision, "position_index": row.position_index
            },
        })
    return history


def _is_new_update(item, event, source, prior, same_source, env):
    if event.get("kind") != "update" or item["claim_status"] != "reported":
        return False
    if same_source and not source["updated_at"]:
        return False
    time = _source_time(source)
    fact = _fact_key(event["material_fact"])
    return (
        time is not None and env.window_start_utc <= time < env.window_end_utc
        and time > max(row["time"] for row in prior)
        and bool(fact) and all(fact not in row["facts"] for row in prior)
    )


def _add_story(items, item):
    """Keep one card for a shared article while preserving its stock tags."""
    source_id = _source_identity(_primary_url(item["sources"]))
    event_key = (item.get("news_event") or {}).get("key")
    symbols = set(item["symbols"])
    for index, earlier in enumerate(items):
        earlier_symbols = set(earlier["symbols"])
        combined_symbols = symbols | earlier_symbols
        if len(combined_symbols) > MAX_SYMBOLS_PER_ITEM:
            continue
        same_source = _source_identity(_primary_url(earlier["sources"])) == source_id
        same_event = event_key and (earlier.get("news_event") or {}).get("key") == event_key and symbols & earlier_symbols
        if same_source or same_event:
            keep = earlier
            if item.get("previous_news") and (
                not earlier.get("previous_news") or item["updated_at"] > earlier["updated_at"]
            ):
                keep = item
            items[index] = {**keep, "symbols": sorted(combined_symbols)}
            return "same_source" if same_source else "same_event"
    items.append(item)
    return None


def filter_duplicate_news(db, env, *, has_metadata):
    if not env.items:
        return env.coverage, env.items, {}

    history = _history(db, env, has_metadata=has_metadata)
    items = []
    skipped_symbols = set()
    counts = Counter()
    for item in env.items:
        source = item["sources"][0]
        source_key = _source_identity(source["canonical_url"])
        event = item.get("news_event") or {}
        symbols = set(item["symbols"])
        matching_sources = [row for row in history if row["source"] == source_key]
        matching_events = [row for row in history if event and row["key"] == event["key"] and symbols & row["symbols"]]
        prior = matching_sources + matching_events
        if prior and _is_new_update(item, event, source, prior, matching_sources, env):
            previous = max(prior, key=lambda row: row["time"])["original"]
            item = {**item, "is_updated_news": True, "updated_at": _source_time(source).isoformat(),
                    "previous_news": previous}
        elif prior or event.get("kind") == "duplicate":
            reason = "same_source" if matching_sources else "same_event" if matching_events else "reprint"
            counts[reason] += 1
            skipped_symbols.update(symbols)
            continue

        merged_reason = _add_story(items, item)
        if merged_reason:
            counts[merged_reason] += 1

    unchanged_symbols = skipped_symbols - {symbol for item in items for symbol in item["symbols"]}
    coverage = [
        {**row, "result": NO_NEW_UPDATES} if row["symbol"] in unchanged_symbols else row
        for row in env.coverage
    ]
    return coverage, items, dict(counts)
