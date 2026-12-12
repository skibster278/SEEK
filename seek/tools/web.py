"""Web research tools that work with any model backend.

With the Anthropic backend SEEK also exposes Anthropic's server-side web_search/web_fetch;
these local tools are the portable versions (and what local models use).
"""
from __future__ import annotations

import asyncio
import html
import os
import re
from urllib.parse import parse_qs, unquote, urlparse

import httpx2 as httpx

from ..config import settings
from .base import ToolContext, ToolResult, tool

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36 SEEK/0.1"


def html_to_text(raw: str) -> tuple[str, str]:
    """Very small readability-style extraction: returns (title, text)."""
    title_m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.I | re.S)
    title = html.unescape(title_m.group(1).strip()) if title_m else ""
    raw = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header|form|iframe)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr|section|article)>", "\n", raw)
    raw = re.sub(r"(?i)<li[^>]*>", "\n• ", raw)
    raw = re.sub(r"(?i)<h([1-6])[^>]*>", lambda m: "\n" + "#" * int(m.group(1)) + " ", raw)
    text = re.sub(r"<[^>]+>", " ", raw)
    text = html.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n\s*", "\n\n", text)
    return title, text.strip()


async def _ddg(query: str, n: int) -> list[dict]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=4), headers={"User-Agent": UA}, follow_redirects=True) as c:
        r = await c.post("https://html.duckduckgo.com/html/", data={"q": query})
        r.raise_for_status()
    results = []
    for m in re.finditer(
        r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>.*?(?:class="result__snippet"[^>]*>(.*?)</a>)?',
        r.text, re.S,
    ):
        href, title, snippet = m.group(1), m.group(2), m.group(3) or ""
        if "uddg=" in href:
            href = unquote(parse_qs(urlparse(href).query).get("uddg", [href])[0])
        if "duckduckgo.com/y.js" in href:  # ads
            continue
        results.append({
            "title": html.unescape(re.sub("<[^>]+>", "", title)).strip(),
            "url": href,
            "snippet": html.unescape(re.sub("<[^>]+>", "", snippet)).strip(),
        })
        if len(results) >= n:
            break
    return results


def _clean(s: str) -> str:
    return html.unescape(re.sub("<[^>]+>", "", s or "")).strip()


async def _ddg_lite(query: str, n: int) -> list[dict]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=4), headers={"User-Agent": UA}, follow_redirects=True) as c:
        r = await c.post("https://lite.duckduckgo.com/lite/", data={"q": query})
        r.raise_for_status()
    return parse_ddg_lite(r.text, n)


def parse_ddg_lite(page: str, n: int) -> list[dict]:
    anchors = re.finditer(r"<a([^>]+class=['\"]result-link['\"][^>]*)>(.*?)</a>", page, re.S)
    snippets = re.findall(r"class=['\"]result-snippet['\"][^>]*>(.*?)</td>", page, re.S)
    out = []
    for i, m in enumerate(anchors):
        href_m = re.search(r"href=['\"]([^'\"]+)['\"]", m.group(1))
        if not href_m:
            continue
        href = html.unescape(href_m.group(1))
        if href.startswith("//"):
            href = "https:" + href
        if "uddg=" in href:
            href = unquote(parse_qs(urlparse(href).query).get("uddg", [href])[0])
        out.append({"title": _clean(m.group(2)), "url": href, "snippet": _clean(snippets[i]) if i < len(snippets) else ""})
        if len(out) >= n:
            break
    return out


def _bing_target(href: str) -> str:
    """Bing wraps result links in /ck/a?...&u=a1<base64url of the real URL>."""
    href = html.unescape(href)
    if "bing.com/ck/a" in href:
        u = parse_qs(urlparse(href).query).get("u", [""])[0]
        if u.startswith("a1"):
            try:
                import base64
                b = u[2:]
                return base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)).decode("utf-8", "replace")
            except Exception:
                return href
    return href


async def _bing(query: str, n: int) -> list[dict]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=4), headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"},
                                 follow_redirects=True) as c:
        r = await c.get("https://www.bing.com/search", params={"q": query, "count": max(n, 10)})
        r.raise_for_status()
    return parse_bing(r.text, n)


def parse_bing(page: str, n: int) -> list[dict]:
    out = []
    for block in re.findall(r'<li class="b_algo".*?</li>', page, re.S):
        m = re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not m:
            continue
        sn = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        out.append({"title": _clean(m.group(2)), "url": _bing_target(m.group(1)), "snippet": _clean(sn.group(1)) if sn else ""})
        if len(out) >= n:
            break
    return out


async def _brave(query: str, n: int) -> list[dict]:
    key = os.environ.get("BRAVE_API_KEY")
    if not key:
        raise RuntimeError("BRAVE_API_KEY is not set")
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get("https://api.search.brave.com/res/v1/web/search", params={"q": query, "count": n},
                        headers={"X-Subscription-Token": key, "Accept": "application/json"})
        r.raise_for_status()
    return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": re.sub("<[^>]+>", "", x.get("description", ""))}
            for x in r.json().get("web", {}).get("results", [])[:n]]


@tool(
    "search_web",
    "Search the web. Returns titles, URLs and snippets. Follow up with fetch_url to read sources; "
    "prefer primary sources and cross-check important claims across more than one.",
    {"properties": {"query": {"type": "string"}, "count": {"type": "integer"}}, "required": ["query"]},
    category="web",
    summarize=lambda a: f"search: {a.get('query', '')}",
)
async def search_web(ctx: ToolContext, query: str, count: int = 5) -> ToolResult:
    provider = settings.get("search.provider", "duckduckgo")
    # Try the chosen engine first, then fall back: search engines often return nothing (or block)
    # requests from cloud servers, and "no results" there was a common cause of SEEK giving up.
    chain = ([("brave", _brave)] if provider == "brave" else []) + [
        ("duckduckgo", _ddg), ("duckduckgo-lite", _ddg_lite), ("bing", _bing)]
    # Race them: all engines start at once and the first to return results wins, so a slow or
    # blocked engine no longer adds its whole timeout to the wait (they used to run one by one).
    results, errors = [], []
    tasks = {asyncio.ensure_future(asyncio.wait_for(fn(query, count), timeout=9)): name for name, fn in chain}
    pending = set(tasks)
    try:
        while pending and not results:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            # prefer the earliest engine in `chain` if several finish together
            for t in sorted(done, key=lambda x: [n for n, _ in chain].index(tasks[x])):
                try:
                    got = t.result()
                except Exception as e:  # noqa: BLE001 - any engine failure just means rely on the others
                    errors.append(f"{tasks[t]}: {type(e).__name__}")
                    continue
                if got and not results:
                    results = got
                elif not got:
                    errors.append(f"{tasks[t]}: no results")
    finally:
        for t in pending:
            t.cancel()
    if not results:
        return ToolResult("Search is not returning anything right now (" + "; ".join(errors) + "). Do NOT try other "
                          "search engines, the browser, or more fetches: answer from what you already know, and say "
                          "briefly that you couldn't look it up.", is_error=bool(errors and all("no results" not in e for e in errors)))
    body = "\n\n".join(f"[{i+1}] {r['title']}\n{r['url']}\n{r['snippet']}" for i, r in enumerate(results))
    return ToolResult(body + "\n\n(If a result above already answers the question, answer now; don't search or fetch more.)")


@tool(
    "fetch_url",
    "Fetch a web page or text/JSON resource and return its readable text. Use offset to page through long documents.",
    {
        "properties": {
            "url": {"type": "string"},
            "offset": {"type": "integer", "description": "Character offset to start from (default 0)."},
            "max_chars": {"type": "integer", "description": "Default 6000."},
        },
        "required": ["url"],
    },
    category="web",
    summarize=lambda a: f"fetch: {a.get('url', '')}",
)
async def fetch_url(ctx: ToolContext, url: str, offset: int = 0, max_chars: int = 6000) -> ToolResult:
    if not re.match(r"^https?://", url):
        return ToolResult("Only http(s) URLs are supported.", is_error=True)
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(12, connect=5), headers={"User-Agent": UA}, follow_redirects=True) as c:
            r = await c.get(url)
    except Exception as e:
        return ToolResult(f"Fetch failed: {e}", is_error=True)
    ctype = r.headers.get("content-type", "")
    if r.status_code >= 400:
        return ToolResult(f"HTTP {r.status_code} for {url}", is_error=True)
    if "html" in ctype:
        title, text = html_to_text(r.text)
    elif any(t in ctype for t in ("json", "text", "xml", "csv", "javascript")):
        title, text = "", r.text
    else:
        return ToolResult(f"{url} is {ctype or 'binary'} ({len(r.content)} bytes); not readable as text. "
                          "Download it with run_python if you need to process it.")
    chunk = text[offset: offset + max_chars]
    more = len(text) - (offset + len(chunk))
    header = f"URL: {r.url}\nTitle: {title}\nLength: {len(text)} chars\n\n" if title or offset == 0 else ""
    tail = f"\n\n[... {more} more chars; call again with offset={offset + len(chunk)}]" if more > 0 else ""
    return ToolResult(header + chunk + tail)


@tool(
    "search_public_reference",
    "Search Wikipedia or Wikidata for public reference information about topics, named public "
    "figures, organizations and places. Returns source links, not verified identity matches. "
    "Does not perform facial recognition or retrieve private records.",
    {"properties": {
        "query": {"type": "string"},
        "database": {"type": "string", "enum": ["wikipedia", "wikidata"]},
        "count": {"type": "integer"},
    }, "required": ["query"]},
    category="web",
    summarize=lambda a: f"public reference: {a.get('query', '')}",
)
async def search_public_reference(
    ctx: ToolContext, query: str, database: str = "wikipedia", count: int = 5,
) -> ToolResult:
    query = query.strip()
    if not query:
        return ToolResult("Enter a topic or public entity name.", is_error=True)
    count = max(1, min(count, 10))
    if database not in ("wikipedia", "wikidata"):
        return ToolResult("Choose wikipedia or wikidata.", is_error=True)
    params = {"format": "json"}
    if database == "wikidata":
        endpoint = "https://www.wikidata.org/w/api.php"
        params.update(action="wbsearchentities", search=query, language="en", limit=count)
    else:
        endpoint = "https://en.wikipedia.org/w/api.php"
        params.update(action="query", list="search", srsearch=query, srlimit=count)
    try:
        async with httpx.AsyncClient(timeout=20, headers={"User-Agent": UA}) as client:
            response = await client.get(endpoint, params=params)
            response.raise_for_status()
            data = response.json()
        if "error" in data:
            return ToolResult(f"Reference search failed: {data['error'].get('info', 'API error')}", is_error=True)
        rows = data.get("search", []) if database == "wikidata" else data.get("query", {}).get("search", [])
        results = []
        for row in rows:
            if database == "wikidata":
                title = row.get("label", row["id"])
                url = "https://www.wikidata.org/wiki/" + row["id"]
                description = row.get("description", "")
            else:
                title = row["title"]
                url = "https://en.wikipedia.org/?curid=" + str(row["pageid"])
                description = html.unescape(re.sub("<[^>]+>", "", row.get("snippet", "")))
            results.append(f"{title}\n{url}\n{description}")
        return ToolResult("\n\n".join(results) or "No matching public references found.")
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        return ToolResult(f"Public reference search failed: {exc}", is_error=True)
