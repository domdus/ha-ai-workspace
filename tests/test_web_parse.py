"""Web tools parse pages (up to 2 MB of HTML) in the executor, never in the event loop (1.6.7)."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

from custom_components.ai_workspace import web_tools
from custom_components.ai_workspace.web_tools import WebClient, page_text, search_rows

PAGE = (
    b"<!doctype html><html><head><title> Release  notes </title><style>p{}</style></head>"
    b"<body><p>Version 2</p><script>alert(1)</script><p>Fixed things</p></body></html>"
)
RESULTS = (
    b'<div class="result"><a class="result__a" href="https://example.org/a">First</a>'
    b'<a class="result__snippet">One</a></div>'
)


def test_page_text_and_search_rows_are_plain_functions() -> None:
    text, title = page_text(PAGE, "text/html; charset=utf-8")
    assert title == "Release notes"
    assert "Version 2" in text and "Fixed things" in text and "alert" not in text
    assert page_text(b"plain body ", "text/plain") == ("plain body", "")
    assert isinstance(search_rows(RESULTS), list)


class _Session:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _client(monkeypatch, hass, body: bytes, kind: str) -> WebClient:
    client = WebClient(hass)
    monkeypatch.setattr(client, "_session", lambda: _Session())

    async def get(http, url, data=None):
        return url, kind, body

    monkeypatch.setattr(client, "_get", get)
    return client


def test_fetch_parses_through_hass_executor(monkeypatch) -> None:
    jobs: list = []

    async def executor(func, *args):
        jobs.append(func)
        return await asyncio.get_running_loop().run_in_executor(None, func, *args)

    hass = SimpleNamespace(async_add_executor_job=executor)
    client = _client(monkeypatch, hass, PAGE, "text/html")
    found = asyncio.run(client.call_tool(web_tools.TOOL_FETCH, {"url": "https://example.org"}))
    assert found["title"] == "Release notes" and "Version 2" in found["text"]
    assert jobs == [page_text]
    asyncio.run(client.call_tool(web_tools.TOOL_SEARCH, {"query": "release"}))
    assert jobs == [page_text, search_rows]


def test_parsing_never_runs_on_the_loop_thread(monkeypatch) -> None:
    threads: list[str] = []
    real = web_tools.page_text

    def spy(body, kind):
        threads.append(threading.current_thread().name)
        return real(body, kind)

    monkeypatch.setattr(web_tools, "page_text", spy)
    client = _client(monkeypatch, None, PAGE, "text/html")

    async def run():
        loop_thread = threading.current_thread().name
        found = await client.call_tool(web_tools.TOOL_FETCH, {"url": "https://example.org"})
        return loop_thread, found

    loop_thread, found = asyncio.run(run())
    assert found["title"] == "Release notes"
    assert threads and threads[0] != loop_thread


def test_cloud_agent_gives_web_client_hass() -> None:
    from pathlib import Path

    source = (Path(web_tools.__file__).parent / "api_provider.py").read_text(encoding="utf-8")
    assert "WebClient(self.hass)" in source
