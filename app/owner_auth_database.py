"""Isolated database metadata and schema management for single-owner Google OIDC auth (`owner_auth` schema)."""

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    inspect,
    text,
)
from sqlalchemy.orm import declarative_base

from app.database import engine


OWNER_AUTH_SCHEMA: Optional[str] = "owner_auth" if engine.dialect.name == "postgresql" else None
OWNER_AUTH_TABLES: tuple[str, ...] = (
    "owner_users",
    "owner_provider_identities",
    "owner_portfolio_bindings",
    "owner_oidc_states",
    "owner_sessions",
    "owner_action_grants",
    "owner_auth_events",
)

OwnerAuthBase = declarative_base(metadata=MetaData(schema=OWNER_AUTH_SCHEMA))


def _fk(table_col: str) -> str:
    return f"{OWNER_AUTH_SCHEMA}.{table_col}" if OWNER_AUTH_SCHEMA else table_col


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class OwnerUser(OwnerAuthBase):
    __tablename__ = "owner_users"

    user_id = Column(String(64), primary_key=True)
    role = Column(String(32), nullable=False, default="owner")
    status = Column(String(32), nullable=False, default="active")
    display_name = Column(String(160), nullable=True)
    primary_email_redacted = Column(String(255), nullable=True)
    primary_email_hash = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)


class OwnerProviderIdentity(OwnerAuthBase):
    __tablename__ = "owner_provider_identities"
    __table_args__ = (
        UniqueConstraint("provider", name="uq_owner_single_provider_v1"),
        UniqueConstraint("provider", "issuer", "subject", name="uq_owner_provider_issuer_sub"),
    )

    identity_id = Column(String(64), primary_key=True)
    user_id = Column(String(64), ForeignKey(_fk("owner_users.user_id"), ondelete="CASCADE"), nullable=False, index=True)
    provider = Column(String(32), nullable=False, default="google")
    issuer = Column(String(255), nullable=False)
    subject = Column(String(255), nullable=False)
    email_redacted = Column(String(255), nullable=True)
    email_hash = Column(String(64), nullable=True)
    email_verified = Column(Boolean, nullable=False, default=False)
    bound_via = Column(String(32), nullable=False, default="explicit_sub")
    bound_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    last_verified_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)


class OwnerPortfolioBinding(OwnerAuthBase):
    __tablename__ = "owner_portfolio_bindings"
    __table_args__ = (
        UniqueConstraint("user_id", "portfolio_key", name="uq_owner_portfolio_binding_user_key"),
        UniqueConstraint("portfolio_key", name="uq_owner_single_portfolio_key_v1"),
    )

    binding_id = Column(String(64), primary_key=True)
    user_id = Column(String(64), ForeignKey(_fk("owner_users.user_id"), ondelete="CASCADE"), nullable=False, index=True)
    portfolio_key = Column(String(64), nullable=False, default="personal_primary")
    muse_portfolio_name = Column(String(64), nullable=False, default="main")
    binding_mode = Column(String(32), nullable=False, default="cached_snapshot")
    status = Column(String(32), nullable=False, default="active")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)


class OwnerOidcState(OwnerAuthBase):
    __tablename__ = "owner_oidc_states"

    state_id = Column(String(64), primary_key=True)
    state_hash = Column(String(64), unique=True, nullable=False, index=True)
    nonce_hash = Column(String(64), nullable=False)
    code_verifier_enc = Column(Text, nullable=False)
    browser_bind_hash = Column(String(64), nullable=False)
    return_to = Column(String(255), nullable=False, default="/dashboard/")
    client_ip = Column(String(64), nullable=True)
    user_agent_hash = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    consumed_at = Column(DateTime(timezone=True), nullable=True)


class OwnerSession(OwnerAuthBase):
    __tablename__ = "owner_sessions"

    session_id = Column(String(64), primary_key=True)
    user_id = Column(String(64), ForeignKey(_fk("owner_users.user_id"), ondelete="CASCADE"), nullable=False, index=True)
    identity_id = Column(String(64), ForeignKey(_fk("owner_provider_identities.identity_id"), ondelete="CASCADE"), nullable=False)
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    csrf_token_hash = Column(String(64), nullable=False)
    auth_method = Column(String(32), nullable=False, default="google_oidc")
    scope = Column(String(64), nullable=False, default="owner_read")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    last_activity_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    idle_expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoked_reason = Column(String(120), nullable=True)
    client_ip = Column(String(64), nullable=True)
    user_agent_hash = Column(String(64), nullable=True)


class OwnerActionGrant(OwnerAuthBase):
    __tablename__ = "owner_action_grants"

    grant_id = Column(String(64), primary_key=True)
    session_id = Column(String(64), ForeignKey(_fk("owner_sessions.session_id"), ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(String(64), ForeignKey(_fk("owner_users.user_id"), ondelete="CASCADE"), nullable=False, index=True)
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    master_credential_hash = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoked_reason = Column(String(120), nullable=True)


class OwnerAuthEvent(OwnerAuthBase):
    __tablename__ = "owner_auth_events"

    event_id = Column(String(64), primary_key=True)
    user_id = Column(String(64), nullable=True, index=True)
    session_id = Column(String(64), nullable=True, index=True)
    event_type = Column(String(64), nullable=False, index=True)
    outcome = Column(String(32), nullable=False)
    reason = Column(String(160), nullable=True)
    client_ip = Column(String(64), nullable=True)
    detail_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, index=True)


def _resolve_engine(db_engine: Any = None):
    return db_engine or engine


def _schema_for_engine(target_engine: Any) -> Optional[str]:
    return "owner_auth" if getattr(getattr(target_engine, "dialect", None), "name", "") == "postgresql" else None


def initialize_owner_auth_database(db_engine: Any = None) -> Dict[str, Any]:
    """Create the isolated `owner_auth` schema/tables additively and idempotently."""
    target = _resolve_engine(db_engine)
    schema = _schema_for_engine(target)
    if schema:
        with target.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
    OwnerAuthBase.metadata.create_all(bind=target)
    return check_owner_auth_schema(db_engine=target)


def check_owner_auth_schema(db_engine: Any = None) -> Dict[str, Any]:
    """Read-only inspection verifying `owner_auth` tables and key constraints/columns exist."""
    target = _resolve_engine(db_engine)
    schema = _schema_for_engine(target)
    insp = inspect(target)
    existing = set(insp.get_table_names(schema=schema))
    expected = set(OWNER_AUTH_TABLES)
    missing = sorted(expected - existing)
    present = sorted(expected & existing)

    tz_columns_ok = False
    if "owner_sessions" in existing and "owner_action_grants" in existing and "owner_oidc_states" in existing:
        sess_cols = {c["name"]: c for c in insp.get_columns("owner_sessions", schema=schema)}
        grant_cols = {c["name"]: c for c in insp.get_columns("owner_action_grants", schema=schema)}
        state_cols = {c["name"]: c for c in insp.get_columns("owner_oidc_states", schema=schema)}
        tz_columns_ok = all(
            [
                bool(getattr(sess_cols.get("expires_at", {}).get("type"), "timezone", False)),
                bool(getattr(sess_cols.get("idle_expires_at", {}).get("type"), "timezone", False)),
                bool(getattr(grant_cols.get("expires_at", {}).get("type"), "timezone", False)),
                bool(getattr(state_cols.get("expires_at", {}).get("type"), "timezone", False)),
            ]
        )

    return {
        "dialect": getattr(getattr(target, "dialect", None), "name", "unknown"),
        "schema": schema,
        "ready": len(missing) == 0,
        "present_tables": present,
        "missing_tables": missing,
        "timezone_aware_columns": tz_columns_ok if schema == "owner_auth" else None,
    }


def owner_auth_tables_exist(db_or_engine: Any) -> bool:
    """Return True if core `owner_auth` tables exist without disrupting active transactions."""
    if db_or_engine is None:
        return False
    core_tables = ("owner_users", "owner_sessions", "owner_provider_identities", "owner_portfolio_bindings")
    try:
        is_session = hasattr(db_or_engine, "execute") and hasattr(db_or_engine, "get_bind")
        bind = db_or_engine.get_bind() if is_session else db_or_engine
        if bind is None:
            return False
        dialect = getattr(getattr(bind, "dialect", None), "name", "")
        if is_session:
            if dialect == "postgresql":
                checks = " AND ".join(f"to_regclass('owner_auth.{tbl}') IS NOT NULL" for tbl in core_tables)
                return bool(db_or_engine.execute(text(f"SELECT {checks}")).scalar())
            if dialect == "sqlite":
                quoted = ", ".join(f"'{tbl}'" for tbl in core_tables)
                cnt = db_or_engine.execute(
                    text(f"SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ({quoted})")
                ).scalar()
                return int(cnt or 0) == len(core_tables)
        schema = _schema_for_engine(bind)
        insp = inspect(bind)
        existing = set(insp.get_table_names(schema=schema))
        return set(core_tables).issubset(existing)
    except Exception:
        return False


def drop_owner_auth_database(db_engine: Any = None, *, drop_schema: bool = False) -> None:
    """Drop `owner_auth` tables cleanly (and schema when `drop_schema=True` on PG scratch)."""
    target = _resolve_engine(db_engine)
    schema = _schema_for_engine(target)
    OwnerAuthBase.metadata.drop_all(bind=target)
    if drop_schema and schema:
        with target.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
