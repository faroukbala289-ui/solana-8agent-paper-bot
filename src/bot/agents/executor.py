"""Agent 5 : Executor — Simule l'exécution on-chain avec frais DEX, slippage et priority fee."""

from __future__ import annotations

from dataclasses import dataclass

from bot.config import ExecutionConfig
from bot.models import PaperPosition, TokenCandidate, utc_now_iso


@dataclass
class EntryExecution:
    success: bool
    position: PaperPosition | None
    reason: str


@dataclass
class ExitExecution:
    proceeds_usd: float
    exit_fee_usd: float
    effective_exit_price_usd: float
    slippage_pct: float


class ExecutorAgent:
    """Simule les ordres d'achat et de vente sur Solana DEX."""

    name = "Executor"

    def __init__(self, config: ExecutionConfig) -> None:
        self._config = config

    def estimate_slippage(self, order_usd: float, pool_depth_usd: float) -> float:
        if not self._config.realistic_friction:
            return 0.0
        impact = order_usd / max(pool_depth_usd * 2.0, 1000.0)
        return min(0.50, self._config.base_slippage_pct + impact)

    def execute_entry(
        self,
        candidate: TokenCandidate,
        allocation_usd: float,
    ) -> EntryExecution:
        pool_depth = (
            candidate.liquidity_usd
            if candidate.liquidity_usd is not None
            else max(candidate.fdv_usd * 0.15, 3000.0)
        )
        slippage = self.estimate_slippage(allocation_usd, pool_depth)
        if self._config.realistic_friction and slippage > self._config.max_allowed_slippage_pct:
            return EntryExecution(
                success=False,
                position=None,
                reason=f"Slippage simulé trop élevé ({slippage * 100:.2f}% > {self._config.max_allowed_slippage_pct * 100:.1f}%)",
            )

        if self._config.realistic_friction:
            gas_total = self._config.gas_fee_usd + self._config.priority_fee_usd + self._config.jito_tip_usd
            dex_fee = allocation_usd * self._config.dex_fee_pct
            buy_commission = allocation_usd * self._config.buy_commission_pct
        else:
            gas_total = 0.0
            dex_fee = 0.0
            buy_commission = 0.0
        total_fee = round(gas_total + dex_fee + buy_commission, 4)

        net_invested = allocation_usd - total_fee
        if net_invested <= 0:
            return EntryExecution(
                success=False,
                position=None,
                reason="Allocation insuffisante pour couvrir les frais simulés",
            )

        effective_price = candidate.price_usd * (1.0 + slippage)
        quantity = net_invested / effective_price
        now_iso = utc_now_iso()

        position = PaperPosition(
            id=0,
            mint=candidate.mint,
            symbol=candidate.symbol,
            name=candidate.name,
            pair_address=candidate.pair_address,
            dex_id=candidate.dex_id,
            url=candidate.url,
            entry_price_usd=candidate.price_usd,
            effective_entry_price_usd=effective_price,
            current_price_usd=candidate.price_usd,
            highest_price_usd=candidate.price_usd,
            quantity_tokens=quantity,
            invested_usd=allocation_usd,
            entry_fee_usd=total_fee,
            entry_slippage_pct=slippage,
            opened_at=now_iso,
            last_updated_at=now_iso,
            status="OPEN",
        )
        return EntryExecution(
            success=True,
            position=position,
            reason=(
                f"Entrée paper ${allocation_usd:.2f} à ${effective_price:.8f} "
                f"(slippage {slippage * 100:.2f}%, gaz/tip ${gas_total:.3f}, "
                f"DEX ${dex_fee:.3f}, comm. achat ${buy_commission:.3f}, total frais ${total_fee:.3f})"
            ),
        )

    def execute_exit(
        self,
        position: PaperPosition,
        market_price_usd: float,
        pool_depth_usd: float | None = None,
        exit_fraction: float = 1.0,
    ) -> ExitExecution:
        fraction = min(1.0, max(0.01, float(exit_fraction)))
        qty_to_sell = position.quantity_tokens * fraction
        gross_value = qty_to_sell * market_price_usd
        depth = pool_depth_usd if pool_depth_usd is not None else max(gross_value * 20.0, 5000.0)
        slippage = self.estimate_slippage(gross_value, depth)

        effective_exit_price = market_price_usd * (1.0 - slippage)
        after_slippage = qty_to_sell * effective_exit_price

        if self._config.realistic_friction:
            gas_total = self._config.gas_fee_usd + self._config.priority_fee_usd + self._config.jito_tip_usd
            dex_fee = after_slippage * self._config.dex_fee_pct
            sell_commission = after_slippage * self._config.sell_commission_pct
        else:
            gas_total = 0.0
            dex_fee = 0.0
            sell_commission = 0.0
        exit_fee = round(gas_total + dex_fee + sell_commission, 4)

        proceeds = max(0.0, round(after_slippage - exit_fee, 4))
        return ExitExecution(
            proceeds_usd=proceeds,
            exit_fee_usd=exit_fee,
            effective_exit_price_usd=effective_exit_price,
            slippage_pct=slippage,
        )
