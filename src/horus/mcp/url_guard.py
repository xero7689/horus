"""Refuse crawl URLs that would point the browser at this machine or the LAN.

Two layers, because the browser and the system resolver disagree about host
literals:

- Hosts that look numeric (octal / hex / packed forms such as ``0177.0.0.1``
  or ``2130706433``) and non-ASCII hosts are refused *before* resolution.
  Chromium reads ``0177.0.0.1`` as 127.0.0.1, while the system resolver
  returns the public 177.0.0.1 — checking only resolved addresses lets the
  browser through to an internal host.
- Everything else is checked on the addresses it resolves to, so names that
  resolve to 127.0.0.1 are caught too.

Known gap: only the first URL is checked. A public page that redirects (or a
name re-resolved by the browser to a different address) can still reach an
internal host; closing that needs request interception inside the browser.
"""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

Resolver = Callable[[str], Awaitable[list[str]]]


async def _resolve(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


# is_global counts NAT64 as public, but on a NAT64 network 64:ff9b::7f00:1 reaches
# 127.0.0.1; judge the embedded IPv4 address instead.
_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")


def _is_public(addr: str) -> bool:
    ip = ipaddress.ip_address(addr.split("%", 1)[0])  # drop an IPv6 zone id
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip in _NAT64:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip.is_global


async def ensure_public_url(url: str, resolve: Resolver | None = None) -> None:
    """Raise ValueError unless `url` is http(s) and every address of its host is public.

    Args:
        url: The URL the crawl would open.
        resolve: Host → addresses; defaults to the system resolver.

    Raises:
        ValueError: Wrong scheme, no host, non-ASCII host, numeric-looking host
            that is not a strict dotted-quad IPv4, unresolvable host, or any
            resolved address is loopback / private / link-local / CGNAT / reserved.
    """
    # Python's urlsplit and the browser's WHATWG parser disagree on these: for
    # "http://127.0.0.1\@evil.com/" urlsplit sees host evil.com, Chromium reads
    # "\" as "/" and connects to 127.0.0.1. Refuse anything where they could differ.
    if "\\" in url or any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F for c in url):
        raise ValueError(f"URL contains a backslash, whitespace or control character: {url!r}")
    parts = urlsplit(url)
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"URLs with user info (user@host) cannot be crawled here: {url!r}")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"Only http(s) URLs with a host can be crawled here: {url!r}")
    host = parts.hostname
    # The same parser disagreement applies to host literals: Chromium's WHATWG
    # IPv4 parser reads "0177.0.0.1" as 127.0.0.1 and "2130706433" as the same,
    # while the system resolver answers 177.0.0.1 (public) — a check on resolved
    # addresses alone lets the browser through to an internal host. Refuse the
    # forms a browser could read differently before resolving anything.
    if not host.isascii():
        raise ValueError(
            f"Host {host!r} contains non-ASCII characters; convert it to punycode (xn--...) first."
        )
    if ":" not in host:  # IPv6 literals are checked through the normal flow
        bare = host[:-1] if host.endswith(".") else host  # strip one trailing dot
        last = bare.rsplit(".", 1)[-1]
        if last.isdigit() or last[:2].lower() == "0x":
            # A numeric-looking last segment means a packed / octal / hex literal;
            # only a strict dotted-quad may pass (ipaddress rejects leading zeros
            # and needs exactly four octets).
            try:
                ipaddress.IPv4Address(bare)
            except ValueError as e:
                raise ValueError(
                    f"Host {host!r} looks numeric but is not a plain dotted-quad IPv4 address: {e}"
                ) from e
    try:
        addrs = await (resolve or _resolve)(host)
    except OSError as e:
        raise ValueError(f"Could not resolve {host!r}: {e}") from e
    if not addrs:
        raise ValueError(f"Could not resolve {host!r}: no addresses")
    blocked = sorted({a for a in addrs if not _is_public(a)})
    if blocked:
        raise ValueError(
            f"{host!r} resolves to {', '.join(blocked)}, which is not a public address."
        )
