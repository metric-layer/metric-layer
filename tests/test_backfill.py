"""Backfills, lookback, the history floor and trial runs (contract Part 11, D22.3, D22.4,
D22.6, D22.11; track PP-ingest). Offline: HTTP is mocked inside ml ingest's child
process and the network is blocked (test_ingest.py's `http` fixture)."""

from __future__ import annotations

import textwrap
from datetime import date, datetime, timezone

import pytest

from metric_layer import ingest
from metric_layer.files import ProjectError, UsageError

from test_ingest import API, digest, http, raw_rows, rates  # noqa: F401 - http is a fixture

TODAY = date(2026, 12, 18)


def write(path, text: str) -> None:
    path.write_text(textwrap.dedent(text), encoding="utf-8")


def days(first: str, last: str) -> list[str]:
    start, end = date.fromisoformat(first), date.fromisoformat(last)
    return [date.fromordinal(n).isoformat() for n in range(start.toordinal(), end.toordinal() + 1)]


def loaded_days(project) -> list[date]:
    return [row[0] for row in raw_rows(project, "select distinct date from exchange_rates.rates order by 1")]


def state_of(project) -> str:
    """exchange_rates' incremental position, as dlt keeps it in the raw store."""
    import json
    import zlib
    import base64

    [(state,)] = raw_rows(project, "select state from exchange_rates._dlt_pipeline_state order by created_at desc "
                                   "limit 1")
    value = json.loads(zlib.decompress(base64.b64decode(state)))
    return value["sources"]["exchange_rates"]["resources"]["rates"]["incremental"]["date"]["last_value"]


@pytest.fixture
def live(project_copy, http):
    """The template after one daily load of 16 to 18 Dec."""
    http.answer(rates("2026-12-16", "2026-12-17", "2026-12-18"))
    ingest.ingest(project_copy, project_copy.target(), say=lambda line: None)
    http.set([])
    return project_copy


# ---- backfills (D22.3) ---------------------------------------------------------------


def test_a_backfill_loads_its_range_and_leaves_the_state(live, http):
    assert state_of(live) == "2026-12-18"
    http.answer(rates(*days("2026-11-01", "2026-11-06")))  # the API may send more than asked; dlt keeps the range
    lines: list[str] = []
    results = ingest.ingest(live, live.target(), ["exchange_rates"], start=date(2026, 11, 2), end=date(2026, 11, 4),
                            say=lines.append)
    assert [r.ok for r in results] == [True]
    assert http.calls() == [{"base": "USD", "from": "2026-11-02", "to": "2026-11-04"}]  # --end is inclusive
    assert lines[0].startswith("  ✓ exchange_rates   rates: 9 rows loaded · checks: 5 passed · ")
    assert lines[1] == "    The incremental state didn't move: the next ml ingest continues from 18 Dec."
    assert [str(d) for d in loaded_days(live)] == ["2026-11-02", "2026-11-03", "2026-11-04",
                                                   "2026-12-16", "2026-12-17", "2026-12-18"]
    assert state_of(live) == "2026-12-18"
    # The next daily load continues where it was (with the template's 3-day lookback).
    http.answer(rates("2026-12-18"))
    ingest.ingest(live, live.target(), say=lambda line: None)
    assert http.calls() == [{"base": "USD", "from": "2026-12-15"}]


def test_backfill_heading_and_closing_through_the_command(live, http, capsys, monkeypatch):
    from metric_layer.cli import main

    http.answer(rates("2025-01-02"))
    monkeypatch.chdir(live.root)
    assert main(["ingest", "exchange_rates", "--start", "2025-01-01", "--end", "2025-06-30"]) == 0
    out = capsys.readouterr().out
    assert "  Backfilling exchange_rates, 1 Jan – 30 Jun 2025 (local · duckdb)" in out
    assert "  Ready. Run ml build to use the new data." in out


@pytest.mark.parametrize("decorator, message", [
    ('@dlt.resource(name="events", write_disposition="append")\ndef events(day=dlt.sources.incremental("day", '
     'initial_value="2026-01-01")):',
     'shop.events appends rows, so a backfill could load days twice. Give it a primary_key and '
     'write_disposition="merge".'),
    ('@dlt.resource(name="events", write_disposition="replace")\ndef events(day=dlt.sources.incremental("day", '
     'initial_value="2026-01-01")):',
     "shop.events replaces all its rows on each load. Use ml ingest shop --full-refresh instead."),
    ('@dlt.resource(name="events", primary_key="id", write_disposition="merge")\ndef events():',
     'shop.events has no incremental cursor ml can set. Declare it as a parameter, like '
     'def rates(day=dlt.sources.incremental("date")). See docs/ingestion.md.'),
    ('@dlt.resource(name="events", primary_key="id", write_disposition="merge")\ndef events(n=dlt.sources.'
     'incremental("id", initial_value=0)):',
     "shop.events counts with a number, so --start and --end, which are dates, don't apply."),
    ('@dlt.resource(name="events", primary_key="id", write_disposition="merge", columns={"day": {"data_type": '
     '"date"}})\ndef events(day=dlt.sources.incremental("day")):',
     "shop.events's cursor day has no initial_value, so ml can't tell how its days are written. Give it one, like "
     'initial_value="2025-01-01".'),
    ('@dlt.resource(name="events", primary_key="id", write_disposition="merge")\ndef events(day=dlt.sources.'
     'incremental("day", initial_value="Jan 1")):',
     "shop.events's cursor day has no type ml can tell, so its days can't be set. Give it a date or timestamp "
     'initial_value, like initial_value="2025-01-01".'),
])
def test_resources_a_backfill_refuses(project_copy, http, decorator, message):
    (project_copy.ingestion / "shop.py").write_text(
        "import dlt\n\n" + decorator + "\n    yield [{'id': 1, 'day': '2026-01-02'}]\n", encoding="utf-8")
    raw = project_copy.data / "raw.duckdb"
    before = digest(raw)
    with pytest.raises(ProjectError) as failure:
        ingest.ingest(project_copy, project_copy.target(), ["shop"], start=date(2025, 1, 1))
    assert str(failure.value).splitlines() == [message, "Nothing was changed."]
    assert digest(raw) == before and http.calls() == []


def test_backfill_flags(project_copy):
    target = project_copy.target()
    check = ingest.check_options
    with pytest.raises(ProjectError, match=r"^--start backfills one source at a time\. Name one, like "
                                           r"ml ingest exchange_rates --start 2025-01-01\.$"):
        check(project_copy, target, [], start="2025-01-01")
    with pytest.raises(ProjectError, match="one source at a time"):
        check(project_copy, target, ["a", "b"], start="2025-01-01")
    with pytest.raises(UsageError, match=r"^--start takes a date like 2025-01-01, not 2025-13-01\.$"):
        check(project_copy, target, ["a"], start="2025-13-01")
    with pytest.raises(UsageError, match=r"^--end goes with --start"):
        check(project_copy, target, ["a"], end="2025-01-01")
    with pytest.raises(UsageError, match=r"^--end 2024-12-31 is before --start 2025-01-01\.$"):
        check(project_copy, target, ["a"], start="2025-01-01", end="2024-12-31")
    with pytest.raises(UsageError, match=r"^A backfill loads at most 3,660 days; split the range\.$"):
        check(project_copy, target, ["a"], start="2016-12-01", end="2026-12-18")
    assert check(project_copy, target, ["a"], start="2016-12-28").end == TODAY  # --end defaults to today
    with pytest.raises(UsageError, match="--full-refresh reloads everything"):
        check(project_copy, target, ["a"], start="2025-01-01", full_refresh=True)
    with pytest.raises(UsageError, match=r"^--keep goes with --dev"):
        check(project_copy, target, ["a"], keep=True)
    with pytest.raises(UsageError, match=r"^--lookback must be a number of hours or days, like 3d or 12h, not 3w\.$"):
        check(project_copy, target, ["a"], lookback="3w")
    with pytest.raises(UsageError, match=r"^--lookback must be between 1 hour and 90 days"):
        check(project_copy, target, ["a"], lookback="91d")
    with pytest.raises(UsageError, match=r"^--lookback must be a number of hours or days, like 3d or 12h, not 7\.$"):
        check(project_copy, target, ["a"], lookback=7)  # ml run's steps pass text; anything else is read as text
    assert check(project_copy, target, ["a"], lookback="").lookback is None


# ---- lookback and the history floor (D22.4) --------------------------------------------


def test_lookback_rereads_and_replaces_restated_rows(live, http):
    restated = [{**row, "rate": 0.5} if row["date"] == "2026-12-16" and row["quote"] == "EUR" else row
                for row in rates("2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18")]
    http.answer(restated)
    lines: list[str] = []
    ingest.ingest(live, live.target(), lookback="7d", say=lines.append)
    assert http.calls() == [{"base": "USD", "from": "2026-12-11"}]  # 18 Dec less 7 days
    assert " · lookback 7 days · " in lines[0]
    assert raw_rows(live, "select rate from exchange_rates.rates where date = '2026-12-16' and quote = 'EUR'") == [(0.5,)]
    assert raw_rows(live, "select count(*) from exchange_rates.rates where date = '2026-12-16'") == [(3,)]


def test_start_applies_only_to_the_first_load_and_says_so_once(live, http):
    settings = live.ingestion / "exchange_rates.yml"
    settings.write_text(settings.read_text(encoding="utf-8").replace("start: -400d", "start: 2024-01-01"),
                        encoding="utf-8")
    http.answer(rates("2026-12-18"))
    first: list[str] = []
    ingest.ingest(live, live.target(), say=first.append)
    note = ("    start applies only to the first load of exchange_rates; to load older days, run "
            "ml ingest exchange_rates --start 2024-01-01.")
    assert note in first
    assert http.calls() == [{"base": "USD", "from": "2026-12-15"}]  # the state, not the floor
    second: list[str] = []
    http.answer(rates("2026-12-18"))
    ingest.ingest(live, live.target(), say=second.append)
    assert note not in second


# ---- trying a source (D22.6) ------------------------------------------------------------


def test_dev_writes_only_the_trial_store(project_copy, http, capsys, monkeypatch):
    from metric_layer.cli import main

    raw = project_copy.data / "raw.duckdb"
    before = digest(raw)
    http.answer(rates("2026-12-17", "2026-12-18"))
    monkeypatch.chdir(project_copy.root)
    assert main(["ingest", "exchange_rates", "--dev"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert "  Trying exchange_rates in data/dev/raw.duckdb (nothing else changes)" in out
    assert any(line.startswith("  ✓ exchange_rates   rates: 6 rows · checks: 5 passed · ") for line in out)
    assert "    rates   date (date) · rate (double) · base (text) · quote (text)" in out
    assert "            … 4 more rows" in out
    assert "  Inspect data/dev/raw.duckdb with DuckDB; the next --dev run replaces it." in out
    assert digest(raw) == before  # the raw store and the builds are untouched
    dev = project_copy.data / "dev" / "raw.duckdb"
    import duckdb

    with duckdb.connect(str(dev), read_only=True) as connection:
        assert connection.execute("select count(*) from exchange_rates.rates").fetchone() == (6,)
    # No state is carried: the next trial starts from the floor again.
    http.answer(rates("2026-12-18"))
    assert main(["ingest", "exchange_rates", "--dev"]) == 0
    assert http.calls()[0]["from"] == "2025-11-13"


# ---- Snowflake dev schemas (D22.7), compile only -------------------------------------------


def snowflake(project, monkeypatch, settings: dict, **env):
    from metric_layer.targets import resolve_target

    for key, value in {"SNOWFLAKE_ACCOUNT": "xy12345", "SNOWFLAKE_USER": "ML_BUILDER", "SNOWFLAKE_ROLE": "ML_BUILDER",
                       "SNOWFLAKE_WAREHOUSE": "ML_WH", "SNOWFLAKE_DATABASE": "analytics",
                       "SNOWFLAKE_PASSWORD": "placeholder", "SNOWFLAKE_AUTHENTICATOR": "password", **env}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("SNOWFLAKE_SCHEMA", raising=False) if "SNOWFLAKE_SCHEMA" not in env else None
    configs = dict(project.target_configs)
    configs["dev"] = {"type": "snowflake", "schema": "ml_dev", **settings}
    object.__setattr__(project, "target_configs", configs)
    return resolve_target(project, "dev")


def test_schema_suffix_and_raw_from(project_copy, monkeypatch):
    target = snowflake(project_copy, monkeypatch, {"schema_suffix": "user", "raw_from": "ml_prod"}, ML_USER="frank.l")
    assert ingest.dev_schemas(target) == ("FRANK_L", "ML_PROD")
    assert ingest.raw_schema(target, "exchange_rates") == "ML_DEV_FRANK_L_RAW_EXCHANGE_RATES"
    assert ingest.raw_schema(target, "exchange_rates", reading=True) == "ML_PROD_RAW_EXCHANGE_RATES"
    assert ingest.raw_schema(target, "exchange_rates", dev=True) == "ML_DEV_FRANK_L_RAW_EXCHANGE_RATES__ML_DEV"
    assert target.raw_location("exchange_rates") == ("ANALYTICS", "ML_DEV_FRANK_L_RAW_EXCHANGE_RATES")  # one rule
    assert target.raw_location("exchange_rates", reading=True) == ("ANALYTICS", "ML_PROD_RAW_EXCHANGE_RATES")
    data = __import__("metric_layer.rawstore", fromlist=["SourceData"]).SourceData({"rates": 1})
    assert ingest._source_entry(target, "exchange_rates", data)["schema"] == "ML_PROD_RAW_EXCHANGE_RATES"
    with pytest.raises(ProjectError, match=r"^This target reads raw data from ML_PROD \(raw_from in ml\.yml\), so ml "
                                           r"ingest would change another environment's data\. Ingest there, or try "
                                           r"the source with --dev\.$"):
        ingest.check_options(project_copy, target, ["exchange_rates"])
    ingest.check_options(project_copy, target, ["exchange_rates"], dev=True)  # --dev may
    from metric_layer import rawstore

    monkeypatch.setattr(rawstore, "require_snowflake_extra", lambda: None)
    monkeypatch.setattr(ingest, "check_profile", lambda project, target: None)
    monkeypatch.setattr(ingest, "_child_list", lambda project, target, names: {})
    with pytest.raises(ProjectError, match=r"^exchange_rates has no data in ML_PROD_RAW_EXCHANGE_RATES yet\. Ingest it "
                                           r"in the environment that owns ML_PROD\.$"):
        ingest.prepare_for_build(project_copy, target, say=lambda line: None)
    # Any SNOWFLAKE_SCHEMA turns both off: they never reach a cloud environment.
    target = snowflake(project_copy, monkeypatch, {"schema_suffix": "user", "raw_from": "ml_prod"},
                       SNOWFLAKE_SCHEMA="ml_ci", ML_USER="frank")
    assert ingest.dev_schemas(target) == (None, None)
    assert ingest.raw_schema(target, "exchange_rates", reading=True) == "ML_CI_RAW_EXCHANGE_RATES"


# ---- what the review found (each fails on a487e66) -----------------------------------------------


def test_a_source_with_dynamic_table_names_still_loads(project_copy, http):
    write(project_copy.ingestion / "events.py", '''
        import dlt

        @dlt.resource(name="events", table_name=lambda row: row["kind"], write_disposition="append")
        def events():
            yield [{"kind": "push", "id": 1}, {"kind": "pull", "id": 2}]
    ''')
    results = ingest.ingest(project_copy, project_copy.target(), ["events"], say=lambda line: None)
    assert results[0].ok, results[0].error
    assert set(results[0].tables) == {"push", "pull"}


TIMESTAMPS = '''
    import dlt

    @dlt.resource(name="events", primary_key="id", write_disposition="merge")
    def events(seen=dlt.sources.incremental("seen", initial_value={example!r}{extra})):
        yield [{{"id": n, "seen": value}} for n, value in enumerate({rows!r})]
'''


def backfilled(project, monkeypatch, http, example, rows, zone="UTC", extra="", first="2025-01-02", last="2025-01-02"):
    write(project.ingestion / "events.py", TIMESTAMPS.format(example=example, rows=rows, extra=extra))
    monkeypatch.setenv("ML_TIMEZONE", zone)
    results = ingest.ingest(project, project.target(), ["events"], start=date.fromisoformat(first),
                            end=date.fromisoformat(last), say=lambda line: None)
    assert results[0].ok, results[0].error
    return sorted(value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if isinstance(value, datetime)
                  else str(value) for value, in raw_rows(project, "select seen from events.events"))


def test_timestamp_cursors_take_the_range_in_the_project_zone(project_copy, monkeypatch, http):
    rows = ["2025-01-02T03:00:00Z", "2025-01-03T02:00:00Z", "2025-01-03T06:00:00Z"]  # 1 Jan 22:00, 2 Jan 21:00, 3 Jan in NY
    loaded = backfilled(project_copy, monkeypatch, http, "2024-12-01T00:00:00Z", rows, zone="America/New_York")
    assert loaded == ["2025-01-03 02:00:00"]


def test_space_separated_timestamps(project_copy, monkeypatch, http):
    rows = ["2025-01-01 10:00:00", "2025-01-02 10:00:00", "2025-01-03 10:00:00"]
    loaded = backfilled(project_copy, monkeypatch, http, "2024-12-01 00:00:00", rows)
    assert loaded == ["2025-01-02 10:00:00"]


@pytest.mark.parametrize("extra", [', range_start="open"', ', range_end="closed"'])
def test_a_backfill_includes_both_days_whatever_the_resource_declares(project_copy, monkeypatch, http, extra):
    rows = ["2025-01-01", "2025-01-02", "2025-01-03", "2025-01-04"]
    loaded = backfilled(project_copy, monkeypatch, http, "2024-12-01", rows, extra=extra, last="2025-01-03")
    assert loaded == ["2025-01-02", "2025-01-03"]


def test_start_applies_to_the_first_daily_load_after_a_backfill(project_copy, http):
    settings = project_copy.ingestion / "exchange_rates.yml"
    settings.write_text(settings.read_text(encoding="utf-8").replace("start: -400d", "start: 2024-06-01"),
                        encoding="utf-8")
    http.answer(rates("2025-01-01"))
    lines: list[str] = []
    ingest.ingest(project_copy, project_copy.target(), ["exchange_rates"], start=date(2025, 1, 1),
                  end=date(2025, 1, 3), say=lines.append)
    assert " rows loaded, replacing the offline sample · " in lines[0]
    http.answer(rates("2026-12-18"))
    lines = []
    ingest.ingest(project_copy, project_copy.target(), say=lines.append)
    assert http.calls() == [{"base": "USD", "from": "2024-06-01"}]  # a backfill keeps no state: still the first load
    assert not any("start applies only" in line for line in lines)


@pytest.mark.parametrize("cursor, window, message", [
    ('dlt.sources.incremental("id", initial_value=0)', "3d",
     "shop.events counts with a number, so a lookback in days or hours doesn't apply."),
    ('dlt.sources.incremental("day", initial_value="2025-01-01")', "12h",
     "shop.events loads by day, so its lookback is in days, like 3d."),
])
def test_lookbacks_a_cursor_cant_take(project_copy, http, cursor, window, message):
    write(project_copy.ingestion / "shop.py", f'''
        import dlt

        @dlt.resource(name="events", primary_key="id", write_disposition="merge")
        def events(c={cursor}):
            yield [{{"id": 1, "day": "2025-01-02"}}]
    ''')
    with pytest.raises(ProjectError) as failure:
        ingest.ingest(project_copy, project_copy.target(), ["shop"], lookback=window)
    assert str(failure.value).splitlines()[0] == message


def test_child_resources_follow_their_parent(project_copy, http):
    write(project_copy.ingestion / "shop.py", '''
        import dlt

        @dlt.source
        def shop():
            @dlt.resource(name="orders", primary_key="id", write_disposition="merge")
            def orders(day=dlt.sources.incremental("day", initial_value="2025-01-01")):
                yield [{"id": 1, "day": "2025-01-02"}]

            @dlt.transformer(data_from=orders, name="items", primary_key="id", write_disposition="merge")
            def items(page):
                yield [{"id": order["id"], "sku": "a"} for order in page]

            return orders, items
    ''')
    results = ingest.ingest(project_copy, project_copy.target(), ["shop"], start=date(2025, 1, 2),
                            end=date(2025, 1, 2), say=lambda line: None)
    assert results[0].ok, results[0].error


def test_build_json_says_a_source_cant_be_backfilled(project_copy, http):
    from metric_layer.build import build

    write(project_copy.ingestion / "plain.py", '''
        import dlt

        @dlt.resource(name="items", write_disposition="replace")
        def items():
            yield [{"id": 1}]
    ''')
    http.answer(rates("2026-12-18"))
    ingest.ingest(project_copy, project_copy.target(), say=lambda line: None)
    entries = {entry["source"]: entry for entry in build(project_copy, say=lambda line: None)["ingestion"]}
    assert entries["plain"]["backfill"] is False and entries["exchange_rates"]["backfill"] is True


def test_a_user_suffix_is_a_clean_name(project_copy, monkeypatch):
    target = snowflake(project_copy, monkeypatch, {"schema_suffix": "user"}, ML_USER="__frank..l_")
    assert ingest.raw_schema(target, "exchange_rates") == "ML_DEV_FRANK_L_RAW_EXCHANGE_RATES"


def test_a_failing_child_resource_names_its_own_error(project_copy, http):
    write(project_copy.ingestion / "shop.py", '''
        import dlt

        @dlt.source
        def shop():
            @dlt.resource(name="orders")
            def orders():
                yield [{"id": 1}]

            @dlt.transformer(data_from=orders, name="items")
            def items(page):
                yield [{"id": page["id"]}]

            return orders, items
    ''')
    results = ingest.ingest(project_copy, project_copy.target(), ["shop"], say=lambda line: None)
    assert "list indices must be integers" in results[0].error and "StopIteration" not in results[0].error


def test_snowflake_says_when_a_failed_load_kept_its_rows(project_copy, monkeypatch):
    def result(**report):
        return ingest.SourceResult("exchange_rates", False, {}, False, 1.0, "x", report=report)

    target = snowflake(project_copy, monkeypatch, {})
    schema = ingest.raw_schema(target, "exchange_rates")
    assert ingest._nothing_changed(project_copy, target, [result(kind="check", landed=True)]) == (
        f"The new rows are already in {schema} because all-or-nothing Snowflake ingests aren't built yet in this "
        "branch; fix the source and ingest again.")
    assert ingest._nothing_changed(project_copy, target, [result(kind="source")]) == ingest.NOTHING_CHANGED
    target = snowflake(project_copy, monkeypatch, {"atomic": False})
    assert "because atomic is off;" in ingest._nothing_changed(project_copy, target, [result(kind="settings", landed=True)])


def test_snowflake_keeps_the_last_loads_facts_in_its_raw_schema(project_copy, monkeypatch, tmp_path):
    import dlt

    from metric_layer import rawstore

    pipeline = dlt.pipeline(pipeline_name="facts", destination=dlt.destinations.duckdb((tmp_path / "f.duckdb").as_posix()),
                            dataset_name="raw_facts", pipelines_dir=(tmp_path / "pipes").as_posix())
    pipeline.run([{"id": 1}], table_name="items")
    assert ingest._snowflake_facts(pipeline) == {}  # none yet
    facts = {"source": "exchange_rates", "backfill": True, "lookback_days": 3,
             "checks": {"passed": 4, "warned": 1, "warnings": ["rates: 0 new rows (min_new_rows 1)"]},
             "freshness": None, "start": "-400d"}
    ingest._record_snowflake(pipeline, {"source": "exchange_rates", "backfill": False})
    ingest._record_snowflake(pipeline, facts)  # the last load's facts replace the ones before
    assert ingest._snowflake_facts(pipeline) == facts

    target = snowflake(project_copy, monkeypatch, {})
    monkeypatch.setattr(rawstore, "require_snowflake_extra", lambda: None)
    monkeypatch.setattr(ingest, "_child_list", lambda project, target, names: {
        "exchange_rates": {"tables": {"rates": 10}, "loaded_at": 1766000000.0, "facts": facts}})
    ingest.inventory(project_copy, target)
    [entry] = ingest.build_info(project_copy, target)
    assert (entry["backfill"], entry["lookback_days"], entry["checks"]) == (True, 3, facts["checks"])


def test_ml_ingest_names_its_snowflake_target(project_copy, monkeypatch, capsys):
    from argparse import Namespace

    from metric_layer.targets import describe

    target = snowflake(project_copy, monkeypatch, {}, SNOWFLAKE_READER_USER="ML_READER")
    monkeypatch.setattr("metric_layer.project.find_project", lambda *a, **k: project_copy)
    monkeypatch.setattr(ingest, "ingest", lambda *a, **k: [])
    ingest.run(Namespace(target="dev", sources=["exchange_rates"], full_refresh=False, start=None, end=None,
                         lookback=None, dev=False, keep=False))
    lines = capsys.readouterr().out.splitlines()
    heading = next(n for n, line in enumerate(lines) if line.startswith("  Ingesting into "))
    assert lines[heading + 1:heading + 3] == ["", f"  {describe(target, reader=True)}"]
    assert " as ML_READER (" in lines[heading + 2]  # 2.1: ml ingest prints the reader's line


def test_sources_yml_freshness_on_loaded_at(project_copy, monkeypatch):
    from metric_layer import rawstore
    from metric_layer.ingest_settings import parse

    rule = parse("freshness: {column: loaded_at, warn_after: 12h}\n", "exchange_rates", "ingestion/exchange_rates.yml",
                 date(2026, 12, 18)).freshness
    data = rawstore.SourceData({"rates": 1})
    entry = ingest._source_entry(project_copy.target(), "exchange_rates", data, rule)
    assert entry["freshness"] == {"warn_after": {"count": 12, "period": "hour"}} and "loaded_at_field" not in entry
    assert entry["loaded_at_query"] == "select max(inserted_at) from raw.exchange_rates._dlt_loads where status = 0"
    target = snowflake(project_copy, monkeypatch, {})
    entry = ingest._source_entry(target, "exchange_rates", data, rule)
    assert entry["loaded_at_query"] == ("select max(inserted_at) from ANALYTICS.ML_DEV_RAW_EXCHANGE_RATES._DLT_LOADS "
                                        "where status = 0")
