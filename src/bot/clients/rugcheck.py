"""Client HTTP pour l'API publique RugCheck.xyz."""

from __future__ import annotations

import httpx

from bot.models import RugCheckReport

RUGCHECK_BASE = "https://api.rugcheck.xyz"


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
        url = f"{RUGCHECK_BASE}/v1/tokens/{mint}/report/summary"
        try:
            resp = self._client.get(url)
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            return RugCheckReport(
                mint=mint,
                passed=False,
                score=99999,
                score_normalised=100,
                lp_locked_pct=0.0,
                risks=[],
                reason=f"Erreur API RugCheck: {exc}",
                api_error=True,
            )

        return RugCheckReport(
            mint=mint,
            passed=True,
            score=int(data.get("score") or 0),
            score_normalised=int(data.get("score_normalised") or 0),
            lp_locked_pct=float(data.get("lpLockedPct") or 0.0),
            risks=list(data.get("risks") or []),
            reason="OK",
            api_error=False,
        )
