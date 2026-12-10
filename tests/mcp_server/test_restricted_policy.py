"""The `http` transport's restricted crawl policy, exercised through the tools."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from horus.adapters.base import SiteAdapter
from horus.config import Settings
from horus.core.storage import HorusStorage
from horus.mcp.policy import HTTP_POLICY
from horus.mcp.state import McpState, create_state
from horus.models import ScrapedItem
from tests.mcp_server.conftest import call, call_error


class _Engine(SiteAdapter):
    display_name = "Engine"
    login_url = ""
    requires_login = False
    has_http_mode = True

    def get_urls(self, **kwargs: Any) -> list[str]:
        return []

    def get_crawl_options(self) -> list[dict[str, Any]]:
        return [{"name": "--query", "help": "q", "required": False, "default": None}]

    async def fetch_items(self, **kwargs: Any) -> list[ScrapedItem]:
        return [
            ScrapedItem(
                id=f"{type(self).site_id}-0",
                site_id=type(self).site_id,
                url=kwargs.get("url") or "https://e.com/0",
                timestamp=datetime(2026, 1, 1, tzinfo=UTC),
            )
        ]


class _Ddg(_Engine):
    site_id = "ddg"


class _Web(_Engine):
    site_id = "web"

    def get_crawl_options(self) -> list[dict[str, Any]]:
        return [{"name": "--url", "help": "u", "required": False, "default": None}]


class _Threads(_Engine):
    site_id = "threads"
    requires_login = True


_TABLE: dict[str, type[SiteAdapter]] = {"ddg": _Ddg, "web": _Web, "threads": _Threads}


@pytest.fixture(autouse=True)
def fake_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_get_adapter(site: str) -> type[SiteAdapter]:
        if site not in _TABLE:
            raise ValueError(f"Unknown site: {site}")
        return _TABLE[site]

    monkeypatch.setattr("horus.core.crawl_plan.get_adapter", fake_get_adapter)
    monkeypatch.setattr("horus.mcp.tools_crawl.get_adapter", fake_get_adapter)
    monkeypatch.setattr("horus.mcp.tools_query.list_adapters", lambda: list(_TABLE.values()))


@pytest.fixture(autouse=True)
def public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve(host: str) -> list[str]:
        return ["127.0.0.1"] if host in ("localhost", "127.0.0.1") else ["93.184.215.14"]

    monkeypatch.setattr("horus.mcp.url_guard._resolve", resolve)


@pytest.fixture
async def state(settings: Settings, tmp_path: Path) -> AsyncIterator[McpState]:
    """Overrides conftest's `state`: same temp DB, restricted policy."""
    db = tmp_path / "t.db"
    st = create_state(settings, storage_factory=lambda: HorusStorage(db), policy=HTTP_POLICY)
    yield st
    await st.shutdown()


async def test_list_sites_only_shows_allowed_sites(client: Client) -> None:
    res = await call(client, "list_sites")
    assert {s["site_id"] for s in res["sites"]} == {"ddg", "web"}


async def test_crawl_rejects_site_outside_allowlist(client: Client) -> None:
    err = await call_error(client, "crawl", site="threads", url="https://www.threads.com/@x")
    assert "not available" in err and "ddg" in err


async def test_disallowed_site_is_named_before_missing_params(client: Client) -> None:
    # The restricted schema has no `user`, so a model asking for threads arrives
    # with no target at all; it must hear "not available", not "needs user".
    err = await call_error(client, "crawl", site="threads")
    assert "not available" in err and "user" not in err


async def test_crawl_default_search_still_works(client: Client) -> None:
    res = await call(client, "crawl", query="python")
    assert res["status"] == "done" and res["site"] == "ddg"


async def test_crawl_rejects_private_url(client: Client) -> None:
    err = await call_error(client, "crawl", site="web", url="http://localhost:3000/")
    assert "not a public address" in err


async def test_crawl_accepts_public_url(client: Client) -> None:
    res = await call(client, "crawl", site="web", url="https://example.com/")
    assert res["status"] == "done"


async def test_crawl_wait_seconds_capped_lower(client: Client) -> None:
    err = await call_error(client, "crawl", query="q", wait_seconds=200)
    assert f"between 0 and {int(HTTP_POLICY.max_wait_seconds)}" in err


async def test_crawl_schema_drops_social_only_params(client: Client) -> None:
    tools = {t.name: t for t in (await client.list_tools()).tools}
    props = set(tools["crawl"].input_schema["properties"])
    assert {"site", "url", "query", "limit", "wait_seconds"} <= props
    assert not props & {"user", "mode", "since", "with_comments"}
    assert "login" not in (tools["crawl"].description or "").lower()
