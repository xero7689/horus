"""Loopback forward proxy that only connects to public addresses.

Checking URLs before navigation cannot stop a public page from redirecting the
browser to an internal host, and Playwright's `route` never sees the redirected
request. Sending all browser traffic through this proxy puts the check where the
connection is made: the host is resolved once, verified, and the verified address is
the one connected to, so DNS rebinding has no second lookup to win.
"""

import asyncio
import contextlib
import ipaddress
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from horus.mcp.url_guard import NonPublicHostError, Resolver, resolve_public

type Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]
Connector = Callable[[str, int], Awaitable[Streams]]

_MAX_HEAD = 64 * 1024
_CHUNK = 64 * 1024
_CONNECT_TIMEOUT = 10.0
# Hop-by-hop: dropped so `Connection: close` below is the only instruction sent.
_HOP_HEADERS = (b"connection:", b"proxy-connection:", b"proxy-authorization:", b"keep-alive:")


def on_own_network(local: str, peer: str) -> bool:
    """True if `peer` is this machine or, for IPv6, in the same /64.

    IPv6 hosts on a LAN have globally routable addresses, so "is public" alone would
    let a page reach this machine's and its neighbours' services.
    """
    a = ipaddress.ip_address(local.split("%", 1)[0])
    b = ipaddress.ip_address(peer.split("%", 1)[0])
    if a == b:
        return True
    if not (isinstance(a, ipaddress.IPv6Address) and isinstance(b, ipaddress.IPv6Address)):
        return False
    return int(a) >> 64 == int(b) >> 64


async def _open(addr: str, port: int) -> Streams:
    reader, writer = await asyncio.open_connection(addr, port)
    local, peer = writer.get_extra_info("sockname")[0], writer.get_extra_info("peername")[0]
    if on_own_network(local, peer):
        writer.transport.abort()
        raise NonPublicHostError(f"{addr} is on this machine's own network")
    return reader, writer


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(OSError):
        while data := await reader.read(_CHUNK):
            writer.write(data)
            await writer.drain()


class PublicOnlyProxy:
    """HTTP proxy (CONNECT and absolute-form requests) on 127.0.0.1, random port."""

    def __init__(self, *, resolve: Resolver | None = None, connect: Connector = _open) -> None:
        self._resolve = resolve
        self._connect = connect
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self.blocked: set[str] = set()
        """Hosts refused so far because they are not public."""

    @property
    def url(self) -> str:
        assert self._server is not None, "proxy not started"
        return f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0, limit=_MAX_HEAD)

    async def stop(self) -> None:
        if self._server is None:
            return
        self._server.close()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(self._handle(reader, writer))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # Refusals and failures alike close the connection without a response: the
        # browser reports a load error instead of rendering a proxy-made page as site
        # content, and a page cannot tell an internal hostname from a missing one.
        try:
            await self._serve(reader, writer)
        except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        request_line, *headers = head[:-4].split(b"\r\n")
        method, target, version = request_line.split(b" ")
        tunnel = method == b"CONNECT"
        parts = urlsplit(("//" if tunnel else "") + target.decode("ascii"))
        if not parts.hostname or (not tunnel and parts.scheme != "http"):
            raise ValueError(f"Unsupported proxy request: {target!r}")

        try:
            addrs = await resolve_public(parts.hostname, self._resolve)
            port = parts.port or (443 if tunnel else 80)
            up_reader, up_writer = await self._connect_any(addrs, port)
        except NonPublicHostError:
            self.blocked.add(parts.hostname)
            raise
        try:
            if tunnel:
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                # One request per connection: a reused one could carry the next
                # request, for a different host, to this upstream.
                path = b"/" + target.split(b"://", 1)[1].partition(b"/")[2]
                kept = [h for h in headers if not h.lower().startswith(_HOP_HEADERS)]
                lines = [b" ".join((method, path, version)), *kept, b"Connection: close"]
                up_writer.write(b"\r\n".join(lines) + b"\r\n\r\n")
            await self._relay((reader, writer), (up_reader, up_writer))
        finally:
            # Not close(): it waits for unsent data, so a server that never reads
            # would keep the socket open long after the crawl.
            up_writer.transport.abort()

    async def _connect_any(self, addrs: list[str], port: int) -> Streams:
        error: OSError = OSError("no addresses")
        for addr in dict.fromkeys(addrs):
            try:
                return await asyncio.wait_for(self._connect(addr, port), _CONNECT_TIMEOUT)
            except OSError as e:  # includes TimeoutError
                error = e
        raise error

    @staticmethod
    async def _relay(client: Streams, upstream: Streams) -> None:
        """Copy both ways until either side closes; browsers do not half-close."""
        tasks = [
            asyncio.create_task(_pipe(client[0], upstream[1])),
            asyncio.create_task(_pipe(upstream[0], client[1])),
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
