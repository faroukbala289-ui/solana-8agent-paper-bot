"""Agent 8 : Supervisor — Orchestre les 7 autres agents et les coupe-circuits."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from bot.agents.executor import ExecutorAgent
from bot.agents.ledger import LedgerAgent
from bot.agents.narrative_ai import NarrativeAIAgent
from bot.agents.risk_guardian import RiskGuardianAgent
from bot.agents.rug_check import RugCheckAgent
from bot.agents.scanner import ScannerAgent
from bot.agents.sizer import SizerAgent
from bot.agents.volume_momentum import VolumeMomentumAgent
from bot.clients.dexscreener import DexScreenerClient
from bot.clients.groq import GroqClient
from bot.clients.rugcheck import RugCheckClient
from bot.config import BotConfig
from bot.models import AgentEvent, utc_now_iso

logger = logging.getLogger("bot.supervisor")


@dataclass
class CycleReport:
    scanned: int
    candidates_passed_scanner: int
    entries_opened: int
    exits_closed: int
    rugs_blocked: int
    equity_usd: float


class SupervisorAgent:
    """Coordonne l'exécution temps réel du pipeline à 8 agents."""

    name = "Supervisor"

    def __init__(
        self,
        config: BotConfig,
        dex_client: DexScreenerClient | None = None,
        rug_client: RugCheckClient | None = None,
        groq_client: GroqClient | None = None,
        ledger: LedgerAgent | None = None,
    ) -> None:
        self.config = config
        self.dex_client = dex_client or DexScreenerClient()
        self.rug_client = rug_client or RugCheckClient()
        self.groq_client = groq_client or GroqClient(
            api_key=config.ai_narrative.api_key,
            model=config.ai_narrative.model,
            timeout=config.ai_narrative.timeout_seconds,
        )

        self.scanner = ScannerAgent(self.dex_client, config.scanner)
        self.volume = VolumeMomentumAgent(config.volume_momentum)
        self.rug_check = RugCheckAgent(self.rug_client, config.rug_check)
        self.narrative_ai = NarrativeAIAgent(self.groq_client, config.ai_narrative)
        self.sizer = SizerAgent(config.portfolio)
        self.executor = ExecutorAgent(config.execution)
        self.risk_guardian = RiskGuardianAgent(config.risk_guardian)
        self.ledger = ledger or LedgerAgent(
            db_path=config.runtime.db_path,
            state_json_path=config.runtime.state_json_path,
            initial_capital_usd=config.portfolio.initial_capital_usd,
            realistic_friction=config.execution.realistic_friction,
            stop_loss_pct=config.risk_guardian.stop_loss_pct,
            take_profit_pct=config.risk_guardian.take_profit_pct,
            trailing_activation_pct=config.risk_guardian.trailing_activation_pct,
            max_position_pct=config.portfolio.max_position_pct,
            ai_enabled=self.narrative_ai.is_active,
            ai_model=self.groq_client.model,
            ai_strategy=config.ai_narrative.strategy,
            ai_discovery_mode=config.ai_narrative.discovery_mode,
        )

        # Cooldown en mémoire pour éviter de re-acheter un token tout juste vendu/bloqué
        self._cooldowns: dict[str, datetime] = {}
        # Cache d'inspection IA : mint -> (expire_at, volume_m5_at_check)
        self._ai_cache: dict[str, tuple[datetime, float]] = {}

    def set_strategy(self, mode: str) -> str:
        """Met à jour la stratégie IA (prudent | equilibre | agressif) à chaud."""
        clean = mode.strip().lower()
        if clean not in {"prudent", "equilibre", "agressif"}:
            raise ValueError("Stratégie invalide")
        self.config.ai_narrative.strategy = clean
        self.ledger._ai_strategy = clean  # noqa: SLF001
        self._emit(
            self.narrative_ai.name,
            "STRATEGY",
            "IA",
            "-",
            f"Stratégie IA basculée sur : {clean.upper()} (Réflexion -> Décision -> Risque)",
        )
        self.ledger.export_snapshot()
        return clean

    def _active_cooldown_mints(self, now: datetime) -> set[str]:
        expired = [mint for mint, until in self._cooldowns.items() if until <= now]
        for mint in expired:
            del self._cooldowns[mint]
        return set(self._cooldowns.keys())

    def _set_cooldown(self, mint: str, minutes: int = 30, now: datetime | None = None) -> None:
        ref = now or datetime.now(timezone.utc)
        self._cooldowns[mint] = ref + timedelta(minutes=minutes)

    def _emit(self, agent: str, action: str, symbol: str, mint: str, details: str, level: str = "INFO") -> None:
        event = AgentEvent(
            timestamp=utc_now_iso(),
            agent=agent,
            action=action,
            symbol=symbol,
            mint=mint,
            details=details,
            level=level,
        )
        self.ledger.log_event(event)
        logger.info("[%s] %s (%s): %s", agent, action, symbol, details)

    def run_cycle(self, now_ms: int | None = None) -> CycleReport:
        now_dt = datetime.fromtimestamp(now_ms / 1000.0, tz=timezone.utc) if now_ms else datetime.now(timezone.utc)

        # 1. Mise à jour et surveillance des positions ouvertes (RiskGuardian)
        exits_closed = self._manage_open_positions(now_dt, now_ms=now_ms)

        # 2. Vérification du coupe-circuit global
        open_positions = self.ledger.get_open_positions()
        cash_usd = self.ledger.get_cash_usd()
        equity_usd = self.sizer.compute_equity(cash_usd, open_positions)
        drawdown_floor = self.config.portfolio.initial_capital_usd * (1.0 - self.config.portfolio.max_daily_drawdown_pct)

        halted, halt_reason = self.ledger.is_halted()
        if not halted and equity_usd <= drawdown_floor:
            reason = (
                f"Coupe-circuit drawdown atteint (${equity_usd:.2f} <= ${drawdown_floor:.2f}, "
                f"-{self.config.portfolio.max_daily_drawdown_pct * 100:.0f}%)"
            )
            self.ledger.set_halted(True, reason)
            self._emit(self.name, "HALT", "PORTFOLIO", "-", reason, level="WARN")
            halted = True

        # 3. Scan des nouvelles opportunités (Scanner -> Volume -> Rug-Check -> Sizer -> Executor)
        entries_opened = 0
        rugs_blocked_cycle = 0
        scanned_count = 0
        passed_scanner = 0

        if not halted:
            open_mints = {p.mint for p in open_positions}
            cooldown_mints = self._active_cooldown_mints(now_dt)
            scan_batch = self.scanner.scan(open_mints=open_mints, cooldown_mints=cooldown_mints, now_ms=now_ms)
            scanned_count = scan_batch.total_discovered
            passed_scanner = len(scan_batch.candidates)

            radar_source = scan_batch.all_pairs or scan_batch.candidates
            if radar_source:
                radar_sorted = sorted(radar_source, key=lambda c: c.volume_m5_usd, reverse=True)[:12]
                self.ledger.set_market_radar(
                    [
                        {
                            "mint": c.mint,
                            "symbol": c.symbol,
                            "name": c.name,
                            "dex_id": c.dex_id,
                            "url": c.url,
                            "price_usd": c.price_usd,
                            "fdv_usd": round(c.fdv_usd, 0),
                            "liquidity_usd": round(c.liquidity_usd, 0) if c.liquidity_usd is not None else None,
                            "volume_m5_usd": round(c.volume_m5_usd, 0),
                            "buys_m5": c.buys_m5,
                            "sells_m5": c.sells_m5,
                            "price_change_m5_pct": round(c.price_change_m5_pct, 2),
                            "price_change_h1_pct": round(c.price_change_h1_pct, 2),
                        }
                        for c in radar_sorted
                    ]
                )

            if scanned_count > 0:
                self._emit(
                    self.scanner.name,
                    "SCAN",
                    "SOLANA",
                    "-",
                    f"{scanned_count} paires analysées, {passed_scanner} retenues après pré-filtrage",
                )

            ai_discovery = self.config.ai_narrative.discovery_mode and self.narrative_ai.is_active
            candidates_iter = (
                sorted(scan_batch.candidates, key=lambda c: c.volume_m5_usd, reverse=True)
                if ai_discovery
                else scan_batch.candidates
            )
            ai_evals_this_cycle = 0

            for candidate in candidates_iter:
                momentum = self.volume.evaluate(candidate)
                if ai_discovery:
                    if candidate.volume_m5_usd < self.config.ai_narrative.min_discovery_volume_m5_usd:
                        continue
                    cached = self._ai_cache.get(candidate.mint)
                    if cached is not None:
                        exp_at, prev_vol = cached
                        if exp_at > now_dt and candidate.volume_m5_usd < prev_vol * 2.0:
                            continue
                    if ai_evals_this_cycle >= self.config.ai_narrative.max_ai_evaluations_per_cycle:
                        continue
                else:
                    if not momentum.passed:
                        continue
                    self._emit(self.volume.name, "SIGNAL", candidate.symbol, candidate.mint, momentum.reason)

                rug_report = self.rug_check.inspect(candidate)
                if not rug_report.passed:
                    if rug_report.api_error:
                        # Erreur réseau transitoire : court cooldown (2 min) sans compter comme rug pull
                        self._set_cooldown(candidate.mint, minutes=2, now=now_dt)
                        self._emit(
                            self.rug_check.name,
                            "RETRY",
                            candidate.symbol,
                            candidate.mint,
                            f"Timeout/erreur RugCheck (nouvel essai dans 2 min) — {rug_report.reason}",
                            level="WARN",
                        )
                        continue
                    rugs_blocked_cycle += 1
                    self.ledger.increment_rugs_blocked()
                    self._set_cooldown(candidate.mint, minutes=60, now=now_dt)
                    self._emit(
                        self.rug_check.name,
                        "BLOCKED",
                        candidate.symbol,
                        candidate.mint,
                        f"Rug/risque bloqué (0 $ perdu) — {rug_report.reason}",
                        level="WARN",
                    )
                    continue

                self._emit(self.rug_check.name, "PASS", candidate.symbol, candidate.mint, rug_report.reason)

                if ai_discovery:
                    ai_evals_this_cycle += 1

                narrative = self.narrative_ai.evaluate(candidate, momentum, rug_report)
                if ai_discovery and narrative.used_ai:
                    self._ai_cache[candidate.mint] = (
                        now_dt + timedelta(minutes=self.config.ai_narrative.ai_cache_minutes),
                        candidate.volume_m5_usd,
                    )

                if not narrative.passed:
                    if not narrative.used_ai and self.narrative_ai.is_active:
                        self._set_cooldown(candidate.mint, minutes=1, now=now_dt)
                        self._emit(
                            self.narrative_ai.name,
                            "RETRY",
                            candidate.symbol,
                            candidate.mint,
                            f"Quota/API Groq temporaire (nouvel essai dans 1 min) — {narrative.reason}",
                            level="WARN",
                        )
                        continue
                    self.ledger.increment_ai_vetoes()
                    self._set_cooldown(candidate.mint, minutes=self.config.ai_narrative.ai_cache_minutes, now=now_dt)
                    self._emit(
                        self.narrative_ai.name,
                        "VETO",
                        candidate.symbol,
                        candidate.mint,
                        narrative.reason,
                        level="WARN",
                    )
                    continue
                if narrative.used_ai:
                    self._emit(
                        self.narrative_ai.name,
                        "PASS",
                        candidate.symbol,
                        candidate.mint,
                        narrative.reason,
                    )
                elif self.narrative_ai.is_active:
                    self._emit(
                        self.narrative_ai.name,
                        "FALLBACK",
                        candidate.symbol,
                        candidate.mint,
                        narrative.reason,
                        level="WARN",
                    )

                open_positions = self.ledger.get_open_positions()
                cash_usd = self.ledger.get_cash_usd()
                sizing = self.sizer.size_position(
                    cash_usd,
                    open_positions,
                    scale_multiplier=narrative.size_multiplier if narrative.used_ai else 1.0,
                )
                if not sizing.approved:
                    self._emit(self.sizer.name, "SKIP", candidate.symbol, candidate.mint, sizing.reason)
                    if len(open_positions) >= self.config.portfolio.max_open_positions:
                        break
                    continue

                self._emit(self.sizer.name, "ALLOCATE", candidate.symbol, candidate.mint, sizing.reason)

                exec_result = self.executor.execute_entry(candidate, sizing.allocation_usd)
                if not exec_result.success or exec_result.position is None:
                    self._emit(
                        self.executor.name,
                        "REJECTED",
                        candidate.symbol,
                        candidate.mint,
                        exec_result.reason,
                        level="WARN",
                    )
                    continue

                self.ledger.open_position(exec_result.position)
                entries_opened += 1
                self._emit(
                    self.executor.name,
                    "BUY",
                    candidate.symbol,
                    candidate.mint,
                    exec_result.reason,
                )

        # 4. Persistance stats & export snapshot
        self.ledger.record_cycle_stats(scanned_count)
        open_positions = self.ledger.get_open_positions()
        cash_usd = self.ledger.get_cash_usd()
        equity_usd = self.sizer.compute_equity(cash_usd, open_positions)
        self.ledger.record_equity_point(equity_usd, cash_usd, len(open_positions))
        self.ledger.export_snapshot()

        return CycleReport(
            scanned=scanned_count,
            candidates_passed_scanner=passed_scanner,
            entries_opened=entries_opened,
            exits_closed=exits_closed,
            rugs_blocked=rugs_blocked_cycle,
            equity_usd=round(equity_usd, 2),
        )

    def _manage_open_positions(self, now_dt: datetime, now_ms: int | None = None) -> int:
        open_positions = self.ledger.get_open_positions()
        if not open_positions:
            return 0

        mints = [p.mint for p in open_positions]
        live_pairs = self.dex_client.fetch_pairs_for_mints(mints, now_ms=now_ms)
        pair_by_mint = {pair.mint: pair for pair in live_pairs}

        exits_closed = 0
        for pos in open_positions:
            pair = pair_by_mint.get(pos.mint)
            if pair is None:
                continue

            signal = self.risk_guardian.evaluate_position(pos, pair.price_usd, now=now_dt)
            if not signal.should_exit:
                self.ledger.update_position_price(pos)
                continue

            exit_exec = self.executor.execute_exit(
                pos,
                market_price_usd=pair.price_usd,
                pool_depth_usd=pair.liquidity_usd,
                exit_fraction=signal.exit_fraction,
            )
            if signal.exit_fraction < 1.0:
                closed = self.ledger.partial_close_position(
                    pos,
                    exit_fraction=signal.exit_fraction,
                    exit_price_usd=exit_exec.effective_exit_price_usd,
                    proceeds_usd=exit_exec.proceeds_usd,
                    exit_fee_usd=exit_exec.exit_fee_usd,
                    exit_reason=signal.reason,
                )
                exits_closed += 1
                self._emit(
                    self.risk_guardian.name,
                    "PARTIAL_SELL",
                    pos.symbol,
                    pos.mint,
                    (
                        f"{signal.reason} | Encaissé: ${closed.pnl_usd:+.2f} | "
                        f"Reste 50% protégé à Break-Even (0%) + Trailing"
                    ),
                    level="INFO",
                )
                continue

            closed = self.ledger.close_position(
                pos,
                exit_price_usd=exit_exec.effective_exit_price_usd,
                proceeds_usd=exit_exec.proceeds_usd,
                exit_fee_usd=exit_exec.exit_fee_usd,
                exit_reason=signal.reason,
            )
            self._set_cooldown(pos.mint, minutes=10, now=now_dt)
            exits_closed += 1
            level = "INFO" if closed.pnl_usd >= 0 else "WARN"
            self._emit(
                self.risk_guardian.name,
                "SELL",
                pos.symbol,
                pos.mint,
                (
                    f"{signal.reason} | PnL net: ${closed.pnl_usd:+.2f} ({closed.pnl_pct * 100:+.1f}%) "
                    f"| Frais totaux: ${closed.total_fees_usd:.3f}"
                ),
                level=level,
            )

        return exits_closed

    def run_forever(self) -> None:
        """Boucle principale pour exécution sur VPS."""
        logger.info("Démarrage du bot 8 agents (intervalle %ss)", self.config.runtime.poll_interval_seconds)
        while True:
            try:
                report = self.run_cycle()
                logger.info(
                    "Cycle terminé | Paires: %d | Entrées: %d | Sorties: %d | Rugs bloqués: %d | Équité: $%.2f",
                    report.scanned,
                    report.entries_opened,
                    report.exits_closed,
                    report.rugs_blocked,
                    report.equity_usd,
                )
            except Exception as exc:
                logger.exception("Erreur pendant le cycle: %s", exc)
                self._emit(self.name, "ERROR", "SYSTEM", "-", str(exc), level="ERROR")
            time.sleep(self.config.runtime.poll_interval_seconds)

    def snapshot(self) -> dict[str, Any]:
        return self.ledger.build_snapshot()
