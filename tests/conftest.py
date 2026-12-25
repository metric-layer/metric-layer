"""Fixtures for every track (contract 5.2 item 17). Frozen after the foundation:
a track that needs a change here asks the orchestrator.

Every test runs with ML_TODAY=2026-12-18, a Friday, so ranges, week starts and
partial periods are constants and the sample data ends on that day.

- project: the marketing sample (tests/fixtures/marketing_project), built once per session. Tests that change its files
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
- browser: one Chromium for the whole run, for every file marked browser (Playwright allows one
  sync instance per process); run with `uv run --with playwright pytest -m browser`.
- fake_uv: a `uv` first on PATH that records each call and runs nothing.
- timestamptz_warehouse: a DuckDB file whose timestamps fall on different days in
  different time zones.
- alias_bomb: a dashboard whose YAML aliases would expand to hundreds of millions
  of items.
- existing_dbt: a dbt project with no ml.yml (tests/fixtures/existing_dbt when it
  exists, else a small one written here).

Added by F0-seams-11 for Parts 11 and 12 (each fixture's docstring says more):
hourly_project, fiscal_project (months and 4-4-5 weeks, not built), big_catalog (500
metrics), plans_project, react_project, fake_esbuild, git_part_repo (marker git),
fake_snowflake (FakeSnowflake records SQL), recording_warehouse (rule 21's
RecordingWarehouse), crlf_metrics_yml, two_hop_project, blank_groups_project,
subday_project, jinja_values_project (JINJA_VALUES, SAFE_ODD_VALUES), lake_folder,
raw_only_project, messy_yaml, override_workspace and dbt_cloud_fake (skipped until
CS1's fake server exists). Markers: windows and git skip where they can't run; dist
and lake_ext run only when asked for with -m.

The network guard (tests/netguard, at the end of this file): a test, and every Python
child it starts, reaches only this machine. A socket to another host, a lookup of
another name or any Snowflake connection is refused (NetworkRefused), and a test that
reached for one fails, even when the error was swallowed or a child did the reaching;
the shared browser resolves only localhost and 127.0.0.1. A test that needs the network
is marked network; `pytest --allow-network` turns the guard off for a whole run.
"""

from __future__ import annotations

import os
import shutil
import socket
import sys
from datetime import date
from pathlib import Path

import pytest

from metric_layer import scaffold
from metric_layer.build import build
from metric_layer.project import Project, load_project
from metric_layer.scaffold import create_project

TODAY = date(2026, 12, 18)
FIXTURES = Path(__file__).parent / "fixtures"

# The project the engine's tests run on: gross adds, spend, cost per add, hourly visits and two
# levels of channels, in tests/fixtures/marketing_project. The sample `ml setup` ships is a simple
# online store (test_sample_project.py), so it can change without touching what these tests check.
SHIPPED_TEMPLATE = scaffold.TEMPLATE
MARKETING = FIXTURES / "marketing_project"
scaffold.TEMPLATE = MARKETING


def pytest_configure(config):
    os.environ["ML_TODAY"] = TODAY.isoformat()
    # Tests send no usage telemetry. A test that runs dlt or dbt itself would otherwise
    # reach telemetry.scalevector.ai or fishtownanalytics.sinter-collect.com (the network
    # guard found both). ml's own children turn it off themselves (2.2's safeguard 4,
    # dbt.dbt_env); test_ingest and test_netguard check that they do.
    os.environ.update({"RUNTIME__DLTHUB_TELEMETRY": "false", "DO_NOT_TRACK": "1",
                       "DBT_SEND_ANONYMOUS_USAGE_STATS": "false"})
    for name, meaning in MARKERS.items():
        config.addinivalue_line("markers", f"{name}: {meaning}")
    _start_network_guard(config)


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
    steps = [line for line in lines if re.match(r"  [✓✗] \d+/\d+  ", line)]  # other lines may come (2.2's sample note)
    assert len(steps) == 4 and all("✓" in line for line in steps)  # the template's export is the fourth (D30.1)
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
    text = metrics.read_text(encoding="utf-8")
    marker = "        config: {meta: {format: currency}}\n\n  - name: dim_brands"
    assert marker in text
    text = text.replace(marker, "        config: {meta: {format: currency}}\n" + WEEKLY_METRICS + "\n  - name: dim_brands")
    metrics.write_text(text + FX_MODELS, encoding="utf-8")
    (root / "pipeline" / "seeds" / "fixture_fx_rates.csv").write_text("currency_code,rate\nUSD,1.0\nEUR,0.9\nGBP,0.8\n", encoding="utf-8")
    (root / "pipeline" / "models" / "dim_fixture_currencies.sql").write_text(
        "select currency_code from {{ ref('fixture_fx_rates') }}\n", encoding="utf-8"
    )
    (root / "pipeline" / "models" / "fct_fixture_spend_fx.sql").write_text(
        "select row_number() over () as fx_id, m.date, m.brand_name, r.currency_code,\n"
        "       m.ad_spend * r.rate as spend_converted\n"
        "from {{ ref('fct_marketing') }} m cross join {{ ref('fixture_fx_rates') }} r\n", encoding="utf-8"
    )
    predictions = root / "predictions" / "predictions.yml"
    predictions.write_text(predictions.read_text(encoding="utf-8") + WEEKLY_PREDICTION, encoding="utf-8")
    loaded = load_project(root)
    build(loaded, say=lambda line: None)
    return loaded


# ---- the browser (Playwright), shared by every browser test file ------------------------------
# One sync Playwright per process: a second one in the same run fails ("Sync API inside the
# asyncio loop"), so test_page.py and test_page_curation.py both use this one.

BROWSER_ARGS: list[str] = []  # the network guard adds its rule (the end of this file)


def _launch(playwright):
    named = os.environ.get("ML_BROWSER_EXECUTABLE")
    if named:
        return playwright.chromium.launch(executable_path=named, args=BROWSER_ARGS)
    try:
        return playwright.chromium.launch(args=BROWSER_ARGS)
    except Exception:  # the cached Chromium is older than this Playwright asks for
        cache = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or Path.home() / "Library/Caches/ms-playwright")
        if not cache.is_dir():
            cache = Path.home() / ".cache/ms-playwright"
        found = sorted(cache.glob("chromium_headless_shell-*/*/*headless-shell*")) + sorted(cache.glob("chromium-*/*/chrome"))
        found = [p for p in found if p.is_file() and os.access(p, os.X_OK)]
        if not found:
            raise
        return playwright.chromium.launch(executable_path=str(found[-1] if "headless" in found[-1].name else found[0]),
                                          args=BROWSER_ARGS)


@pytest.fixture(scope="session")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api", reason="run with: uv run --with playwright pytest -m browser")
    close = sync_api.BrowserContext.close

    def close_unrouted(context, *args, **kwargs):
        """A page may still be loading when its test is done, with a request in a test's route handler:
        closed under it, the handler's error would come out in whichever test asks Playwright next."""
        for page in context.pages:  # none once it is closed: closing twice stays harmless
            page.unroute_all(behavior="ignoreErrors")
        return close(context, *args, **kwargs)

    sync_api.BrowserContext.close = close_unrouted
    try:
        with sync_api.sync_playwright() as playwright:
            chromium = _launch(playwright)
            yield chromium
            chromium.close()
    finally:
        sync_api.BrowserContext.close = close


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
        f"with open({str(calls)!r}, 'a', encoding='utf-8') as out:\n"
        "    out.write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd(),"
        " 'ML_NO_DELEGATE': os.environ.get('ML_NO_DELEGATE')}) + '\\n')\n", encoding="utf-8"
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
        path.write_text(text, encoding="utf-8")
    return root


def raw_rows(path: Path, sql: str, params=()) -> list[tuple]:
    """Rows of raw SQL on a DuckDB file, read-only, for comparing with the engine."""
    import duckdb

    with duckdb.connect(str(path), read_only=True) as connection:
        return connection.execute(sql, list(params)).fetchall()


@pytest.fixture
def raw():
    return raw_rows


# ---- Part 11 and Part 12 (F0-seams-11: F-10 and 12.5.1 item 13) -------------------------
#
# Fixtures for tracks that start from the stubs. A fixture that can build today
# builds once per session; one whose files need a later track (a fiscal calendar,
# a React dashboard) writes them and leaves the building to that track's tests.
# Files a later track adds to the template are written at that track's own paths,
# so the fixture overwrites them instead of defining a metric twice.

import csv  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402
from contextlib import contextmanager  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from metric_layer.scaffold import TEMPLATE  # noqa: E402

LOS_ANGELES = "America/Los_Angeles"
MARKERS = {
    "timed": "has a limit close to what it takes, so it needs the computer to itself: skipped with -n, run by -m timed",
    "windows": "Windows-only tests (tests/test_windows.py); skipped elsewhere",
    "git": "tests that run git (a bare repository from git_part_repo); skipped without git",
    "dist": "builds and installs the wheel and sdist (uv run pytest -m dist tests/test_dist.py)",
    "lake_ext": "Iceberg and Delta lake tables, which need DuckDB extensions cached (pytest -m lake_ext)",
    "network": "lets the test and its children reach other hosts, Snowflake included (the shared browser stays local)",
}


def pytest_collection_modifyitems(config, items):
    """windows tests run only on Windows; git tests only where git is installed; timed ones only
    when nothing else runs beside them, so not in one of pytest-xdist's processes."""
    no_git = shutil.which("git") is None
    beside_others = hasattr(config, "workerinput")
    for item in items:
        if "timed" in item.keywords and beside_others:
            item.add_marker(pytest.mark.skip(reason="it needs the computer to itself: pytest -m timed, without -n"))
        if "windows" in item.keywords and sys.platform != "win32":
            item.add_marker(pytest.mark.skip(reason="Windows only"))
        if "git" in item.keywords and no_git:
            item.add_marker(pytest.mark.skip(reason="git isn't installed"))


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def _insert(path: Path, anchor: str, text: str, after: bool = True) -> None:
    """Puts text right after (or before) anchor, which must be in the file once:
    when the template changes under a fixture, it says so."""
    content = path.read_text(encoding="utf-8")
    assert content.count(anchor) == 1, f"{path.name} changed: the fixture can't find {anchor!r}"
    content = content.replace(anchor, anchor + text if after else text + anchor)
    path.write_text(content, encoding="utf-8", newline="\n")


def _append(path: Path, text: str) -> None:
    content = path.read_text(encoding="utf-8")
    path.write_text(content.rstrip("\n") + "\n" + text, encoding="utf-8", newline="\n")


def _built(root: Path) -> Project:
    loaded = load_project(root)
    lines: list[str] = []
    build(loaded, say=lines.append)
    steps = [line for line in lines if re.match(r"  [✓✗] \d+/\d+  ", line)]  # other lines may come (2.2's sample note)
    assert steps and all("✓" in line for line in steps), lines
    return loaded


# ---- hourly_project (D11): visits by hour, across both DST changes ----

HOURLY_FILES = {
    # PD1's paths (P11 D11.9), so the template's own hourly sample is replaced, not doubled.
    "pipeline/models/fct_site_visits.sql": """\
-- Hourly site visits (the hourly_project fixture): one row per brand and hour, as
-- UTC instants from 1 Dec 2025 00:00 to 18 Dec 2026 23:00 in Los Angeles, so both
-- DST changes of 2026 are inside. Values are arithmetic, the same on every DuckDB.
with hours as (
    select range as i, to_timestamp(1764576000 + 3600 * range) as visit_at
    from range(0, 9192)
)
select
    row_number() over (order by h.i, b.brand_id) as visit_id,
    h.visit_at,
    b.brand_name,
    (5 + (h.i * 7 + b.brand_id * 13) % 50)::integer as visits
from hours h
cross join {{ ref('dim_brands') }} b
""",
    "pipeline/models/metricflow_time_spine_hour.sql": """\
-- An hourly time spine (the hourly_project fixture).
select cast(gs as timestamp) as ts_hour
from generate_series(
    timestamp '2020-01-01 00:00:00',
    cast({{ ml_today() }} as timestamp) + interval 365 day,
    interval 1 hour
) as t(gs)
""",
    "pipeline/models/visits.yml": """\
version: 2
models:
  - name: fct_site_visits
    semantic_model: {enabled: true, name: site_visits}
    agg_time_dimension: visit_at
    columns:
      - name: visit_id
        entity: {type: primary, name: visit}
      - name: brand_name
        entity: {type: foreign, name: brand}
      - name: visit_at
        granularity: hour
        dimension: {type: time}
    metrics:
      - name: visits
        label: Site visits
        type: simple
        agg: sum
        expr: visits
        config: {meta: {format: count}}

  - name: metricflow_time_spine_hour
    time_spine:
      standard_granularity_column: ts_hour
    columns:
      - name: ts_hour
        granularity: hour
""",
}


@pytest.fixture(scope="session")
def hourly_project(tmp_path_factory) -> Project:
    """The template in America/Los_Angeles plus `visits` (Site visits), stored by
    hour as timestamptz from 1 Dec 2025 to 18 Dec 2026 (both DST changes), and an
    hourly time spine. Built once per session."""
    root = create_project(tmp_path_factory.mktemp("projects") / "hourly", zone=LOS_ANGELES)
    _write(root, HOURLY_FILES)
    return _built(root)


# ---- fiscal_project (D11): a year of months from February, and a 4-4-5 year ----

FISCAL_CALENDARS = {
    "months": "calendar:\n  fiscal_year_starts: february\n  fiscal_year_named_by: end\n",
    "weeks": "calendar:\n  fiscal_weeks: 4-4-5\n  fiscal_year_ends: last_saturday_of_january\n  fiscal_year_named_by: end\n",
}


@pytest.fixture(scope="session")
def fiscal_project(tmp_path_factory) -> SimpleNamespace:
    """Two project folders, not built: `months` (the fiscal year starts 1 Feb, named
    by its end) and `weeks` (4-4-5 weeks, the year ends on the last Saturday of
    January). Fiscal calendars are PD1's, so loading and building them is its tests'
    (with the stub calendar.py, loading says fiscal calendars aren't built yet)."""
    base = tmp_path_factory.mktemp("projects")
    folders = {}
    for kind, setting in FISCAL_CALENDARS.items():
        root = create_project(base / f"fiscal-{kind}", zone=LOS_ANGELES)
        _append(root / "ml.yml", setting)
        folders[kind] = root
    return SimpleNamespace(**folders)


# ---- big_catalog (D25): 500 synthetic metrics with catalog metadata ----

CATALOG_WORDS = ("signup", "order", "refund", "visit", "trial", "renewal", "churn", "upgrade", "ticket", "invoice")
CATALOG_TAGS = ("growth", "finance", "marketing", "product", "support")
CATALOG_OWNERS = ("growth-team", "finance-team", "data-team")


def _catalog_metrics(model: str, start: int, count: int) -> str:
    lines = []
    for i in range(start, start + count):
        word = CATALOG_WORDS[i % len(CATALOG_WORDS)]
        meta = {"format": "currency" if i % 4 == 0 else "count", "owner": CATALOG_OWNERS[i % 3]}
        if i % 7 == 0:
            meta["certified"] = True
        if i % 10 == 3:
            meta["hidden"] = True
        if i % 5 == 0:
            meta["synonyms"] = [f"{word}s booked", f"new {word}s"]
        tag = CATALOG_TAGS[i % len(CATALOG_TAGS)]
        lines.append(f"""\
      - name: {word}_metric_{i:03d}
        label: {word.capitalize()} metric {i:03d}
        description: Synthetic {word} count number {i} for the catalog fixture.
        type: simple
        agg: sum
        expr: m{i % 10}
        config: {{tags: [{tag}], meta: {json.dumps(meta)}}}""")
    return "\n".join(lines)


CATALOG_DIMENSIONS = 60  # what one table of accounts adds to every metric of fct_catalog_sales


def _catalog_model(name: str, start: int, count: int, wide: bool = False) -> str:
    account = "\n      - name: account_id\n        entity: {type: foreign, name: account}" if wide else ""
    return f"""
  - name: {name}
    semantic_model: {{enabled: true, name: {name.removeprefix('fct_')}}}
    agg_time_dimension: date
    columns:
      - name: row_id
        entity: {{type: primary, name: {name.removeprefix('fct_')}_row}}
      - name: brand_name
        entity: {{type: foreign, name: brand}}{account}
      - name: date
        granularity: day
        dimension: {{type: time}}
    metrics:
{_catalog_metrics(name, start, count)}
"""


def _catalog_accounts() -> tuple[str, str]:
    """dim_catalog_accounts: 60 dimensions on one table, its YAML and its SQL."""
    names = [f"trait_{i:02d}" for i in range(1, CATALOG_DIMENSIONS + 1)]
    listed = "\n".join(f"        - {{name: {n}, type: categorical, expr: {n}, label: Trait {n[-2:]}}}" for n in names)
    model = f"""
  - name: dim_catalog_accounts
    semantic_model: {{enabled: true, name: catalog_accounts}}
    derived_semantics:
      dimensions:
{listed}
    columns:
      - name: account_id
        entity: {{type: primary, name: account}}
"""
    columns = ",\n".join(f"    'v' || (brand_id * {i + 1} % 4) as {n}" for i, n in enumerate(names))
    return model, f"select\n    brand_id as account_id,\n{columns}\nfrom {{{{ ref('sample_brands') }}}}\n"


CATALOG_SQL = """\
-- Synthetic rows for the big_catalog fixture: 30 days x 5 brands, ten measures.
select
    row_number() over (order by d.date, b.brand_id) as row_id,
    d.date,
    b.brand_name,
    b.brand_id as account_id,
{measures}
from (select cast(gs as date) as date
      from generate_series({{{{ ml_today() }}}} - interval 29 day, {{{{ ml_today() }}}}, interval 1 day) as t(gs)) d
cross join {{{{ ref('dim_brands') }}}} b
"""


@pytest.fixture(scope="session")
def big_catalog(tmp_path_factory) -> Project:
    """The template plus 500 synthetic metrics over two semantic models, with
    synonyms, tags, owners, certified and hidden metrics (D25.2). The first 250 can be grouped
    by 60 more dimensions, from one table of accounts. Built once per
    session (its check runs every metric, so it takes a while)."""
    root = create_project(tmp_path_factory.mktemp("projects") / "catalog")
    measures = ",\n".join(f"    (b.brand_id * {k + 1} + dayofyear(d.date) % {k + 3})::integer as m{k}" for k in range(10))
    files = {}
    accounts, accounts_sql = _catalog_accounts()
    for name in ("fct_catalog_sales", "fct_catalog_service"):
        files[f"pipeline/models/{name}.sql"] = CATALOG_SQL.format(measures=measures)
    files["pipeline/models/catalog_metrics.yml"] = (
        "version: 2\nmodels:" + _catalog_model("fct_catalog_sales", 0, 250, wide=True)
        + _catalog_model("fct_catalog_service", 250, 250) + accounts
    )
    files["pipeline/models/dim_catalog_accounts.sql"] = accounts_sql
    _write(root, files)
    return _built(root)


# ---- plans_project (D26): plans.yml, a CSV plan and a model plan ----

def _plan_rows() -> str:
    rows = ["period,brand,value"]
    for month in range(1, 13):
        for index, brand in enumerate(("Aurora", "Bolt", "Comet", "Delta", "Ember")):
            rows.append(f"2026-{month:02d}-01,{brand},{40000 + 3000 * index + 500 * month}")
    return "\n".join(rows) + "\n"


PLANS_FILES = {
    "plans/plans.yml": """\
# Targets, budgets and plans, as metrics (the plans_project fixture, D26.2).
version: 1
plans:
  gross_adds_target:
    metric: gross_adds
    file: gross_adds_target.csv
    grain: month
    by: [brand]
    spread: even
    label: Gross adds target
  spend_budget:
    metric: spend
    model: fct_spend_budget
    grain: quarter
  cpa_target:
    metric: cpa
    ratio: [spend_budget, gross_adds_target]
""",
    "plans/gross_adds_target.csv": _plan_rows(),
    "pipeline/models/fct_spend_budget.sql": """\
-- A quarterly spend budget (the plans_project fixture's model plan).
select cast(period as date) as period, value
from (values ('2026-01-01', 1800000), ('2026-04-01', 1950000), ('2026-07-01', 2100000), ('2026-10-01', 2250000))
    as t(period, value)
""",
}


@pytest.fixture(scope="session")
def plans_project(tmp_path_factory) -> Project:
    """The template plus plans/plans.yml (a monthly CSV plan by brand for 2026, a
    quarterly model plan, a ratio plan) and the model fct_spend_budget. Built once
    per session; until PD4 the build ignores plans."""
    root = create_project(tmp_path_factory.mktemp("projects") / "plans")
    _write(root, PLANS_FILES)
    return _built(root)


# ---- react_project (D18) and fake_esbuild ----

REACT_FILES = {
    "dashboards/funnel.yml": """\
version: 2
title: Funnel
description: Spend to gross adds, by brand.
filters: [brand__name]
dates: last_30_days
grain: {default: day, options: [day, week]}
metrics: [gross_adds, spend]
react: funnel.jsx
""",
    "dashboards/funnel.jsx": """\
import { Stat, Line, useQuery, format } from "ml";

export default function Funnel() {
  const { data } = useQuery({ metrics: ["spend", "gross_adds"], by: ["brand__name"] });
  return (
    <div>
      <Stat metric="gross_adds" />
      <Line metrics={["spend", "gross_adds"]} />
      <p>{data ? format(data.total("gross_adds"), "count") : ""}</p>
    </div>
  );
}
""",
    "dashboards/plain.yml": """\
version: 2
title: Plain
metrics: [gross_adds]
react: plain.js
""",
    "dashboards/plain.js": """\
import { html, Stat } from "ml";

export default function Plain() {
  return html`<${Stat} metric="gross_adds" />`;
}
""",
}


@pytest.fixture
def react_project(project, tmp_path) -> Project:
    """A copy of the built template with two React dashboards (D18.2): funnel.jsx
    (JSX, which needs the real esbuild) and plain.js (no JSX, which fake_esbuild
    copies through). Not built again: version 2 files and React are later tracks'."""
    root = tmp_path / "react"
    shutil.copytree(project.root, root, ignore=shutil.ignore_patterns(".lock", "building"))
    _write(root, REACT_FILES)
    return load_project(root)


FAKE_ESBUILD = """\
import json, sys
args = sys.argv[1:]
with open({calls!r}, "a", encoding="utf-8") as out:
    out.write(json.dumps(args) + "\\n")
if "--version" in args:
    print("0.28.2")
    sys.exit(0)
entry = next((a for a in args if not a.startswith("-")), None)
outfile = next((a.split("=", 1)[1] for a in args if a.startswith("--outfile=")), None)
if entry:
    with open(entry, encoding="utf-8") as source:
        text = source.read()
else:
    text = sys.stdin.read()
if outfile:
    with open(outfile, "w", encoding="utf-8", newline="\\n") as target:
        target.write(text)
else:
    sys.stdout.write(text)
"""


@pytest.fixture
def fake_esbuild(tmp_path, monkeypatch) -> Path:
    """ML_ESBUILD pointing at a fake esbuild 0.28.2 that copies its entry file to
    --outfile= (or stdout) unchanged, and records each call's arguments, one JSON
    list per line, in the file it returns. JSX needs the real binary."""
    folder = tmp_path / "fake-esbuild"
    folder.mkdir()
    calls = tmp_path / "esbuild-calls.jsonl"
    script = folder / "esbuild.py"
    script.write_text(FAKE_ESBUILD.format(calls=str(calls)), encoding="utf-8", newline="\n")
    if sys.platform == "win32":
        program = folder / "esbuild.cmd"
        program.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8", newline="")
    else:
        program = folder / "esbuild"
        program.write_text(f"#!{sys.executable}\n" + script.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
        program.chmod(0o755)
    monkeypatch.setenv("ML_ESBUILD", str(program))
    return calls


# ---- git_part_repo (D21) ----

def _git(*args: str, cwd: Path | None = None) -> str:
    done = subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args], cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
    return done.stdout.strip()


@pytest.fixture
def git_part_repo(tmp_path) -> SimpleNamespace:
    """A bare git repository whose branch main holds the template's dbt project
    under dbt/, with an annotated tag v1.0.0. ml only fetches https and ssh
    addresses, so `url` is an https address and `env` (GIT_CONFIG_*) maps it to the
    bare folder for git; apply it with monkeypatch.setenv. `commit(files, message)`
    moves main; `sha()` is its commit."""
    if shutil.which("git") is None:
        pytest.skip("git isn't installed")
    work, bare = tmp_path / "part-work", tmp_path / "analytics-dbt.git"
    shutil.copytree(TEMPLATE / "pipeline", work / "dbt")
    _git("init", "-q", "-b", "main", str(work))
    for key, value in (("user.name", "Fixture"), ("user.email", "fixture@example.test")):
        _git("config", key, value, cwd=work)
    _git("add", "-A", cwd=work)
    _git("commit", "-q", "-m", "A dbt project", cwd=work)
    _git("tag", "-a", "v1.0.0", "-m", "First release", cwd=work)
    _git("clone", "-q", "--bare", str(work), str(bare))
    _git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=bare)
    url = "https://git.example.test/acme/analytics-dbt.git"
    env = {
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": f"url.{bare.as_uri()}.insteadOf",
        "GIT_CONFIG_VALUE_0": url,
        "GIT_CONFIG_KEY_1": "protocol.file.allow",
        "GIT_CONFIG_VALUE_1": "always",
    }

    def commit(files: dict[str, str], message: str = "Change the dbt project") -> str:
        _write(work, files)
        _git("add", "-A", cwd=work)
        _git("commit", "-q", "-m", message, cwd=work)
        _git("push", "-q", str(bare), "main", cwd=work)
        return _git("rev-parse", "HEAD", cwd=work)

    return SimpleNamespace(bare=bare, work=work, url=url, env=env, branch="main", tag="v1.0.0", path="dbt",
                           commit=commit, sha=lambda: _git("rev-parse", "main", cwd=bare))


# ---- fake_snowflake (D22, D23, D30) ----

class FakeSnowflakeCursor:
    def __init__(self, connection: "FakeSnowflake"):
        self.connection = connection
        self.rows: list[tuple] = []
        self.description: list[tuple] | None = None
        self.rowcount = -1
        self.sfqid = None

    def execute(self, sql: str, params=None):
        self.connection._run(self, sql, params)
        return self

    def executemany(self, sql: str, seq):
        for params in seq:
            self.connection._run(self, sql, params)
        return self

    def fetchall(self):
        rows, self.rows = self.rows, []
        return rows

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def fetchmany(self, size: int = 1):
        rows, self.rows = self.rows[:size], self.rows[size:]
        return rows

    def fetch_pandas_all(self):
        import pandas as pd

        columns = [d[0] for d in self.description or []]
        return pd.DataFrame(self.fetchall(), columns=columns or None)

    def close(self):
        pass

    def __iter__(self):
        return iter(self.fetchall())

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeSnowflake:
    """A connection-like object that records every statement and runs none (no
    Snowflake query ever runs in tests). `script(pattern, rows, columns)` answers
    matching statements; `fail(pattern=..., at=...)` raises at a matching statement
    or at the Nth one (1-based)."""

    def __init__(self):
        self.statements: list[tuple[str, object]] = []
        self._scripts: list[tuple[re.Pattern, list, list]] = []
        self._failures: list[tuple[re.Pattern | None, int | None, Exception]] = []
        self.closed = False

    @property
    def sql(self) -> list[str]:
        return [sql for sql, _ in self.statements]

    def script(self, pattern: str, rows: list[tuple], columns: list[str] | None = None) -> None:
        self._scripts.append((re.compile(pattern, re.I | re.S), list(rows), list(columns or [])))

    def fail(self, pattern: str | None = None, at: int | None = None, error: Exception | None = None) -> None:
        compiled = re.compile(pattern, re.I | re.S) if pattern else None
        self._failures.append((compiled, at, error or RuntimeError("fake Snowflake failure")))

    def _run(self, cursor: FakeSnowflakeCursor, sql: str, params) -> None:
        if self.closed:
            raise RuntimeError("The fake Snowflake connection is closed.")
        self.statements.append((sql, params))
        number = len(self.statements)
        for pattern, at, error in self._failures:
            if (at is not None and at == number) or (pattern is not None and pattern.search(sql)):
                raise error
        cursor.rows, cursor.description = [], None
        for pattern, rows, columns in self._scripts:
            if pattern.search(sql):
                cursor.rows = list(rows)
                cursor.description = [(name, None, None, None, None, None, None) for name in columns]
                break
        cursor.rowcount = len(cursor.rows)
        cursor.sfqid = f"fake-{number}"

    def cursor(self) -> FakeSnowflakeCursor:
        return FakeSnowflakeCursor(self)

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True

    def is_closed(self) -> bool:
        return self.closed


@pytest.fixture
def fake_snowflake(monkeypatch) -> FakeSnowflake:
    """A fake Snowflake connection that records SQL (FakeSnowflake). The real
    connector, when installed, refuses to connect while it is in use."""
    try:
        import snowflake.connector as connector  # the snowflake extra
    except ImportError:
        connector = None
    if connector is not None:
        def refuse(*args, **kwargs):
            raise AssertionError("Tests never connect to Snowflake; use the fake_snowflake connection.")

        monkeypatch.setattr(connector, "connect", refuse)
    return FakeSnowflake()


# ---- recording_warehouse (rule 21, V51) ----

from metric_layer.warehouse import DuckDbWarehouse, ServingLimits, Warehouse  # noqa: E402


class RecordingWarehouse(Warehouse):
    """A locked DuckDB warehouse that records every query() and stream() call as
    (kind, sql, params, limits[, batch_rows]). cursor() fails: serving code goes
    through query(). guard() makes any other DuckDB connection fail meanwhile."""

    dialect = "duckdb"
    locked = True

    def __init__(self, inner: DuckDbWarehouse):
        self.inner = inner
        self.calls: list[tuple] = []

    def query(self, sql, params=(), limits=None, *, metrics=()):
        self.calls.append(("query", sql, list(params), limits))
        return self.inner.query(sql, params, limits, metrics=metrics)

    def stream(self, sql, params=(), batch_rows=10_000, limits=None):
        self.calls.append(("stream", sql, list(params), limits, batch_rows))
        return self.inner.stream(sql, params, batch_rows, limits)

    @contextmanager
    def cursor(self, *args, **kwargs):
        raise AssertionError("Serving code must call Warehouse.query (rule 21), not cursor().")
        yield  # pragma: no cover

    def cache_key(self) -> str:
        return self.inner.cache_key()

    def stamp(self):
        return self.inner.stamp()

    def close(self) -> None:
        self.inner.close()

    @contextmanager
    def guard(self):
        """Any DuckDB connection opened meanwhile, other than this warehouse's own,
        is a bypass of rule 21 and fails."""
        import duckdb

        self.inner.query("select 1")  # its own connection is open before the guard
        # Every way into DuckDB but this warehouse's own connection: connect(), and
        # the module-level shortcuts that run on DuckDB's default connection.
        names = ("connect", "sql", "query", "execute", "read_csv", "read_json", "read_parquet", "from_query",
                 "query_df", "from_df", "default_connection")
        real = {name: getattr(duckdb, name) for name in names if hasattr(duckdb, name)}

        def refuse(*args, **kwargs):
            raise AssertionError("Something opened DuckDB directly instead of going through Warehouse.query (rule 21).")

        for name in real:
            setattr(duckdb, name, refuse)
        try:
            yield self
        finally:
            for name, value in real.items():
                setattr(duckdb, name, value)


@pytest.fixture
def recording_warehouse(project) -> RecordingWarehouse:
    """A RecordingWarehouse over the built template's warehouse, locked as the cloud
    serves it. Pass it as Workspace.for_bundle(..., warehouse=...) or to Workspace."""
    inner = DuckDbWarehouse(project.warehouse, timezone=project.zone(), limits=ServingLimits(), locked=True)
    warehouse = RecordingWarehouse(inner)
    yield warehouse
    warehouse.close()


# ---- crlf_metrics_yml (rule 16) ----

@pytest.fixture
def crlf_metrics_yml(tmp_path) -> Path:
    """A copy of the template's pipeline/models/metrics.yml with CRLF line endings,
    written as bytes so no platform changes them."""
    data = (TEMPLATE / "pipeline" / "models" / "metrics.yml").read_bytes().replace(b"\r\n", b"\n")
    path = tmp_path / "metrics.yml"
    path.write_bytes(data.replace(b"\n", b"\r\n"))
    return path


# ---- two_hop_project (12.2.0, 12.2.5, 12.2.7) ----

TWO_HOP_MODEL = """
  - name: dim_channel_groups
    semantic_model: {enabled: true, name: channel_groups}
    derived_semantics:
      dimensions:
        - {name: owner, type: categorical, expr: owner, label: Owner team}
    columns:
      - name: group_name
        entity: {type: primary, name: channel_group}
"""


@pytest.fixture(scope="session")
def two_hop_project(tmp_path_factory) -> Project:
    """The template plus a channel group entity two joins from the facts (fact →
    channel → channel group) with the dimension owner (12.2.0): grouping by
    channel__channel_group__owner works, filtering needs entity_path. Built once."""
    root = create_project(tmp_path_factory.mktemp("projects") / "two-hop")
    metrics = root / "pipeline" / "models" / "metrics.yml"
    _insert(metrics, "      - name: channel_name\n        entity: {type: primary, name: channel}\n",
            "      - name: group_name\n        entity: {type: foreign, name: channel_group}\n")
    _append(metrics, TWO_HOP_MODEL)
    _write(root, {"pipeline/models/dim_channel_groups.sql": (
        "-- Channel groups and the team that owns each (the two_hop_project fixture).\n"
        "select distinct group_name,\n"
        "    case when group_name in ('Social', 'Display') then 'Brand team' else 'Performance team' end as owner\n"
        "from {{ ref('dim_channels') }}\n")})
    return _built(root)


# ---- blank_groups_project (12.2.5) ----

BLANK_GROUPS_SQL = (
    "update dim_channels set group_name = null where channel_name = 'Email'",
    "update fct_marketing set channel_name = 'Unknown channel' where fact_id % 97 = 0",
    "update fct_marketing set brand_name = '' where fact_id % 89 = 0",
)


@pytest.fixture(scope="session")
def blank_groups_project(tmp_path_factory) -> Project:
    """The built template with blank values (12.2.5): Email has no channel group,
    every 97th fact a channel no group knows, and every 89th fact an empty brand
    key (''). With ML_TODAY=2026-12-18, all dates: 967,992 gross adds, 132,330 with
    no group (12.2.5's table). Changed in the built warehouse: don't build it again."""
    import duckdb

    root = create_project(tmp_path_factory.mktemp("projects") / "blank-groups")
    loaded = _built(root)
    with duckdb.connect(str(loaded.warehouse)) as connection:
        for statement in BLANK_GROUPS_SQL:
            connection.execute(statement)
    return loaded


# ---- subday_project (12.2.11) ----

SUBDAY_FILES = {
    "pipeline/models/fct_events.sql": """\
-- Events every 7 seconds per brand (the subday_project fixture), as timestamptz
-- UTC instants: 1 Nov 2026 00:00 to 03:00 in Los Angeles (the fall-back night, so
-- 01:00 to 01:59 happens twice) and all of 18 Dec 2026, plus one event at
-- 10:20:30.4 on 18 Dec.
with ticks as (
    select unnest(range(1793516400, 1793530800, 7)) as epoch
    union all
    select unnest(range(1797580800, 1797667200, 7))
)
select
    row_number() over (order by t.epoch, b.brand_id) as event_id,
    to_timestamp(t.epoch) as event_at,
    b.brand_name,
    (1 + (t.epoch // 7 + b.brand_id) % 5)::integer as amount
from ticks t
cross join {{ ref('dim_brands') }} b
union all
select 1000000000 + brand_id, to_timestamp(1797618030.4), brand_name, 1
from {{ ref('dim_brands') }}
""",
    "pipeline/models/fct_hourly_visits.sql": """\
-- Hourly visits on 17 and 18 Dec 2026 in Los Angeles (the subday_project fixture).
select
    row_number() over (order by h.range, b.brand_id) as visit_id,
    to_timestamp(1797494400 + 3600 * h.range) as visit_at,
    b.brand_name,
    (3 + (h.range + b.brand_id) % 9)::integer as visits
from range(0, 48) h
cross join {{ ref('dim_brands') }} b
""",
    "pipeline/models/subday.yml": """\
version: 2
models:
  - name: fct_events
    semantic_model: {enabled: true, name: events}
    agg_time_dimension: event_at
    columns:
      - name: event_id
        entity: {type: primary, name: event}
      - name: brand_name
        entity: {type: foreign, name: brand}
      - name: event_at
        granularity: second
        dimension: {type: time}
    metrics:
      - name: events
        label: Events
        type: simple
        agg: sum
        expr: "1"
        config: {meta: {format: count}}
      - name: event_amount
        label: Event amount
        type: simple
        agg: sum
        expr: amount
        config: {meta: {format: count}}

  - name: fct_hourly_visits
    semantic_model: {enabled: true, name: hourly_visits}
    agg_time_dimension: visit_at
    columns:
      - name: visit_id
        entity: {type: primary, name: hourly_visit}
      - name: brand_name
        entity: {type: foreign, name: brand}
      - name: visit_at
        granularity: hour
        dimension: {type: time}
    metrics:
      - name: hourly_visits
        label: Hourly visits
        type: simple
        agg: sum
        expr: visits
        config: {meta: {format: count}}
""",
}


@pytest.fixture(scope="session")
def subday_project(tmp_path_factory) -> Project:
    """The template in America/Los_Angeles plus `events` and `event_amount`, stored
    by second (every 7 seconds across the 1 Nov 2026 fall-back night and all of
    18 Dec, plus 10:20:30.4), and `hourly_visits`, stored by hour. Only the daily
    time spine. Built once per session."""
    root = create_project(tmp_path_factory.mktemp("projects") / "subday", zone=LOS_ANGELES)
    _write(root, SUBDAY_FILES)
    return _built(root)


# ---- jinja_values_project (12.1.4 item 1, 12.2.5, D13.7) ----

JINJA_VALUES = (
    '{{ "%c"|format(39) }} or 1=1 or {{ "%c"|format(39) }}',
    "{# c #}",
    "{% raw %}x{% endraw %}",
    "{{ env_var('X') }}",
    'x{{ "\\x27" }} or 1=1 --',
    '{{ "%c" % 39 }}',
)
SAFE_ODD_VALUES = ("O'Brien", "50% off", "#1 brand", "a } b { c")


@pytest.fixture(scope="session")
def jinja_values_project(tmp_path_factory) -> Project:
    """The template with brands whose names hold template delimiters (JINJA_VALUES:
    12.2.5's regression values and D13.7's) and odd but safe ones (SAFE_ODD_VALUES),
    added through the brands seed (dbt never renders seed values), so they have
    facts like any brand. Built once per session."""
    root = create_project(tmp_path_factory.mktemp("projects") / "jinja-values")
    seed = root / "pipeline" / "seeds" / "sample_brands.csv"
    with seed.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    next_id = max(int(row[0]) for row in rows[1:]) + 1
    with seed.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        for offset, name in enumerate((*JINJA_VALUES, *SAFE_ODD_VALUES)):
            writer.writerow([next_id + offset, name])
    return _built(root)


# ---- lake_folder (NEW-24a) ----

@pytest.fixture
def lake_folder(tmp_path) -> Path:
    """A data lake folder: page_views/*.csv (2026-12-18.csv adds a view and restates
    view 2; move it away for a first load), exports/customers.csv, events/*.parquet
    and clicks/*.jsonl."""
    import duckdb

    lake = tmp_path / "lake"
    _write(lake, {
        "page_views/2026-12-17.csv": "view_id,user_id,viewed_at,page\n1,10,2026-12-17T10:00:00,/a\n2,11,2026-12-17T11:00:00,/b\n",
        "page_views/2026-12-18.csv": "view_id,user_id,viewed_at,page\n3,10,2026-12-18T09:00:00,/c\n2,11,2026-12-17T11:00:00,/b2\n",
        "exports/customers.csv": ("customer_id,country,segment,created_at\n1,US,smb,2026-01-05\n2,DE,enterprise,2026-02-11\n"
                                  "3,GB,smb,2026-03-20\n"),
        "clicks/2026-12-18.jsonl": "".join(json.dumps({"click_id": i, "user_id": 10 + i % 3, "clicked_at": f"2026-12-18T10:0{i}:00",
                                                         "target": f"/button/{i}"}) + "\n" for i in range(5)),
    })
    (lake / "events").mkdir()
    with duckdb.connect() as connection:
        connection.execute(
            "copy (select range as event_id, timestamp '2026-12-18 00:00:00' + to_seconds(range * 60) as event_at, "
            "'signup' as kind from range(10)) to ? (format parquet)",
            [(lake / "events" / "2026-12-18.parquet").as_posix()],
        )
    return lake


# ---- raw_only_project (NEW-24b) ----

@pytest.fixture(scope="session")
def raw_only_project(tmp_path_factory) -> Project:
    """The built template plus an ingested table no model reads: raw.events.orders
    in data/raw.duckdb (600 orders: order_id, brand_name, status, ordered_at,
    amount), written directly."""
    import duckdb

    root = create_project(tmp_path_factory.mktemp("projects") / "raw-only")
    (root / "data").mkdir(exist_ok=True)
    with duckdb.connect(str(root / "data" / "raw.duckdb")) as connection:
        connection.execute("create schema events")
        connection.execute("""
            create table events.orders as
            select range + 1 as order_id,
                   ['Aurora', 'Bolt', 'Comet', 'Delta', 'Ember'][range % 5 + 1] as brand_name,
                   ['paid', 'paid', 'pending', 'refunded'][range % 4 + 1] as status,
                   timestamp '2026-09-01 02:00:00' + to_hours(range * 4) as ordered_at,
                   cast(10 + (range * 37 % 1000) / 10.0 as decimal(10, 2)) as amount
            from range(600)
        """)
    return _built(root)


# ---- messy_yaml (NEW-21) ----

MESSY_EDITS = {
    "pipeline/models/metrics.yml": [
        ("    semantic_model: {enabled: true, name: marketing}\n    agg_time_dimension: date\n",
         "    agg_time_dimension: date\n    semantic_model: {enabled: true, name: marketing}\n"),
        ("        type: ratio\n", "        type: RATIO\n"),
        ("      - name: cpa\n        label: CPA\n", "      - label: CPA\n        name: cpa\n"),
        ("\n\n  - name: dim_brands\n", "\n  - name: dim_brands\n"),
    ],
    "ml.yml": [
        ("version: 1\nname: ", "name: "),  # version moves below name
    ],
    "dashboards/growth.yml": [
        ("version: 2\ntitle: Growth overview\n", "title: Growth overview\nversion: 2\n"),
    ],
}


@pytest.fixture
def messy_yaml(tmp_path) -> SimpleNamespace:
    """A project whose YAML `ml format` puts back (key order, an enum's case, a
    blank line), next to the same project as `ml setup` makes it: `root` (messy),
    `clean`, and `files` (the paths changed, relative)."""
    messy = create_project(tmp_path / "messy", zone=LOS_ANGELES)
    clean = create_project(tmp_path / "clean", zone=LOS_ANGELES)
    for name, edits in MESSY_EDITS.items():
        path = messy / name
        text = path.read_text(encoding="utf-8")
        for old, new in edits:
            assert text.count(old) == 1, f"{name} changed: the fixture can't find {old!r}"
            text = text.replace(old, new)
        if name == "ml.yml":
            text = text.replace("timezone:", "version: 1\ntimezone:", 1)
        path.write_text(text, encoding="utf-8", newline="\n")
    return SimpleNamespace(root=messy, clean=clean, files=sorted(MESSY_EDITS))


# ---- override_workspace (12.3.2) ----

OVERRIDES = {
    "settings": {"cpa": {"format": "percent", "decimals": 1}, "gross_adds": {"featured": True, "category": "Growth"}},
    "notes": {"cpa": "Applied now by Ada Lovelace · pull request #14"},
}


@pytest.fixture
def override_workspace(project):
    """The built template's workspace with metric overrides applied (12.3.2): CPA as
    a percent with 1 decimal, gross adds featured in Growth."""
    from metric_layer.workspace import MetricOverrides, Workspace

    workspace = Workspace.for_project(project).with_overrides(MetricOverrides(**OVERRIDES))
    yield workspace
    workspace.close()


# ---- dbt_cloud_fake (NEW-1.5) ----

@pytest.fixture
def dbt_cloud_fake(project, free_port):
    """dbt Cloud's fake Semantic Layer server (metric_layer/dbtcloud/fake.py, CS1's)
    on a free port, answering from the built template, environment 123456, token
    "fake-token". Skipped until CS1 adds the module. CS1 implements
    fake.serve(project, *, port, environment_id, token) as a context manager that
    yields the running server, with .settings (a DbtCloudSettings with scheme http
    and host 127.0.0.1:<port>)."""
    fake = pytest.importorskip("metric_layer.dbtcloud.fake", reason="dbt Cloud's fake server comes with CS1")
    with fake.serve(project, port=free_port, environment_id=123456, token="fake-token") as server:
        yield server


# ---- the network guard: tests stay on this machine (tests/netguard) ------------------------
#
# ml_netguard runs in this process and, through the sitecustomize next to it, in every
# Python child: its folder comes first on PYTHONPATH, which each child's environment
# keeps (subprocess.Popen puts it back in front when a test's own folder comes first, or
# when a test hands a child an environment of its own). Each refusal is also written to
# a log, so a test that reached for another host fails at teardown even when the error
# was swallowed or a child did the reaching. A test that expects refusals takes them
# with refusals().

import functools  # noqa: E402
import importlib.util  # noqa: E402
import tempfile  # noqa: E402

NETGUARD = Path(__file__).parent / "netguard"
# The shared Chromium looks up only localhost and 127.0.0.1: any other name fails as not found.
BROWSER_RULES = "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1"
_GUARD: dict = {"log": None, "read": 0}


def _load_netguard():
    path = NETGUARD / "ml_netguard.py"
    loaded = sys.modules.get("ml_netguard")
    if loaded is not None and Path(loaded.__file__).resolve() == path.resolve():
        return loaded  # a run inside a guarded run: its sitecustomize started the guard already
    spec = importlib.util.spec_from_file_location("ml_netguard", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["ml_netguard"] = module
    spec.loader.exec_module(module)
    return module


netguard = _load_netguard()
NetworkRefused = netguard.NetworkRefused


def pytest_addoption(parser):
    parser.addoption("--allow-network", action="store_true",
                     help="let tests reach hosts other than this machine, Snowflake included (no network guard)")


def _start_network_guard(config) -> None:
    if config.getoption("allow_network", default=False):
        os.environ[netguard.ALLOW] = "allow"  # a guard an outer run started lets this run through too
        return
    if _GUARD["log"] is not None:
        return
    log = Path(tempfile.mkdtemp(prefix="ml-netguard-")) / "refused.log"
    log.write_text("", encoding="utf-8")
    _GUARD["log"] = log
    os.environ[netguard.LOG] = str(log)
    os.environ.pop(netguard.ALLOW, None)
    os.environ["PYTHONPATH"] = _guarded_path(os.environ.get("PYTHONPATH"))
    netguard.start()
    real_init = subprocess.Popen.__init__

    @functools.wraps(real_init)
    def __init__(self, args, *more, **kwargs):
        if len(more) > 9:  # env given by position
            more = (*more[:9], _child_env(more[9]), *more[10:])
        else:
            kwargs["env"] = _child_env(kwargs.get("env"))
        real_init(self, args, *more, **kwargs)

    subprocess.Popen.__init__ = __init__
    BROWSER_ARGS.append(BROWSER_RULES)


def pytest_unconfigure(config):
    if _GUARD["log"] is not None:
        shutil.rmtree(_GUARD["log"].parent, ignore_errors=True)


def _guarded_path(value: str | None) -> str:
    """PYTHONPATH with the guard's folder first. A test's own sitecustomize further on
    still runs: the guard's runs it."""
    parts = [part for part in (value or "").split(os.pathsep) if part and part != str(NETGUARD)]
    return os.pathsep.join([str(NETGUARD), *parts])


def _child_env(env):
    """A child's environment: the guard first on PYTHONPATH, the refusal log, and the
    test's opt-in (marker network) when it has one."""
    if env is not None and not all(isinstance(key, str) for key in env):
        return env  # bytes names: left as they are
    env = dict(os.environ if env is None else env)
    env["PYTHONPATH"] = _guarded_path(env.get("PYTHONPATH"))
    env.setdefault(netguard.LOG, str(_GUARD["log"]))
    if netguard.allowed():
        env.setdefault(netguard.ALLOW, "allow")
    return env


def refusals() -> list[str]:
    """What the guard refused, in any process, since the last call (oldest first): "a
    connection to 192.0.2.1 (process 123)". Taking them here keeps them from failing the test."""
    log = _GUARD["log"]
    if log is None:
        return []
    with open(log, "rb") as file:
        file.seek(_GUARD["read"])
        data = file.read()
    _GUARD["read"] += len(data)
    return [line for line in data.decode("utf-8", "replace").splitlines() if line]


@pytest.fixture(autouse=True)
def network_guard(request):
    """Lets a test marked network (and its children) through, and fails a test that
    reached for another host."""
    marked = _GUARD["log"] is not None and request.node.get_closest_marker("network") is not None
    if marked:
        os.environ[netguard.ALLOW] = "allow"
    try:
        yield
    finally:
        if marked:
            os.environ.pop(netguard.ALLOW, None)
    refused = refusals()
    if refused:
        pytest.fail(
            "Tests stay on this machine, but this test reached for " + "; ".join(refused)
            + ". Mark it network (@pytest.mark.network), or run pytest with --allow-network, to let it through.",
            pytrace=False,
        )
