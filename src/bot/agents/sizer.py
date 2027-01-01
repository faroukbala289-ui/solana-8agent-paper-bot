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

    def size_position(
        self,
        cash_usd: float,
        open_positions: list[PaperPosition],
        scale_multiplier: float = 1.0,
    ) -> SizingDecision:
        equity = self.compute_equity(cash_usd, open_positions)

        if len(open_positions) >= self._config.max_open_positions:
            return SizingDecision(
                approved=False,
                allocation_usd=0.0,
                equity_snapshot_usd=equity,
                reason=f"Nombre max de positions atteint ({len(open_positions)}/{self._config.max_open_positions})",
            )

        mult = min(1.0, max(0.25, float(scale_multiplier)))
        max_allowed = round(equity * self._config.max_position_pct * mult, 2)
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
            reason=(
                f"Allocation ${allocation:.2f} ({self._config.max_position_pct * mult * 100:.1f}% "
                f"de ${equity:.2f}, facteur risque {mult:.2f}x)"
            ),
        )
