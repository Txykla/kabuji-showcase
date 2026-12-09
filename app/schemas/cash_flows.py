from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class SnapshotReference(BaseModel):
    snapshot_id: int = Field(gt=0)


class CashFlowFields(BaseModel):
    kind: Literal['deposit', 'withdrawal']
    currency: Literal['THB', 'USD']
    amount: Decimal = Field(gt=0, max_digits=15, decimal_places=2)
    fx_rate: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=8)
    occurred_at: datetime
    note: str | None = Field(default=None, max_length=250)

    @field_validator('occurred_at')
    @classmethod
    def valid_date(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError('Date must include its timezone')
        if value > datetime.now(timezone.utc) + timedelta(minutes=1):
            raise ValueError('Future cash flows cannot be recorded')
        return value.astimezone(timezone.utc)


class CashFlowCreate(SnapshotReference, CashFlowFields):
    idempotency_key: str = Field(min_length=16, max_length=64, pattern=r'^[a-zA-Z0-9_-]+$')


class DriveSourceUpdate(SnapshotReference):
    link: str | None = Field(max_length=1024)


class DriveSyncRequest(SnapshotReference):
    link: str = Field(min_length=1, max_length=1024)
