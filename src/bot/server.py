"""Serveur web léger pour exposer le dashboard et l'état JSON temps réel."""

from __future__ import annotations

import json
import re
import threading
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

from bot.agents.ledger import LedgerAgent
from bot.agents.rug_check import RugCheckAgent
from bot.agents.volume_momentum import VolumeMomentumAgent
from bot.clients.dexscreener import DexScreenerClient
from bot.clients.groq import GroqClient
from bot.clients.researcher import WebResearchClient
from bot.clients.rugcheck import RugCheckClient

if TYPE_CHECKING:
    from bot.agents.supervisor import SupervisorAgent

MINT_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{20,64}$")

ANALYZE_SYSTEM_PROMPT = (
    "Tu es un analyste quantitatif Solana utilisant la méthode Réflexion -> Décision -> Risque. "
    "On te donne les métriques DexScreener, l'audit RugCheck ET l'inspection réelle du site web, "
    "des liens X/Twitter (oEmbed) et LinkedIn/Web. Réponds STRICTEMENT en JSON valide : "
    '{"verdict": "RISQUÉ" ou "SPÉCULATIF" ou "SAIN", "score_risque_sur_10": entier 1-10, '
    '"analyse_chemin": "Réflexion + analyse concise en français (2-3 phrases)", '
    '"principaux_risques": ["risque 1", "risque 2", "risque 3"], '
    '"conseil": "Décision & recommandation claire (1-2 phrases)"}.'
)


def analyze_token_on_demand(mint: str, supervisor: SupervisorAgent) -> dict[str, Any]:
    """Effectue une analyse live complète (DexScreener + RugCheck + Web/X + Groq) pour un mint."""
    cfg = supervisor.config
    dex = DexScreenerClient(timeout=8.0)
    rc = RugCheckClient(timeout=8.0)
    researcher = WebResearchClient(
        tavily_api_key=cfg.ai_narrative.tavily_api_key,
        serper_api_key=cfg.ai_narrative.serper_api_key,
        timeout=5.0,
    )
    groq = GroqClient(
        api_key=cfg.ai_narrative.api_key,
        model=cfg.ai_narrative.model,
        timeout=10.0,
    )
    try:
        pairs = dex.fetch_pairs_for_mints([mint])
        if not pairs:
            return {"error": "Paire introuvable sur DexScreener pour ce mint."}
        cand = pairs[0]
        vol_sig = VolumeMomentumAgent(cfg.volume_momentum).evaluate(cand)
        rug_rep = RugCheckAgent(rc, cfg.rug_check).inspect(cand)
        research = researcher.research_token(cand.symbol, cand.name, cand.websites, cand.socials)
        fdv_liq_ratio = round(cand.fdv_usd / max(1.0, cand.liquidity_usd), 1) if cand.liquidity_usd else None

        groq_result: dict[str, Any]
        if not groq.is_configured:
            groq_result = {"enabled": False, "error": "GROQ_API_KEY non configurée sur le serveur."}
        else:
            payload = {
                "strategy": cfg.ai_narrative.strategy,
                "symbol": cand.symbol,
                "name": cand.name,
                "dex": cand.dex_id,
                "age_minutes": round(cand.age_minutes, 1) if cand.age_minutes is not None else None,
                "price_usd": cand.price_usd,
                "fdv_usd": round(cand.fdv_usd, 0),
                "liquidity_usd": round(cand.liquidity_usd, 0) if cand.liquidity_usd is not None else None,
                "fdv_to_liq_ratio": fdv_liq_ratio,
                "volume_m5_usd": round(cand.volume_m5_usd, 0),
                "volume_h1_usd": round(cand.volume_h1_usd, 0),
                "buys_m5": cand.buys_m5,
                "sells_m5": cand.sells_m5,
                "price_change_m5_pct": cand.price_change_m5_pct,
                "price_change_h1_pct": cand.price_change_h1_pct,
                "rug_score_normalised": rug_rep.score_normalised,
                "top10_holders_pct": rug_rep.top10_holders_pct,
                "insiders_detected": rug_rep.insiders_detected,
                "lp_locked_pct": rug_rep.lp_locked_pct,
                "risks": rug_rep.risks[:6],
                "social_and_web_research": research,
            }
            try:
                ai_json = groq.evaluate_json(ANALYZE_SYSTEM_PROMPT, json.dumps(payload, ensure_ascii=False))
                groq_result = {"enabled": True, "model": groq.model, **ai_json}
            except Exception as exc:
                groq_result = {"enabled": True, "model": groq.model, "error": str(exc)}

        return {
            "market": {
                "mint": cand.mint,
                "symbol": cand.symbol,
                "name": cand.name,
                "dex_id": cand.dex_id,
                "url": cand.url,
                "price_usd": cand.price_usd,
                "fdv_usd": round(cand.fdv_usd, 0),
                "liquidity_usd": round(cand.liquidity_usd, 0) if cand.liquidity_usd is not None else None,
                "fdv_to_liq_ratio": fdv_liq_ratio,
                "age_minutes": round(cand.age_minutes, 1) if cand.age_minutes is not None else None,
                "volume_m5_usd": round(cand.volume_m5_usd, 0),
                "buys_m5": cand.buys_m5,
                "sells_m5": cand.sells_m5,
                "price_change_m5_pct": cand.price_change_m5_pct,
                "price_change_h1_pct": cand.price_change_h1_pct,
            },
            "volume": {"passed": vol_sig.passed, "reason": vol_sig.reason},
            "research": research,
            "rugcheck": {
                "passed": rug_rep.passed,
                "score_normalised": rug_rep.score_normalised,
                "top10_holders_pct": rug_rep.top10_holders_pct,
                "insiders_detected": rug_rep.insiders_detected,
                "lp_locked_pct": rug_rep.lp_locked_pct,
                "reason": rug_rep.reason,
                "risks": rug_rep.risks[:6],
            },
            "groq": groq_result,
        }
    finally:
        dex.close()
        rc.close()
        researcher.close()
        groq.close()


class DashboardHandler(SimpleHTTPRequestHandler):
    """Sert les fichiers statiques du dashboard et les endpoints JSON /api/*."""

    def __init__(
        self,
        *args,
        directory: str,
        ledger: LedgerAgent,
        supervisor: SupervisorAgent | None = None,
        **kwargs,
    ) -> None:
        self._ledger = ledger
        self._supervisor = supervisor
        super().__init__(*args, directory=directory, **kwargs)

    def _send_json(self, data: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/api/state":
            self._send_json(self._ledger.build_snapshot())
            return

        if parsed.path == "/api/analyze":
            if self._supervisor is None:
                self._send_json({"error": "Analyse indisponible en mode lecture seule."}, HTTPStatus.SERVICE_UNAVAILABLE)
                return
            qs = parse_qs(parsed.query)
            mint = (qs.get("mint") or [""])[0].strip()
            if not MINT_RE.match(mint):
                self._send_json({"error": "Adresse mint Solana invalide."}, HTTPStatus.BAD_REQUEST)
                return
            result = analyze_token_on_demand(mint, self._supervisor)
            status = HTTPStatus.OK if "error" not in result else HTTPStatus.BAD_GATEWAY
            self._send_json(result, status)
            return

        if parsed.path == "/api/strategy":
            if self._supervisor is None:
                self._send_json({"error": "Mode lecture seule."}, HTTPStatus.SERVICE_UNAVAILABLE)
                return
            qs = parse_qs(parsed.query)
            mode = (qs.get("mode") or [""])[0].strip().lower()
            try:
                updated = self._supervisor.set_strategy(mode)
                self._send_json({"strategy": updated})
            except ValueError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return

        if parsed.path == "/api/health":
            self._send_json({"status": "ok"})
            return

        super().do_GET()

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


def create_dashboard_server(
    host: str,
    port: int,
    docs_dir: str | Path,
    ledger: LedgerAgent,
    supervisor: SupervisorAgent | None = None,
) -> ThreadingHTTPServer:
    handler = partial(DashboardHandler, directory=str(docs_dir), ledger=ledger, supervisor=supervisor)
    return ThreadingHTTPServer((host, port), handler)


def start_dashboard_in_background(
    host: str,
    port: int,
    docs_dir: str | Path,
    ledger: LedgerAgent,
    supervisor: SupervisorAgent | None = None,
) -> tuple[ThreadingHTTPServer, threading.Thread]:
    server = create_dashboard_server(host, port, docs_dir, ledger, supervisor=supervisor)
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="dashboard-http")
    thread.start()
    return server, thread
