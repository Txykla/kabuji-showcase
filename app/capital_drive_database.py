"""Google Drive sync settings outside the versioned portfolio backup."""
from contextlib import contextmanager
from threading import Lock

from sqlalchemy import JSON, Column, DateTime, Integer, MetaData, String, inspect, select, text
from sqlalchemy.orm import declarative_base

from app.database import engine

CAPITAL_DRIVE_SCHEMA = 'capital_sync' if engine.dialect.name == 'postgresql' else None
CapitalDriveBase = declarative_base(metadata=MetaData(schema=CAPITAL_DRIVE_SCHEMA))
_sqlite_sync_lock = Lock()


class CapitalDriveSource(CapitalDriveBase):
    __tablename__ = 'drive_csv_source'

    id = Column(Integer, primary_key=True)
    account_id = Column(String(50), nullable=True)
    file_id = Column(String(128), nullable=True)
    resource_key = Column(String(128), nullable=True)
    binding_id = Column(String(36), nullable=True)
    file_version = Column(String(32), nullable=True)
    content_digest = Column(String(64), nullable=True)
    unreferenced_keys = Column(JSON, nullable=True)
    last_checked_at = Column(DateTime(timezone=True), nullable=True)
    last_synced_at = Column(DateTime(timezone=True), nullable=True)
    result = Column(JSON, nullable=True)


def initialize_capital_drive_database():
    with engine.begin() as conn:
        if CAPITAL_DRIVE_SCHEMA:
            conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('capital-drive-schema', 0))"))
            if not inspect(conn).has_schema(CAPITAL_DRIVE_SCHEMA):
                conn.execute(text('CREATE SCHEMA capital_sync'))
        CapitalDriveBase.metadata.create_all(conn)
        table = CapitalDriveSource.__table__
        columns = inspect(conn).get_columns(table.name, schema=table.schema)
        if not any(column['name'] == 'resource_key' for column in columns):
            conn.execute(text(f'ALTER TABLE {table.fullname} ADD COLUMN resource_key VARCHAR(128)'))
        if conn.execute(select(table.c.id).where(table.c.id == 1)).scalar_one_or_none() is None:
            conn.execute(table.insert().values(id=1))


def drive_source(db, *, lock=False):
    table = CapitalDriveSource.__table__
    if not inspect(db.connection()).has_table(table.name, schema=table.schema):
        return None
    query = db.query(CapitalDriveSource).filter_by(id=1)
    return (query.with_for_update() if lock else query).one_or_none()


@contextmanager
def capital_drive_sync_lock():
    """Only one Drive download for this database, including scheduled and CLI jobs."""
    if engine.dialect.name != 'postgresql':
        acquired = _sqlite_sync_lock.acquire(blocking=False)
        try:
            yield acquired
        finally:
            if acquired:
                _sqlite_sync_lock.release()
        return

    with engine.begin() as conn:
        yield conn.execute(text("SELECT pg_try_advisory_xact_lock(hashtextextended('capital-drive-sync', 0))")).scalar_one()
