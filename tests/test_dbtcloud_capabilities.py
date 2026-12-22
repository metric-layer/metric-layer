"""Every feature on a dbt Cloud target (contract Part 12, NEW-1.2, NEW-1.13),
against the fake server: what doesn't apply is refused with its sentence, what
is supported runs. Rows whose feature belongs to a track that hasn't merged
yet skip with that track's name until it does."""

from __future__ import annotations

import importlib

import pytest

from metric_layer import filters, tools
from metric_layer.build import build
from metric_layer.cli import main
from metric_layer.dashboards import check_dashboard, parse_dashboard
from metric_layer.dbtcloud import fake
from metric_layer.files import FileError, ProjectError
from metric_layer.project import load_project

REFUSED = "dbtcloud reads metrics from dbt Cloud, which builds your project. Run ml dbt-cloud sync to fetch its metrics."


@pytest.fixture(scope="module")
def server(project):
    with fake.serve(project, port=fake.free_port()) as running:
        yield running


@pytest.fixture(scope="module")
def acme(server, tmp_path_factory):
    project = fake.new_project(tmp_path_factory.mktemp("capabilities") / "acme")
    fake.synced(project, server)
    return project


@pytest.fixture
def ws(acme, server):
    found = fake.workspace(acme, server)
    yield found
    found.close()


@pytest.fixture
def cli(acme, server, monkeypatch):
    from metric_layer import targets

    monkeypatch.setattr(targets, "dbt_cloud_settings", lambda target, env=None: server.settings)
    monkeypatch.chdir(acme.root)
    return server


def _module(name: str, owner: str):
    """A feature's module, or a skip naming the track it waits for."""
    try:
        module = importlib.import_module(f"metric_layer.{name}")
    except ImportError:
        pytest.skip(f"waits for {owner}")
    if getattr(module, "STUB", None):
        pytest.skip(f"waits for {owner}")
    return module


# ---- refused, each with its sentence ---------------------------------------------------------------------------


def test_builds_ingestion_build_steps_and_dbt_steps_are_refused(acme, cli, capsys):
    with pytest.raises(ProjectError, match=f"^{REFUSED}$"):
        build(acme, target=acme.target())
    assert main(["build"]) == 1 and capsys.readouterr().err.strip() == REFUSED  # refused before anything ran
    assert main(["ingest"]) == 1 and REFUSED in capsys.readouterr().err
    (acme.root / "jobs.yml").write_text("version: 1\njobs:\n  daily:\n    steps: [ml build]\n", encoding="utf-8")
    try:
        assert main(["run", "daily"]) == 1 and REFUSED in capsys.readouterr().err
    finally:
        (acme.root / "jobs.yml").write_text((fake.TEMPLATE / "jobs.yml").read_text(encoding="utf-8"), encoding="utf-8")
    for command in (["test"], ["freshness"], ["snapshot"], ["dbt", "compile"]):
        assert main(command) == 1, command
        assert "dbtcloud reads metrics from dbt Cloud, which runs dbt" in capsys.readouterr().err, command


def test_a_token_in_ml_yml_is_refused_with_its_line(tmp_path):
    project = fake.new_project(tmp_path / "leaky")
    text = (project.root / "ml.yml").read_text(encoding="utf-8")
    text = text.replace("    type: dbt_cloud\n", "    type: dbt_cloud\n    token: dbtc_x\n")
    (project.root / "ml.yml").write_text(text, encoding="utf-8")
    with pytest.raises(FileError) as error:
        load_project(project.root)
    line = text.splitlines().index("    token: dbtc_x") + 1
    assert (error.value.file, error.value.line) == ("ml.yml", line)
    assert error.value.message == "Don't write secrets in ml.yml. Set DBT_CLOUD_TOKEN in your environment instead."


def test_a_predicted_metric_in_a_dashboard_fails_its_check_with_its_line(ws):
    dashboard = parse_dashboard("version: 2\ntitle: Ahead\nblocks:\n  - stat: gross_adds\n  - stat: predicted_gross_adds\n",
                                "ahead", "dashboards/ahead.yml")
    with pytest.raises(FileError) as error:
        check_dashboard(dashboard, ws.engine())
    assert (error.value.file, error.value.line) == ("dashboards/ahead.yml", 5)
    assert error.value.message.startswith("No metric named predicted_gross_adds.")


def test_sql_blocks_named_queries_and_values_sql_are_refused(ws):
    sqlblocks = _module("sqlblocks", "P7-api (SQL blocks, 2.4.10)")
    dashboard = parse_dashboard("version: 2\ntitle: SQL\nblocks:\n  - sql: select 1 as x\n", "q", "dashboards/q.yml")
    with pytest.raises(FileError) as error:
        check_dashboard(dashboard, ws.engine(), workspace=ws)
    assert error.value.message == sqlblocks.NO_SQL and error.value.line == 4


# ---- supported, and how ------------------------------------------------------------------------------------------


def test_blank_and_exclude_go_through_dbt_clouds_writer(ws, project):
    """NEW-11: (blank) and not_in, values checked against the cached list, every
    value through the dbt Cloud writer."""
    from metric_layer.workspace import Workspace

    local = Workspace.for_project(project)
    group = ws.values("channel__group_name")[0]
    picked = {"channel__group_name": {"op": "not_in", "values": [group], "blank": True}}
    clauses = ws.where("gross_adds", picked)
    assert clauses == local.where("gross_adds", picked)
    assert any(f"not in ('{group}')" in c for c in clauses)
    mine = ws.engine().query(["gross_adds"], [], where=clauses)
    theirs = local.engine().query(["gross_adds"], [], where=clauses)
    assert float(mine["gross_adds"][0]) == float(theirs["gross_adds"][0])
    assert filters.has_empty_text(ws, "channel__group_name") is False
    for value, sentence in (("{{ env_var('X') }}", "Values with {{ or {% can't be used as filters."),
                            ("No such group", "'No such group' isn't a value of channel__group_name.")):
        with pytest.raises(ProjectError) as error:
            ws.where("gross_adds", {"channel__group_name": [value]})
        assert str(error.value) == sentence
    local.close()


def test_entities_are_filters_only_with_the_discovery_api(acme, server, tmp_path):
    usable, rows = filters.filter_names(fake.workspace(acme, server), "gross_adds")
    assert "brand" in usable and "fact" in rows  # brand names a thing: its keys are filters
    bare = fake.new_project(tmp_path / "bare")
    fake.synced(bare, server, lineage=False)
    usable, rows = filters.filter_names(fake.workspace(bare, server), "gross_adds")
    assert "brand" not in usable and "brand__name" in usable  # dimensions still are


def test_mcp_tools_list_and_query_dbt_clouds_metrics(ws, project):
    from metric_layer.workspace import Workspace

    listed = tools.list_metrics(ws)
    assert listed["dataRange"] is None  # dbt Cloud reads the warehouse, not ml
    assert {m["name"] for m in listed["metrics"]} == set(ws.engine().metrics)
    mine = tools.query_metrics(ws, ["cpa"], ["brand__name"], dates="last_30_days")
    theirs = tools.query_metrics(Workspace.for_project(project), ["cpa"], ["brand__name"], dates="last_30_days")
    assert mine["columns"] == theirs["columns"] and len(mine["rows"]) == len(theirs["rows"]) == 5
    for a, b in zip(sorted(mine["rows"]), sorted(theirs["rows"])):  # no order asked: rows in any order
        assert a[0] == b[0] and a[1:] == pytest.approx(b[1:])


def test_ml_query_reads_dbt_cloud(cli, capsys):
    assert main(["query", "cpa", "--by", "brand__name", "--format", "json"]) == 0
    out = capsys.readouterr().out
    assert "Aurora" in out and "cpa" in out


def test_ml_dev_says_synced_with_the_syncs_time(ws):
    from metric_layer import dashboard_api

    info = dashboard_api.project_info(ws)
    assert info["built"] is True and info["dataRange"] is None
    assert info["source"]["kind"] == "dbt_cloud" and info["source"]["verb"] == "Synced"
    assert info["source"]["at"] == ws.build_info()["synced_at"]


def test_the_scheduler_runs_dbt_cloud_sync_jobs(acme):
    from metric_layer import jobs

    found = jobs.load_jobs(acme) if hasattr(jobs, "load_jobs") else jobs.read_jobs(acme)
    job = found.jobs["sync_dbt_cloud"]
    assert tuple(job.steps) == ("ml dbt-cloud sync",) and job.schedules
    assert jobs.effects(job.steps, "dbt_cloud").build_steps == (1,)


def test_the_regression_values_never_reach_dbt_cloud(ws, server):
    """12.2.5: values with template delimiters are refused by dbt Cloud's writer
    before any request, in filters, trees and picks alike."""
    from conftest import JINJA_VALUES

    start = len(server.fake.log)
    for value in JINJA_VALUES:
        for given in ({"brand__name": [value]}, {"brand__name": {"op": "not_in", "values": [value]}}):
            with pytest.raises(ProjectError, match=r"^Values with \{\{ or \{% can't be used as filters\.$"):
                ws.where("gross_adds", given)
        with pytest.raises(ProjectError, match=r"^Values with \{\{ or \{% can't be used as filters\.$"):
            ws.where("gross_adds", None, {"any": [{"dimension": "brand__name", "op": "in", "values": [value]}]})
    assert [e for e in server.fake.log[start:] if e["operation"] == "createQuery"] == []


@pytest.mark.parametrize("given", [{"op": ">=", "values": [100]}, {"op": "between", "values": [1, 9]},
                                   {"op": "=", "values": [5]}])
def test_number_filters_need_a_type_dbt_cloud_doesnt_report(ws, server, given):
    start = len(server.fake.log)
    with pytest.raises(ProjectError, match=r"^Number filters need the dimension's type, which dbt Cloud doesn't "
                                           r"report\.$"):
        ws.where("gross_adds", {"brand__name": given})
    with pytest.raises(ProjectError, match=r"^Number filters need the dimension's type"):
        ws.where("gross_adds", None, {"all": [{"dimension": "brand__name", **given}]})
    assert [e for e in server.fake.log[start:] if e["operation"] == "createQuery"] == []


def test_ml_query_plan_is_refused_before_anything_is_sent(cli, capsys):
    start = len(cli.fake.log)
    assert main(["query", "cpa", "--by", "brand__name", "--plan"]) == 1
    assert capsys.readouterr().err.strip() == ("The query plan isn't available for dbt Cloud environments: dbt Cloud "
                                               "plans queries on its side. Show SQL has the SQL.")
    assert cli.fake.log[start:] == []  # no compileSql, nothing billed
    assert main(["query", "cpa", "--by", "brand__name", "--sql"]) == 0  # Show SQL works
    assert "select" in capsys.readouterr().out.lower()


def test_the_values_route_says_when_dbt_cloud_has_more_values(acme, server):
    import dataclasses

    from metric_layer import dashboard_api

    ws = fake.workspace(acme, server, dataclasses.replace(server.settings, values_max=2))
    found = dashboard_api.values(ws, "brand__name")
    assert found["values"] == ["Aurora", "Bolt"] and found["more"] == "More than 2 values: type the exact value."
    assert "more" not in dashboard_api.values(fake.workspace(acme, server), "brand__name")  # all of them: no note
    ws.close()


@pytest.mark.browser
def test_the_filter_popover_says_to_type_the_exact_value(browser, server, acme, tmp_path):
    """NEW-1.5: past values_max values the popover says so, and an exact value typed in
    its search box can be picked; ml checks it with one exact-match query."""
    import dataclasses
    import threading
    import time

    import uvicorn
    from test_page import Opened, query, settle

    from metric_layer.devserver.app import create_app

    board = acme.root / "dashboards" / "brands.yml"
    board.write_text("version: 2\ntitle: Brands\nfilters:\n  - brand__name\nblocks:\n  - stat: gross_adds\n"
                     "  - table: [gross_adds]\n    by: brand__name\n", encoding="utf-8")
    ws = fake.workspace(acme, server, dataclasses.replace(server.settings, values_max=2))
    port = fake.free_port()
    app = create_app(ws, project=acme, port=port, target=acme.target())
    running = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False,
                                            lifespan="on"))
    thread = threading.Thread(target=running.run, daemon=True)
    thread.start()
    opened = Opened(browser)
    try:
        started = time.monotonic()
        while not running.started:
            assert time.monotonic() - started < 20, "ml dev didn't start"
            time.sleep(0.05)
        page = opened.dashboard(f"http://127.0.0.1:{port}", "brands")
        trigger = page.locator(".control-filter[data-dimension=brand__name] .trigger")
        with page.expect_response("**/api/values/brand__name*"):
            trigger.click()
        pop = page.locator(".filter-pop")
        pop.locator(".more-note").wait_for()
        assert pop.locator(".more-note").inner_text() == "More than 2 values: type the exact value."
        assert pop.locator(".pick[data-value]").evaluate_all("(nodes) => nodes.map((n) => n.dataset.value)") == \
            ["Aurora", "Bolt"]
        with page.expect_response("**/api/values/brand__name*"):
            pop.locator("input[type=search]").fill("Ember")
        pop.locator(".pick[data-value=Ember]").wait_for()
        pop.locator(".pick[data-value=Ember] input").check()
        pop.get_by_role("button", name="Apply").click()
        settle(page)
        assert query(page) == "?f.brand__name=Ember"
        rows = page.locator(".card").nth(1).locator("tbody tr")
        assert rows.count() == 1 and rows.first.inner_text().startswith("Ember")
        assert opened.errors == []
    finally:
        opened.close()
        running.should_exit = True
        thread.join(10)
        ws.close()
        board.unlink()
