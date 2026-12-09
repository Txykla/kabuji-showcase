"""Portfolio News V1 digest validation, persistence, immutability, and query service.

Responsibilities:
- Read-only verification that a submitted digest binds to an existing, non-corrupt,
  non-future single-account cached personal holdings snapshot (`personal_primary`).
- Atomic, revisioned, immutable digest persistence using PostgreSQL schema `portfolio_news`
  (or translated SQLite test tables) with DB unique constraints guarding concurrent writes
  and idempotency retries.
- Strictly read-only daily query & coverage reconstruction (`not_checked` vs `checked_no_major_news`).
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer, joinedload

from app.portfolio_news_database import (
    PortfolioNewsCoverage,
    PortfolioNewsDigest,
    PortfolioNewsItem,
    ensure_news_session_bind,
    portfolio_news_has_dedup_metadata,
)
from app.schemas.portfolio_news import (
    FIXED_SOURCE,
    REPORT_TIMEZONE,
    SERVER_VERIFICATION,
    DigestValidationError,
    parse_report_date_bkk,
    validate_digest_envelope,
)
from app.services.portfolio_news_auth import NewsPrincipal
from app.services.portfolio_news_dedup import filter_duplicate_news
from app.services.portfolio_news_holdings import (
    PORTFOLIO_NEWS_SOURCE_KIND,
    get_cached_personal_holdings,
    get_personal_holdings_for_snapshot,
)


_SQLITE_WRITE_LOCK = threading.RLock()
MAX_REVISION_RACE_RETRIES = 6


class DigestConflictError(Exception):
    """Raised when an idempotency_key is reused with differing digest content (HTTP 409)."""


class DigestNotFoundError(LookupError):
    """Raised when a requested digest revision does not exist (HTTP 404)."""


class HoldingsSnapshotInvalidError(ValueError):
    """Raised when the referenced personal holdings snapshot is missing, ambiguous, corrupt, or future."""


def _aware_iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).isoformat()
    return dt.astimezone(timezone.utc).isoformat()


def _parse_dt_or_none(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    s = raw.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _serialize_item_row(row: PortfolioNewsItem, *, has_metadata: bool) -> Dict[str, Any]:
    result = {
        "position_index": int(row.position_index),
        "symbols": json.loads(row.symbols_json),
        "headline": row.headline,
        "summary_th": row.summary_th,
        "portfolio_context_th": row.portfolio_context_th,
        "category": row.category,
        "claim_status": row.claim_status,
        "verification": row.verification or SERVER_VERIFICATION,
        "is_updated_news": bool(row.is_updated_news),
        "is_time_unknown": bool(row.is_time_unknown),
        "published_at": _aware_iso(row.published_at),
        "updated_at": _aware_iso(row.updated_at),
        "observed_at": _aware_iso(row.observed_at),
        "sources": json.loads(row.sources_json),
        "canonical_urls": json.loads(row.canonical_urls_json),
    }
    if has_metadata and row.news_event_json:
        story = json.loads(row.news_event_json)
        result["news_event"] = story["event"]
        if story["previous"]:
            result["previous_news"] = story["previous"]
    return result


def _serialize_digest_meta(
    row: PortfolioNewsDigest,
    *,
    latest_snapshot_id: Optional[str],
) -> Dict[str, Any]:
    return {
        "id": int(row.id),
        "source": row.source,
        "source_kind": PORTFOLIO_NEWS_SOURCE_KIND,
        "report_date": row.report_date,
        "report_timezone": row.report_timezone,
        "window_start_utc": _aware_iso(row.window_start_utc),
        "window_end_utc": _aware_iso(row.window_end_utc),
        "snapshot_id": row.snapshot_id,
        "holdings_snapshot_as_of": _aware_iso(row.holdings_snapshot_as_of),
        "matches_latest_snapshot": (
            latest_snapshot_id is not None and str(row.snapshot_id) == str(latest_snapshot_id)
        ),
        "latest_snapshot_id": latest_snapshot_id,
        "idempotency_key": row.idempotency_key,
        "revision": int(row.revision),
        "status": row.status,
        "producer": {
            "kind": row.producer_kind,
            "provider": row.producer_provider,
            "model": row.producer_model,
            "unverified_client_metadata": True,
        },
        "submitter_identity": row.submitter_identity,
        "verification": SERVER_VERIFICATION,
        "content_hash": row.content_hash,
        "received_at": _aware_iso(row.received_at),
    }


def _serialize_full_digest(
    db: Session,
    digest_row: PortfolioNewsDigest,
    *,
    latest_holdings: Dict[str, Any],
    has_metadata: bool,
    revisions: Optional[List[PortfolioNewsDigest]] = None,
    idempotent_replay: bool = False,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    latest_snapshot_id = latest_holdings.get("snapshot_id")
    latest_symbols = {
        p["symbol"] for p in (latest_holdings.get("positions") or []) if p.get("symbol")
    }

    # Lookup referenced snapshot symbols (if still retained in DB) to reconstruct unsubmitted `not_checked` gaps
    ref_symbols: List[str] = []
    try:
        snap_int = int(digest_row.snapshot_id)
    except (TypeError, ValueError):
        snap_int = None

    if snap_int is not None:
        ref_snap = get_personal_holdings_for_snapshot(db, snap_int, now=now_utc)
        if ref_snap is not None and ref_snap.get("state") in ("ready", "empty_holdings"):
            ref_symbols = [
                p["symbol"] for p in (ref_snap.get("positions") or []) if p.get("symbol")
            ]

    cov_by_symbol: Dict[str, PortfolioNewsCoverage] = {
        c.symbol: c for c in (digest_row.coverage_rows or [])
    }
    ordered_symbols = sorted(set(cov_by_symbol.keys()) | set(ref_symbols))

    coverage_out: List[Dict[str, Any]] = []
    for sym in ordered_symbols:
        row = cov_by_symbol.get(sym)
        if row is not None:
            coverage_out.append(
                {
                    "symbol": sym,
                    "result": row.result,
                    "error_summary": row.error_summary,
                    "in_digest": True,
                    "in_digest_snapshot": sym in ref_symbols if ref_symbols else True,
                    "in_latest_snapshot": sym in latest_symbols,
                }
            )
        else:
            coverage_out.append(
                {
                    "symbol": sym,
                    "result": "not_checked",
                    "error_summary": None,
                    "in_digest": False,
                    "in_digest_snapshot": True,
                    "in_latest_snapshot": sym in latest_symbols,
                }
            )

    items_out = [_serialize_item_row(it, has_metadata=has_metadata) for it in (digest_row.item_rows or [])]
    rev_rows = revisions if revisions is not None else [digest_row]
    revisions_out = [
        {
            "revision": int(r.revision),
            "idempotency_key": r.idempotency_key,
            "status": r.status,
            "snapshot_id": r.snapshot_id,
            "received_at": _aware_iso(r.received_at),
            "content_hash": r.content_hash,
            "submitter_identity": r.submitter_identity,
            "producer": {
                "kind": r.producer_kind,
                "provider": r.producer_provider,
                "model": r.producer_model,
                "unverified_client_metadata": True,
            },
        }
        for r in rev_rows
    ]

    meta = _serialize_digest_meta(digest_row, latest_snapshot_id=latest_snapshot_id)
    new_symbols_since_digest = sorted(latest_symbols - set(ordered_symbols))
    counts = digest_row.duplicate_counts_json if has_metadata else None
    duplicate_reasons = json.loads(counts) if counts else {}

    return {
        "source": FIXED_SOURCE,
        "source_kind": PORTFOLIO_NEWS_SOURCE_KIND,
        "report_date": digest_row.report_date,
        "report_timezone": digest_row.report_timezone,
        "window_start_utc": _aware_iso(digest_row.window_start_utc),
        "window_end_utc": _aware_iso(digest_row.window_end_utc),
        "status": digest_row.status,
        "has_digest": True,
        "idempotent_replay": idempotent_replay,
        "verification": SERVER_VERIFICATION,
        "digest": meta,
        "revisions": revisions_out,
        "coverage": coverage_out,
        "items": items_out,
        "duplicates_skipped": sum(duplicate_reasons.values()),
        "duplicate_reasons": duplicate_reasons,
        "new_symbols_in_latest_snapshot": new_symbols_since_digest,
        "holdings_status": {
            "source": latest_holdings.get("source"),
            "source_kind": latest_holdings.get("source_kind"),
            "state": latest_holdings.get("state"),
            "freshness": latest_holdings.get("freshness"),
            "reason": latest_holdings.get("reason"),
            "snapshot_id": latest_holdings.get("snapshot_id"),
            "holdings_as_of": latest_holdings.get("holdings_as_of"),
            "age_hours": latest_holdings.get("age_hours"),
            "stale_threshold_hours": latest_holdings.get("stale_threshold_hours"),
            "positions": latest_holdings.get("positions", []),
            "summary": latest_holdings.get("summary"),
        },
    }


def _digests_with_items(db: Session, *, has_metadata: bool):
    query = db.query(PortfolioNewsDigest)
    items = joinedload(PortfolioNewsDigest.item_rows)
    if not has_metadata:
        query = query.options(defer(PortfolioNewsDigest.duplicate_counts_json))
        items = items.defer(PortfolioNewsItem.news_event_json)
    return query.options(joinedload(PortfolioNewsDigest.coverage_rows), items)


def _load_digest_by_key(
    db: Session,
    *,
    source: str,
    report_date: str,
    idempotency_key: str,
    has_metadata: bool,
) -> Optional[PortfolioNewsDigest]:
    return (
        _digests_with_items(db, has_metadata=has_metadata)
        .filter(
            PortfolioNewsDigest.source == source,
            PortfolioNewsDigest.report_date == report_date,
            PortfolioNewsDigest.idempotency_key == idempotency_key,
        )
        .first()
    )


def _list_revisions_for_date(
    db: Session,
    *,
    source: str,
    report_date: str,
) -> List[PortfolioNewsDigest]:
    return (
        db.query(PortfolioNewsDigest)
        .options(defer(PortfolioNewsDigest.duplicate_counts_json))
        .filter(
            PortfolioNewsDigest.source == source,
            PortfolioNewsDigest.report_date == report_date,
        )
        .order_by(PortfolioNewsDigest.revision.desc(), PortfolioNewsDigest.id.desc())
        .all()
    )


def _submit_digest_once(
    db: Session,
    *,
    principal: NewsPrincipal,
    env: Any,
    snap_as_of_dt: Optional[datetime],
    received_dt: datetime,
    latest_holdings: Dict[str, Any],
) -> Tuple[Dict[str, Any], bool]:
    for _attempt in range(MAX_REVISION_RACE_RETRIES):
        # Serialize all publication dates for this source while checking history.
        if db.get_bind().dialect.name == "postgresql":
            db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
                {"scope": f"portfolio_news:{env.source}"},
            )
        has_metadata = portfolio_news_has_dedup_metadata(db)
        existing = _load_digest_by_key(
            db,
            source=env.source,
            report_date=env.report_date,
            idempotency_key=env.idempotency_key,
            has_metadata=has_metadata,
        )
        if existing is not None:
            if existing.content_hash != env.content_hash:
                raise DigestConflictError(
                    "Conflict: idempotency_key was already submitted with different digest content"
                )
            revs = _list_revisions_for_date(db, source=env.source, report_date=env.report_date)
            return (
                _serialize_full_digest(
                    db,
                    existing,
                    latest_holdings=latest_holdings,
                    has_metadata=has_metadata,
                    revisions=revs,
                    idempotent_replay=True,
                    now_utc=received_dt,
                ),
                False,
            )

        coverage, items, duplicate_reasons = filter_duplicate_news(db, env, has_metadata=has_metadata)
        max_rev = (
            db.query(func.max(PortfolioNewsDigest.revision))
            .filter(
                PortfolioNewsDigest.source == env.source,
                PortfolioNewsDigest.report_date == env.report_date,
            )
            .scalar()
        )
        next_rev = int(max_rev or 0) + 1

        digest_data = dict(
            source=env.source,
            report_date=env.report_date,
            report_timezone=env.report_timezone,
            window_start_utc=env.window_start_utc,
            window_end_utc=env.window_end_utc,
            snapshot_id=env.snapshot_id,
            holdings_snapshot_as_of=snap_as_of_dt,
            idempotency_key=env.idempotency_key,
            revision=next_rev,
            status=env.status,
            producer_kind=env.producer["kind"],
            producer_provider=env.producer["provider"],
            producer_model=env.producer["model"],
            submitter_identity=principal.submitter_identity,
            content_hash=env.content_hash,
            received_at=received_dt,
        )
        if has_metadata:
            digest_data["duplicate_counts_json"] = json.dumps(duplicate_reasons) if duplicate_reasons else None
        try:
            # Explicit column lists also let an existing schema accept reports before the upgrade.
            insert_result = db.execute(PortfolioNewsDigest.__table__.insert().values(**digest_data))
            digest_id = insert_result.inserted_primary_key[0]

            for cov in coverage:
                db.add(
                    PortfolioNewsCoverage(
                        digest_id=digest_id,
                        symbol=cov["symbol"],
                        result=cov["result"],
                        error_summary=cov["error_summary"],
                    )
                )

            item_rows = []
            for idx, item in enumerate(items):
                row = dict(
                    digest_id=digest_id,
                    position_index=idx,
                    symbols_json=json.dumps(item["symbols"], ensure_ascii=False),
                    headline=item["headline"],
                    summary_th=item["summary_th"],
                    portfolio_context_th=item["portfolio_context_th"],
                    category=item["category"],
                    claim_status=item["claim_status"],
                    verification=item["verification"],
                    is_updated_news=bool(item["is_updated_news"]),
                    is_time_unknown=bool(item["is_time_unknown"]),
                    published_at=_parse_dt_or_none(item["published_at"]),
                    updated_at=_parse_dt_or_none(item["updated_at"]),
                    observed_at=_parse_dt_or_none(item["observed_at"]),
                    sources_json=json.dumps(item["sources"], ensure_ascii=False),
                    canonical_urls_json=json.dumps(item["canonical_urls"], ensure_ascii=False),
                )
                if has_metadata:
                    story = {"event": item["news_event"], "previous": item.get("previous_news")} if "news_event" in item else None
                    row["news_event_json"] = json.dumps(story, ensure_ascii=False) if story else None
                item_rows.append(row)
            if item_rows:
                db.execute(PortfolioNewsItem.__table__.insert(), item_rows)

            db.commit()
        except IntegrityError:
            db.rollback()
            # Reacquire the lock and check the winner's saved report and history.
            continue
        except Exception:
            db.rollback()
            raise

        created_row = _load_digest_by_key(
            db,
            source=env.source,
            report_date=env.report_date,
            idempotency_key=env.idempotency_key,
            has_metadata=has_metadata,
        )
        revs = _list_revisions_for_date(db, source=env.source, report_date=env.report_date)
        response = _serialize_full_digest(
            db,
            created_row,
            latest_holdings=latest_holdings,
            has_metadata=has_metadata,
            revisions=revs,
            idempotent_replay=False,
            now_utc=received_dt,
        )
        if not has_metadata:
            response["duplicates_skipped"] = sum(duplicate_reasons.values())
            response["duplicate_reasons"] = duplicate_reasons
        return response, True

    raise DigestConflictError("Unable to allocate unique digest revision due to concurrent submissions")


def submit_digest(
    db: Session,
    *,
    principal: NewsPrincipal,
    payload: Any,
    received_at: Optional[datetime] = None,
    stale_after_hours: Optional[float] = None,
) -> Tuple[Dict[str, Any], bool]:
    """Validate and atomically store an immutable daily portfolio news digest revision.

    Returns `(serialized_digest_response, created_new_bool)`.
    """
    ensure_news_session_bind(db)
    if not isinstance(payload, dict):
        raise DigestValidationError("Digest payload must be a JSON object")

    raw_source = payload.get("source")
    if raw_source != FIXED_SOURCE:
        raise DigestValidationError(f"Field 'source' must equal '{FIXED_SOURCE}'")

    raw_snap_id = payload.get("snapshot_id")
    if not isinstance(raw_snap_id, str) or not raw_snap_id.strip().isdigit() or int(raw_snap_id.strip()) <= 0:
        raise DigestValidationError("Field 'snapshot_id' must be a positive integer string")
    snap_id_int = int(raw_snap_id.strip())

    server_now = (
        received_at.astimezone(timezone.utc)
        if received_at is not None
        else datetime.now(timezone.utc)
    )

    snap_info = get_personal_holdings_for_snapshot(
        db,
        snap_id_int,
        now=server_now,
        stale_after_hours=stale_after_hours,
    )
    if snap_info is None:
        raise HoldingsSnapshotInvalidError(
            f"Referenced personal snapshot '{snap_id_int}' does not exist"
        )
    if snap_info["state"] == "holdings_unavailable":
        reason = snap_info.get("reason") or "holdings_unavailable"
        raise HoldingsSnapshotInvalidError(
            f"Referenced personal snapshot '{snap_id_int}' cannot be used ({reason})"
        )

    snapshot_symbols = {
        p["symbol"] for p in (snap_info.get("positions") or []) if p.get("symbol")
    }
    normalized = validate_digest_envelope(
        payload,
        snapshot_symbols=snapshot_symbols,
        received_at=server_now,
    )

    snap_as_of_dt = _parse_dt_or_none(snap_info.get("holdings_as_of"))
    latest_holdings = get_cached_personal_holdings(
        db,
        now=server_now,
        stale_after_hours=stale_after_hours,
    )

    if db.get_bind().dialect.name == "sqlite":
        with _SQLITE_WRITE_LOCK:
            return _submit_digest_once(
                db,
                principal=principal,
                env=normalized,
                snap_as_of_dt=snap_as_of_dt,
                received_dt=server_now,
                latest_holdings=latest_holdings,
            )

    return _submit_digest_once(
        db,
        principal=principal,
        env=normalized,
        snap_as_of_dt=snap_as_of_dt,
        received_dt=server_now,
        latest_holdings=latest_holdings,
    )


def get_digest_for_date(
    db: Session,
    *,
    report_date_str: Optional[str] = None,
    revision: Optional[int] = None,
    now: Optional[datetime] = None,
    stale_after_hours: Optional[float] = None,
) -> Dict[str, Any]:
    """Read-only lookup for daily portfolio news digest + coverage + source snapshot freshness.

    Performs ZERO SQL writes or synthetic sample creation.
    """
    ensure_news_session_bind(db)
    now_utc = (
        now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
    )
    if report_date_str is None:
        from app.schemas.portfolio_news import BKK_TZ
        target_date_str = now_utc.astimezone(BKK_TZ).date().isoformat()
    else:
        target_date_str = report_date_str

    _, clean_date, window_start_utc, window_end_utc = parse_report_date_bkk(target_date_str)
    has_metadata = portfolio_news_has_dedup_metadata(db)

    latest_holdings = get_cached_personal_holdings(
        db,
        now=now_utc,
        stale_after_hours=stale_after_hours,
    )
    revs = _list_revisions_for_date(db, source=FIXED_SOURCE, report_date=clean_date)

    if revision is not None:
        if isinstance(revision, bool) or not isinstance(revision, int) or revision <= 0:
            raise DigestValidationError("Query parameter 'revision' must be a positive integer")
        selected = (
            _digests_with_items(db, has_metadata=has_metadata)
            .filter(
                PortfolioNewsDigest.source == FIXED_SOURCE,
                PortfolioNewsDigest.report_date == clean_date,
                PortfolioNewsDigest.revision == revision,
            )
            .first()
        )
        if selected is None:
            raise DigestNotFoundError(
                f"Portfolio news digest revision {revision} for {clean_date} was not found"
            )
        return _serialize_full_digest(
            db,
            selected,
            latest_holdings=latest_holdings,
            has_metadata=has_metadata,
            revisions=revs,
            idempotent_replay=False,
            now_utc=now_utc,
        )

    if revs:
        latest_rev = (
            _digests_with_items(db, has_metadata=has_metadata)
            .filter(PortfolioNewsDigest.id == revs[0].id)
            .one()
        )
        return _serialize_full_digest(
            db,
            latest_rev,
            latest_holdings=latest_holdings,
            has_metadata=has_metadata,
            revisions=revs,
            idempotent_replay=False,
            now_utc=now_utc,
        )

    # No digest exists yet for this date -> explicit `not_checked` status, zero writes
    latest_positions = latest_holdings.get("positions") or []
    coverage_default = [
        {
            "symbol": pos["symbol"],
            "result": "not_checked",
            "error_summary": None,
            "in_digest": False,
            "in_digest_snapshot": False,
            "in_latest_snapshot": True,
        }
        for pos in sorted(latest_positions, key=lambda p: p["symbol"])
    ]

    return {
        "source": FIXED_SOURCE,
        "source_kind": PORTFOLIO_NEWS_SOURCE_KIND,
        "report_date": clean_date,
        "report_timezone": REPORT_TIMEZONE,
        "window_start_utc": window_start_utc.isoformat(),
        "window_end_utc": window_end_utc.isoformat(),
        "status": "not_checked",
        "has_digest": False,
        "idempotent_replay": False,
        "verification": SERVER_VERIFICATION,
        "digest": None,
        "revisions": [],
        "coverage": coverage_default,
        "items": [],
        "new_symbols_in_latest_snapshot": sorted(
            {p["symbol"] for p in latest_positions if p.get("symbol")}
        ),
        "holdings_status": {
            "source": latest_holdings.get("source"),
            "source_kind": latest_holdings.get("source_kind"),
            "state": latest_holdings.get("state"),
            "freshness": latest_holdings.get("freshness"),
            "reason": latest_holdings.get("reason"),
            "snapshot_id": latest_holdings.get("snapshot_id"),
            "holdings_as_of": latest_holdings.get("holdings_as_of"),
            "age_hours": latest_holdings.get("age_hours"),
            "stale_threshold_hours": latest_holdings.get("stale_threshold_hours"),
            "positions": latest_positions,
            "summary": latest_holdings.get("summary"),
        },
    }
