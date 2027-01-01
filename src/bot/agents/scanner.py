"""Agent 1 : Scanner — Découvre et pré-filtre les nouvelles paires Solana."""

from __future__ import annotations

from dataclasses import dataclass

from bot.clients.dexscreener import DexScreenerClient
from bot.config import ScannerConfig
from bot.models import TokenCandidate


@dataclass
class ScanBatch:
    total_discovered: int
    candidates: list[TokenCandidate]
    all_pairs: list[TokenCandidate]
    filtered_out: list[tuple[str, str, str]]  # (mint, symbol, reason)


class ScannerAgent:
    """Identifie les paires Solana actives et élimine les paires hors critères."""

    name = "Scanner"

    def __init__(self, client: DexScreenerClient, config: ScannerConfig) -> None:
        self._client = client
        self._config = config

    def scan(
        self,
        open_mints: set[str],
        cooldown_mints: set[str],
        now_ms: int | None = None,
    ) -> ScanBatch:
        mints = self._client.fetch_latest_solana_mints(limit=self._config.max_candidates_per_cycle)
        pairs = self._client.fetch_pairs_for_mints(mints, now_ms=now_ms)

        candidates: list[TokenCandidate] = []
        filtered_out: list[tuple[str, str, str]] = []

        for pair in pairs:
            reason = self._evaluate_pair(pair, open_mints, cooldown_mints)
            if reason is None:
                candidates.append(pair)
            else:
                filtered_out.append((pair.mint, pair.symbol, reason))

        return ScanBatch(
            total_discovered=len(pairs),
            candidates=candidates,
            all_pairs=pairs,
            filtered_out=filtered_out,
        )

    def _evaluate_pair(
        self,
        pair: TokenCandidate,
        open_mints: set[str],
        cooldown_mints: set[str],
    ) -> str | None:
        if pair.mint in open_mints:
            return "Position déjà ouverte"
        if pair.mint in cooldown_mints:
            return "En cooldown récent"
        if self._config.allowed_dex_ids and pair.dex_id not in self._config.allowed_dex_ids:
            if not (pair.is_prebond_pumpfun and self._config.allow_prebond_pumpfun):
                return f"DEX non retenu ({pair.dex_id}, mode Post-Graduation)"
        if pair.age_minutes is not None:
            if pair.age_minutes < self._config.min_token_age_minutes:
                return f"Paire trop récente ({pair.age_minutes:.1f} min < {self._config.min_token_age_minutes:.1f} min)"
            if pair.age_minutes > self._config.max_token_age_minutes:
                return f"Paire trop ancienne ({pair.age_minutes:.0f} min)"
        if pair.fdv_usd < self._config.min_fdv_usd:
            return f"FDV trop faible (${pair.fdv_usd:,.0f})"
        if pair.fdv_usd > self._config.max_fdv_usd:
            return f"FDV trop élevée (${pair.fdv_usd:,.0f})"

        if pair.liquidity_usd is None:
            if not (pair.is_prebond_pumpfun and self._config.allow_prebond_pumpfun):
                return "Liquidité absente (pre-bond exclu)"
        else:
            if pair.liquidity_usd < self._config.min_liquidity_usd:
                return f"Liquidité insuffisante (${pair.liquidity_usd:,.0f} < ${self._config.min_liquidity_usd:,.0f})"
            if self._config.max_fdv_to_liquidity_ratio > 0 and pair.liquidity_usd > 0:
                ratio = pair.fdv_usd / pair.liquidity_usd
                if ratio > self._config.max_fdv_to_liquidity_ratio:
                    return (
                        f"Ratio FDV/Liquidité dangereux ({ratio:.1f}x > "
                        f"{self._config.max_fdv_to_liquidity_ratio:.0f}x)"
                    )

        return None
