"""CLI default search-engine routing: a bare `horus crawl` with no site.

Decision #156 / task #958: omitting the site routes to the default engine —
serper when HORUS_SERPER_API_KEY is set, else ddg — and that bare-search path
defaults --limit to 10 (one credit), while an explicit site keeps the 50 default.

The query for a bare search comes from stdin (`--query` collides with the
positional site, so it can't double as the bare-search input); this mirrors the
existing multi-query `printf ... | horus crawl` pattern.
"""

from unittest.mock import AsyncMock, patch

from click.testing import CliRunner

from horus.cli import main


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
    monkeypatch.setenv("HORUS_DB_PATH", str(tmp_path / "t.db"))
    # Redirect base dir so ~/.horus/.env (a real key lookup path) is not picked up.
    monkeypatch.setenv("HORUS_BASE_DIR", str(tmp_path / "empty-home"))
    monkeypatch.delenv("HORUS_SERPER_API_KEY", raising=False)
    runner = CliRunner()
    with patch(
        "horus.adapters.ddg.DuckDuckGoAdapter.fetch_items",
        new=AsyncMock(return_value=[]),
    ) as m:
        with runner.isolated_filesystem():
            result = runner.invoke(main, ["crawl"], input="python\n")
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
