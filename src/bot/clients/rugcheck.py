"""Client HTTP pour l'API publique RugCheck.xyz (rapport complet + top holders)."""

from __future__ import annotations

from typing import Any

import httpx

from bot.models import RugCheckReport

RUGCHECK_BASE = "https://api.rugcheck.xyz"
IGNORED_ACCOUNT_TYPES = {"AMM", "LOCKER"}


class RugCheckClient:
    """Client pour interroger les rapports de risque RugCheck.xyz."""

    def __init__(self, http_client: httpx.Client | None = None, timeout: float = 10.0) -> None:
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            timeout=timeout,
            headers={"User-Agent": "solana-8agent-paper-bot/0.1"},
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def fetch_summary(self, mint: str) -> RugCheckReport:
        """Récupère le rapport complet (/report) incluant topHolders, insiders et risques."""
        url = f"{RUGCHECK_BASE}/v1/tokens/{mint}/report"
        data: dict[str, Any] | None = None
        last_exc: Exception | None = None
        for _attempt in range(2):
            try:
                resp = self._client.get(url)
                resp.raise_for_status()
                data = resp.json()
                break
            except (httpx.HTTPError, ValueError) as exc:
                last_exc = exc

        if data is None:
            return RugCheckReport(
                mint=mint,
                passed=False,
                score=99999,
                score_normalised=100,
                lp_locked_pct=0.0,
                risks=[],
                reason=f"Erreur API RugCheck: {last_exc}",
                api_error=True,
            )

        top10_pct = self._compute_top10_non_pool_pct(data)
        lp_locked = self._extract_lp_locked_pct(data)

        return RugCheckReport(
            mint=mint,
            passed=True,
            score=int(data.get("score") or 0),
            score_normalised=int(data.get("score_normalised") or 0),
            lp_locked_pct=lp_locked,
            top10_holders_pct=top10_pct,
            insiders_detected=int(data.get("graphInsidersDetected") or 0),
            rugged=bool(data.get("rugged") or False),
            risks=list(data.get("risks") or []),
            reason="OK",
            api_error=False,
        )

    @staticmethod
    def _compute_top10_non_pool_pct(data: dict[str, Any]) -> float:
        holders = data.get("topHolders") or []
        known = data.get("knownAccounts") or {}
        if not isinstance(holders, list):
            return 0.0

        non_pool_pcts: list[float] = []
        for h in holders:
            if not isinstance(h, dict):
                continue
            owner = str(h.get("owner") or "")
            addr = str(h.get("address") or "")
            acct_info = known.get(owner) or known.get(addr) or {}
            acct_type = str(acct_info.get("type") or "").upper()
            if acct_type in IGNORED_ACCOUNT_TYPES:
                continue
            try:
                pct = float(h.get("pct") or 0.0)
            except (TypeError, ValueError):
                pct = 0.0
            if pct > 0:
                non_pool_pcts.append(pct)
            if len(non_pool_pcts) >= 10:
                break

        return round(sum(non_pool_pcts), 2)

    @staticmethod
    def _extract_lp_locked_pct(data: dict[str, Any]) -> float:
        if data.get("lpLockedPct") is not None:
            try:
                return float(data["lpLockedPct"])
            except (TypeError, ValueError):
                pass
        markets = data.get("markets") or []
        best = 0.0
        if isinstance(markets, list):
            for m in markets:
                if not isinstance(m, dict):
                    continue
                lp = m.get("lp") or {}
                if isinstance(lp, dict) and lp.get("lpLockedPct") is not None:
                    try:
                        best = max(best, float(lp["lpLockedPct"]))
                    except (TypeError, ValueError):
                        pass
        return best
