"""Neutral Agent Positions domain DTOs and attribution metadata schemas.

Positions and cash remain portfolio-owned over the existing `muse_positions`
storage mapping. Agent identity and provider/model metadata belong on the
decision/execution trail as attribution metadata, never as an authorization
mechanism.
"""

from typing import List, Optional
from pydantic import BaseModel, Field


class AgentAttribution(BaseModel):
    """Attribution metadata for runs, decisions, and orders.

    `agent_id` is server-derived from authenticated role when certified by
    server-owned evidence; `provider` and `model` are descriptive
    client-reported metadata, never independent proof of runtime identity.
    """

    agent_id: Optional[str] = Field(
        default=None,
        description="Stable server-derived agent identity, or null when historical/server evidence is absent.",
    )
    provider: Optional[str] = Field(
        default=None,
        description="Separately recorded descriptive model provider metadata (client-reported, e.g. 'xai', 'openai').",
    )
    model: Optional[str] = Field(
        default=None,
        description="Separately recorded descriptive model/version metadata (client-reported, e.g. 'grok-3', 'gpt-4o').",
    )
    attribution_source: str = Field(
        default="unknown_legacy",
        description="Origin of certified agent_id: 'server_derived' or 'unknown_legacy'.",
    )
    metadata_source: Optional[str] = Field(
        default=None,
        description="Origin of descriptive provider/model metadata ('client_reported' or null when unverified/absent).",
    )


class AgentPosition(BaseModel):
    """Neutral domain DTO for a portfolio-owned position backed by `muse_positions`."""

    symbol: str
    qty: float
    avg_cost: float
    last_price: float
    market_value: float
    unrealized_pnl: float
    currency: str = "USD"
    portfolio: str = "main"
    mode: str = "paper"
    ownership: str = "portfolio"

    def to_legacy_dict(self) -> dict:
        """Return the exact legacy position dictionary shape for `/api/muse/portfolio`."""
        return {
            "symbol": self.symbol,
            "qty": self.qty,
            "avg_cost": self.avg_cost,
            "last_price": self.last_price,
            "market_value": self.market_value,
            "unrealized_pnl": self.unrealized_pnl,
            "currency": self.currency,
        }


class AgentPositionsResponse(BaseModel):
    """Neutral portfolio-owned Agent Positions response DTO."""

    status: str = "success"
    portfolio: str
    mode: str
    ownership: str = "portfolio"
    account_id: str
    cash: float
    total_market_value: float
    nav: float
    high_water_mark_usd: float
    drawdown_pct: float
    max_drawdown_limit_pct: float
    auto_drawdown_halt_enabled: bool
    trading_halted: bool
    kill_switch_policy: str
    currency: str = "USD"
    position_count: int
    positions: List[AgentPosition]
    updated_at: str
    label: Optional[str] = None
