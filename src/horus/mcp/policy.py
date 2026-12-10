"""What the MCP crawl tool may do, per transport.

stdio serves a trusted local agent (Claude Code), so it gets everything. The
http transport serves Open WebUI, where a small local model drives the tools and
crawled pages can steer it: it only gets login-free sites, a URL guard against
reaching internal services, and a wait cap below Open WebUI's 300 s read timeout.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class CrawlPolicy:
    allowed_sites: frozenset[str] | None
    """Sites `list_sites` shows and `crawl` accepts; None = every registered site."""
    max_wait_seconds: float
    guard_urls: bool
    """Reject `url` values that are not http(s) or resolve to a non-public address."""

    @property
    def restricted(self) -> bool:
        return self.allowed_sites is not None

    def allows(self, site: str) -> bool:
        return self.allowed_sites is None or site in self.allowed_sites


UNRESTRICTED = CrawlPolicy(allowed_sites=None, max_wait_seconds=600, guard_urls=False)

HTTP_POLICY = CrawlPolicy(
    allowed_sites=frozenset({"ddg", "serper", "web"}),
    max_wait_seconds=120,
    guard_urls=True,
)
