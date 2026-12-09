"""Phase 5 Closed Beta database schema in isolated namespace (`beta_platform`).

Designed to keep `app/database.py` (and its frozen 17-table v3 signature verified by
`tests/unit/test_backup_postgres.py` and `app/services/backup_postgres.py`) untouched.
On PostgreSQL, all Phase 5 tables live inside schema `beta_platform`.
On SQLite (tests/local fallback), `schema_translate_map={"beta_platform": None}` maps them cleanly
to local SQLite tables sharing the same transactional session without connection-on-import side effects.
"""

import argparse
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
from sqlalchemy.orm import declarative_base

from app.database import engine, utc_now


BETA_SCHEMA_NAME = "beta_platform"

if "sqlite" in str(engine.url):
    engine.update_execution_options(schema_translate_map={BETA_SCHEMA_NAME: None})

BetaBase = declarative_base(metadata=MetaData(schema=BETA_SCHEMA_NAME))


class BetaUser(BetaBase):
    __tablename__ = "beta_users"

    user_id = Column(String(64), primary_key=True)
    username = Column(String(64), unique=True, nullable=False, index=True)
    display_name = Column(String(120), nullable=False)
    email_redacted = Column(String(120), nullable=True)
    email_hash = Column(String(64), nullable=True, index=True)
    password_hash = Column(Text, nullable=False)
    status = Column(String(20), default="active", nullable=False, index=True)  # active | disabled | revoked | deleted
    cohort = Column(String(64), nullable=True, index=True)
    onboarding_started_at = Column(DateTime(timezone=True), nullable=True)
    onboarding_completed_at = Column(DateTime(timezone=True), nullable=True)
    unaided_core_flow_at = Column(DateTime(timezone=True), nullable=True)
    core_flow_completions = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    disabled_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)


class BetaSession(BetaBase):
    __tablename__ = "beta_sessions"

    session_id = Column(String(64), primary_key=True)
    user_id = Column(
        String(64),
        ForeignKey(f"{BETA_SCHEMA_NAME}.beta_users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    csrf_token_hash = Column(String(64), nullable=False)
    scopes = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    last_seen_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    idle_expires_at = Column(DateTime(timezone=True), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoked_reason = Column(String(120), nullable=True)


class BetaAgentCredential(BetaBase):
    __tablename__ = "beta_agent_credentials"

    cred_id = Column(String(64), primary_key=True)
    user_id = Column(
        String(64),
        ForeignKey(f"{BETA_SCHEMA_NAME}.beta_users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    agent_name = Column(String(64), nullable=False)
    provider = Column(String(64), nullable=True)
    model = Column(String(120), nullable=True)
    scopes = Column(String(255), nullable=False)  # CSV of subset of agent_read, journal_write, paper_execute
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    token_prefix = Column(String(24), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoked_reason = Column(String(120), nullable=True)


class BetaRecoveryToken(BetaBase):
    __tablename__ = "beta_recovery_tokens"

    token_id = Column(String(64), primary_key=True)
    user_id = Column(
        String(64),
        ForeignKey(f"{BETA_SCHEMA_NAME}.beta_users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    issued_by = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    used_at = Column(DateTime(timezone=True), nullable=True)


class BetaPortfolioGrant(BetaBase):
    __tablename__ = "beta_portfolio_grants"

    grant_id = Column(String(64), primary_key=True)
    user_id = Column(
        String(64),
        ForeignKey(f"{BETA_SCHEMA_NAME}.beta_users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    portfolio = Column(String(50), unique=True, nullable=False, index=True)
    mode = Column(String(16), default="paper", nullable=False)
    access_level = Column(String(32), default="owner", nullable=False)
    is_starter = Column(Boolean, default=False, nullable=False)
    status = Column(String(20), default="active", nullable=False, index=True)  # active | revoked
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=True)


class BetaAuditEvent(BetaBase):
    __tablename__ = "beta_audit_events"

    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    event_id = Column(String(64), unique=True, nullable=False, index=True)
    actor_type = Column(String(32), nullable=False)
    actor_user_id = Column(String(64), nullable=True, index=True)
    action = Column(String(64), nullable=False, index=True)
    target_type = Column(String(64), nullable=True)
    target_id = Column(String(128), nullable=True)
    outcome = Column(String(32), nullable=False)
    client_ip = Column(String(64), nullable=True)
    detail_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False, index=True)


class BetaJobRun(BetaBase):
    __tablename__ = "beta_job_runs"
    __table_args__ = (
        UniqueConstraint("portfolio", "expected_run_key", name="uq_beta_job_portfolio_expected_key"),
        {"schema": BETA_SCHEMA_NAME},
    )

    job_id = Column(String(64), primary_key=True)
    user_id = Column(
        String(64),
        ForeignKey(f"{BETA_SCHEMA_NAME}.beta_users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    portfolio = Column(String(50), nullable=False, index=True)
    schedule_key = Column(String(64), nullable=False)
    scheduled_for = Column(DateTime(timezone=True), nullable=False, index=True)
    expected_run_key = Column(String(128), nullable=False)
    status = Column(String(24), default="SCHEDULED", nullable=False, index=True)
    authorized_scopes = Column(String(255), nullable=False, default="")
    attempt = Column(Integer, default=0, nullable=False)
    max_attempts = Column(Integer, default=3, nullable=False)
    backoff_seconds = Column(Integer, default=30, nullable=False)
    next_retry_at = Column(DateTime(timezone=True), nullable=True)
    locked_by = Column(String(128), nullable=True)
    claim_generation = Column(Integer, default=0, nullable=False)
    lease_token = Column(String(64), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    heartbeat_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    failure_code = Column(String(64), nullable=True)
    last_error = Column(Text, nullable=True)
    run_id = Column(String(128), nullable=True)
    payload_json = Column(Text, nullable=False, default="{}")
    result_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)


class BetaInvite(BetaBase):
    __tablename__ = "beta_invites"

    invite_id = Column(String(64), primary_key=True)
    cohort = Column(String(64), nullable=False, index=True)
    invite_code_hash = Column(String(64), unique=True, nullable=False, index=True)
    invite_hint = Column(String(24), nullable=False)
    dry_run = Column(Boolean, default=True, nullable=False)
    status = Column(String(32), default="DRY_RUN_PREPARED", nullable=False)
    recipient_label = Column(String(64), nullable=False)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)


BETA_JOB_RUNS_ADDITIVE_UPGRADES: Tuple[Tuple[str, str], ...] = (
    ("authorized_scopes", "VARCHAR(255) NOT NULL DEFAULT ''"),
    ("claim_generation", "INTEGER NOT NULL DEFAULT 0"),
    ("lease_token", "VARCHAR(64)"),
)


def configure_beta_engine_options(db_engine=engine) -> None:
    """Apply SQLite schema translation without acquiring a connection."""
    if db_engine is None:
        return
    if "sqlite" in str(db_engine.url):
        db_engine.update_execution_options(schema_translate_map={BETA_SCHEMA_NAME: None})


def beta_tables_exist(db) -> bool:
    """Side-effect-free, non-failing check whether beta schema tables exist on the bound engine."""
    try:
        bind = db.get_bind() if hasattr(db, "get_bind") else None
        if bind is None:
            return False
        dialect = getattr(bind.dialect, "name", "")
        if dialect == "postgresql":
            return bool(db.execute(text(f"SELECT to_regclass('{BETA_SCHEMA_NAME}.beta_portfolio_grants') IS NOT NULL")).scalar())
        if dialect == "sqlite":
            row = db.execute(
                text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='beta_portfolio_grants'")
            ).first()
            return row is not None
        return False
    except Exception:
        return False


def verify_beta_schema_compatible(db_engine=engine, *, raise_on_mismatch: bool = True) -> Dict[str, Any]:
    """Fail-closed compatibility check verifying all BetaBase tables and expected columns exist."""
    configure_beta_engine_options(db_engine)
    dialect = getattr(db_engine.dialect, "name", "")
    schema_name = BETA_SCHEMA_NAME if dialect == "postgresql" else None
    missing_tables: List[str] = []
    missing_columns: Dict[str, List[str]] = {}
    insp = inspect(db_engine)
    for table in BetaBase.metadata.sorted_tables:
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
        "missing_tables": missing_tables,
        "missing_columns": missing_columns,
    }
    if not compatible and raise_on_mismatch:
        raise RuntimeError(
            f"Incompatible beta schema ({schema_name or 'main'}): "
            f"missing_tables={missing_tables}, missing_columns={missing_columns}. "
            "Run upgrade_beta_database() or python -m app.beta_database --upgrade before starting workers."
        )
    return result


def upgrade_beta_database(db_engine=engine) -> Dict[str, Any]:
    """Bounded, idempotent, row-preserving additive upgrade for existing beta_platform schemas.

    Installs the Phase 5 Fix Round `BetaJobRun` columns (`authorized_scopes`, `claim_generation`,
    `lease_token`) on legacy 22-column beta tables without dropping rows or inventing trading authority:
    legacy `authorized_scopes` defaults fail-closed to `''`, `claim_generation` defaults to `0`,
    and `lease_token` defaults to `NULL`.
    """
    configure_beta_engine_options(db_engine)
    dialect = getattr(db_engine.dialect, "name", "")
    schema_name = BETA_SCHEMA_NAME if dialect == "postgresql" else None
    tbl_prefix = f"{BETA_SCHEMA_NAME}." if schema_name else ""
    added_columns: List[str] = []

    with db_engine.begin() as conn:
        insp = inspect(conn)
        if not insp.has_table("beta_job_runs", schema=schema_name):
            raise RuntimeError(
                f"Cannot upgrade '{tbl_prefix}beta_job_runs': table does not exist. "
                "Initialize beta schema first via initialize_beta_database()."
            )
        existing_cols = {c["name"] for c in insp.get_columns("beta_job_runs", schema=schema_name)}
        for col_name, col_ddl in BETA_JOB_RUNS_ADDITIVE_UPGRADES:
            if col_name not in existing_cols:
                if dialect == "postgresql":
                    conn.execute(
                        text(
                            f"ALTER TABLE {tbl_prefix}beta_job_runs "
                            f"ADD COLUMN IF NOT EXISTS {col_name} {col_ddl}"
                        )
                    )
                elif dialect == "sqlite":
                    conn.execute(
                        text(f"ALTER TABLE beta_job_runs ADD COLUMN {col_name} {col_ddl}")
                    )
                else:
                    raise RuntimeError(f"Unsupported dialect '{dialect}' for bounded beta schema upgrade")
                added_columns.append(col_name)

    compat = verify_beta_schema_compatible(db_engine=db_engine, raise_on_mismatch=True)
    after_cols = [c["name"] for c in inspect(db_engine).get_columns("beta_job_runs", schema=schema_name)]
    return {
        "status": "upgraded" if added_columns else "up_to_date",
        "upgraded": bool(added_columns),
        "added_columns": added_columns,
        "schema": compat["schema"],
        "columns": after_cols,
        "compatible": True,
    }


def initialize_beta_database(db_engine=engine) -> None:
    """Explicitly initialize/upgrade Phase 5 schema and verify compatibility (never called on import)."""
    configure_beta_engine_options(db_engine)
    if db_engine.dialect.name == "postgresql":
        with db_engine.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {BETA_SCHEMA_NAME}"))
    BetaBase.metadata.create_all(bind=db_engine)
    upgrade_beta_database(db_engine=db_engine)


def drop_beta_database(db_engine=engine) -> None:
    """Drop Phase 5 schema tables cleanly (used in isolated tests and drills)."""
    configure_beta_engine_options(db_engine)
    BetaBase.metadata.drop_all(bind=db_engine)
    if db_engine.dialect.name == "postgresql":
        with db_engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {BETA_SCHEMA_NAME} CASCADE"))


def _cli_main(argv: Optional[List[str]] = None, *, db_engine=None) -> int:
    import json
    import sys

    parser = argparse.ArgumentParser(description="Manage isolated Phase 5 beta_platform schema upgrades and checks.")
    parser.add_argument("--upgrade", action="store_true", help="Apply bounded additive upgrade to existing beta schema.")
    parser.add_argument("--check", action="store_true", help="Verify beta schema compatibility (fail-closed exit non-zero).")
    args = parser.parse_args(argv)
    target_engine = db_engine if db_engine is not None else engine

    try:
        if args.upgrade:
            res = upgrade_beta_database(db_engine=target_engine)
            print(json.dumps(res, indent=2))
            return 0
        res = verify_beta_schema_compatible(db_engine=target_engine, raise_on_mismatch=True)
        print(json.dumps(res, indent=2))
        return 0
    except RuntimeError as exc:
        print(json.dumps({"compatible": False, "error": str(exc)}, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(_cli_main())
