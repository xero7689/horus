"""`horus mcp --transport http`: streamable HTTP for clients that cannot spawn
a process (Open WebUI in a container reaching the host via host.docker.internal).

Always binds 127.0.0.1 and always requires a bearer token; the crawl tool runs
under HTTP_POLICY (see policy.py).
"""

import hmac

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from horus.adapters._io import disable_stdin
from horus.config import Settings
from horus.mcp.policy import HTTP_POLICY
from horus.mcp.server import build_server
from horus.mcp.state import McpState, create_state

HTTP_HOST = "127.0.0.1"
DEFAULT_PORT = 47821

# Binding 127.0.0.1 makes the SDK enable its DNS-rebinding check with only
# loopback names allowed; containers send Host: host.docker.internal:<port>.
_TRANSPORT_SECURITY = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", "host.docker.internal:*"],
    allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"],
)


# Error text, not a credential; bandit matches on the variable name.
_NO_TOKEN = "HORUS_MCP_TOKEN is not set; the http transport refuses to run without it."  # nosec B105
MIN_TOKEN_LENGTH = 32


class MissingTokenError(ValueError):
    """HORUS_MCP_TOKEN is unset, empty or too short."""


class BearerAuth:
    """Reject every HTTP request without `Authorization: Bearer <token>` (401)."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self._app = app
        self._expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            # Deny by default: no websocket route exists today, but one added later
            # must not skip the token check.
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] == "http":
            got = next((v for k, v in scope["headers"] if k == b"authorization"), b"")
            if not hmac.compare_digest(got, self._expected):
                response = PlainTextResponse(
                    "Unauthorized", status_code=401, headers={"WWW-Authenticate": "Bearer"}
                )
                await response(scope, receive, send)
                return
        await self._app(scope, receive, send)


def build_http_app(state: McpState, *, token: str) -> ASGIApp:
    """The MCP endpoint (`/mcp`) behind bearer auth and the Host allowlist.

    Raises:
        MissingTokenError: `token` is empty.
    """
    if not token:
        raise MissingTokenError(_NO_TOKEN)
    app = build_server(state).streamable_http_app(
        # Open WebUI opens a fresh session per chat request; job state lives in
        # McpState, so per-session server state buys nothing.
        stateless_http=True,
        transport_security=_TRANSPORT_SECURITY,
        host=HTTP_HOST,
    )
    return BearerAuth(app, token)


async def run_http(settings: Settings, *, port: int) -> None:
    """Serve on 127.0.0.1:<port>/mcp until stopped, then cancel running crawls.

    Raises:
        MissingTokenError: HORUS_MCP_TOKEN is not set or shorter than MIN_TOKEN_LENGTH.
    """
    token = settings.mcp_token.get_secret_value() if settings.mcp_token else ""
    if not token:  # checked before opening the DB, not only in build_http_app
        raise MissingTokenError(_NO_TOKEN)
    if len(token) < MIN_TOKEN_LENGTH:
        # Every container on this machine can reach the port; the token is the only gate.
        raise MissingTokenError(
            f"HORUS_MCP_TOKEN must be at least {MIN_TOKEN_LENGTH} characters "
            "(e.g. `openssl rand -hex 32`)."
        )
    disable_stdin()  # adapters fall back to stdin URL lists; a daemon has none
    settings.ensure_dirs()
    state = create_state(settings, policy=HTTP_POLICY)
    try:
        server = uvicorn.Server(
            uvicorn.Config(build_http_app(state, token=token), host=HTTP_HOST, port=port)
        )
        await server.serve()
    finally:
        await state.shutdown()
