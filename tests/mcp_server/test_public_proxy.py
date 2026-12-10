"""PublicOnlyProxy over real sockets, and PublicOnlyScraper with a real Chromium.

"Public" names resolve to a public address that the injected connector maps to a local
server, so nothing leaves the machine while the address check stays the real one.
"""

import asyncio
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError

from horus.config import Settings
from horus.core.jobs import JobManager
from horus.core.scraper import BaseScraper
from horus.mcp import state as state_mod
from horus.mcp.guarded_scraper import PublicOnlyScraper
from horus.mcp.policy import HTTP_POLICY, UNRESTRICTED
from horus.mcp.public_proxy import PublicOnlyProxy, Streams, on_own_network

PUBLIC = "93.184.215.14"


@dataclass
class Server:
    """Records request heads and answers from `routes` (path → raw response)."""

    port: int = 0
    heads: list[bytes] = field(default_factory=list)
    routes: dict[str, bytes] = field(default_factory=dict)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except asyncio.IncompleteReadError:
            writer.close()
            return
        self.heads.append(head)
        path = head.split(b" ")[1].decode()
        writer.write(self.routes.get(path, _html("default")))
        await writer.drain()
        writer.close()


def _html(body: str) -> bytes:
    return (
        "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n"
        f"<html><title>t</title><body>{body}</body></html>"
    ).encode()


def _redirect(location: str) -> bytes:
    return (
        f"HTTP/1.1 302 Found\r\nLocation: {location}\r\nContent-Length: 0\r\n"
        "Connection: close\r\n\r\n"
    ).encode()


@pytest.fixture
async def start_server() -> AsyncIterator[Callable[[], Awaitable[Server]]]:
    running: list[asyncio.Server] = []

    async def start() -> Server:
        server = Server()
        srv = await asyncio.start_server(server.handle, "127.0.0.1", 0)
        server.port = srv.sockets[0].getsockname()[1]
        running.append(srv)
        return server

    yield start
    for srv in running:
        srv.close()


@pytest.fixture
async def public(start_server: Callable[[], Awaitable[Server]]) -> Server:
    """Reached through any *.test name."""
    return await start_server()


@pytest.fixture
async def internal(start_server: Callable[[], Awaitable[Server]]) -> Server:
    """Listens on loopback; no request may ever arrive here."""
    server = await start_server()
    server.routes["/"] = _html("INTERNAL-SECRET")
    return server


def make_proxy(public: Server, dialed: list[str] | None = None) -> PublicOnlyProxy:
    async def resolve(host: str) -> list[str]:
        if host.endswith(".test"):
            return [PUBLIC]
        if host == "dead.example":
            raise OSError("no such host")
        return ["127.0.0.1"] if host in ("127.0.0.1", "lan.example") else [host]

    async def connect(addr: str, port: int) -> Streams:
        if dialed is not None:
            dialed.append(addr)
        # Anything the guard let through other than PUBLIC is dialed for real, so a
        # broken guard reaches `internal` and fails the test.
        return await asyncio.open_connection(
            "127.0.0.1" if addr == PUBLIC else addr, public.port if addr == PUBLIC else port
        )

    return PublicOnlyProxy(resolve=resolve, connect=connect)


async def _send(proxy: PublicOnlyProxy, raw: bytes) -> bytes:
    port = int(proxy.url.rsplit(":", 1)[1])
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(raw)
    await writer.drain()
    data = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    return data


@pytest.fixture
async def proxy(public: Server) -> AsyncIterator[PublicOnlyProxy]:
    p = make_proxy(public)
    await p.start()
    yield p
    await p.stop()


async def test_forwards_http_in_origin_form_with_one_request_per_connection(
    proxy: PublicOnlyProxy, public: Server
) -> None:
    res = await _send(
        proxy,
        b"GET http://a.test//x?u=http://b/c HTTP/1.1\r\nHost: a.test\r\n"
        b"Proxy-Connection: keep-alive\r\nConnection: keep-alive\r\nCookie: k=v\r\n\r\n",
    )
    assert b"default" in res
    assert public.heads == [
        b"GET //x?u=http://b/c HTTP/1.1\r\nHost: a.test\r\nCookie: k=v\r\nConnection: close\r\n\r\n"
    ]


async def test_connect_tunnels_bytes(proxy: PublicOnlyProxy, public: Server) -> None:
    port = int(proxy.url.rsplit(":", 1)[1])
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(b"CONNECT a.test:443 HTTP/1.1\r\nHost: a.test:443\r\n\r\n")
    assert b" 200 " in await reader.readuntil(b"\r\n\r\n")
    writer.write(b"GET /raw HTTP/1.1\r\n\r\n")
    assert b"default" in await asyncio.wait_for(reader.read(), 5)
    writer.close()
    assert public.heads == [b"GET /raw HTTP/1.1\r\n\r\n"]


@pytest.mark.parametrize("host", ["127.0.0.1", "lan.example", "10.0.0.1", "[::1]", "0177.0.0.1"])
async def test_refuses_non_public_hosts(
    proxy: PublicOnlyProxy, internal: Server, host: str
) -> None:
    target = f"{host}:{internal.port}".encode()
    # No response at all, same as an unresolvable name: a page must not be able to
    # tell which internal hostnames exist.
    assert await _send(proxy, b"GET http://" + target + b"/ HTTP/1.1\r\n\r\n") == b""
    assert await _send(proxy, b"CONNECT " + target + b" HTTP/1.1\r\n\r\n") == b""
    assert internal.heads == []
    assert proxy.blocked == {host.strip("[]")}


async def test_connects_to_the_verified_address_not_the_name(public: Server) -> None:
    # A second lookup of the name is what DNS rebinding exploits.
    dialed: list[str] = []
    p = make_proxy(public, dialed)
    await p.start()
    await _send(p, b"GET http://a.test/ HTTP/1.1\r\nHost: a.test\r\n\r\n")
    await p.stop()
    assert dialed == [PUBLIC]


@pytest.mark.parametrize(
    "raw",
    [
        b"GET http://dead.example/ HTTP/1.1\r\n\r\n",
        b"GET /origin-form HTTP/1.1\r\n\r\n",
        b"GET ftp://a.test/ HTTP/1.1\r\n\r\n",
        b"garbage\r\n\r\n",
        b"CONNECT a.test:99999 HTTP/1.1\r\n\r\n",
    ],
)
async def test_failures_close_without_a_response(proxy: PublicOnlyProxy, raw: bytes) -> None:
    # Any response body would be rendered and stored as the site's content.
    assert await _send(proxy, raw) == b""


@pytest.mark.parametrize(
    ("local", "peer", "own"),
    [
        ("2001:db8:1:2::5", "2001:db8:1:2::5", True),  # this machine
        ("2001:db8:1:2::5", "2001:db8:1:2:ffff::1", True),  # LAN neighbour
        ("2001:db8:1:2::5", "2001:db8:1:3::1", False),
        ("203.0.113.7", "203.0.113.7", True),
        ("192.168.1.5", "93.184.215.14", False),
    ],
)
def test_own_network(local: str, peer: str, own: bool) -> None:
    assert on_own_network(local, peer) is own


async def test_default_connector_refuses_this_machine(
    internal: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Stands in for a global IPv6 address of this machine, which passes the public check.
    monkeypatch.setattr("horus.mcp.url_guard._is_public", lambda _addr: True)
    p = PublicOnlyProxy()
    await p.start()
    raw = f"GET http://127.0.0.1:{internal.port}/ HTTP/1.1\r\n\r\n".encode()
    assert await _send(p, raw) == b""
    await p.stop()
    assert p.blocked == {"127.0.0.1"}
    assert internal.heads == []


async def test_upstream_that_never_reads_does_not_keep_its_socket() -> None:
    upstream: list[asyncio.StreamWriter] = []

    async def stall(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.transport.pause_reading()  # type: ignore[attr-defined]
        await asyncio.sleep(30)

    async def connect(_addr: str, _port: int) -> Streams:
        streams = await asyncio.open_connection("127.0.0.1", port)
        upstream.append(streams[1])
        return streams

    async def resolve(_host: str) -> list[str]:
        return [PUBLIC]

    srv = await asyncio.start_server(stall, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    p = PublicOnlyProxy(resolve=resolve, connect=connect)
    await p.start()
    _, writer = await asyncio.open_connection("127.0.0.1", int(p.url.rsplit(":", 1)[1]))
    writer.write(b"POST http://a.test/ HTTP/1.1\r\n\r\n" + b"x" * 20_000_000)
    await asyncio.sleep(0.5)
    writer.transport.abort()
    await p.stop()
    await asyncio.sleep(0.1)
    sock = upstream[0].get_extra_info("socket")
    srv.close()
    srv.close_clients()
    assert sock.fileno() == -1


async def test_stop_ends_open_connections(public: Server) -> None:
    p = make_proxy(public)
    await p.start()
    port = int(p.url.rsplit(":", 1)[1])
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    await asyncio.sleep(0.05)
    await asyncio.wait_for(p.stop(), 5)
    assert await asyncio.wait_for(reader.read(), 5) == b""
    writer.close()


# --- wiring


def test_scraper_follows_the_policy(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []

    class Spy(JobManager):
        def __init__(self, *args: object, **kwargs: object) -> None:
            seen.append(kwargs["scraper_cls"])

    monkeypatch.setattr(state_mod, "JobManager", Spy)
    for policy in (HTTP_POLICY, UNRESTRICTED):
        state_mod.create_state(settings, policy=policy).storage.close()
    assert seen == [PublicOnlyScraper, BaseScraper]


# --- real Chromium


@pytest.fixture
async def scraper(public: Server) -> AsyncIterator[PublicOnlyScraper]:
    async with PublicOnlyScraper(proxy=make_proxy(public)) as s:
        yield s


async def test_browser_loads_a_public_page(scraper: PublicOnlyScraper, public: Server) -> None:
    public.routes["/"] = _redirect("http://b.test/final")
    public.routes["/final"] = _html("PUBLIC-TEXT")
    assert "PUBLIC-TEXT" in (await scraper.scrape_page("http://a.test/")).markdown


async def test_browser_server_redirect_to_internal_fails(
    scraper: PublicOnlyScraper, public: Server, internal: Server
) -> None:
    public.routes["/"] = _redirect(f"http://127.0.0.1:{internal.port}/")
    with pytest.raises(ValueError, match="not a public address: 127.0.0.1"):
        await scraper.scrape_page("http://a.test/")
    assert internal.heads == []


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("script", ["location='{}'", "setTimeout(()=>location='{}',50)"])
async def test_browser_script_redirect_to_internal_fails_fast(
    scraper: PublicOnlyScraper, public: Server, internal: Server, scheme: str, script: str
) -> None:
    # Both before and after the page finished loading. Chromium's error page must not
    # be stored, and the crawl must not sit out the 60 s navigation timeout.
    code = script.format(f"{scheme}://127.0.0.1:{internal.port}/")
    public.routes["/"] = _html(f"ORIGINAL<script>{code}</script>")
    with pytest.raises(ValueError, match="not a public address: 127.0.0.1"):
        await asyncio.wait_for(scraper.scrape_page("http://a.test/"), 25)
    assert internal.heads == []


async def test_error_lists_only_a_few_blocked_hosts(
    scraper: PublicOnlyScraper, public: Server
) -> None:
    public.routes["/"] = _redirect("http://127.0.0.1/")
    scraper._proxy.blocked.update(f"h{i}.evil" for i in range(500))
    with pytest.raises(ValueError, match="and 498 more") as info:
        await scraper.scrape_page("http://a.test/")
    assert len(str(info.value)) < 500


async def test_browser_subresources_to_internal_never_arrive(
    scraper: PublicOnlyScraper, public: Server, internal: Server
) -> None:
    base = f"127.0.0.1:{internal.port}"
    public.routes["/"] = _html(
        f"<p>PAGE</p><img src='http://{base}/i'><iframe src='http://{base}/f'></iframe>"
        f"<script>fetch('http://{base}/x',{{mode:'no-cors'}}).catch(()=>0);"
        f"new WebSocket('ws://{base}/ws')</script>"
    )
    assert "PAGE" in (await scraper.scrape_page("http://a.test/")).markdown
    assert internal.heads == []


class _FullChromium(PublicOnlyScraper):
    """The binary HORUS_HEADLESS=false launches, still without a window."""

    def _launch_options(self) -> dict[str, Any]:
        return {**super()._launch_options(), "channel": "chromium"}


@pytest.mark.parametrize("cls", [PublicOnlyScraper, _FullChromium])
async def test_browser_webrtc_sends_no_udp(cls: type[PublicOnlyScraper], public: Server) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.bind(("127.0.0.1", 0))
        udp.setblocking(False)
        stun = f"stun:127.0.0.1:{udp.getsockname()[1]}"
        public.routes["/"] = _html(
            f"<script>const c=new RTCPeerConnection({{iceServers:[{{urls:'{stun}'}}]}});"
            "c.createDataChannel('x');c.createOffer().then(o=>c.setLocalDescription(o))</script>"
        )
        async with cls(proxy=make_proxy(public)) as scraper:
            await scraper.scrape_page("http://a.test/")
        with pytest.raises(BlockingIOError):
            udp.recv(2048)


async def test_unrelated_load_error_is_not_reported_as_blocked(scraper: PublicOnlyScraper) -> None:
    with pytest.raises(PlaywrightError):
        await scraper.scrape_page("http://dead.example/")
