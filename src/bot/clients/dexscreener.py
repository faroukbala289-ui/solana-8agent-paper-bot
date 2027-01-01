"""Client HTTP pour l'API publique DexScreener."""

from __future__ import annotations

import time
from typing import Any

import httpx

from bot.models import TokenCandidate

DEXSCREENER_BASE = "https://api.dexscreener.com"


class DexScreenerClient:
    """Client léger pour récupérer les nouvelles paires et prix réels Solana."""

    def __init__(self, http_client: httpx.Client | None = None, timeout: float = 10.0) -> None:
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            timeout=timeout,
            headers={"User-Agent": "solana-8agent-paper-bot/0.1"},
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _get_json(self, url: str) -> Any:
        resp = self._client.get(url)
        resp.raise_for_status()
        return resp.json()

    def fetch_latest_solana_mints(self, limit: int = 30) -> list[str]:
        """Découvre les adresses Solana récentes via token-profiles et token-boosts."""
        seen: set[str] = set()
        mints: list[str] = []

        for endpoint in (
            "/token-profiles/latest/v1",
            "/token-boosts/latest/v1",
            "/token-boosts/top/v1",
        ):
            try:
                items = self._get_json(f"{DEXSCREENER_BASE}{endpoint}")
            except httpx.HTTPError:
                continue
            if not isinstance(items, list):
                continue
            for item in items:
                if item.get("chainId") != "solana":
                    continue
                addr = item.get("tokenAddress")
                if addr and addr not in seen:
                    seen.add(addr)
                    mints.append(addr)
                    if len(mints) >= limit:
                        return mints
        return mints

    def fetch_pairs_for_mints(self, mints: list[str], now_ms: int | None = None) -> list[TokenCandidate]:
        """Récupère les métriques live par lots de 30 tokens max."""
        if not mints:
            return []
        now_ms = now_ms or int(time.time() * 1000)
        candidates: list[TokenCandidate] = []

        for i in range(0, len(mints), 30):
            batch = mints[i : i + 30]
            joined = ",".join(batch)
            try:
                pairs = self._get_json(f"{DEXSCREENER_BASE}/tokens/v1/solana/{joined}")
            except httpx.HTTPError:
                continue
            if not isinstance(pairs, list):
                continue

            # Garde la paire la plus liquide / volumineuse par token
            best_by_mint: dict[str, TokenCandidate] = {}
            for raw in pairs:
                candidate = self._parse_pair(raw, now_ms=now_ms)
                if candidate is None:
                    continue
                prev = best_by_mint.get(candidate.mint)
                if prev is None or candidate.volume_m5_usd > prev.volume_m5_usd:
                    best_by_mint[candidate.mint] = candidate

            candidates.extend(best_by_mint.values())
        return candidates

    @staticmethod
    def _parse_pair(raw: dict[str, Any], now_ms: int) -> TokenCandidate | None:
        if raw.get("chainId") != "solana":
            return None
        base = raw.get("baseToken") or {}
        mint = base.get("address")
        if not mint:
            return None

        try:
            price_usd = float(raw.get("priceUsd") or 0.0)
        except (TypeError, ValueError):
            price_usd = 0.0
        if price_usd <= 0:
            return None

        liq_obj = raw.get("liquidity")
        liquidity_usd: float | None = None
        if isinstance(liq_obj, dict) and liq_obj.get("usd") is not None:
            try:
                liquidity_usd = float(liq_obj["usd"])
            except (TypeError, ValueError):
                liquidity_usd = None

        vol = raw.get("volume") or {}
        txns = raw.get("txns") or {}
        m5_tx = txns.get("m5") or {}
        h1_tx = txns.get("h1") or {}
        chg = raw.get("priceChange") or {}

        created_ms = raw.get("pairCreatedAt")
        age_minutes: float | None = None
        if isinstance(created_ms, (int, float)) and created_ms > 0:
            age_minutes = max(0.0, (now_ms - int(created_ms)) / 60_000.0)

        info = raw.get("info") or {}
        websites = [
            str(w.get("url"))
            for w in (info.get("websites") or [])
            if isinstance(w, dict) and w.get("url")
        ]
        socials = [
            f"{s.get('type', 'social')}:{s.get('url')}"
            for s in (info.get("socials") or [])
            if isinstance(s, dict) and s.get("url")
        ]

        return TokenCandidate(
            mint=mint,
            symbol=str(base.get("symbol") or "UNKNOWN"),
            name=str(base.get("name") or "Unknown Token"),
            pair_address=str(raw.get("pairAddress") or ""),
            dex_id=str(raw.get("dexId") or "unknown"),
            url=str(raw.get("url") or f"https://dexscreener.com/solana/{mint}"),
            price_usd=price_usd,
            fdv_usd=float(raw.get("fdv") or 0.0),
            market_cap_usd=float(raw.get("marketCap") or raw.get("fdv") or 0.0),
            liquidity_usd=liquidity_usd,
            volume_m5_usd=float(vol.get("m5") or 0.0),
            volume_h1_usd=float(vol.get("h1") or 0.0),
            volume_h24_usd=float(vol.get("h24") or 0.0),
            buys_m5=int(m5_tx.get("buys") or 0),
            sells_m5=int(m5_tx.get("sells") or 0),
            buys_h1=int(h1_tx.get("buys") or 0),
            sells_h1=int(h1_tx.get("sells") or 0),
            price_change_m5_pct=float(chg.get("m5") or 0.0),
            price_change_h1_pct=float(chg.get("h1") or 0.0),
            pair_created_at_ms=int(created_ms) if isinstance(created_ms, (int, float)) else None,
            age_minutes=age_minutes,
            websites=websites,
            socials=socials,
        )
