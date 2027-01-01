"""Agent 9 (Hybride) : NarrativeAI — Recherche X/Web/LinkedIn + Stratégie (Réflexion -> Décision -> Risque)."""

from __future__ import annotations

import json

import httpx

from bot.clients.groq import GroqClient
from bot.clients.researcher import WebResearchClient
from bot.config import AINarrativeConfig
from bot.models import MomentumSignal, NarrativeDecision, RugCheckReport, TokenCandidate

STRATEGY_RULES = {
    "prudent": (
        "STRATÉGIE PRUDENTE : Privilégie la sécurité maximale. Rejette tout token sans site web fiable ou "
        "sans preuve sociale cohérente sur X/Web, ou avec ratio FDV/liquidité > 15. "
        "Si tu achètes, utilise size_multiplier entre 0.4 et 0.7."
    ),
    "equilibre": (
        "STRATÉGIE ÉQUILIBRÉE : Cherche un bon compromis entre momentum émergent et crédibilité réelle "
        "(site web fonctionnel, tweet X cohérent, ratio achats/ventes sain, absence de red flags). "
        "Ajuste size_multiplier entre 0.5 et 1.0 selon ta conviction."
    ),
    "agressif": (
        "STRATÉGIE AGRESSIVE (PRISE DE RISQUE MAXIMALE MAÎTRISÉE) : Tu cherches des gains rapides sur les "
        "memecoins Solana à fort momentum (gros volume 5m, ratio achats/ventes >= 1.0, hausse récente ou rebond). "
        "N'exige PAS de site web sophistiqué ni de présence LinkedIn : l'absence de site ou d'infos sociales détaillées "
        "est normale sur un memecoin jeune. Rejette UNIQUEMENT les dumps actifs sévères (chute continue avec ventes > achats) "
        "ou scams évidents. Sur toute opportunité jouable, privilégie BUY (score 6-10) ou WATCH (score 4-5) avec "
        "size_multiplier entre 0.65 et 1.0 (garde 0.40-0.60 seulement si le risque est élevé)."
    ),
}


def build_system_prompt(strategy: str) -> str:
    strat_key = strategy.lower().strip()
    strat_desc = STRATEGY_RULES.get(strat_key, STRATEGY_RULES["equilibre"])
    return (
        "Tu es un agent autonome de trading Solana qui remplace le filtrage déterministe par une "
        "analyse intelligente en 3 étapes : RÉFLEXION -> DÉCISION -> RISQUE.\n"
        f"{strat_desc}\n"
        "On te fournit les données live du marché (DexScreener), l'audit on-chain (RugCheck) ET les "
        "résultats d'inspection réelle du site web, des liens X/Twitter (oEmbed) et LinkedIn/Web.\n"
        "Réponds STRICTEMENT en JSON valide avec exactement ces clés :\n"
        "{\n"
        '  "reflexion": "analyse des indices X/site/web, cohérence du narratif et flux acheteur (2 phrases max en français)",\n'
        '  "decision": "BUY" ou "WATCH" ou "REJECT",\n'
        '  "conviction_score": entier 0-10,\n'
        '  "confidence": entier 0-100,\n'
        '  "risk_level": "FAIBLE" ou "MODÉRÉ" ou "ÉLEVÉ",\n'
        '  "size_multiplier": nombre entre 0.25 et 1.0,\n'
        '  "risque_detail": "principaux risques identifiés + justification du sizing (1-2 phrases en français)"\n'
        "}"
    )


class NarrativeAIAgent:
    """Agent IA de recherche et décision (Réflexion -> Décision -> Risque)."""

    name = "NarrativeAI"

    def __init__(
        self,
        client: GroqClient,
        config: AINarrativeConfig,
        researcher: WebResearchClient | None = None,
    ) -> None:
        self._client = client
        self._config = config
        self._researcher = researcher or WebResearchClient(
            tavily_api_key=config.tavily_api_key,
            serper_api_key=config.serper_api_key,
            timeout=min(config.timeout_seconds, 5.0),
        )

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
                decision="BUY",
                narrative_score=5,
                confidence=100,
                risk_level="MODÉRÉ",
                size_multiplier=1.0,
                used_ai=False,
                reflexion="Agent IA désactivé par configuration.",
                risque_detail="Sizing standard 100 % du plafond Sizer.",
                reason="Agent IA désactivé par configuration",
            )

        if not self._client.is_configured:
            return NarrativeDecision(
                passed=True,
                decision="BUY",
                narrative_score=5,
                confidence=0,
                risk_level="MODÉRÉ",
                size_multiplier=1.0,
                used_ai=False,
                reflexion="GROQ_API_KEY absente.",
                risque_detail="Mode déterministe actif.",
                reason="GROQ_API_KEY absente — passage en mode déterministe",
            )

        research = self._researcher.research_token(
            symbol=candidate.symbol,
            name=candidate.name,
            websites=candidate.websites,
            socials=candidate.socials,
        )

        fdv_liq_ratio = (
            round(candidate.fdv_usd / max(1.0, candidate.liquidity_usd), 1)
            if candidate.liquidity_usd is not None
            else None
        )

        payload = {
            "strategy": self._config.strategy,
            "market": {
                "symbol": candidate.symbol,
                "name": candidate.name,
                "dex": candidate.dex_id,
                "age_minutes": round(candidate.age_minutes, 1) if candidate.age_minutes is not None else None,
                "fdv_usd": round(candidate.fdv_usd, 0),
                "liquidity_usd": round(candidate.liquidity_usd, 0) if candidate.liquidity_usd is not None else None,
                "fdv_to_liq_ratio": fdv_liq_ratio,
                "volume_5m_usd": round(candidate.volume_m5_usd, 0),
                "volume_1h_usd": round(candidate.volume_h1_usd, 0),
                "buys_5m": candidate.buys_m5,
                "sells_5m": candidate.sells_m5,
                "price_change_5m_pct": round(candidate.price_change_m5_pct, 1),
                "price_change_1h_pct": round(candidate.price_change_h1_pct, 1),
                "deterministic_volume_note": momentum.reason,
            },
            "rugcheck": {
                "score_normalised": rug_report.score_normalised,
                "top10_holders_pct": rug_report.top10_holders_pct,
                "lp_locked_pct": rug_report.lp_locked_pct,
                "risks": rug_report.risks[:4],
            },
            "social_and_web_research": research,
        }

        try:
            res = self._client.evaluate_json(
                build_system_prompt(self._config.strategy),
                json.dumps(payload, ensure_ascii=False),
            )
            decision = str(res.get("decision", "REJECT")).strip().upper()
            score = int(res.get("conviction_score", res.get("narrative_score", 0)))
            confidence = int(res.get("confidence", 50))
            risk_level = str(res.get("risk_level", "ÉLEVÉ")).strip().upper()
            raw_mult = float(res.get("size_multiplier", 0.5))
            size_mult = min(1.0, max(0.25, raw_mult))
            reflexion = str(res.get("reflexion", ""))[:240]
            risque_detail = str(res.get("risque_detail", ""))[:220]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            if self._config.fail_open:
                return NarrativeDecision(
                    passed=True,
                    decision="BUY",
                    narrative_score=5,
                    confidence=0,
                    risk_level="MODÉRÉ",
                    size_multiplier=0.5,
                    used_ai=False,
                    reflexion=f"Erreur Groq ({exc})",
                    risque_detail="Fail-open prudent (0.5x).",
                    reason=f"Groq indisponible (fail-open): {exc}",
                    research_summary=research,
                )
            return NarrativeDecision(
                passed=False,
                decision="REJECT",
                narrative_score=0,
                confidence=0,
                risk_level="ÉLEVÉ",
                size_multiplier=0.0,
                used_ai=False,
                reflexion=f"Erreur Groq ({exc})",
                risque_detail="Fail-closed: pas d'achat sans validation IA.",
                reason=f"Groq indisponible (fail-closed): {exc}",
                research_summary=research,
            )

        strat = self._config.strategy.lower().strip()
        allow_watch = strat == "agressif" and self._config.allow_watch_in_aggressive
        accepted_decisions = {"BUY", "WATCH"} if allow_watch else {"BUY"}
        passed = decision in accepted_decisions and score >= self._config.min_narrative_score
        summary_reason = (
            f"[{self._config.strategy.upper()} · {decision} {score}/10 · Risque {risk_level} ({size_mult:.2f}x)] "
            f"Réflexion: {reflexion} | Risque: {risque_detail}"
        )
        return NarrativeDecision(
            passed=passed,
            decision=decision,
            narrative_score=score,
            confidence=confidence,
            risk_level=risk_level,
            size_multiplier=size_mult,
            used_ai=True,
            reflexion=reflexion,
            risque_detail=risque_detail,
            reason=summary_reason,
            research_summary=research,
        )
