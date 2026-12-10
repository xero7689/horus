"""End-to-end over a real uvicorn socket: bearer auth, Host allowlist, handshake."""

import asyncio
import socket
from collections.abc import AsyncIterator

import httpx
import httpx2
import pytest
import uvicorn
from click.testing import CliRunner
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr

from horus.cli import main
from horus.config import Settings
from horus.mcp import http as http_mod
from horus.mcp.http import HTTP_HOST, MissingTokenError, build_http_app, run_http
from horus.mcp.policy import HTTP_POLICY
from horus.mcp.state import McpState

TOKEN = "s3cret-token"
LONG_TOKEN = "0123456789abcdef0123456789abcdef"  # gitleaks:allow (test fixture)

_INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "0"},
    },
}
_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind((HTTP_HOST, 0))
        return s.getsockname()[1]


@pytest.fixture
async def base_url(state: McpState) -> AsyncIterator[str]:
    port = _free_port()
    config = uvicorn.Config(
        build_http_app(state, token=TOKEN), host=HTTP_HOST, port=port, log_level="warning"
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    while not server.started:
        if task.done():
            task.result()
        await asyncio.sleep(0.01)
    yield f"http://{HTTP_HOST}:{port}"
    server.should_exit = True
    await task


async def _post_init(base_url: str, **headers: str) -> httpx.Response:
    async with httpx.AsyncClient() as c:
        return await c.post(f"{base_url}/mcp", json=_INIT, headers={**_HEADERS, **headers})


async def test_missing_token_is_401(base_url: str) -> None:
    assert (await _post_init(base_url)).status_code == 401


async def test_wrong_token_is_401(base_url: str) -> None:
    assert (await _post_init(base_url, Authorization="Bearer nope")).status_code == 401


async def test_non_bearer_scheme_is_401(base_url: str) -> None:
    assert (await _post_init(base_url, Authorization=f"Basic {TOKEN}")).status_code == 401


async def test_docker_host_header_is_allowed(base_url: str) -> None:
    port = base_url.rsplit(":", 1)[1]
    res = await _post_init(
        base_url, Authorization=f"Bearer {TOKEN}", Host=f"host.docker.internal:{port}"
    )
    assert res.status_code == 200


async def test_foreign_host_header_is_421(base_url: str) -> None:
    res = await _post_init(base_url, Authorization=f"Bearer {TOKEN}", Host="evil.example:80")
    assert res.status_code == 421


async def test_evil_origin_is_403_even_with_valid_token(base_url: str) -> None:
    # The token alone is not enough: a page from a foreign origin driving the
    # model must not reach the endpoint (DNS-rebinding protection).
    res = await _post_init(base_url, Authorization=f"Bearer {TOKEN}", Origin="http://evil.example")
    assert res.status_code == 403


async def test_sdk_client_handshake_over_http(base_url: str) -> None:
    headers = {"Authorization": f"Bearer {TOKEN}"}
    async with httpx2.AsyncClient(headers=headers) as http_client:
        async with streamable_http_client(f"{base_url}/mcp", http_client=http_client) as streams:
            read, write = streams
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                sites = await session.call_tool("list_sites", {})
    assert "crawl" in {t.name for t in tools.tools}
    assert not sites.is_error


def test_build_http_app_requires_token(state: McpState) -> None:
    with pytest.raises(MissingTokenError, match="HORUS_MCP_TOKEN"):
        build_http_app(state, token="")


async def test_run_http_wires_policy_loopback_host_and_stdin_guard(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # run_http is the real entry point. The wiring below is what a network-only
    # client actually depends on; build_http_app-level tests pass even when it is
    # broken, so assert it here with the real serve() intercepted (no port opened).
    captured: dict[str, object] = {}

    async def fake_serve(self: uvicorn.Server) -> None:
        captured["config"] = self.config

    monkeypatch.setattr(uvicorn.Server, "serve", fake_serve)

    def fake_disable_stdin() -> None:
        captured["stdin_disabled"] = True

    monkeypatch.setattr(http_mod, "disable_stdin", fake_disable_stdin)

    real_create_state = http_mod.create_state

    def spy_create_state(settings: Settings, **kwargs: object) -> McpState:
        captured["policy"] = kwargs.get("policy")
        return real_create_state(settings, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(http_mod, "create_state", spy_create_state)

    settings = Settings(base_dir=tmp_path, mcp_token=SecretStr(LONG_TOKEN))
    await run_http(settings, port=47999)

    assert captured["config"].host == "127.0.0.1"
    assert captured["policy"] is HTTP_POLICY
    assert captured.get("stdin_disabled") is True


def test_cli_http_without_token_fails_fast(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HORUS_BASE_DIR", str(tmp_path))
    monkeypatch.delenv("HORUS_MCP_TOKEN", raising=False)
    monkeypatch.chdir(tmp_path)  # no repo-local .env
    result = CliRunner().invoke(main, ["mcp", "--transport", "http"])
    assert result.exit_code == 1
    assert "HORUS_MCP_TOKEN" in result.output


def test_cli_port_rejected_for_stdio() -> None:
    result = CliRunner().invoke(main, ["mcp", "--port", "47821"])
    assert result.exit_code == 2
    assert "--transport http" in result.output


async def test_non_http_scopes_are_refused(state: McpState) -> None:
    # Only lifespan may bypass the token check; a future websocket route must not.
    app = build_http_app(state, token=TOKEN)
    sent: list[dict] = []

    async def receive() -> dict:
        return {"type": "websocket.connect"}

    async def send(message: dict) -> None:
        sent.append(message)

    await app({"type": "websocket", "path": "/mcp", "headers": []}, receive, send)
    assert sent and sent[0]["type"] == "websocket.close"


def test_cli_http_rejects_short_token(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HORUS_BASE_DIR", str(tmp_path))
    monkeypatch.setenv("HORUS_MCP_TOKEN", "short")
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(main, ["mcp", "--transport", "http"])
    assert result.exit_code == 1
    assert "at least 32" in result.output
