"""PostgreSQL / SQLAlchemy implementation of ResearchJournal for production runtime."""

import json
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.database import ResearchRun, ResearchDecision
from app.schemas.research_journal import (
    Conflict,
    Forbidden,
    JournalError,
    NotFound,
    Policy,
    Validation,
    validate_decision,
    validate_identifier,
    validate_page,
    validate_run,
)
from app.services.daily_briefing import generate_daily_briefing
from app.services.data_freshness import evaluate_decision_freshness, evaluate_portfolio_freshness
from app.services.paper_outcome import resolve_paper_order_outcome, validate_paper_order_for_decision
from app.services.trading_calendar import classify_run_schedule


class PostgresResearchJournal:
    """Scoped, paper-only journal service backed by SQLAlchemy session."""

    def __init__(self, session: Session) -> None:
        self.session = session

    @staticmethod
    def _require_policy(policy: object) -> Policy:
        if type(policy) is not Policy:
            raise Validation("policy must be a Policy")
        return policy

    @staticmethod
    def _canonical_json(doc: Dict[str, Any]) -> str:
        return json.dumps(doc, sort_keys=True, separators=(",", ":"))

    def create_run(
        self,
        policy: object,
        payload: object,
        attribution: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        pol = self._require_policy(policy)
        normalized = validate_run(payload)
        portfolio = normalized["portfolio"]
        pol.require(portfolio, "write")

        run_id = normalized["run_id"]
        idempotency_key = normalized["idempotency_key"]
        stored_doc = dict(normalized)
        if attribution is not None:
            stored_doc["agent_attribution"] = attribution
        doc_json = self._canonical_json(stored_doc)

        existing = (
            self.session.query(ResearchRun)
            .filter(
                ResearchRun.portfolio == portfolio,
                (ResearchRun.run_id == run_id) | (ResearchRun.idempotency_key == idempotency_key),
            )
            .first()
        )

        if existing:
            existing_doc = json.loads(existing.document_json)
            existing_core = {k: v for k, v in existing_doc.items() if k != "agent_attribution"}
            if existing_core == normalized:
                return {"record": existing_doc, "created": False}
            raise Conflict("idempotency key or run_id collision with conflicting payload")

        row = ResearchRun(
            run_id=run_id,
            idempotency_key=idempotency_key,
            portfolio=portfolio,
            status=normalized["status"],
            strategy_version=normalized.get("strategy_version"),
            rule_version=normalized.get("rule_version"),
            summary=normalized.get("summary"),
            error_summary=normalized.get("error_summary"),
            document_json=doc_json,
        )
        try:
            self.session.add(row)
            self.session.commit()
            return {"record": stored_doc, "created": True}
        except IntegrityError as exc:
            self.session.rollback()
            raise Conflict("database integrity conflict on run creation") from exc
        except Exception as exc:
            self.session.rollback()
            raise JournalError("failed to create run record") from exc

    def get_run(self, policy: object, portfolio: str, run_id: str) -> Dict[str, Any]:
        pol = self._require_policy(policy)
        portfolio = validate_identifier(portfolio, "portfolio")
        run_id = validate_identifier(run_id, "run_id")
        pol.require(portfolio, "read")

        row = (
            self.session.query(ResearchRun)
            .filter(ResearchRun.portfolio == portfolio, ResearchRun.run_id == run_id)
            .first()
        )
        if not row:
            raise NotFound(f"run {run_id!r} not found in portfolio {portfolio!r}")
        doc = json.loads(row.document_json)
        doc["schedule_classification"] = classify_run_schedule(row.scheduled_at, row.started_at)
        return doc

    def list_runs(
        self,
        policy: object,
        portfolio: str,
        limit: int = 50,
        after_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        pol = self._require_policy(policy)
        portfolio = validate_identifier(portfolio, "portfolio")
        limit, after_id = validate_page(limit, after_id)
        pol.require(portfolio, "read")

        query = self.session.query(ResearchRun).filter(ResearchRun.portfolio == portfolio)
        if after_id:
            query = query.filter(ResearchRun.run_id > after_id)
        rows = query.order_by(ResearchRun.run_id.asc()).limit(limit + 1).all()

        items = [json.loads(r.document_json) for r in rows[:limit]]
        next_cursor = rows[limit - 1].run_id if len(rows) > limit else None
        return {"items": items, "next_cursor": next_cursor}

    def create_decision(
        self,
        policy: object,
        payload: object,
        attribution: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        pol = self._require_policy(policy)
        normalized = validate_decision(payload, allow_order_ref=True)
        portfolio = normalized["portfolio"]
        pol.require(portfolio, "write")

        run_id = normalized["run_id"]
        decision_id = normalized["decision_id"]
        idempotency_key = normalized["idempotency_key"]
        stored_doc = dict(normalized)
        if attribution is not None:
            stored_doc["agent_attribution"] = attribution
        doc_json = self._canonical_json(stored_doc)

        # Enforce that parent run exists in the exact same portfolio
        parent = (
            self.session.query(ResearchRun)
            .filter(ResearchRun.portfolio == portfolio, ResearchRun.run_id == run_id)
            .first()
        )
        if not parent:
            raise NotFound(f"parent run {run_id!r} not found in portfolio {portfolio!r}")

        # Validate order_ref if supplied (must be paper mode and same portfolio)
        if normalized.get("order_ref"):
            validate_paper_order_for_decision(self.session, portfolio, normalized["order_ref"])

        existing = (
            self.session.query(ResearchDecision)
            .filter(
                ResearchDecision.portfolio == portfolio,
                (ResearchDecision.decision_id == decision_id)
                | (ResearchDecision.idempotency_key == idempotency_key),
            )
            .first()
        )

        if existing:
            existing_doc = json.loads(existing.document_json)
            existing_core = {k: v for k, v in existing_doc.items() if k != "agent_attribution"}
            if existing_core == normalized:
                return {"record": existing_doc, "created": False}
            raise Conflict("idempotency key or decision_id collision with conflicting payload")

        row = ResearchDecision(
            decision_id=decision_id,
            idempotency_key=idempotency_key,
            run_id=run_id,
            portfolio=portfolio,
            action=normalized["action"],
            ticker=normalized.get("ticker"),
            thesis=normalized.get("thesis"),
            rule_version=normalized.get("rule_version"),
            order_ref=normalized.get("order_ref"),
            source_urls_json=json.dumps(normalized.get("source_urls", [])),
            document_json=doc_json,
        )
        try:
            self.session.add(row)
            self.session.commit()
            return {"record": stored_doc, "created": True}
        except IntegrityError as exc:
            self.session.rollback()
            raise Conflict("database integrity conflict on decision creation") from exc
        except Exception as exc:
            self.session.rollback()
            raise JournalError("failed to create decision record") from exc

    def get_decision(self, policy: object, portfolio: str, decision_id: str) -> Dict[str, Any]:
        pol = self._require_policy(policy)
        portfolio = validate_identifier(portfolio, "portfolio")
        decision_id = validate_identifier(decision_id, "decision_id")
        pol.require(portfolio, "read")

        row = (
            self.session.query(ResearchDecision)
            .filter(
                ResearchDecision.portfolio == portfolio,
                ResearchDecision.decision_id == decision_id,
            )
            .first()
        )
        if not row:
            raise NotFound(f"decision {decision_id!r} not found in portfolio {portfolio!r}")
        return json.loads(row.document_json)

    def get_decision_outcome(self, policy: object, portfolio: str, decision_id: str) -> Dict[str, Any]:
        decision = self.get_decision(policy, portfolio, decision_id)
        outcome = resolve_paper_order_outcome(self.session, portfolio, decision.get("order_ref"))
        return {
            "decision": decision,
            "outcome": outcome,
        }

    def evaluate_freshness(self, policy: object, portfolio: str) -> Dict[str, Any]:
        pol = self._require_policy(policy)
        portfolio = validate_identifier(portfolio, "portfolio")
        pol.require(portfolio, "read")

        run_rows = (
            self.session.query(ResearchRun)
            .filter(ResearchRun.portfolio == portfolio)
            .order_by(ResearchRun.run_id.desc())
            .limit(50)
            .all()
        )
        runs = [json.loads(r.document_json) for r in run_rows]

        decision_rows = (
            self.session.query(ResearchDecision)
            .filter(ResearchDecision.portfolio == portfolio)
            .order_by(ResearchDecision.decision_id.desc())
            .limit(100)
            .all()
        )
        decisions = [json.loads(d.document_json) for d in decision_rows]

        return evaluate_portfolio_freshness(runs, decisions)

    def get_daily_briefing(
        self,
        policy: object,
        portfolio: str,
        date_str: Optional[str] = None,
    ) -> Dict[str, Any]:
        pol = self._require_policy(policy)
        portfolio = validate_identifier(portfolio, "portfolio")
        pol.require(portfolio, "read")
        return generate_daily_briefing(self.session, portfolio, date_str)

    def list_decisions(
        self,
        policy: object,
        portfolio: str,
        run_id: str,
        limit: int = 50,
        after_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        pol = self._require_policy(policy)
        portfolio = validate_identifier(portfolio, "portfolio")
        run_id = validate_identifier(run_id, "run_id")
        limit, after_id = validate_page(limit, after_id)
        pol.require(portfolio, "read")

        parent = (
            self.session.query(ResearchRun)
            .filter(ResearchRun.portfolio == portfolio, ResearchRun.run_id == run_id)
            .first()
        )
        if not parent:
            raise NotFound(f"parent run {run_id!r} not found in portfolio {portfolio!r}")

        query = self.session.query(ResearchDecision).filter(
            ResearchDecision.portfolio == portfolio,
            ResearchDecision.run_id == run_id,
        )
        if after_id:
            query = query.filter(ResearchDecision.decision_id > after_id)
        rows = query.order_by(ResearchDecision.decision_id.asc()).limit(limit + 1).all()

        items = [json.loads(r.document_json) for r in rows[:limit]]
        next_cursor = rows[limit - 1].decision_id if len(rows) > limit else None
        return {"items": items, "next_cursor": next_cursor}
