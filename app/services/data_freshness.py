"""Data Freshness Evaluation Engine for Personal Alpha Research Journal."""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.services.trading_calendar import get_market_session

UTC = timezone.utc
DEFAULT_MAX_MARKET_LATENCY = 900.0   # 15 minutes
DEFAULT_MAX_SOURCE_LATENCY = 86400.0  # 24 hours


def _to_utc_dt(val: Any) -> Optional[datetime]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.replace(tzinfo=UTC) if val.tzinfo is None else val.astimezone(UTC)
    if isinstance(val, str):
        try:
            return datetime.fromisoformat(val.replace("Z", "+00:00")).astimezone(UTC)
        except Exception:
            return None
    return None


def evaluate_decision_freshness(
    market_ts: Optional[Any],
    observed_ts: Optional[Any],
    source_ts: Optional[Any] = None,
    now_utc: Optional[datetime] = None,
    max_market_latency: float = DEFAULT_MAX_MARKET_LATENCY,
    max_source_latency: float = DEFAULT_MAX_SOURCE_LATENCY,
) -> Dict[str, Any]:
    """Evaluate data freshness for a single decision record."""
    if now_utc is None:
        now_utc = datetime.now(UTC)
    elif now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=UTC)

    market_dt = _to_utc_dt(market_ts)
    observed_dt = _to_utc_dt(observed_ts)
    source_dt = _to_utc_dt(source_ts)

    session_info = get_market_session(now_utc)
    is_market_active = session_info["is_open"]

    market_lag = (observed_dt - market_dt).total_seconds() if (observed_dt and market_dt) else None
    source_lag = (observed_dt - source_dt).total_seconds() if (observed_dt and source_dt) else None
    observation_age = (now_utc - observed_dt).total_seconds() if observed_dt else None

    if market_dt is None or observed_dt is None:
        freshness = "UNKNOWN"
        is_fresh = False
    elif (market_lag is not None and market_lag < 0) or (source_lag is not None and source_lag < 0):
        # Time anomaly: observed before source or market
        freshness = "ANOMALY"
        is_fresh = False
    elif market_lag is not None and market_lag > max_market_latency:
        freshness = "STALE"
        is_fresh = False
    elif observation_age is not None and observation_age > max_market_latency and is_market_active:
        freshness = "STALE"
        is_fresh = False
    else:
        freshness = "FRESH"
        is_fresh = True

    retry_eligible = is_market_active and (freshness == "STALE" or freshness == "ANOMALY")

    return {
        "freshness": freshness,
        "is_fresh": is_fresh,
        "market_lag_seconds": round(market_lag, 3) if market_lag is not None else None,
        "source_lag_seconds": round(source_lag, 3) if source_lag is not None else None,
        "observation_age_seconds": round(observation_age, 3) if observation_age is not None else None,
        "retry_eligible": retry_eligible,
        "market_session": session_info["session"],
    }


def evaluate_portfolio_freshness(
    runs: List[Dict[str, Any]],
    decisions: List[Dict[str, Any]],
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Calculate aggregate freshness overview across a portfolio's journal."""
    if now_utc is None:
        now_utc = datetime.now(UTC)
    elif now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=UTC)

    session_info = get_market_session(now_utc)

    fresh_count = 0
    stale_count = 0
    unknown_count = 0
    anomaly_count = 0

    latest_market_ts: Optional[datetime] = None
    latest_observed_ts: Optional[datetime] = None
    retry_eligible_decisions: List[str] = []

    for d in decisions:
        res = evaluate_decision_freshness(
            market_ts=d.get("market_ts"),
            observed_ts=d.get("observed_ts"),
            source_ts=d.get("source_ts"),
            now_utc=now_utc,
        )
        status = res["freshness"]
        if status == "FRESH":
            fresh_count += 1
        elif status == "STALE":
            stale_count += 1
        elif status == "UNKNOWN":
            unknown_count += 1
        else:
            anomaly_count += 1

        if res["retry_eligible"]:
            retry_eligible_decisions.append(d.get("decision_id", ""))

        m_dt = _to_utc_dt(d.get("market_ts"))
        if m_dt and (latest_market_ts is None or m_dt > latest_market_ts):
            latest_market_ts = m_dt

        o_dt = _to_utc_dt(d.get("observed_ts"))
        if o_dt and (latest_observed_ts is None or o_dt > latest_observed_ts):
            latest_observed_ts = o_dt

    total_evaluated = len(decisions)
    if total_evaluated == 0:
        overall = "UNKNOWN"
    elif stale_count > 0:
        overall = "STALE"
    elif fresh_count > 0:
        overall = "FRESH"
    else:
        overall = "UNKNOWN"

    return {
        "overall_freshness": overall,
        "total_runs": len(runs),
        "total_decisions": total_evaluated,
        "fresh_count": fresh_count,
        "stale_count": stale_count,
        "unknown_count": unknown_count,
        "anomaly_count": anomaly_count,
        "latest_market_ts": latest_market_ts.isoformat() if latest_market_ts else None,
        "latest_observed_ts": latest_observed_ts.isoformat() if latest_observed_ts else None,
        "retry_eligible_count": len(retry_eligible_decisions),
        "retry_eligible_decision_ids": retry_eligible_decisions,
        "market_session": session_info["session"],
        "is_market_open": session_info["is_open"],
    }
