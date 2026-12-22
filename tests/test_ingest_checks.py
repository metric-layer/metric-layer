"""ingestion/<source>.yml and the data checks (contract Part 11, D22.2, D22.5, D22.8,
D22.11; Part 12's seams, 12.5.3; track PP-ingest). Offline: HTTP is mocked inside ml
ingest's child process and the network is blocked (test_ingest.py's `http` fixture)."""

from __future__ import annotations

import json
import sys
import textwrap
from datetime import date

import duckdb
import pytest

from metric_layer import ingest, ingest_settings, rawstore
from metric_layer.build import build
from metric_layer.files import FileError, ProjectError
from metric_layer.ingest_checks import SettingsMistake, compile_check, run_checks

from test_ingest import digest, http, raw_rows, rates  # noqa: F401 - http is a fixture

TODAY = date(2026, 12, 18)
FILE = "ingestion/shop.yml"


def settings(text: str) -> ingest_settings.SourceSettings:
    return ingest_settings.parse(textwrap.dedent(text), "shop", FILE, TODAY)


# ---- the settings file (D22.2) ----------------------------------------------------------


def test_every_key_with_its_defaults():
    plain = settings("version: 1\n")
    assert (plain.start, plain.lookback, plain.schema, plain.freshness, plain.checks) == (None, None, "evolve", None, ())
    full = settings("""\
        start: -30d
        lookback: 12h
        schema: freeze
        freshness: {column: loaded_at, warn_after: 30m}
        checks:
          - {table: orders, min_rows: 1, severity: warn, name: some orders}
    """)
    assert full.start == date(2026, 11, 18) and full.lookback.total_seconds() == 12 * 3600
    assert full.schema == "freeze" and full.freshness.column == "loaded_at" and full.freshness.warn_text == "30m"
    [check] = full.checks
    assert (check.table, check.kind, check.value, check.severity, check.name, check.line) == (
        "orders", "min_rows", 1, "warn", "some orders", 6)
    assert settings("start: 2025-01-01\n").start == date(2025, 1, 1)


def test_ages_in_their_largest_unit():
    from datetime import timedelta

    assert [ingest_settings.age_text(timedelta(seconds=n)) for n in (30, 125, 3 * 3600 + 7, 5 * 86400 + 3600)] == [
        "less than a minute", "2 minutes", "3 hours", "5 days"]


def test_ml_check_names_a_bad_source_file_once(project_copy):
    (project_copy.ingestion / "shop.yml").write_text("version: 1\n", encoding="utf-8")
    (project_copy.ingestion / "Bad-Name.py").write_text("import dlt\n", encoding="utf-8")
    problems = ingest_settings.check(project_copy)
    assert len(problems) == 1 and "Bad-Name" in str(problems[0])


def test_an_empty_value_is_unset():
    assert settings("lookback:\nstart:\n").lookback is None and settings("start:\n").start is None


@pytest.mark.parametrize("text, line, message", [
    ("lookbak: 3d\n", 1, "Unknown setting lookbak. Did you mean lookback?"),
    ("version: 2\n", 1, "version must be 1."),
    ("start: yesterday\n", 1, "start must be a date like 2025-01-01, or a number of days back like -400d, not yesterday."),
    ("lookback: 3w\n", 1, "lookback must be a number of hours or days, like 3d or 12h, not 3w."),
    ("lookback: 30m\n", 1, "lookback must be a number of hours or days, like 3d or 12h, not 30m."),
    ("lookback: 120d\n", 1, "lookback must be between 1 hour and 90 days, like 3d or 12h."),
    ("schema: frozen\n", 1, "schema must be evolve or freeze, not frozen. Did you mean freeze?"),
    ("freshness:\n  column: date\n", 2, "freshness needs warn_after, error_after or both, like warn_after: 4d."),
    ("freshness:\n  column: date\n  warn_after: 7d\n  error_after: 4d\n", 4, "error_after must be at least warn_after."),
    ("checks: rates\n", 1, "checks is a list: each item names a table and one check, like - table: rates."),
    ("checks:\n  - not_null: [a]\n", 2, "Each check needs the table it checks, like table: rates."),
    ("checks:\n  - table: t\n    not_null: [a]\n    unique: [a]\n", 2,
     "Each check has exactly one kind (not_null, unique, accepted_values, range, min_rows, min_new_rows, relationship, "
     "expression); this one has not_null, unique."),
    ("checks:\n  - table: t\n    nonnull: [a]\n", 3, "Unknown setting nonnull. Did you mean not_null?"),
    ("checks:\n  - table: t\n    severity: fatal\n    min_rows: 1\n", 3, "severity must be error or warn, not fatal."),
    ("checks:\n  - table: t\n    not_null: []\n", 3, "Give a list of columns, like [date, quote]."),
    ("checks:\n  - table: t\n    range: {column: x}\n", 3, "range needs min, max or both, like min: 0."),
    ("checks:\n  - table: t\n    range: {column: x, min: 5, max: 1}\n", 3, "min is above max."),
    ("checks:\n  - table: t\n    accepted_values: {column: x}\n", 3, "Give the accepted values as a list, like values: [USD]."),
    ("checks:\n  - table: t\n    min_new_rows: -1\n", 3, "min_new_rows is a whole number of rows, like min_new_rows: 1."),
    ("checks:\n  - table: t\n    relationship: {column: x, to: other.table}\n", 3,
     "to names a raw table's column: <source>.<table>.<column>, like to: currencies.codes.code."),
    ("checks:\n  - table: t\n    expression: rate > 0; drop table t\n", 3, "expression is one condition, without ;."),
    ("checks:\n  - table: t\n    accepted_values: {column: x, values: [GB, NO]}\n", 3,
     "YAML reads yes, no, on, off, true and false as true or false: write such a value in quotes, like values: ['NO']."),
    ("lookback: 3d\nschema: freeze\nlookback: 5d\n", 3, "Duplicate key lookback on lines 1 and 3."),
    ("checks:\n  - table: t\n    min_rows: 1\nchecks:\n  - table: u\n    min_rows: 1\n", 4,
     "Duplicate key checks on lines 1 and 4."),
])
def test_mistakes_name_the_line(text, line, message):
    with pytest.raises(FileError) as failure:
        settings(text)
    assert (failure.value.line, failure.value.message.splitlines()[0]) == (line, message)


def test_registered_keys_and_ml_check(project_copy):
    seen = []
    registered = list(ingest_settings._registered)  # lake.py's lake: and tables: stay registered
    ingest_settings.register_keys(("example",), lambda key, value, file, line: {"parsed": value},
                                  lambda parsed: seen.append(parsed.extra))
    try:
        parsed = settings("example: {url: s3://bucket/x}\n")
        assert parsed.extra == {"example": {"parsed": {"url": "s3://bucket/x"}}} and seen == [parsed.extra]
        with pytest.raises(ValueError, match="already a setting"):
            ingest_settings.register_keys(("example",), lambda *a: None)
    finally:
        ingest_settings._registered[:] = registered
    (project_copy.ingestion / "orphan.yml").write_text("lookback: 3d\n", encoding="utf-8")
    (project_copy.ingestion / "exchange_rates.yml").write_text("lookback: 3w\n", encoding="utf-8")
    problems = [str(problem) for problem in ingest_settings.check(project_copy)]
    assert problems == [
        "ingestion/exchange_rates.yml, line 1\nlookback must be a number of hours or days, like 3d or 12h, not 3w.",
        "ingestion/orphan.yml, line 1\ningestion/orphan.yml has no source: add ingestion/orphan.py, or remove the file.",
    ]


# ---- every check kind, on DuckDB ------------------------------------------------------------


class Tables:
    """ingest_checks.Tables over a DuckDB connection: the source shop's tables in schema shop."""

    placeholder = "?"

    def __init__(self, connection):
        self.connection = connection

    def _columns(self, schema, table):
        rows = self.connection.execute("select column_name from information_schema.columns where table_schema = ? "
                                       "and table_name = ? order by ordinal_position", [schema, table]).fetchall()
        return [row[0] for row in rows] or None

    def names(self):
        return [row[0] for row in self.connection.execute(
            "select table_name from information_schema.tables where table_schema = 'shop'").fetchall()]

    def columns(self, table):
        return self._columns("shop", table)

    def other_columns(self, source, table):
        return self._columns(source, table)

    def table(self, table):
        return f'"shop"."{table}"'

    def other_table(self, source, table):
        return f'"{source}"."{table}"'

    def column(self, name):
        return f'"{name}"'

    def count(self, sql, params):
        return self.connection.execute(sql, list(params)).fetchone()[0]


@pytest.fixture
def shop():
    connection = duckdb.connect()
    connection.execute("create schema shop; create schema ref")
    connection.execute("create table shop.orders as select * from (values (1, 'EUR', 10.0, 'a'), (2, 'USD', -1.0, 'b'), "
                       "(2, null, 5.0, 'zz')) t(id, currency, amount, code)")
    connection.execute("create table ref.codes as select * from (values ('a'), ('b')) t(code)")
    connection.execute("create table ref.currencies as select * from (values ('EUR'), ('USD')) t(code)")
    yield Tables(connection)
    connection.close()


@pytest.mark.parametrize("check, passes, fails", [
    ("not_null: [id]", True, None),
    ("not_null: [id, currency]", False, "orders has 1 row with a null in id, currency"),
    ("unique: [code]", True, None),
    ("unique: [id]", False, "orders has 1 id value that appears more than once"),
    ("accepted_values: {column: currency, values: [EUR, USD]}", True, None),
    ("accepted_values: {column: currency, values: [EUR]}", False, "orders.currency has 1 row outside EUR"),
    ("range: {column: amount, min: -5, max: 10}", True, None),
    ("range: {column: amount, min: 0}", False, "orders.amount has 1 row below 0"),
    ("range: {column: amount, min: 0, max: 6}", False, "orders.amount has 2 rows outside 0 to 6"),
    ("min_rows: 3", True, None),
    ("min_rows: 4", False, "orders has 3 rows, fewer than 4"),
    ("min_new_rows: 2", True, None),
    ("min_new_rows: 5", False, "orders: 2 new rows (min_new_rows 5)"),
    ("relationship: {column: code, to: ref.codes.code}", False,
     "orders.code has 1 row with a value missing from ref.codes.code"),
    ("relationship: {column: currency, to: ref.currencies.code}", True, None),
    ("expression: amount > -10", True, None),
    ("expression: amount >= 0", False, "orders has 1 row where amount >= 0 isn't true"),
])
def test_every_check_kind_passes_and_fails(shop, check, passes, fails):
    rule = settings(f"checks:\n  - table: orders\n    {check}\n")
    [result] = run_checks(rule, shop, {"orders": 2})
    assert (result.passed, result.message or None) == (passes, fails)
    assert result.check.line == 3


def test_values_are_bound_and_names_are_checked(shop):
    rule = settings("checks:\n  - table: orders\n    accepted_values: {column: currency, values: [\"x' or 1=1 --\"]}\n")
    sql, params = compile_check(rule.checks[0], shop)
    assert "x'" not in sql and params == ["x' or 1=1 --"]
    with pytest.raises(SettingsMistake) as failure:
        run_checks(settings("\n\nchecks:\n  - table: orders\n    not_null: [amout]\n"), shop, {})
    assert str(failure.value) == "ingestion/shop.yml, line 5\norders has no column amout. Did you mean amount?"
    with pytest.raises(SettingsMistake, match=r"^ingestion/shop\.yml, line 3\nshop has no table order\. Did you mean orders\?$"):
        run_checks(settings("checks:\n  - table: order\n    min_rows: 1\n"), shop, {})
    with pytest.raises(SettingsMistake, match=r"No raw table nowhere\.codes for nowhere\.codes\.code"):
        run_checks(settings("checks:\n  - table: orders\n    relationship: {column: code, to: nowhere.codes.code}\n"),
                   shop, {})


# ---- on a real load (D22.5, D22.8, D22.12) -----------------------------------------------------


def edit_settings(project, old: str, new: str) -> None:
    path = project.ingestion / "exchange_rates.yml"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_a_failing_check_changes_nothing(project_copy, http):
    rows = rates("2026-12-17", "2026-12-18")
    rows[0]["rate"] = -1.0
    http.answer(rows)
    raw = project_copy.data / "raw.duckdb"
    before = digest(raw)
    lines: list[str] = []
    results = ingest.ingest(project_copy, project_copy.target(), say=lines.append)
    assert not results[0].ok
    assert lines[0] == ("  ✗ exchange_rates   check failed: rates.rate has 1 row below 0 "
                        "(range, ingestion/exchange_rates.yml, line 18)")
    assert digest(raw) == before


def test_a_warning_doesnt_fail_and_build_json_keeps_it(project_copy, http):
    http.answer(rates("2026-12-17", "2026-12-18"))
    ingest.ingest(project_copy, project_copy.target(), say=lambda line: None)
    http.answer(rates("2026-12-18"))  # nothing new: min_new_rows 1 is a warning in the template
    lines: list[str] = []
    results = ingest.ingest(project_copy, project_copy.target(), say=lines.append)
    assert results[0].ok and results[0].warnings == ("rates: 0 new rows (min_new_rows 1)",)
    assert " · checks: 4 passed, 1 warned · " in lines[0] and lines[1] == "    ! rates: 0 new rows (min_new_rows 1)"
    info = build(project_copy, say=lambda line: None)
    [entry] = info["ingestion"]
    assert entry["sample"] is False and entry["backfill"] is True and entry["lookback_days"] == 3
    assert entry["checks"] == {"passed": 4, "warned": 1, "warnings": ["rates: 0 new rows (min_new_rows 1)"]}
    assert entry["freshness"] == {"column": "date", "newest": "2026-12-18", "warn_after": "4d", "error_after": "7d"}


def test_freshness_after_a_load_is_a_warning(project_copy, http):
    http.answer(rates("2026-12-08", "2026-12-09"))  # nine days old on 18 Dec: past error_after 7d
    lines: list[str] = []
    results = ingest.ingest(project_copy, project_copy.target(), say=lines.append)
    assert results[0].ok
    assert "    ! rates: newest row 9 Dec (9 days old) · error after 7 days" in lines


def test_schema_freeze_refuses_a_new_column(project_copy, http):
    http.answer(rates("2026-12-17"))
    ingest.ingest(project_copy, project_copy.target(), say=lambda line: None)  # the first load may create tables
    edit_settings(project_copy, "schema: evolve", "schema: freeze")
    raw = project_copy.data / "raw.duckdb"
    before = digest(raw)
    http.answer([{**row, "source": "ecb"} for row in rates("2026-12-18")])
    results = ingest.ingest(project_copy, project_copy.target(), say=lambda line: None)
    assert not results[0].ok
    assert results[0].error == ("ingestion/exchange_rates.yml, line 5\nschema: freeze refused a new column source in "
                                "rates. Allow it with schema: evolve for one load, then freeze again.")
    assert digest(raw) == before


def test_a_check_naming_a_missing_column(project_copy, http):
    edit_settings(project_copy, "range: {column: rate, min: 0}", "range: {column: rat, min: 0}")
    http.answer(rates("2026-12-18"))
    lines: list[str] = []
    ingest.ingest(project_copy, project_copy.target(), say=lines.append)
    assert lines[:2] == ["  ✗ exchange_rates   ingestion/exchange_rates.yml, line 18",
                         "      rates has no column rat. Did you mean rate?"]


def test_a_check_whose_sql_fails_names_its_line(project_copy, http):
    path = project_copy.ingestion / "exchange_rates.yml"
    path.write_text(path.read_text(encoding="utf-8") + "  - table: rates\n    expression: rat > 0\n", encoding="utf-8")
    http.answer(rates("2026-12-18"))
    raw = project_copy.data / "raw.duckdb"
    before = digest(raw)
    lines: list[str] = []
    results = ingest.ingest(project_copy, project_copy.target(), say=lines.append)
    assert not results[0].ok and digest(raw) == before
    assert lines[0] == "  ✗ exchange_rates   ingestion/exchange_rates.yml, line 23"
    assert lines[1].startswith("      This check's SQL fails: Binder Error") and "Traceback" not in "\n".join(lines)


def test_checks_judge_only_the_rows_this_load_brought(project_copy, http):
    edit_settings(project_copy, "range: {column: rate, min: 0}", "range: {column: rate, min: 0}\n    severity: warn")
    rows = rates("2026-12-16", "2026-12-17")
    rows[0]["rate"] = -1.0
    http.answer(rows)
    results = ingest.ingest(project_copy, project_copy.target(), say=lambda line: None)
    assert results[0].ok and results[0].warnings[0] == "rates.rate has 1 row below 0"
    edit_settings(project_copy, "range: {column: rate, min: 0}\n    severity: warn", "range: {column: rate, min: 0}")
    http.answer(rates("2026-12-18"))  # the bad row is still in rates, but this load's rows are fine
    results = ingest.ingest(project_copy, project_copy.target(), say=lambda line: None)
    assert results[0].ok, results[0].error


def test_a_load_that_brings_no_rows_is_judged_as_empty(project_copy, http):
    http.answer([])  # the first live load: no table yet
    lines: list[str] = []
    results = ingest.ingest(project_copy, project_copy.target(), say=lines.append)
    assert results[0].ok, results[0].error
    assert "checks: 4 passed, 1 warned" in lines[0] and "    ! rates: 0 new rows (min_new_rows 1)" in lines


# ---- Part 12's seams (12.5.3) ----------------------------------------------------------------------

KIND = '''
"""A test kind of source: ingestion/<name>.list holds one number per line."""
from metric_layer import ingest


def find(project):
    return [ingest.SourceFile(path.stem, path, project.ingestion / "samples" / path.stem) for path in
            sorted(project.ingestion.glob("*.list"))]


def make(project, source, settings, credentials, limits):
    import dlt

    numbers = [int(line) for line in source.path.read_text(encoding="utf-8").split()]

    @dlt.resource(name="numbers", primary_key="n", write_disposition="merge")
    def rows():
        yield [{"n": n} for n in numbers]

    return rows


ingest.register_source_kind("list", find, make)
'''


def test_a_registered_kind_of_source(project_copy, http, monkeypatch):
    folder = http.routes.parent / "site"
    (folder / "listkind.py").write_text(KIND, encoding="utf-8")
    monkeypatch.syspath_prepend(str(folder))
    import importlib

    module = importlib.import_module("listkind")
    try:
        (project_copy.ingestion / "lucky.list").write_text("7\n13\n", encoding="utf-8")
        sources = {s.name: s.kind for s in ingest.find_sources(project_copy)}
        assert sources == {"exchange_rates": "python", "lucky": "list"}
        assert "listkind" in ingest.registrant_modules()
        results = ingest.ingest(project_copy, project_copy.target(), ["lucky"], say=lambda line: None)
        assert results[0].ok, results[0].error
        assert raw_rows(project_copy, "select n from lucky.numbers order by n") == [(7,), (13,)]
        (project_copy.ingestion / "lucky.py").write_text("import dlt\n", encoding="utf-8")
        with pytest.raises(ProjectError, match=r"^lucky is defined twice: ingestion/lucky\.py and ingestion/lucky\.list\. Keep one\.$"):
            ingest.find_sources(project_copy)
    finally:
        ingest._kinds.pop("list", None)
        ingest._registrants.discard(module.__name__)
        sys.modules.pop("listkind", None)


def test_the_registering_module_is_imported_again(project_copy, http, monkeypatch):
    folder = http.routes.parent / "site"
    (folder / "listimpl.py").write_text(KIND.replace('ingest.register_source_kind("list", find, make)', ""),
                                        encoding="utf-8")
    (folder / "listreg.py").write_text('import listimpl\nfrom metric_layer import ingest\n\n'
                                       'ingest.register_source_kind("list", listimpl.find, listimpl.make)\n',
                                       encoding="utf-8")
    monkeypatch.syspath_prepend(str(folder))
    import importlib

    importlib.import_module("listreg")
    try:
        assert "listreg" in ingest.registrant_modules() and "listimpl" not in ingest.registrant_modules()
        (project_copy.ingestion / "lucky.list").write_text("7\n", encoding="utf-8")
        results = ingest.ingest(project_copy, project_copy.target(), ["lucky"], say=lambda line: None)
        assert results[0].ok, results[0].error
        with pytest.raises(ValueError, match="importable module"):
            exec("ingest.register_source_kind('other', None, None)", {"__name__": "__main__", "ingest": ingest})
    finally:
        ingest._kinds.pop("list", None)
        ingest._registrants.discard("listreg")
        sys.modules.pop("listreg", None)
        sys.modules.pop("listimpl", None)


def test_the_kinds_modules_load_before_sources_and_settings(project_copy):
    """SOURCE_KIND_MODULES (12.5.3): a fresh ml finds lake sources, and reads lake: and tables:,
    though nothing imported metric_layer.lake (in this process the tests already have)."""
    import subprocess

    assert ingest.SOURCE_KIND_MODULES == ("lake",)
    (project_copy.ingestion / "events.yml").write_text(
        "version: 1\nlake:\n  url: ./lake\ntables:\n  t: {path: t.csv}\n", encoding="utf-8")
    code = textwrap.dedent("""
        import sys
        from metric_layer import ingest, ingest_settings
        from metric_layer.project import load_project
        project = load_project(sys.argv[1])
        before = "metric_layer.lake" in sys.modules
        found = sorted((s.name, s.kind) for s in ingest.find_sources(project))
        print(before, found)
        """)
    out = subprocess.run([sys.executable, "-c", code, str(project_copy.root)], capture_output=True, text=True,
                         encoding="utf-8", check=False)
    assert out.stdout.strip() == "False [('events', 'lake'), ('exchange_rates', 'python')]", out.stderr
    code = textwrap.dedent("""
        import sys
        from metric_layer import ingest_settings
        from metric_layer.project import load_project
        print(ingest_settings.load(load_project(sys.argv[1]), "events").extra["lake"])
        """)
    out = subprocess.run([sys.executable, "-c", code, str(project_copy.root)], capture_output=True, text=True,
                         encoding="utf-8", check=False)
    assert out.stdout.strip() == "{'url': './lake'}", out.stderr


RUN_KIND = KIND.replace('ingest.register_source_kind("list", find, make)', "") + '''

def make_noting(project, source, settings, credentials, limits):
    """Writes the run's flags it was given next to the source, then makes it."""
    import json

    run = limits["run"]
    noted = {"start": run["start"] and run["start"].isoformat(), "end": run["end"] and run["end"].isoformat(),
             "lookback": run["lookback"] and run["lookback"].total_seconds(),
             "full_refresh": run["full_refresh"], "dev": run["dev"]}
    source.path.with_name(source.path.stem + ".run.json").write_text(json.dumps(noted), encoding="utf-8")
    return make(project, source, settings, credentials, limits)


ingest.register_source_kind("list", find, make_noting)
'''


def test_a_kinds_make_gets_the_runs_flags(project_copy, http, monkeypatch):
    """limits["run"] (12.5.3): a kind can refuse what doesn't apply to it in its own words."""
    folder = http.routes.parent / "site"
    (folder / "runkind.py").write_text(RUN_KIND, encoding="utf-8")
    monkeypatch.syspath_prepend(str(folder))
    import importlib

    module = importlib.import_module("runkind")
    noted = project_copy.ingestion / "lucky.run.json"
    (project_copy.ingestion / "lucky.list").write_text("7\n", encoding="utf-8")

    def flags(**options) -> dict:
        noted.unlink(missing_ok=True)
        try:
            ingest.ingest(project_copy, project_copy.target(), ["lucky"], say=lambda line: None, **options)
        except ProjectError as refused:  # a backfill or a lookback: refused after make(), which noted them first
            assert "has no incremental cursor ml can set" in str(refused)
        return json.loads(noted.read_text(encoding="utf-8"))

    try:
        nothing = {"start": None, "end": None, "lookback": None, "full_refresh": False, "dev": False}
        assert flags() == nothing
        assert flags(full_refresh=True) == {**nothing, "full_refresh": True}
        assert flags(dev=True) == {**nothing, "dev": True}
        assert flags(start=date(2026, 1, 1), end=date(2026, 1, 31)) == {**nothing, "start": "2026-01-01",
                                                                         "end": "2026-01-31"}
        assert flags(lookback="2d") == {**nothing, "lookback": 172800.0}
    finally:
        ingest._kinds.pop("list", None)
        ingest._registrants.discard(module.__name__)
        sys.modules.pop("runkind", None)


NOTES_KIND = KIND.replace('ingest.register_source_kind("list", find, make)', "") + '''

def make_with_notes(project, source, settings, credentials, limits):
    made = make(project, source, settings, credentials, limits)
    made.ml_notes = lambda: {"tables": {"numbers": "2 lines, 2 rows"},
                             "warnings": [f"{source.name}.numbers: a word from the kind"]}
    return made


ingest.register_source_kind("list", find, make_with_notes)
'''


def test_a_kinds_notes_say_its_tables_and_warnings(project_copy, http, monkeypatch):
    """ml_notes() (12.5.3): a kind's words replace "N new rows, M in all" in the load line, and its
    warnings join the checks' in the result (so ml run's events and build.json get them), not
    in the checks' own list."""
    folder = http.routes.parent / "site"
    (folder / "noteskind.py").write_text(NOTES_KIND, encoding="utf-8")
    monkeypatch.syspath_prepend(str(folder))
    import importlib

    module = importlib.import_module("noteskind")
    (project_copy.ingestion / "lucky.list").write_text("7\n13\n", encoding="utf-8")
    try:
        lines: list[str] = []
        result = ingest.ingest(project_copy, project_copy.target(), ["lucky"], say=lines.append)[0]
        assert result.ok, result.error
        assert result.report["notes"] == {"numbers": "2 lines, 2 rows"}
        assert result.warnings == ("lucky.numbers: a word from the kind",)
        assert result.report["checks"]["warnings"] == []
        done = next(line for line in lines if line.startswith("  ✓ lucky"))
        assert done.split("lucky", 1)[1].strip().startswith("numbers: 2 lines, 2 rows · ") and "new row" not in done
        assert "    ! lucky.numbers: a word from the kind" in lines
        # --dev and backfills keep their own words.
        dev: list[str] = []
        ingest.ingest(project_copy, project_copy.target(), ["lucky"], say=dev.append, dev=True)
        assert "numbers: 2 rows" in next(line for line in dev if line.startswith("  ✓ lucky"))
    finally:
        ingest._kinds.pop("list", None)
        ingest._registrants.discard(module.__name__)
        sys.modules.pop("noteskind", None)


def test_describe_tables(project_copy, http):
    http.answer(rates("2026-12-17", "2026-12-18"))
    ingest.ingest(project_copy, project_copy.target(), say=lambda line: None)
    [table] = rawstore.describe_tables(project_copy, project_copy.target())
    assert (table.source, table.table, table.relation, table.rows, table.primary_key, table.stats) == (
        "exchange_rates", "rates", "raw.exchange_rates.rates", 6, ("date", "quote"), "complete")
    columns = {column.name: column for column in table.columns}
    assert set(columns) == {"date", "rate", "base", "quote"}  # dlt's own columns are left out
    assert (columns["quote"].type, columns["quote"].distinct, columns["quote"].nulls) == ("VARCHAR", 3, 0)
    [short] = rawstore.describe_tables(project_copy, project_copy.target(), limits={"max_rows": 5})
    assert (short.stats, short.reason, short.columns[0].distinct) == ("rows_only", "more than 5 rows", None)
    assert json.dumps([t.relation for t in rawstore.describe_tables(project_copy, project_copy.target(), stats=False)])
