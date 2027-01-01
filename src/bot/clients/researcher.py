"""Client de recherche web & réseaux sociaux (site web, X oEmbed, et recherche optionnelle Tavily/Serper)."""

from __future__ import annotations

import html
import re
from typing import Any

import httpx

TWITTER_OEMBED_URL = "https://publish.twitter.com/oembed"
TAVILY_SEARCH_URL = "https://api.tavily.com/search"
SERPER_SEARCH_URL = "https://google.serper.dev/search"

TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
META_DESC_RE = re.compile(
    r'<meta[^>]+name=["\']description["\'][^>]+content=["\'](.*?)["\']',
    re.IGNORECASE | re.DOTALL,
)
TAG_RE = re.compile(r"<[^>]+>")


def _clean_text(raw: str, max_len: int = 300) -> str:
    txt = html.unescape(TAG_RE.sub(" ", raw))
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:max_len]


class WebResearchClient:
    """Collecte des indices réels sur le site web, les liens X/Twitter et le web."""

    def __init__(
        self,
        tavily_api_key: str = "",
        serper_api_key: str = "",
        timeout: float = 5.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._tavily_key = tavily_api_key.strip()
        self._serper_key = serper_api_key.strip()
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (compatible; SolanaResearchBot/0.1)"},
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def research_token(
        self,
        symbol: str,
        name: str,
        websites: list[str],
        socials: list[str],
    ) -> dict[str, Any]:
        """Inspecte les liens sociaux, le site web et effectue des recherches web si configuré."""
        website_reports = [self._inspect_website(url) for url in websites[:2]]
        x_reports = self._inspect_x_links(socials, website_reports)
        linkedin_links = self._extract_linkedin_links(socials, website_reports)

        web_search = self._search_web_profiles(symbol, name)
        return {
            "websites_checked": website_reports,
            "x_twitter": x_reports,
            "linkedin_links_found": linkedin_links,
            "web_search": web_search,
        }

    def _inspect_website(self, url: str) -> dict[str, Any]:
        if not url.startswith(("http://", "https://")):
            return {"url": url, "reachable": False, "error": "URL invalide"}
        try:
            resp = self._client.get(url)
            body = resp.text[:40_000]
            title_m = TITLE_RE.search(body)
            desc_m = META_DESC_RE.search(body)
            found_x = sorted(set(re.findall(r"https?://(?:x\.com|twitter\.com)/[A-Za-z0-9_./]+", body)))[:3]
            found_li = sorted(set(re.findall(r"https?://(?:[a-z]+\.)?linkedin\.com/[A-Za-z0-9_./-]+", body)))[:3]
            return {
                "url": url,
                "status": resp.status_code,
                "reachable": 200 <= resp.status_code < 400,
                "title": _clean_text(title_m.group(1), 140) if title_m else "",
                "description": _clean_text(desc_m.group(1), 220) if desc_m else "",
                "links_x": found_x,
                "links_linkedin": found_li,
            }
        except (httpx.HTTPError, ValueError) as exc:
            return {"url": url, "reachable": False, "error": str(exc)[:120]}

    def _inspect_x_links(
        self,
        socials: list[str],
        website_reports: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        urls: list[str] = []
        for s in socials:
            if ":" in s:
                _, u = s.split(":", 1)
                if "x.com/" in u or "twitter.com/" in u:
                    urls.append(u)
        for wr in website_reports:
            for u in wr.get("links_x", []):
                if u not in urls:
                    urls.append(u)

        results: list[dict[str, Any]] = []
        for u in urls[:2]:
            if "/status/" in u:
                results.append(self._fetch_x_oembed(u))
            else:
                results.append({"url": u, "type": "profile_link_only", "note": "Profil X détecté (lecture directe bloquée sans API X/recherche)"})
        return results

    def _fetch_x_oembed(self, tweet_url: str) -> dict[str, Any]:
        try:
            resp = self._client.get(TWITTER_OEMBED_URL, params={"url": tweet_url})
            if resp.status_code != 200:
                return {"url": tweet_url, "reachable": False, "status": resp.status_code}
            data = resp.json()
            return {
                "url": tweet_url,
                "reachable": True,
                "author_name": data.get("author_name", ""),
                "author_url": data.get("author_url", ""),
                "tweet_text": _clean_text(str(data.get("html", "")), 320),
            }
        except (httpx.HTTPError, ValueError) as exc:
            return {"url": tweet_url, "reachable": False, "error": str(exc)[:120]}

    @staticmethod
    def _extract_linkedin_links(
        socials: list[str],
        website_reports: list[dict[str, Any]],
    ) -> list[str]:
        links: list[str] = []
        for s in socials:
            if "linkedin.com" in s:
                links.append(s.split(":", 1)[-1])
        for wr in website_reports:
            for u in wr.get("links_linkedin", []):
                if u not in links:
                    links.append(u)
        return links[:3]

    def _search_web_profiles(self, symbol: str, name: str) -> dict[str, Any]:
        query = f'"{name}" OR "{symbol}" solana (site:x.com OR site:linkedin.com OR crypto)'
        if self._tavily_key:
            try:
                resp = self._client.post(
                    TAVILY_SEARCH_URL,
                    json={
                        "api_key": self._tavily_key,
                        "query": query,
                        "max_results": 4,
                        "search_depth": "basic",
                    },
                )
                resp.raise_for_status()
                items = [
                    {
                        "title": r.get("title", ""),
                        "url": r.get("url", ""),
                        "snippet": _clean_text(str(r.get("content", "")), 200),
                    }
                    for r in resp.json().get("results", [])[:4]
                ]
                return {"provider": "tavily", "results": items}
            except (httpx.HTTPError, ValueError) as exc:
                return {"provider": "tavily", "error": str(exc)[:120], "results": []}

        if self._serper_key:
            try:
                resp = self._client.post(
                    SERPER_SEARCH_URL,
                    headers={"X-API-KEY": self._serper_key, "Content-Type": "application/json"},
                    json={"q": query, "num": 4},
                )
                resp.raise_for_status()
                items = [
                    {
                        "title": r.get("title", ""),
                        "url": r.get("link", ""),
                        "snippet": _clean_text(str(r.get("snippet", "")), 200),
                    }
                    for r in resp.json().get("organic", [])[:4]
                ]
                return {"provider": "serper", "results": items}
            except (httpx.HTTPError, ValueError) as exc:
                return {"provider": "serper", "error": str(exc)[:120], "results": []}

        return {
            "provider": "none",
            "note": "Recherche globale X/LinkedIn/Google désactivée (ajoutez TAVILY_API_KEY ou SERPER_API_KEY dans .env pour l'activer).",
            "results": [],
        }
