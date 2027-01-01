"""Modèles de données partagés entre les 8 agents."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class TokenCandidate:
    """Paire Solana enrichie provenant de DexScreener."""

    mint: str
    symbol: str
    name: str
    pair_address: str
    dex_id: str
    url: str
    price_usd: float
    fdv_usd: float
    market_cap_usd: float
    liquidity_usd: float | None
    volume_m5_usd: float
    volume_h1_usd: float
    volume_h24_usd: float
    buys_m5: int
    sells_m5: int
    buys_h1: int
    sells_h1: int
    price_change_m5_pct: float
    price_change_h1_pct: float
    pair_created_at_ms: int | None
    age_minutes: float | None = None
    websites: list[str] = field(default_factory=list)
    socials: list[str] = field(default_factory=list)

    @property
    def is_prebond_pumpfun(self) -> bool:
        return self.dex_id == "pumpfun" and self.liquidity_usd is None


@dataclass
class NarrativeDecision:
    """Résultat de la stratégie Réflexion -> Décision -> Risque par Groq IA."""

    passed: bool
    decision: str
    narrative_score: int
    confidence: int
    risk_level: str
    size_multiplier: float
    used_ai: bool
    reflexion: str
    risque_detail: str
    reason: str
    research_summary: dict[str, Any] = field(default_factory=dict)


@dataclass
class MomentumSignal:
    """Résultat de l'analyse de momentum par l'agent Volume."""

    passed: bool
    spike_ratio: float
    buy_sell_ratio: float
    reason: str


@dataclass
class RugCheckReport:
    """Résultat de l'analyse de sécurité par l'agent Rug-Check."""

    mint: str
    passed: bool
    score: int
    score_normalised: int
    lp_locked_pct: float
    top10_holders_pct: float = 0.0
    insiders_detected: int = 0
    rugged: bool = False
    risks: list[dict[str, Any]] = field(default_factory=list)
    reason: str = ""
    api_error: bool = False


@dataclass
class SizingDecision:
    """Allocation calculée par l'agent Sizer."""

    approved: bool
    allocation_usd: float
    equity_snapshot_usd: float
    reason: str


@dataclass
class PaperPosition:
    """Position ouverte en paper trading."""

    id: int
    mint: str
    symbol: str
    name: str
    pair_address: str
    dex_id: str
    url: str
    entry_price_usd: float
    effective_entry_price_usd: float
    current_price_usd: float
    highest_price_usd: float
    quantity_tokens: float
    invested_usd: float
    entry_fee_usd: float
    entry_slippage_pct: float
    opened_at: str
    last_updated_at: str
    status: str = "OPEN"
    partial_tp_taken: bool = False

    @property
    def unrealized_value_usd(self) -> float:
        return self.quantity_tokens * self.current_price_usd

    @property
    def unrealized_pnl_usd(self) -> float:
        return self.unrealized_value_usd - self.invested_usd

    @property
    def unrealized_pnl_pct(self) -> float:
        if self.effective_entry_price_usd <= 0:
            return 0.0
        return (self.current_price_usd - self.effective_entry_price_usd) / self.effective_entry_price_usd


@dataclass
class ClosedTrade:
    """Trade clôturé en paper trading."""

    id: int
    mint: str
    symbol: str
    name: str
    pair_address: str
    dex_id: str
    url: str
    entry_price_usd: float
    exit_price_usd: float
    invested_usd: float
    proceeds_usd: float
    total_fees_usd: float
    pnl_usd: float
    pnl_pct: float
    exit_reason: str
    opened_at: str
    closed_at: str


@dataclass
class AgentEvent:
    """Événement structuré émis par l'un des 8 agents."""

    timestamp: str
    agent: str
    action: str
    symbol: str
    mint: str
    details: str
    level: str = "INFO"
