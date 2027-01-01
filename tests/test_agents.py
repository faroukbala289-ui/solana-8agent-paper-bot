"""Tests unitaires des clients et des agents individuels."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

import httpx

from bot.agents.executor import ExecutorAgent
from bot.agents.narrative_ai import NarrativeAIAgent
from bot.agents.risk_guardian import RiskGuardianAgent
from bot.agents.rug_check import RugCheckAgent
from bot.agents.scanner import ScannerAgent
from bot.agents.sizer import SizerAgent
from bot.agents.volume_momentum import VolumeMomentumAgent
from bot.clients.dexscreener import DexScreenerClient
from bot.clients.groq import GroqClient
from bot.clients.researcher import WebResearchClient
from bot.clients.rugcheck import RugCheckClient
from bot.config import (
    AINarrativeConfig,
    ExecutionConfig,
    PortfolioConfig,
    RiskGuardianConfig,
    RugCheckConfig,
    ScannerConfig,
    VolumeMomentumConfig,
)
from bot.models import MomentumSignal, PaperPosition, RugCheckReport, TokenCandidate


def _make_candidate(**overrides) -> TokenCandidate:
    base = dict(
        mint="MintTest111111111111111111111111111111111111",
        symbol="TEST",
        name="Test Memecoin",
        pair_address="PairTest111",
        dex_id="raydium",
        url="https://dexscreener.com/solana/pairtest111",
        price_usd=0.001,
        fdv_usd=50_000.0,
        market_cap_usd=50_000.0,
        liquidity_usd=20_000.0,
        volume_m5_usd=12_000.0,
        volume_h1_usd=20_000.0,
        volume_h24_usd=25_000.0,
        buys_m5=45,
        sells_m5=15,
        buys_h1=80,
        sells_h1=30,
        price_change_m5_pct=25.0,
        price_change_h1_pct=60.0,
        pair_created_at_ms=int((time.time() - 900) * 1000),
        age_minutes=15.0,
    )
    base.update(overrides)
    return TokenCandidate(**base)


def test_dexscreener_handles_pumpfun_null_liquidity() -> None:
    now_ms = 1_798_736_800_000
    payloads = {
        "/token-profiles/latest/v1": [
            {"chainId": "solana", "tokenAddress": "PumpMint111"},
            {"chainId": "ethereum", "tokenAddress": "0xEthShouldBeIgnored"},
        ],
        "/token-boosts/latest/v1": [],
        "/tokens/v1/solana/PumpMint111": [
            {
                "chainId": "solana",
                "dexId": "pumpfun",
                "pairAddress": "PumpPair111",
                "url": "https://dexscreener.com/solana/pumppair111",
                "baseToken": {"address": "PumpMint111", "name": "Pump Coin", "symbol": "PUMP"},
                "priceUsd": "0.000015",
                "txns": {"m5": {"buys": 50, "sells": 10}, "h1": {"buys": 60, "sells": 12}},
                "volume": {"m5": 5000, "h1": 6000, "h24": 6000},
                "priceChange": {"m5": 18.5, "h1": 40.0},
                "liquidity": None,
                "fdv": 15000,
                "marketCap": 15000,
                "pairCreatedAt": now_ms - 300_000,
            }
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        data = payloads.get(request.url.path, [])
        return httpx.Response(200, json=data)

    client = DexScreenerClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    scanner = ScannerAgent(
        client,
        ScannerConfig(allow_prebond_pumpfun=True, min_fdv_usd=5000.0, allowed_dex_ids=[]),
    )
    batch = scanner.scan(open_mints=set(), cooldown_mints=set(), now_ms=now_ms)

    assert len(batch.candidates) == 1
    cand = batch.candidates[0]
    assert cand.is_prebond_pumpfun is True
    assert cand.liquidity_usd is None
    assert cand.age_minutes == 5.0


def test_volume_momentum_detects_spike_and_rejects_dump() -> None:
    agent = VolumeMomentumAgent(VolumeMomentumConfig())

    strong = _make_candidate(volume_m5_usd=12_000.0, volume_h1_usd=16_000.0, buys_m5=40, sells_m5=10)
    sig_ok = agent.evaluate(strong)
    assert sig_ok.passed is True
    assert sig_ok.spike_ratio > 2.0

    weak = _make_candidate(volume_m5_usd=400.0)
    assert agent.evaluate(weak).passed is False

    sell_pressure = _make_candidate(buys_m5=15, sells_m5=40)
    assert agent.evaluate(sell_pressure).passed is False


def test_rug_check_blocks_danger_and_honeypot() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "BadMint" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "score": 5000,
                    "score_normalised": 85,
                    "lpLockedPct": 0,
                    "risks": [{"name": "Mutable Mint Authority", "level": "danger"}],
                },
            )
        return httpx.Response(
            200,
            json={"score": 1, "score_normalised": 1, "lpLockedPct": 100, "risks": []},
        )

    client = RugCheckClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    agent = RugCheckAgent(client, RugCheckConfig())

    bad = _make_candidate(mint="BadMint111")
    rep_bad = agent.inspect(bad)
    assert rep_bad.passed is False
    assert "Mutable Mint Authority" in rep_bad.reason

    honeypot = _make_candidate(mint="GoodMint111", buys_m5=25, sells_m5=0, buys_h1=30, sells_h1=0)
    rep_honey = agent.inspect(honeypot)
    assert rep_honey.passed is False
    assert "Honeypot" in rep_honey.reason

    good = _make_candidate(mint="GoodMint111")
    rep_good = agent.inspect(good)
    assert rep_good.passed is True


def test_sizer_enforces_20_percent_cap() -> None:
    sizer = SizerAgent(PortfolioConfig(initial_capital_usd=200.0, max_position_pct=0.20, max_open_positions=5))
    decision = sizer.size_position(cash_usd=200.0, open_positions=[])
    assert decision.approved is True
    assert decision.allocation_usd == 40.0

    # Avec 5 positions déjà ouvertes -> refusé
    dummy_pos = [
        PaperPosition(
            id=i,
            mint=f"M{i}",
            symbol=f"S{i}",
            name="N",
            pair_address="P",
            dex_id="raydium",
            url="",
            entry_price_usd=1.0,
            effective_entry_price_usd=1.0,
            current_price_usd=1.0,
            highest_price_usd=1.0,
            quantity_tokens=10.0,
            invested_usd=10.0,
            entry_fee_usd=0.0,
            entry_slippage_pct=0.0,
            opened_at=datetime.now(timezone.utc).isoformat(),
            last_updated_at=datetime.now(timezone.utc).isoformat(),
        )
        for i in range(5)
    ]
    denied = sizer.size_position(cash_usd=150.0, open_positions=dummy_pos)
    assert denied.approved is False


def test_executor_and_risk_guardian_stop_loss_minus_18() -> None:
    executor = ExecutorAgent(ExecutionConfig(realistic_friction=True))
    cand = _make_candidate(price_usd=1.0, liquidity_usd=50_000.0)
    entry = executor.execute_entry(cand, allocation_usd=40.0)
    assert entry.success is True
    assert entry.position is not None
    pos = entry.position
    assert pos.effective_entry_price_usd > 1.0  # slippage inclus

    guardian = RiskGuardianAgent(RiskGuardianConfig(stop_loss_pct=-0.18))

    # -10 % -> HOLD
    hold_sig = guardian.evaluate_position(pos, pos.effective_entry_price_usd * 0.90)
    assert hold_sig.should_exit is False

    # -18.5 % -> STOP_LOSS
    stop_sig = guardian.evaluate_position(pos, pos.effective_entry_price_usd * 0.815)
    assert stop_sig.should_exit is True
    assert "STOP_LOSS" in stop_sig.reason


def test_risk_guardian_trailing_stop_locks_gains() -> None:
    guardian = RiskGuardianAgent(
        RiskGuardianConfig(
            stop_loss_pct=-0.18,
            take_profit_pct=2.0,
            partial_tp_enabled=False,
            trailing_activation_pct=0.40,
            trailing_callback_pct=0.20,
        )
    )
    opened = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    pos = PaperPosition(
        id=1,
        mint="M",
        symbol="WIN",
        name="Winner",
        pair_address="P",
        dex_id="raydium",
        url="",
        entry_price_usd=1.0,
        effective_entry_price_usd=1.0,
        current_price_usd=1.0,
        highest_price_usd=1.0,
        quantity_tokens=40.0,
        invested_usd=40.0,
        entry_fee_usd=0.2,
        entry_slippage_pct=0.01,
        opened_at=opened,
        last_updated_at=opened,
    )

    # Monte à +60 % (active le trailing) -> HOLD
    assert guardian.evaluate_position(pos, 1.60).should_exit is False
    assert pos.highest_price_usd == 1.60

    # Retombe de -22 % depuis le pic 1.60 (soit 1.248) -> TRAILING_STOP en profit (+24.8 %)
    sig = guardian.evaluate_position(pos, 1.24)
    assert sig.should_exit is True
    assert "TRAILING_STOP" in sig.reason


def test_executor_accounts_for_gas_jito_dex_and_buy_sell_commissions() -> None:
    cfg = ExecutionConfig(
        realistic_friction=True,
        gas_fee_usd=0.001,
        priority_fee_usd=0.05,
        jito_tip_usd=0.05,
        dex_fee_pct=0.003,
        buy_commission_pct=0.01,
        sell_commission_pct=0.01,
        base_slippage_pct=0.01,
        max_allowed_slippage_pct=0.08,
    )
    executor = ExecutorAgent(cfg)
    cand = _make_candidate(price_usd=1.0, liquidity_usd=100_000.0)
    entry = executor.execute_entry(cand, allocation_usd=40.0)
    assert entry.success is True
    assert entry.position is not None

    # Frais achat attendus : 0.001 + 0.05 + 0.05 + 40*(0.003 + 0.01) = 0.101 + 0.52 = 0.621
    assert abs(entry.position.entry_fee_usd - 0.621) < 1e-4

    exit_exec = executor.execute_exit(entry.position, market_price_usd=1.0, pool_depth_usd=100_000.0)
    # Frais vente > 0.101 (gaz+priority+jito) + DEX + comm. vente
    assert exit_exec.exit_fee_usd > 0.55
    assert exit_exec.proceeds_usd < 40.0


def test_narrative_ai_groq_veto_and_fallback() -> None:
    cand = _make_candidate(symbol="SCAM", name="Fake Free AirDrop")
    mom = MomentumSignal(passed=True, spike_ratio=4.0, buy_sell_ratio=2.0, reason="OK")
    rug = RugCheckReport(mint=cand.mint, passed=True, score=1, score_normalised=1, lp_locked_pct=100.0)

    # 1. Sans clé API -> mode déterministe (fail-open)
    no_key = NarrativeAIAgent(GroqClient(api_key=""), AINarrativeConfig(enabled=True))
    res_no_key = no_key.evaluate(cand, mom, rug)
    assert res_no_key.passed is True
    assert res_no_key.used_ai is False

    # 2. Avec réponse Groq REJECT (stratégie Réflexion -> Décision -> Risque)
    def veto_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "reflexion": "Site inexistant et nom typique d'arnaque.",
                                    "decision": "REJECT",
                                    "conviction_score": 2,
                                    "confidence": 92,
                                    "risk_level": "ÉLEVÉ",
                                    "size_multiplier": 0.25,
                                    "risque_detail": "Nom typique d'arnaque airdrop",
                                }
                            )
                        }
                    }
                ]
            },
        )

    groq_veto = GroqClient(
        api_key="gsk_test_123",
        http_client=httpx.Client(transport=httpx.MockTransport(veto_handler)),
    )
    mock_researcher = WebResearchClient(
        http_client=httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(404)))
    )
    agent_veto = NarrativeAIAgent(
        groq_veto,
        AINarrativeConfig(enabled=True, min_narrative_score=5),
        researcher=mock_researcher,
    )
    res_veto = agent_veto.evaluate(cand, mom, rug)
    assert res_veto.passed is False
    assert res_veto.used_ai is True
    assert res_veto.narrative_score == 2
    assert res_veto.decision == "REJECT"


def test_web_research_client_extracts_website_x_oembed_and_linkedin() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "example.org":
            return httpx.Response(
                200,
                text=(
                    "<html><head><title>Solana AI Lab</title>"
                    '<meta name="description" content="Real project">'
                    "</head><body>"
                    '<a href="https://x.com/sollab/status/12345">Tweet</a>'
                    '<a href="https://www.linkedin.com/company/sollab">LinkedIn</a>'
                    "</body></html>"
                ),
            )
        if request.url.host == "publish.twitter.com":
            return httpx.Response(
                200,
                json={
                    "author_name": "SolLab",
                    "author_url": "https://x.com/sollab",
                    "html": "<blockquote><p>Launching SolLab today!</p></blockquote>",
                },
            )
        return httpx.Response(404)

    researcher = WebResearchClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    out = researcher.research_token(
        symbol="SLAB",
        name="SolLab",
        websites=["https://example.org"],
        socials=["twitter:https://x.com/sollab/status/12345"],
    )
    assert out["websites_checked"][0]["title"] == "Solana AI Lab"
    assert out["x_twitter"][0]["tweet_text"] == "Launching SolLab today!"
    assert "https://www.linkedin.com/company/sollab" in out["linkedin_links_found"]


def test_scanner_blocks_tokens_younger_than_min_age() -> None:
    now_ms = 1_798_736_800_000

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token-profiles/latest/v1":
            return httpx.Response(200, json=[{"chainId": "solana", "tokenAddress": "FreshMint"}])
        if request.url.path == "/token-boosts/latest/v1":
            return httpx.Response(200, json=[])
        return httpx.Response(
            200,
            json=[
                {
                    "chainId": "solana",
                    "dexId": "raydium",
                    "pairAddress": "P1",
                    "baseToken": {"address": "FreshMint", "name": "Fresh", "symbol": "FRESH"},
                    "priceUsd": "0.001",
                    "txns": {"m5": {"buys": 30, "sells": 5}},
                    "volume": {"m5": 5000, "h1": 5000},
                    "priceChange": {"m5": 15.0},
                    "liquidity": {"usd": 10000},
                    "fdv": 20000,
                    "pairCreatedAt": now_ms - 45_000,  # 0.75 min (< 2 min)
                }
            ],
        )

    client = DexScreenerClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    scanner = ScannerAgent(client, ScannerConfig(min_token_age_minutes=2.0, min_fdv_usd=5000.0, min_liquidity_usd=3000.0))
    batch = scanner.scan(open_mints=set(), cooldown_mints=set(), now_ms=now_ms)
    assert len(batch.candidates) == 0
    assert "trop récente" in batch.filtered_out[0][2]


def test_scanner_post_graduation_blocks_prebond_and_high_fdv_liq_ratio() -> None:
    now_ms = 1_798_736_800_000

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token-profiles/latest/v1":
            return httpx.Response(
                200,
                json=[
                    {"chainId": "solana", "tokenAddress": "PreBondMint"},
                    {"chainId": "solana", "tokenAddress": "TrapMint"},
                    {"chainId": "solana", "tokenAddress": "GradMint"},
                ],
            )
        if request.url.path == "/token-boosts/latest/v1":
            return httpx.Response(200, json=[])
        return httpx.Response(
            200,
            json=[
                {
                    "chainId": "solana",
                    "dexId": "pumpfun",
                    "pairAddress": "P1",
                    "baseToken": {"address": "PreBondMint", "name": "PreBond", "symbol": "PRE"},
                    "priceUsd": "0.0001",
                    "txns": {"m5": {"buys": 30, "sells": 5}},
                    "volume": {"m5": 5000, "h1": 5000},
                    "priceChange": {"m5": 10.0},
                    "liquidity": None,
                    "fdv": 30000,
                    "pairCreatedAt": now_ms - 600_000,
                },
                {
                    "chainId": "solana",
                    "dexId": "raydium",
                    "pairAddress": "P2",
                    "baseToken": {"address": "TrapMint", "name": "Trap1B", "symbol": "TRAP"},
                    "priceUsd": "0.0001",
                    "txns": {"m5": {"buys": 40, "sells": 10}},
                    "volume": {"m5": 5000, "h1": 5000},
                    "priceChange": {"m5": 50.0},
                    "liquidity": {"usd": 12000},
                    "fdv": 1_500_000,  # Ratio 125x > 15x
                    "pairCreatedAt": now_ms - 600_000,
                },
                {
                    "chainId": "solana",
                    "dexId": "pumpswap",
                    "pairAddress": "P3",
                    "baseToken": {"address": "GradMint", "name": "Graduated", "symbol": "GRAD"},
                    "priceUsd": "0.001",
                    "txns": {"m5": {"buys": 40, "sells": 10}},
                    "volume": {"m5": 8000, "h1": 10000},
                    "priceChange": {"m5": 12.0},
                    "liquidity": {"usd": 20000},
                    "fdv": 80000,  # Ratio 4x <= 15x
                    "pairCreatedAt": now_ms - 600_000,
                },
            ],
        )

    client = DexScreenerClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    scanner = ScannerAgent(client, ScannerConfig())
    batch = scanner.scan(open_mints=set(), cooldown_mints=set(), now_ms=now_ms)
    assert [c.symbol for c in batch.candidates] == ["GRAD"]
    reasons = {sym: reason for _, sym, reason in batch.filtered_out}
    assert "Post-Graduation" in reasons["PRE"]
    assert "Ratio FDV/Liquidité" in reasons["TRAP"]


def test_rug_check_blocks_top10_whale_concentration_excluding_amm() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "score": 10,
                "score_normalised": 5,
                "rugged": False,
                "graphInsidersDetected": 0,
                "risks": [],
                "knownAccounts": {
                    "PoolOwner": {"name": "Pump Fun", "type": "AMM"},
                },
                "topHolders": [
                    {"owner": "PoolOwner", "address": "PoolAddr", "pct": 55.0},
                    {"owner": "Whale1", "address": "W1", "pct": 25.0},
                    {"owner": "Whale2", "address": "W2", "pct": 18.0},
                ],
            },
        )

    client = RugCheckClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    agent = RugCheckAgent(client, RugCheckConfig(max_top10_holders_pct=35.0))
    rep = agent.inspect(_make_candidate(mint="WhaleMint"))
    assert rep.passed is False
    assert abs(rep.top10_holders_pct - 43.0) < 0.01
    assert "Concentration Top 10" in rep.reason


def test_partial_tp_moves_sl_to_breakeven_and_trails_uncapped() -> None:
    guardian = RiskGuardianAgent(
        RiskGuardianConfig(
            stop_loss_pct=-0.25,
            partial_tp_enabled=True,
            partial_tp_trigger_pct=0.20,
            partial_tp_sell_ratio=0.50,
            move_sl_to_breakeven=True,
            trailing_activation_pct=0.15,
            trailing_callback_pct=0.08,
        )
    )
    opened = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    pos = PaperPosition(
        id=1,
        mint="M",
        symbol="PART",
        name="Partial",
        pair_address="P",
        dex_id="raydium",
        url="",
        entry_price_usd=1.0,
        effective_entry_price_usd=1.0,
        current_price_usd=1.0,
        highest_price_usd=1.0,
        quantity_tokens=40.0,
        invested_usd=40.0,
        entry_fee_usd=0.6,
        entry_slippage_pct=0.01,
        opened_at=opened,
        last_updated_at=opened,
        partial_tp_taken=False,
    )

    # À +22 % -> déclenche PARTIAL_TP_50%
    sig1 = guardian.evaluate_position(pos, 1.22)
    assert sig1.should_exit is True
    assert sig1.exit_fraction == 0.50
    assert "PARTIAL_TP_50%" in sig1.reason

    # Une fois la moitié encaissée, l'autre moitié court jusqu'à +80 % sans plafond fixe
    pos.partial_tp_taken = True
    assert guardian.evaluate_position(pos, 1.80).should_exit is False

    # Si repli de -9 % depuis le pic 1.80 (soit 1.638) -> TRAILING_STOP en gros profit (+63.8 %)
    sig_trail = guardian.evaluate_position(pos, 1.63)
    assert sig_trail.should_exit is True
    assert sig_trail.exit_fraction == 1.0
    assert "TRAILING_STOP" in sig_trail.reason

    # Et si au contraire le prix était retombé à -1 % sous l'entrée -> BREAKEVEN_STOP (pas -25 %)
    pos.highest_price_usd = 1.22
    sig_be = guardian.evaluate_position(pos, 0.99)
    assert sig_be.should_exit is True
    assert "BREAKEVEN_STOP" in sig_be.reason


def test_rug_check_allows_small_insiders_and_blocks_massive_networks() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        insiders = 250 if "Massive" in request.url.path else 15
        return httpx.Response(
            200,
            json={
                "score": 1,
                "score_normalised": 1,
                "rugged": False,
                "graphInsidersDetected": insiders,
                "risks": [],
                "topHolders": [{"owner": "W1", "pct": 12.0}],
            },
        )

    client = RugCheckClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    agent = RugCheckAgent(client, RugCheckConfig(max_insiders_detected=60))

    assert agent.inspect(_make_candidate(mint="SmallMint")).passed is True
    rep_big = agent.inspect(_make_candidate(mint="MassiveMint"))
    assert rep_big.passed is False
    assert "massif" in rep_big.reason


def test_aggressive_strategy_allows_watch_at_4_of_10() -> None:
    cand = _make_candidate(symbol="SRO", name="Self Replicating")
    mom = MomentumSignal(passed=True, spike_ratio=3.0, buy_sell_ratio=1.5, reason="OK")
    rug = RugCheckReport(mint=cand.mint, passed=True, score=1, score_normalised=1, lp_locked_pct=100.0)

    def watch_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "reflexion": "Narratif solide mais jeune.",
                                    "decision": "WATCH",
                                    "conviction_score": 4,
                                    "confidence": 75,
                                    "risk_level": "ÉLEVÉ",
                                    "size_multiplier": 0.30,
                                    "risque_detail": "Sizing exploratoire 0.30x.",
                                }
                            )
                        }
                    }
                ]
            },
        )

    groq_cli = GroqClient(api_key="gsk_test", http_client=httpx.Client(transport=httpx.MockTransport(watch_handler)))
    researcher = WebResearchClient(http_client=httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(404))))

    # En mode équilibré -> WATCH 4/10 reste rejeté
    eq_agent = NarrativeAIAgent(groq_cli, AINarrativeConfig(strategy="equilibre", min_narrative_score=4, allow_watch_in_aggressive=True), researcher=researcher)
    assert eq_agent.evaluate(cand, mom, rug).passed is False

    # En mode agressif -> WATCH 4/10 passe avec sizing 0.30x
    ag_agent = NarrativeAIAgent(groq_cli, AINarrativeConfig(strategy="agressif", min_narrative_score=4, allow_watch_in_aggressive=True), researcher=researcher)
    res = ag_agent.evaluate(cand, mom, rug)
    assert res.passed is True
    assert abs(res.size_multiplier - 0.30) < 1e-4


def test_rug_check_retries_transient_error_and_blocks_rugged_without_insiders() -> None:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if "RetryMint" in request.url.path and calls["count"] == 1:
            raise httpx.ConnectTimeout("Transient SSL timeout")
        if "RuggedMint" in request.url.path:
            return httpx.Response(
                200,
                json={"score": 1, "score_normalised": 1, "rugged": True, "graphInsidersDetected": 0, "risks": []},
            )
        return httpx.Response(
            200,
            json={"score": 1, "score_normalised": 1, "rugged": False, "graphInsidersDetected": 5000, "risks": []},
        )

    client = RugCheckClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    agent = RugCheckAgent(client, RugCheckConfig(block_insiders=False))

    rep_retry = agent.inspect(_make_candidate(mint="RetryMint"))
    assert calls["count"] == 2
    assert rep_retry.passed is True

    rep_rugged = agent.inspect(_make_candidate(mint="RuggedMint"))
    assert rep_rugged.passed is False
    assert "RUGGED" in rep_rugged.reason



