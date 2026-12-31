"""Agent 9 (Hybride) : NarrativeAI — Filtre sémantique & anti-scam via Groq."""

from __future__ import annotations

import json

import httpx

from bot.clients.groq import GroqClient
from bot.config import AINarrativeConfig
from bot.models import MomentumSignal, NarrativeDecision, RugCheckReport, TokenCandidate

SYSTEM_PROMPT = (
    "Tu es un analyste senior de memecoins Solana. On te donne un token qui a déjà "
    "passé les filtres techniques de volume et RugCheck. Évalue uniquement le risque "
    "sémantique/scam/copier-coller et la qualité du narratif. "
    "Réponds STRICTEMENT en JSON valide avec exactement ces clés : "
    '{"decision": "PASS" ou "VETO", "narrative_score": entier 0-10, '
    '"confidence": entier 0-100, "reason": "courte phrase en français max 140 caractères"}. '
    "Mets VETO si le nom/ticker ressemble à un spam évident, usurpation grossière, "
    "ou arnaque sans aucun narratif crédible."
)


class NarrativeAIAgent:
    """Agent IA hybride : peut poser un VETO avant achat, jamais contourner le risque."""

    name = "NarrativeAI"

    def __init__(self, client: GroqClient, config: AINarrativeConfig) -> None:
        self._client = client
        self._config = config

    @property
    def is_active(self) -> bool:
        return self._config.enabled and self._client.is_configured

    def evaluate(
        self,
        candidate: TokenCandidate,
        momentum: MomentumSignal,
        rug_report: RugCheckReport,
    ) -> NarrativeDecision:
        if not self._config.enabled:
            return NarrativeDecision(
                passed=True,
                narrative_score=5,
                confidence=100,
                used_ai=False,
                reason="Agent IA désactivé par configuration",
            )

        if not self._client.is_configured:
            return NarrativeDecision(
                passed=True,
                narrative_score=5,
                confidence=0,
                used_ai=False,
                reason="GROQ_API_KEY absente — passage en mode déterministe",
            )

        payload = {
            "symbol": candidate.symbol,
            "name": candidate.name,
            "dex": candidate.dex_id,
            "age_minutes": round(candidate.age_minutes, 1) if candidate.age_minutes is not None else None,
            "fdv_usd": round(candidate.fdv_usd, 0),
            "liquidity_usd": round(candidate.liquidity_usd, 0) if candidate.liquidity_usd is not None else None,
            "volume_5m_usd": round(candidate.volume_m5_usd, 0),
            "buys_5m": candidate.buys_m5,
            "sells_5m": candidate.sells_m5,
            "price_change_5m_pct": round(candidate.price_change_m5_pct, 1),
            "spike_ratio": round(momentum.spike_ratio, 2),
            "rug_score_normalised": rug_report.score_normalised,
            "lp_locked_pct": rug_report.lp_locked_pct,
            "websites": candidate.websites[:3],
            "socials": candidate.socials[:4],
        }

        try:
            res = self._client.evaluate_json(
                SYSTEM_PROMPT,
                json.dumps(payload, ensure_ascii=False),
            )
            decision_str = str(res.get("decision", "PASS")).strip().upper()
            score = int(res.get("narrative_score", 5))
            confidence = int(res.get("confidence", 50))
            reason = str(res.get("reason", "Analyse Groq effectuée"))[:160]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            if self._config.fail_open:
                return NarrativeDecision(
                    passed=True,
                    narrative_score=5,
                    confidence=0,
                    used_ai=False,
                    reason=f"Groq indisponible (fail-open): {exc}",
                )
            return NarrativeDecision(
                passed=False,
                narrative_score=0,
                confidence=0,
                used_ai=False,
                reason=f"Groq indisponible (fail-closed): {exc}",
            )

        passed = decision_str != "VETO" and score >= self._config.min_narrative_score
        return NarrativeDecision(
            passed=passed,
            narrative_score=score,
            confidence=confidence,
            used_ai=True,
            reason=f"[Groq {score}/10, conf {confidence}%] {reason}",
        )
