"""Bind local news delivery to its own database role and check its read/write contract."""
from contextlib import contextmanager
import os

from app.services.portfolio_news_lookup import NewsConfigError


def require_news_account_workspace():
    from app.dashboard_workspace import dashboard_workspace

    if dashboard_workspace() == "playground":
        raise NewsConfigError("Local portfolio news delivery requires the account workspace")


@contextmanager
def local_news_database():
    """Configure the standalone worker before importing the shared SQLAlchemy models."""
    require_news_account_workspace()
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import ArgumentError, SQLAlchemyError

    dsn = os.environ.get("PORTFOLIO_NEWS_DATABASE_URL", "").strip()
    if not dsn:
        raise NewsConfigError("Set PORTFOLIO_NEWS_DATABASE_URL to the dedicated news worker database login")
    try:
        url = make_url(dsn)
    except (ArgumentError, ValueError):
        raise NewsConfigError("PORTFOLIO_NEWS_DATABASE_URL is invalid") from None
    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg2")
    if url.get_backend_name() != "postgresql" and not (
        os.environ.get("APP_ENV", "").lower() == "test" and dsn == "sqlite://"
    ):
        raise NewsConfigError("Local portfolio news delivery requires a PostgreSQL worker login")

    worker_env = {"DATABASE_URL": dsn, "KABUJI_LOAD_SHARED_ENV": "0"}
    previous = {key: os.environ.get(key) for key in worker_env}
    os.environ.update(worker_env)
    try:
        try:
            from app.database import engine
        except (ImportError, SQLAlchemyError, RuntimeError, ValueError):
            raise NewsConfigError("Unable to initialize the local portfolio news database connection") from None
        if engine.url != url:
            raise NewsConfigError("Start local news in its own process with PORTFOLIO_NEWS_DATABASE_URL")
        check_local_database(engine)
        yield engine
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def check_local_database(engine):
    """Check the same tables, columns and SQL privileges the collector needs, without writing."""
    from sqlalchemy.exc import SQLAlchemyError
    from app.portfolio_news_database import open_portfolio_news_session

    try:
        with open_portfolio_news_session(db_engine=engine) as db:
            check_worker_database_session(db)
    except SQLAlchemyError:
        raise NewsConfigError("Local portfolio news database readiness check failed") from None


def check_worker_database_session(db):
    from sqlalchemy import inspect, text
    from app.database import MusePosition, PortfolioSnapshot, PositionRecord
    from app.portfolio_news_database import PortfolioNewsCoverage, PortfolioNewsDigest, PortfolioNewsItem

    reads = (PortfolioSnapshot.__table__, PositionRecord.__table__, MusePosition.__table__)
    reports = (PortfolioNewsDigest.__table__, PortfolioNewsCoverage.__table__, PortfolioNewsItem.__table__)
    postgres = db.get_bind().dialect.name == "postgresql"
    connection = db.connection()
    inspector = inspect(connection)
    for table in (*reads, *reports):
        schema = (table.schema or "public") if postgres else None
        if not inspector.has_table(table.name, schema=schema):
            raise NewsConfigError(f"Local news database is missing {table.fullname}. Initialize the account and news schemas first")
        columns = {column["name"] for column in inspector.get_columns(table.name, schema=schema)}
        if any(column.name not in columns for column in table.columns):
            raise NewsConfigError(f"Local news database requires the current columns in {table.fullname}. Apply the schema upgrade first")

    if not postgres:
        return
    elevated = db.execute(text("""
        SELECT r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication OR r.rolbypassrls
            OR has_database_privilege(current_database(), 'CREATE')
            OR EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member = r.oid)
        FROM pg_roles r WHERE r.rolname = current_user
    """)).scalar_one()
    if elevated:
        raise NewsConfigError("Local portfolio news requires a dedicated database role without elevated privileges or role memberships")

    read_targets = {(table.schema or "public", table.name) for table in (*reads, *reports)}
    write_targets = {(table.schema, table.name) for table in reports}
    for schema, table in sorted(read_targets):
        qualified = f"{schema}.{table}"
        permissions = ("SELECT", "INSERT") if (schema, table) in write_targets else ("SELECT",)
        if not db.execute(text("SELECT has_schema_privilege(:schema, 'USAGE')"), {"schema": schema}).scalar_one():
            raise NewsConfigError(f"Local news database role needs USAGE on {schema}")
        for permission in permissions:
            if not db.execute(text("SELECT has_table_privilege(:name, :permission)"),
                              {"name": qualified, "permission": permission}).scalar_one():
                raise NewsConfigError(f"Local news database role needs {permission} on {qualified}")
        if (schema, table) in write_targets:
            sequence = db.execute(text("SELECT pg_get_serial_sequence(:name, 'id')"), {"name": qualified}).scalar_one()
            if not sequence or not db.execute(text("SELECT has_sequence_privilege(:name, 'USAGE')"),
                                              {"name": sequence}).scalar_one():
                raise NewsConfigError(f"Local news database role needs USAGE on the ID sequence for {qualified}")

    access = db.execute(text("""
        SELECT n.nspname, c.relname,
               has_any_column_privilege(c.oid, 'SELECT'), has_any_column_privilege(c.oid, 'INSERT'),
               has_any_column_privilege(c.oid, 'UPDATE') OR has_table_privilege(c.oid, 'DELETE,TRUNCATE,TRIGGER')
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
          AND n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp_%'
    """))
    for schema, table, can_read, can_append, can_change in access:
        target = (schema, table)
        if can_change or (can_read and target not in read_targets) or (can_append and target not in write_targets):
            raise NewsConfigError("Local news database role has access outside the snapshot and append-only news tables")
