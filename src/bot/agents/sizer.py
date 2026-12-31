"""Agent 4 : Sizer — Plafonne chaque position à 20 % max du capital."""

from __future__ import annotations

from bot.config import PortfolioConfig
from bot.models import PaperPosition, SizingDecision


class SizerAgent:
    """Calcule la taille de position autorisée en protégeant le capital."""

    name = "Sizer"

    def __init__(self, config: PortfolioConfig) -> None:
        self._config = config

    def compute_equity(self, cash_usd: float, open_positions: list[PaperPosition]) -> float:
        unrealized_total = sum(pos.unrealized_value_usd for pos in open_positions)
        return cash_usd + unrealized_total

    def size_position(self, cash_usd: float, open_positions: list[PaperPosition]) -> SizingDecision:
        equity = self.compute_equity(cash_usd, open_positions)

        if len(open_positions) >= self._config.max_open_positions:
            return SizingDecision(
                approved=False,
                allocation_usd=0.0,
                equity_snapshot_usd=equity,
                reason=f"Nombre max de positions atteint ({len(open_positions)}/{self._config.max_open_positions})",
            )

        max_allowed = round(equity * self._config.max_position_pct, 2)
        allocation = round(min(max_allowed, cash_usd), 2)

        if allocation < self._config.min_trade_usd:
            return SizingDecision(
                approved=False,
                allocation_usd=0.0,
                equity_snapshot_usd=equity,
                reason=f"Cash disponible insuffisant (${cash_usd:.2f}, min ${self._config.min_trade_usd:.2f})",
            )

        return SizingDecision(
            approved=True,
            allocation_usd=allocation,
            equity_snapshot_usd=equity,
            reason=f"Allocation ${allocation:.2f} (<= {self._config.max_position_pct * 100:.0f}% de ${equity:.2f})",
        )
