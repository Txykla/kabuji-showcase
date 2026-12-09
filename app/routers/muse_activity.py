from typing import Optional, List
from fastapi import APIRouter, Path, Query, HTTPException, status
from app.schemas.muse_activity import (
    MuseRunRecord,
    MuseRunsResponse,
    ExecutionPhase,
    TradeSignal,
    MuseRunDetail,
    LogEntry,
    MuseRunLogsResponse,
)

router = APIRouter(prefix="/api/v1/muse", tags=["muse"])

# Synthetic Mock Store for Pilot 2 Contract
MOCK_SUMMARY_RUNS: List[MuseRunRecord] = [
    MuseRunRecord(
        run_id="run-20261102-090000",
        timestamp="2026-11-02T09:00:00Z",
        agent="Meta Muse (Synthetic)",
        portfolio="paper_momentum",
        status="completed",
        duration_seconds=12.4,
        model_used="deepseek-ai/deepseek-v4-flash-0731",
        is_synthetic=True,
        environment="mock_sandbox",
        summary="Market check completed. Scanned 15 tickers, 2 signals generated.",
    ),
    MuseRunRecord(
        run_id="run-20261102-083000",
        timestamp="2026-11-02T08:30:00Z",
        agent="Meta Muse (Synthetic)",
        portfolio="paper_momentum",
        status="completed",
        duration_seconds=9.1,
        model_used=None,
        is_synthetic=True,
        environment="mock_sandbox",
        summary="Market check completed. Scanned 15 tickers, no trade triggers.",
    ),
    MuseRunRecord(
        run_id="run-20261102-080000",
        timestamp="2026-11-02T08:00:00Z",
        agent="Meta Muse (Synthetic)",
        portfolio="paper_news",
        status="failed",
        duration_seconds=3.1,
        model_used=None,
        is_synthetic=True,
        environment="mock_sandbox",
        summary="Execution aborted due to upstream network failure.",
    ),
]

MOCK_RUN_DETAILS = {
    "run-20261102-090000": MuseRunDetail(
        run_id="run-20261102-090000",
        timestamp="2026-11-02T09:00:00Z",
        agent="Meta Muse (Synthetic)",
        portfolio="paper_momentum",
        status="completed",
        duration_seconds=12.4,
        model_used="deepseek-ai/deepseek-v4-flash-0731",
        is_synthetic=True,
        environment="mock_sandbox",
        summary="Market check completed. Scanned 15 tickers, 2 signals generated.",
        failure_reason=None,
        phases=[
            ExecutionPhase(
                phase_name="data_ingestion",
                status="completed",
                duration_seconds=3.2,
                details="Fetched synthetic quotes for 15 tickers.",
                is_synthetic=True,
            ),
            ExecutionPhase(
                phase_name="signal_generation",
                status="completed",
                duration_seconds=6.8,
                details="2 momentum breakout signals identified (synthetic).",
                is_synthetic=True,
            ),
            ExecutionPhase(
                phase_name="risk_filter",
                status="completed",
                duration_seconds=2.4,
                details="All position sizing checks passed (portfolio risk < 2%).",
                is_synthetic=True,
            ),
        ],
        signals=[
            TradeSignal(
                ticker="AAPL",
                action="BUY",
                confidence=0.88,
                target_price=235.50,
                stop_loss=222.00,
                rationale="Breakout above 20-day EMA with expanding volume (synthetic rule).",
                is_synthetic=True,
            ),
            TradeSignal(
                ticker="NVDA",
                action="BUY",
                confidence=0.82,
                target_price=145.00,
                stop_loss=134.00,
                rationale="Bullish continuation pattern on AI semiconductor momentum (synthetic rule).",
                is_synthetic=True,
            ),
        ],
    ),
    "run-20261102-083000": MuseRunDetail(
        run_id="run-20261102-083000",
        timestamp="2026-11-02T08:30:00Z",
        agent="Meta Muse (Synthetic)",
        portfolio="paper_momentum",
        status="completed",
        duration_seconds=9.1,
        model_used=None,
        is_synthetic=True,
        environment="mock_sandbox",
        summary="Market check completed. Scanned 15 tickers, no trade triggers.",
        failure_reason=None,
        phases=[
            ExecutionPhase(
                phase_name="data_ingestion",
                status="completed",
                duration_seconds=3.0,
                details="Synthetic quotes fetched.",
                is_synthetic=True,
            ),
            ExecutionPhase(
                phase_name="signal_generation",
                status="completed",
                duration_seconds=4.5,
                details="No threshold crossed.",
                is_synthetic=True,
            ),
            ExecutionPhase(
                phase_name="risk_filter",
                status="completed",
                duration_seconds=1.6,
                details="No actions to evaluate.",
                is_synthetic=True,
            ),
        ],
        signals=[],
    ),
    "run-20261102-080000": MuseRunDetail(
        run_id="run-20261102-080000",
        timestamp="2026-11-02T08:00:00Z",
        agent="Meta Muse (Synthetic)",
        portfolio="paper_news",
        status="failed",
        duration_seconds=3.1,
        model_used=None,
        is_synthetic=True,
        environment="mock_sandbox",
        summary="Execution aborted due to upstream network failure.",
        failure_reason="Synthetic simulation: HTTP 504 Gateway Timeout while contacting news feed.",
        phases=[
            ExecutionPhase(
                phase_name="data_ingestion",
                status="failed",
                duration_seconds=3.1,
                details="HTTP 504 Gateway Timeout while contacting mock news feed.",
                is_synthetic=True,
            ),
        ],
        signals=[],
    ),
}

MOCK_LOGS = {
    "run-20261102-090000": [
        LogEntry(timestamp="2026-11-02T09:00:01Z", level="INFO", message="Initiated Meta Muse scheduled market scan (synthetic test)."),
        LogEntry(timestamp="2026-11-02T09:00:04Z", level="INFO", message="Quotes retrieved for 15 tickers in paper_momentum universe."),
        LogEntry(timestamp="2026-11-02T09:00:10Z", level="INFO", message="Generated BUY signal for AAPL (confidence: 0.88)."),
        LogEntry(timestamp="2026-11-02T09:00:11Z", level="INFO", message="Generated BUY signal for NVDA (confidence: 0.82)."),
        LogEntry(timestamp="2026-11-02T09:00:12Z", level="INFO", message="Market scan finished in 12.4s. Zero errors."),
    ],
    "run-20261102-083000": [
        LogEntry(timestamp="2026-11-02T08:30:01Z", level="INFO", message="Scan initiated for paper_momentum."),
        LogEntry(timestamp="2026-11-02T08:30:05Z", level="INFO", message="No actionable signals found."),
        LogEntry(timestamp="2026-11-02T08:30:09Z", level="INFO", message="Execution complete."),
    ],
    "run-20261102-080000": [
        LogEntry(timestamp="2026-11-02T08:00:01Z", level="INFO", message="Scan initiated for paper_news."),
        LogEntry(timestamp="2026-11-02T08:00:03Z", level="ERROR", message="Synthetic simulation: HTTP 504 Gateway Timeout while contacting news feed."),
        LogEntry(timestamp="2026-11-02T08:00:03Z", level="WARN", message="Execution aborted with failure status."),
    ],
}


@router.get("/runs", response_model=MuseRunsResponse)
def get_muse_runs(
    limit: int = Query(default=10, ge=1, le=50),
    status: Optional[str] = Query(default=None),
) -> MuseRunsResponse:
    filtered = MOCK_SUMMARY_RUNS
    if status is not None:
        filtered = [r for r in filtered if r.status == status]
    filtered = filtered[:limit]
    return MuseRunsResponse(runs=filtered, total=len(filtered), is_synthetic=True)


@router.get("/runs/{run_id}", response_model=MuseRunDetail)
def get_run_detail(
    run_id: str = Path(..., pattern=r"^run-[0-9]{8}-[0-9]{6}$"),
) -> MuseRunDetail:
    detail = MOCK_RUN_DETAILS.get(run_id)
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Run '{run_id}' not found",
        )
    return detail


@router.get("/runs/{run_id}/logs", response_model=MuseRunLogsResponse)
def get_run_logs(
    run_id: str = Path(..., pattern=r"^run-[0-9]{8}-[0-9]{6}$"),
) -> MuseRunLogsResponse:
    if run_id not in MOCK_RUN_DETAILS:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Run '{run_id}' not found",
        )
    logs = MOCK_LOGS.get(run_id, [])
    return MuseRunLogsResponse(run_id=run_id, is_synthetic=True, logs=logs)
