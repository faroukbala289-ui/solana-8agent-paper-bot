"""Agent 2 : Volume & Momentum — Détecte les pics réels de volume et pression acheteuse."""

from __future__ import annotations

from bot.config import VolumeMomentumConfig
from bot.models import MomentumSignal, TokenCandidate


class VolumeMomentumAgent:
    """Filtre les paires présentant un véritable pic de volume et un ratio achats/ventes positif."""

    name = "Volume"

    def __init__(self, config: VolumeMomentumConfig) -> None:
        self._config = config

    def evaluate(self, candidate: TokenCandidate) -> MomentumSignal:
        if candidate.volume_m5_usd < self._config.min_m5_volume_usd:
            return MomentumSignal(
                passed=False,
                spike_ratio=0.0,
                buy_sell_ratio=0.0,
                reason=f"Volume 5m trop faible (${candidate.volume_m5_usd:,.0f} < ${self._config.min_m5_volume_usd:,.0f})",
            )

        if candidate.buys_m5 < self._config.min_m5_buys:
            return MomentumSignal(
                passed=False,
                spike_ratio=0.0,
                buy_sell_ratio=0.0,
                reason=f"Trop peu d'achats 5m ({candidate.buys_m5} < {self._config.min_m5_buys})",
            )

        buy_sell_ratio = candidate.buys_m5 / max(1, candidate.sells_m5)
        if buy_sell_ratio < self._config.min_buy_sell_ratio:
            return MomentumSignal(
                passed=False,
                spike_ratio=0.0,
                buy_sell_ratio=buy_sell_ratio,
                reason=f"Ratio achats/ventes insuffisant ({buy_sell_ratio:.2f} < {self._config.min_buy_sell_ratio:.2f})",
            )

        if candidate.price_change_m5_pct < self._config.min_m5_price_change_pct:
            return MomentumSignal(
                passed=False,
                spike_ratio=0.0,
                buy_sell_ratio=buy_sell_ratio,
                reason=f"Variation 5m insuffisante ({candidate.price_change_m5_pct:.1f}%)",
            )

        if candidate.price_change_m5_pct > self._config.max_m5_price_change_pct:
            return MomentumSignal(
                passed=False,
                spike_ratio=0.0,
                buy_sell_ratio=buy_sell_ratio,
                reason=f"Extension parabolique déjà passée (+{candidate.price_change_m5_pct:.1f}%)",
            )

        spike_ratio = self._compute_spike_ratio(candidate)
        if spike_ratio < self._config.min_volume_spike_ratio:
            return MomentumSignal(
                passed=False,
                spike_ratio=spike_ratio,
                buy_sell_ratio=buy_sell_ratio,
                reason=f"Pic de volume insuffisant ({spike_ratio:.2f}x < {self._config.min_volume_spike_ratio:.2f}x)",
            )

        return MomentumSignal(
            passed=True,
            spike_ratio=spike_ratio,
            buy_sell_ratio=buy_sell_ratio,
            reason=(
                f"Momentum validé: pic {spike_ratio:.1f}x, "
                f"vol 5m ${candidate.volume_m5_usd:,.0f}, "
                f"buys/sells {buy_sell_ratio:.2f}x"
            ),
        )

    def _compute_spike_ratio(self, candidate: TokenCandidate) -> float:
        prior_55m = max(0.0, candidate.volume_h1_usd - candidate.volume_m5_usd)
        avg_5m_baseline = prior_55m / 11.0
        if avg_5m_baseline >= 100.0 and (candidate.age_minutes is None or candidate.age_minutes >= 10.0):
            return candidate.volume_m5_usd / avg_5m_baseline
        return candidate.volume_m5_usd / max(1.0, self._config.min_m5_volume_usd)
