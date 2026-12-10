# Horus 🦅

Universal browser crawler CLI with pluggable site adapters. Powered by Playwright, stores results in SQLite with full-text search.

Built for sites that are hard to access via traditional APIs — handles login flows, JavaScript rendering, and anti-bot measures.

## Features

- **Pluggable adapters** — add any site in 3 steps
- **Login state management** — manual login once, reuse browser state forever
- **Two crawl modes**:
  - *Response interception* — captures API/GraphQL responses (e.g. Threads)
  - *Page mode* — fetches full rendered HTML → converts to Markdown (any public site)
- **Incremental crawls** — each profile URL resumes from where its last crawl started
- **Graceful Ctrl+C** — saves in-progress data before exiting
- **SQLite + FTS5** — full-text search with CJK (Chinese/Japanese/Korean) support
- **Export** — JSON, CSV, or Markdown

## Installation

Requires Python 3.13+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/xero7689/horus.git
cd horus
uv sync
uv run playwright install chromium
```

## Quick Start

### Threads (requires login)

```bash
# Login once — opens a browser window
horus login threads

# Crawl a user's posts (incremental)
horus crawl threads --user @username

# Crawl replies instead
horus crawl threads --user @username --mode replies

# Search stored content
horus search "keyword" --site threads

# Export
horus export --site threads --format json -o out.json
horus export --site threads --format csv -o out.csv
```

`--limit` applies per target (each profile or post URL), `0` = unlimited. It is a stop
threshold: scrolling stops once about N items are collected and the last batch is kept
whole. The default is 50, so scrolling crawls (Instagram, Threads, Twitter) stop around
50 items per profile instead of scrolling until `HORUS_MAX_PAGES`; pass `--limit 0` for a
full profile. Page mode (web, facebook) is not limited by it, and http mode (serper) passes
it to the API. The `serve` web form accepts 1-1000; the `POST /crawl` API also accepts 0
(unlimited).

### Generic Web Pages (no login required)

```bash
# Fetch a single page as Markdown
horus crawl web --url https://example.com

# Fetch and save .md files to a directory
horus crawl web --url https://news.ycombinator.com --output ./pages/

# Batch crawl from a URL list (one URL per line, # for comments)
horus crawl web --url-list urls.txt --output ./pages/

# View stored pages
horus pages --site web --limit 10

# Export all stored pages as .md files
horus export --site web --format markdown --output ./export/
```

### Other commands

```bash
horus list-sites          # List all available adapters
horus show --site threads # Display stored items
horus stats               # Crawl statistics
horus mcp                 # MCP server for agents: stdio, or --transport http (see below)
```

## MCP server

`horus mcp` runs a stdio [MCP](https://modelcontextprotocol.io) server so coding agents
(Claude Code, Codex, Gemini CLI, OpenCode) can query and crawl Horus directly.

| Tool | Purpose |
|------|---------|
| `list_sites` | Crawlable sites, whether each needs login / has a saved login state, accepted params |
| `search` | Full-text search over stored posts (CJK supported; text previewed) |
| `show` | List stored posts, newest first, by site / author / since |
| `get_item` | Full text of one post; `include_thread` adds the whole conversation |
| `pages` | List stored web pages |
| `get_page` | Markdown of one stored page (cut at `max_chars`) |
| `stats` | Item counts and latest timestamps |
| `crawl` | Crawl a site into the DB; waits up to `wait_seconds` (default 45), then continues in the background |
| `crawl_status` | Status, counts, refs, log tail and error of a crawl job |
| `crawl_cancel` | Cancel a running crawl (stored items are kept) |

`crawl` takes one of `user` / `url` / `query` plus `limit` (default 10), which caps items
per profile or post (`0` = unlimited). Only one crawl per site runs at a time.

Prerequisites:

- `horus` on your `PATH`: `uv tool install --editable .`
- Sites that need login: run `horus login <site>` in a terminal first. The MCP server never
  opens a login browser.

### Client setup

Claude Code:

```bash
claude mcp add --scope user horus -- horus mcp
```

Codex (`~/.codex/config.toml`, or `codex mcp add horus -- horus mcp`):

```toml
[mcp_servers.horus]
command = "horus"
args = ["mcp"]
# tool_timeout_sec = 60  # default; crawl only waits 45s by default
```

Codex's default tool timeout is 60 seconds and `crawl` returns after 45 seconds by default,
so nothing needs changing. To let `crawl` wait longer, raise both `tool_timeout_sec` and the
`wait_seconds` argument.

Gemini CLI (`~/.gemini/settings.json` for user scope, `.gemini/settings.json` for project
scope; or `gemini mcp add --scope user horus horus mcp`):

```json
{
  "mcpServers": {
    "horus": {
      "command": "horus",
      "args": ["mcp"]
    }
  }
}
```

OpenCode (`opencode.json`):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "horus": {
      "type": "local",
      "command": ["horus", "mcp"],
      "enabled": true
    }
  }
}
```

Grok: not tested. Any MCP client that supports stdio servers can use `horus mcp` as the
command.

Known limitations:

- Background crawls live inside the server process; they stop when the agent closes it.
- Each agent starts its own server, so job ids are not shared between agents.

### HTTP transport (Open WebUI and other network-only clients)

Clients that cannot start a local process (Open WebUI in a container) connect over
streamable HTTP:

```bash
echo "HORUS_MCP_TOKEN=$(openssl rand -hex 32)" >> ~/.horus/.env
horus mcp --transport http            # http://127.0.0.1:47821/mcp
horus mcp --transport http --port N
```

- Binds `127.0.0.1` only; there is no host option. A container reaches it at
  `http://host.docker.internal:47821/mcp` (that Host header is allowed; others get 421).
- Every request needs `Authorization: Bearer <HORUS_MCP_TOKEN>` (401 otherwise); the server
  will not start without the token.
- `crawl` is limited: only `ddg`, `serper` and `web`, no `user` / `mode` / `since` /
  `with_comments` parameters, `wait_seconds` at most 120 (Open WebUI's read timeout is 300 s).
  `web` URLs must be http(s) and resolve to public addresses, and all browser traffic goes
  through a built-in proxy that only connects to public addresses, so neither the model nor a
  page (redirects, scripts, embedded resources) can reach this machine or the LAN. Not
  covered: a router that exposes its admin page on its public (WAN) address from inside.
- The policy only limits `crawl` and `list_sites`. The query tools (`search`, `show`,
  `get_item`, `pages`, `get_page`, `stats`) read the whole database — including Threads /
  Instagram content crawled under your login. That is deliberate: the point is to query
  previously stored data from Open WebUI.
- Crawled pages and posts can carry prompt injection: a malicious page can try to steer the
  model into querying that stored content and then sending it out through `crawl` parameters
  (e.g. a `query` or `url` pointing at an attacker-controlled address). The URL check cannot
  stop that, because the destination is a legitimate public address. Keep querying stored
  social data and crawling unfamiliar pages in separate conversations.
- This server keeps its own job list; a stdio server started by an agent does not see its jobs,
  and the one-crawl-per-site rule applies per process.

## Adding a New Site Adapter

1. Create `src/horus/adapters/mysite.py`:

```python
from horus.adapters.base import SiteAdapter
from horus.models import ScrapedItem

class MySiteAdapter(SiteAdapter):
    site_id = "mysite"
    display_name = "My Site"
    login_url = "https://mysite.com/login"
    requires_login = True

    def get_response_filter(self):
        return lambda url, body: "mysite.com/api" in url and "data" in body

    def parse_response(self, body):
        return [
            ScrapedItem(id=item["id"], site_id=self.site_id, ...)
            for item in body.get("data", [])
        ]

    def get_urls(self, **kwargs):
        user = kwargs.get("user") or raise ValueError("--user required")
        return [f"https://mysite.com/{user}"]
```

2. Register in `src/horus/adapters/__init__.py`:

```python
from horus.adapters.mysite import MySiteAdapter
register(MySiteAdapter)
```

3. Verify: `horus list-sites`

## Configuration

All settings are via environment variables (prefix: `HORUS_`):

| Variable | Default | Description |
|---|---|---|
| `HORUS_BASE_DIR` | `~/.horus` | Data root directory |
| `HORUS_DB_PATH` | `~/.horus/data.db` | SQLite database path |
| `HORUS_HEADLESS` | `true` | Run browser headless |
| `HORUS_SCROLL_DELAY_MIN` | `3.0` | Min scroll delay (seconds) |
| `HORUS_SCROLL_DELAY_MAX` | `8.0` | Max scroll delay (seconds) |
| `HORUS_REQUEST_JITTER` | `2.0` | Extra random delay per request |
| `HORUS_MAX_PAGES` | `50` | Max scroll pages per crawl |

## Development

```bash
uv run pytest tests/ -v       # Run all tests
uv run ruff check src/ tests/ # Lint
uv run mypy src/               # Type check
```

## Project Structure

```
src/horus/
├── cli.py          # CLI entry point (Click)
├── config.py       # Settings (pydantic-settings)
├── models.py       # ScrapedItem, ScrapedPage, CrawlResult
├── mcp/            # MCP server (server, http, state, policy, url_guard, tools_query, tools_crawl, formatting)
├── core/
│   ├── browser.py  # Playwright lifecycle + login state
│   ├── scraper.py  # Scroll + response intercept / page fetch
│   └── storage.py  # SQLite + FTS5
└── adapters/
    ├── base.py     # SiteAdapter ABC
    ├── threads.py  # Threads (Meta)
    └── web.py      # Generic web pages
```

## License

MIT
