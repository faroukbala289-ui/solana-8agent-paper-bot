"""Agent 6 : RiskGuardian — Gère Stop-Loss, Partial Take-Profit (+20%), Break-Even et Trailing Stop."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from bot.config import RiskGuardianConfig
from bot.models import PaperPosition


@dataclass
class ExitSignal:
    should_exit: bool
    reason: str
    exit_fraction: float = 1.0


class RiskGuardianAgent:
    """Surveille en continu les positions ouvertes pour protéger et laisser courir les gains."""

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

        # 1. Stop-Loss ou Break-Even si la prise de profit partielle a déjà été encaissée
        if position.partial_tp_taken and self._config.move_sl_to_breakeven:
            if pnl_pct <= 0.0:
                return ExitSignal(
                    should_exit=True,
                    reason=f"BREAKEVEN_STOP ({pnl_pct * 100:+.1f}% <= 0%)",
                    exit_fraction=1.0,
                )
        elif pnl_pct <= self._config.stop_loss_pct:
            return ExitSignal(
                should_exit=True,
                reason=f"STOP_LOSS ({pnl_pct * 100:.1f}% <= {self._config.stop_loss_pct * 100:.0f}%)",
                exit_fraction=1.0,
            )

        # 2. Prise de profit partielle (vend 50 % à +20 %, laisse courir les 50 % restants)
        if (
            self._config.partial_tp_enabled
            and not position.partial_tp_taken
            and pnl_pct >= self._config.partial_tp_trigger_pct
        ):
            pct_sold = int(round(self._config.partial_tp_sell_ratio * 100))
            return ExitSignal(
                should_exit=True,
                reason=(
                    f"PARTIAL_TP_{pct_sold}% (+{pnl_pct * 100:.1f}% >= "
                    f"+{self._config.partial_tp_trigger_pct * 100:.0f}%)"
                ),
                exit_fraction=self._config.partial_tp_sell_ratio,
            )

        # 3. Take-Profit complet uniquement si le mode partiel est désactivé
        if not self._config.partial_tp_enabled and pnl_pct >= self._config.take_profit_pct:
            return ExitSignal(
                should_exit=True,
                reason=f"TAKE_PROFIT (+{pnl_pct * 100:.1f}% >= +{self._config.take_profit_pct * 100:.0f}%)",
                exit_fraction=1.0,
            )

        # 4. Trailing Stop (sans plafond après Partial TP)
        if peak_pnl_pct >= self._config.trailing_activation_pct and position.highest_price_usd > 0:
            drawdown_from_peak = (current_price_usd - position.highest_price_usd) / position.highest_price_usd
            if drawdown_from_peak <= -self._config.trailing_callback_pct:
                return ExitSignal(
                    should_exit=True,
                    reason=(
                        f"TRAILING_STOP (pic +{peak_pnl_pct * 100:.1f}%, "
                        f"repli {drawdown_from_peak * 100:.1f}%)"
                    ),
                    exit_fraction=1.0,
                )

        # 5. Timeout de stagnation
        opened_dt = datetime.fromisoformat(position.opened_at)
        held_minutes = (now_dt - opened_dt).total_seconds() / 60.0
        if held_minutes >= self._config.max_hold_minutes:
            return ExitSignal(
                should_exit=True,
                reason=f"MAX_HOLD_TIMEOUT ({held_minutes:.0f} min)",
                exit_fraction=1.0,
            )

        return ExitSignal(should_exit=False, reason="HOLD", exit_fraction=1.0)
