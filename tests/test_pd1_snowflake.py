"""V26 (Part 11, D11; Part 12, 12.2.11): hours, minutes, seconds and fiscal grains
compile for Snowflake offline. The template (its hourly sample and fiscal spine
columns) plus ticks stored by second is parsed by dbt-snowflake in the guarded
process of test_snowflake_offline, and ml's engine compiles against a Snowflake
warehouse that refuses to connect. Nothing runs on Snowflake (A28 runs it later)."""

from __future__ import annotations

import subprocess
import sys
import time
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

pytestmark = pytest.mark.snowflake
snowflake_connector = pytest.importorskip("snowflake.connector")

from test_hours import TICKS_SQL, TICKS_YML  # noqa: E402
from test_snowflake_offline import (  # noqa: E402
    BASE,
    GUARD,
    WINDOWS_BASICS,
    key,  # noqa: F401 (a fixture)
    method_env,
    prepare_like_ml_build,
    refuse_connect,
)

from metric_layer import dbt, ranges  # noqa: E402
from metric_layer.project import load_project  # noqa: E402
from metric_layer.targets import SnowflakeSettings  # noqa: E402
from metric_layer.warehouse import SnowflakeBuild, SnowflakeWarehouse  # noqa: E402

LA = ZoneInfo("America/Los_Angeles")
NOW = datetime(2026, 12, 18, 14, 30, 30, tzinfo=LA)
TODAY = NOW.date()


@pytest.fixture(scope="module")
def sf_time(tmp_path_factory, key):  # noqa: F811
    from metric_layer.engine import Engine
    from metric_layer.scaffold import create_project

    root = create_project(tmp_path_factory.mktemp("sf-time") / "demo", zone="America/Los_Angeles")
    (root / "ml.yml").write_text((root / "ml.yml").read_text(encoding="utf-8")
                                 + "calendar:\n  fiscal_year_starts: february\n", encoding="utf-8")
    (root / "pipeline" / "models" / "fct_ticks.sql").write_text(TICKS_SQL, encoding="utf-8")
    (root / "pipeline" / "models" / "ticks.yml").write_text(TICKS_YML, encoding="utf-8")
    project = load_project(root)
    env = {**BASE, **method_env("key_pair", key)}
    target = project.target("snowflake", env=env)
    settings = SnowflakeSettings.from_env(env, base=target.settings)
    prepare_like_ml_build(project, target, settings, env)
    context = SnowflakeBuild(project, target, today=TODAY, timezone="America/Los_Angeles", settings=settings,
                             atomic=False)
    guard = tmp_path_factory.mktemp("guard") / "dbt_guarded.py"
    guard.write_text(GUARD, encoding="utf-8")
    child = dbt.dbt_env(context, base={**env, **WINDOWS_BASICS, "PATH": "/usr/bin:/bin", "HOME": str(root),
                                        "HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"})
    started = time.monotonic()
    done = subprocess.run([sys.executable, "-I", str(guard), "parse", "--no-partial-parse", *dbt.dbt_args(context)],
                          env=child, capture_output=True, text=True, encoding="utf-8", cwd=root / "pipeline")
    output = done.stdout + done.stderr
    assert "success=True connect_attempts=0" in output, output[-3000:]
    warehouse = SnowflakeWarehouse(settings, connect=refuse_connect)
    engine = Engine(project.dbt_target / "semantic_manifest.json", warehouse)
    engine.calendar = project.calendar
    return SimpleNamespace(engine=engine, project=project, seconds=time.monotonic() - started)


def _compiled(sf_time, metric: str, grain: str, phrase: str) -> str:
    found = ranges.resolve(phrase, TODAY, now=NOW, calendar=sf_time.project.calendar)
    return sf_time.engine.compile([metric], [f"metric_time__{grain}"], start=found.start, end=found.end,
                                  **ranges.instants(found))


@pytest.mark.parametrize(("metric", "grain", "phrase", "bounds"), [
    ("visits", "hour", "last_24_hours", ("'2026-12-17 15:00:00-08:00'", "'2026-12-18 14:00:00-08:00'")),
    # bounds at the metric's own grain, to now (12.2.11 rule 1): ticks are stored by second
    ("ticks", "minute", "last_30_minutes", ("'2026-12-18 14:01:00-08:00'", "'2026-12-18 14:30:30-08:00'")),
    ("ticks", "second", "last_90_seconds", ("'2026-12-18 14:29:01-08:00'", "'2026-12-18 14:30:30-08:00'")),
])
def test_hours_minutes_and_seconds_compile_for_snowflake(sf_time, metric, grain, phrase, bounds):
    sql = _compiled(sf_time, metric, grain, phrase)
    assert f"DATE_TRUNC('{grain}'" in sql and "TIME_BUCKET" not in sql.upper()
    assert all(bound in sql for bound in bounds), sql
    assert "::" not in sql  # no DuckDB casts


@pytest.mark.parametrize("grain", ["fiscal_quarter", "fiscal_year"])
def test_fiscal_grains_compile_for_snowflake(sf_time, grain):
    sql = _compiled(sf_time, "gross_adds", grain, "this_fiscal_year")
    assert f"{grain}_start" in sql.lower(), sql  # the spine's column of the custom granularity
    assert "TIME_BUCKET" not in sql.upper() and "::" not in sql
    assert sf_time.project.calendar.kind == "months"
