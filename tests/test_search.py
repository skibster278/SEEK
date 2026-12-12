"""Web-search fallbacks: DuckDuckGo -> DuckDuckGo Lite -> Bing, and their HTML parsers."""
import base64

import pytest

from seek.tools import web
from seek.tools.base import ToolContext


def test_parse_bing_decodes_redirect_and_snippet():
    real = "https://www.example.com/emilia-berry-pmu"
    u = "a1" + base64.urlsafe_b64encode(real.encode()).decode().rstrip("=")
    page = (f'<li class="b_algo"><h2><a href="https://www.bing.com/ck/a?!&amp;&amp;p=x&amp;u={u}&amp;ntb=1">'
            'Emilia <strong>Berry</strong> PMU</a></h2><div class="b_caption"><p>Permanent makeup</p></div></li>')
    assert web.parse_bing(page, 5) == [{"title": "Emilia Berry PMU", "url": real, "snippet": "Permanent makeup"}]


def test_parse_ddg_lite_unwraps_uddg_links():
    page = ("""<a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa&amp;rut=1" class='result-link'>A</a>"""
            """</td></tr><tr><td class='result-snippet'>Some <b>text</b></td></tr>""")
    assert web.parse_ddg_lite(page, 5) == [{"title": "A", "url": "https://example.com/a", "snippet": "Some text"}]


async def test_search_falls_back_when_primary_engines_fail(monkeypatch):
    async def boom(q, n): raise RuntimeError("blocked")
    async def empty(q, n): return []
    async def good(q, n): return [{"title": "T", "url": "https://x.test", "snippet": "S"}]
    monkeypatch.setattr(web, "_ddg", boom)
    monkeypatch.setattr(web, "_ddg_lite", empty)
    monkeypatch.setattr(web, "_bing", good)
    res = await web.search_web.fn(ToolContext.__new__(ToolContext), "emilia berry") if hasattr(web.search_web, "fn") \
        else await web.search_web(ToolContext.__new__(ToolContext), "emilia berry")
    text = res.as_blocks()[0]["text"] if hasattr(res, "as_blocks") else str(res)
    assert "https://x.test" in text


async def test_search_reports_all_engines_when_nothing_found(monkeypatch):
    async def empty(q, n): return []
    for name in ("_ddg", "_ddg_lite", "_bing"):
        monkeypatch.setattr(web, name, empty)
    fn = getattr(web.search_web, "fn", web.search_web)
    res = await fn(ToolContext.__new__(ToolContext), "zzzz")
    text = res.as_blocks()[0]["text"]
    assert "No results from any search engine" in text and "bing" in text
