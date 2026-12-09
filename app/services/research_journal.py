import json
import sqlite3
from typing import Any, Dict, List, Optional

from app.schemas.research_journal import (
    Conflict,
    JournalError,
    NotFound,
    Policy,
    Validation,
    validate_decision,
    validate_identifier,
    validate_page,
    validate_run,
)


class ResearchJournal:
    """Scoped, paper-only persistence for synthetic research runs and decisions."""

    _RUN_COLUMNS = (
        "run_id",
        "idempotency_key",
        "portfolio",
        "status",
        "strategy_version",
        "rule_version",
        "scheduled_at",
        "started_at",
        "finished_at",
        "summary",
        "error_summary",
        "document_json",
    )

    _DECISION_COLUMNS = (
        "decision_id",
        "idempotency_key",
        "run_id",
        "portfolio",
        "action",
        "ticker",
        "thesis",
        "rule_version",
        "source_ts",
        "market_ts",
        "observed_ts",
        "source_urls_json",
        "order_ref",
        "document_json",
    )

    @staticmethod
    def _in_transaction(connection: sqlite3.Connection) -> bool:
        try:
            return bool(connection.in_transaction)
        except sqlite3.Error as exc:
            raise JournalError("unable to inspect journal connection state") from exc

    @staticmethod
    def _require_policy(policy: object) -> Policy:
        if type(policy) is not Policy:
            raise Validation("policy must be a Policy")
        return policy

    def __init__(self, connection: sqlite3.Connection) -> None:
        if not isinstance(connection, sqlite3.Connection):
            raise Validation("connection must be a sqlite3.Connection")
        if self._in_transaction(connection):
            raise JournalError(
                "caller transaction must be committed or rolled back before service construction"
            )
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            row = connection.execute("PRAGMA foreign_keys").fetchone()
        except sqlite3.Error as exc:
            raise JournalError("foreign key configuration failed") from exc
        if not row or int(row[0]) != 1:
            raise JournalError("foreign key enforcement is not available")
        self._connection = connection

    @staticmethod
    def _decode(raw: str) -> Dict[str, Any]:
        try:
            return json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise JournalError("stored journal record is invalid") from exc

    def _rollback(self) -> None:
        try:
            if self._connection.in_transaction:
                self._connection.execute("ROLLBACK")
        except Exception:
            pass

    def _begin_owned(self) -> None:
        try:
            self._connection.execute("BEGIN")
        except sqlite3.Error as exc:
            raise JournalError("unable to begin journal transaction") from exc

    def create_run(
        self, policy: object, payload: object
    ) -> Dict[str, Any]:
        policy = self._require_policy(policy)
        normalized = validate_run(payload)
        policy.require(normalized["portfolio"], "write")
        if self._in_transaction(self._connection):
            raise JournalError("caller transaction is not allowed for run creation")
        try:
            self._begin_owned()
            by_id = self._connection.execute(
                "SELECT document_json FROM research_runs WHERE run_id=? AND portfolio=?",
                (normalized["run_id"], normalized["portfolio"]),
            ).fetchall()
            by_key = self._connection.execute(
                "SELECT document_json FROM research_runs "
                "WHERE portfolio=? AND idempotency_key=?",
                (normalized["portfolio"], normalized["idempotency_key"]),
            ).fetchall()
            existing = by_id + by_key
            for row in existing:
                stored = self._decode(row[0])
                if stored == normalized:
                    self._rollback()
                    return {"record": stored, "created": False}
            if existing:
                self._rollback()
                raise Conflict("a conflicting run already exists")
            values = tuple(
                normalized[column] for column in self._RUN_COLUMNS[:-1]
            ) + (
                json.dumps(normalized, sort_keys=True, separators=(",", ":")),
            )
            placeholders = ", ".join("?" for _ in self._RUN_COLUMNS)
            columns = ", ".join(self._RUN_COLUMNS)
            self._connection.execute(
                f"INSERT INTO research_runs ({columns}) VALUES ({placeholders})",
                values,
            )
            self._connection.execute("COMMIT")
        except Conflict:
            self._rollback()
            raise
        except sqlite3.IntegrityError as exc:
            self._rollback()
            raise Conflict("run conflicts with an existing journal record") from exc
        except sqlite3.Error as exc:
            self._rollback()
            raise JournalError("run write failed") from exc
        except JournalError:
            self._rollback()
            raise
        return {"record": normalized, "created": True}

    def create_decision(
        self, policy: object, payload: object
    ) -> Dict[str, Any]:
        policy = self._require_policy(policy)
        normalized = validate_decision(payload)
        policy.require(normalized["portfolio"], "write")
        if self._in_transaction(self._connection):
            raise JournalError("caller transaction is not allowed for decision creation")
        try:
            self._begin_owned()
            parent = self._connection.execute(
                "SELECT 1 FROM research_runs WHERE run_id=? AND portfolio=?",
                (normalized["run_id"], normalized["portfolio"]),
            ).fetchone()
            if parent is None:
                self._rollback()
                raise NotFound("parent run not found")
            by_id = self._connection.execute(
                "SELECT document_json FROM research_decisions "
                "WHERE decision_id=? AND portfolio=?",
                (normalized["decision_id"], normalized["portfolio"]),
            ).fetchall()
            by_key = self._connection.execute(
                "SELECT document_json FROM research_decisions "
                "WHERE portfolio=? AND idempotency_key=?",
                (normalized["portfolio"], normalized["idempotency_key"]),
            ).fetchall()
            existing = by_id + by_key
            for row in existing:
                stored = self._decode(row[0])
                if stored == normalized:
                    self._rollback()
                    return {"record": stored, "created": False}
            if existing:
                self._rollback()
                raise Conflict("a conflicting decision already exists")
            values = []
            for column in self._DECISION_COLUMNS:
                if column == "source_urls_json":
                    values.append(
                        json.dumps(normalized["source_urls"], separators=(",", ":"))
                    )
                elif column == "document_json":
                    values.append(
                        json.dumps(normalized, sort_keys=True, separators=(",", ":"))
                    )
                else:
                    values.append(normalized[column])
            placeholders = ", ".join("?" for _ in self._DECISION_COLUMNS)
            columns = ", ".join(self._DECISION_COLUMNS)
            self._connection.execute(
                f"INSERT INTO research_decisions ({columns}) VALUES ({placeholders})",
                tuple(values),
            )
            self._connection.execute("COMMIT")
        except Conflict:
            self._rollback()
            raise
        except NotFound:
            self._rollback()
            raise
        except sqlite3.IntegrityError as exc:
            self._rollback()
            raise Conflict("decision conflicts with an existing journal record") from exc
        except sqlite3.Error as exc:
            self._rollback()
            raise JournalError("decision write failed") from exc
        except JournalError:
            self._rollback()
            raise
        return {"record": normalized, "created": True}

    def get_run(
        self, policy: object, portfolio: str, run_id: str
    ) -> Dict[str, Any]:
        policy = self._require_policy(policy)
        portfolio = validate_identifier(portfolio, "portfolio")
        run_id = validate_identifier(run_id, "run_id")
        policy.require(portfolio, "read")
        try:
            row = self._connection.execute(
                "SELECT document_json FROM research_runs "
                "WHERE run_id=? AND portfolio=?",
                (run_id, portfolio),
            ).fetchone()
        except sqlite3.Error as exc:
            raise JournalError("run read failed") from exc
        if row is None:
            raise NotFound("run not found")
        return self._decode(row[0])

    def list_runs(
        self,
        policy: object,
        portfolio: str,
        limit: int = 50,
        after_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        policy = self._require_policy(policy)
        portfolio = validate_identifier(portfolio, "portfolio")
        limit, after_id = validate_page(limit, after_id)
        policy.require(portfolio, "read")
        if after_id is None:
            sql = (
                "SELECT document_json FROM research_runs "
                "WHERE portfolio=? ORDER BY run_id ASC LIMIT ?"
            )
            params = (portfolio, limit + 1)
        else:
            sql = (
                "SELECT document_json FROM research_runs "
                "WHERE portfolio=? AND run_id > ? ORDER BY run_id ASC LIMIT ?"
            )
            params = (portfolio, after_id, limit + 1)
        try:
            rows = self._connection.execute(sql, params).fetchall()
        except sqlite3.Error as exc:
            raise JournalError("run list failed") from exc
        items = [self._decode(row[0]) for row in rows[:limit]]
        next_cursor = items[-1]["run_id"] if len(rows) > limit else None
        return {"items": items, "next_cursor": next_cursor}

    def list_decisions(
        self,
        policy: object,
        portfolio: str,
        run_id: str,
        limit: int = 50,
        after_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        policy = self._require_policy(policy)
        portfolio = validate_identifier(portfolio, "portfolio")
        run_id = validate_identifier(run_id, "run_id")
        limit, after_id = validate_page(limit, after_id)
        policy.require(portfolio, "read")
        try:
            parent = self._connection.execute(
                "SELECT 1 FROM research_runs WHERE run_id=? AND portfolio=?",
                (run_id, portfolio),
            ).fetchone()
        except sqlite3.Error as exc:
            raise JournalError("parent run read failed") from exc
        if parent is None:
            raise NotFound("parent run not found")
        if after_id is None:
            sql = (
                "SELECT document_json FROM research_decisions "
                "WHERE portfolio=? AND run_id=? "
                "ORDER BY decision_id ASC LIMIT ?"
            )
            params = (portfolio, run_id, limit + 1)
        else:
            sql = (
                "SELECT document_json FROM research_decisions "
                "WHERE portfolio=? AND run_id=? AND decision_id > ? "
                "ORDER BY decision_id ASC LIMIT ?"
            )
            params = (portfolio, run_id, after_id, limit + 1)
        try:
            rows = self._connection.execute(sql, params).fetchall()
        except sqlite3.Error as exc:
            raise JournalError("decision list failed") from exc
        items = [self._decode(row[0]) for row in rows[:limit]]
        next_cursor = items[-1]["decision_id"] if len(rows) > limit else None
        return {"items": items, "next_cursor": next_cursor}
