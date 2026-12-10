import pytest

from horus.mcp import url_guard
from horus.mcp.url_guard import ensure_public_url


def _resolver(*addrs: str):
    async def resolve(host: str) -> list[str]:
        return list(addrs)

    return resolve


async def _failing_resolver(host: str) -> list[str]:
    raise OSError("nodename nor servname provided")


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/x",
        "javascript:alert(1)",
        "about:blank",
        "example.com",
    ],
)
async def test_rejects_non_http_schemes(url: str) -> None:
    with pytest.raises(ValueError, match="http"):
        await ensure_public_url(url, resolve=_resolver("93.184.215.14"))


@pytest.mark.parametrize(
    "addr",
    [
        "127.0.0.1",
        "10.0.0.5",
        "192.168.1.1",
        "172.16.0.5",
        "169.254.169.254",
        "100.64.0.1",  # CGNAT: tailnet addresses live here
        "0.0.0.0",
        "::1",
        "fe80::1",
        "fd00::1",
        "::ffff:127.0.0.1",
        "64:ff9b::7f00:1",  # NAT64 prefix embedding 127.0.0.1
        "64:ff9b::a9fe:a9fe",  # NAT64 prefix embedding 169.254.169.254
    ],
)
async def test_rejects_non_public_addresses(addr: str) -> None:
    with pytest.raises(ValueError, match="not a public address"):
        await ensure_public_url("http://some.host/", resolve=_resolver(addr))


async def test_rejects_when_any_resolved_address_is_private() -> None:
    with pytest.raises(ValueError, match="not a public address"):
        await ensure_public_url(
            "https://mixed.host/", resolve=_resolver("93.184.215.14", "127.0.0.1")
        )


async def test_rejects_unresolvable_host() -> None:
    with pytest.raises(ValueError, match="resolve"):
        await ensure_public_url("https://nope.invalid/", resolve=_failing_resolver)


async def test_accepts_public_address() -> None:
    await ensure_public_url("https://example.com/a?b=1", resolve=_resolver("93.184.215.14"))


async def test_literal_ip_is_checked_through_the_resolver() -> None:
    # Decimal / hex IP forms ("http://2130706433/") resolve to 127.0.0.1, so the
    # check has to run on resolved addresses, not on the literal host string.
    seen: list[str] = []

    async def resolve(host: str) -> list[str]:
        seen.append(host)
        return ["127.0.0.1"]

    with pytest.raises(ValueError, match="not a public address"):
        await ensure_public_url("http://2130706433/", resolve=resolve)
    assert seen == ["2130706433"]


async def test_default_resolver_resolves_localhost() -> None:
    # The real resolver (no network needed for localhost) must feed the check.
    addrs = await url_guard._resolve("localhost")
    assert addrs
    with pytest.raises(ValueError, match="not a public address"):
        await ensure_public_url("http://localhost:3000/")


@pytest.mark.parametrize(
    "url",
    [
        # urlsplit reads the host as evil.com; Chromium treats "\" as "/" and
        # connects to 127.0.0.1 (WHATWG URL parsing).
        "http://127.0.0.1\\@evil.com/",
        "http://localhost:8080\\@evil.com/x",
        "http://user:pw@example.com/",
        "http://example.com@127.0.0.1/",
        "http://exa mple.com/",
        "http://example.com/\t",
        "http://127.0.0.1\n.example.com/",
    ],
)
async def test_rejects_urls_browsers_may_parse_differently(url: str) -> None:
    with pytest.raises(ValueError):
        await ensure_public_url(url, resolve=_resolver("93.184.215.14"))
