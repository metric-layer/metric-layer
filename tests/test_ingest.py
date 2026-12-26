"""Ingestion with dlt (contract 2.2, track P3; 7.2's P3 row).

Every test runs offline. `ml ingest` runs dlt in a child process, so HTTP is
mocked inside the child: a sitecustomize module (on PYTHONPATH, active only when
ML_TEST_HTTP names a routes file) starts `responses` with those routes and blocks
every socket that isn't local, recording any attempt. HOME is a temporary folder,
so a write to ~/.dlt would show.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import textwrap
import time
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb
import pytest
import yaml

from metric_layer import ingest, rawstore
from metric_layer.build import build
from metric_layer.files import ProjectError, UsageError
from metric_layer.project import load_project
from metric_layer.scaffold import create_project

API = "https://api.frankfurter.dev/v2/providers/ecb/rates"

SITECUSTOMIZE = '''
import json, os, socket

_routes = os.environ.get("ML_TEST_HTTP")
if _routes:
    _calls = os.environ["ML_TEST_HTTP_CALLS"]

    def _note(entry):  # written at once: the child ends with os._exit, which runs no atexit
        with open(_calls, "a", encoding="utf-8") as out:
            out.write(json.dumps(entry) + "\\n")

    _connect = socket.socket.connect
    _getaddrinfo = socket.getaddrinfo

    def _guarded(self, address):
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1", "localhost") and not isinstance(address, str):
            _note({"blocked": str(host)})
            raise OSError("network blocked in tests: " + str(host))
        return _connect(self, address)

    def _no_dns(host, *args, **kwargs):
        if host not in ("127.0.0.1", "::1", "localhost"):
            _note({"blocked": str(host)})
            raise OSError("network blocked in tests: " + str(host))
        return _getaddrinfo(host, *args, **kwargs)

    socket.socket.connect = _guarded
    socket.getaddrinfo = _no_dns

    import responses

    def _answer(route):
        def callback(request):
            _note({"url": request.url})
            body = json.dumps(route.get("json")) if route.get("json") is not None else ""
            return route.get("status", 200), {"Content-Type": "application/json"}, body
        return callback

    _mock = responses.RequestsMock(assert_all_requests_are_fired=False)
    with open(_routes, encoding="utf-8") as _file:
        for _route in json.load(_file):
            _mock.add_callback("GET", _route["url"], callback=_answer(_route))
    _mock.start()
'''


class Http:
    """Routes for the child's mocked HTTP, and what it asked for."""

    def __init__(self, folder: Path):
        self.routes = folder / "routes.json"
        self.calls_file = folder / "calls.jsonl"
        self.set([])

    def set(self, routes: list[dict]) -> None:
        self.routes.write_text(json.dumps(routes), encoding="utf-8")
        self.calls_file.write_text("", encoding="utf-8")

    def answer(self, rows: list[dict] | None = None, status: int = 200) -> None:
        self.set([{"url": API, "status": status, "json": rows if status == 200 else {"message": "unavailable"}}])

    def lines(self) -> list[dict]:
        return [json.loads(line) for line in self.calls_file.read_text(encoding="utf-8").splitlines() if line]

    def calls(self) -> list[dict[str, str]]:
        """The query of each request, as {name: value}."""
        found = []
        for line in self.lines():
            if "url" in line:
                query = parse_qs(urlsplit(line["url"]).query)
                found.append({key: values[0] for key, values in query.items()})
        return found

    def blocked(self) -> list[str]:
        return [line["blocked"] for line in self.lines() if "blocked" in line]


@pytest.fixture
def http(tmp_path, monkeypatch) -> Http:
    folder = tmp_path / "http"
    (folder / "site").mkdir(parents=True)
    (folder / "site" / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
    mock = Http(folder)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(folder / "site"), os.environ.get("PYTHONPATH")])))
    monkeypatch.setenv("ML_TEST_HTTP", str(mock.routes))
    monkeypatch.setenv("ML_TEST_HTTP_CALLS", str(mock.calls_file))
    monkeypatch.setenv("RUNTIME__REQUEST_MAX_ATTEMPTS", "1")  # dlt retries 5 times by default
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    mock.home = home
    return mock


def rates(*days: str, quotes=("EUR", "GBP", "USD")) -> list[dict]:
    return [{"date": d, "base": "USD", "quote": q, "rate": 1.0 if q == "USD" else 0.9} for d in days for q in quotes]


def raw_rows(project, sql: str) -> list[tuple]:
    with duckdb.connect(str(project.data / "raw.duckdb"), read_only=True) as connection:
        return connection.execute(sql).fetchall()


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def first_day() -> str:
    """Where a first load starts: the template's ingestion/exchange_rates.yml says
    start: -400d, counted from the project's today (ML_TODAY, 2026-12-18)."""
    return (date(2026, 12, 18) - timedelta(days=400)).isoformat()


def looked_back(day: str, days: int = 3) -> str:
    """A later load re-reads the template's lookback: 3d before its last day (D22.4)."""
    return (date.fromisoformat(day) - timedelta(days=days)).isoformat()


# ---- the first build: offline, on the sample ----------------------------------------


def test_the_first_build_loads_the_sample_offline(tmp_path, monkeypatch):
    blocked = []

    def refuse(self, address):
        blocked.append(address)
        raise OSError("network blocked in tests")

    monkeypatch.setattr("socket.socket.connect", refuse)
    project = load_project(create_project(tmp_path / "demo"))
    lines: list[str] = []
    info = build(project, say=lines.append)
    assert lines[:2] == [
        "  · exchange_rates has no data yet, so this build uses its offline sample.",
        "    Run ml ingest for the European Central Bank's latest rates.",
    ]
    assert sum("✓" in line for line in lines) == 4 and blocked == []  # the fourth: the template's export
    assert info["ingestion"] == [
        {"source": "exchange_rates", "sample": True, "loaded_at": info["ingestion"][0]["loaded_at"],
         "tables": {"rates": info["ingestion"][0]["tables"]["rates"]},
         # D22.8: a sample isn't a load yet, so only the settings speak (ingestion/exchange_rates.yml)
         "backfill": False, "lookback_days": 3, "checks": {"passed": 0, "warned": 0, "warnings": []},
         "freshness": {"column": "date", "newest": None, "warn_after": "4d", "error_after": "7d"}}
    ]
    sample = project.ingestion / "samples" / "exchange_rates" / "rates.csv"
    assert info["ingestion"][0]["tables"]["rates"] == len(sample.read_text(encoding="utf-8").splitlines()) - 1
    assert raw_rows(project, "select source, table_name from _ml.samples") == [("exchange_rates", "rates")]
    assert raw_rows(project, "select typeof(date), typeof(rate) from exchange_rates.rates limit 1") == [("DATE", "DOUBLE")]
    generated = (project.pipeline / "models" / "ingestion" / "_sources.yml").read_text(encoding="utf-8")
    assert generated.startswith("# Written by ml build from the ingested data. Edit ingestion/, not this file.\n")
    assert yaml.safe_load(generated) == {"version": 2, "sources": [{
        "name": "exchange_rates", "database": "raw", "schema": "exchange_rates",
        "config": {  # beside the name, dbt 2 refuses them
            "meta": {"ml_ingestion": True, "sample": True},
            "freshness": {"warn_after": {"count": 4, "period": "day"}, "error_after": {"count": 7, "period": "day"}},
            "loaded_at_field": "to_timestamp(epoch(date))"},
        "tables": [{"name": "rates"}]}]}
    # A second build finds data and says nothing about samples.
    again: list[str] = []
    build(project, say=again.append)
    assert len(again) == 4 and all("✓" in line for line in again)


def test_a_source_with_no_data_and_no_sample_stops_the_build(project_copy):
    shutil.rmtree(project_copy.ingestion / "samples")
    (project_copy.data / "raw.duckdb").unlink()
    with pytest.raises(ProjectError) as failure:
        build(project_copy, say=lambda line: None)
    assert str(failure.value).splitlines() == [
        "exchange_rates has no data yet. Run ml ingest exchange_rates first (it needs the network).",
        "Nothing was changed.",
    ]


def test_the_fx_metrics(project):
    """spend_converted defaults to USD, where it equals spend; exchange_rate to EUR."""
    from metric_layer.engine import Engine
    from metric_layer.warehouse import DuckDbWarehouse

    engine = Engine(project.manifest, DuckDbWarehouse(project.warehouse))
    both = engine.query(["spend", "spend_converted"], [])
    assert both["spend"].iloc[0] == pytest.approx(both["spend_converted"].iloc[0])
    by_currency = engine.query(["spend_converted", "exchange_rate"], ["currency__code"])
    rows = {row.currency__code: row for row in by_currency.itertuples()}
    assert set(rows) == {"AUD", "CAD", "EUR", "GBP", "JPY", "USD"}
    assert rows["USD"].exchange_rate == pytest.approx(1.0)
    assert rows["USD"].spend_converted == pytest.approx(both["spend"].iloc[0])
    assert 0.5 < rows["EUR"].exchange_rate < 1.5 and rows["JPY"].exchange_rate > 50
    assert engine.metrics["exchange_rate"].one_of == {"dimension": "currency__code", "default": "EUR"}


def test_rates_carry_forward_over_weekends_with_no_limit(project):
    with duckdb.connect(str(project.warehouse), read_only=True) as connection:
        last_rate = connection.execute("select max(rate_date) from fct_exchange_rates").fetchone()[0]
        days = connection.execute(
            "select date, rate_date from fct_exchange_rates where currency = 'EUR' order by date"
        ).fetchall()
        counts = connection.execute("select count(distinct currency), count(*) from fct_exchange_rates").fetchone()
    assert days[-1][0] == date(2026, 12, 18)  # through today, from the sample's first day
    assert all(day >= rate_day for day, rate_day in days)
    gaps = [(day - rate_day).days for day, rate_day in days]
    assert max(gaps) >= 2  # a weekend used Friday's rate
    assert last_rate == max(rate_day for _, rate_day in days)
    assert counts[1] == counts[0] * len(days)  # one row per day and currency


# ---- ml ingest ------------------------------------------------------------------------


def test_the_first_live_ingest_replaces_the_sample(project_copy, http):
    before = raw_rows(project_copy, "select count(*) from exchange_rates.rates")[0][0]
    http.answer(rates("2026-12-16", "2026-12-17", "2026-12-18"))
    lines: list[str] = []
    results = ingest.ingest(project_copy, project_copy.target(), say=lines.append)
    assert [r.ok for r in results] == [True] and results[0].replaced_sample
    assert results[0].tables == {"rates": {"new": 9, "total": 9}}
    assert len(lines) == 1 and lines[0].startswith("  ✓ exchange_rates   rates: 9 rows, replacing the offline sample · ")
    assert before > 9
    assert raw_rows(project_copy, "select count(*) from exchange_rates.rates") == [(9,)]
    assert raw_rows(project_copy, "select count(*) from _ml.samples") == [(0,)]
    assert http.calls() == [{"base": "USD", "from": first_day()}]
    assert http.blocked() == [] and not any(http.home.rglob("*"))  # no telemetry, no ~/.dlt
    # The next build declares live data, and build.json says so.
    info = build(project_copy, say=lambda line: None)
    assert info["ingestion"][0]["sample"] is False and info["ingestion"][0]["tables"] == {"rates": 9}
    generated = yaml.safe_load((project_copy.pipeline / "models/ingestion/_sources.yml").read_text(encoding="utf-8"))
    assert generated["sources"][0]["config"]["meta"] == {"ml_ingestion": True, "sample": False}


def test_an_incremental_run_asks_only_for_new_days(project_copy, http):
    http.answer(rates("2026-12-16", "2026-12-17"))
    ingest.ingest(project_copy, project_copy.target(), say=lambda line: None)
    http.answer(rates("2026-12-17", "2026-12-18"))  # the last day comes back, and is dropped
    lines: list[str] = []
    results = ingest.ingest(project_copy, project_copy.target(), say=lines.append)
    assert http.calls() == [{"base": "USD", "from": looked_back("2026-12-17")}]
    assert results[0].tables == {"rates": {"new": 3, "total": 9}} and not results[0].replaced_sample
    assert lines[0].startswith("  ✓ exchange_rates   rates: 3 new rows, 9 in all · ")


def test_dlts_working_folder_is_wiped_before_each_run(project_copy, http):
    """A kept working folder outranks the raw store and skips days for good (the spike)."""
    http.answer(rates("2026-12-16"))
    ingest.ingest(project_copy, project_copy.target(), say=lambda line: None)
    folder = project_copy.data / "dlt" / "pipelines" / "exchange_rates"
    assert folder.is_dir()
    planted = folder / "planted.txt"
    planted.write_text("stale", encoding="utf-8")
    state = folder / "state.json"
    if state.exists():
        state.write_text(state.read_text(encoding="utf-8").replace("2026-12-16", "2027-06-30"), encoding="utf-8")
    http.answer(rates("2026-12-17"))
    ingest.ingest(project_copy, project_copy.target(), say=lambda line: None)
    assert not planted.exists()
    assert http.calls() == [{"base": "USD", "from": looked_back("2026-12-16")}]  # the raw store's, not the planted state
    assert raw_rows(project_copy, "select count(*) from exchange_rates.rates") == [(6,)]


def test_a_503_changes_nothing(project_copy, http, capsys, monkeypatch):
    http.answer(rates("2026-12-16"))
    ingest.ingest(project_copy, project_copy.target(), say=lambda line: None)
    raw = project_copy.data / "raw.duckdb"
    before = digest(raw)
    http.answer(status=503)
    lines: list[str] = []
    results = ingest.ingest(project_copy, project_copy.target(), say=lines.append)
    assert [(r.ok, r.error) for r in results] == [
        (False, "the API answered 503 Service Unavailable (api.frankfurter.dev)")
    ]
    assert lines == ["  ✗ exchange_rates   the API answered 503 Service Unavailable (api.frankfurter.dev)"]
    assert digest(raw) == before
    assert not list(rawstore.building_folder(project_copy.target()).glob("raw-*"))  # no copy left behind
    # Through the command: exit 1, and the last line says what the raw store still holds.
    from metric_layer.cli import main

    monkeypatch.chdir(project_copy.root)
    assert main(["ingest"]) == 1
    captured = capsys.readouterr()
    assert "  Ingesting into data/raw.duckdb (local · duckdb)" in captured.out
    assert "✗ exchange_rates   the API answered 503 Service Unavailable (api.frankfurter.dev)" in captured.out
    assert "Nothing was changed: data/raw.duckdb still has the data from " in captured.err
    assert digest(raw) == before


def test_a_failed_first_run_leaves_no_empty_store(tmp_path, http):
    root = create_project(tmp_path / "fresh")
    project = load_project(root)
    http.answer(status=503)
    results = ingest.ingest(project, project.target(), say=lambda line: None)
    assert not results[0].ok
    assert not (project.data / "raw.duckdb").exists()


def test_full_refresh_loads_from_scratch(project_copy, http):
    http.answer(rates("2026-12-16", "2026-12-17"))
    ingest.ingest(project_copy, project_copy.target(), say=lambda line: None)
    http.answer(rates("2026-12-18"))
    results = ingest.ingest(project_copy, project_copy.target(), full_refresh=True, say=lambda line: None)
    assert http.calls() == [{"base": "USD", "from": first_day()}]
    assert results[0].tables == {"rates": {"new": 3, "total": 3}}
    assert raw_rows(project_copy, "select distinct date from exchange_rates.rates") == [(date(2026, 12, 18),)]


def test_a_source_that_raises_shows_the_tail_of_its_output(project_copy, http):
    (project_copy.ingestion / "broken.py").write_text(textwrap.dedent('''
        import dlt

        @dlt.resource(name="things")
        def things():
            print("about to fail")
            payload = {}
            yield payload["rates"]
    '''), encoding="utf-8")
    raw = project_copy.data / "raw.duckdb"
    before = digest(raw)
    lines: list[str] = []
    results = ingest.ingest(project_copy, project_copy.target(), ["broken"], say=lines.append)
    assert not results[0].ok
    assert lines[0] == "  ✗ broken   ingestion/broken.py failed: KeyError: 'rates'"
    tail = lines[1:]
    assert 1 <= len(tail) <= ingest.TAIL_LINES and all(line.startswith("      ") for line in tail)
    assert tail[-1].strip() == "KeyError: 'rates'"
    assert any('broken.py", line 8, in things' in line for line in tail)
    assert any("about to fail" in line for line in tail)  # what the source printed is in the log
    assert digest(raw) == before


def test_messages_before_anything_runs(project_copy, http, tmp_path):
    target = project_copy.target()
    with pytest.raises(ProjectError, match=r"^No source named exchange_rate in ingestion/\. Did you mean exchange_rates\?$"):
        ingest.ingest(project_copy, target, ["exchange_rate"])

    (project_copy.ingestion / "keyed.py").write_text(textwrap.dedent('''
        import dlt

        @dlt.source
        def keyed(api_key: str = dlt.secrets.value):
            @dlt.resource
            def items():
                yield [{"id": 1}]
            return items
    '''), encoding="utf-8")
    raw = project_copy.data / "raw.duckdb"
    before = digest(raw)
    with pytest.raises(ProjectError) as failure:
        ingest.ingest(project_copy, target, ["exchange_rates", "keyed"])
    assert str(failure.value).splitlines() == [
        "keyed needs api_key. Set SOURCES__KEYED__API_KEY, or add it to .dlt/secrets.toml.",
        "Nothing was changed.",
    ]
    assert http.calls() == []  # exchange_rates didn't run either
    assert digest(raw) == before

    (project_copy.ingestion / "keyed.py").unlink()
    (project_copy.ingestion / "helpers.py").write_text("def shared():\n    return 1\n", encoding="utf-8")
    with pytest.raises(ProjectError) as failure:
        ingest.ingest(project_copy, target)
    assert str(failure.value).splitlines()[0] == (
        "ingestion/helpers.py has no dlt source. Name helper files with a leading _ (like _helpers.py) so ml skips them."
    )
    (project_copy.ingestion / "helpers.py").rename(project_copy.ingestion / "_helpers.py")
    assert [s.name for s in ingest.find_sources(project_copy)] == ["exchange_rates"]

    (project_copy.ingestion / "two.py").write_text(textwrap.dedent('''
        import dlt

        @dlt.resource
        def first():
            yield [1]

        @dlt.resource
        def second():
            yield [2]
    '''), encoding="utf-8")
    with pytest.raises(ProjectError, match=r"ingestion/two\.py defines 2 dlt sources \(first, second\)\. Keep one per file"):
        ingest.ingest(project_copy, target, ["two"])
    (project_copy.ingestion / "two.py").unlink()

    for bad in ("Rates.py", "raw.py", "snapshots.py", "pg_rates.py", "rates_staging.py", "x" * 41 + ".py"):
        (project_copy.ingestion / bad).write_text("", encoding="utf-8")
        with pytest.raises(ProjectError, match="can't be a source. Source names are the file's name"):
            ingest.find_sources(project_copy)
        (project_copy.ingestion / bad).unlink()

    shutil.move(project_copy.ingestion, tmp_path / "moved")
    with pytest.raises(ProjectError, match=r"^No ingestion/ folder\. Add one with a dlt source, like ingestion/my_api\.py\. See docs/ingestion\.md\.$"):
        ingest.ingest(project_copy, target)


def test_secrets_and_settings_come_from_dlt_files_and_variables(project_copy, http, monkeypatch):
    (project_copy.ingestion / "keyed.py").write_text(textwrap.dedent('''
        import dlt

        @dlt.source
        def keyed(api_key: str = dlt.secrets.value, label: str = "plain"):
            @dlt.resource(name="items")
            def items():
                yield [{"id": 1, "key": api_key, "label": label}]
            return items
    '''), encoding="utf-8")
    dlt_folder = project_copy.root / ".dlt"
    dlt_folder.mkdir()
    (dlt_folder / "secrets.toml").write_text('[sources.keyed]\napi_key = "from-file"\n', encoding="utf-8")
    (dlt_folder / "config.toml").write_text('[sources.keyed]\nlabel = "from-config"\n', encoding="utf-8")
    ingest.ingest(project_copy, project_copy.target(), ["keyed"], say=lambda line: None)
    assert raw_rows(project_copy, "select key, label from keyed.items") == [("from-file", "from-config")]
    monkeypatch.setenv("SOURCES__KEYED__LABEL", "from-variable")  # the variables win
    ingest.ingest(project_copy, project_copy.target(), ["keyed"], full_refresh=True, say=lambda line: None)
    assert raw_rows(project_copy, "select key, label from keyed.items") == [("from-file", "from-variable")]


def test_ml_ingest_fails_fast_while_another_process_holds_the_lock(project_copy, http):
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import os, sys, time\n"
         "from metric_layer.project import load_project\n"
         "from metric_layer.lock import project_lock\n"
         "with project_lock(load_project(sys.argv[1]), 'ml build'):\n"
         "    print('held', os.getpid(), flush=True)\n"
         "    time.sleep(60)\n",
         str(project_copy.root)],
        stdout=subprocess.PIPE, text=True, encoding="utf-8",
    )
    try:
        held, pid = holder.stdout.readline().split()  # the interpreter's pid: on Windows a venv's python.exe starts it
        assert held == "held"
        started = time.monotonic()
        done = subprocess.run([sys.executable, "-m", "metric_layer", "ingest"], cwd=project_copy.root,
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert time.monotonic() - started < 20
    finally:
        holder.kill()
        holder.wait()
    assert done.returncode == 1
    assert f"ml build is running in this project (since " in done.stderr
    assert f", pid {pid}). Try again when it finishes." in done.stderr
    assert http.calls() == []




def test_the_child_environment():
    project = load_project(create_project_cached())
    env = ingest.child_env(project, {"SOURCES__X__Y": "1", "RUNTIME__DLTHUB_TELEMETRY": "true", "PATH": "/bin"})
    assert env["RUNTIME__DLTHUB_TELEMETRY"] == "false"
    assert env["DLT_DATA_DIR"] == (project.data / "dlt").as_posix()
    assert env["DLT_PROJECT_DIR"] == project.root.as_posix()
    assert env["RUNTIME__LOG_LEVEL"] == "WARNING" and env["SOURCES__X__Y"] == "1"
    assert env["PYTHONUTF8"] == "1"


_cached: list[Path] = []


def create_project_cached() -> Path:
    if not _cached:
        import tempfile

        _cached.append(create_project(Path(tempfile.mkdtemp()) / "plain"))
    return _cached[0]


# ---- what ml build checks and writes --------------------------------------------------


def test_a_view_over_raw_data_is_refused(project_copy):
    model = project_copy.pipeline / "models" / "fct_exchange_rates.sql"
    original = model.read_text(encoding="utf-8")
    model.write_text("{{ config(materialized='view') }}\n" + original, encoding="utf-8")
    warehouse = digest(project_copy.warehouse)
    with pytest.raises(ProjectError) as failure:
        build(project_copy, say=lambda line: None)
    assert str(failure.value).splitlines() == [
        "pipeline/models/fct_exchange_rates.sql reads the ingested source exchange_rates but is a view.",
        "Make it a table, for example with {{ config(materialized='table') }}: "
        "dashboards read the warehouse without data/raw.duckdb.",
        "Nothing was changed.",
    ]
    assert digest(project_copy.warehouse) == warehouse


def manifest(**nodes) -> dict:
    """A dbt manifest: models given as name=(materialized, [parents]); parents name
    models, or source:<name>, or snapshot:<name> (stored in raw)."""
    result = {"nodes": {}, "sources": {
        "source.pipeline.exchange_rates.rates": {"source_name": "exchange_rates", "database": "raw",
                                                 "meta": {"ml_ingestion": True}},
        "source.pipeline.shop.orders": {"source_name": "shop", "database": "warehouse", "meta": {}},
    }}

    def key(parent: str) -> str:
        if parent.startswith("source:"):
            return {"exchange_rates": "source.pipeline.exchange_rates.rates", "shop": "source.pipeline.shop.orders"}[parent[7:]]
        if parent.startswith("snapshot:"):
            return f"snapshot.pipeline.{parent[9:]}"
        return f"model.pipeline.{parent}"

    for name, (materialized, parents) in nodes.items():
        result["nodes"][f"model.pipeline.{name}"] = {
            "resource_type": "model", "name": name, "original_file_path": f"models/{name}.sql",
            "config": {"materialized": materialized}, "depends_on": {"nodes": [key(p) for p in parents]},
        }
    result["nodes"]["snapshot.pipeline.brands_snapshot"] = {
        "resource_type": "snapshot", "name": "brands_snapshot", "database": "raw", "config": {"materialized": "snapshot"},
        "depends_on": {"nodes": []},
    }
    return result


def test_check_pipeline_follows_views_and_ephemeral_models(project):
    check = ingest.check_pipeline
    target = project.target()
    check(project, target, manifest(fct=("table", ["source:exchange_rates"]), v=("view", ["fct"])))
    check(project, target, manifest(v=("view", ["source:shop"])))
    with pytest.raises(ProjectError, match=r"^pipeline/models/a_top\.sql reads the ingested source exchange_rates "
                                           r"\(through stg, eph\) but is a view\."):
        check(project, target, manifest(eph=("ephemeral", ["source:exchange_rates"]), stg=("view", ["eph"]),
                                        a_top=("view", ["stg"])))
    with pytest.raises(ProjectError, match=r"^pipeline/models/hist\.sql reads the raw snapshot brands_snapshot but is a view\."):
        check(project, target, manifest(hist=("view", ["snapshot:brands_snapshot"])))
    # A table built on an ephemeral model over raw data is fine: it is materialized.
    check(project, target, manifest(eph=("ephemeral", ["source:exchange_rates"]), t=("table", ["eph"])))


def test_generated_sources_belong_to_ml_build(project_copy):
    folder = project_copy.pipeline / "models" / "ingestion"
    mine = folder / "notes.yml"
    mine.write_text("version: 2\n", encoding="utf-8")
    with pytest.raises(ProjectError, match=r"^pipeline/models/ingestion/notes\.yml wasn't written by ml build\. "
                                           r"ml build owns pipeline/models/ingestion/: move your file elsewhere\.$"):
        ingest.write_sources(project_copy, project_copy.target(), {})
    assert mine.exists()
    mine.unlink()
    assert ingest.write_sources(project_copy, project_copy.target(), {}) is None
    assert not folder.exists()  # no source has data: nothing is declared


def snowflake_target(project, monkeypatch, **extra):
    from metric_layer.targets import resolve_target

    values = {"SNOWFLAKE_ACCOUNT": "xy12345", "SNOWFLAKE_USER": "ML_BUILDER", "SNOWFLAKE_ROLE": "ML_BUILDER",
              "SNOWFLAKE_WAREHOUSE": "ML_WH", "SNOWFLAKE_DATABASE": "analytics", "SNOWFLAKE_SCHEMA": "ml_dev",
              "SNOWFLAKE_PASSWORD": "placeholder", "SNOWFLAKE_AUTHENTICATOR": "password", **extra}
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return resolve_target(project, "snowflake")


def test_snowflake_raw_naming_compile_only(project, monkeypatch):
    target = snowflake_target(project, monkeypatch)
    assert target.raw_location("exchange_rates") == ("ANALYTICS", "ML_DEV_RAW_EXCHANGE_RATES")
    data = rawstore.SourceData({"rates": 2580})
    assert ingest._source_entry(target, "exchange_rates", data) == {
        "name": "exchange_rates",
        "database": "ANALYTICS",
        "schema": "ML_DEV_RAW_EXCHANGE_RATES",  # written out: an atomic build's dbt runs under another schema (D23)
        "config": {"meta": {"ml_ingestion": True, "sample": False}},
        "tables": [{"name": "rates"}],
    }
    assert ingest._where(project, target) == "ANALYTICS, one schema per source (ML_DEV_RAW_<SOURCE>)"
    credentials = ingest.snowflake_credentials(target)
    assert credentials == {"host": "xy12345", "username": "ML_BUILDER", "database": "analytics",
                           "warehouse": "ML_WH", "role": "ML_BUILDER", "password": "placeholder"}
    # Snowflake never uses samples: a source with no data stops the build.
    monkeypatch.setattr(ingest, "inventory", lambda project, target, sources=None: {
        s.name: rawstore.SourceData() for s in (sources or ingest.find_sources(project))})
    with pytest.raises(ProjectError, match=r"^exchange_rates has no data yet\. Run ml ingest exchange_rates first"):
        ingest.prepare_for_build(project, target, say=lambda line: None)


@pytest.mark.skipif(rawstore.snowflake_extra_installed(), reason="the snowflake extra is installed here")
def test_snowflake_without_the_extra(project, monkeypatch):
    target = snowflake_target(project, monkeypatch)
    with pytest.raises(ProjectError, match=r"^Snowflake targets need the snowflake extra\. Re-run the installer with ML_EXTRAS=snowflake\.$"):
        ingest.ingest(project, target)


def test_plain_dbt_works_from_the_pipeline_folder(project_copy):
    """The template profile's defaults (../data/warehouse.duckdb and ../data/raw.duckdb,
    relative to pipeline/) let plain dbt run there without ml's variables."""
    dbt = Path(sys.executable).parent / "dbt"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ML_", "DBT_"))}
    done = subprocess.run(
        [str(dbt), "compile", "--select", "fct_exchange_rates", "--profiles-dir", ".", "--target-path", "target-plain",
         "--vars", '{"ml_today": "2026-12-18"}'],
        cwd=project_copy.pipeline, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    compiled = next((project_copy.pipeline / "target-plain").rglob("fct_exchange_rates.sql")).read_text(encoding="utf-8")
    assert '"raw"."exchange_rates"."rates"' in compiled or "raw.exchange_rates.rates" in compiled


def test_samples_must_be_named_after_their_table(project_copy):
    bad = project_copy.ingestion / "samples" / "exchange_rates" / "Rates 2.csv"
    bad.write_text("date\n", encoding="utf-8")
    with pytest.raises(ProjectError, match=r"^ingestion/samples/exchange_rates/Rates 2\.csv can't be a sample table\."):
        ingest.find_sources(project_copy)


def test_the_raw_store_transaction_is_all_or_nothing(project_copy):
    target = project_copy.target()
    raw = target.raw_path
    before = digest(raw)
    with pytest.raises(RuntimeError):
        with rawstore.transaction(project_copy, target) as copy:
            with duckdb.connect(str(copy)) as connection:
                connection.execute("create schema scratch")
            raise RuntimeError("stopped")
    assert digest(raw) == before and not copy.exists()
    with rawstore.transaction(project_copy, target) as copy:
        with duckdb.connect(str(copy)) as connection:
            connection.execute("create schema kept")
    assert raw_rows(project_copy, "select count(*) from information_schema.schemata where schema_name = 'kept'") == [(1,)]


def test_a_profile_without_the_raw_attach_is_refused(project_copy):
    profiles = project_copy.pipeline / "profiles.yml"
    text = profiles.read_text(encoding="utf-8")
    start = text.index("      attach:")
    profiles.write_text(text[:start], encoding="utf-8")
    with pytest.raises(ProjectError) as failure:
        build(project_copy, say=lambda line: None)
    assert str(failure.value).splitlines() == [
        "pipeline/profiles.yml doesn't attach the ingested data, so models can't read ingestion/'s sources. "
        "Add this under outputs: local:",
        "      attach:",
        "        - path: \"{{ env_var('ML_RAW_PATH', '../data/raw.duckdb') }}\"",
        "          alias: raw",
        "          read_only: true",
        "Nothing was changed.",
    ]


# ---- the currencies dashboard and the ECB's attribution --------------------------------------------

ATTRIBUTION = (
    "Exchange rates: European Central Bank reference rates via Frankfurter (frankfurter.dev), "
    "rebased to US dollars by ml. Weekends and holidays use the previous business day."
)
TEMPLATE = Path(ingest.__file__).parent / "template"
V2 = Path(__file__).parent / "fixtures" / "dashboards" / "currencies_v2.yml"


def flat(text: str) -> str:
    """Text with comment and quote marks gone and whitespace collapsed, to find a sentence
    that wraps across lines."""
    return " ".join(text.replace("#", " ").replace(">", " ").split())


def test_the_ecb_attribution_is_where_the_terms_ask():
    """2.2: the source file's docstring, the models that show the rates and the docs; and on the page
    of each metric made from them, in its description."""
    folder = TEMPLATE / "pipeline" / "models" / "currencies"
    for path in (TEMPLATE / "ingestion" / "exchange_rates.py", folder / "fct_exchange_rates.yml",
                 Path(__file__).parents[1] / "docs" / "ingestion.md"):
        assert ATTRIBUTION in flat(path.read_text(encoding="utf-8")), path
    metrics = [m for file in folder.glob("*.yml") for model in yaml.safe_load(file.read_text(encoding="utf-8"))["models"]
               for m in model.get("metrics", ())]
    assert {m["name"] for m in metrics} == {"exchange_rate", "revenue_converted"}
    assert all("European Central Bank reference rates via Frankfurter (frankfurter.dev)" in m["description"] for m in metrics)


@pytest.mark.skip(reason="Version 2 dashboards arrive with P1-api; branch p3-v2 puts this text in the template "
                         "and drops this skip.")
def test_the_version_2_currencies_dashboard(project):
    """2.2's currencies.yml, exactly: a required one-currency filter that opens on EUR, the
    ECB's attribution in a footnote, and every metric and dimension real."""
    from metric_layer.dashboards import check_dashboard, parse_dashboard
    from metric_layer.engine import Engine
    from metric_layer.workspace import Workspace

    text = V2.read_text(encoding="utf-8")
    raw = yaml.safe_load(text)
    assert raw["version"] == 2 and raw["filters"][0] == {
        "dimension": "currency__code", "label": "Currency", "select": "one", "default": "EUR"}
    assert " ".join(raw["blocks"][-1]["footnote"].split()) == ATTRIBUTION
    dashboard = parse_dashboard(text, "currencies", "dashboards/currencies.yml")
    workspace = Workspace.for_project(project)
    try:
        check_dashboard(dashboard, Engine(project.manifest, project.warehouse), workspace=workspace)
    finally:
        workspace.close()


# ---- what the adversarial review found ------------------------------------------------------


def write(path: Path, text: str) -> None:
    path.write_text(textwrap.dedent(text), encoding="utf-8")


def alive(pid: int) -> bool:
    from metric_layer import oscompat

    return oscompat.running(pid)  # never os.kill(pid, 0): on Windows that is Ctrl+C to the whole console


def test_names_dlt_would_rename_are_refused(project_copy):
    for bad in ("stripe_.py", "my__api.py"):
        (project_copy.ingestion / bad).write_text("", encoding="utf-8")
        with pytest.raises(ProjectError, match=r"can't be a source\. Source names are the file's name"):
            ingest.find_sources(project_copy)
        (project_copy.ingestion / bad).unlink()
    for bad in ("rates_.csv", "a__b.csv", "_dlt_loads.csv"):
        path = project_copy.ingestion / "samples" / "exchange_rates" / bad
        path.write_text("x\n1\n", encoding="utf-8")
        with pytest.raises(ProjectError, match=r"can't be a sample table"):
            ingest.find_sources(project_copy)
        path.unlink()


def test_a_key_in_a_url_never_reaches_the_output(project_copy, http, monkeypatch):
    write(project_copy.ingestion / "weather.py", '''
        import dlt
        from dlt.sources.helpers import requests

        @dlt.source
        def weather(api_key: str = dlt.secrets.value):
            response = requests.get("https://api.example.com/v1/endpoints", params={"appid": api_key}, timeout=5)
            response.raise_for_status()

            @dlt.resource
            def readings():
                yield [{"id": 1}]

            return readings
    ''')
    http.set([{"url": "https://api.example.com/v1/endpoints", "status": 401, "json": {"message": "no"}}])
    monkeypatch.setenv("SOURCES__WEATHER__API_KEY", "sk-live-DO-NOT-PRINT-123")
    lines: list[str] = []
    results = ingest.ingest(project_copy, project_copy.target(), ["weather"], say=lines.append)
    assert lines == ["  ✗ weather   the API answered 401 Unauthorized (api.example.com)"]
    assert "sk-live" not in results[0].error
    assert ingest._redact("401 for url: https://api.example.com/v1/x?appid=sk-1&b=2 here") == (
        "401 for url: https://api.example.com/v1/x?… here")
    assert ingest._redact("postgres://user:pw@db.example.com:5432/shop") == "postgres://…@db.example.com:5432/shop"


@pytest.mark.parametrize("where", ["module", "resource"])
def test_a_source_that_exits_never_passes(project_copy, http, where):
    exits_at_import = "sys.exit()" if where == "module" else ""
    exits_in_resource = "sys.exit()" if where == "resource" else ""
    write(project_copy.ingestion / "quits.py", f'''
        import sys
        import dlt

        @dlt.resource(name="items")
        def items():
            {exits_in_resource}
            yield [{{"id": 1}}]

        {exits_at_import}
    ''')
    http.answer(rates("2026-12-16"))
    raw = project_copy.data / "raw.duckdb"
    before = digest(raw)
    results = ingest.ingest(project_copy, project_copy.target(), say=lambda line: None)
    assert not all(r.ok for r in results)
    failed = next(r for r in results if not r.ok)
    assert failed.source == "quits" and "SystemExit" in failed.error
    assert digest(raw) == before  # exchange_rates' sample is still there, and nothing of quits
    assert raw_rows(project_copy, "select source from _ml.samples") == [("exchange_rates",)]


def test_one_failing_source_keeps_every_source_out(project_copy, http):
    write(project_copy.ingestion / "aaa.py", '''
        import dlt

        @dlt.resource(name="items")
        def items():
            yield [{"id": 1}, {"id": 2}]
    ''')
    write(project_copy.ingestion / "zzz.py", '''
        import dlt

        @dlt.resource(name="items")
        def items():
            raise RuntimeError("zzz broke")
            yield []
    ''')
    raw = project_copy.data / "raw.duckdb"
    before = digest(raw)
    lines: list[str] = []
    results = ingest.ingest(project_copy, project_copy.target(), ["aaa", "zzz"], say=lines.append)
    assert [(r.source, r.ok) for r in results] == [("aaa", True), ("zzz", False)]
    assert lines[1] == "  ✗ zzz   ingestion/zzz.py failed: RuntimeError: zzz broke"
    assert digest(raw) == before
    assert raw_rows(project_copy, "select count(*) from information_schema.schemata where schema_name = 'aaa'") == [(0,)]


def test_a_killed_ingest_leaves_no_child_running(project_copy, http, tmp_path):
    """SIGKILL on `ml ingest` runs no cleanup in it: the child sees its lifeline (stdin)
    close and ends, so nothing loads without the lock, and the next run starts clean."""
    pidfile = tmp_path / "child.pid"
    write(project_copy.ingestion / "slow.py", f'''
        import os, time
        import dlt

        @dlt.resource(name="items")
        def items():
            with open({str(pidfile)!r}, "w", encoding="utf-8") as out:
                out.write(str(os.getpid()))
            for n in range(600):
                time.sleep(0.1)
                yield [{{"n": n}}]
    ''')
    raw = project_copy.data / "raw.duckdb"
    before = digest(raw)
    parent = subprocess.Popen([sys.executable, "-m", "metric_layer", "ingest", "slow"], cwd=project_copy.root,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 60
        while not pidfile.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        child = int(pidfile.read_text(encoding="utf-8"))
        parent.kill()
        parent.wait()
        deadline = time.monotonic() + 10
        while alive(child) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not alive(child)
    finally:
        if parent.poll() is None:
            parent.kill()
    assert digest(raw) == before
    http.answer(rates("2026-12-16"))
    ingest.ingest(project_copy, project_copy.target(), ["exchange_rates"], say=lambda line: None)
    assert raw_rows(project_copy, "select count(*) from information_schema.schemata where schema_name = 'slow'") == [(0,)]
    assert not list(rawstore.building_folder(project_copy.target()).glob("raw-*"))


def test_a_child_that_ends_slowly_after_its_last_report_still_worked():
    """On a busy computer the child's last steps take a while. The parent, which has every report by then,
    must not cut its lifeline meanwhile: the load would count as failed (exit code 3) and be thrown away."""
    code = ("import os, time\nfrom metric_layer import ingest\ningest._watch_lifeline()\n"
            "print('reported', flush=True)\ntime.sleep(1)\nos._exit(0)\n")
    child = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                             encoding="utf-8")
    try:
        assert child.stdout.readline() == "reported\n"
        assert ingest._finish(child) == 0
    finally:
        child.kill()
        child.stdin.close()
        child.stdout.close()


def test_a_thread_a_source_leaves_running_doesnt_hang_ml_ingest(project_copy, http):
    write(project_copy.ingestion / "sticky.py", '''
        import threading, time
        import dlt

        @dlt.resource(name="items")
        def items():
            threading.Thread(target=time.sleep, args=(3600,)).start()  # like an SDK's background worker
            yield [{"id": 1}]
    ''')
    started = time.monotonic()
    results = ingest.ingest(project_copy, project_copy.target(), ["sticky"], say=lambda line: None)
    assert [r.ok for r in results] == [True] and time.monotonic() - started < 30


def test_sources_share_code_and_the_project_root_shadows_nothing(project_copy, http):
    (project_copy.ingestion / "_helpers.py").write_text("def rows():\n    return [{'id': 1}, {'id': 2}]\n",
                                                        encoding="utf-8")
    for name, line in (("plain", "from _helpers import rows"), ("relative", "from ._helpers import rows")):
        write(project_copy.ingestion / f"{name}.py", f'''
            import dlt
            {line}

            @dlt.resource(name="items")
            def items():
                yield rows()
        ''')
    for shadow in ("secrets.py", "dlt.py", "json.py"):  # files at the root must not replace modules
        (project_copy.root / shadow).write_text("raise RuntimeError('the project root was imported')\n",
                                                encoding="utf-8")
    results = ingest.ingest(project_copy, project_copy.target(), ["plain", "relative"], say=lambda line: None)
    assert [(r.source, r.ok, r.tables) for r in results] == [
        ("plain", True, {"items": {"new": 2, "total": 2}}), ("relative", True, {"items": {"new": 2, "total": 2}})]


def test_sample_paths_are_never_globs(tmp_path):
    # A folder whose name DuckDB would read as a glob, and one that glob matches. Windows allows no * in a
    # name, so there it is [o], which matches "demoo".
    glob, decoy = ("demo*", "demo-old") if sys.platform != "win32" else ("demo[o]", "demoo")
    folder = tmp_path / glob
    folder.mkdir()
    (tmp_path / decoy).mkdir()
    (folder / "rates.csv").write_text("date,quote,rate\n2026-12-17,EUR,0.9\n", encoding="utf-8")
    (tmp_path / decoy / "rates.csv").write_text("date,quote,rate\n1999-01-04,EUR,999\n", encoding="utf-8")
    store = tmp_path / "raw.duckdb"
    rawstore.load_samples(store, {"exchange_rates": {"rates": folder / "rates.csv"}})
    with duckdb.connect(str(store), read_only=True) as connection:
        assert connection.execute("select date, rate from exchange_rates.rates").fetchall() == [(date(2026, 12, 17), 0.9)]


def test_a_view_that_names_the_raw_catalog_is_refused(project_copy):
    (project_copy.pipeline / "models" / "v_rates.sql").write_text(
        "{{ config(materialized='view') }}\nselect date, quote, rate from raw.exchange_rates.rates\n", encoding="utf-8")
    with pytest.raises(ProjectError) as failure:
        build(project_copy, say=lambda line: None)
    assert str(failure.value).splitlines()[0] == "pipeline/models/v_rates.sql reads the raw catalog but is a view."


def test_hidden_files_are_left_alone(project_copy):
    (project_copy.ingestion / "._exchange_rates.py").write_bytes(b"\x00\x05\x16\x07")
    (project_copy.ingestion / "samples" / "exchange_rates" / "._rates.csv").write_bytes(b"\x00\x05")
    folder = project_copy.pipeline / "models" / "ingestion"
    (folder / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    [source] = ingest.find_sources(project_copy)
    assert source.name == "exchange_rates" and list(source.sample_tables) == ["rates"]
    ingest.prepare_for_build(project_copy, project_copy.target(), say=lambda line: None)
    assert (folder / "_sources.yml").exists() and not (folder / ".DS_Store").exists()


def test_new_rows_are_rows_the_table_didnt_have(project_copy, http):
    write(project_copy.ingestion / "orders.py", '''
        import dlt

        @dlt.resource(name="orders", primary_key="id", write_disposition="merge")
        def orders():
            yield [{"id": 1, "v": "a"}, {"id": 2, "v": "b"}, {"id": 3, "v": "c"}]
    ''')
    first, second = [], []
    ingest.ingest(project_copy, project_copy.target(), ["orders"], say=first.append)
    ingest.ingest(project_copy, project_copy.target(), ["orders"], say=second.append)
    assert first[0].startswith("  ✓ orders   orders: 3 new rows, 3 in all · ")
    assert second[0].startswith("  ✓ orders   orders: 0 new rows, 3 in all · ")  # a merge that rewrote them


def test_a_failure_on_the_sample_says_so(project_copy, http, capsys, monkeypatch):
    from metric_layer.cli import main

    http.answer(status=503)
    monkeypatch.chdir(project_copy.root)
    assert main(["ingest"]) == 1
    assert "Nothing was changed: data/raw.duckdb still has only the offline sample (loaded " in capsys.readouterr().err


def test_a_secret_missing_while_running_is_a_failed_source(project_copy, http):
    write(project_copy.ingestion / "keyed2.py", '''
        import dlt

        @dlt.resource(name="items")
        def items(api_key: str = dlt.secrets.value):
            yield [{"id": 1}]
    ''')
    lines: list[str] = []
    results = ingest.ingest(project_copy, project_copy.target(), ["keyed2"], say=lines.append)
    assert not results[0].ok
    assert lines == ["  ✗ keyed2   keyed2 needs api_key. Set SOURCES__KEYED2__API_KEY, or add it to .dlt/secrets.toml."]


def test_a_missing_setting_points_at_config_toml(project_copy, http):
    write(project_copy.ingestion / "regional.py", '''
        import dlt

        @dlt.source
        def regional(region: str = dlt.config.value):
            @dlt.resource
            def items():
                yield [{"id": 1}]

            return items
    ''')
    with pytest.raises(ProjectError, match=r"^regional needs region\. Set SOURCES__REGIONAL__REGION, "
                                           r"or add it to \.dlt/config\.toml\.\nNothing was changed\.$"):
        ingest.ingest(project_copy, project_copy.target(), ["regional"])


def test_a_helper_named_without_underscore_is_named_at_build(project_copy):
    (project_copy.ingestion / "helpers.py").write_text("def shared():\n    return 1\n", encoding="utf-8")
    with pytest.raises(ProjectError, match=r"^ingestion/helpers\.py has no dlt source\. Name helper files with a "
                                           r"leading _ \(like _helpers\.py\) so ml skips them\.$"):
        ingest.prepare_for_build(project_copy, project_copy.target(), say=lambda line: None)


def test_snowflake_schemas_dlt_would_rename_are_refused(project, monkeypatch):
    target = snowflake_target(project, monkeypatch, SNOWFLAKE_SCHEMA="ml_dev_")
    with pytest.raises(ProjectError, match=r"^Target snowflake would keep exchange_rates's raw data in "
                                           r"ML_DEV__RAW_EXCHANGE_RATES, a name dlt changes\."):
        ingest.check_raw_schemas(target, ["exchange_rates"])
    ingest.check_raw_schemas(snowflake_target(project, monkeypatch, SNOWFLAKE_SCHEMA="ml_dev"), ["exchange_rates"])
    identity = snowflake_target(project, monkeypatch, SNOWFLAKE_AUTHENTICATOR="workload_identity",
                                SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER="OIDC", SNOWFLAKE_TOKEN="a-jwt")
    credentials = ingest.snowflake_credentials(identity)
    assert (credentials["authenticator"], credentials["workload_identity_provider"], credentials["token"]) == (
        "workload_identity", "OIDC", "a-jwt")


def test_a_process_failure_after_every_source_names_no_source():
    lines: list[str] = []
    ingest._say_result(ingest.SourceResult(ingest.PROCESS, False, {}, False, 0.0,
                                           "the ingest process failed after its last source (exit code 3)"), 10, lines.append)
    assert lines == ["  ✗ the ingest process failed after its last source (exit code 3)"]


def fresh_build(tmp_path, monkeypatch, today: str):
    monkeypatch.setenv("ML_TODAY", today)
    project = load_project(create_project(tmp_path / f"on-{today}"))
    build(project, say=lambda line: None)
    return project


def test_rates_stay_flat_long_after_the_last_one(tmp_path, monkeypatch):
    """No limit on carrying a rate forward: months after the sample's last day, every
    currency still has a rate for every day, the last one published."""
    project = fresh_build(tmp_path, monkeypatch, "2027-03-01")
    with duckdb.connect(str(project.warehouse), read_only=True) as connection:
        last = connection.execute(
            "select max(date), max(rate_date), count(distinct currency) from fct_exchange_rates").fetchone()
        tail = connection.execute(
            "select count(*) from fct_exchange_rates where date > rate_date + 60").fetchone()[0]
        days, rows = connection.execute("select count(distinct date), count(*) from fct_exchange_rates").fetchone()
    assert last == (date(2027, 3, 1), date(2026, 12, 21), 6)
    assert tail > 0 and rows == days * 6


def test_spend_in_dollars_is_spend_before_the_first_rate(tmp_path, monkeypatch):
    """Marketing days before the first exchange rate still convert to US dollars at 1."""
    project = fresh_build(tmp_path, monkeypatch, "2026-02-15")  # marketing from 2025-10-19; rates from 2025-12-31
    from metric_layer.engine import Engine
    from metric_layer.warehouse import DuckDbWarehouse

    engine = Engine(project.manifest, DuckDbWarehouse(project.warehouse))
    both = engine.query(["spend", "spend_converted"], [])
    assert both["spend_converted"].iloc[0] == pytest.approx(both["spend"].iloc[0])
    with duckdb.connect(str(project.warehouse), read_only=True) as connection:
        early = connection.execute(
            "select count(distinct currency) from fct_spend_fx where date < date '2025-12-31'").fetchone()[0]
    assert early == 1  # only US dollars before the first rate


def test_ml_ingest_may_fetch_parts_in_other_repositories(project_copy, monkeypatch, capsys):
    """D21.4: ml ingest runs the project's code, so it loads the project with
    fetch_parts=True, as ml build does."""
    from metric_layer import parts

    config = project_copy.root / "ml.yml"
    text = config.read_text(encoding="utf-8")
    assert "pipeline: ./pipeline\n" in text
    config.write_text(text.replace("pipeline: ./pipeline\n", "pipeline:\n  git: https://github.com/acme/analytics-dbt.git\n"
                                   "  tag: v1.0.0\n  path: dbt\n"), encoding="utf-8")
    fetched = []

    def resolve(root, spec, locked, env, fetch):
        fetched.append(fetch)
        return parts.ResolvedPart(part=spec.part, folder=project_copy.pipeline, repo="acme/analytics-dbt",
                                  sha="0" * 40, local=None)

    monkeypatch.setattr(parts, "resolve", resolve)
    monkeypatch.setattr(ingest, "ingest", lambda *a, **k: [])
    monkeypatch.chdir(project_copy.root)
    ingest.run(argparse.Namespace(target=None, sources=["exchange_rates"], full_refresh=False, start=None, end=None,
                                  lookback=None, dev=False, keep=False))
    assert fetched == [True]
    assert "Ingesting into data/raw.duckdb" in capsys.readouterr().out
