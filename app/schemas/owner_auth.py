"""Pydantic schemas for single-owner Google OIDC authentication and session lifecycle."""

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class ActionUnlockRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    secret: str = Field(..., min_length=1, max_length=512)


class OwnerProfileOut(BaseModel):
    user_id: str
    role: str = "owner"
    display_name: Optional[str] = None
    email_masked: Optional[str] = None
    portfolio_key: str = "personal_primary"
    portfolio: str = "main"
    binding_mode: str = "cached_snapshot"


class OwnerSessionOut(BaseModel):
    session_id: str
    auth_method: str = "google_oidc"
    scope: str = "owner_read"
    created_at: str
    last_activity_at: str
    idle_expires_at: str
    expires_at: str
    action_unlocked: bool = False
    action_expires_at: Optional[str] = None


class OwnerMeResponse(BaseModel):
    authenticated: bool = True
    principal_type: str = "owner_google_read"
    owner: OwnerProfileOut
    session: OwnerSessionOut
    csrf_token: str


class KeepaliveResponse(BaseModel):
    status: str = "success"
    session: OwnerSessionOut


class LogoutResponse(BaseModel):
    status: str = "success"
    message: str


class ActionUnlockResponse(BaseModel):
    status: str = "success"
    action_token: str
    action_expires_at: str
    ttl_seconds: int
    session: OwnerSessionOut


class ActionLockResponse(BaseModel):
    status: str = "success"
    message: str
    action_unlocked: bool = False
