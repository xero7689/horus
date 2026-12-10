"""BaseScraper whose browser can only reach public addresses."""

from types import TracebackType
from typing import Any, Self

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from horus.core.scraper import BaseScraper
from horus.mcp.public_proxy import PublicOnlyProxy
from horus.models import ScrapedPage

_MAX_HOSTS = 3


class PublicOnlyScraper(BaseScraper):
    """Routes all browser traffic through a PublicOnlyProxy that it owns."""

    def __init__(self, *, proxy: PublicOnlyProxy | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._proxy = proxy or PublicOnlyProxy()

    def _launch_options(self) -> dict[str, Any]:
        return {
            # Chromium skips the proxy for loopback and link-local hosts unless told
            # not to; those are exactly the requests the proxy has to refuse. Playwright
            # adds this rule by default, but an environment variable can turn that off.
            "proxy": {"server": self._proxy.url, "bypass": "<-loopback>"},
            # WebRTC opens UDP sockets outside the proxy. The headless shell reads the
            # first switch, full Chromium (HORUS_HEADLESS=false) only the second.
            "args": [
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--webrtc-ip-handling-policy=disable_non_proxied_udp",
            ],
        }

    async def __aenter__(self) -> Self:
        await self._proxy.start()
        try:
            return await super().__aenter__()
        except BaseException:
            await self._proxy.stop()
            raise

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        try:
            await super().__aexit__(exc_type, exc_val, exc_tb)
        finally:
            await self._proxy.stop()

    def _check_loaded(self, page: Page) -> None:
        # A script redirect to a refused host replaces the page with Chromium's
        # error page, which must not be stored as the site's content.
        if page.url.startswith("chrome-error://"):
            raise ValueError(f"The page navigated to an address that failed to load.{self._hint()}")

    async def scrape_page(self, url: str, *args: Any, **kwargs: Any) -> ScrapedPage:
        try:
            return await super().scrape_page(url, *args, **kwargs)
        except PlaywrightError as e:
            if not self._proxy.blocked:
                raise
            raise ValueError(f"{e.message}{self._hint()}") from e

    def _hint(self) -> str:
        if not self._proxy.blocked:
            return ""
        # The page chooses these names and the message reaches the model: keep it short.
        hosts = sorted(self._proxy.blocked)
        more = f" and {len(hosts) - _MAX_HOSTS} more" if len(hosts) > _MAX_HOSTS else ""
        shown = ", ".join(hosts[:_MAX_HOSTS])
        return f" Blocked because not a public address: {shown}{more}."
