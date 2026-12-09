"""Separate long-lived dashboard reads from short-lived, explicitly unlocked actions."""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from app.database import SessionLocal, ApiTokenVault
from app.dashboard_database import DashboardSession

READ_TTL = 12 * 60 * 60
ACTION_TTL = 15 * 60
PREFIX = "wds_"


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def aware(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def issue_session(role, enable_actions=True):
    raise HTTPException(
        status_code=410,
        detail="Gone: Legacy dashboard session issuance has been retired; sign in via /login (Google Owner Login)",
    )


def authenticate_session(token, require_action=False):
    raise HTTPException(
        status_code=401,
        detail="Unauthorized: Legacy dashboard session authentication has been retired; use Google Owner Login",
    )


def revoke_session(token):
    if not token or not token.startswith(PREFIX):
        return
    with SessionLocal() as db:
        hashed = digest(token)
        db.query(DashboardSession).filter(
            (DashboardSession.read_hash == hashed) | (DashboardSession.action_hash == hashed)
        ).delete(synchronize_session=False)
        db.commit()
