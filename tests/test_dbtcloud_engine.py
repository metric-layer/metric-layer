"""The dbt Cloud engine (contract Part 12, NEW-1.5, NEW-1.13), against the fake
server answering from the built template: it describes the metrics as the local
engine does, sends one createQuery per planned request, sorts as NEW-12 says,
reads values from one cached list, and says what went wrong in sentences."""

from __future__ import annotations

import dataclasses
import math
from datetime import date

import pandas as pd
import pytest

from metric_layer import engines, extensions
from metric_layer.dbtcloud import fake
from metric_layer.dbtcloud.engine import ORDER_NOTE, DbtCloudEngine
from metric_layer.engine import Capabilities
from metric_layer.files import ProjectError
from metric_layer.warehouse import ServingLimits
from metric_layer.workspace import Workspace


@pytest.fixture(scope="module")
def server(project):
    with fake.serve(project, port=fake.free_port()) as running:
        yield running


@pytest.fixture(scope="module")
def acme(server, tmp_path_factory):
    project = fake.new_project(tmp_path_factory.mktemp("dbtcloud") / "acme")
    fake.synced(project, server)
    return project


@pytest.fixture(scope="module")
def local(project):
    return Workspace.for_project(project)


@pytest.fixture
def engine(acme, server):
    found = DbtCloudEngine(acme.target().snapshot, server.settings, local=True)
    yield found
    found.close()


def _requests(server, start: int) -> list[dict]:
    return [entry for entry in server.fake.log[start:] if entry["operation"] in ("createQuery", "compileSql")]


def _same(left: pd.DataFrame, right: pd.DataFrame, keys: list[str]) -> None:
    assert list(left.columns) == list(right.columns)
    assert len(left) == len(right)
    a = left.sort_values(keys).reset_index(drop=True) if keys else left
    b = right.sort_values(keys).reset_index(drop=True) if keys else right
    for column in a.columns:
        for x, y in zip(a[column], b[column]):
            if isinstance(x, float) or isinstance(y, float):
                if not (pd.isna(x) and pd.isna(y)):
                    assert math.isclose(float(x), float(y), rel_tol=1e-9, abs_tol=1e-9), (column, x, y)
            else:
                assert pd.Timestamp(x) == pd.Timestamp(y) if isinstance(x, pd.Timestamp) else x == y, (column, x, y)


# ---- what the metrics are --------------------------------------------------------------------------------


def test_the_metrics_are_described_as_the_local_engine_describes_them(engine, local):
    mine, theirs = engine.metrics, local.engine().metrics
    assert set(mine) == set(theirs) - {"predicted_gross_adds"}  # a dbt Cloud project has no ml predictions
    for name, info in mine.items():
        other = theirs[name]
        for key in ("label", "description", "format", "kind", "agg", "base_grain", "needs_time", "time_note",
                    "decimals", "currency", "one_of"):
            assert getattr(info, key) == getattr(other, key), (name, key)
        assert info.predicted is False and info.predicts is None
        assert dict(info.meta) == dict(other.meta)


def test_dimensions_entities_and_pickers_match_the_local_engine(engine, local):
    theirs = local.engine()
    for name in engine.metrics:
        assert engine.dimensions(name) == theirs.dimensions(name), name
        assert engine.time_dimensions_of(name) == theirs.time_dimensions_of(name), name
        assert engine.entities(name) == theirs.entities(name), name
        assert engine.row_entities(name) == theirs.row_entities(name), name
        assert engine.entity_paths(name) == theirs.entity_paths(name), name
        assert engine.min_grain(name) == theirs.min_grain(name)
        for dimension in engine.dimensions(name) + engine.entities(name):
            assert engine.dimension_label(dimension) == theirs.dimension_label(dimension), dimension
    assert engine.time_dimensions == theirs.time_dimensions - {"predicted_gross_adds_row__period"}
    for chosen in (["gross_adds"], ["gross_adds", "spend", "cpa"], ["spend_converted", "exchange_rate"],
                   ["gross_adds", "exchange_rate"]):
        for mode in ("all", "any"):
            assert engine.shared_dimensions(chosen, mode) == theirs.shared_dimensions(chosen, mode), (chosen, mode)
    assert engine.is_time_column("metric_time__week") and engine.is_time_column("fact__date__month", ["gross_adds"])
    assert not engine.is_time_column("brand__name", ["gross_adds"])


def test_capabilities_say_what_dbt_cloud_does(engine):
    assert engine.capabilities == Capabilities(sql=False, bound_sql=False, plan=False, nulls_last=False, builds=False,
                                               predictions=False, saved_queries=True, lineage=True, metered=True)
    assert engine.warehouse is None and not hasattr(engine, "explain")
    assert not hasattr(engine, "dimension_type")  # D13's types need bound SQL (NEW-1.13)


def test_errors_name_the_metric_before_anything_is_sent(engine, server):
    start = len(server.fake.log)
    with pytest.raises(ProjectError, match=r"^No metric named grosss_adds\. Did you mean gross_adds\?"):
        engine.query(["grosss_adds"], ["brand__name"])
    with pytest.raises(ProjectError, match="gross_adds can't be grouped by brand__nam"):
        engine.query(["gross_adds"], ["brand__nam"])
    with pytest.raises(ProjectError, match="isn't a time column"):
        engine.query(["gross_adds"], ["metric_time__fortnight"])
    with pytest.raises(ProjectError, match="isn't a dimension name"):
        engine.values("brand') or 1=1 --")
    assert server.fake.log[start:] == []


def test_the_writer_is_dbt_clouds(engine):
    assert engine.template("brand__name") == "{{ Dimension('brand__name') }}"
    assert engine.template("brand") == "{{ Entity('brand') }}"
    assert engine.literal("O'Brien") == "'O''Brien'"  # the fake's DuckDB doubles quotes
    with pytest.raises(ProjectError, match=r"Values with \{\{ or \{% can't be used as filters\."):
        engine.literal("{{ env_var('X') }}")


# ---- queries --------------------------------------------------------------------------------------------------


CASES = [
    (["gross_adds", "spend", "cpa", "channel_count"], ["metric_time__week", "brand__name"],
     {"start": date(2026, 10, 1), "end": date(2026, 12, 1)}),
    (["spend_converted", "gross_adds"], ["metric_time__month"], {"start": date(2026, 9, 1), "end": date(2026, 12, 1)}),
    (["gross_adds"], ["brand"], {"order_by": ["-gross_adds"], "limit": 2}),
    (["gross_adds", "spend"], [], {"start": date(2026, 11, 1), "end": date(2026, 11, 30)}),
    (["cpa"], ["channel__group_name"], {"where": ["{{ Dimension('brand__name') }} in ('Aurora', 'Bolt')"]}),
    (["exchange_rate"], ["metric_time__week"], {"start": date(2026, 11, 2), "end": date(2026, 11, 29)}),
]


@pytest.mark.parametrize("metrics, group_by, options", CASES, ids=[" ".join(c[0] + c[1]) for c in CASES])
def test_queries_give_the_local_engines_numbers(engine, local, metrics, group_by, options):
    mine = engine.query(metrics, group_by, **options)
    theirs = local.engine().query(metrics, group_by, **options)
    _same(mine, theirs, [] if options.get("order_by") else list(theirs.columns[:len(group_by)]))
    assert mine.attrs["notes"] == theirs.attrs["notes"]
    assert mine.attrs["requests"] == theirs.attrs["requests"]
    assert mine.attrs["join_on"] == theirs.attrs["join_on"]
    assert all(isinstance(sql, str) and sql for sql in mine.attrs["sql"])


def test_each_planned_request_is_one_create_query(engine, server):
    start = len(server.fake.log)
    frame = engine.query(["spend_converted", "gross_adds"], ["metric_time__month"],
                         start=date(2026, 9, 1), end=date(2026, 12, 1))
    sent = _requests(server, start)
    assert [r["operation"] for r in sent] == ["createQuery", "createQuery"]  # two filter sets: two requests
    first = next(r["arguments"] for r in sent if r["arguments"]["metrics"] == [{"name": "spend_converted"}])
    assert first["groupBy"] == [{"name": "metric_time", "grain": "MONTH"}]
    assert "{{ Dimension('currency__code') }} = 'USD'" in [w["sql"] for w in first["where"]]
    assert "{{ TimeDimension('metric_time', 'day') }} >= '2026-09-01'" in [w["sql"] for w in first["where"]]
    assert "limit" not in first and "orderBy" not in first  # ml joins every row, as the local engine does
    assert first["environmentId"] == 123456
    assert frame.attrs["notes"] == ["Spend in the chosen currency is shown in USD. Pick a currency to change it."]


def test_a_daily_and_a_weekly_metric_go_out_as_two_requests(weekly_project, tmp_path):
    with fake.serve(weekly_project, port=fake.free_port(), include_predicted=True) as running:
        project = fake.new_project(tmp_path / "weekly_cloud")
        fake.synced(project, running)
        engine = DbtCloudEngine(project.target().snapshot, running.settings, local=True)
        assert engine.metrics["predicted_gross_adds_weekly"].base_grain == "week"
        start = len(running.fake.log)
        frame = engine.query(["gross_adds", "predicted_gross_adds_weekly"], ["metric_time__week"],
                             start=date(2026, 11, 2), end=date(2026, 11, 29))
        grains = [r["arguments"]["where"][0]["sql"] for r in _requests(running, start)]
        assert len(grains) == 2 and {g.split("'")[3] for g in grains} == {"day", "week"}
        assert frame.attrs["requests"] == [{"metrics": ["gross_adds"], "grain": "day", "reason": None},
                                           {"metrics": ["predicted_gross_adds_weekly"], "grain": "week", "reason": None}]
        engine.close()


def test_running_totals_and_offsets_keep_the_local_engines_days(weekly_project, tmp_path):
    """One number of a running total is its value on the range's last day; on an
    open range, the last day of the data (last_day asks dbt Cloud once a sync)."""
    local = Workspace.for_project(weekly_project).engine()
    with fake.serve(weekly_project, port=fake.free_port()) as running:
        project = fake.new_project(tmp_path / "running")
        fake.synced(project, running)
        engine = DbtCloudEngine(project.target().snapshot, running.settings, local=True)
        for name in ("gross_adds_7d", "gross_adds_mtd", "gross_adds_week_ago", "gross_adds_total", "currency_share"):
            for key in ("needs_time", "time_note", "one_of", "kind"):
                assert getattr(engine.metrics[name], key) == getattr(local.metrics[name], key), (name, key)
        for options in ({"start": date(2026, 11, 1), "end": date(2026, 11, 30)}, {"start": date(2026, 11, 1)}):
            mine = engine.query(["gross_adds_7d", "gross_adds_total", "gross_adds"], [], **options)
            theirs = local.query(["gross_adds_7d", "gross_adds_total", "gross_adds"], [], **options)
            _same(mine, theirs, [])
            assert mine.attrs["notes"] == theirs.attrs["notes"]
        assert engine.last_day("gross_adds_7d") == local.last_day("gross_adds_7d") == date(2026, 12, 18)
        sent = len(_requests(running, 0))
        engine.last_day("gross_adds_7d")
        assert len(_requests(running, 0)) == sent  # kept for this sync
        engine.close()


def test_ordered_results_that_fit_are_sorted_here(engine, local, server):
    start = len(server.fake.log)
    mine = engine.query(["gross_adds"], ["brand__name"], order_by=["-gross_adds"], limit=3)
    theirs = local.engine().query(["gross_adds"], ["brand__name"], order_by=["-gross_adds"], limit=3)
    _same(mine, theirs, [])
    assert list(mine["brand__name"]) == list(theirs["brand__name"])
    sent = _requests(server, start)
    assert len(sent) == 1 and "orderBy" not in sent[0]["arguments"] and sent[0]["arguments"]["limit"] == 1001
    assert ORDER_NOTE not in mine.attrs["notes"]


def test_ordered_results_that_dont_fit_ask_dbt_cloud_with_a_note(acme, server, local):
    engine = DbtCloudEngine(acme.target().snapshot, server.settings, ServingLimits(max_rows=3), local=True)
    start = len(server.fake.log)
    mine = engine.query(["gross_adds"], ["metric_time__day"], order_by=["-gross_adds"], limit=2,
                        start=date(2026, 11, 1), end=date(2026, 11, 30))
    theirs = local.engine().query(["gross_adds"], ["metric_time__day"], order_by=["-gross_adds"], limit=2,
                                  start=date(2026, 11, 1), end=date(2026, 11, 30))
    sent = [r["arguments"] for r in _requests(server, start)]
    assert len(sent) == 2
    assert "orderBy" not in sent[0] and sent[0]["limit"] == 4  # up to max_rows + 1 first
    assert sent[1]["orderBy"] == [{"metric": {"name": "gross_adds"}, "descending": True},
                                  {"groupBy": {"name": "metric_time", "grain": "DAY"}, "descending": False}]
    assert sent[1]["limit"] == 2
    _same(mine, theirs, [])
    assert mine.attrs["notes"] == [ORDER_NOTE]
    engine.close()


def test_rows_above_the_cap_come_back_for_the_caller_to_mark(acme, server):
    engine = DbtCloudEngine(acme.target().snapshot, server.settings, ServingLimits(max_rows=5), local=True)
    start = len(server.fake.log)
    frame = engine.query(["gross_adds"], ["metric_time__day"], start=date(2026, 11, 1), end=date(2026, 11, 30))
    assert len(frame) == 6  # max_rows + 1: the block says truncated
    asked = engine.query(["gross_adds"], ["metric_time__day"], start=date(2026, 11, 1), end=date(2026, 11, 30), limit=2)
    assert len(asked) == 2
    assert [r["arguments"]["limit"] for r in _requests(server, start)] == [6, 3]
    engine.close()


# ---- values --------------------------------------------------------------------------------------------------


def test_values_come_from_one_cached_list(engine, local, server):
    start = len(server.fake.log)
    assert engine.values("brand__name") == local.values("brand__name")
    assert engine.values("brand__name", search="OR") == ["Aurora"]
    assert engine.values("brand__name", limit=2) == ["Aurora", "Bolt"]
    assert engine.values("brand") == local.values("brand")  # an entity's keys
    assert engine.known("brand__name", ["Aurora", "Nope"]) == {"Aurora"}
    assert engine.has_empty_text("brand__name") is False and engine.values_truncated("brand__name") is False
    sent = _requests(server, start)
    assert len(sent) == 2  # brand__name once, brand once
    assert sent[0]["arguments"] == {"environmentId": 123456, "groupBy": [{"name": "brand__name"}], "limit": 10001}


def test_a_values_list_over_the_cap_checks_exact_values_with_one_query(acme, server):
    settings = dataclasses.replace(server.settings, values_max=2)
    engine = DbtCloudEngine(acme.target().snapshot, settings, local=True)
    start = len(server.fake.log)
    assert engine.values("brand__name") == ["Aurora", "Bolt"] and engine.values_truncated("brand__name")
    assert engine.values_note("brand__name") == "More than 2 values: type the exact value."
    assert engine.known("brand__name", ["Aurora", "Ember", "Zed"]) == {"Aurora", "Ember"}
    sent = [r["arguments"] for r in _requests(server, start)]
    assert len(sent) == 2 and sent[0]["limit"] == 3
    assert sent[1]["where"] == [{"sql": "{{ Dimension('brand__name') }} in ('Ember', 'Zed')"}]
    engine.close()


def test_values_through_the_workspace_use_the_engines_own(acme, server):
    ws = fake.workspace(acme, server)
    assert ws.values("channel__group_name") == sorted(ws.values("channel__group_name"))
    assert ws.known("brand__name", ["Bolt", "Nope"]) == {"Bolt"}
    clauses = ws.where("gross_adds", {"brand__name": ["Aurora", "Bolt"]})
    assert clauses == ["{{ Dimension('brand__name') }} in ('Aurora', 'Bolt')"]
    with pytest.raises(ProjectError):
        ws.where("gross_adds", {"brand__name": ["No such brand"]})
    ws.close()


# ---- what went wrong -------------------------------------------------------------------------------------------


def test_a_failed_query_says_dbt_clouds_reason(engine, server):
    server.fake.fail("FAILED", times=1)
    with pytest.raises(ProjectError, match=r"^dbt Cloud couldn't run this query: Database error: the warehouse ran "
                                           r"out of patience\.$"):
        engine.query(["gross_adds"], ["brand__name"])


def test_a_slow_query_stops_at_the_deadline(acme, server):
    settings = dataclasses.replace(server.settings, timeout_seconds=1)
    engine = DbtCloudEngine(acme.target().snapshot, settings, local=True)
    server.fake.fail("slow")
    try:
        with pytest.raises(ProjectError, match=r"^dbt Cloud took longer than 1 s, so the query was stopped\. Narrow "
                                               r"the dates or the split\.$"):
            engine.query(["gross_adds"], ["brand__name"])
    finally:
        server.fake.heal()
        engine.close()


def test_a_refused_token_never_shows_the_token(acme, server):
    for local, sentence in ((True, "dbt Cloud refused the token. Check DBT_CLOUD_TOKEN."),
                            (False, "dbt Cloud refused the token. An admin can replace it in the environment's settings.")):
        settings = dataclasses.replace(server.settings, token="not-the-token-1234")
        engine = DbtCloudEngine(acme.target().snapshot, settings, local=local)
        with pytest.raises(ProjectError) as error:
            engine.query(["gross_adds"], ["brand__name"])
        assert str(error.value) == sentence and "not-the-token" not in str(error.value)
        engine.close()


def test_another_environment_is_refused(acme, server):
    other = dataclasses.replace(server.settings, environment_id=654321)
    with pytest.raises(ProjectError, match=r"^This sync was made for dbt Cloud environment 123456; this target reads "
                                           r"654321\. Run ml dbt-cloud sync again\.$"):
        DbtCloudEngine(acme.target().snapshot, other, local=True)
    engine = DbtCloudEngine(acme.target().snapshot, other, local=True, check_environment=False)
    with pytest.raises(ProjectError, match=r"^dbt Cloud has no environment 654321 for this token, or its Semantic "
                                           r"Layer isn't set up\.$"):
        engine.query(["gross_adds"], ["brand__name"])
    engine.close()


def test_the_billing_hooks_see_every_query_and_compile(acme, server):
    seen: list[tuple] = []
    settings = dataclasses.replace(server.settings, on_request=lambda *a: seen.append(a),
                                   before_request=lambda kind: seen.append(("before", kind)))
    engine = DbtCloudEngine(acme.target().snapshot, settings, local=True)
    engine.query(["gross_adds", "spend", "cpa"], ["brand__name"])
    engine.compile(["gross_adds", "spend", "cpa"], ["brand__name"])
    engine.values("brand__name")
    assert seen == [("before", "query"), ("query", 3, True), ("before", "compile"), ("compile", 3, True),
                    ("before", "query"), ("query", 0, True)]

    def capped(kind: str) -> None:
        raise ProjectError("This environment reached this month's limit of 2,500 queried metrics on dbt Cloud.")

    start = len(server.fake.log)
    engine = DbtCloudEngine(acme.target().snapshot, dataclasses.replace(server.settings, before_request=capped),
                            local=True)
    with pytest.raises(ProjectError, match="reached this month's limit"):
        engine.query(["gross_adds"], ["brand__name"])
    assert _requests(server, start) == []  # nothing sent, nothing billed
    engine.close()


# ---- Show SQL, definitions, lineage and the registry --------------------------------------------------------------


def test_show_sql_comes_from_compile_sql(engine, server):
    start = len(server.fake.log)
    sql = engine.compile(["gross_adds"], ["brand__name"])
    assert "select" in sql.lower()
    found = engine.requests(["spend_converted", "gross_adds"], ["metric_time__month"])
    assert [part.metrics for part, _ in found] == [("spend_converted",), ("gross_adds",)]
    assert all(explained.plan is None and "select" in explained.sql.lower() for _, explained in found)
    assert [r["operation"] for r in _requests(server, start)] == ["compileSql"] * 3


def test_definitions_and_lineage_come_from_the_sync(engine):
    assert engine.definition("cpa") == {
        "definition": {"type": "ratio", "numerator": "spend", "denominator": "gross_adds", "expr": None, "filter": None,
                       "inputs": ["spend", "gross_adds"]},
        "model": {"semanticModel": "marketing", "relation": None, "file": None}}
    assert engine.definition("gross_adds")["definition"]["agg"] == "sum"
    graph = engine.lineage()
    ids = {node["id"] for node in graph["nodes"]}
    assert {"metric.cpa", "semantic_model.marketing", "model.fct_marketing"} <= ids
    assert ["semantic_model.marketing", "metric.gross_adds"] in graph["edges"]
    assert ["model.fct_marketing", "semantic_model.marketing"] in graph["edges"]
    assert ["metric.spend", "metric.cpa"] in graph["edges"]


def test_dbt_cloud_workspaces_get_this_engine(acme, server):
    extensions.load()
    assert "dbt_cloud" in engines.kinds()
    ws = fake.workspace(acme, server)
    found = ws.engine()
    assert isinstance(found, DbtCloudEngine) and found is ws.engine()
    assert ws.with_store(ws.store).engine() is found  # shared by with_*() copies
    frame = ws.engine().query(["gross_adds"], ["brand__name"])
    assert len(frame) == 5
    ws.close()


def test_an_ordered_query_without_a_limit_still_shows_it_was_cut(acme, server):
    engine = DbtCloudEngine(acme.target().snapshot, server.settings, ServingLimits(max_rows=3), local=True)
    frame = engine.query(["gross_adds"], ["metric_time__day"], order_by=["-gross_adds"],
                         start=date(2026, 11, 1), end=date(2026, 11, 30))
    assert len(frame) == 4 and frame.attrs["notes"] == [ORDER_NOTE]  # max_rows + 1: the caller marks truncated
    assert list(frame["gross_adds"]) == sorted(frame["gross_adds"], reverse=True)
    engine.close()


def test_an_empty_answer_keeps_the_columns_asked_for(engine):
    from metric_layer.dbtcloud.client import Result

    part = engine.plan(["gross_adds"], ["brand__name"]).parts[0]
    frame = engine._frame(Result([], []), part)
    assert list(frame.columns) == ["brand__name", "gross_adds"] and len(frame) == 0
    with pytest.raises(ProjectError, match=r"^dbt Cloud's answer has no column for gross_adds\."):
        engine._frame(Result(["BRAND__NAME"], [["Aurora"]]), part)
    none = engine.query(["gross_adds"], ["brand__name"], where=["{{ Dimension('brand__name') }} = 'Nope'"])
    assert list(none.columns) == ["brand__name", "gross_adds"] and len(none) == 0


# ---- what the review found ------------------------------------------------------------------------------------------


def test_parts_ml_joins_or_keeps_the_last_day_of_read_every_row(weekly_project, tmp_path):
    """A running total split nine ways over months, with a small row cap: the
    local engine reads every row of each part, and so does this one."""
    local = Workspace.for_project(weekly_project).engine()
    with fake.serve(weekly_project, port=fake.free_port()) as running:
        project = fake.new_project(tmp_path / "rows")
        fake.synced(project, running)
        engine = DbtCloudEngine(project.target().snapshot, running.settings, ServingLimits(max_rows=100), local=True)
        for metrics, group_by, options in (
                (["gross_adds_7d"], ["brand__name", "channel__name"], {"start": date(2026, 9, 1), "end": date(2026, 12, 18)}),
                (["gross_adds_mtd"], [], {"start": date(2024, 1, 1)}),
                (["gross_adds", "gross_adds_7d"], ["brand__name", "metric_time__day"],
                 {"start": date(2026, 10, 1), "end": date(2026, 12, 18), "order_by": ["-gross_adds"], "limit": 3})):
            mine = engine.query(metrics, group_by, **options)
            theirs = local.query(metrics, group_by, **options)
            keys = [] if options.get("order_by") else list(group_by)
            _same(mine, theirs, keys)
        engine.close()


def test_dimensions_two_joins_away_work_in_values_and_filters(two_hop_project, tmp_path):
    name = "channel__channel_group__owner"
    local = Workspace.for_project(two_hop_project)
    with fake.serve(two_hop_project, port=fake.free_port()) as running:
        project = fake.new_project(tmp_path / "hops")
        fake.synced(project, running)
        ws = fake.workspace(project, running)
        assert ws.values(name) == local.values(name) == ["Brand team", "Performance team"]
        assert ws.known(name, ["Brand team", "Nobody"]) == {"Brand team"}
        clauses = ws.where("gross_adds", {name: ["Brand team"]})
        assert clauses == local.where("gross_adds", {name: ["Brand team"]})
        mine = ws.engine().query(["gross_adds"], [], where=clauses)
        theirs = local.engine().query(["gross_adds"], [], where=clauses)
        assert float(mine["gross_adds"][0]) == float(theirs["gross_adds"][0])
        grouped = ws.engine().query(["gross_adds"], [name])
        _same(grouped, local.engine().query(["gross_adds"], [name]), [name])
        ws.close()
    local.close()


def test_last_day_runs_within_the_querys_deadline(acme, server, monkeypatch):
    engine = DbtCloudEngine(acme.target().snapshot, server.settings, local=True)
    seen: list = []
    real = engine._client.run

    def run(spec, deadline=None):
        seen.append(deadline)
        return real(spec, deadline)

    monkeypatch.setattr(engine._client, "run", run)
    engine.query(["gross_adds"], [], start=date(2026, 11, 1))
    assert seen and None not in seen and len(set(seen)) == 1  # one deadline for the whole query
    engine.close()


def test_names_not_in_the_snapshot_never_reach_dbt_cloud(engine, server):
    start = len(server.fake.log)
    for call in (lambda: engine.values("brand__nme"), lambda: engine.known("brand__nme", ["Aurora"]),
                 lambda: engine.values("gross_adds")):
        with pytest.raises(ProjectError, match=r"^No dimension named "):
            call()
    with pytest.raises(ProjectError, match=r"Did you mean brand__name\?"):
        engine.values("brand__nme")
    assert server.fake.log[start:] == []


def test_blocks_asking_at_once_share_one_values_query(acme, server):
    import threading

    engine = DbtCloudEngine(acme.target().snapshot, server.settings, local=True)
    start = len(server.fake.log)
    found, threads = [], [threading.Thread(target=lambda: found.append(engine.values("brand__name"))) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert len(found) == 6 and all(f == found[0] for f in found)
    assert len(_requests(server, start)) == 1
    engine.close()


def test_a_one_of_default_goes_through_dbt_clouds_writer(acme, server, tmp_path):
    import json

    data = json.loads(acme.target().snapshot.read_text(encoding="utf-8"))
    data["dialect"] = "BIGQUERY"
    rate = next(m for m in data["metrics"] if m["name"] == "exchange_rate")
    rate["meta"]["one_of"] = {"dimension": "currency__code", "default": "O'Brien"}
    path = tmp_path / "sl_snapshot.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    engine = DbtCloudEngine(path, server.settings, local=True)
    start = len(server.fake.log)
    with pytest.raises(ProjectError, match=r"^exchange_rate is always filtered to currency__code = \"O'Brien\", which "
                                           r"can't be sent: Values with a quote, like O'Brien, can't be filtered on "
                                           r"BigQuery through dbt Cloud yet\.$"):
        engine.query(["exchange_rate"], [])
    assert server.fake.log[start:] == []
    assert engine.query(["gross_adds"], []).shape == (1, 1)  # the others still run
    engine.close()


def test_values_read_as_the_local_engines_text():
    from metric_layer.dbtcloud.engine import _text

    assert [_text(v) for v in (True, False, 3.0, 1.5, "Aurora", pd.Timestamp("2026-12-01"),
                                pd.Timestamp("2026-12-01 10:30:00"), date(2026, 12, 1))] == \
        ["true", "false", "3", "1.5", "Aurora", "2026-12-01", "2026-12-01 10:30:00", "2026-12-01"]


def test_numbers_sent_as_text_are_numbers(engine):
    from metric_layer.dbtcloud.client import Result

    part = engine.plan(["spend"], ["brand__name"]).parts[0]
    frame = engine._frame(Result(["BRAND__NAME", "SPEND"], [["Bolt", "99.25"], ["Comet", "250.00"]],
                                 {"BRAND__NAME": "string", "SPEND": "string"}), part)
    assert frame["spend"].dtype == "float64" and list(frame["spend"]) == [99.25, 250.0]
