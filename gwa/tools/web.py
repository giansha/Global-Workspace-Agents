"""Web search (Tavily with ddgs fallback) and readable webpage fetching tools."""

from __future__ import annotations

import asyncio
import re
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from gwa.config import GWAConfig
from gwa.tools.registry import ToolResult, ToolSpec

_STRIP_TAGS = ("script", "style", "nav", "footer", "noscript", "svg")
_TRUNCATION_MARKER = "\n...[truncated]"
_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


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


def _search_ddgs_sync(query: str, max_results: int) -> list[dict[str, str]]:
    from ddgs import DDGS

    with DDGS() as client:
        items = client.text(query, max_results=max_results)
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


def _format_search_results(provider: str, query: str, results: list[dict[str, str]]) -> str:
    if not results:
        return f"No web results found for {query!r} (provider={provider})."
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
    """Build ``web_search`` (Tavily with ddgs fallback) and ``web_fetch`` tools."""

    async def web_search(query: str, max_results: int = 5) -> ToolResult:
        cleaned_query = query.strip()
        if not cleaned_query:
            return ToolResult(success=False, output="Query must not be empty.", summary="web_search empty query")
        limit = max(1, min(15, int(max_results)))

        provider = ""
        results: list[dict[str, str]] = []
        errors: list[str] = []

        if config.tavily_api_key:
            try:
                results = await asyncio.to_thread(
                    _search_tavily_sync,
                    config.tavily_api_key,
                    cleaned_query,
                    limit,
                )
                provider = "tavily"
            except Exception as exc:
                errors.append(f"tavily: {exc}")

        if not provider:
            try:
                results = await asyncio.to_thread(_search_ddgs_sync, cleaned_query, limit)
                provider = "ddgs"
            except Exception as exc:
                errors.append(f"ddgs: {exc}")

        if not provider:
            detail = "; ".join(errors) if errors else "no search provider available"
            return ToolResult(
                success=False,
                output=f"Web search failed: {detail}",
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
        try:
            async with httpx.AsyncClient(
                follow_redirects=True,
                timeout=15.0,
                headers={"User-Agent": "GWA-v2/2.0 (+autonomous-reader)"},
            ) as client:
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
            description="Search the web for recent facts, documentation, or articles (Tavily with ddgs fallback).",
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
