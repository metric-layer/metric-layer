"""`ml completion`: what can follow the words typed so far, and the script zsh reads."""

from __future__ import annotations

import pytest

from metric_layer import terminal
from metric_layer.cli import main
from metric_layer.completion import UNFINISHED, suggestions


@pytest.fixture
def offered(project, monkeypatch):
    """offered("query", "spend") -> {suggestion: what it is}, asked in the sample's folder."""
    monkeypatch.chdir(project.root)
    return lambda *typed: dict(suggestions(list(typed)))


def test_commands_come_first_without_the_unfinished_ones(offered):
    found = offered()
    assert {"build", "query", "dev", "demo"} <= set(found) and all(found.values())
    assert not set(UNFINISHED) & set(found)
    assert offered("nothing_like_this") == {}


def test_a_query_offers_metrics_then_what_works_for_them(offered):
    assert offered("query")["spend"] == "Spend"
    after = offered("query", "spend")
    assert "spend" not in after and {"gross_adds", "--by", "--dates"} <= set(after)
    by = offered("query", "spend", "--by")
    assert "brand__name" in by
    assert "brand__name" not in offered("query", "spend", "--by", "brand__name")  # picked once
    assert "-spend" in offered("query", "spend", "--order")


def test_dates_say_the_days_they_mean_today(offered):
    dates = offered("query", "spend", "--dates")
    assert "2026" in dates["last_30_days"] or "Dec" in dates["last_30_days"]
    assert "--last" not in offered("query", "spend", "--dates", "last_30_days")  # one of the two, never both


def test_the_command_prints_rows_for_the_shell_and_never_an_error(project, monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(project.root)
    assert main(["completion", "--words", "query"]) == 0
    rows = capsys.readouterr().out.splitlines()
    assert "spend\tSpend" in rows and all(row.count("\t") == 1 for row in rows)
    monkeypatch.chdir(tmp_path)  # no project here: no suggestions, and nothing said
    assert main(["completion", "--words", "query"]) == 1
    said = capsys.readouterr()
    assert (said.out, said.err) == ("", "")


def test_a_pipe_gets_the_script_and_no_color(capsys):
    main(["completion", "zsh"])
    assert "completion --words" in capsys.readouterr().out
    assert terminal.paint("sales", "metric") == "sales"  # what a test captures is no terminal
