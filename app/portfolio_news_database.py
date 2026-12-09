"""Isolated persistence schema for Portfolio News V1 (`portfolio_news`).

Keeps `app/database.py` (and its frozen public/beta backup schemas) completely untouched.
On PostgreSQL, all tables live inside schema `portfolio_news`.
On SQLite (unit/isolated tests), `schema_translate_map={"portfolio_news": None}` is applied
strictly on dedicated binds/connections without mutating the global `engine` execution options.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    inspect,
    text,
)
from sqlalchemy.orm import Session, declarative_base, relationship, sessionmaker

from app.database import engine, utc_now
from app.schemas.portfolio_news import NewsEvent, parse_report_date_bkk


PORTFOLIO_NEWS_SCHEMA = "portfolio_news"
EXPORT_FORMAT_VERSION = 1
EXPORT_KIND = "portfolio_news_export"
EXPORT_SCHEMA_VERSION = 2
EXPORT_TABLE_NAMES = (
    "portfolio_news_digests",
    "portfolio_news_coverage",
    "portfolio_news_items",
)
ALL_NEWS_TABLE_NAMES = (
    "portfolio_news_access_tokens",
    *EXPORT_TABLE_NAMES,
)
NEWS_ADDITIVE_COLUMNS = (
    ("portfolio_news_digests", "duplicate_counts_json"),
    ("portfolio_news_items", "news_event_json"),
)

PortfolioNewsBase = declarative_base(metadata=MetaData(schema=PORTFOLIO_NEWS_SCHEMA))


class PortfolioNewsAccessToken(PortfolioNewsBase):
    """Scoped, revocable capability tokens for external news agents (`pn_` prefix).

    Stores SHA-256 hashes only — never plaintext tokens.
    """

    __tablename__ = "portfolio_news_access_tokens"
    __table_args__ = {"schema": PORTFOLIO_NEWS_SCHEMA}

    token_id = Column(String(64), primary_key=True)
    label = Column(String(120), nullable=False)
    source = Column(String(32), nullable=False, default="personal_primary")
    scopes = Column(String(255), nullable=False)
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    token_prefix = Column(String(32), nullable=False)
    created_by = Column(String(64), nullable=False, default="HUMAN")
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoked_reason = Column(String(120), nullable=True)


class PortfolioNewsDigest(PortfolioNewsBase):
    """Immutable revisioned daily digest header bound to source, BKK date, and idempotency key."""

    __tablename__ = "portfolio_news_digests"
    __table_args__ = (
        UniqueConstraint(
            "source",
            "report_date",
            "idempotency_key",
            name="uq_pn_digest_source_date_idempotency",
        ),
        UniqueConstraint(
            "source",
            "report_date",
            "revision",
            name="uq_pn_digest_source_date_revision",
        ),
        {"schema": PORTFOLIO_NEWS_SCHEMA},
    )

    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    source = Column(String(32), nullable=False, index=True)
    report_date = Column(String(10), nullable=False, index=True)
    report_timezone = Column(String(32), nullable=False)
    window_start_utc = Column(DateTime(timezone=True), nullable=False)
    window_end_utc = Column(DateTime(timezone=True), nullable=False)
    snapshot_id = Column(String(64), nullable=False, index=True)
    holdings_snapshot_as_of = Column(DateTime(timezone=True), nullable=True)
    idempotency_key = Column(String(128), nullable=False)
    revision = Column(Integer, nullable=False)
    status = Column(String(16), nullable=False)
    producer_kind = Column(String(32), nullable=False)
    producer_provider = Column(String(64), nullable=True)
    producer_model = Column(String(128), nullable=True)
    submitter_identity = Column(String(128), nullable=False)
    content_hash = Column(String(64), nullable=False)
    duplicate_counts_json = Column(Text, nullable=True)
    received_at = Column(DateTime(timezone=True), default=utc_now, nullable=False, index=True)

    coverage_rows = relationship(
        "PortfolioNewsCoverage",
        back_populates="digest",
        cascade="all, delete-orphan",
        order_by="PortfolioNewsCoverage.symbol.asc()",
    )
    item_rows = relationship(
        "PortfolioNewsItem",
        back_populates="digest",
        cascade="all, delete-orphan",
        order_by="PortfolioNewsItem.position_index.asc()",
    )


class PortfolioNewsCoverage(PortfolioNewsBase):
    """Per-symbol check outcome within a digest revision."""

    __tablename__ = "portfolio_news_coverage"
    __table_args__ = (
        UniqueConstraint("digest_id", "symbol", name="uq_pn_coverage_digest_symbol"),
        {"schema": PORTFOLIO_NEWS_SCHEMA},
    )

    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    digest_id = Column(
        BigInteger().with_variant(Integer, "sqlite"),
        ForeignKey(f"{PORTFOLIO_NEWS_SCHEMA}.portfolio_news_digests.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    symbol = Column(String(20), nullable=False)
    result = Column(String(32), nullable=False)
    error_summary = Column(Text, nullable=True)

    digest = relationship("PortfolioNewsDigest", back_populates="coverage_rows")


class PortfolioNewsItem(PortfolioNewsBase):
    """Normalized cited news item within an immutable digest revision."""

    __tablename__ = "portfolio_news_items"
    __table_args__ = (
        UniqueConstraint("digest_id", "position_index", name="uq_pn_item_digest_pos"),
        {"schema": PORTFOLIO_NEWS_SCHEMA},
    )

    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    digest_id = Column(
        BigInteger().with_variant(Integer, "sqlite"),
        ForeignKey(f"{PORTFOLIO_NEWS_SCHEMA}.portfolio_news_digests.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    position_index = Column(Integer, nullable=False)
    symbols_json = Column(Text, nullable=False)
    headline = Column(String(300), nullable=False)
    summary_th = Column(Text, nullable=False)
    portfolio_context_th = Column(Text, nullable=False)
    category = Column(String(40), nullable=False)
    claim_status = Column(String(24), nullable=False)
    verification = Column(String(32), nullable=False, default="agent_reported")
    is_updated_news = Column(Boolean, nullable=False, default=False)
    is_time_unknown = Column(Boolean, nullable=False, default=False)
    published_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=True)
    observed_at = Column(DateTime(timezone=True), nullable=False)
    sources_json = Column(Text, nullable=False)
    canonical_urls_json = Column(Text, nullable=False)
    news_event_json = Column(Text, nullable=True)

    digest = relationship("PortfolioNewsDigest", back_populates="item_rows")


def _resolve_engine(db_engine=None):
    if db_engine is not None:
        return db_engine
    import app.database as _app_db
    return _app_db.engine


def get_news_bind(db_engine=None):
    """Return an execution-option wrapper for SQLite without mutating `db_engine` globally."""
    target = _resolve_engine(db_engine)
    if getattr(target.dialect, "name", "") == "sqlite":
        return target.execution_options(schema_translate_map={PORTFOLIO_NEWS_SCHEMA: None})
    return target


def ensure_news_session_bind(db: Session) -> Session:
    """Attach SQLite schema translation to the active session connection without mutating global engine."""
    bind = db.get_bind() if hasattr(db, "get_bind") else None
    if bind is not None and getattr(bind.dialect, "name", "") == "sqlite":
        opts = bind.get_execution_options() if hasattr(bind, "get_execution_options") else {}
        if opts.get("schema_translate_map") != {PORTFOLIO_NEWS_SCHEMA: None}:
            db.connection(execution_options={"schema_translate_map": {PORTFOLIO_NEWS_SCHEMA: None}})
    return db


def open_portfolio_news_session(db_engine=None) -> Session:
    """Open a SQLAlchemy Session bound cleanly for portfolio_news schema access."""
    bind = get_news_bind(db_engine)
    SessionCls = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=bind)
    return SessionCls()


def _schema_name_for_engine(db_engine=None) -> Optional[str]:
    target = _resolve_engine(db_engine)
    return PORTFOLIO_NEWS_SCHEMA if getattr(target.dialect, "name", "") == "postgresql" else None


def portfolio_news_tables_exist(db: Session) -> bool:
    """Check the required news schema without modifying the database."""
    try:
        bind = db.get_bind() if hasattr(db, "get_bind") else None
        if bind is None:
            return False
        dialect = getattr(bind.dialect, "name", "")
        expected = list(ALL_NEWS_TABLE_NAMES)
        if dialect == "postgresql":
            row = db.execute(
                text(
                    "SELECT count(*) FROM information_schema.tables "
                    "WHERE table_schema = :schema AND table_name IN ("
                    "'portfolio_news_access_tokens', 'portfolio_news_digests', "
                    "'portfolio_news_coverage', 'portfolio_news_items')"
                ),
                {"schema": PORTFOLIO_NEWS_SCHEMA},
            ).scalar_one()
        elif dialect == "sqlite":
            row = db.execute(
                text(
                    "SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name IN ("
                    "'portfolio_news_access_tokens', 'portfolio_news_digests', "
                    "'portfolio_news_coverage', 'portfolio_news_items')"
                )
            ).scalar_one()
        else:
            return False
        return int(row or 0) == len(expected)
    except Exception:
        return False


def portfolio_news_has_dedup_metadata(db: Session) -> bool:
    """Detect the additive columns using the current connection and no DDL."""
    schema = _schema_name_for_engine(db.get_bind())
    inspector = inspect(db.connection())
    return all(
        column in {entry["name"] for entry in inspector.get_columns(table, schema=schema)}
        for table, column in NEWS_ADDITIVE_COLUMNS
    )


def verify_portfolio_news_schema_compatible(
    db_engine=None,
    *,
    raise_on_mismatch: bool = True,
) -> Dict[str, Any]:
    """Fail-closed compatibility check verifying all portfolio_news tables and columns exist."""
    target = _resolve_engine(db_engine)
    bind = get_news_bind(target)
    schema_name = _schema_name_for_engine(target)
    missing_tables: List[str] = []
    missing_columns: Dict[str, List[str]] = {}
    insp = inspect(bind)
    for table in PortfolioNewsBase.metadata.sorted_tables:
        if not insp.has_table(table.name, schema=schema_name):
            missing_tables.append(table.name)
            continue
        existing_cols = {c["name"] for c in insp.get_columns(table.name, schema=schema_name)}
        absent_cols = [col.name for col in table.columns if col.name not in existing_cols]
        if absent_cols:
            missing_columns[table.name] = absent_cols

    compatible = not missing_tables and not missing_columns
    result = {
        "compatible": compatible,
        "schema": schema_name or "main",
        "tables": list(ALL_NEWS_TABLE_NAMES),
        "missing_tables": missing_tables,
        "missing_columns": missing_columns,
    }
    if not compatible and raise_on_mismatch:
        raise RuntimeError(
            f"Incompatible portfolio_news schema ({schema_name or 'main'}): "
            f"missing_tables={missing_tables}, missing_columns={missing_columns}. "
            "Run scripts/portfolio_news_admin.py --init before using portfolio-news routes."
        )
    return result


def initialize_portfolio_news_database(db_engine=None) -> Dict[str, Any]:
    """Explicitly, idempotently initialize portfolio_news tables without affecting existing rows."""
    target = _resolve_engine(db_engine)
    dialect = getattr(target.dialect, "name", "")
    bind = get_news_bind(target)
    schema_name = _schema_name_for_engine(target)

    if dialect == "postgresql":
        with target.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {PORTFOLIO_NEWS_SCHEMA}"))

    pre_insp = inspect(bind)
    pre_existing = {
        table.name
        for table in PortfolioNewsBase.metadata.sorted_tables
        if pre_insp.has_table(table.name, schema=schema_name)
    }

    PortfolioNewsBase.metadata.create_all(bind=bind)
    added_columns = []
    with target.begin() as conn:
        current = inspect(conn)
        prefix = f"{schema_name}." if schema_name else ""
        if_not_exists = "IF NOT EXISTS " if dialect == "postgresql" else ""
        for table, column in NEWS_ADDITIVE_COLUMNS:
            if column not in {entry["name"] for entry in current.get_columns(table, schema=schema_name)}:
                conn.execute(text(f"ALTER TABLE {prefix}{table} ADD COLUMN {if_not_exists}{column} TEXT"))
                added_columns.append(column)
    compat = verify_portfolio_news_schema_compatible(db_engine=target, raise_on_mismatch=True)
    created_tables = [t.name for t in PortfolioNewsBase.metadata.sorted_tables if t.name not in pre_existing]
    return {
        "status": "initialized" if created_tables else "upgraded" if added_columns else "up_to_date",
        "schema": compat["schema"],
        "created_tables": created_tables,
        "added_columns": added_columns,
        "tables": compat["tables"],
        "compatible": True,
    }


def drop_portfolio_news_database(db_engine=None) -> None:
    """Drop portfolio_news schema and tables cleanly (isolated tests and scratch cleanup)."""
    target = _resolve_engine(db_engine)
    bind = get_news_bind(target)
    PortfolioNewsBase.metadata.drop_all(bind=bind)
    if getattr(target.dialect, "name", "") == "postgresql":
        with target.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {PORTFOLIO_NEWS_SCHEMA} CASCADE"))


def _aware_iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat()


def _parse_iso_dt(raw: Any, field: str) -> datetime:
    if not isinstance(raw, str) or not raw.strip() or ("T" not in raw and "t" not in raw):
        raise ValueError(f"Invalid ISO datetime for field '{field}'")
    s = raw.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"Naive datetime not permitted for field '{field}'")
    return dt.astimezone(timezone.utc)


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(
        obj,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def compute_export_sha256(body: Dict[str, Any]) -> str:
    payload = {k: v for k, v in body.items() if k != "sha256"}
    return hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()


def _validate_no_nonfinite_or_tokens(doc: Any) -> None:
    if isinstance(doc, float) and not math.isfinite(doc):
        raise ValueError("Non-finite floating point value in export document")
    if isinstance(doc, dict):
        for k, v in doc.items():
            if not isinstance(k, str):
                raise ValueError("Non-string object key")
            _validate_no_nonfinite_or_tokens(v)
    elif isinstance(doc, list):
        for item in doc:
            _validate_no_nonfinite_or_tokens(item)


def export_portfolio_news_data(
    db_engine=None,
    *,
    exported_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Export portfolio_news digest tables to a deterministic, checksummed, secret-free JSON object.

    Never exports `portfolio_news_access_tokens` or any secrets.
    """
    target = _resolve_engine(db_engine)
    verify_portfolio_news_schema_compatible(db_engine=target, raise_on_mismatch=True)

    now_utc = (exported_at or utc_now()).astimezone(timezone.utc)
    export_engine = target
    if target.dialect.name == "postgresql":
        # All three SELECTs must see the same committed revisions, even while new ones arrive.
        export_engine = target.execution_options(
            isolation_level="REPEATABLE READ", postgresql_readonly=True
        )
    with open_portfolio_news_session(export_engine) as db:
        digests = (
            db.query(PortfolioNewsDigest)
            .order_by(PortfolioNewsDigest.id.asc())
            .all()
        )
        coverages = (
            db.query(PortfolioNewsCoverage)
            .order_by(PortfolioNewsCoverage.id.asc())
            .all()
        )
        items = (
            db.query(PortfolioNewsItem)
            .order_by(PortfolioNewsItem.id.asc())
            .all()
        )

        tables: Dict[str, List[Dict[str, Any]]] = {
            "portfolio_news_digests": [
                {
                    "id": int(d.id),
                    "source": d.source,
                    "report_date": d.report_date,
                    "report_timezone": d.report_timezone,
                    "window_start_utc": _aware_iso(d.window_start_utc),
                    "window_end_utc": _aware_iso(d.window_end_utc),
                    "snapshot_id": d.snapshot_id,
                    "holdings_snapshot_as_of": _aware_iso(d.holdings_snapshot_as_of),
                    "idempotency_key": d.idempotency_key,
                    "revision": int(d.revision),
                    "status": d.status,
                    "producer_kind": d.producer_kind,
                    "producer_provider": d.producer_provider,
                    "producer_model": d.producer_model,
                    "submitter_identity": d.submitter_identity,
                    "content_hash": d.content_hash,
                    "duplicate_counts_json": d.duplicate_counts_json,
                    "received_at": _aware_iso(d.received_at),
                }
                for d in digests
            ],
            "portfolio_news_coverage": [
                {
                    "id": int(c.id),
                    "digest_id": int(c.digest_id),
                    "symbol": c.symbol,
                    "result": c.result,
                    "error_summary": c.error_summary,
                }
                for c in coverages
            ],
            "portfolio_news_items": [
                {
                    "id": int(it.id),
                    "digest_id": int(it.digest_id),
                    "position_index": int(it.position_index),
                    "symbols_json": it.symbols_json,
                    "headline": it.headline,
                    "summary_th": it.summary_th,
                    "portfolio_context_th": it.portfolio_context_th,
                    "category": it.category,
                    "claim_status": it.claim_status,
                    "verification": it.verification,
                    "is_updated_news": bool(it.is_updated_news),
                    "is_time_unknown": bool(it.is_time_unknown),
                    "published_at": _aware_iso(it.published_at),
                    "updated_at": _aware_iso(it.updated_at),
                    "observed_at": _aware_iso(it.observed_at),
                    "sources_json": it.sources_json,
                    "canonical_urls_json": it.canonical_urls_json,
                    "news_event_json": it.news_event_json,
                }
                for it in items
            ],
        }

    doc: Dict[str, Any] = {
        "format_version": EXPORT_FORMAT_VERSION,
        "kind": EXPORT_KIND,
        "schema": PORTFOLIO_NEWS_SCHEMA,
        "schema_version": EXPORT_SCHEMA_VERSION,
        "exported_at": now_utc.isoformat(),
        "excludes_tokens_and_secrets": True,
        "row_counts": {tname: len(tables[tname]) for tname in EXPORT_TABLE_NAMES},
        "tables": tables,
    }
    doc["sha256"] = compute_export_sha256(doc)
    validate_export_document(doc)
    return doc


def validate_export_document(doc: Any) -> Dict[str, Any]:
    """Strictly validate an exported portfolio_news document before touching any DB connection."""
    if not isinstance(doc, dict):
        raise ValueError("Export document must be a JSON object")
    _validate_no_nonfinite_or_tokens(doc)

    required_top = {
        "format_version",
        "kind",
        "schema",
        "schema_version",
        "exported_at",
        "excludes_tokens_and_secrets",
        "row_counts",
        "tables",
        "sha256",
    }
    if set(doc.keys()) != required_top:
        raise ValueError("Invalid top-level keys in export document")
    if doc["format_version"] is not True and doc["format_version"] != EXPORT_FORMAT_VERSION:
        raise ValueError("Unsupported format_version")
    if isinstance(doc["format_version"], bool):
        raise ValueError("Invalid format_version type")
    if doc["kind"] != EXPORT_KIND:
        raise ValueError("Unsupported export kind")
    if doc["schema"] != PORTFOLIO_NEWS_SCHEMA:
        raise ValueError("Unsupported schema name in export")
    if type(doc["schema_version"]) is not int or doc["schema_version"] not in (1, EXPORT_SCHEMA_VERSION):
        raise ValueError("Unsupported schema_version")
    has_news_event_columns = doc["schema_version"] == EXPORT_SCHEMA_VERSION
    if doc["excludes_tokens_and_secrets"] is not True:
        raise ValueError("Export document must exclude tokens and secrets")
    _parse_iso_dt(doc["exported_at"], "exported_at")

    sha = doc["sha256"]
    if not isinstance(sha, str) or len(sha) != 64:
        raise ValueError("Invalid sha256 checksum format")
    expected_sha = compute_export_sha256(doc)
    if sha != expected_sha:
        raise ValueError("Export checksum verification failed")

    tables = doc["tables"]
    row_counts = doc["row_counts"]
    if not isinstance(tables, dict) or not isinstance(row_counts, dict):
        raise ValueError("Invalid tables or row_counts object")
    if "portfolio_news_access_tokens" in tables:
        raise ValueError("Access tokens table must not appear in export")
    if set(tables.keys()) != set(EXPORT_TABLE_NAMES) or set(row_counts.keys()) != set(EXPORT_TABLE_NAMES):
        raise ValueError("Export tables mismatch expected digest schema")

    for tname in EXPORT_TABLE_NAMES:
        rows = tables[tname]
        cnt = row_counts[tname]
        if not isinstance(rows, list) or isinstance(cnt, bool) or not isinstance(cnt, int) or cnt != len(rows):
            raise ValueError(f"Row count mismatch for table '{tname}'")

    # Validate row types, FKs, uniqueness before touching database
    digest_ids = set()
    idempotency_keys = set()
    revision_keys = set()
    digest_cols = {
        "id",
        "source",
        "report_date",
        "report_timezone",
        "window_start_utc",
        "window_end_utc",
        "snapshot_id",
        "holdings_snapshot_as_of",
        "idempotency_key",
        "revision",
        "status",
        "producer_kind",
        "producer_provider",
        "producer_model",
        "submitter_identity",
        "content_hash",
        "received_at",
    }
    if has_news_event_columns:
        digest_cols.add("duplicate_counts_json")
    parsed_digests: List[Dict[str, Any]] = []
    for raw in tables["portfolio_news_digests"]:
        if not isinstance(raw, dict) or set(raw.keys()) != digest_cols:
            raise ValueError("Malformed digest row columns")
        did = raw["id"]
        rev = raw["revision"]
        if isinstance(did, bool) or not isinstance(did, int) or did <= 0 or did in digest_ids:
            raise ValueError("Invalid or duplicate digest id")
        if isinstance(rev, bool) or not isinstance(rev, int) or rev <= 0:
            raise ValueError("Invalid digest revision")
        digest_ids.add(did)
        ikey = (raw["source"], raw["report_date"], raw["idempotency_key"])
        rkey = (raw["source"], raw["report_date"], rev)
        if ikey in idempotency_keys or rkey in revision_keys:
            raise ValueError("Duplicate digest uniqueness constraint in export")
        idempotency_keys.add(ikey)
        revision_keys.add(rkey)
        for req_s in ("source", "report_date", "report_timezone", "snapshot_id", "idempotency_key", "status", "producer_kind", "submitter_identity", "content_hash"):
            if not isinstance(raw[req_s], str) or not raw[req_s]:
                raise ValueError(f"Invalid digest string field '{req_s}'")
        for opt_s in ("producer_provider", "producer_model"):
            if raw[opt_s] is not None and not isinstance(raw[opt_s], str):
                raise ValueError(f"Invalid digest optional string '{opt_s}'")
        duplicate_counts = raw.get("duplicate_counts_json")
        if duplicate_counts is not None:
            if not isinstance(duplicate_counts, str):
                raise ValueError("Invalid duplicate counts")
            counts = json.loads(duplicate_counts)
            if not isinstance(counts, dict) or any(
                reason not in {"same_source", "same_event", "reprint"} or type(count) is not int or count < 1
                for reason, count in counts.items()
            ):
                raise ValueError("Invalid duplicate counts")
        parsed_digests.append(
            {
                **raw,
                "window_start_utc": _parse_iso_dt(raw["window_start_utc"], "window_start_utc"),
                "window_end_utc": _parse_iso_dt(raw["window_end_utc"], "window_end_utc"),
                "holdings_snapshot_as_of": (
                    _parse_iso_dt(raw["holdings_snapshot_as_of"], "holdings_snapshot_as_of")
                    if raw["holdings_snapshot_as_of"] is not None
                    else None
                ),
                "received_at": _parse_iso_dt(raw["received_at"], "received_at"),
            }
        )

    cov_ids = set()
    cov_keys = set()
    cov_cols = {"id", "digest_id", "symbol", "result", "error_summary"}
    parsed_covs: List[Dict[str, Any]] = []
    for raw in tables["portfolio_news_coverage"]:
        if not isinstance(raw, dict) or set(raw.keys()) != cov_cols:
            raise ValueError("Malformed coverage row columns")
        cid = raw["id"]
        did = raw["digest_id"]
        if isinstance(cid, bool) or not isinstance(cid, int) or cid <= 0 or cid in cov_ids:
            raise ValueError("Invalid or duplicate coverage id")
        if isinstance(did, bool) or not isinstance(did, int) or did not in digest_ids:
            raise ValueError("Coverage row references missing digest_id")
        if not isinstance(raw["symbol"], str) or not raw["symbol"] or not isinstance(raw["result"], str) or not raw["result"]:
            raise ValueError("Invalid coverage symbol or result")
        if (did, raw["symbol"]) in cov_keys:
            raise ValueError("Duplicate coverage (digest_id, symbol)")
        if raw["error_summary"] is not None and not isinstance(raw["error_summary"], str):
            raise ValueError("Invalid coverage error_summary")
        cov_ids.add(cid)
        cov_keys.add((did, raw["symbol"]))
        parsed_covs.append(dict(raw))

    item_ids = set()
    item_pos_keys = set()
    item_cols = {
        "id",
        "digest_id",
        "position_index",
        "symbols_json",
        "headline",
        "summary_th",
        "portfolio_context_th",
        "category",
        "claim_status",
        "verification",
        "is_updated_news",
        "is_time_unknown",
        "published_at",
        "updated_at",
        "observed_at",
        "sources_json",
        "canonical_urls_json",
    }
    if has_news_event_columns:
        item_cols.add("news_event_json")
    parsed_items: List[Dict[str, Any]] = []
    for raw in tables["portfolio_news_items"]:
        if not isinstance(raw, dict) or set(raw.keys()) != item_cols:
            raise ValueError("Malformed item row columns")
        iid = raw["id"]
        did = raw["digest_id"]
        pos = raw["position_index"]
        if isinstance(iid, bool) or not isinstance(iid, int) or iid <= 0 or iid in item_ids:
            raise ValueError("Invalid or duplicate item id")
        if isinstance(did, bool) or not isinstance(did, int) or did not in digest_ids:
            raise ValueError("Item row references missing digest_id")
        if isinstance(pos, bool) or not isinstance(pos, int) or pos < 0 or (did, pos) in item_pos_keys:
            raise ValueError("Invalid or duplicate item position_index")
        if not isinstance(raw["is_updated_news"], bool) or not isinstance(raw["is_time_unknown"], bool):
            raise ValueError("Invalid item boolean flag")
        for req_s in ("symbols_json", "headline", "summary_th", "portfolio_context_th", "category", "claim_status", "verification", "sources_json", "canonical_urls_json"):
            if not isinstance(raw[req_s], str) or not raw[req_s]:
                raise ValueError(f"Invalid item string field '{req_s}'")
        # Validate JSON payloads embedded in text columns
        json.loads(raw["symbols_json"])
        json.loads(raw["sources_json"])
        json.loads(raw["canonical_urls_json"])
        news_event = raw.get("news_event_json")
        if news_event is not None:
            if not isinstance(news_event, str):
                raise ValueError("Invalid stored news event")
            story = json.loads(news_event)
            if not isinstance(story, dict) or set(story) != {"event", "previous"}:
                raise ValueError("Invalid stored news event")
            NewsEvent.model_validate(story["event"])
            previous = story["previous"]
            if previous is not None:
                if not isinstance(previous, dict) or set(previous) != {"report_date", "revision", "position_index"}:
                    raise ValueError("Invalid reference to previous news")
                parse_report_date_bkk(previous["report_date"])
                if type(previous["revision"]) is not int or previous["revision"] < 1 or (
                    type(previous["position_index"]) is not int or previous["position_index"] < 0
                ):
                    raise ValueError("Invalid reference to previous news")
        item_ids.add(iid)
        item_pos_keys.add((did, pos))
        parsed_items.append(
            {
                **raw,
                "published_at": _parse_iso_dt(raw["published_at"], "published_at") if raw["published_at"] is not None else None,
                "updated_at": _parse_iso_dt(raw["updated_at"], "updated_at") if raw["updated_at"] is not None else None,
                "observed_at": _parse_iso_dt(raw["observed_at"], "observed_at"),
            }
        )

    return {
        "digests": parsed_digests,
        "coverage": parsed_covs,
        "items": parsed_items,
        "sha256": sha,
    }


def _reset_pg_sequence(conn, table_name: str) -> None:
    fq = f"{PORTFOLIO_NEWS_SCHEMA}.{table_name}"
    conn.execute(
        text(
            f"SELECT setval(pg_get_serial_sequence('{fq}', 'id'), "
            f"COALESCE((SELECT MAX(id) FROM {fq}), 1), "
            f"(SELECT MAX(id) IS NOT NULL FROM {fq}))"
        )
    )


def restore_portfolio_news_data(
    doc: Any,
    *,
    db_engine=None,
) -> Dict[str, Any]:
    """Validate and restore news digest data atomically into initialized schema.

    Never touches `portfolio_news_access_tokens` or `app/database.py` tables.
    On any failure during restore, transaction rolls back leaving existing rows untouched.
    """
    decoded = validate_export_document(doc)
    target = _resolve_engine(db_engine)
    verify_portfolio_news_schema_compatible(db_engine=target, raise_on_mismatch=True)

    bind = get_news_bind(target)
    dialect = getattr(target.dialect, "name", "")
    SessionCls = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=bind)
    db = SessionCls()
    try:
        # Delete digest children first, then digest parents inside a single transaction
        db.query(PortfolioNewsItem).delete(synchronize_session=False)
        db.query(PortfolioNewsCoverage).delete(synchronize_session=False)
        db.query(PortfolioNewsDigest).delete(synchronize_session=False)
        db.flush()

        for row in decoded["digests"]:
            db.add(PortfolioNewsDigest(**row))
        db.flush()

        for row in decoded["coverage"]:
            db.add(PortfolioNewsCoverage(**row))
        for row in decoded["items"]:
            db.add(PortfolioNewsItem(**row))
        db.flush()

        if dialect == "postgresql":
            conn = db.connection()
            for tname in EXPORT_TABLE_NAMES:
                _reset_pg_sequence(conn, tname)

        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    return {
        "status": "restored",
        "sha256": decoded["sha256"],
        "row_counts": {
            "portfolio_news_digests": len(decoded["digests"]),
            "portfolio_news_coverage": len(decoded["coverage"]),
            "portfolio_news_items": len(decoded["items"]),
        },
        "tokens_untouched": True,
    }
