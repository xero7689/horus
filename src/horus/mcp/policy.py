"""What the MCP crawl tool may do, per transport.

stdio serves a trusted local agent (Claude Code), so it gets everything. The
http transport serves Open WebUI, where a small local model drives the tools and
crawled pages can steer it: it only gets login-free sites, a URL guard against
reaching internal services, and a wait cap below Open WebUI's 300 s read timeout.

The policy only bounds `crawl` and `list_sites`. The query tools always see
the whole database, including content crawled under a login — deliberate, so
Open WebUI can query previously stored data. A crawled page can also carry a
prompt injection that tricks the model into reading that content and sending
it out through `crawl` parameters; the URL guard cannot stop a legitimate
public destination.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class CrawlPolicy:
    allowed_sites: frozenset[str] | None
    """Sites `list_sites` shows and `crawl` accepts; None = every registered site."""
    max_wait_seconds: float
    guard_urls: bool
    """Reject `url` values that are not http(s) or resolve to a non-public address, and
    crawl with PublicOnlyScraper so redirects and subresources cannot reach one either."""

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
