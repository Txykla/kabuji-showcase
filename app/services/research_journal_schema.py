'''Explicit synthetic SQLite schema for the research journal.

Creates only `research_runs` and `research_decisions`. Foreign keys are
enabled and verified outside any transaction; all DDL is committed
atomically or rolled back on failure. Repeated initialization preserves
existing rows.
'''

import sqlite3

from app.schemas.research_journal import JournalError, Validation

_RUNS_DDL = '''
CREATE TABLE IF NOT EXISTS research_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    portfolio TEXT NOT NULL,
    status TEXT NOT NULL,
    strategy_version TEXT,
    rule_version TEXT,
    scheduled_at TEXT,
    started_at TEXT,
    finished_at TEXT,
    summary TEXT,
    error_summary TEXT,
    document_json TEXT NOT NULL,
    CONSTRAINT uq_research_runs_run_id UNIQUE (run_id),
    CONSTRAINT uq_research_runs_run_portfolio UNIQUE (run_id, portfolio),
    CONSTRAINT uq_research_runs_portfolio_idempotency UNIQUE (portfolio, idempotency_key)
);
'''

_DECISIONS_DDL = '''
CREATE TABLE IF NOT EXISTS research_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    decision_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    run_id TEXT NOT NULL,
    portfolio TEXT NOT NULL,
    action TEXT NOT NULL,
    ticker TEXT,
    thesis TEXT,
    rule_version TEXT,
    source_ts TEXT,
    market_ts TEXT,
    observed_ts TEXT,
    source_urls_json TEXT NOT NULL,
    order_ref TEXT,
    document_json TEXT NOT NULL,
    CONSTRAINT uq_research_decisions_decision_id UNIQUE (decision_id),
    CONSTRAINT uq_research_decisions_portfolio_idempotency UNIQUE (portfolio, idempotency_key),
    CONSTRAINT fk_research_decisions_parent FOREIGN KEY (run_id, portfolio)
        REFERENCES research_runs (run_id, portfolio),
    CONSTRAINT chk_research_decisions_order_ref_null CHECK (order_ref IS NULL)
);
'''

_INIT_SQL = (
    _RUNS_DDL,
    _DECISIONS_DDL,
    'CREATE INDEX IF NOT EXISTS ix_research_runs_portfolio_idempotency ON research_runs(portfolio, idempotency_key);',
    'CREATE INDEX IF NOT EXISTS ix_research_decisions_portfolio_idempotency ON research_decisions(portfolio, idempotency_key);',
    'CREATE INDEX IF NOT EXISTS ix_research_decisions_run_portfolio ON research_decisions(run_id, portfolio);',
)


def _in_transaction(connection: sqlite3.Connection) -> bool:
    try:
        return bool(connection.in_transaction)
    except sqlite3.Error as exc:
        raise JournalError(
            "unable to inspect journal connection state"
        ) from exc


def initialize_schema(connection: sqlite3.Connection) -> None:
    '''Create or keep the synthetic research journal SQLite schema.'''
    if not isinstance(connection, sqlite3.Connection):
        raise Validation('connection must be a sqlite3.Connection')
    if _in_transaction(connection):
        raise JournalError(
            'caller transaction must be committed or rolled back before schema initialization'
        )
    try:
        connection.execute('PRAGMA foreign_keys = ON')
        row = connection.execute('PRAGMA foreign_keys').fetchone()
    except sqlite3.Error as exc:
        raise JournalError('unable to enable foreign key enforcement') from exc
    if not row or int(row[0]) != 1:
        raise JournalError('foreign key enforcement is not available')
    started = False
    try:
        connection.execute('BEGIN')
        started = True
        for statement in _INIT_SQL:
            connection.execute(statement)
        connection.execute('COMMIT')
    except sqlite3.Error as exc:
        if started and _in_transaction(connection):
            try:
                connection.execute('ROLLBACK')
            except sqlite3.Error:
                pass
        raise JournalError('research journal schema initialization failed') from exc
