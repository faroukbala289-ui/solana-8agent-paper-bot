"""Agent 3 : Rug-Check — Bloque les rug pulls, honeypots et risques on-chain."""

from __future__ import annotations

from bot.clients.rugcheck import RugCheckClient
from bot.config import RugCheckConfig
from bot.models import RugCheckReport, TokenCandidate


class RugCheckAgent:
    """Vérifie chaque token via RugCheck.xyz et heuristiques anti-honeypot."""

    name = "Rug-Check"

    def __init__(self, client: RugCheckClient, config: RugCheckConfig) -> None:
        self._client = client
        self._config = config

    def inspect(self, candidate: TokenCandidate) -> RugCheckReport:
        if self._config.require_some_sells:
            total_buys = candidate.buys_m5 + candidate.buys_h1
            total_sells = candidate.sells_m5 + candidate.sells_h1
            if total_buys > 20 and total_sells == 0:
                return RugCheckReport(
                    mint=candidate.mint,
                    passed=False,
                    score=10_000,
                    score_normalised=100,
                    lp_locked_pct=0.0,
                    risks=[{"name": "Zero Sells Honeypot", "level": "danger"}],
                    reason=f"Honeypot suspecté ({total_buys} achats, 0 vente)",
                )

        if not self._config.enabled:
            return RugCheckReport(
                mint=candidate.mint,
                passed=True,
                score=0,
                score_normalised=0,
                lp_locked_pct=0.0,
                reason="RugCheck désactivé par config",
            )

        report = self._client.fetch_summary(candidate.mint)
        if report.api_error:
            if self._config.fail_closed_on_api_error:
                report.passed = False
                return report
            report.passed = True
            report.reason = "API RugCheck indisponible (fail-open)"
            return report

        if self._config.block_insiders:
            if report.rugged:
                report.passed = False
                report.reason = "Token marqué RUGGED sur RugCheck"
                return report
            if report.insiders_detected > self._config.max_insiders_detected:
                report.passed = False
                report.reason = (
                    f"Réseau d'insiders massif détecté ({report.insiders_detected} > "
                    f"{self._config.max_insiders_detected})"
                )
                return report

        if self._config.block_danger_risks:
            dangers = [
                str(r.get("name") or "Risque critique")
                for r in report.risks
                if str(r.get("level") or "").lower() in {"danger", "critical", "high"}
            ]
            if dangers:
                report.passed = False
                report.reason = f"Risque critique détecté: {', '.join(dangers[:3])}"
                return report

        if report.top10_holders_pct > self._config.max_top10_holders_pct:
            report.passed = False
            report.reason = (
                f"Concentration Top 10 trop élevée ({report.top10_holders_pct:.1f}% > "
                f"{self._config.max_top10_holders_pct:.0f}%)"
            )
            return report

        if report.score > self._config.max_risk_score:
            report.passed = False
            report.reason = f"Score de risque trop élevé ({report.score} > {self._config.max_risk_score})"
            return report

        if report.score_normalised > self._config.max_normalised_score:
            report.passed = False
            report.reason = (
                f"Score normalisé trop élevé ({report.score_normalised} > {self._config.max_normalised_score})"
            )
            return report

        report.passed = True
        report.reason = (
            f"Sain (score {report.score_normalised}/100, Top10 {report.top10_holders_pct:.1f}%, "
            f"LP lock {report.lp_locked_pct:.0f}%)"
        )
        return report
