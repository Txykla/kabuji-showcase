from typing import List, Optional

from pydantic import BaseModel, Field


class MuseRunRecord(BaseModel):
    run_id: str
    timestamp: str
    agent: str = "Meta Muse (Synthetic)"
    portfolio: str
    status: str
    duration_seconds: float
    model_used: Optional[str] = None
    is_synthetic: bool = True
    environment: str = "mock_sandbox"
    summary: str


class MuseRunsResponse(BaseModel):
    runs: List[MuseRunRecord]
    total: int
    is_synthetic: bool = True


class ExecutionPhase(BaseModel):
    phase_name: str
    status: str
    duration_seconds: float
    details: str
    is_synthetic: bool = True


class TradeSignal(BaseModel):
    ticker: str
    action: str
    confidence: float
    target_price: Optional[float] = None
    stop_loss: Optional[float] = None
    rationale: str
    is_synthetic: bool = True


class MuseRunDetail(BaseModel):
    run_id: str
    timestamp: str
    agent: str = "Meta Muse (Synthetic)"
    portfolio: str
    status: str
    duration_seconds: float
    model_used: Optional[str] = None
    is_synthetic: bool = True
    environment: str = "mock_sandbox"
    summary: str
    failure_reason: Optional[str] = None
    phases: List[ExecutionPhase] = Field(default_factory=list)
    signals: List[TradeSignal] = Field(default_factory=list)


class LogEntry(BaseModel):
    timestamp: str
    level: str
    message: str


class MuseRunLogsResponse(BaseModel):
    run_id: str
    is_synthetic: bool = True
    logs: List[LogEntry] = Field(default_factory=list)