"""Supported database schema definitions for backup and restore.

Exported constants and functions:
- SCHEMA_VERSION: Frozen schema version identifier string.
- supported_metadata(): Returns a fresh SQLAlchemy MetaData object with all 15 tables.
- table_columns(): Returns a dict mapping each table name to its list of column names.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
)

SCHEMA_VERSION: str = "webool-2026-11-02-v1"
SCHEMA_VERSION_V2: str = "webool-2026-11-09-v2"
SCHEMA_VERSION_V3: str = "webool-2026-11-09-v3"
SCHEMA_VERSION_V4: str = "webool-2026-11-17-v4"
SUPPORTED_SCHEMA_VERSIONS = frozenset({SCHEMA_VERSION, SCHEMA_VERSION_V2, SCHEMA_VERSION_V3, SCHEMA_VERSION_V4})


def supported_metadata(version: str = SCHEMA_VERSION) -> MetaData:
    """Exact declarations: frozen v1=15, v2/v3=17, v4=18 including account funding."""
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ValueError(f"unsupported schema version: {version}")

    metadata = MetaData()

    # 1. api_token_vault
    Table(
        "api_token_vault",
        metadata,
        Column("id", BigInteger, primary_key=True, autoincrement=True),
        Column("service_name", String(50), unique=True, nullable=False),
        Column("access_token", Text, nullable=False),
        Column("refresh_token", Text, nullable=True),
        Column("expires_at", DateTime(timezone=True), nullable=True),
        Column("updated_at", DateTime(timezone=True), nullable=True),
    )

    # 2. portfolio_snapshots
    Table(
        "portfolio_snapshots",
        metadata,
        Column("id", BigInteger, primary_key=True, autoincrement=True),
        Column("account_id", String(50), nullable=False),
        Column("total_market_value", Numeric(15, 2), nullable=False),
        Column("total_cash_balance", Numeric(15, 2), nullable=False),
        Column("total_unrealized_pnl", Numeric(15, 2), nullable=False),
        Column("currency", String(10), nullable=True),
        Column("recorded_at", DateTime(timezone=True), nullable=True),
    )

    # 3. position_records
    Table(
        "position_records",
        metadata,
        Column("id", BigInteger, primary_key=True, autoincrement=True),
        Column(
            "snapshot_id",
            BigInteger,
            ForeignKey("portfolio_snapshots.id", ondelete="CASCADE"),
            nullable=True,
        ),
        Column("position_id", String(64), nullable=True),
        Column("symbol", String(20), nullable=False),
        Column("instrument_type", String(20), nullable=True),
        Column("currency", String(10), nullable=False),
        Column("quantity", Numeric(16, 6), nullable=False),
        Column("cost_price", Numeric(12, 4), nullable=False),
        Column("last_price", Numeric(12, 4), nullable=False),
        Column("market_value", Numeric(15, 2), nullable=False),
        Column("unrealized_pnl", Numeric(15, 2), nullable=False),
        Column("investment_theme", String(50), nullable=True),
    )

    # 4. order_history
    Table(
        "order_history",
        metadata,
        Column("id", BigInteger, primary_key=True, autoincrement=True),
        Column("account_id", String(50), nullable=False),
        Column("order_id", String(100), unique=True, nullable=False),
        Column("symbol", String(20), nullable=False),
        Column("side", String(10), nullable=False),
        Column("order_type", String(20), nullable=False),
        Column("price", Numeric(12, 4), nullable=True),
        Column("quantity", Numeric(16, 6), nullable=False),
        Column("status", String(30), nullable=False),
        Column("executed_at", DateTime(timezone=True), nullable=True),
    )

    # 5. stock_themes
    Table(
        "stock_themes",
        metadata,
        Column("symbol", String(20), primary_key=True),
        Column("theme", String(50), nullable=False),
        Column("source", String(30), nullable=True),
        Column("updated_at", DateTime(timezone=True), nullable=True),
    )

    # 6. muse_config
    Table(
        "muse_config",
        metadata,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("portfolio", String(50), unique=True, nullable=False),
        Column("mode", String(10), nullable=False),
        Column("trading_halted", Boolean, nullable=False),
        Column("paper_cash_usd", Numeric(15, 2), nullable=False),
        Column("live_allocated_cash_usd", Numeric(15, 2), nullable=False),
        Column("max_positions", Integer, nullable=False),
        Column("max_position_pct_nav", Numeric(5, 2), nullable=False),
        Column("max_total_invested_pct", Numeric(5, 2), nullable=False),
        Column("max_order_usd", Numeric(15, 2), nullable=False),
        Column("max_daily_turnover_usd", Numeric(15, 2), nullable=False),
        Column("max_drawdown_pct", Numeric(5, 2), nullable=False),
        Column("paper_high_water_mark_usd", Numeric(15, 2), nullable=False),
        Column("live_high_water_mark_usd", Numeric(15, 2), nullable=False),
        Column("updated_at", DateTime(timezone=True), nullable=True),
    )

    # 7. muse_positions
    Table(
        "muse_positions",
        metadata,
        Column("id", BigInteger, primary_key=True, autoincrement=True),
        Column("portfolio", String(50), nullable=False),
        Column("mode", String(10), nullable=False),
        Column("symbol", String(20), nullable=False),
        Column("quantity", Numeric(16, 6), nullable=False),
        Column("avg_cost", Numeric(12, 4), nullable=False),
        Column("last_price", Numeric(12, 4), nullable=False),
        Column("market_value", Numeric(15, 2), nullable=False),
        Column("unrealized_pnl", Numeric(15, 2), nullable=False),
        Column("currency", String(10), nullable=False),
        Column("updated_at", DateTime(timezone=True), nullable=True),
    )

    # 8. muse_orders (exact 18 columns for v1 and v2; 19 columns including execution_records for v3)
    muse_orders_columns = [
        Column("id", BigInteger, primary_key=True, autoincrement=True),
        Column("portfolio", String(50), nullable=False),
        Column("client_order_id", String(100), nullable=False),
        Column("broker_order_id", String(100), nullable=True),
        Column("mode", String(10), nullable=False),
        Column("symbol", String(20), nullable=False),
        Column("side", String(10), nullable=False),
        Column("order_type", String(20), nullable=False),
        Column("limit_price", Numeric(12, 4), nullable=True),
        Column("quantity", Numeric(16, 6), nullable=False),
        Column("filled_qty", Numeric(16, 6), nullable=False),
        Column("avg_fill_price", Numeric(12, 4), nullable=True),
        Column("status", String(30), nullable=False),
        Column("reason", Text, nullable=False),
        Column("signal_snapshot", Text, nullable=True),
    ]
    if version in (SCHEMA_VERSION_V3, SCHEMA_VERSION_V4):
        muse_orders_columns.append(Column("execution_records", Text, nullable=True))
    muse_orders_columns.extend([
        Column("initiated_by", String(20), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=True),
        Column("updated_at", DateTime(timezone=True), nullable=True),
        UniqueConstraint("portfolio", "client_order_id", name="uq_muse_orders_portfolio_client_id"),
    ])
    Table("muse_orders", metadata, *muse_orders_columns)

    # 9. muse_alerts
    Table(
        "muse_alerts",
        metadata,
        Column("id", BigInteger, primary_key=True, autoincrement=True),
        Column("portfolio", String(50), nullable=False),
        Column("symbol", String(20), nullable=False),
        Column("condition", String(10), nullable=False),
        Column("price", Numeric(12, 4), nullable=False),
        Column("active", Boolean, nullable=False),
        Column("one_shot", Boolean, nullable=False),
        Column("expires_at", DateTime(timezone=True), nullable=True),
        Column("note", Text, nullable=True),
        Column("created_at", DateTime(timezone=True), nullable=True),
    )

    # 10. muse_alert_events
    Table(
        "muse_alert_events",
        metadata,
        Column("id", BigInteger, primary_key=True, autoincrement=True),
        Column("portfolio", String(50), nullable=False),
        Column(
            "alert_id",
            BigInteger,
            ForeignKey("muse_alerts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        Column("symbol", String(20), nullable=False),
        Column("condition", String(30 if version in (SCHEMA_VERSION_V3, SCHEMA_VERSION_V4) else 10), nullable=False),
        Column("target_price", Numeric(12, 4), nullable=False),
        Column("price_at_trigger", Numeric(12, 4), nullable=False),
        Column("triggered_at", DateTime(timezone=True), nullable=True),
        Column("acknowledged", Boolean, nullable=False),
        Column("acknowledged_at", DateTime(timezone=True), nullable=True),
    )

    # 11. muse_nav_snapshots
    Table(
        "muse_nav_snapshots",
        metadata,
        Column("id", BigInteger, primary_key=True, autoincrement=True),
        Column("portfolio", String(50), nullable=False),
        Column("mode", String(10), nullable=False),
        Column("cash_usd", Numeric(15, 2), nullable=False),
        Column("positions_market_value", Numeric(15, 2), nullable=False),
        Column("total_nav_usd", Numeric(15, 2), nullable=False),
        Column("unrealized_pnl_usd", Numeric(15, 2), nullable=False),
        Column("high_water_mark_usd", Numeric(15, 2), nullable=False),
        Column("drawdown_pct", Numeric(5, 2), nullable=False),
        Column("positions_count", Integer, nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=True),
    )

    # 12. muse_order_previews
    Table(
        "muse_order_previews",
        metadata,
        Column("id", BigInteger, primary_key=True, autoincrement=True),
        Column("portfolio", String(50), nullable=False),
        Column("preview_id", String(64), unique=True, nullable=False),
        Column("mode", String(10), nullable=False),
        Column("client_order_id", String(100), nullable=False),
        Column("symbol", String(20), nullable=False),
        Column("side", String(10), nullable=False),
        Column("quantity", Numeric(16, 6), nullable=False),
        Column("order_type", String(20), nullable=False),
        Column("limit_price", Numeric(12, 4), nullable=True),
        Column("params_hash", String(64), nullable=False),
        Column("status", String(20), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Column("expires_at", DateTime(timezone=True), nullable=False),
        Column("consumed_at", DateTime(timezone=True), nullable=True),
    )

    # 13. visitor_sessions
    Table(
        "visitor_sessions",
        metadata,
        Column("id", BigInteger, primary_key=True, autoincrement=True),
        Column("token", String(64), unique=True, nullable=False),
        Column("nickname", String(50), nullable=False),
        Column("virtual_cash_usd", Numeric(15, 2), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Column("expires_at", DateTime(timezone=True), nullable=False),
    )

    # 14. visitor_positions
    Table(
        "visitor_positions",
        metadata,
        Column("id", BigInteger, primary_key=True, autoincrement=True),
        Column(
            "session_id",
            BigInteger,
            ForeignKey("visitor_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        Column("symbol", String(20), nullable=False),
        Column("quantity", Numeric(16, 6), nullable=False),
        Column("avg_cost", Numeric(12, 4), nullable=False),
        Column("currency", String(10), nullable=False),
        Column("updated_at", DateTime(timezone=True), nullable=True),
    )

    # 15. visitor_orders
    Table(
        "visitor_orders",
        metadata,
        Column("id", BigInteger, primary_key=True, autoincrement=True),
        Column(
            "session_id",
            BigInteger,
            ForeignKey("visitor_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        Column("symbol", String(20), nullable=False),
        Column("side", String(10), nullable=False),
        Column("order_type", String(20), nullable=False),
        Column("quantity", Numeric(16, 6), nullable=False),
        Column("price", Numeric(12, 4), nullable=False),
        Column("total_usd", Numeric(15, 2), nullable=False),
        Column("status", String(20), nullable=False),
        Column("rejection_reason", Text, nullable=True),
        Column("created_at", DateTime(timezone=True), nullable=False),
    )

    if version in (SCHEMA_VERSION_V2, SCHEMA_VERSION_V3, SCHEMA_VERSION_V4):
        # 16. research_runs
        Table(
            "research_runs",
            metadata,
            Column("run_id", String(128), primary_key=True),
            Column("idempotency_key", String(128), nullable=False),
            Column("portfolio", String(128), nullable=False),
            Column("status", String(32), nullable=False),
            Column("strategy_version", String(128), nullable=True),
            Column("rule_version", String(128), nullable=True),
            Column("scheduled_at", DateTime(timezone=True), nullable=True),
            Column("started_at", DateTime(timezone=True), nullable=True),
            Column("finished_at", DateTime(timezone=True), nullable=True),
            Column("summary", Text, nullable=True),
            Column("error_summary", Text, nullable=True),
            Column("document_json", Text, nullable=False),
            Column("created_at", DateTime(timezone=True), nullable=False),
            UniqueConstraint("portfolio", "idempotency_key", name="uq_research_runs_portfolio_key"),
            UniqueConstraint("portfolio", "run_id", name="uq_research_runs_portfolio_run"),
        )

        # 17. research_decisions
        Table(
            "research_decisions",
            metadata,
            Column("decision_id", String(128), primary_key=True),
            Column("idempotency_key", String(128), nullable=False),
            Column("run_id", String(128), nullable=False),
            Column("portfolio", String(128), nullable=False),
            Column("action", String(32), nullable=False),
            Column("ticker", String(128), nullable=True),
            Column("thesis", Text, nullable=True),
            Column("rule_version", String(128), nullable=True),
            Column("source_ts", DateTime(timezone=True), nullable=True),
            Column("market_ts", DateTime(timezone=True), nullable=True),
            Column("observed_ts", DateTime(timezone=True), nullable=True),
            Column("order_ref", String(128), nullable=True),
            Column("source_urls_json", Text, nullable=False),
            Column("document_json", Text, nullable=False),
            Column("created_at", DateTime(timezone=True), nullable=False),
            UniqueConstraint("portfolio", "idempotency_key", name="uq_research_decisions_portfolio_key"),
            ForeignKeyConstraint(
                ["portfolio", "run_id"],
                ["research_runs.portfolio", "research_runs.run_id"],
                name="fk_research_decisions_run",
                ondelete="RESTRICT",
            ),
        )

    if version == SCHEMA_VERSION_V4:
        Table(
            "account_cash_flows", metadata,
            Column("id", String(36), primary_key=True),
            Column("account_id", String(50), nullable=False),
            Column("idempotency_key", String(64), nullable=False),
            Column("kind", String(10), nullable=False),
            Column("currency", String(3), nullable=False),
            Column("amount", Numeric(15, 2), nullable=False),
            Column("fx_rate", Numeric(18, 8), nullable=True),
            Column("occurred_at", DateTime(timezone=True), nullable=False),
            Column("note", String(250), nullable=True),
            Column("created_at", DateTime(timezone=True), nullable=False),
            Column("voided_at", DateTime(timezone=True), nullable=True),
            UniqueConstraint("account_id", "idempotency_key", name="uq_account_cash_flow_key"),
        )
    return metadata


def table_columns(version: str = SCHEMA_VERSION) -> Dict[str, List[str]]:
    """Return an mapping of table name to its ordered list of column names."""
    md = supported_metadata(version)
    return {name: [col.name for col in table.columns] for name, table in md.tables.items()}


def migrate_document_to_current(document: Dict[str, Any]) -> Dict[str, Any]:
    """Migrate genuine v1 or v2 backup payload into v3 schema representation.

    Invariants:
    1. Unknown or missing versions raise ValueError loudly (never guessed).
    2. Input document is validated under its authentic original schema contract.
    3. v1 -> v3: adds execution_records=None to muse_orders, empty tables for research_runs & research_decisions.
    4. v2 -> v3: adds execution_records=None to muse_orders.
    5. Recomputes table_columns, row_counts, and sha256 using format codec rules (build_document).
    6. Converted backup passes standard validation (validate_document / _validate_in_memory) as a native v3 backup.
    7. v3 -> returns a copy without mutation.
    """
    import copy
    from app.services.backup_format import build_document, validate_document, BackupValidationError

    if not isinstance(document, dict):
        raise ValueError("document must be an object")
    schema_v = document.get("schema_version")
    if not isinstance(schema_v, str) or schema_v not in SUPPORTED_SCHEMA_VERSIONS:
        raise ValueError(f"Cannot migrate unsupported or unknown schema version: {schema_v}")

    if schema_v == SCHEMA_VERSION_V4:
        raise ValueError("The legacy v3 conversion cannot discard v4 account funding; use migrate_document_to_v4")

    if schema_v == SCHEMA_VERSION_V3:
        return copy.deepcopy(document)

    # 1. Validate authentic input document under its declared schema contract
    try:
        decoded_tables = validate_document(
            document,
            expected_schema_version=schema_v,
            expected_table_columns=table_columns(schema_v),
        )
    except BackupValidationError as exc:
        raise ValueError(f"Cannot migrate invalid backup document: {exc}") from exc

    # 2. Extract created_at datetime
    created_raw = document.get("created_at")
    try:
        created_dt = datetime.fromisoformat(created_raw)
        if created_dt.tzinfo is None:
            created_dt = created_dt.replace(tzinfo=timezone.utc)
    except Exception:
        created_dt = datetime.now(timezone.utc)

    # 3. Add execution_records: None to muse_orders rows
    if "muse_orders" in decoded_tables:
        for row in decoded_tables["muse_orders"]:
            if isinstance(row, dict) and "execution_records" not in row:
                row["execution_records"] = None

    # 4. If v1: add empty research_runs and research_decisions tables
    if schema_v == SCHEMA_VERSION:
        decoded_tables.setdefault("research_runs", [])
        decoded_tables.setdefault("research_decisions", [])

    # 5. Rebuild document using shared codec (recomputes encoded rows, row_counts, and sha256)
    target_columns = table_columns(SCHEMA_VERSION_V3)
    return build_document(
        schema_version=SCHEMA_VERSION_V3,
        table_columns=target_columns,
        tables=decoded_tables,
        created_at=created_dt,
    )


def migrate_document_to_v4(document: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and convert v1/v2/v3 to v4; never infer historical funding.

    The legacy migrate_document_to_current helper keeps its v3 contract for
    existing callers. v4 conversion adds an empty funding journal to old backups.
    """
    import copy
    from app.services.backup_format import build_document, validate_document

    version = document.get('schema_version') if isinstance(document, dict) else None
    if not isinstance(version, str) or version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ValueError('Cannot migrate unsupported or unknown schema version')
    validate_document(document, expected_schema_version=version, expected_table_columns=table_columns(version))
    if version == SCHEMA_VERSION_V4:
        return copy.deepcopy(document)
    legacy = migrate_document_to_current(document)
    decoded = validate_document(legacy, expected_schema_version=SCHEMA_VERSION_V3, expected_table_columns=table_columns(SCHEMA_VERSION_V3))
    decoded['account_cash_flows'] = []
    return build_document(schema_version=SCHEMA_VERSION_V4, table_columns=table_columns(SCHEMA_VERSION_V4),
                          tables=decoded, created_at=datetime.fromisoformat(legacy['created_at']))

