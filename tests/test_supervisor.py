"""Tests d'intégration du pipeline complet Supervisor + Ledger + API mockées."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from bot.agents.ledger import LedgerAgent
from bot.agents.narrative_ai import NarrativeAIAgent
from bot.agents.supervisor import SupervisorAgent
from bot.clients.dexscreener import DexScreenerClient
from bot.clients.groq import GroqClient
from bot.clients.researcher import WebResearchClient
from bot.clients.rugcheck import RugCheckClient
from bot.config import BotConfig


def test_full_supervisor_cycle_entry_rug_block_and_exit(tmp_path: Path) -> None:
    now_ms = 1_798_736_800_000
    state = {"price_good": 0.0010}

    def dex_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/token-profiles/latest/v1":
            return httpx.Response(
                200,
                json=[
                    {"chainId": "solana", "tokenAddress": "GoodMint"},
                    {"chainId": "solana", "tokenAddress": "RugMint"},
                ],
            )
        if path == "/token-boosts/latest/v1":
            return httpx.Response(200, json=[])
        if path.startswith("/tokens/v1/solana/"):
            addrs = path.split("/")[-1].split(",")
            pairs = []
            if "GoodMint" in addrs:
                pairs.append(
                    {
                        "chainId": "solana",
                        "dexId": "raydium",
                        "pairAddress": "PairGood",
                        "url": "https://dexscreener.com/solana/pairgood",
                        "baseToken": {"address": "GoodMint", "name": "Good Token", "symbol": "GOOD"},
                        "priceUsd": str(state["price_good"]),
                        "txns": {"m5": {"buys": 50, "sells": 15}, "h1": {"buys": 70, "sells": 20}},
                        "volume": {"m5": 15000, "h1": 19000, "h24": 19000},
                        "priceChange": {"m5": 22.0, "h1": 45.0},
                        "liquidity": {"usd": 35000},
                        "fdv": 80000,
                        "marketCap": 80000,
                        "pairCreatedAt": now_ms - 600_000,
                    }
                )
            if "RugMint" in addrs:
                pairs.append(
                    {
                        "chainId": "solana",
                        "dexId": "raydium",
                        "pairAddress": "PairRug",
                        "url": "https://dexscreener.com/solana/pairrug",
                        "baseToken": {"address": "RugMint", "name": "Rug Token", "symbol": "RUG"},
                        "priceUsd": "0.0020",
                        "txns": {"m5": {"buys": 60, "sells": 10}, "h1": {"buys": 75, "sells": 15}},
                        "volume": {"m5": 18000, "h1": 21000, "h24": 21000},
                        "priceChange": {"m5": 35.0, "h1": 50.0},
                        "liquidity": {"usd": 25000},
                        "fdv": 60000,
                        "marketCap": 60000,
                        "pairCreatedAt": now_ms - 600_000,
                    }
                )
            return httpx.Response(200, json=pairs)
        return httpx.Response(404)

    def rug_handler(request: httpx.Request) -> httpx.Response:
        if "RugMint" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "score": 8000,
                    "score_normalised": 95,
                    "lpLockedPct": 0,
                    "risks": [{"name": "Top 10 holders high", "level": "danger"}],
                },
            )
        return httpx.Response(
            200,
            json={"score": 1, "score_normalised": 1, "lpLockedPct": 100, "risks": []},
        )

    cfg = BotConfig()
    cfg.runtime.db_path = str(tmp_path / "trading.db")
    cfg.runtime.state_json_path = str(tmp_path / "state.json")

    dex_client = DexScreenerClient(http_client=httpx.Client(transport=httpx.MockTransport(dex_handler)))
    rug_client = RugCheckClient(http_client=httpx.Client(transport=httpx.MockTransport(rug_handler)))
    ledger = LedgerAgent(
        db_path=cfg.runtime.db_path,
        state_json_path=cfg.runtime.state_json_path,
        initial_capital_usd=cfg.portfolio.initial_capital_usd,
    )
    supervisor = SupervisorAgent(cfg, dex_client=dex_client, rug_client=rug_client, ledger=ledger)

    # Cycle 1 : bloque RugMint, achète GoodMint ($40 = 20 % de $200)
    rep1 = supervisor.run_cycle(now_ms=now_ms)
    assert rep1.scanned == 2
    assert rep1.rugs_blocked == 1
    assert rep1.entries_opened == 1
    assert len(ledger.get_open_positions()) == 1

    # Cycle 2 : le prix de GoodMint chute de -25 % -> déclenche le Stop-Loss -18 %
    state["price_good"] = 0.00075
    rep2 = supervisor.run_cycle(now_ms=now_ms + 30_000)
    assert rep2.exits_closed == 1
    assert len(ledger.get_open_positions()) == 0
    closed = ledger.get_closed_trades()
    assert len(closed) == 1
    assert "STOP_LOSS" in closed[0].exit_reason
    assert closed[0].pnl_usd < 0

    exported = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert exported["summary"]["rugs_blocked"] == 1
    assert exported["summary"]["closed_count"] == 1
    assert exported["summary"]["cycles_run"] == 2
    assert len(exported["market_radar"]) >= 1
    assert any(ev["action"] != "SCAN" for ev in exported["important_events"])


def test_ai_discovery_mode_buys_with_reflection_decision_risk(tmp_path: Path) -> None:
    now_ms = 1_798_736_800_000

    def dex_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/token-profiles/latest/v1":
            return httpx.Response(200, json=[{"chainId": "solana", "tokenAddress": "AiGemMint"}])
        if path == "/token-boosts/latest/v1":
            return httpx.Response(200, json=[])
        return httpx.Response(
            200,
            json=[
                {
                    "chainId": "solana",
                    "dexId": "raydium",
                    "pairAddress": "PairAi",
                    "baseToken": {"address": "AiGemMint", "name": "AI Gem", "symbol": "AIGEM"},
                    "priceUsd": "0.001",
                    "txns": {"m5": {"buys": 8, "sells": 2}, "h1": {"buys": 12, "sells": 3}},
                    "volume": {"m5": 900, "h1": 1000},  # < 1500$ (échouerait en mode déterministe)
                    "priceChange": {"m5": 5.0, "h1": 10.0},
                    "liquidity": {"usd": 25000},
                    "fdv": 50000,
                    "pairCreatedAt": now_ms - 600_000,
                }
            ],
        )

    def rug_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"score": 1, "score_normalised": 1, "lpLockedPct": 100, "risks": []})

    def groq_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "reflexion": "Site propre et flux acheteur naissant.",
                                    "decision": "BUY",
                                    "conviction_score": 8,
                                    "confidence": 85,
                                    "risk_level": "MODÉRÉ",
                                    "size_multiplier": 0.5,
                                    "risque_detail": "Entrée prudente à 50% du max Sizer.",
                                }
                            )
                        }
                    }
                ]
            },
        )

    cfg = BotConfig()
    cfg.runtime.db_path = str(tmp_path / "trading.db")
    cfg.runtime.state_json_path = str(tmp_path / "state.json")
    cfg.ai_narrative.api_key = "gsk_test"
    cfg.ai_narrative.discovery_mode = True
    cfg.ai_narrative.strategy = "prudent"

    dex_client = DexScreenerClient(http_client=httpx.Client(transport=httpx.MockTransport(dex_handler)))
    rug_client = RugCheckClient(http_client=httpx.Client(transport=httpx.MockTransport(rug_handler)))
    groq_client = GroqClient(api_key="gsk_test", http_client=httpx.Client(transport=httpx.MockTransport(groq_handler)))
    supervisor = SupervisorAgent(cfg, dex_client=dex_client, rug_client=rug_client, groq_client=groq_client)
    supervisor.narrative_ai = NarrativeAIAgent(
        groq_client,
        cfg.ai_narrative,
        researcher=WebResearchClient(http_client=httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(404)))),
    )

    rep = supervisor.run_cycle(now_ms=now_ms)
    assert rep.entries_opened == 1
    pos = supervisor.ledger.get_open_positions()[0]
    # 20% de $200 = $40 * 0.5 (size_multiplier IA) = $20.00
    assert pos.invested_usd == 20.0
