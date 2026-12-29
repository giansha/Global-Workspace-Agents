"""Web search (multi-provider with ddgs fallback) and readable webpage fetching tools."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import re
from typing import Any
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from gwa.config import GWAConfig
from gwa.tools.registry import ToolResult, ToolSpec

_STRIP_TAGS = ("script", "style", "nav", "footer", "noscript", "svg")
_TRUNCATION_MARKER = "\n...[truncated]"
_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_DDGS_FALLBACK_BACKEND = "bing,google,yahoo"
_USER_AGENT = "GWA-v2/2.2 (+autonomous-reader)"


def extract_readable_text(html: str, max_chars: int = 6000) -> str:
    """Strip scripts/styles/navigation noise from HTML and return compact readable text."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(_STRIP_TAGS):
        tag.decompose()

    container = soup.find("main") or soup.find("article") or soup.body or soup
    raw_text = container.get_text(separator="\n")

    cleaned_lines: list[str] = []
    for line in raw_text.splitlines():
        normalized = _WHITESPACE_RE.sub(" ", line).strip()
        if normalized:
            cleaned_lines.append(normalized)
    text = _MULTI_NEWLINE_RE.sub("\n\n", "\n".join(cleaned_lines)).strip()

    limit = max(0, int(max_chars))
    if len(text) <= limit:
        return text
    if limit > len(_TRUNCATION_MARKER) + 10:
        return text[: limit - len(_TRUNCATION_MARKER)].rstrip() + _TRUNCATION_MARKER
    return text[:limit]


def _resolve_proxy(config: GWAConfig) -> str | None:
    explicit = config.search_proxy.strip()
    if explicit:
        return explicit
    for env_key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    return None


def _is_ddgs_no_results_error(exc: Exception) -> bool:
    return "no results found" in str(exc).lower()


def _normalize_ddgs_items(items: Any, max_results: int) -> list[dict[str, str]]:
    normalized: list[dict[str, str]] = []
    for item in (items or [])[:max_results]:
        if not isinstance(item, dict):
            continue
        normalized.append(
            {
                "title": str(item.get("title", "")).strip(),
                "url": str(item.get("href", item.get("url", ""))).strip(),
                "snippet": str(item.get("body", item.get("snippet", ""))).strip(),
            }
        )
    return normalized


def _search_tavily_sync(api_key: str, query: str, max_results: int) -> list[dict[str, str]]:
    from tavily import TavilyClient

    client = TavilyClient(api_key=api_key)
    response = client.search(query=query, max_results=max_results)
    items = response.get("results", []) if isinstance(response, dict) else []
    normalized: list[dict[str, str]] = []
    for item in items[:max_results]:
        if not isinstance(item, dict):
            continue
        normalized.append(
            {
                "title": str(item.get("title", "")).strip(),
                "url": str(item.get("url", "")).strip(),
                "snippet": str(item.get("content", item.get("snippet", ""))).strip(),
            }
        )
    return normalized


def _search_ddgs_sync(
    query: str,
    max_results: int,
    proxy: str | None = None,
) -> list[dict[str, str]]:
    from ddgs import DDGS

    def _run_once(backend: str) -> list[dict[str, str]]:
        with DDGS(proxy=proxy, timeout=12) as client:
            items = client.text(query, max_results=max_results, backend=backend)
        return _normalize_ddgs_items(items, max_results)

    try:
        results = _run_once("auto")
        if results:
            return results
    except Exception as exc:
        if not _is_ddgs_no_results_error(exc):
            raise

    # ddgs v9 raises DDGSException("No results found.") on zero-hit or region-filtered queries;
    # retry once with explicit mainstream backends before returning a clean empty list.
    try:
        return _run_once(_DDGS_FALLBACK_BACKEND)
    except Exception as exc:
        if _is_ddgs_no_results_error(exc):
            return []
        raise


async def _search_brave_async(
    api_key: str,
    query: str,
    max_results: int,
    proxy: str | None = None,
) -> list[dict[str, str]]:
    client_kwargs: dict[str, Any] = {
        "timeout": 15.0,
        "headers": {
            "Accept": "application/json",
            "X-Subscription-Token": api_key,
            "User-Agent": _USER_AGENT,
        },
    }
    if proxy:
        client_kwargs["proxy"] = proxy
    async with httpx.AsyncClient(**client_kwargs) as client:
        resp = await client.get(
            "https://api.search.brave.com/res/v1/web/search",
            params={"q": query, "count": max_results},
        )
        resp.raise_for_status()
        payload = resp.json()
    items = (payload.get("web") or {}).get("results") or [] if isinstance(payload, dict) else []
    normalized: list[dict[str, str]] = []
    for item in items[:max_results]:
        if not isinstance(item, dict):
            continue
        normalized.append(
            {
                "title": str(item.get("title", "")).strip(),
                "url": str(item.get("url", "")).strip(),
                "snippet": str(item.get("description", item.get("snippet", ""))).strip(),
            }
        )
    return normalized


async def _search_serper_async(
    api_key: str,
    query: str,
    max_results: int,
    proxy: str | None = None,
) -> list[dict[str, str]]:
    client_kwargs: dict[str, Any] = {
        "timeout": 15.0,
        "headers": {
            "X-API-KEY": api_key,
            "Content-Type": "application/json",
            "User-Agent": _USER_AGENT,
        },
    }
    if proxy:
        client_kwargs["proxy"] = proxy
    async with httpx.AsyncClient(**client_kwargs) as client:
        resp = await client.post(
            "https://google.serper.dev/search",
            json={"q": query, "num": max_results},
        )
        resp.raise_for_status()
        payload = resp.json()
    items = payload.get("organic") or [] if isinstance(payload, dict) else []
    normalized: list[dict[str, str]] = []
    for item in items[:max_results]:
        if not isinstance(item, dict):
            continue
        normalized.append(
            {
                "title": str(item.get("title", "")).strip(),
                "url": str(item.get("link", item.get("url", ""))).strip(),
                "snippet": str(item.get("snippet", "")).strip(),
            }
        )
    return normalized


async def _search_searxng_async(
    base_url: str,
    query: str,
    max_results: int,
    proxy: str | None = None,
) -> list[dict[str, str]]:
    endpoint = base_url.strip().rstrip("/")
    if not endpoint.endswith("/search"):
        endpoint = f"{endpoint}/search"
    client_kwargs: dict[str, Any] = {
        "timeout": 15.0,
        "headers": {"Accept": "application/json", "User-Agent": _USER_AGENT},
    }
    if proxy:
        client_kwargs["proxy"] = proxy
    async with httpx.AsyncClient(**client_kwargs) as client:
        resp = await client.get(endpoint, params={"q": query, "format": "json"})
        resp.raise_for_status()
        payload = resp.json()
    items = payload.get("results") or [] if isinstance(payload, dict) else []
    normalized: list[dict[str, str]] = []
    for item in items[:max_results]:
        if not isinstance(item, dict):
            continue
        normalized.append(
            {
                "title": str(item.get("title", "")).strip(),
                "url": str(item.get("url", "")).strip(),
                "snippet": str(item.get("content", item.get("snippet", ""))).strip(),
            }
        )
    return normalized


def _provider_missing_hint(provider: str) -> str:
    hints = {
        "tavily": "Set GWA_TAVILY_API_KEY or [search].tavily_api_key in config.toml.",
        "brave": "Set GWA_BRAVE_API_KEY or [search].brave_api_key in config.toml.",
        "serper": "Set GWA_SERPER_API_KEY or [search].serper_api_key in config.toml.",
        "searxng": "Set GWA_SEARXNG_URL or [search].searxng_url in config.toml (e.g. http://127.0.0.1:8080).",
        "ddgs": "Install the `ddgs` package (`pip install ddgs`).",
    }
    return hints.get(provider, "Check [search] settings in config.toml.")


def get_search_status(config: GWAConfig) -> dict[str, Any]:
    """Summarize configured web search providers, effective fallback order, and readiness."""
    ddgs_installed = importlib.util.find_spec("ddgs") is not None
    tavily_installed = importlib.util.find_spec("tavily") is not None

    configured = {
        "tavily": bool(config.tavily_api_key.strip()),
        "brave": bool(config.brave_api_key.strip()),
        "serper": bool(config.serper_api_key.strip()),
        "searxng": bool(config.searxng_url.strip()),
        "ddgs": ddgs_installed,
    }

    selected = config.search_provider
    issue = ""
    if selected == "auto":
        order = [
            name
            for name in ("tavily", "brave", "serper", "searxng")
            if configured[name]
        ]
        if ddgs_installed:
            order.append("ddgs")
        ready = len(order) > 0
        if not ready:
            issue = "No web search provider configured and `ddgs` is not installed."
        elif order == ["tavily", "ddgs"] and not tavily_installed:
            issue = "tavily_api_key is set but `tavily-python` is not installed (will fall back to ddgs)."
    else:
        order = [selected]
        if selected == "tavily" and not configured["tavily"]:
            ready = False
            issue = _provider_missing_hint("tavily")
        elif selected == "tavily" and not tavily_installed:
            ready = False
            issue = "search_provider='tavily' requires `tavily-python` (`pip install tavily-python`)."
        elif selected in {"brave", "serper", "searxng"} and not configured[selected]:
            ready = False
            issue = _provider_missing_hint(selected)
        elif selected == "ddgs" and not ddgs_installed:
            ready = False
            issue = _provider_missing_hint("ddgs")
        else:
            ready = True

    return {
        "provider": selected,
        "effective_order": order,
        "configured_providers": configured,
        "ddgs_installed": ddgs_installed,
        "tavily_installed": tavily_installed,
        "proxy_configured": bool(_resolve_proxy(config)),
        "ready": ready,
        "issue": issue,
    }


def _format_search_results(provider: str, query: str, results: list[dict[str, str]]) -> str:
    if not results:
        return (
            f"No web results found for {query!r} (provider={provider}). "
            "Try broader or shorter keywords, or configure a dedicated search API "
            "(tavily/brave/serper/searxng) under [search] in config.toml."
        )
    lines = [f"Search results for {query!r} (provider={provider}):"]
    for idx, item in enumerate(results, start=1):
        title = item["title"] or "(untitled)"
        url = item["url"]
        snippet = item["snippet"]
        entry = f"{idx}. {title}"
        if url:
            entry += f"\n   URL: {url}"
        if snippet:
            entry += f"\n   {snippet}"
        lines.append(entry)
    return "\n".join(lines)


def build_web_tools(config: GWAConfig) -> list[ToolSpec]:
    """Build ``web_search`` (multi-provider with ddgs fallback) and ``web_fetch`` tools."""

    async def _run_provider(name: str, query: str, limit: int) -> list[dict[str, str]]:
        explicit_proxy = config.search_proxy.strip() or None
        ddgs_proxy = _resolve_proxy(config)
        if name == "tavily":
            key = config.tavily_api_key.strip()
            if not key:
                raise RuntimeError(_provider_missing_hint("tavily"))
            return await asyncio.to_thread(_search_tavily_sync, key, query, limit)
        if name == "brave":
            key = config.brave_api_key.strip()
            if not key:
                raise RuntimeError(_provider_missing_hint("brave"))
            return await _search_brave_async(key, query, limit, proxy=explicit_proxy)
        if name == "serper":
            key = config.serper_api_key.strip()
            if not key:
                raise RuntimeError(_provider_missing_hint("serper"))
            return await _search_serper_async(key, query, limit, proxy=explicit_proxy)
        if name == "searxng":
            url = config.searxng_url.strip()
            if not url:
                raise RuntimeError(_provider_missing_hint("searxng"))
            return await _search_searxng_async(url, query, limit, proxy=explicit_proxy)
        if name == "ddgs":
            if ddgs_proxy:
                return await asyncio.to_thread(_search_ddgs_sync, query, limit, ddgs_proxy)
            return await asyncio.to_thread(_search_ddgs_sync, query, limit)
        raise RuntimeError(f"Unknown search provider: {name!r}")

    async def web_search(query: str, max_results: int = 5) -> ToolResult:
        cleaned_query = query.strip()
        if not cleaned_query:
            return ToolResult(success=False, output="Query must not be empty.", summary="web_search empty query")
        limit = max(1, min(15, int(max_results)))

        if config.search_provider == "auto":
            candidates: list[str] = []
            if config.tavily_api_key.strip():
                candidates.append("tavily")
            if config.brave_api_key.strip():
                candidates.append("brave")
            if config.serper_api_key.strip():
                candidates.append("serper")
            if config.searxng_url.strip():
                candidates.append("searxng")
            candidates.append("ddgs")
        else:
            candidates = [config.search_provider]

        provider = ""
        results: list[dict[str, str]] = []
        errors: list[str] = []

        for candidate in candidates:
            try:
                results = await _run_provider(candidate, cleaned_query, limit)
                provider = candidate
                break
            except Exception as exc:
                errors.append(f"{candidate}: {exc}")

        if not provider:
            detail = "; ".join(errors) if errors else "no search provider available"
            hint = (
                " Run `gwa web status` to inspect search configuration, set a dedicated provider "
                "([search] tavily/brave/serper/searxng), or configure GWA_SEARCH_PROXY if behind a firewall."
            )
            return ToolResult(
                success=False,
                output=f"Web search failed: {detail}.{hint}",
                summary=f"web_search failed ({cleaned_query[:30]})",
                novelty_score=0.0,
            )

        output = _format_search_results(provider, cleaned_query, results)
        return ToolResult(
            success=True,
            output=output,
            summary=f"web_search [{provider}] '{cleaned_query[:40]}' -> {len(results)} results",
            novelty_score=0.75 if results else 0.1,
            data={"provider": provider, "query": cleaned_query, "results": results},
        )

    async def web_fetch(url: str, max_chars: int = 6000) -> ToolResult:
        cleaned_url = url.strip()
        parsed = urlparse(cleaned_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return ToolResult(
                success=False,
                output=f"Unsupported or invalid URL: {url!r} (only http/https allowed).",
                summary="web_fetch invalid url",
            )

        limit = max(100, min(50000, int(max_chars)))
        client_kwargs: dict[str, Any] = {
            "follow_redirects": True,
            "timeout": 15.0,
            "headers": {"User-Agent": _USER_AGENT},
        }
        if config.search_proxy.strip():
            client_kwargs["proxy"] = config.search_proxy.strip()
        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                response = await client.get(cleaned_url)
                response.raise_for_status()
        except httpx.HTTPError as exc:
            return ToolResult(
                success=False,
                output=f"Failed to fetch {cleaned_url}: {exc}",
                summary=f"web_fetch failed: {parsed.netloc}",
                novelty_score=0.0,
            )

        content_type = response.headers.get("content-type", "").lower()
        body = response.text
        if "html" in content_type or "xml" in content_type or not content_type:
            text = extract_readable_text(body, max_chars=limit)
        else:
            if len(body) <= limit:
                text = body
            else:
                text = body[: max(0, limit - len(_TRUNCATION_MARKER))].rstrip() + _TRUNCATION_MARKER

        final_url = str(response.url)
        return ToolResult(
            success=True,
            output=text or "(empty page content)",
            summary=f"web_fetch {parsed.netloc} ({len(text)} chars)",
            novelty_score=0.8 if text.strip() else 0.1,
            data={"url": final_url, "status_code": response.status_code, "content_type": content_type},
        )

    return [
        ToolSpec(
            name="web_search",
            description=(
                "Search the web for recent facts, documentation, or articles "
                "(supports tavily, brave, serper, searxng, and free ddgs fallback)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query."},
                    "max_results": {"type": "integer", "description": "Maximum results (1-15).", "default": 5},
                },
                "required": ["query"],
            },
            handler=web_search,
            mutates_workspace=False,
            source="builtin:web",
            risk_level="network",
        ),
        ToolSpec(
            name="web_fetch",
            description="Fetch an http/https webpage and extract clean readable text without scripts or navigation.",
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "HTTP or HTTPS URL to fetch."},
                    "max_chars": {"type": "integer", "description": "Maximum characters to return.", "default": 6000},
                },
                "required": ["url"],
            },
            handler=web_fetch,
            mutates_workspace=False,
            source="builtin:web",
            risk_level="network",
        ),
    ]
