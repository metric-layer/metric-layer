"""F0-seams-11: the seams Parts 11 and 12 add to the foundation (contract Part 11,
11.6.3; Part 12, 12.5.1). Stubs keep today's behaviour; tests of a stub's own
behaviour skip once its track has filled the module (its STUB marker is gone)."""

from __future__ import annotations

import ast
import hashlib
import importlib
import io
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from metric_layer import __version__, literals, oscompat, yamlio
from metric_layer.files import FileError, ProjectError
from metric_layer.project import load_project
from metric_layer.scaffold import create_project

SRC = Path(__file__).resolve().parents[1] / "src" / "metric_layer"


def stub(name: str):
    """The module, or a skip once its track has filled it."""
    module = importlib.import_module(f"metric_layer.{name}")
    if getattr(module, "STUB", None) != "F0-seams-11":
        pytest.skip(f"{name} isn't a stub any more")
    return module


def python_files() -> list[Path]:
    return sorted(path for path in SRC.rglob("*.py") if "template" not in path.parts)


# ---- oscompat and rules 16 to 19 (F-1, F-2) ---------------------------------------------

OS_CALLS = ("fcntl", "msvcrt", "os.killpg", "start_new_session", "signal.SIGKILL", "os.replace", "/etc/localtime")


def test_os_specific_calls_live_only_in_oscompat():
    """Rule 18: these appear nowhere in the package but oscompat.py."""
    found = []
    for path in python_files():
        if path.name == "oscompat.py":
            continue
        text = path.read_text(encoding="utf-8")
        found += [f"{path.relative_to(SRC).as_posix()}: {call}" for call in OS_CALLS if call in text]
    assert found == []


def _text_io_without_encoding(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    problems = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func, keywords = node.func, {k.arg for k in node.keywords}
        name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
        if name in ("read_text", "write_text") and isinstance(func, ast.Attribute):
            needs = "encoding" not in keywords
        elif name == "open" and not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                                     and func.value.id in ("webbrowser", "os", "tarfile", "gzip")):
            args = node.args[1:] if isinstance(func, ast.Name) else node.args
            if isinstance(func, ast.Attribute) and args and not (
                    isinstance(args[0], ast.Constant) and isinstance(args[0].value, str) and set(args[0].value) <= set("rwxabt+")):
                continue  # not Path.open(mode): an opener's open(url), as urllib's
            mode = next((a.value for a in args[:1] if isinstance(a, ast.Constant) and isinstance(a.value, str)), "r")
            mode = next((k.value.value for k in node.keywords if k.arg == "mode" and isinstance(k.value, ast.Constant)), mode)
            needs = "b" not in mode and "encoding" not in keywords
        elif name in ("run", "Popen", "check_output") and any(
                k.arg in ("text", "universal_newlines") and isinstance(k.value, ast.Constant) and k.value.value for k in node.keywords):
            needs = "encoding" not in keywords
        else:
            continue
        if needs:
            problems.append(f"{path.relative_to(SRC).as_posix()}:{node.lineno} {name}")
    return problems


def test_every_text_read_and_write_names_utf8():
    """Rule 16: no open, read_text, write_text or text-mode child process relies on
    the platform's encoding (CI also runs with -W error::EncodingWarning)."""
    assert [problem for path in python_files() for problem in _text_io_without_encoding(path)] == []


def test_children_get_utf8_and_no_iana_zone_on_windows(monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", False)  # POSIX first, on every OS
    env = oscompat.child_env({"TZ": "Europe/London", "PATH": "/bin"})
    assert env["PYTHONUTF8"] == "1" and env["PYTHONIOENCODING"] == "utf-8" and env["TZ"] == "Europe/London"
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    assert "TZ" not in oscompat.child_env({"TZ": "Europe/London"})  # rule 19
    assert oscompat.child_env({"TZ": "CET-1CEST"})["TZ"] == "CET-1CEST"  # a POSIX rule, not an IANA name, passes


def test_dbt_gets_no_tz_on_windows(project_copy, monkeypatch):
    from metric_layer.dbt import dbt_env
    from metric_layer.warehouse import begin_build

    context = begin_build(project_copy, project_copy.target(), today=project_copy.today(), timezone="Europe/London", partial=True)
    try:
        monkeypatch.setattr(oscompat, "WINDOWS", False)  # POSIX first, on every OS
        env = dbt_env(context, base={})
        assert env["TZ"] == "Europe/London" and env["PYTHONUTF8"] == "1"
        assert env["ML_WAREHOUSE_PATH"] == Path(context.warehouse_path).as_posix()  # rule 17
        monkeypatch.setattr(oscompat, "WINDOWS", True)
        assert "TZ" not in dbt_env(context, base={})
    finally:
        context.close()


def test_the_console_writes_utf8_in_a_pipe(monkeypatch):
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="ascii")
    monkeypatch.setattr(sys, "stdout", stream)
    oscompat.configure_console()
    print("✓ 1/3  pipeline")
    stream.flush()
    assert raw.getvalue().decode("utf-8") == "✓ 1/3  pipeline" + os.linesep  # a text stream's own line ending


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
def test_terminate_tree_stops_a_child_and_what_it_started(tmp_path):
    script = tmp_path / "parent.py"
    script.write_text(
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(60)\n", encoding="utf-8")
    parent = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True, encoding="utf-8",
                              **oscompat.popen_kwargs())
    grandchild = int(parent.stdout.readline())
    oscompat.terminate_tree(parent, grace=5)
    assert parent.poll() is not None
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if not oscompat.running(grandchild):  # never os.kill(pid, 0): Ctrl+C to the whole console on Windows
            break
        time.sleep(0.05)
    else:
        pytest.fail("the grandchild kept running")
    parent.stdout.close()


def test_dbt_is_found_next_to_python():
    path = oscompat.executable("dbt")
    assert path.parent == Path(sys.executable).parent and path.exists()
    assert oscompat.file_url(Path("/tmp/x")).startswith("file:///")


def test_the_lock_is_exclusive_across_processes(tmp_path):
    path = tmp_path / ".lock"
    with open(path, "a+", encoding="utf-8") as handle:
        assert oscompat.lock_exclusive(handle.fileno())
        code = ("import sys; sys.path.insert(0, %r)\nfrom metric_layer import oscompat\n"
                "f = open(%r, 'a+', encoding='utf-8')\nprint(oscompat.lock_exclusive(f.fileno()))") % (str(SRC.parent), str(path))
        other = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert other.stdout.strip() == "False", other.stderr
        oscompat.unlock(handle.fileno())


# ---- literals.py (Part 12, 12.1.4 item 1) ------------------------------------------------

REGRESSION_VALUES = (
    '{{ "%c"|format(39) }} or 1=1 or {{ "%c"|format(39) }}',
    "{# c #}",
    "{% raw %}x{% endraw %}",
    'x{{ "\\x27" }} or 1=1 --',
    '{{ "%c" % 39 }}',
    "a }} b",
    "50 %} off",
    "x #} y",
)


@pytest.mark.parametrize("value", REGRESSION_VALUES)
def test_template_delimiters_are_refused(value):
    for write in (literals.check_value, literals.literal, lambda v: literals.literal(v, "snowflake")):
        with pytest.raises(ProjectError, match=r"^Values with \{\{ or \{% can't be used as filters\.$"):
            write(value)


def test_quotes_are_doubled_and_backslashes_refused():
    assert literals.literal("O'Brien") == "'O''Brien'"
    assert literals.literal("O'Brien", "Snowflake") == "'O''Brien'"
    for value in ("50% off", "#1 brand", "a } b { c", "Aurora"):
        assert literals.literal(value) == f"'{value}'"
    with pytest.raises(ProjectError, match=r"^Values with a backslash can't be used as filters\.$"):
        literals.literal("Au\\rora")
    with pytest.raises(ProjectError, match="Values with a quote, like O'Brien, can't be filtered on bigquery yet."):
        literals.literal("O'Brien", "bigquery")


def test_only_literals_quotes_values_into_templates():
    """12.5.1 item 7: no other code doubles quotes to write a value into a
    template. (warehouse.py quotes a file path for ATTACH, not a filter.)"""
    found = []
    for path in python_files():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"""replace\(\s*["']'["']\s*,\s*["']''["']\s*\)|replace\(\s*"\\?'"\s*,""", line):
                found.append(f"{path.relative_to(SRC).as_posix()}:{number}")
    assert found == ["literals.py:34", "warehouse.py:315"] or all(
        f.startswith(("literals.py", "warehouse.py", "dbtcloud/where.py")) for f in found), found


# ---- yamlio.py (Part 12, 12.3.4) ----------------------------------------------------------

DASHBOARD = """\
version: 1
title: Growth
blocks:

  # the headline
  - stat: gross_adds   # inline
    label: "Gross adds"

  # a chart
  - line: spend
    filters:
      brand: [a, b]

  - table: cpa
    by: [brand__name]  # flow
  # after the list
other: 1
"""


def test_template_yaml_round_trips_byte_for_byte():
    from metric_layer.scaffold import TEMPLATE

    for path in sorted(TEMPLATE.rglob("*.yml")):
        text = path.read_text(encoding="utf-8")
        assert yamlio.dump(yamlio.load(text)) == text, path.name


def test_a_block_moves_with_the_comments_above_it():
    data = yamlio.load(DASHBOARD)
    yamlio.move_block(data["blocks"], 0, 2)
    moved = yamlio.dump(data)
    assert moved.index("# a chart") < moved.index("- line: spend") < moved.index("- table: cpa")
    assert moved.index("- table: cpa") < moved.index("# the headline") < moved.index("- stat: gross_adds   # inline")
    assert moved.index("- stat: gross_adds") < moved.index("# after the list")  # the list's end stays at the end
    back = yamlio.load(moved)
    yamlio.move_block(back["blocks"], 2, 0)
    assert yamlio.dump(back) == DASHBOARD
    flow = yamlio.load("tags: ['y', z, \"x\"]\n")
    yamlio.move_block(flow["tags"], 2, 0)
    assert yamlio.dump(flow) == "tags: [\"x\", 'y', z]\n"


def test_new_keys_go_before_the_blank_line():
    data = yamlio.load(DASHBOARD)
    yamlio.set_in(data, ["blocks", 0, "width"], "two_thirds")
    yamlio.set_in(data, ["blocks", 1, "filters", "channel"], ["Email"])
    yamlio.set_in(data, ["blocks", 2, "by"], ["brand__name", "channel__name"])
    yamlio.set_in(data, ["meta", "owner"], "ada")
    text = yamlio.dump(data)
    assert '    label: "Gross adds"\n    width: two_thirds\n\n  # a chart\n' in text
    assert "      brand: [a, b]\n      channel:\n        - Email\n\n  - table" in text
    assert text.endswith("other: 1\nmeta:\n  owner: ada\n")
    data = yamlio.load("metrics:\n  - name: a\n\n  - name: b\n")
    yamlio.set_in(data, ["metrics", 2], {"name": "c"})
    assert yamlio.dump(data) == "metrics:\n  - name: a\n\n  - name: b\n\n  - name: c\n"
    with pytest.raises(TypeError, match="other holds a int"):
        yamlio.set_in(yamlio.load(DASHBOARD), ["other", "x"], 1)


def test_yaml_errors_name_the_line():
    with pytest.raises(FileError) as found:
        yamlio.load("a: 1\nb: 2\na: 3\n", "ml.yml")
    assert found.value.line == 3 and "Duplicate key a on lines 1 and 3." in str(found.value)
    with pytest.raises(FileError) as found:
        yamlio.load("a:\n  - b\n c: 1\n", "x.yml")
    assert found.value.line == 3
    assert yamlio.load("") == {} and yamlio.sha("abc") == hashlib.sha256(b"abc").hexdigest()


MOVE_SHAPES = [
    "items:\n  - one   # first\n  # above two\n  - two\n  - \"three\"\n\n  - 'four'\n",
    "rows:\n  - row:\n      - stat: a\n      - stat: b\n\n  # comment\n  - row:\n      - stat: c\n",
    ("blocks:\n  # first\n  - stat: a   # one\n    by: [x]\n\n  # second\n  - line: b\n    filters:\n      brand: [a, b]\n\n"
     "  - table: c\n    nested:\n      - x\n      - y   # last of nested\n\n  # fourth\n  - bar: d\n# end\nother: 1\n"),
]


@pytest.mark.parametrize("doc", MOVE_SHAPES)
def test_every_move_keeps_every_comment_and_moves_back(doc):
    import itertools

    key = next(iter(yamlio.load(doc)))
    comments = sorted(line.strip() for line in doc.splitlines() if line.strip().startswith("#"))
    for i, j in itertools.permutations(range(len(yamlio.load(doc)[key])), 2):
        data = yamlio.load(doc)
        yamlio.move_block(data[key], i, j)
        moved = yamlio.dump(data)
        assert sorted(line.strip() for line in moved.splitlines() if line.strip().startswith("#")) == comments
        back = yamlio.load(moved)
        yamlio.move_block(back[key], j, i)
        assert yamlio.dump(back) == doc, (i, j, moved)


# ---- the warehouse (F-15) and the engine (F-13, Part 12 item 5) --------------------------


@pytest.fixture
def small_warehouse(tmp_path):
    import duckdb

    from metric_layer.warehouse import DuckDbWarehouse, ServingLimits

    path = tmp_path / "small.duckdb"
    with duckdb.connect(str(path)) as connection:
        connection.execute("create table t as select range as a, 'x' || range as b from range(10000)")
    warehouse = DuckDbWarehouse(path, timezone="UTC", limits=ServingLimits(), locked=True)
    yield warehouse
    warehouse.close()


def test_query_binds_parameters_and_caps_rows(small_warehouse):
    from metric_layer.warehouse import ServingLimits

    assert small_warehouse.query("select b from t where a = ?", [7]).to_dict("records") == [{"b": "x7"}]
    assert len(small_warehouse.query("select * from t")) == 10000  # no limits given: every row
    capped = small_warehouse.query("select * from t order by a", limits=ServingLimits(max_rows=1001))
    assert len(capped) == 1001 and capped["a"].tolist()[-1] == 1000
    assert small_warehouse.run("select 1 as x").to_dict("records") == [{"x": 1}]  # run and sql go through query
    assert small_warehouse.sql("select ? as x", [2]).to_dict("records") == [{"x": 2}]
    with pytest.raises(ProjectError, match="Only one SELECT"):
        small_warehouse.query("select 1; select 2")


def test_stream_sends_batches_and_says_when_it_stopped(small_warehouse):
    from metric_layer.warehouse import ServingLimits

    batches = list(small_warehouse.stream("select * from t order by a", batch_rows=4000))
    assert [len(b) for b in batches] == [4000, 4000, 2000] and not any(b.attrs.get("truncated") for b in batches)
    cut = list(small_warehouse.stream("select * from t order by a", batch_rows=4000, limits=ServingLimits(max_rows=5000)))
    assert [len(b) for b in cut] == [4000, 1000] and cut[-1].attrs["truncated"] == "rows"
    exact = list(small_warehouse.stream("select * from t", batch_rows=4000, limits=ServingLimits(max_rows=10000)))
    assert sum(len(b) for b in exact) == 10000 and not exact[-1].attrs.get("truncated")
    empty = list(small_warehouse.stream("select * from t where false"))
    assert len(empty) == 1 and list(empty[0].columns) == ["a", "b"] and len(empty[0]) == 0
    slow = "select count(*) from range(1000000000) a, range(1000) b"
    timed = list(small_warehouse.stream(slow, limits=ServingLimits(timeout_seconds=1)))
    assert timed[-1].attrs["truncated"] == "time"


def test_the_cache_key_changes_with_the_file(small_warehouse):
    import duckdb

    before = small_warehouse.cache_key()
    assert before == small_warehouse.cache_key()
    small_warehouse.close()
    time.sleep(0.01)
    with duckdb.connect(str(small_warehouse.path)) as connection:
        connection.execute("create table u as select 1 as x")
    assert small_warehouse.cache_key() != before


def test_the_check_step_runs_on_a_locked_connection(project_copy, tmp_path):
    from metric_layer.warehouse import begin_build

    outside = tmp_path / "outside.csv"
    outside.write_text("a\n1\n", encoding="utf-8")
    context = begin_build(project_copy, project_copy.target(), today=project_copy.today(), timezone="UTC", partial=True)
    try:
        writer = context.warehouse()
        writer.write_table("scratch", "t", __import__("pandas").DataFrame({"a": [1]}))
        serving = context.serving_connection()
        assert serving.locked and context._warehouse is None  # the writer let go first
        assert serving.query("select count(*) as n from scratch.t").iloc[0]["n"] == 1
        with pytest.raises(Exception, match="(?i)disabled|permission|external"):
            serving.query(f"select * from read_csv('{outside.as_posix()}')")
        context.warehouse()  # writing again closes the serving connection
        assert context._serving is None
        assert context.final_manifest({"a": 1}) == {"a": 1}
    finally:
        context.close()


def test_metric_meta_is_read_only_and_json(project):
    from metric_layer.engine import Engine

    engine = Engine(project.manifest, project.warehouse)
    try:
        meta = engine.metrics["gross_adds"].meta
        assert meta == {"format": "count"} and json.loads(json.dumps(meta)) == {"format": "count"}
        with pytest.raises(TypeError, match="read-only"):
            meta["format"] = "currency"
        with pytest.raises(TypeError, match="read-only"):
            meta.update(x=1)
        assert engine.template("brand__name") == "{{ Dimension('brand__name') }}"
        assert engine.template("brand") == "{{ Entity('brand') }}"
        assert engine.literal("O'Brien") == "'O''Brien'"
        with pytest.raises(ProjectError, match="isn't a dimension name"):
            engine.template("brand') }} {{ x")
        with pytest.raises(ProjectError, match=r"Values with \{\{"):
            engine.literal("{{ x }}")
    finally:
        engine.close()


# ---- the workspace (F-14, Part 12 item 7) -------------------------------------------------


def test_each_with_keeps_the_other_fields(project):
    from metric_layer.workspace import FileStore, MetricOverrides, Workspace

    overrides = MetricOverrides(settings={"cpa": {"format": "percent", "decimals": 1}}, notes={"cpa": "Applied now"})
    explores, other_explores, store = object(), object(), FileStore(project.dashboards)
    base = Workspace.for_project(project)
    base.default_refresh = "1h"
    full = base.with_overrides(overrides).with_explores(explores).with_store(store)
    try:
        assert (full.overrides, full.explores, full.store, full.default_refresh) == (overrides, explores, store, "1h")
        for changed in (full.with_overrides(MetricOverrides.EMPTY), full.with_explores(other_explores),
                        full.with_store(FileStore(project.dashboards))):
            assert changed._state is full._state  # the engine and the caches are shared
            assert changed.default_refresh == "1h" and changed.warehouse is full.warehouse
        assert full.with_overrides(None).overrides is MetricOverrides.EMPTY
        assert full.with_explores(other_explores).overrides == overrides
        assert full.with_store(FileStore(project.dashboards)).explores is explores
        assert full.with_overrides(MetricOverrides.EMPTY).explores is explores
        assert full.with_explores(other_explores).store is store
        assert base.overrides is MetricOverrides.EMPTY and base.explores is None
    finally:
        base.close()


def test_metric_overrides_have_an_id_from_their_settings():
    from metric_layer.workspace import MetricOverrides

    assert MetricOverrides.EMPTY.id == "" and not MetricOverrides.EMPTY
    one = MetricOverrides(settings={"cpa": {"format": "percent"}})
    same = MetricOverrides(settings={"cpa": {"format": "percent"}}, notes={"cpa": "x"})
    assert one.id and one.id == same.id and one.id != MetricOverrides(settings={"cpa": {"decimals": 1}}).id
    with pytest.raises(ValueError, match="label can't be overridden"):
        MetricOverrides(settings={"cpa": {"label": "Cost"}})


def _dbt_cloud_bundle(folder: Path, environment_id: int = 123456) -> Path:
    folder.mkdir(parents=True)
    snapshot = json.dumps({"format": 1, "metrics": [], "dimensions": {}}).encode("utf-8")
    (folder / "sl_snapshot.json").write_bytes(snapshot)
    info = {"format": 1, "ml_version": __version__, "built_at": "2026-12-19T06:02:11+00:00", "project": "acme",
            "timezone": "UTC", "today": "2026-12-19",
            "warehouse": {"type": "dbt_cloud", "host": "semantic-layer.cloud.getdbt.com", "environment_id": environment_id,
                          "dialect": "SNOWFLAKE"},
            "metrics": [], "dashboards": [],
            "files": {"sl_snapshot.json": {"bytes": len(snapshot), "sha256": hashlib.sha256(snapshot).hexdigest()}}}
    (folder / "bundle.json").write_text(json.dumps(info), encoding="utf-8")
    return folder


def test_for_bundle_takes_a_warehouse_or_dbt_cloud_settings_never_both(project, tmp_path, recording_warehouse):
    from metric_layer.bundle import write_bundle
    from metric_layer.targets import DbtCloudSettings
    from metric_layer.workspace import Workspace

    settings = DbtCloudSettings(host="semantic-layer.cloud.getdbt.com", environment_id=123456, token="t")
    duckdb_bundle = tmp_path / "bundle"
    write_bundle(project, duckdb_bundle)
    with pytest.raises(ProjectError, match="dbt Cloud settings can't serve a duckdb bundle."):
        Workspace.for_bundle(duckdb_bundle, credentials=settings)
    served = Workspace.for_bundle(duckdb_bundle, warehouse=recording_warehouse)
    try:
        assert served.warehouse is recording_warehouse and served.kind == "duckdb"
        assert served.engine().metrics  # the engine serves through the given warehouse
    finally:
        served.close()

    cloud_bundle = _dbt_cloud_bundle(tmp_path / "cloud")
    with pytest.raises(ProjectError, match="reads metrics from dbt Cloud, which has no warehouse to pass"):
        Workspace.for_bundle(cloud_bundle, warehouse=recording_warehouse)
    with pytest.raises(ProjectError, match="needs the environment's dbt Cloud settings"):
        Workspace.for_bundle(cloud_bundle)
    with pytest.raises(ProjectError, match="This sync was made for dbt Cloud environment 123456; this environment reads 654321."):
        Workspace.for_bundle(cloud_bundle, credentials=replace(settings, environment_id=654321))
    cloud = Workspace.for_bundle(cloud_bundle, credentials=settings)
    assert cloud.kind == "dbt_cloud" and cloud.warehouse is None and cloud.credentials is settings
    if "dbt_cloud" not in __import__("metric_layer.engines").engines.kinds():
        with pytest.raises(ProjectError, match="Serving dbt_cloud isn't built yet in this branch."):
            cloud.engine()


def test_engines_are_registered_by_warehouse_type(project, monkeypatch):
    from metric_layer import engines
    from metric_layer.workspace import Workspace

    assert {"duckdb", "snowflake"} <= set(engines.kinds())
    made = []
    monkeypatch.setitem(engines._factories, "duckdb", lambda ws: made.append(ws) or "an engine")
    workspace = Workspace.for_project(project)
    try:
        assert workspace.engine() == "an engine" and made == [workspace]
    finally:
        workspace.close()
    with pytest.raises(ValueError):
        engines.register("", lambda ws: None)


def test_values_are_cached_until_the_data_changes_or_max_age(project, recording_warehouse, monkeypatch):
    from metric_layer import workspace as module
    from metric_layer.workspace import FileStore, Workspace

    ws = Workspace(project.manifest, recording_warehouse, FileStore(project.dashboards), project.name, locked=True,
                   timezone=project.zone())
    clock = [1000.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    brands = ws.values("brand__name")
    assert brands == ["Aurora", "Bolt", "Comet", "Delta", "Ember"]
    queries = len(recording_warehouse.calls)
    assert ws.values("brand__name") == brands and ws.values("brand__name", max_age=60) == brands
    assert len(recording_warehouse.calls) == queries  # cached
    clock[0] += 61
    assert ws.values("brand__name", max_age=60) == brands
    assert len(recording_warehouse.calls) == queries + 1  # older than max_age: read again
    monkeypatch.setattr(type(recording_warehouse), "cache_key", lambda self: "a new build")
    ws.values("brand__name")
    assert len(recording_warehouse.calls) == queries + 2  # the warehouse changed: the cache emptied
    assert all(call[0] == "query" for call in recording_warehouse.calls)


def test_where_goes_through_the_filters_module(project, monkeypatch):
    from metric_layer import filters
    from metric_layer.workspace import Workspace

    ws = Workspace.for_project(project)
    try:
        seen = []
        real = filters.where_clauses
        monkeypatch.setattr(filters, "where_clauses", lambda *a, **k: seen.append((a, k)) or real(*a, **k))
        assert ws.where("gross_adds", {"brand__name": ["Aurora"]}) == ["{{ Dimension('brand__name') }} = 'Aurora'"]
        (args, kwargs), = seen
        assert args[:4] == (ws, "gross_adds", {"brand__name": ["Aurora"]}, None)
        assert set(kwargs) == {"template", "literal", "dates"} and kwargs["dates"] is None  # D13.5's dates
        if getattr(filters, "STUB", None):
            with pytest.raises(ProjectError, match="Filter trees \\(where\\) aren't built yet"):
                ws.where("gross_adds", {}, {"any": []} or {"all": [1]})
        assert [m["name"] for m in ws.catalog().metrics] == list(ws.engine().metrics)
    finally:
        ws.close()


def test_every_listed_extension_module_imports():
    """The orchestrator's answer to F-1's question: every listed module exists (a stub
    until its track fills it), so the list is exact and load() never skips one."""
    from metric_layer import extensions

    for name in extensions.MODULES:
        assert importlib.import_module(f"metric_layer.{name}").__name__ == f"metric_layer.{name}"
    assert extensions.load() == list(extensions.MODULES) == extensions.load()


def test_extensions_load_strictly_once_and_only_from_entry_points(monkeypatch):
    import threading

    from metric_layer import extensions

    code = "import metric_layer.tools, metric_layer.dashboards, metric_layer.engines, sys; " \
           "print(sorted(m for m in ('metric_layer.comparisons', 'metric_layer.dbtcloud') if m in sys.modules))"
    imported = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", check=True)
    assert imported.stdout.strip() == "[]"  # importing the package loads nothing: the entry points do
    monkeypatch.setattr(extensions, "_done", False)
    monkeypatch.setattr(extensions, "MODULES", (*extensions.MODULES, "not_a_module"))
    with pytest.raises(ModuleNotFoundError, match="not_a_module"):  # a missing module fails loudly
        extensions.load()
    assert extensions._done is False and extensions._loading is None
    monkeypatch.setattr(extensions, "MODULES", extensions.MODULES[:-1])
    results: list = []
    threads = [threading.Thread(target=lambda: results.append(extensions.load())) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert results == [list(extensions.MODULES)] * 8 and extensions._done


# ---- the build: one hook order (F-5), the swap (F-6), dbt's manifest kept (hook 10) ------


def test_the_build_runs_its_hooks_in_order(project_copy, monkeypatch):
    from metric_layer import build as build_module
    from metric_layer import calendar, catalog, curation, dbtsteps, exports, lineage, plans, react, warehouse
    from metric_layer.build import build

    order: list[str] = []

    def record(module, name, result=None, label=None):
        real = getattr(module, name)

        def hook(*args, **kwargs):
            order.append(label or f"{module.__name__.rsplit('.', 1)[1]}.{name}")
            return result(*args, **kwargs) if callable(result) else result if result is not None else real(*args, **kwargs)

        monkeypatch.setattr(module, name, hook)

    record(plans, "write_dbt_files")
    record(dbtsteps, "prepare_pipeline")
    record(calendar, "dbt_vars", result=lambda project: {"ml_fiscal": {"start": 2}})
    record(plans, "run", result="plans: gross_adds_target (365 days)")
    record(lineage, "write")
    record(catalog, "write")
    record(curation, "check")
    monkeypatch.setattr(dbtsteps, "test_refusal", lambda project, target: None)
    record(dbtsteps, "test_build", result="24 passed, 1 warning")
    monkeypatch.setattr(react, "dashboards", lambda project: ["funnel"])  # counted before the first line
    record(react, "compile_all", result="1 dashboard compiled")
    monkeypatch.setattr(exports, "specs", lambda manifest: ["kpis_weekly"])
    record(exports, "run_for_build", result="1 table: exports.kpis_weekly (65 rows)")
    record(build_module, "_check", label="check")
    record(warehouse.DuckDbBuild, "final_manifest", label="final_manifest")
    record(warehouse.DuckDbBuild, "finish", label="finish")
    dbt_calls = []
    real_dbt = build_module.run_dbt

    def run_dbt(context, args):
        order.append("dbt predictions" if args[1:3] == ["--select", "source:predictions+"] else "dbt pipeline")
        dbt_calls.append((list(args), dict(context.vars)))
        return real_dbt(context, args)

    monkeypatch.setattr(build_module, "run_dbt", run_dbt)
    lines: list[str] = []
    info = build(project_copy, say=lines.append, test=True)
    assert order == [
        "plans.write_dbt_files", "dbtsteps.prepare_pipeline", "calendar.dbt_vars", "dbt pipeline", "plans.run",
        "dbt predictions", "lineage.write", "catalog.write", "check", "curation.check", "final_manifest",
        "dbtsteps.test_build", "react.compile_all", "exports.run_for_build", "finish",
    ]  # the served metrics are kept before dbt parses the project again for its tests
    assert [line.split()[1] for line in lines] == ["1/6", "2/6", "3/6", "4/6", "5/6", "6/6"]
    assert [line.split()[2] for line in lines] == ["pipeline", "predictions", "check", "tests", "react", "exports"]
    assert lines[1].endswith("· plans: gross_adds_target (365 days)") and lines[3].endswith("24 passed, 1 warning")
    assert [step["name"] for step in info["steps"]][3:] == ["tests", "react", "exports"]
    for args, extra in dbt_calls:  # builds never take snapshots (D29.4), and --vars carries the calendar
        assert args[-2:] == ["--exclude-resource-type", "snapshot"] and extra == {"ml_fiscal": {"start": 2}}
    kept = project_copy.data / "dbt_manifest.json"
    assert kept.read_bytes() == (project_copy.dbt_target / "manifest.json").read_bytes()


def test_the_steps_count_only_what_applies(project_copy):
    from metric_layer.build import build

    (project_copy.pipeline / "models" / "exports.yml").unlink()  # the template's export is a fourth step (D30.1)
    lines: list[str] = []
    info = build(project_copy, say=lines.append)
    assert [line.split()[1] for line in lines] == ["1/3", "2/3", "3/3"]
    assert "parts" not in info and "exports" not in info  # optional keys, left out when empty
    assert all(d["kind"] == "blocks" for d in info["dashboards"])


def test_calendar_vars_join_ml_today(project_copy):
    from metric_layer.dbt import dbt_args
    from metric_layer.warehouse import begin_build

    context = begin_build(project_copy, project_copy.target(), today=project_copy.today(), timezone="UTC", partial=True)
    try:
        context.vars = {"ml_fiscal": {"start_month": 2}, "ml_today": "1999-01-01"}
        args = dbt_args(context)
        assert json.loads(args[args.index("--vars") + 1]) == {"ml_fiscal": {"start_month": 2}, "ml_today": "2026-12-18"}
    finally:
        context.close()


def test_the_build_test_flag_is_refused_until_its_track_lands(project_copy):
    stub("dbtsteps")
    from metric_layer.build import build

    before = project_copy.manifest.read_bytes()
    lines: list[str] = []
    with pytest.raises(ProjectError, match=r"^ml build --test isn't built yet in this branch\.$"):
        build(project_copy, say=lines.append, test=True)
    assert lines == [] and project_copy.manifest.read_bytes() == before  # refused before anything was built


DBT_CLOUD_YML = """\
targets:
  dbtcloud:
    type: dbt_cloud
    host: semantic-layer.cloud.getdbt.com
    environment_id: 123456
"""


def test_ml_build_on_a_dbt_cloud_target_says_to_sync(tmp_path, monkeypatch, capsys):
    from metric_layer.build import build
    from metric_layer.cli import main

    root = create_project(tmp_path / "acme")
    with (root / "ml.yml").open("a", encoding="utf-8") as config:
        config.write(DBT_CLOUD_YML)
    project = load_project(root)
    sentence = "dbtcloud reads metrics from dbt Cloud, which builds your project. Run ml dbt-cloud sync to fetch its metrics."
    with pytest.raises(ProjectError) as refused:
        build(project, target=project.target("dbtcloud"))
    assert str(refused.value) == sentence
    monkeypatch.chdir(root)
    assert main(["build", "--target", "dbtcloud"]) == 1
    assert capsys.readouterr().err.strip() == sentence


# ---- bundles (F-7, Part 12 item 8) ----------------------------------------------------------


def test_bundles_carry_the_new_files(project_copy, tmp_path):
    from metric_layer.bundle import read_bundle, write_bundle

    from metric_layer.build import build

    (project_copy.root / "catalog.yml").write_text("version: 1\nfeatured: all\n", encoding="utf-8")
    build(project_copy, say=lambda line: None)  # a bundle carries catalog.yml as the build saw it
    (project_copy.data / "catalog.json").write_text('{"format": 1, "metrics": []}\n', encoding="utf-8")
    folder = tmp_path / "bundle"
    info = write_bundle(project_copy, folder)
    assert {"catalog.yml", "catalog.json", "dbt/manifest.json"} <= set(info["files"])
    assert {"name": "growth", "title": "Growth overview", "file": "dashboards/growth.yml", "kind": "blocks"} in info["dashboards"]
    assert all(d["kind"] == "blocks" for d in info["dashboards"])
    read = read_bundle(folder, verify=True)
    assert read["files"].keys() == info["files"].keys()


def test_a_large_dbt_manifest_is_left_out_with_a_note(project_copy, tmp_path, monkeypatch):
    from metric_layer import bundle

    monkeypatch.setattr(bundle, "DBT_MANIFEST_MAX", 10)
    notes: list[str] = []
    info = bundle.write_bundle(project_copy, tmp_path / "bundle", notes=notes)
    assert "dbt/manifest.json" not in info["files"]
    assert len(notes) == 1 and "over the 50 MB a bundle carries, so it was left out" in notes[0]


def test_a_dbt_cloud_target_bundles_its_sync(tmp_path):
    from metric_layer.bundle import read_bundle, write_bundle
    from metric_layer.targets import DbtCloudSettings
    from metric_layer.workspace import Workspace

    root = create_project(tmp_path / "acme")
    with (root / "ml.yml").open("a", encoding="utf-8") as config:
        config.write(DBT_CLOUD_YML)
    project = load_project(root)
    target = project.target("dbtcloud")
    with pytest.raises(ProjectError, match="Nothing synced yet for target dbtcloud. Run ml dbt-cloud sync first."):
        write_bundle(project, tmp_path / "none", target)
    target.folder.mkdir(parents=True)
    target.snapshot.write_text('{"format": 1, "metrics": []}\n', encoding="utf-8")
    sync = {"ml_version": __version__, "built_at": "2026-12-19T06:02:11+00:00", "project": "acme", "timezone": "UTC",
            "today": "2026-12-19", "target": {"name": "dbtcloud", "type": "dbt_cloud", "label": "dbtcloud · dbt_cloud"},
            "warehouse": {"type": "dbt_cloud", "host": "semantic-layer.cloud.getdbt.com", "environment_id": 123456,
                          "dialect": "SNOWFLAKE"},
            "metrics": [], "dashboards": [], "predictions": [], "data": None, "ingestion": []}
    (target.folder / "sync.json").write_text(json.dumps(sync), encoding="utf-8")
    (root / "catalog.yml").unlink()  # the template's (Part 12): the sync checked none
    for path in (root / "dashboards").glob("*.yml"):  # the sync checked no dashboards
        path.unlink()
    folder = tmp_path / "bundle"
    info = write_bundle(project, folder, target)
    assert set(info["files"]) == {"sl_snapshot.json"} and info["warehouse"]["type"] == "dbt_cloud"
    assert read_bundle(folder, verify=True)["warehouse"]["environment_id"] == 123456
    settings = DbtCloudSettings(host="semantic-layer.cloud.getdbt.com", environment_id=123456, token="t")
    assert Workspace.for_bundle(folder, credentials=settings).kind == "dbt_cloud"
    with pytest.raises(ProjectError, match="This sync was made for dbt Cloud at semantic-layer.cloud.getdbt.com; "
                                           "this environment reads semantic-layer.emea.dbt.com."):
        Workspace.for_bundle(folder, credentials=replace(settings, host="semantic-layer.emea.dbt.com"))


# ---- the command line (F-8, Part 12 item 10) ---------------------------------------------------

NEW_COMMANDS = [
    (["sync"], "parts", "ml sync isn't built yet in this branch."),
    (["test"], "dbtsteps", "ml test isn't built yet in this branch."),
    (["freshness"], "dbtsteps", "ml freshness isn't built yet in this branch."),
    (["snapshot"], "dbtsteps", "ml snapshot isn't built yet in this branch."),
    (["dbt", "compile", "--select", "x"], "dbtsteps", "ml dbt isn't built yet in this branch."),
    (["export"], "exports", "ml export isn't built yet in this branch."),
    (["schedule"], "scheduler", "ml schedule isn't built yet in this branch."),
    (["format", "--check"], "yamlformat", "ml format isn't built yet in this branch."),
    (["preview"], "preview", "ml preview isn't built yet in this branch."),
    (["generate", "models", "--all"], "generate", "ml generate isn't built yet in this branch."),
    (["generate", "mart", "fct_orders"], "generate", "ml generate isn't built yet in this branch."),
    (["dbt-cloud", "sync"], "dbtcloud.sync", "ml dbt-cloud sync isn't built yet in this branch."),
    (["bundle", "somewhere", "--restore"], "restore", "ml bundle --restore isn't built yet in this branch."),
]


@pytest.mark.parametrize("argv, module, message", NEW_COMMANDS, ids=[" ".join(c[0][:2]) for c in NEW_COMMANDS])
def test_every_new_command_says_it_isnt_built_yet(argv, module, message, tmp_path, monkeypatch, capsys):
    from metric_layer.cli import main

    if module:
        stub(module)
    monkeypatch.chdir(tmp_path)
    assert main(argv) == 1
    assert capsys.readouterr().err.strip() == message


def test_query_flags_are_built(project, monkeypatch, capsys, tmp_path):
    """P1-api built ml query's new flags; filter trees wait for Part 11's filters module."""
    from metric_layer.cli import main

    monkeypatch.chdir(project.root)
    assert main(["query", "gross_adds", "--where", '{"any": [{"dimension": "brand__name", "op": "is_null"}]}']) == 0
    capsys.readouterr()  # filter trees, written by PD2's filters module
    rows = tmp_path / "rows.csv"
    assert main(["query", "gross_adds", "--by", "brand__name", "--output", str(rows)]) == 0
    assert rows.read_text(encoding="utf-8").startswith("brand__name,gross_adds")
    assert main(["query", "gross_adds", "--by", "brand__name", "--order=-gross_adds", "--format", "csv"]) == 0
    assert main(["query", "gross_adds", "--plan"]) == 0
    capsys.readouterr()


def test_query_grains_come_from_ranges(project, monkeypatch, capsys):
    from metric_layer.cli import main

    monkeypatch.chdir(project.root)
    from metric_layer import ranges

    assert main(["query", "gross_adds", "--grain", "fortnight", "--last", "7"]) == 2  # hour is a grain (D11)
    assert f"--grain must be one of: {', '.join(ranges.GRAINS)}." in capsys.readouterr().err


def _flags(argv: list[str]) -> set[str]:
    from metric_layer.cli import parser

    sub = parser()
    for word in argv:
        sub = next(action for action in sub._actions if action.__class__.__name__ == "_SubParsersAction").choices[word]
    return {option for action in sub._actions for option in action.option_strings} - {"-h", "--help"}


def test_ml_sync_and_ml_dbt_cloud_sync_share_no_flag():
    assert _flags(["sync"]) == {"--check"}
    assert _flags(["dbt-cloud", "sync"]) == {"--target", "--timeout", "--no-lineage"}


def test_the_new_flags_are_there():
    expected = {
        ("build",): {"--test"}, ("bundle",): {"--restore"},
        ("ingest",): {"--start", "--end", "--lookback", "--dev", "--keep"},
        ("dev",): {"--schedule", "--environment", "--on-commit", "--catch-up"},
        ("schedule",): {"--project", "--environment", "--on-commit", "--catch-up", "--once"},
        ("query",): {"--where", "--output", "--order", "--plan"},
        ("metrics",): {"--search", "--tag", "--featured", "--category", "--kind"},
        ("init",): {"--dbt-cloud", "--git"}, ("demo",): {"--git"}, ("test",): {"--select", "--exclude", "--target"},
        ("snapshot",): {"--select", "--exclude"}, ("format",): {"--check", "--diff"},
        ("preview",): {"--limit", "--format", "--target"},
        ("generate", "models"): {"--all", "--key", "--time", "--dimension", "--sum", "--yes", "--diff", "--replace"},
        ("generate", "mart"): {"--depth", "--semantic", "--yes", "--diff", "--replace"},
    }
    for argv, flags in expected.items():
        assert flags <= _flags(list(argv)), argv


# ---- ml.yml (F-3, F-4, F-12, Part 12 items 3 and 4) --------------------------------------------

PART_MISTAKES = [
    ("pipeline:\n  git: https://github.com/acme/x.git\n", 2,
     "A part in another repository needs one of branch, tag or rev. Add branch: main."),
    ("pipeline:\n  git: ext::sh -c touch\n  branch: main\n", 3,
     "git must be an https or ssh address, like https://github.com/acme/analytics-dbt.git."),
    ("pipeline:\n  git: file:///tmp/x\n  branch: main\n", 3,
     "git must be an https or ssh address, like https://github.com/acme/analytics-dbt.git."),
    ("pipeline:\n  git: -uhttps://x/y\n  branch: main\n", 3,
     "git must be an https or ssh address, like https://github.com/acme/analytics-dbt.git."),
    ("pipeline:\n  git: /srv/repo\n  branch: main\n", 3,
     "git must be an https or ssh address, like https://github.com/acme/analytics-dbt.git."),
    ("pipeline:\n  git: https://user:token@github.com/acme/x.git\n  branch: main\n", 3,
     "Don't put credentials in a git address. git uses your own sign-in (a credential helper or an SSH key)."),
    ("pipeline:\n  git: https://github.com/acme/x.git\n  rev: 1a2b3c4\n", 4,
     "rev must be a full 40-character commit, like 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b."),
    ("formats:\n  git: https://github.com/acme/x.git\n", 2,
     "formats is a file in this repository. Parts in other repositories can be pipeline, predictions, dashboards, ingestion or queries."),
    ("pipeline:\n  git: https://github.com/acme/x.git\n  branch: main\n  path: ../up\n", 5,
     "path is a folder inside that repository, written with /, like dbt/models. It can't use .. or start with /."),
]


@pytest.mark.parametrize("text, line, message", PART_MISTAKES)
def test_parts_in_other_repositories_are_checked_with_their_lines(text, line, message, tmp_path):
    root = tmp_path / "p"
    root.mkdir()
    (root / "ml.yml").write_text("name: p\n" + text, encoding="utf-8")
    with pytest.raises(FileError) as refused:
        load_project(root)
    assert (refused.value.line, refused.value.message) == (line, message)


def test_parts_resolve_through_the_parts_module(tmp_path, monkeypatch):
    from metric_layer import parts
    from metric_layer.project import find_project

    root = tmp_path / "p"
    root.mkdir()
    (root / "ml.yml").write_text(
        "name: p\npipeline:\n  git: https://github.com/acme/analytics-dbt.git\n  tag: v1.0.0\n  path: dbt\n", encoding="utf-8")
    if getattr(parts, "STUB", None):
        with pytest.raises(ProjectError, match="^Parts in other repositories aren't built yet in this branch.$"):
            load_project(root)
    calls = []

    def resolve(root_, spec, locked, env, fetch):
        calls.append((spec, fetch))
        return parts.ResolvedPart(part=spec.part, folder=root_ / "elsewhere", repo="acme/analytics-dbt", sha="0" * 40, local=None)

    monkeypatch.setattr(parts, "resolve", resolve)
    project = find_project(root, fetch_parts=True)
    (spec, fetch), = calls
    assert (spec.part, spec.git, spec.ref_kind, spec.ref, spec.path, spec.line) == (
        "pipeline", "https://github.com/acme/analytics-dbt.git", "tag", "v1.0.0", "dbt", 2)
    assert fetch is True and project.pipeline == root / "elsewhere" and set(project.parts) == {"pipeline"}
    load_project(root)
    assert calls[-1][1] is False


def test_calendar_plans_and_catalog_settings(tmp_path):
    root = create_project(tmp_path / "p")
    project = load_project(root)
    assert (project.plans, project.catalog_file, project.calendar.kind, dict(project.parts)) == (
        root / "plans", root / "catalog.yml", "calendar", {})
    with (root / "ml.yml").open("a", encoding="utf-8") as config:
        config.write("plans: ./budgets\ncatalog: meta/catalog.yml\n")
    project = load_project(root)
    assert (project.plans, project.catalog_file) == (root / "budgets", root / "meta" / "catalog.yml")
    if getattr(importlib.import_module("metric_layer.calendar"), "STUB", None):
        with (root / "ml.yml").open("a", encoding="utf-8") as config:
            config.write("calendar:\n  fiscal_year_starts: february\n")
        with pytest.raises(FileError, match="Fiscal calendars"):
            load_project(root)


def test_snowflake_switches_and_their_variables(tmp_path):
    from metric_layer.targets import SnowflakeSettings

    root = tmp_path / "p"
    root.mkdir()
    (root / "ml.yml").write_text(
        "name: p\ntargets:\n  prod:\n    type: snowflake\n    schema: ML_PROD\n    atomic: false\n"
        "    schema_suffix: user\n    raw_from: ML_RAW\n", encoding="utf-8")
    target = load_project(root).target("prod", env={})
    assert (target.settings["atomic"], target.settings["keep_previous"], target.settings["schema_suffix"],
            target.settings["raw_from"]) == (False, True, "user", "ML_RAW")
    assert target.origins["atomic"] == "ml.yml" and target.origins["keep_previous"] == "default"
    flipped = load_project(root).target("prod", env={"SNOWFLAKE_ATOMIC": "yes", "SNOWFLAKE_KEEP_PREVIOUS": "0"})
    assert (flipped.settings["atomic"], flipped.settings["keep_previous"]) == (True, False)
    with pytest.raises(ProjectError, match="SNOWFLAKE_ATOMIC must be true or false, not 'maybe'."):
        load_project(root).target("prod", env={"SNOWFLAKE_ATOMIC": "maybe"})
    env = {"SNOWFLAKE_ACCOUNT": "a", "SNOWFLAKE_USER": "u", "SNOWFLAKE_ROLE": "r", "SNOWFLAKE_WAREHOUSE": "w",
           "SNOWFLAKE_DATABASE": "d", "SNOWFLAKE_SCHEMA": "s", "SNOWFLAKE_AUTHENTICATOR": "pat", "SNOWFLAKE_TOKEN": "t"}
    settings = SnowflakeSettings.from_env(env, base=target.settings)
    assert (settings.atomic, settings.keep_previous) == (False, True)
    assert SnowflakeSettings.from_env({**env, "SNOWFLAKE_KEEP_PREVIOUS": "false"}).keep_previous is False


def test_dbt_cloud_targets_and_their_settings(tmp_path):
    from metric_layer.targets import DbtCloudSettings, discovery_host_for

    root = tmp_path / "p"
    root.mkdir()
    (root / "ml.yml").write_text("name: p\n" + DBT_CLOUD_YML, encoding="utf-8")
    target = load_project(root).target("dbtcloud", env={"DBT_CLOUD_ENVIRONMENT_ID": "42"})
    assert (target.type, target.folder, target.settings, target.origins["environment_id"]) == (
        "dbt_cloud", root / "data" / "targets" / "dbtcloud",
        {"host": "semantic-layer.cloud.getdbt.com", "environment_id": 42}, "DBT_CLOUD_ENVIRONMENT_ID")
    bare = load_project(root).target("dbt_cloud", env={"DBT_CLOUD_HOST": "ab12.semantic-layer.us1.dbt.com"})
    assert bare.type == "dbt_cloud" and bare.settings == {"host": "ab12.semantic-layer.us1.dbt.com"}
    for yml, message in (("    token: x\n", "Don't write secrets in ml.yml. Set DBT_CLOUD_TOKEN in your environment instead."),
                         ("    discovery_host: https://x.com/a\n", "discovery_host must be a host name")):
        (root / "ml.yml").write_text("name: p\n" + DBT_CLOUD_YML + yml, encoding="utf-8")
        with pytest.raises(FileError, match=re.escape(message)):
            load_project(root)
    with pytest.raises(ProjectError, match="dbt Cloud needs DBT_CLOUD_ENVIRONMENT_ID and DBT_CLOUD_TOKEN."):
        DbtCloudSettings.from_env({"DBT_CLOUD_HOST": "semantic-layer.cloud.getdbt.com"})
    settings = DbtCloudSettings.from_env({"DBT_CLOUD_TOKEN": "secret", "DBT_CLOUD_ENVIRONMENT_ID": "7"},
                                         base={"host": "semantic-layer.cloud.getdbt.com"})
    assert (settings.environment_id, settings.discovery_host, settings.redacted()["token"]) == (7, "metadata.cloud.getdbt.com", "set")
    assert "secret" not in repr(settings)
    assert discovery_host_for("ab12.semantic-layer.us1.dbt.com") == "ab12.metadata.us1.dbt.com"
    assert discovery_host_for("semantic-layer.emea.dbt.com") is None
    # F-17: the settings are read and passed on; which hosts a runner may reach is the cloud's to check (CS1).
    passed = {"DBT_CLOUD_TOKEN": "t", "DBT_CLOUD_ENVIRONMENT_ID": "7", "DBT_CLOUD_HOST": "other.example.com",
              "DBT_CLOUD_HOSTS": r"^semantic-layer\.cloud\.getdbt\.com$"}
    assert DbtCloudSettings.from_env(passed).host == "other.example.com"
    with pytest.raises(ProjectError, match=r"^DBT_CLOUD_HOST: host must be a host name like semantic-layer"):
        DbtCloudSettings.from_env({**passed, "DBT_CLOUD_HOST": "semantic-layer.cloud.getdbt.com\n"})  # no trailing newline
    with pytest.raises(ProjectError, match=r"discovery_host must be a host name like metadata\.cloud\.getdbt\.com"):
        DbtCloudSettings.from_env({**passed, "DBT_CLOUD_DISCOVERY_HOST": "https://metadata.cloud.getdbt.com"})


def test_git_addresses_refuse_what_ssh_would_read_as_options():
    from metric_layer.project import _git_address, _has_credentials

    refused = ["ssh://-oProxyCommand=touch${IFS}/tmp/pwn@github.com/acme/x.git", "ssh://$(id)@github.com/acme/x.git",
               "ssh://user%3Asecret@github.com/acme/x.git", "ssh://a b@github.com/acme/x.git",
               "git@github.com:-oProxyCommand", "-oProxyCommand=x@github.com:acme/x.git", "ssh://{x}@github.com/acme/x.git"]
    assert [url for url in refused if _git_address(url)] == []
    for url in ("https://github.com/acme/x.git", "ssh://git@github.com:22/acme/x.git", "git@github.com:acme/x.git"):
        assert _git_address(url) and not _has_credentials(url), url
    assert _git_address("https://user:pw@github.com/x") and _has_credentials("https://user:pw@github.com/x")


def test_a_short_lock_waits_then_says_who_kept_it(tmp_path):
    import threading

    path = tmp_path / "explores.lock"
    held, release = threading.Event(), threading.Event()

    def holder():
        with oscompat.lock(path):
            held.set()
            release.wait(5)

    thread = threading.Thread(target=holder)
    thread.start()
    held.wait(5)
    with pytest.raises(ProjectError, match="explores.lock stayed locked by another ml for 0.2 s"):
        with oscompat.lock(path, timeout=0.2):
            pass
    release.set()
    thread.join(5)
    with oscompat.lock(path, timeout=1):
        pass


# ---- entity filters in Workspace.where (2.4.4, 2.7.5; G132) ---------------------------------
# The contract's, not the filters stub's: these hold whichever module writes the filters.


def test_entity_filters_are_written_through_the_engine(project):
    from metric_layer.workspace import Workspace

    workspace = Workspace.for_project(project)
    try:
        one = workspace.where("gross_adds", {"brand": ["Aurora"]})
        assert one == ["{{ Entity('brand') }} = 'Aurora'"]
        assert workspace.where("gross_adds", {"brand": ["Aurora", "Bolt"]}) == ["{{ Entity('brand') }} in ('Aurora', 'Bolt')"]
        engine = workspace.engine()
        by_name = workspace.where("gross_adds", {"brand__name": ["Aurora"]})
        by_entity = float(engine.query(["gross_adds"], where=one)["gross_adds"].iloc[0])
        assert by_entity == float(engine.query(["gross_adds"], where=by_name)["gross_adds"].iloc[0]) > 0
        assert by_entity < float(engine.query(["gross_adds"])["gross_adds"].iloc[0])
        both = workspace.where("gross_adds", {"brand": ["Aurora"], "channel__group_name": workspace.values("channel__group_name")[:1]})
        assert both[0] == one[0] and both[1].startswith("{{ Dimension('channel__group_name') }} = '")
    finally:
        workspace.close()


def test_entity_filters_refuse_row_entities_and_unknown_values(project):
    from metric_layer.workspace import Workspace

    workspace = Workspace.for_project(project)
    try:
        with pytest.raises(ProjectError, match=r"^fact identifies single rows, so it can't be a filter\. "
                                               r"Filter by one of its dimensions instead\.$"):
            workspace.where("gross_adds", {"fact": ["1"]})
        with pytest.raises(ProjectError, match=r"^'Zeta' isn't a value of brand\.$"):
            workspace.where("gross_adds", {"brand": ["Zeta"]})
        with pytest.raises(ProjectError, match=r"^gross_adds can't be filtered by brands\. Did you mean brand\?$"):
            workspace.where("gross_adds", {"brands": ["Aurora"]})
        with pytest.raises(ProjectError, match=r"isn't a dimension name"):
            workspace.where("gross_adds", {"Brand; drop": ["Aurora"]})
    finally:
        workspace.close()


def test_entity_filter_values_go_through_literals(project, monkeypatch):
    from metric_layer.workspace import Workspace

    workspace = Workspace.for_project(project)
    monkeypatch.setattr(Workspace, "known", lambda self, name, picks: set(picks))  # any value "exists"
    try:
        assert workspace.where("gross_adds", {"brand": ["O'Brien"]}) == ["{{ Entity('brand') }} = 'O''Brien'"]
        for value, message in (("{{ 7 * 7 }}", "Values with {{ or {% can't be used as filters."),
                               ("a\\b", "Values with a backslash can't be used as filters."),
                               ("a\u2028b", literals.LINE_BREAK_REFUSED)):
            with pytest.raises(ProjectError, match=re.escape(message)):
                workspace.where("gross_adds", {"brand": [value]})
    finally:
        workspace.close()


def test_an_entity_filter_is_a_pick_for_one_of(weekly_project):
    """query-3's rule: a filter by the one_of dimension's entity picks its value, so
    no default and no note; two values are refused like two codes."""
    from metric_layer.workspace import Workspace

    workspace = Workspace.for_project(weekly_project)
    try:
        picked = workspace.where("spend_in_currency", {"fixture_currency": ["EUR"]})
        assert picked == ["{{ Entity('fixture_currency') }} = 'EUR'"]
        engine = workspace.engine()
        by_code = engine.query(["spend_in_currency"], ["fixture_currency__code"])
        eur = float(by_code[by_code["fixture_currency__code"] == "EUR"]["spend_in_currency"].iloc[0])
        frame = engine.query(["spend_in_currency"], where=picked)
        assert float(frame["spend_in_currency"].iloc[0]) == pytest.approx(eur) and frame.attrs["notes"] == []
        unpicked = engine.query(["spend_in_currency"])
        assert unpicked.attrs["notes"]  # the default, with its note
        several = workspace.where("spend_in_currency", {"fixture_currency": ["EUR", "GBP"]})
        with pytest.raises(ProjectError, match=r"can be shown for one .* at a time\. Pick one, or group by fixture_currency__code\."):
            engine.query(["spend_in_currency"], where=several)
    finally:
        workspace.close()


# ---- review B's two HIGH items, and what they share with the hooks (F-5, F-6) ----------------


def test_dbt_and_the_exports_get_the_build_to_themselves(project_copy, monkeypatch):
    """HIGH: hook 7 ran dbt while the check's read-only connection held the file
    (dbt: "Conflicting lock"), and hook 9's write_table closed that connection while
    the engine reopened it beside the writer (ResourceInUseException)."""
    from metric_layer import dbtsteps, exports
    from metric_layer.build import build
    from metric_layer.dbt import run_dbt

    def test_build(project, target, ctx, say):
        counts = run_dbt(ctx, ["test"])  # dbt opens the building warehouse itself
        return f"{counts.get('test', 0)} tests passed"

    def run_for_build(project, target, ctx, engine, say):
        for name in ("kpis_daily", "kpis_weekly"):  # query, write, query again: one connection
            frame = engine.query(["gross_adds"], ["metric_time__week"])
            ctx.write_table("exports", name, frame)
        return "2 tables"

    monkeypatch.setattr(dbtsteps, "test_refusal", lambda project, target: None)
    monkeypatch.setattr(dbtsteps, "test_build", test_build)
    monkeypatch.setattr(exports, "specs", lambda manifest: ["kpis_daily", "kpis_weekly"])
    monkeypatch.setattr(exports, "run_for_build", run_for_build)
    lines: list[str] = []
    build(project_copy, say=lines.append, test=True)
    assert [line.split()[2] for line in lines] == ["pipeline", "predictions", "check", "tests", "exports"]
    import duckdb

    with duckdb.connect(str(project_copy.warehouse), read_only=True) as served:
        assert served.execute("select count(*) from exports.kpis_weekly").fetchone()[0] > 0


def test_a_closed_build_connection_never_reopens(project_copy):
    from metric_layer.engine import Engine
    from metric_layer.warehouse import begin_build

    context = begin_build(project_copy, project_copy.target(), today=project_copy.today(), timezone="UTC", partial=True)
    try:
        serving = context.serving_connection()
        assert serving.limits is None and serving.locked  # the check: locked like serving, without its limits
        engine = Engine(project_copy.manifest, serving)
        assert len(engine.query(["gross_adds"])) == 1
        context.warehouse()  # the writer takes over: the read-only connection is closed for good
        with pytest.raises(ProjectError, match="This build connection was closed for a later step"):
            engine.query(["gross_adds"])
    finally:
        context.close()


def test_catalog_json_and_react_go_in_with_the_swap(project_copy, monkeypatch):
    from metric_layer import build as build_module
    from metric_layer import catalog, react
    from metric_layer.build import build

    def write_catalog(project, target, dbt_manifest, engine):
        (target.building / "catalog.json").write_text('{"format": 1, "metrics": []}\n', encoding="utf-8")

    def compile_all(project, context):
        context.react.mkdir(parents=True, exist_ok=True)
        (context.react / "funnel.js").write_text("export default 1;\n", encoding="utf-8")
        return "1 dashboard compiled"

    monkeypatch.setattr(catalog, "write", write_catalog)
    monkeypatch.setattr(react, "compile_all", compile_all)
    build(project_copy, say=lambda line: None)
    assert (project_copy.data / "catalog.json").is_file() and (project_copy.data / "react" / "funnel.js").is_file()
    building = project_copy.data / "building"
    assert not (building / "catalog.json").exists() and not (building / "react").exists()
    # A build that fails after writing them leaves the served ones as they were.
    (project_copy.data / "catalog.json").write_text("old\n", encoding="utf-8")
    monkeypatch.setattr(build_module, "_checked_files", lambda project: (_ for _ in ()).throw(ProjectError("stop")))
    with pytest.raises(ProjectError, match="stop"):
        build(project_copy, say=lambda line: None)
    assert (project_copy.data / "catalog.json").read_text(encoding="utf-8") == "old\n"


def test_swap_moves_a_folder_and_puts_it_back(tmp_path, monkeypatch):
    from metric_layer import warehouse

    staged, live = tmp_path / "building", tmp_path / "data"
    (staged / "react").mkdir(parents=True)
    (live / "react").mkdir(parents=True)
    (staged / "react" / "new.js").write_text("new", encoding="utf-8")
    (live / "react" / "old.js").write_text("old", encoding="utf-8")
    (staged / "build.json").write_text("{}", encoding="utf-8")
    warehouse.swap([(staged / "react", live / "react")])
    assert sorted(p.name for p in (live / "react").iterdir()) == ["new.js"] and not (staged / "react.previous").exists()
    (staged / "react").mkdir()
    (staged / "react" / "newer.js").write_text("newer", encoding="utf-8")
    real = oscompat.replace

    def failing(source, destination):
        if Path(destination).name == "build.json":
            raise OSError(28, "No space left on device", str(destination))
        real(source, destination)

    monkeypatch.setattr(warehouse.oscompat, "replace", failing)
    with pytest.raises(ProjectError, match="Everything was put back as it was"):
        warehouse.swap([(staged / "react", live / "react"), (staged / "build.json", live / "build.json")])
    assert sorted(p.name for p in (live / "react").iterdir()) == ["new.js"]
    assert sorted(p.name for p in (staged / "react").iterdir()) == ["newer.js"]


def test_a_counted_step_always_prints_its_line(project_copy, monkeypatch):
    """review B: a counted hook that returned None left the total one too high (3/5)."""
    from metric_layer import exports, react
    from metric_layer.build import build

    monkeypatch.setattr(react, "dashboards", lambda project: ["funnel"])
    monkeypatch.setattr(exports, "specs", lambda manifest, *more, **named: ["kpis"])
    monkeypatch.setattr(exports, "run_for_build", lambda *args: None)  # counted, with nothing to say (PP-export's is real)
    lines: list[str] = []
    build(project_copy, say=lines.append)
    assert [line.split()[1] for line in lines] == ["1/5", "2/5", "3/5", "4/5", "5/5"]
    assert lines[3].split()[2:] == ["react", "none"] and lines[4].split()[2:] == ["exports", "none"]


def test_a_stalled_download_never_holds_up_a_swap(tmp_path):
    """HIGH: stream() yielded inside the cursor's read lock, so a stalled download
    blocked every query after a swap, and the same thread deadlocked."""
    import threading

    import duckdb

    from metric_layer.warehouse import DuckDbWarehouse, ServingLimits

    path = tmp_path / "warehouse.duckdb"
    with duckdb.connect(str(path)) as connection:
        connection.execute("create table t as select range as x from range(100000)")
    served = DuckDbWarehouse(path, timezone="UTC", limits=ServingLimits(timeout_seconds=30), locked=True)
    try:
        download = served.stream("select * from t", batch_rows=1000)
        assert len(next(download)) == 1000  # the consumer stalls here
        assert int(served.query("select count(*) as n from t")["n"].iloc[0]) == 100000  # same thread: no deadlock
        new = tmp_path / "new.duckdb"
        with duckdb.connect(str(new)) as connection:
            connection.execute("create table t as select 7 as x")
        oscompat.replace(new, path)  # a build swaps a new file in
        found: dict = {}
        other = threading.Thread(target=lambda: found.update(n=served.query("select count(*) as n from t")["n"].iloc[0]),
                                 daemon=True)
        other.start()
        other.join(10)
        assert not other.is_alive() and int(found["n"]) == 1  # the swap went ahead
        with pytest.raises(ProjectError, match=r"^The build changed while this download ran, so it stopped\. Download it again\.$"):
            for _ in download:  # what was already fetched comes out; the next fetch stops it
                pass
        whole = list(served.stream("select * from t", batch_rows=1000))
        assert [len(frame) for frame in whole] == [1]
    finally:
        served.close()


def test_meta_lists_stay_lists_and_write_as_yaml():
    """review B: meta's lists became tuples, YAML writers refused it, __init__ changed it."""
    import copy
    import io
    import pickle

    import yaml
    from ruamel.yaml import YAML

    from metric_layer.engine import _frozen_meta

    meta = _frozen_meta({"synonyms": ["signups", "adds"], "plan": {"target_for": "x"}})
    assert isinstance(meta["synonyms"], list) and meta["synonyms"] == ["signups", "adds"]
    for change in (lambda: meta["synonyms"].append("x"), lambda: meta.__init__(hacked=True),
                   lambda: meta["plan"].update(a=1), lambda: meta["synonyms"].__iadd__(["x"])):
        with pytest.raises(TypeError, match="read-only"):
            change()
    assert yaml.safe_load(yaml.safe_dump(meta)) == {"synonyms": ["signups", "adds"], "plan": {"target_for": "x"}}
    out = io.StringIO()
    YAML().dump({"meta": meta}, out)
    assert "- signups" in out.getvalue()
    assert pickle.loads(pickle.dumps(meta)) == meta and copy.deepcopy(meta) is meta


# ---- the f0-core review's seams given to F0-seams-11 (seam-2, seam-3, seam-4) ---------------


def test_a_bundle_opens_its_warehouse_through_warehouse_py(project, tmp_path, monkeypatch):
    """seam-2: P4 fills Snowflake's half of open_bundle_warehouse; for_bundle never
    builds a warehouse itself."""
    from metric_layer import warehouse as warehouse_module
    from metric_layer import workspace as workspace_module
    from metric_layer.bundle import write_bundle
    from metric_layer.workspace import Workspace

    write_bundle(project, tmp_path / "bundle")
    calls = []
    real = warehouse_module.open_bundle_warehouse

    def recording(info, folder, **kwargs):
        calls.append(info["warehouse"]["type"])
        return real(info, folder, **kwargs)

    monkeypatch.setattr(workspace_module, "open_bundle_warehouse", recording)
    served = Workspace.for_bundle(tmp_path / "bundle")
    try:
        assert calls == ["duckdb"] and served.engine().query(["gross_adds"]).iloc[0]["gross_adds"] > 0
    finally:
        served.close()
    # P4 filled Snowflake's half: a Snowflake bundle needs the reader's credentials (2.1).
    with pytest.raises(ProjectError, match=r"^This build is on Snowflake; serving it needs the reader's credentials\.$"):
        real({"warehouse": {"type": "snowflake"}}, tmp_path, timezone="UTC", limits=warehouse_module.ServingLimits())


def test_the_build_fixture_counts_step_lines_only(project_copy, monkeypatch):
    """seam-3: 2.2's sample note is a line of its own; the shared fixture's check
    counts the numbered steps."""
    from metric_layer import ingest
    from metric_layer.build import build

    monkeypatch.setattr(ingest, "prepare_for_build", lambda project, target, say: say(
        "  · exchange_rates has no data yet, so this build uses its offline sample."))
    lines: list[str] = []
    build(project_copy, say=lines.append)
    steps = [line for line in lines if re.match(r"  [✓✗] \d+/\d+  ", line)]
    assert len(lines) == 5 and len(steps) == 4 and all("✓" in line for line in steps)  # 4/4: the template's export


def test_registered_block_checks_get_the_workspace(project):
    """seam-4: blocks another module registers are loaded by dashboards.py itself
    (extensions.load) and their checks get the workspace check_dashboard got."""
    from metric_layer import dashboards
    from metric_layer.dashboards import Block, check_dashboard, parse_dashboard, register_block
    from metric_layer.workspace import Workspace

    seen = []

    def parse(item, file):
        return Block(type="pivot", metrics=[item["pivot"]], line=item["__line__"])

    register_block("pivot", parse, lambda block, engine, dashboard, workspace: seen.append(workspace))
    workspace = Workspace.for_project(project)
    try:
        # 2.4.10's block types are version 2 (P1-api's format)
        dashboard = parse_dashboard("version: 2\ntitle: P\nblocks:\n  - pivot: gross_adds\n", "p", "dashboards/p.yml")
        check_dashboard(dashboard, workspace.engine(), workspace=workspace)
        check_dashboard(dashboard, workspace.engine())
        assert seen == [workspace, None]
    finally:
        dashboards.BLOCKS.pop("pivot", None)
        workspace.close()


def test_dashboards_from_a_part_are_named_by_their_repository(project_copy, tmp_path):
    """D21.5 (review A): with dashboards a part, paths.dashboards is null and each
    dashboards[] entry says "part" with its file inside that repository; ml bundle
    copies them from the part's folder."""
    import shutil
    from dataclasses import replace as changed

    from metric_layer.build import build
    from metric_layer.bundle import read_bundle, write_bundle
    from metric_layer.parts import ResolvedPart

    checkout = tmp_path / "parts" / "dashboards" / "9f8e7d6"
    shutil.copytree(project_copy.dashboards, checkout / "boards")
    part = ResolvedPart(part="dashboards", folder=checkout / "boards", repo="acme/dashboards", sha="9f8e7d6", local=None)
    project = changed(project_copy, dashboards=checkout / "boards", parts={"dashboards": part})
    info = build(project, say=lambda line: None)
    assert info["paths"]["dashboards"] is None
    entries = [(d["part"], d["file"]) for d in info["dashboards"]]
    assert ("dashboards", "growth.yml") in entries and all(part == "dashboards" for part, _ in entries)
    bundled = write_bundle(project, tmp_path / "bundle")
    assert bundled["paths"]["dashboards"] is None and bundled["dashboards"][0]["part"] == "dashboards"
    assert (tmp_path / "bundle" / "dashboards" / "growth.yml").read_bytes() == (checkout / "boards" / "growth.yml").read_bytes()
    assert "growth.yml" in [d["file"] for d in read_bundle(tmp_path / "bundle", verify=True)["dashboards"]]


def test_files_in_parts_are_named_by_their_repository_in_messages(project_copy, tmp_path, monkeypatch):
    """parts-seams (D21.5, D21.4): FileError and build's messages name a file in a
    part from another repository by that repository, and a part from a local folder
    makes build.json's git dirty. How a file is named is PP-parts'; a stand-in names
    them here, so this holds before and after PP-parts merges."""
    import shutil
    from dataclasses import replace as changed
    from datetime import date
    from types import SimpleNamespace

    from metric_layer import build as build_module
    from metric_layer import buildinfo, parts

    monkeypatch.setattr(parts, "display_name", lambda file: file.replace("data/parts/pipeline/9f8e7d6/", "acme/dbt:"),
                        raising=False)
    error = FileError("data/parts/pipeline/9f8e7d6/dbt/models/x.yml", 3, "No metric named x.")
    assert (error.file, str(error)) == ("acme/dbt:dbt/models/x.yml", "acme/dbt:dbt/models/x.yml, line 3\nNo metric named x.")
    assert FileError("dashboards/growth.yml", 2, "m").file == "dashboards/growth.yml"

    named = []
    monkeypatch.setattr(parts, "display", lambda path, project: named.append(Path(path)) or f"acme/repo:{Path(path).name}")
    manifest = {"metrics": {"metric.demo.gross_adds": {"name": "gross_adds", "original_file_path": "models/metrics.yml"}}}
    pipeline = parts.ResolvedPart(part="pipeline", folder=project_copy.pipeline, repo="acme/dbt", sha="0" * 40, local=None)
    assert build_module._metric_file(changed(project_copy, parts={"pipeline": pipeline}), manifest, "gross_adds") == \
        "acme/repo:metrics.yml"
    assert named == [project_copy.pipeline / "models" / "metrics.yml"]
    assert build_module._metric_file(project_copy, manifest, "gross_adds") == "pipeline/models/metrics.yml"

    checkout = tmp_path / "parts" / "dashboards" / "9f8e7d6"
    shutil.copytree(project_copy.dashboards, checkout / "boards")
    (checkout / "boards" / "broken.yml").write_text("version: 1\ntitle: Broken\nblocks:\n  - stat: nope\n",
                                                   encoding="utf-8")
    boards = parts.ResolvedPart(part="dashboards", folder=checkout / "boards", repo="acme/dash", sha="9f8e7d6", local=None)
    with pytest.raises(ProjectError, match=r"acme/repo:broken\.yml"):
        build_module.build(changed(project_copy, dashboards=checkout / "boards", parts={"dashboards": boards}),
                           say=lambda line: None)

    target = SimpleNamespace(name="local", type="duckdb", label="local", path=Path("warehouse.duckdb"))

    def git_of(found: list[dict]) -> dict:
        return buildinfo.collect(project_copy, target, today=date(2026, 12, 18), timezone="UTC", metrics=[], dashboards=[],
                                 predictions=[], data=None, ingestion=[], steps=[], seconds=1.0, env={}, parts=found)["git"]

    assert git_of([{"part": "pipeline", "local": True}])["dirty"] is True
    assert git_of([{"part": "pipeline", "local": False}]) == buildinfo.git_info(project_copy.root, {})


def test_literals_refuse_every_line_break():
    """c4316fd (review A): the one writer refuses each character str.splitlines() splits on."""
    from metric_layer import files

    assert literals.LINE_BREAKS == files.LINE_BREAKS
    assert {chr(code) for code in range(0x110000) if len(f"a{chr(code)}b".splitlines()) == 2} == literals.LINE_BREAKS
    for ch in sorted(literals.LINE_BREAKS):
        with pytest.raises(ProjectError, match=r"^Values with a line break can't be used as filters\.$"):
            literals.literal(f"a{ch}b")
    with pytest.raises(ProjectError, match="backslash"):  # the backslash rule still comes first
        literals.literal("a\\b\nc")
    assert literals.literal("O'Brien") == "'O''Brien'"


def test_ml_dbt_takes_its_target_after_the_commands_arguments():
    """D29.5: `ml dbt COMMAND [ARGS ...] [--target NAME]` (review A)."""
    from metric_layer.cli import _target_after_dbt_args, parser

    for argv, expected in ((["dbt", "compile", "--select", "x", "--target", "prod"], ("compile", ["--select", "x"], "prod")),
                           (["dbt", "--target", "ci", "ls"], ("ls", [], "ci")),
                           (["dbt", "ls", "--target=ci", "-q"], ("ls", ["-q"], "ci")),
                           (["dbt", "parse"], ("parse", [], None))):
        args = parser().parse_args(argv)
        _target_after_dbt_args(args)
        assert (args.dbt_command, args.dbt_args, args.target) == expected


# ---- the orchestrator's four more seams for step 1 (11.6.5 P1-api items 7, 8, 13; Snowflake values) ----


def test_the_filters_stub_parses_todays_request_shape(project):
    filters = stub("filters")
    from metric_layer.dashboard_api import BadRequest
    from metric_layer.dashboards import parse_dashboard

    dashboard = parse_dashboard("version: 1\ntitle: G\nfilters: [brand__name]\nblocks:\n  - stat: gross_adds\n",
                                "g", "dashboards/g.yml")
    parsed = filters.parse_request({"filters": {"brand__name": ["Aurora", ""]}, "dates": "last_30_days"}, dashboard)
    assert parsed.filters == {"brand__name": ["Aurora"]} and parsed.where is None and not parsed.segments
    assert filters.parse_request({"filters": {"anything__x": "a"}}).filters == {"anything__x": ["a"]}  # no dashboard
    assert filters.parse_request(None) == filters.FilterRequest()
    for body, message in (({"where": {"any": [{"dimension": "brand__name", "op": "in", "values": ["x"]}]}},
                           "where in a request isn't built yet"),
                          ({"conditions": [{"filter": 1, "values": [4]}]}, "conditions in a request isn't built yet"),
                          ({"segments": [5]}, "segments in a request isn't built yet"),
                          ({"filters": {"brand__name": {"op": "not_in", "values": ["x"]}}}, "with an operator"),
                          ({"filters": {"channel__group_name": ["Social"]}}, "g has no filter channel__group_name"),
                          ({"filters": ["Aurora"]}, "filters maps dimension names to values")):
        with pytest.raises(BadRequest, match=message):
            filters.parse_request(body, dashboard)
    with pytest.raises(BadRequest, match=r"stats=true\) aren't built yet"):  # 400 until PD2
        filters.stats(None, "brand__name")
    assert filters.parse_cli("brand__name=Aurora") == ("brand__name", ["Aurora"])
    assert filters.parse_cli("brand__name=a=b") == ("brand__name", ["a=b"])
    for text in ("brand__name", "=Aurora", "brand__name!=Aurora", "x>=1", "x==1"):
        with pytest.raises(ProjectError):
            filters.parse_cli(text)


def test_the_catalog_stub_searches_names_and_labels(project):
    catalog = stub("catalog")
    from metric_layer.workspace import Workspace

    workspace = Workspace.for_project(project)
    try:
        everything = catalog.search(workspace)
        names = [m["name"] for m in everything.metrics]
        assert everything.total == len(names) and "gross_adds" in names
        assert [m["name"] for m in catalog.search(workspace, "GROSS").metrics][:1] == ["gross_adds"]
        assert {m["name"] for m in catalog.search(workspace, search="spend").metrics} == {n for n in names if "spend" in n}
        label = next(m["label"] for m in everything.metrics if m["name"] == "gross_adds")
        assert "gross_adds" in [m["name"] for m in catalog.search(workspace, label.upper()).metrics]
        first = catalog.search(workspace, limit=1)
        assert len(first.metrics) == 1 and first.next_cursor == "1" and first.total == everything.total
        rest = catalog.search(workspace, limit=200, cursor=first.next_cursor)
        assert [m["name"] for m in first.metrics + rest.metrics] == names and rest.next_cursor is None
        assert catalog.search(workspace, "no such metric").metrics == ()
        with pytest.raises(ProjectError, match="by tag isn't built yet"):
            catalog.search(workspace, tag="finance")
        with pytest.raises(ProjectError, match="limit is a whole number from 1 to 200"):
            catalog.search(workspace, limit=0)
    finally:
        workspace.close()


def test_values_search_escapes_with_a_bang_and_writes_the_limit(project, recording_warehouse):
    """Snowflake: escape '\\' is an unterminated string there, and its limit takes no parameter."""
    from metric_layer.workspace import FileStore, Workspace

    workspace = Workspace(project.manifest, recording_warehouse, FileStore(project.dashboards), project.name,
                          locked=True, timezone=project.zone())
    assert workspace.values("brand__name", search="o") == [v for v in workspace.values("brand__name") if "o" in v.lower()]
    for text in ("%", "_", "!", "a!%_"):  # taken as text, never as patterns
        assert workspace.values("brand__name", search=text) == []
    sql, params = next((call[1], call[2]) for call in recording_warehouse.calls if "ilike" in call[1])
    assert "escape '!'" in sql and "escape '\\'" not in sql and re.search(r"limit 200\b", sql) and len(params) == 1
    workspace.close()


def test_quote_alias_names_a_column_as_the_warehouse_spells_it(project, monkeypatch):
    """P4's review: MetricFlow's unquoted aliases fold to upper case on Snowflake."""
    from metric_layer import dialects
    from metric_layer import workspace as workspace_module
    from metric_layer.workspace import Workspace

    assert dialects.quote_alias("brand__name", "duckdb") == '"brand__name"'
    assert dialects.quote_alias("brand__name", "snowflake") == '"BRAND__NAME"'
    for bad in ('brand"name', "Brand", "a b", "x" * 300):
        with pytest.raises(ProjectError, match="isn't a column name ml writes"):
            dialects.quote_alias(bad, "duckdb")
    with pytest.raises(ProjectError, match="doesn't know the SQL dialect oracle"):
        dialects.quote_alias("brand__name", "oracle")
    calls: list = []
    real = dialects.quote_alias
    monkeypatch.setattr(workspace_module, "quote_alias", lambda name, dialect: calls.append((name, dialect)) or real(name, dialect))
    workspace = Workspace.for_project(project)
    try:
        sql = workspace._values_sql("brand__name")
        assert calls == [("brand__name", "duckdb")]
        assert 'cast("brand__name" as varchar)' in sql and sql.endswith('where "brand__name" is not null')
        assert "Aurora" in workspace.values("brand__name")
    finally:
        workspace.close()


# ---- step 2: the W rows (11.6.3 W-1 to W-5; 12.5.1 items 11 and 12), V51, and the CLI ------


def test_page_files_get_mls_own_content_types(monkeypatch):
    """W-1: never mimetypes or the OS registry (some Windows registries say text/plain for .js)."""
    import mimetypes

    import starlette.responses
    from starlette.testclient import TestClient

    from metric_layer import web

    wrong = lambda *args, **kwargs: ("text/plain", None)  # noqa: E731
    monkeypatch.setattr(mimetypes, "guess_type", wrong)
    monkeypatch.setattr(starlette.responses, "guess_type", wrong, raising=False)
    assert set(web.CONTENT_TYPES) == web.SERVED
    client = TestClient(web.static_app())  # a plain ASGI app: no lifespan to run
    for path, expected in (("ml.js", "text/javascript"), ("plugins.js", "text/javascript"), ("ml.css", "text/css"),
                           ("index.html", "text/html"), ("overlays/compare.js", "text/javascript")):
        answer = client.get(f"/{path}")
        assert answer.status_code == 200 and answer.headers["content-type"].split(";")[0] == expected, path


PART_11_WEB_MODULES = ["jobs.js", "exports.js", "overlays/compare.js", "overlays/band.js", "overlays/target.js",
                       "cells/change.js", "cells/band.js", "cells/attainment.js", "cells/gap.js", "cells/target.js",
                       "filters/index.js", "explore-advanced.js", "metrics/index.js", "pages/relationships.js",
                       "react/index.js"]


def test_the_page_imports_every_part_11_module_once():
    """W-2: plugins.js imports each Part 11 web module (each a stub that registers
    nothing until its track fills it: PD1's comparison overlay and change cell, D12),
    and ml.js imports plugins.js once."""
    from metric_layer import web

    plugins = (web.FOLDER / "plugins.js").read_text(encoding="utf-8")
    assert re.findall(r'^import "\./([^"]+)";$', plugins, re.M) == PART_11_WEB_MODULES
    filled = {"overlays/compare.js": 'registerOverlay("compare"', "cells/change.js": 'registerCell("change"'}
    for name in PART_11_WEB_MODULES:
        text = (web.FOLDER / name).read_text(encoding="utf-8")
        if name in filled:
            assert filled[name] in text, name
        elif "F0-seams-11" in text:  # still the stub: it registers nothing
            assert text.rstrip().endswith("export {};"), name
        else:  # a filled module registers its controls, params, blocks or lists
            assert "register" in text, name
    ml = (web.FOLDER / "ml.js").read_text(encoding="utf-8")
    assert len(re.findall(r'^import "\./plugins\.js";', ml, re.M)) == 1


def test_the_dev_server_collects_the_scheduler_and_react(project):
    """W-2 and W-5: app.py collects their routes and lifespans like mcp.py's;
    the scheduler stub refuses ml dev's job flags until P5-jobs-11."""
    import argparse

    from starlette.testclient import TestClient

    from metric_layer.devserver import app, react, scheduler
    from metric_layer.workspace import Workspace

    assert scheduler in app.MODULES and react in app.MODULES
    workspace = Workspace.for_project(project)
    try:
        with TestClient(app.create_app(workspace, project=project, port=4100), base_url="http://localhost:4100") as client:
            assert client.get("/api/health").status_code == 200  # both lifespans ran
    finally:
        workspace.close()
    if getattr(scheduler, "STUB", None):  # the stub's refusals; PP-sched's checks are in tests/test_scheduler.py
        for flag, attribute in (("--schedule", "schedule"), ("--catch-up", "catch_up")):
            with pytest.raises(ProjectError, match=f"ml dev {flag} isn't built yet in this branch"):
                scheduler.check_args(argparse.Namespace(**{attribute: True}))
    scheduler.check_args(argparse.Namespace())


def test_registered_routes_reach_the_dev_server(project, monkeypatch):
    """W-3: Route.action (view, explore, save_dashboard) and audit; register_route
    adds a row another module serves, and dashboard_api.routes() loads the modules
    that register rows before a server reads the table."""
    from starlette.testclient import TestClient

    from metric_layer import dashboard_api, extensions
    from metric_layer.devserver import app
    from metric_layer.workspace import Workspace

    row = dashboard_api.Route("GET", "/plans", lambda ws: {"plans": []}, "local and cloud", "explore", audit=True)
    assert (dashboard_api.Route("GET", "/x", None, "local").action, row.audit) == ("view", True)
    monkeypatch.setattr(dashboard_api, "ROUTES", list(dashboard_api.ROUTES))
    monkeypatch.setattr(app, "ROUTES", dashboard_api.ROUTES)
    loaded = []
    monkeypatch.setattr(extensions, "load", lambda: loaded.append(True) or list(extensions.MODULES))
    dashboard_api.register_route(row)
    assert dashboard_api.routes()[-1] is row and loaded
    workspace = Workspace.for_project(project)
    try:
        with TestClient(app.create_app(workspace, project=project, port=4100), base_url="http://localhost:4100") as client:
            answer = client.get("/api/plans")
        assert answer.status_code == 501  # served as a row no module serves yet, never a 404
    finally:
        workspace.close()


def test_events_publish_reaches_the_streams_listeners():
    """W-4: publish(event, data) for other modules' server-sent events (D24)."""
    from metric_layer.devserver import events

    got: list = []
    events._listeners.append(lambda event, data: got.append((event, data)))
    try:
        events.publish("job.progress", {"job": "nightly", "done": 3})
        assert got == [("job.progress", {"job": "nightly", "done": 3})]
        for bad in ("Job", "", "a b", "x" * 65, "-x"):
            with pytest.raises(ValueError, match="can't be an event name"):
                events.publish(bad, {})
        with pytest.raises(TypeError):
            events.publish("job.progress", [1])
        with pytest.raises(TypeError):
            events.publish("job.progress", {"when": object()})  # the stream couldn't send it
    finally:
        events._listeners.pop()
    events.publish("job.progress", {})  # nobody listens: dropped


def test_every_serving_query_of_the_template_dashboards_goes_through_the_warehouse(project, recording_warehouse):
    """V51 (N21, rule 21): describing each template dashboard (with its filters'
    values), every block and every filter's searched values (what GET /values
    calls) reach DuckDB only through Warehouse.query, and every_option.yml's blocks
    too once it is in the template."""
    from metric_layer import dashboard_api
    from metric_layer.workspace import FileStore, Workspace

    workspace = Workspace(project.manifest, recording_warehouse, FileStore(project.dashboards, "dashboards"),
                          project.name, locked=True, timezone=project.zone())
    names = [name for name in ("growth", "every_option") if (project.dashboards / f"{name}.yml").exists()]
    blocks = 0
    with recording_warehouse.guard():
        for name in names:
            described = dashboard_api.describe(workspace, name)
            for block in described["blocks"]:
                for dates in (None, "last_30_days"):
                    dashboard_api.block(workspace, name, block["index"], {"dates": dates} if dates else {})
                    blocks += 1
            for item in described["filters"]:
                if item.get("kind", "category") in ("category", "entity"):  # D13.6's other kinds list no values
                    workspace.values(item["dimension"], search="a")  # 2.5.4's describe names it dimension
    assert names[0] == "growth" and blocks >= 2 * 4
    kinds = {call[0] for call in recording_warehouse.calls}
    assert kinds == {"query"} and len(recording_warehouse.calls) >= blocks


def test_ml_query_takes_descending_order_columns():
    """12.2.6's example: argparse reads -spend as a flag unless --order's items
    are passed as --order=ITEM; only --order, and only for ml query."""
    from metric_layer.cli import _order_values, parser

    argv = "query spend gross_adds --by brand__name --order -spend --limit 3".split()
    args = parser().parse_args(_order_values(argv))
    assert (args.metrics, args.by, args.order, args.limit) == (["spend", "gross_adds"], ["brand__name"], ["-spend"], 3)
    assert parser().parse_args(_order_values("query spend --order -spend,cpa".split())).order == ["-spend,cpa"]
    assert parser().parse_args(_order_values("query spend --order -spend cpa --limit 2".split())).order == ["-spend", "cpa"]
    assert _order_values(["dbt", "run", "--order", "-x"]) == ["dbt", "run", "--order", "-x"]  # not ml query's


def test_an_error_prints_after_what_the_command_printed_in_a_pipe():
    """stdout is buffered in a pipe (a CI log) and stderr isn't: main flushes stdout
    before it prints an error, so the error comes last, as in a terminal."""
    import subprocess
    import sys

    code = (
        "import sys\n"
        "import metric_layer.yamlformat as module\n"
        "from metric_layer import cli\n"
        "from metric_layer.files import ProjectError\n"
        "def fake(args):\n"
        "    print('  a line the command printed')\n"
        "    raise ProjectError('the error')\n"
        "module.run = fake\n"
        "sys.exit(cli.main(['format']))\n"
    )
    run = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8")
    assert run.returncode == 1
    assert run.stdout.index("a line the command printed") < run.stdout.index("the error"), run.stdout
