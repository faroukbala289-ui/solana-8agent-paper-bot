"""Chargement de la configuration YAML avec surcharges par variables d'environnement."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class PortfolioConfig:
    initial_capital_usd: float = 200.0
    max_position_pct: float = 0.20
    max_open_positions: int = 5
    min_trade_usd: float = 5.0
    max_daily_drawdown_pct: float = 0.35


@dataclass
class ScannerConfig:
    min_token_age_minutes: float = 2.0
    max_token_age_minutes: int = 360
    min_fdv_usd: float = 20000.0
    max_fdv_usd: float = 10_000_000.0
    min_liquidity_usd: float = 8000.0
    max_fdv_to_liquidity_ratio: float = 20.0
    allow_prebond_pumpfun: bool = False
    allowed_dex_ids: list[str] = field(default_factory=lambda: ["raydium", "pumpswap", "orca", "meteora"])
    max_candidates_per_cycle: int = 30


@dataclass
class VolumeMomentumConfig:
    min_m5_volume_usd: float = 1500.0
    min_m5_buys: int = 12
    min_buy_sell_ratio: float = 1.15
    min_volume_spike_ratio: float = 2.0
    min_m5_price_change_pct: float = 2.0
    max_m5_price_change_pct: float = 250.0


@dataclass
class RugCheckConfig:
    enabled: bool = True
    max_risk_score: int = 2000
    max_normalised_score: int = 45
    max_top10_holders_pct: float = 35.0
    block_insiders: bool = True
    max_insiders_detected: int = 60
    block_danger_risks: bool = True
    require_some_sells: bool = True
    fail_closed_on_api_error: bool = True


@dataclass
class ExecutionConfig:
    realistic_friction: bool = True
    gas_fee_usd: float = 0.001
    priority_fee_usd: float = 0.05
    jito_tip_usd: float = 0.05
    dex_fee_pct: float = 0.003
    buy_commission_pct: float = 0.01
    sell_commission_pct: float = 0.01
    base_slippage_pct: float = 0.01
    max_allowed_slippage_pct: float = 0.08


@dataclass
class RiskGuardianConfig:
    stop_loss_pct: float = -0.25
    take_profit_pct: float = 0.20
    partial_tp_enabled: bool = True
    partial_tp_trigger_pct: float = 0.20
    partial_tp_sell_ratio: float = 0.50
    move_sl_to_breakeven: bool = True
    trailing_activation_pct: float = 0.15
    trailing_callback_pct: float = 0.08
    max_hold_minutes: int = 180


@dataclass
class AINarrativeConfig:
    enabled: bool = True
    discovery_mode: bool = True          # Recherche IA non-déterministe (bypass le filtre Volume strict)
    strategy: str = "agressif"          # prudent | equilibre | agressif
    max_ai_evaluations_per_cycle: int = 2
    ai_cache_minutes: int = 10
    min_discovery_volume_m5_usd: float = 400.0
    provider: str = "groq"
    model: str = "qwen/qwen3.8-27b"
    min_narrative_score: int = 4
    allow_watch_in_aggressive: bool = True
    timeout_seconds: float = 6.0
    fail_open: bool = False
    api_key: str = ""
    tavily_api_key: str = ""
    serper_api_key: str = ""


@dataclass
class RuntimeConfig:
    poll_interval_seconds: int = 3
    db_path: str = "data/trading.db"
    state_json_path: str = "docs/data/state.json"
    dashboard_host: str = "0.0.0.0"
    dashboard_port: int = 8080


@dataclass
class BotConfig:
    portfolio: PortfolioConfig = field(default_factory=PortfolioConfig)
    scanner: ScannerConfig = field(default_factory=ScannerConfig)
    volume_momentum: VolumeMomentumConfig = field(default_factory=VolumeMomentumConfig)
    rug_check: RugCheckConfig = field(default_factory=RugCheckConfig)
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)
    risk_guardian: RiskGuardianConfig = field(default_factory=RiskGuardianConfig)
    ai_narrative: AINarrativeConfig = field(default_factory=AINarrativeConfig)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)


def _merge_dataclass(cls: type[Any], raw: dict[str, Any] | None) -> Any:
    if not raw:
        return cls()
    valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
    filtered = {k: v for k, v in raw.items() if k in valid_keys}
    return cls(**filtered)


def load_config(path: str | Path | None = None) -> BotConfig:
    """Charge la configuration depuis un fichier YAML et applique les env vars."""
    cfg_path = Path(path or os.environ.get("BOT_CONFIG_PATH", "config.yaml"))
    raw: dict[str, Any] = {}
    if cfg_path.exists():
        with cfg_path.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}

    cfg = BotConfig(
        portfolio=_merge_dataclass(PortfolioConfig, raw.get("portfolio")),
        scanner=_merge_dataclass(ScannerConfig, raw.get("scanner")),
        volume_momentum=_merge_dataclass(VolumeMomentumConfig, raw.get("volume_momentum")),
        rug_check=_merge_dataclass(RugCheckConfig, raw.get("rug_check")),
        execution=_merge_dataclass(ExecutionConfig, raw.get("execution")),
        risk_guardian=_merge_dataclass(RiskGuardianConfig, raw.get("risk_guardian")),
        ai_narrative=_merge_dataclass(AINarrativeConfig, raw.get("ai_narrative")),
        runtime=_merge_dataclass(RuntimeConfig, raw.get("runtime")),
    )

    if env_groq := os.environ.get("GROQ_API_KEY"):
        cfg.ai_narrative.api_key = env_groq
    if env_groq_model := os.environ.get("GROQ_MODEL"):
        cfg.ai_narrative.model = env_groq_model
    if env_tavily := os.environ.get("TAVILY_API_KEY"):
        cfg.ai_narrative.tavily_api_key = env_tavily
    if env_serper := os.environ.get("SERPER_API_KEY"):
        cfg.ai_narrative.serper_api_key = env_serper

    if env_db := os.environ.get("BOT_DB_PATH"):
        cfg.runtime.db_path = env_db
    if env_state := os.environ.get("BOT_STATE_JSON_PATH"):
        cfg.runtime.state_json_path = env_state
    if env_host := os.environ.get("BOT_HOST"):
        cfg.runtime.dashboard_host = env_host
    if env_port := os.environ.get("BOT_PORT"):
        cfg.runtime.dashboard_port = int(env_port)
    if env_poll := os.environ.get("BOT_POLL_INTERVAL_SECONDS"):
        cfg.runtime.poll_interval_seconds = int(env_poll)

    return cfg
