"""CLI default search-engine routing: a bare `horus crawl` with no site.

Decision #156 / task #958: omitting the site routes to the default engine —
serper when HORUS_SERPER_API_KEY is set, else ddg — and that bare-search path
defaults --limit to 10 (one credit), while an explicit site keeps the 50 default.
The query comes from `--query` or stdin.
"""

from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner, Result

from horus.cli import main


def _no_key_env(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("HORUS_DB_PATH", str(tmp_path / "t.db"))
    # Redirect base dir so ~/.horus/.env (a real key lookup path) is not picked up.
    monkeypatch.setenv("HORUS_BASE_DIR", str(tmp_path / "empty-home"))
    monkeypatch.delenv("HORUS_SERPER_API_KEY", raising=False)


def _invoke_ddg(args: list[str], stdin: str | None = None) -> tuple[Result, AsyncMock]:
    """Run the CLI with ddg's network call mocked, from a cwd with no .env."""
    runner = CliRunner()
    with patch(
        "horus.adapters.ddg.DuckDuckGoAdapter.fetch_items",
        new=AsyncMock(return_value=[]),
    ) as m:
        with runner.isolated_filesystem():
            result = runner.invoke(main, args, input=stdin)
    return result, m


def test_bare_search_with_key_uses_serper_at_limit_10(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("HORUS_DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("HORUS_SERPER_API_KEY", "k")
    runner = CliRunner()
    with patch(
        "horus.adapters.serper.SerperAdapter.fetch_items",
        new=AsyncMock(return_value=[]),
    ) as m:
        result = runner.invoke(main, ["crawl"], input="python\n")
    assert result.exit_code == 0, result.output
    assert m.called
    assert m.call_args.kwargs.get("limit") == 10


def test_bare_search_without_key_falls_back_to_ddg_at_limit_10(monkeypatch, tmp_path) -> None:
    _no_key_env(monkeypatch, tmp_path)
    result, m = _invoke_ddg(["crawl"], stdin="python\n")
    assert result.exit_code == 0, result.output
    assert m.called
    assert m.call_args.kwargs.get("limit") == 10


def test_explicit_site_keeps_limit_50_default(monkeypatch, tmp_path) -> None:
    """Naming the engine explicitly keeps the 50 default (only a bare search is 10)."""
    monkeypatch.setenv("HORUS_DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("HORUS_SERPER_API_KEY", "k")
    runner = CliRunner()
    with patch(
        "horus.adapters.serper.SerperAdapter.fetch_items",
        new=AsyncMock(return_value=[]),
    ) as m:
        result = runner.invoke(main, ["crawl", "serper", "--query", "x"])
    assert result.exit_code == 0, result.output
    assert m.call_args.kwargs.get("limit") == 50


@pytest.mark.parametrize(
    ("args", "limit"),
    [(["--query", "python"], 10), (["--query=python", "-n", "3"], 3)],
    ids=["flag", "equals-form"],
)
def test_bare_search_accepts_query_flag(monkeypatch, tmp_path, args, limit) -> None:
    """`horus crawl --query X` is a bare search, not a site named '--query'."""
    _no_key_env(monkeypatch, tmp_path)
    result, m = _invoke_ddg(["crawl", *args])
    assert result.exit_code == 0, result.output
    assert m.call_args.kwargs.get("query") == "python"
    assert m.call_args.kwargs.get("limit") == limit
    # The ddg fallback names the missing key, so a cwd without .env is diagnosable.
    assert "HORUS_SERPER_API_KEY" in result.output
