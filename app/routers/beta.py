"""FastAPI router for Phase 5 Closed Beta Governance (`/api/beta/*`).

Covers:
- Master Human (`Role.HUMAN`) user management, recovery issuance, admin privacy export/delete, and inert cohort prep.
- Beta user sessions (`HttpOnly` cookie + `X-CSRF-Token` OR `X-Beta-Token`/Bearer), logout, password recovery.
- Scoped revocable agent credentials (`agent_read`, `journal_write`, `paper_execute`).
- Durable jobs (`SCHEDULED`/`RUNNING`/`RETRY_WAIT`/`SUCCEEDED`/`FAILED`/`MISSED`/`CANCELLED`).
- Starter onboarding, simulation/error disclosures, self-owned privacy export, and atomic cascade deletion.
"""

from datetime import datetime
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import Role, verify_human_auth
from app.beta_database import BETA_SCHEMA_NAME, BetaAuditEvent, BetaUser, beta_tables_exist
from app.database import SessionLocal, engine
from app.services.beta_auth import (
    AuthPrincipal,
    BETA_SESSION_COOKIE,
    SCOPE_AGENT_READ,
    SCOPE_BETA_USER,
    SCOPE_JOURNAL_WRITE,
    SCOPE_PAPER_EXECUTE,
    authenticate_beta_credential,
    complete_account_recovery,
    create_agent_credential,
    create_beta_user,
    extract_beta_credential_from_request,
    issue_recovery_token,
    list_agent_credentials,
    list_beta_users,
    login_beta_user,
    logout_beta_session,
    require_beta_feature_enabled,
    revoke_agent_credential,
    serialize_beta_user,
    set_beta_user_status,
)
from app.services.beta_invites import (
    dispatch_live_invites_refusal,
    get_cohort_metrics,
    list_dry_run_invites,
    prepare_dry_run_invites,
)
from app.services.beta_jobs import (
    cancel_beta_job,
    execute_beta_job,
    get_beta_job,
    list_beta_jobs,
    recover_stalled_jobs,
    schedule_beta_job,
)
from app.services.beta_ownership import get_beta_owned_portfolio_set, static_pool_guard
from app.services.beta_privacy import (
    BETA_DISCLOSURES,
    delete_beta_user_data,
    export_beta_user_data,
    provision_starter_portfolio,
    record_core_flow_completion,
)


router = APIRouter(prefix="/api/beta", tags=["Phase 5 Closed Beta Platform"])


def get_db(request: Request = None):
    db = SessionLocal()
    if request is not None:
        db.info["request"] = request
    try:
        yield db
    finally:
        with static_pool_guard(engine):
            db.close()


def _client_ip(request: Optional[Request]) -> str:
    if request is not None and getattr(request, "client", None) is not None:
        host = getattr(request.client, "host", None)
        if host:
            return str(host)
    return "unknown"


def _require_beta_principal_dep(
    request: Request,
    db: Session = Depends(get_db),
) -> AuthPrincipal:
    require_beta_feature_enabled()
    tok, src = extract_beta_credential_from_request(request)
    if not tok:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Beta session or credential required",
        )
    principal = authenticate_beta_credential(db, tok, source=src or "header", request=request)
    request.state.auth_principal = principal
    return principal


def _require_beta_user_dep(principal: AuthPrincipal = Depends(_require_beta_principal_dep)) -> AuthPrincipal:
    if principal.principal_type != "beta_user" or not principal.has_scope(SCOPE_BETA_USER):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Interactive beta user session required (scoped agent tokens cannot perform account actions)",
        )
    return principal


def _require_beta_job_writer_dep(principal: AuthPrincipal = Depends(_require_beta_principal_dep)) -> AuthPrincipal:
    if not (
        principal.has_scope(SCOPE_BETA_USER)
        or principal.has_scope(SCOPE_PAPER_EXECUTE)
        or principal.has_scope(SCOPE_JOURNAL_WRITE)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Principal lacks scope to manage durable paper jobs",
        )
    return principal


def _require_beta_reader_dep(principal: AuthPrincipal = Depends(_require_beta_principal_dep)) -> AuthPrincipal:
    if not (principal.has_scope(SCOPE_BETA_USER) or principal.has_scope(SCOPE_AGENT_READ)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Principal lacks 'agent_read' scope",
        )
    return principal


# -------------------------------------------------------------
# Request Schemas
# -------------------------------------------------------------
class CreateBetaUserRequest(BaseModel):
    username: str
    password: str
    display_name: Optional[str] = None
    email: Optional[str] = None
    cohort: Optional[str] = None


class StatusReasonRequest(BaseModel):
    reason: str = "admin_action"


class BetaLoginRequest(BaseModel):
    username: str
    password: str


class BetaRecoveryCompleteRequest(BaseModel):
    username: str
    recovery_token: str
    new_password: str


class CreateAgentCredentialRequest(BaseModel):
    agent_name: str
    scopes: List[str] = Field(default_factory=lambda: [SCOPE_AGENT_READ])
    provider: Optional[str] = None
    model: Optional[str] = None
    ttl_days: int = Field(30, ge=1, le=90)


class ScheduleBetaJobRequest(BaseModel):
    portfolio: str
    schedule_key: str
    scheduled_for: Optional[datetime] = None
    expected_run_key: Optional[str] = None
    max_attempts: int = Field(3, ge=1, le=10)
    backoff_seconds: int = Field(15, ge=1, le=3600)
    window_grace_seconds: int = Field(3600, ge=0, le=86400)
    payload: Dict[str, Any] = Field(default_factory=dict)


class ExecuteBetaJobRequest(BaseModel):
    worker_id: str = "worker-http-1"
    force_retry_now: bool = False


class RecoverStalledJobsRequest(BaseModel):
    stale_after_seconds: int = Field(120, ge=1, le=86400)


class OnboardingStartRequest(BaseModel):
    portfolio: Optional[str] = None
    initial_cash_usd: float = Field(10000.0, ge=100.0, le=1000000.0)


class CoreFlowCompleteRequest(BaseModel):
    portfolio: Optional[str] = None
    unaided: bool = True


class DryRunInviteRequest(BaseModel):
    cohort: str
    recipient_labels: List[str]
    notes: Optional[str] = None
    dry_run: bool = True


# -------------------------------------------------------------
# §1. Admin User Governance (Master Human Only)
# -------------------------------------------------------------
@router.post("/admin/users")
def admin_create_beta_user(
    payload: CreateBetaUserRequest,
    request: Request,
    auth_role: Role = Depends(verify_human_auth),
    db: Session = Depends(get_db),
):
    user = create_beta_user(
        db,
        username=payload.username,
        password=payload.password,
        display_name=payload.display_name,
        email=payload.email,
        cohort=payload.cohort,
        actor_ip=_client_ip(request),
    )
    return {"status": "success", "user": user}


@router.get("/admin/users")
def admin_list_beta_users(
    cohort: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None, alias="status"),
    auth_role: Role = Depends(verify_human_auth),
    db: Session = Depends(get_db),
):
    if not beta_tables_exist(db):
        return {"status": "success", "count": 0, "users": []}
    users = list_beta_users(db, cohort=cohort, status_filter=status_filter)
    return {"status": "success", "count": len(users), "users": users}


@router.post("/admin/users/{user_id}/disable")
def admin_disable_beta_user(
    user_id: str,
    request: Request,
    payload: StatusReasonRequest = StatusReasonRequest(reason="admin_disabled"),
    auth_role: Role = Depends(verify_human_auth),
    db: Session = Depends(get_db),
):
    user = set_beta_user_status(
        db,
        user_id,
        new_status="disabled",
        reason=payload.reason,
        actor_ip=_client_ip(request),
    )
    return {"status": "success", "user": user}


@router.post("/admin/users/{user_id}/revoke")
def admin_revoke_beta_user(
    user_id: str,
    request: Request,
    payload: StatusReasonRequest = StatusReasonRequest(reason="admin_revoked"),
    auth_role: Role = Depends(verify_human_auth),
    db: Session = Depends(get_db),
):
    user = set_beta_user_status(
        db,
        user_id,
        new_status="revoked",
        reason=payload.reason,
        actor_ip=_client_ip(request),
    )
    return {"status": "success", "user": user}


@router.post("/admin/users/{user_id}/recovery-token")
def admin_issue_recovery_token(
    user_id: str,
    request: Request,
    ttl_seconds: int = Query(1800, ge=60, le=86400),
    auth_role: Role = Depends(verify_human_auth),
    db: Session = Depends(get_db),
):
    return issue_recovery_token(
        db,
        user_id,
        issued_by="HUMAN_ADMIN",
        ttl_seconds=ttl_seconds,
        client_ip=_client_ip(request),
    )


@router.get("/admin/users/{user_id}/export")
def admin_export_beta_user(
    user_id: str,
    request: Request,
    auth_role: Role = Depends(verify_human_auth),
    db: Session = Depends(get_db),
):
    return export_beta_user_data(
        db,
        user_id=user_id,
        actor_type="HUMAN_ADMIN",
        client_ip=_client_ip(request),
    )


@router.delete("/admin/users/{user_id}/data")
def admin_delete_beta_user_data(
    user_id: str,
    request: Request,
    auth_role: Role = Depends(verify_human_auth),
    db: Session = Depends(get_db),
):
    return delete_beta_user_data(
        db,
        user_id=user_id,
        actor_type="HUMAN_ADMIN",
        client_ip=_client_ip(request),
    )


@router.get("/admin/audit-events")
def admin_list_audit_events(
    limit: int = Query(100, ge=1, le=500),
    auth_role: Role = Depends(verify_human_auth),
    db: Session = Depends(get_db),
):
    if not beta_tables_exist(db):
        return {"status": "success", "count": 0, "events": []}
    rows = db.query(BetaAuditEvent).order_by(BetaAuditEvent.id.desc()).limit(limit).all()
    return {
        "status": "success",
        "count": len(rows),
        "events": [
            {
                "event_id": e.event_id,
                "actor_type": e.actor_type,
                "actor_user_id": e.actor_user_id,
                "action": e.action,
                "outcome": e.outcome,
                "target_type": e.target_type,
                "target_id": e.target_id,
                "client_ip": e.client_ip,
                "detail": json.loads(e.detail_json or "{}"),
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in rows
        ],
    }


@router.post("/admin/jobs/recover-stalled")
def admin_recover_stalled_jobs(
    request: Request,
    payload: RecoverStalledJobsRequest = RecoverStalledJobsRequest(),
    auth_role: Role = Depends(verify_human_auth),
    db: Session = Depends(get_db),
):
    return recover_stalled_jobs(
        db,
        stale_after_seconds=payload.stale_after_seconds,
        user_id=None,
        client_ip=_client_ip(request),
    )


# -------------------------------------------------------------
# §2. Interactive Beta Sessions & Password Recovery (Workstream 5.1)
# -------------------------------------------------------------
@router.post("/auth/login")
def beta_login(
    payload: BetaLoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    return login_beta_user(
        db,
        username=payload.username,
        password=payload.password,
        client_ip=_client_ip(request),
        request=request,
        response=response,
    )


@router.post("/auth/logout")
def beta_logout(
    request: Request,
    response: Response,
    principal: AuthPrincipal = Depends(_require_beta_user_dep),
    db: Session = Depends(get_db),
):
    return logout_beta_session(db, principal, response, client_ip=_client_ip(request))


@router.post("/auth/recover")
def beta_recover_password(
    payload: BetaRecoveryCompleteRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    return complete_account_recovery(
        db,
        username=payload.username,
        recovery_token=payload.recovery_token,
        new_password=payload.new_password,
        client_ip=_client_ip(request),
    )


@router.get("/auth/me")
def beta_whoami(
    principal: AuthPrincipal = Depends(_require_beta_reader_dep),
    db: Session = Depends(get_db),
):
    user = db.query(BetaUser).filter(BetaUser.user_id == principal.user_id).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account unavailable")
    owned = get_beta_owned_portfolio_set(db, user.user_id, active_only=True)
    return {
        "status": "success",
        "principal_type": principal.principal_type,
        "scopes": sorted(principal.scopes),
        "auth_mechanism": principal.auth_mechanism,
        "user": serialize_beta_user(user),
        "owned_portfolios": owned,
        "mode": "paper",
        "disclosures": BETA_DISCLOSURES,
    }


# -------------------------------------------------------------
# §3. Scoped Revocable Agent Credentials (Workstream 5.1)
# -------------------------------------------------------------
@router.post("/agent-credentials")
def create_my_agent_credential(
    payload: CreateAgentCredentialRequest,
    request: Request,
    principal: AuthPrincipal = Depends(_require_beta_user_dep),
    db: Session = Depends(get_db),
):
    res = create_agent_credential(
        db,
        user_id=principal.user_id,
        agent_name=payload.agent_name,
        scopes=payload.scopes,
        provider=payload.provider,
        model=payload.model,
        ttl_days=payload.ttl_days,
        client_ip=_client_ip(request),
    )
    return {"status": "success", "credential": res}


@router.get("/agent-credentials")
def list_my_agent_credentials(
    principal: AuthPrincipal = Depends(_require_beta_user_dep),
    db: Session = Depends(get_db),
):
    creds = list_agent_credentials(db, user_id=principal.user_id)
    return {"status": "success", "count": len(creds), "credentials": creds}


@router.post("/agent-credentials/{cred_id}/revoke")
def revoke_my_agent_credential(
    cred_id: str,
    request: Request,
    payload: StatusReasonRequest = StatusReasonRequest(reason="owner_revoked"),
    principal: AuthPrincipal = Depends(_require_beta_user_dep),
    db: Session = Depends(get_db),
):
    return revoke_agent_credential(
        db,
        user_id=principal.user_id,
        cred_id=cred_id,
        reason=payload.reason,
        client_ip=_client_ip(request),
    )


# -------------------------------------------------------------
# §4. Onboarding & Disclosures (Workstream 5.4)
# -------------------------------------------------------------
@router.get("/onboarding/disclosures")
def get_beta_disclosures():
    return {"status": "success", **BETA_DISCLOSURES}


@router.post("/onboarding/start")
def start_beta_onboarding(
    request: Request,
    payload: OnboardingStartRequest = OnboardingStartRequest(),
    principal: AuthPrincipal = Depends(_require_beta_user_dep),
    db: Session = Depends(get_db),
):
    return provision_starter_portfolio(
        db,
        user_id=principal.user_id,
        requested_portfolio=payload.portfolio,
        initial_cash_usd=payload.initial_cash_usd,
        client_ip=_client_ip(request),
    )


@router.post("/onboarding/complete-core-flow")
def complete_onboarding_core_flow(
    request: Request,
    payload: CoreFlowCompleteRequest = CoreFlowCompleteRequest(),
    principal: AuthPrincipal = Depends(_require_beta_user_dep),
    db: Session = Depends(get_db),
):
    return record_core_flow_completion(
        db,
        user_id=principal.user_id,
        unaided=payload.unaided,
        portfolio=payload.portfolio,
        client_ip=_client_ip(request),
    )


# -------------------------------------------------------------
# §5. Durable Paper Jobs (Workstream 5.3)
# -------------------------------------------------------------
@router.post("/jobs/schedule")
def schedule_job_endpoint(
    payload: ScheduleBetaJobRequest,
    request: Request,
    principal: AuthPrincipal = Depends(_require_beta_job_writer_dep),
    db: Session = Depends(get_db),
):
    res = schedule_beta_job(
        db,
        user_id=principal.user_id,
        portfolio=payload.portfolio,
        schedule_key=payload.schedule_key,
        scheduled_for=payload.scheduled_for,
        expected_run_key=payload.expected_run_key,
        max_attempts=payload.max_attempts,
        backoff_seconds=payload.backoff_seconds,
        window_grace_seconds=payload.window_grace_seconds,
        payload=payload.payload,
        principal_scopes=principal.scopes,
        client_ip=_client_ip(request),
    )
    return {"status": "success", **res}


@router.post("/jobs/recover-stalled")
def recover_my_stalled_jobs(
    request: Request,
    payload: RecoverStalledJobsRequest = RecoverStalledJobsRequest(),
    principal: AuthPrincipal = Depends(_require_beta_job_writer_dep),
    db: Session = Depends(get_db),
):
    return recover_stalled_jobs(
        db,
        stale_after_seconds=payload.stale_after_seconds,
        user_id=principal.user_id,
        client_ip=_client_ip(request),
    )


@router.post("/jobs/{job_id}/execute")
def execute_job_endpoint(
    job_id: str,
    request: Request,
    payload: ExecuteBetaJobRequest = ExecuteBetaJobRequest(),
    principal: AuthPrincipal = Depends(_require_beta_job_writer_dep),
    db: Session = Depends(get_db),
):
    return execute_beta_job(
        db,
        job_id=job_id,
        worker_id=payload.worker_id,
        user_id=principal.user_id,
        force_retry_now=payload.force_retry_now,
        provider=principal.provider,
        model=principal.model,
        caller_scopes=principal.scopes,
        client_ip=_client_ip(request),
    )


@router.post("/jobs/{job_id}/cancel")
def cancel_job_endpoint(
    job_id: str,
    request: Request,
    principal: AuthPrincipal = Depends(_require_beta_job_writer_dep),
    db: Session = Depends(get_db),
):
    return cancel_beta_job(
        db,
        job_id=job_id,
        user_id=principal.user_id,
        caller_scopes=principal.scopes,
        client_ip=_client_ip(request),
    )


@router.get("/jobs")
def list_jobs_endpoint(
    portfolio: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None, alias="status"),
    principal: AuthPrincipal = Depends(_require_beta_reader_dep),
    db: Session = Depends(get_db),
):
    jobs = list_beta_jobs(
        db,
        user_id=principal.user_id,
        portfolio=portfolio,
        status_filter=status_filter,
    )
    return {"status": "success", "count": len(jobs), "jobs": jobs}


@router.get("/jobs/{job_id}")
def get_job_endpoint(
    job_id: str,
    principal: AuthPrincipal = Depends(_require_beta_reader_dep),
    db: Session = Depends(get_db),
):
    return {"status": "success", "job": get_beta_job(db, job_id=job_id, user_id=principal.user_id)}


# -------------------------------------------------------------
# §6. Self-Service Privacy Export & Cascade Deletion (Workstream 5.4)
# -------------------------------------------------------------
@router.get("/privacy/export")
def self_export_my_data(
    request: Request,
    principal: AuthPrincipal = Depends(_require_beta_user_dep),
    db: Session = Depends(get_db),
):
    return export_beta_user_data(
        db,
        user_id=principal.user_id,
        actor_type="BETA_USER",
        client_ip=_client_ip(request),
    )


@router.delete("/privacy/account")
def self_delete_my_account(
    request: Request,
    response: Response,
    principal: AuthPrincipal = Depends(_require_beta_user_dep),
    db: Session = Depends(get_db),
):
    res = delete_beta_user_data(
        db,
        user_id=principal.user_id,
        actor_type="BETA_USER",
        client_ip=_client_ip(request),
    )
    response.delete_cookie(key=BETA_SESSION_COOKIE, path="/")
    return res


# -------------------------------------------------------------
# §7. Inert Cohort Preparation & Measurement (Workstream 5.6 Prep Only)
# -------------------------------------------------------------
@router.post("/cohort/dry-run-invites")
def cohort_prepare_dry_run_invites(
    payload: DryRunInviteRequest,
    request: Request,
    auth_role: Role = Depends(verify_human_auth),
    db: Session = Depends(get_db),
):
    return prepare_dry_run_invites(
        db,
        cohort=payload.cohort,
        recipient_labels=payload.recipient_labels,
        notes=payload.notes,
        dry_run=payload.dry_run,
        client_ip=_client_ip(request),
    )


@router.get("/cohort/invites")
def cohort_list_dry_run_invites(
    cohort: Optional[str] = Query(None),
    auth_role: Role = Depends(verify_human_auth),
    db: Session = Depends(get_db),
):
    if not beta_tables_exist(db):
        return {"status": "success", "count": 0, "invites": []}
    rows = list_dry_run_invites(db, cohort=cohort)
    return {"status": "success", "count": len(rows), "invites": rows}


@router.get("/cohort/metrics")
def cohort_get_metrics(
    cohort: Optional[str] = Query(None),
    auth_role: Role = Depends(verify_human_auth),
    db: Session = Depends(get_db),
):
    if not beta_tables_exist(db):
        return {"status": "success", "cohort": cohort or "all", "dry_run_invites_prepared": 0, "real_invites_sent": 0}
    return {"status": "success", **get_cohort_metrics(db, cohort=cohort)}


@router.post("/cohort/dispatch-live")
def cohort_dispatch_live_disabled(auth_role: Role = Depends(verify_human_auth)):
    dispatch_live_invites_refusal()
    return {"status": "unreachable"}
