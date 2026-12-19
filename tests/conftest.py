"""Fixtures for every track (contract 5.2 item 17). Frozen after the foundation:
a track that needs a change here asks the orchestrator.

Every test runs with ML_TODAY=2026-12-18, a Friday, so ranges, week starts and
partial periods are constants and the sample data ends on that day.

- project: the template, built once per session. Tests that change its files
  copy what they change, or put it back, so the others still see the sample as
  `ml setup` made it.
- project_copy: a copy of that built project in the test's own folder, for tests
  that change files or build again.
- weekly_project: the template plus a weekly prediction, running totals (7-day,
  month to date, all time), an offset, a count of channels, and amounts in three currencies: spend_in_currency
  (one_of), spend_local (currency, which implies one_of) and currency_share (a
  ratio of the two, which inherits it), built once per session.
- ml_today: the fixed today, as a date.
- free_port: a free port on 127.0.0.1 (never 4000).
- fake_uv: a `uv` first on PATH that records each call and runs nothing.
- timestamptz_warehouse: a DuckDB file whose timestamps fall on different days in
  different time zones.
- alias_bomb: a dashboard whose YAML aliases would expand to hundreds of millions
  of items.
- existing_dbt: a dbt project with no ml.yml (tests/fixtures/existing_dbt when it
  exists, else a small one written here).
"""

from __future__ import annotations

import os
import shutil
import socket
import sys
from datetime import date
from pathlib import Path

import pytest

from metric_layer.build import build
from metric_layer.project import Project, load_project
from metric_layer.scaffold import create_project

TODAY = date(2026, 12, 18)
FIXTURES = Path(__file__).parent / "fixtures"


def pytest_configure(config):
    os.environ["ML_TODAY"] = TODAY.isoformat()


@pytest.fixture
def ml_today(monkeypatch) -> date:
    monkeypatch.setenv("ML_TODAY", TODAY.isoformat())
    return TODAY


@pytest.fixture(scope="session")
def project(tmp_path_factory) -> Project:
    root = create_project(tmp_path_factory.mktemp("projects") / "demo")
    loaded = load_project(root)
    lines: list[str] = []
    build(loaded, say=lines.append)
    assert len(lines) == 3 and all("✓" in line for line in lines)
    return loaded


@pytest.fixture
def project_copy(project, tmp_path) -> Project:
    """The built template, copied: its build, dbt's files and all."""
    root = tmp_path / "demo"
    shutil.copytree(project.root, root, ignore=shutil.ignore_patterns(".lock", "building"))
    return load_project(root)


WEEKLY_METRICS = """\
      - name: gross_adds_7d
        label: Gross adds, 7-day total
        type: cumulative
        input_metric: gross_adds
        window: 7 days
      - name: gross_adds_mtd
        label: Gross adds, month to date
        type: cumulative
        input_metric: gross_adds
        grain_to_date: month
      - name: gross_adds_week_ago
        label: Gross adds a week earlier
        type: derived
        expr: prev
        input_metrics:
          - name: gross_adds
            alias: prev
            offset_window: 7 days
      - name: channel_count
        label: Channels
        type: simple
        agg: count_distinct
        expr: channel_name
      - name: gross_adds_total
        label: Gross adds, all time
        type: cumulative
        input_metric: gross_adds
"""

# A spend in three currencies, always shown for one of them (one_of). Its names
# start with fixture_ so they never clash with the template's own.
FX_MODELS = """
  - name: dim_fixture_currencies
    semantic_model: {enabled: true, name: fixture_currencies}
    derived_semantics:
      dimensions:
        - {name: code, type: categorical, expr: currency_code, label: Currency}
    columns:
      - name: currency_code
        entity: {type: primary, name: fixture_currency}

  - name: fct_fixture_spend_fx
    semantic_model: {enabled: true, name: fixture_spend_fx}
    agg_time_dimension: date
    columns:
      - name: fx_id
        entity: {type: primary, name: fixture_fx_row}
      - name: brand_name
        entity: {type: foreign, name: brand}
      - name: currency_code
        entity: {type: foreign, name: fixture_currency}
      - name: date
        granularity: day
        dimension: {type: time}
    metrics:
      - name: spend_in_currency
        label: Spend in currency
        type: simple
        agg: sum
        expr: spend_converted
        config:
          meta:
            format: currency
            currency: {dimension: fixture_currency__code, default: USD}
            one_of: {dimension: fixture_currency__code, default: USD}
      - name: spend_local
        label: Spend in local currency
        type: simple
        agg: sum
        expr: spend_converted
        config: {meta: {format: currency, currency: {dimension: fixture_currency__code, default: USD}}}
      - name: currency_share
        label: Share in currency
        type: ratio
        numerator: spend_in_currency
        denominator: spend_local
"""

WEEKLY_PREDICTION = """\
  predicted_gross_adds_weekly:
    metric: gross_adds
    by: [brand]
    grain: week
    horizon: 4
    holdout: 2
    method: recent_average
"""


@pytest.fixture(scope="session")
def weekly_project(tmp_path_factory) -> Project:
    root = create_project(tmp_path_factory.mktemp("projects") / "weekly")
    metrics = root / "pipeline" / "models" / "metrics.yml"
    text = metrics.read_text()
    marker = "        config: {meta: {format: currency}}\n\n  - name: dim_brands"
    assert marker in text
    text = text.replace(marker, "        config: {meta: {format: currency}}\n" + WEEKLY_METRICS + "\n  - name: dim_brands")
    metrics.write_text(text + FX_MODELS)
    (root / "pipeline" / "seeds" / "fixture_fx_rates.csv").write_text("currency_code,rate\nUSD,1.0\nEUR,0.9\nGBP,0.8\n")
    (root / "pipeline" / "models" / "dim_fixture_currencies.sql").write_text(
        "select currency_code from {{ ref('fixture_fx_rates') }}\n"
    )
    (root / "pipeline" / "models" / "fct_fixture_spend_fx.sql").write_text(
        "select row_number() over () as fx_id, m.date, m.brand_name, r.currency_code,\n"
        "       m.ad_spend * r.rate as spend_converted\n"
        "from {{ ref('fct_marketing') }} m cross join {{ ref('fixture_fx_rates') }} r\n"
    )
    predictions = root / "predictions" / "predictions.yml"
    predictions.write_text(predictions.read_text() + WEEKLY_PREDICTION)
    loaded = load_project(root)
    build(loaded, say=lambda line: None)
    return loaded


@pytest.fixture
def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    assert port != 4000
    return port


@pytest.fixture
def fake_uv(tmp_path, monkeypatch) -> Path:
    """Puts a `uv` first on PATH that appends one JSON line per call to the file
    it returns ({"argv": [...], "cwd": ..., "ML_NO_DELEGATE": ...}) and exits 0."""
    folder = tmp_path / "fake-bin"
    folder.mkdir()
    calls = tmp_path / "uv-calls.jsonl"
    script = folder / "uv"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"with open({str(calls)!r}, 'a') as out:\n"
        "    out.write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd(),"
        " 'ML_NO_DELEGATE': os.environ.get('ML_NO_DELEGATE')}) + '\\n')\n"
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ.get('PATH', '')}")
    return calls


@pytest.fixture
def timestamptz_warehouse(tmp_path) -> Path:
    """events(ts timestamptz, id): 03:30 and 23:30 UTC on 18 Dec, and 07:00 UTC on
    19 Dec. In Los Angeles they fall on 17, 18 and 18 Dec; in Tokyo on 18, 19, 19."""
    import duckdb

    path = tmp_path / "events.duckdb"
    with duckdb.connect(str(path)) as connection:
        connection.execute(
            "create table events as select * from (values"
            " (timestamptz '2026-12-18 03:30:00+00', 1),"
            " (timestamptz '2026-12-18 23:30:00+00', 2),"
            " (timestamptz '2026-12-19 07:00:00+00', 3)) t(ts, id)"
        )
    return path


ALIAS_BOMB = """\
version: 1
title: Bomb
a: &a [lol, lol, lol, lol, lol, lol, lol, lol, lol]
b: &b [*a, *a, *a, *a, *a, *a, *a, *a, *a]
c: &c [*b, *b, *b, *b, *b, *b, *b, *b, *b]
d: &d [*c, *c, *c, *c, *c, *c, *c, *c, *c]
e: &e [*d, *d, *d, *d, *d, *d, *d, *d, *d]
f: &f [*e, *e, *e, *e, *e, *e, *e, *e, *e]
g: &g [*f, *f, *f, *f, *f, *f, *f, *f, *f]
h: &h [*g, *g, *g, *g, *g, *g, *g, *g, *g]
blocks: [*h]
"""


@pytest.fixture
def alias_bomb() -> str:
    """A dashboard's YAML whose first anchor is on line 3."""
    return ALIAS_BOMB


EXISTING_DBT = {
    "dbt_project.yml": "name: shop\nversion: '1.0.0'\nprofile: shop\nmodel-paths: [models]\nseed-paths: [seeds]\n",
    "profiles.yml": "shop:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n      path: shop.duckdb\n      threads: 2\n",
    "seeds/raw_orders.csv": "order_id,ordered_on,amount\n1,2026-12-01,20\n2,2026-12-02,35\n3,2026-12-18,15\n",
    "models/fct_orders.sql": "select order_id, cast(ordered_on as date) as ordered_on, amount from {{ ref('raw_orders') }}\n",
    "models/metricflow_time_spine.sql": (
        "select cast(range as date) as date_day from range(date '2026-01-01', date '2027-12-31', interval 1 day)\n"
    ),
    "models/metrics.yml": (
        "version: 2\n"
        "models:\n"
        "  - name: metricflow_time_spine\n"
        "    time_spine: {standard_granularity_column: date_day}\n"
        "    columns: [{name: date_day, granularity: day}]\n"
        "  - name: fct_orders\n"
        "    semantic_model: {enabled: true, name: orders}\n"
        "    agg_time_dimension: ordered_on\n"
        "    columns:\n"
        "      - {name: order_id, entity: {type: primary, name: order}}\n"
        "      - {name: ordered_on, granularity: day, dimension: {type: time}}\n"
        "    metrics:\n"
        "      - {name: revenue, label: Revenue, type: simple, agg: sum, expr: amount}\n"
        "      - {name: orders, label: Orders, type: simple, agg: count, expr: order_id}\n"
    ),
}


@pytest.fixture
def existing_dbt(tmp_path) -> Path:
    """A dbt project folder (DuckDB, its own profiles.yml, a semantic model and a
    time spine) with no ml.yml."""
    root = tmp_path / "existing_dbt"
    if (FIXTURES / "existing_dbt").is_dir():
        shutil.copytree(FIXTURES / "existing_dbt", root)
        return root
    for name, text in EXISTING_DBT.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def raw_rows(path: Path, sql: str, params=()) -> list[tuple]:
    """Rows of raw SQL on a DuckDB file, read-only, for comparing with the engine."""
    import duckdb

    with duckdb.connect(str(path), read_only=True) as connection:
        return connection.execute(sql, list(params)).fetchall()


@pytest.fixture
def raw():
    return raw_rows
