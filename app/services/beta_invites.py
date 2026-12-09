"""Phase 5 Workstream 5.6 Preparation Only — Inert dry-run invite schema and cohort telemetry metrics.

Live invitation dispatch and external account creation are hardcoded OFF (`LIVE_INVITE_DISPATCH_ENABLED = False`)
during this internal build wave pending owner review and operational sign-off.
"""

import re
import secrets
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.beta_database import BetaAuditEvent, BetaInvite, BetaJobRun, BetaUser, utc_now
from app.services.beta_auth import record_audit_event, sha256_hex


# Hard fail-closed gate for Phase 5 internal build wave (Workstream 5.6 prep only)
LIVE_INVITE_DISPATCH_ENABLED = False

_COHORT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$", re.ASCII)
_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,63}$", re.ASCII)


def prepare_dry_run_invites(
    db: Session,
    *,
    cohort: str,
    recipient_labels: Iterable[str],
    notes: Optional[str] = None,
    dry_run: bool = True,
    client_ip: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate dry-run cohort invitation placeholders (`0` real emails sent, `0` user accounts created)."""
    if not dry_run:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Live invitation dispatch is disabled during Phase 5 internal preparation wave",
        )

    clean_cohort = (cohort or "").strip().lower()
    if not _COHORT_RE.fullmatch(clean_cohort):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="cohort must be 2-64 lowercase alphanumeric, '_' or '-' characters.",
        )

    labels = [str(x).strip() for x in recipient_labels if str(x).strip()]
    if not labels or len(labels) > 50:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Provide 1-50 recipient_labels for dry-run preparation.",
        )
    for lbl in labels:
        if "@" in lbl or not _LABEL_RE.fullmatch(lbl):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid recipient_label '{lbl}': use non-email pseudonym labels only (2-64 chars).",
            )

    created_items: List[Dict[str, Any]] = []
    now = utc_now()
    for lbl in labels:
        dry_code = f"wbi_dry_{secrets.token_hex(12)}"
        inv = BetaInvite(
            invite_id=f"inv_{secrets.token_hex(10)}",
            cohort=clean_cohort,
            invite_code_hash=sha256_hex(dry_code),
            invite_hint=f"{dry_code[:12]}...",
            dry_run=True,
            status="DRY_RUN_PREPARED",
            recipient_label=lbl,
            notes=(notes or "Dry-run placeholder only; not transmitted")[:256],
            created_at=now,
        )
        db.add(inv)
        created_items.append({
            "invite_id": inv.invite_id,
            "cohort": inv.cohort,
            "recipient_label": inv.recipient_label,
            "invite_hint": inv.invite_hint,
            "dry_run": True,
            "status": "DRY_RUN_PREPARED",
            "transmitted": False,
        })

    record_audit_event(
        db,
        actor_type="HUMAN_ADMIN",
        action="BETA_DRY_RUN_INVITES_PREPARED",
        outcome="DRY_RUN",
        target_type="beta_cohort",
        target_id=clean_cohort,
        client_ip=client_ip,
        detail={"count": len(created_items), "live_sent": 0, "accounts_created": 0},
    )
    db.commit()
    return {
        "status": "dry_run_prepared",
        "dry_run": True,
        "live_invite_dispatch_enabled": LIVE_INVITE_DISPATCH_ENABLED,
        "invitations_sent": 0,
        "accounts_created": 0,
        "prepared_count": len(created_items),
        "invites": created_items,
    }


def dispatch_live_invites_refusal() -> None:
    """Explicit fail-closed guard refusing live invitation transmission during Phase 5 prep wave."""
    if not LIVE_INVITE_DISPATCH_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Live closed-beta invitation dispatch is hardcoded OFF awaiting owner acceptance and hosting readiness",
        )


def list_dry_run_invites(db: Session, *, cohort: Optional[str] = None) -> List[Dict[str, Any]]:
    q = db.query(BetaInvite)
    if cohort:
        q = q.filter(BetaInvite.cohort == cohort.strip().lower())
    rows = q.order_by(BetaInvite.created_at.desc()).limit(200).all()
    return [
        {
            "invite_id": r.invite_id,
            "cohort": r.cohort,
            "recipient_label": r.recipient_label,
            "invite_hint": r.invite_hint,
            "dry_run": bool(r.dry_run),
            "status": r.status,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


def get_cohort_metrics(db: Session, *, cohort: Optional[str] = None) -> Dict[str, Any]:
    """Aggregate closed-beta readiness & activation telemetry without exposing PII or secrets."""
    clean_cohort = cohort.strip().lower() if cohort else None
    uq = db.query(BetaUser)
    iq = db.query(BetaInvite)
    if clean_cohort:
        uq = uq.filter(BetaUser.cohort == clean_cohort)
        iq = iq.filter(BetaInvite.cohort == clean_cohort)

    users = uq.all()
    invites = iq.all()

    onboarding_started = sum(1 for u in users if u.onboarding_started_at is not None)
    onboarding_completed = sum(1 for u in users if u.onboarding_completed_at is not None)
    unaided_core_flow_completed = sum(1 for u in users if u.unaided_core_flow_at is not None)
    repeat_users = sum(1 for u in users if int(u.core_flow_completions or 0) >= 2)
    total_core_flow_runs = sum(int(u.core_flow_completions or 0) for u in users)

    dry_run_count = sum(1 for i in invites if bool(i.dry_run))
    real_sent_count = sum(1 for i in invites if (not bool(i.dry_run) and i.status == "SENT"))

    # Aggregate redacted operational issue categories from jobs & audit events
    failed_jobs = db.query(BetaJobRun).filter(BetaJobRun.status.in_(["FAILED", "MISSED", "RETRY_WAIT"])).all()
    issue_counts: Dict[str, int] = {}
    for j in failed_jobs:
        code = j.failure_code or j.status
        issue_counts[code] = issue_counts.get(code, 0) + 1

    denied_events = db.query(BetaAuditEvent).filter(BetaAuditEvent.outcome == "DENY").all()
    for ev in denied_events:
        key = ev.action or "AUTH_DENY"
        issue_counts[key] = issue_counts.get(key, 0) + 1

    return {
        "cohort": clean_cohort or "all",
        "live_invite_dispatch_enabled": LIVE_INVITE_DISPATCH_ENABLED,
        "dry_run_invites_prepared": dry_run_count,
        "real_invites_sent": real_sent_count,
        "total_users": len(users),
        "active_users": sum(1 for u in users if u.status == "active"),
        "disabled_or_revoked_users": sum(1 for u in users if u.status in ("disabled", "revoked")),
        "onboarding_started": onboarding_started,
        "onboarding_completed": onboarding_completed,
        "unaided_core_flow_completed": unaided_core_flow_completed,
        "repeat_use_count": repeat_users,
        "total_core_flow_executions": total_core_flow_runs,
        "redacted_issue_categories": issue_counts,
    }
