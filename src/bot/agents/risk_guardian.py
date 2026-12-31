"""Agent 6 : RiskGuardian — Gère le stop-loss (-18 %), take-profit et trailing stop."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from bot.config import RiskGuardianConfig
from bot.models import PaperPosition


@dataclass
class ExitSignal:
    should_exit: bool
    reason: str


class RiskGuardianAgent:
    """Surveille en continu les positions ouvertes pour protéger le capital."""

    name = "RiskGuardian"

    def __init__(self, config: RiskGuardianConfig) -> None:
        self._config = config

    def evaluate_position(
        self,
        position: PaperPosition,
        current_price_usd: float,
        now: datetime | None = None,
    ) -> ExitSignal:
        position.current_price_usd = current_price_usd
        if current_price_usd > position.highest_price_usd:
            position.highest_price_usd = current_price_usd

        now_dt = now or datetime.now(timezone.utc)
        position.last_updated_at = now_dt.isoformat()

        entry_ref = position.effective_entry_price_usd
        if entry_ref <= 0:
            return ExitSignal(should_exit=False, reason="Prix d'entrée invalide")

        pnl_pct = (current_price_usd - entry_ref) / entry_ref
        peak_pnl_pct = (position.highest_price_usd - entry_ref) / entry_ref

        if pnl_pct <= self._config.stop_loss_pct:
            return ExitSignal(
                should_exit=True,
                reason=f"STOP_LOSS ({pnl_pct * 100:.1f}% <= {self._config.stop_loss_pct * 100:.0f}%)",
            )

        if pnl_pct >= self._config.take_profit_pct:
            return ExitSignal(
                should_exit=True,
                reason=f"TAKE_PROFIT (+{pnl_pct * 100:.1f}% >= +{self._config.take_profit_pct * 100:.0f}%)",
            )

        if peak_pnl_pct >= self._config.trailing_activation_pct and position.highest_price_usd > 0:
            drawdown_from_peak = (current_price_usd - position.highest_price_usd) / position.highest_price_usd
            if drawdown_from_peak <= -self._config.trailing_callback_pct:
                return ExitSignal(
                    should_exit=True,
                    reason=(
                        f"TRAILING_STOP (pic +{peak_pnl_pct * 100:.1f}%, "
                        f"repli {drawdown_from_peak * 100:.1f}%)"
                    ),
                )

        opened_dt = datetime.fromisoformat(position.opened_at)
        held_minutes = (now_dt - opened_dt).total_seconds() / 60.0
        if held_minutes >= self._config.max_hold_minutes:
            return ExitSignal(
                should_exit=True,
                reason=f"MAX_HOLD_TIMEOUT ({held_minutes:.0f} min)",
            )

        return ExitSignal(should_exit=False, reason="HOLD")
