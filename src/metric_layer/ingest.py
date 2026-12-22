"""`ml ingest`: loads raw data with dlt (contract 2.2, track P3).

Each file in ingestion/ is one dlt source, named after the file. `ml ingest` runs
the sources into the raw store (rawstore.py): data/raw.duckdb for DuckDB targets,
which dbt attaches read-only as `raw`, or the target's database on Snowflake.
`ml build` never calls an API: it reads what the last ingest stored.

How a run stays safe (2.2's safeguards):

- It holds the project lock, so a build and an ingest never overlap.
- DuckDB: every source runs into a copy of data/raw.duckdb, and the copy is
  swapped in only when every source passed. A failed run changes nothing.
- dlt's working folder, data/dlt/pipelines/<source>, is wiped before each run,
  so the raw store is the only state (a kept folder can skip days for good).
- dlt runs in a child process (`python -m metric_layer.ingest --child ...`): it
  installs signal handlers and keeps process-wide state, and the child's exit
  releases the DuckDB lock. The child turns dlt's telemetry off and keeps its
  working files under data/. It prints one JSON line per source on stdout;
  dlt's logs go to stderr, whose tail the parent shows when a source fails.

What `ml build` asks of this module (so build.py is never edited here):

- `prepare_for_build`, before the pipeline step: a source with no data yet gets
  its offline sample (DuckDB), or the build stops; then pipeline/models/ingestion/
  _sources.yml is written from the tables the raw store really holds.
- `check_pipeline`, after the pipeline step: a view that reads raw data is
  refused, because dashboards read the warehouse without data/raw.duckdb.
- `build_info`: what build.json and bundle.json record about each source.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable, Iterator, Sequence

import yaml

from .files import ProjectError, UsageError, suggestion

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target

# A source's name is its file's name: a DuckDB schema, a Snowflake schema's suffix,
# dlt's pipeline and dataset name. 2.2's rule, narrowed to the names dlt keeps as
# they are: its snake_case naming turns `a__b` into `a_b` and `a_` into `ax`, and ml
# would then look for data under the other name (and two files could share one).
# Reserved: DuckDB's and ml's own schemas, and `snapshots`, where `ml snapshot`
# keeps its tables (D29).
SOURCE_NAME = re.compile(r"^[a-z](?:_?[a-z0-9])*\Z")
MAX_SOURCE_NAME = 40
RESERVED = ("main", "predictions", "raw", "ml", "information_schema", "snapshots")
NAME_RULE = (
    "Source names are the file's name: lowercase letters and digits, words joined by single _, "
    f"starting with a letter, at most {MAX_SOURCE_NAME} characters, and not "
    f"{', '.join(RESERVED)}, pg_… or …_staging."
)
GENERATED = Path("models") / "ingestion"  # inside the pipeline folder; ml build owns it
SOURCES_FILE = "_sources.yml"
NOTE = "Written by ml build from the ingested data. Edit ingestion/, not this file.\n"
HEADER = "# " + NOTE
TAIL_LINES = 15  # of the child's output, shown when a source fails
NOTHING_CHANGED = "Nothing was changed."
# A Snowflake raw schema dlt keeps as it is (its snake_case naming, upper-cased there).
RAW_SCHEMA = re.compile(r"^[A-Z](?:_?[A-Z0-9])*\Z")
NO_FOLDER = "No ingestion/ folder. Add one with a dlt source, like ingestion/my_api.py. See docs/ingestion.md."
# Part 11's flags of `ml ingest` (D22): the ingestion track after this one builds them.
LATER_FLAGS = (("start", "--start"), ("end", "--end"), ("lookback", "--lookback"), ("dev", "--dev"), ("keep", "--keep"))


@dataclass(frozen=True)
class SourceFile:
    """A source in ingestion/, found without importing it."""

    name: str  # the file's name: exchange_rates
    path: Path  # ingestion/exchange_rates.py
    samples: Path  # ingestion/samples/exchange_rates/, which may not exist
    sample_tables: dict[str, Path] = field(default_factory=dict)  # table -> CSV file

    @property
    def has_sample(self) -> bool:
        return bool(self.sample_tables)


@dataclass(frozen=True)
class SourceResult:
    source: str
    ok: bool
    tables: dict[str, dict]  # {"rates": {"new": 90, "total": 2580}}
    replaced_sample: bool
    seconds: float
    error: str | None  # one line; for a source that raised, the tail of its output follows


# ---- sources: found by file name, never imported here -----------------------------


def check_name(name: str) -> str | None:
    """Why `name` can't be a source's name, or None."""
    if not SOURCE_NAME.match(name) or len(name) > MAX_SOURCE_NAME:
        return NAME_RULE
    if name in RESERVED or name.startswith("pg_") or name.endswith("_staging"):
        return NAME_RULE
    return None


def find_sources(project: Project) -> list[SourceFile]:
    """Every source in ingestion/, in name order, with its sample files. Files
    starting with _ hold shared code and are skipped. Nothing is imported."""
    folder = project.ingestion
    if not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.glob("*.py")):
        if path.name.startswith(("_", ".")) or not path.is_file():  # shared code; hidden files (._x.py)
            continue
        name = path.stem
        problem = check_name(name)
        if problem:
            raise ProjectError(f"{_relative(project, path)} can't be a source. {problem}")
        samples = folder / "samples" / name
        found.append(SourceFile(name, path, samples, _sample_tables(project, samples)))
    return found


def _sample_tables(project: Project, folder: Path) -> dict[str, Path]:
    from .rawstore import TABLE_NAME

    if not folder.is_dir():
        return {}
    tables = {}
    for csv in sorted(folder.glob("*.csv")):
        if csv.name.startswith("."):  # hidden files, like macOS's ._rates.csv
            continue
        if not TABLE_NAME.match(csv.stem):
            raise ProjectError(
                f"{_relative(project, csv)} can't be a sample table. Name each sample after its table as dlt "
                "names it: lowercase letters and digits, words joined by single _, like rates.csv."
            )
        tables[csv.stem] = csv
    return tables


def _relative(project: Project, path: Path) -> str:
    try:
        return path.relative_to(project.root).as_posix()
    except ValueError:
        return path.as_posix()


def _pick(project: Project, found: list[SourceFile], names: Sequence[str] | None) -> list[SourceFile]:
    if not project.ingestion.is_dir():
        raise ProjectError(NO_FOLDER)
    if not found:
        raise ProjectError(
            f"No sources in {_relative(project, project.ingestion)}/. Add a dlt source, like "
            "ingestion/my_api.py. See docs/ingestion.md."
        )
    if not names:
        return found
    by_name = {s.name: s for s in found}
    chosen = []
    for name in dict.fromkeys(names):  # each once, in the order given
        if name not in by_name:
            raise ProjectError(f"No source named {name} in ingestion/.{suggestion(name, list(by_name))}")
        chosen.append(by_name[name])
    return chosen


# ---- ml ingest --------------------------------------------------------------------


def run(args: argparse.Namespace) -> None:
    """`ml ingest [SOURCE ...] [--full-refresh] [--target NAME]`."""
    from .lock import project_lock
    from .project import find_project

    for attribute, flag in LATER_FLAGS:
        if getattr(args, attribute, None):
            raise UsageError(f"ml ingest {flag} isn't built yet in this branch.")
    project = find_project()
    target = project.target(args.target)
    _pick(project, find_sources(project), args.sources)  # a missing folder or source says so before the heading
    try:
        with _stopped_by_signals(), project_lock(project, "ml ingest"):
            print(f"\n  Ingesting into {_where(project, target)} ({target.label})\n")
            results = ingest(project, target, args.sources or None, args.full_refresh)
    except KeyboardInterrupt:
        said = (
            "On Snowflake, sources that finished before the stop keep their new rows."
            if target.type == "snowflake" else NOTHING_CHANGED
        )
        sys.stdout.flush()
        print(f"\n  Stopped. {said}\n", file=sys.stderr)
        raise
    if not all(r.ok for r in results):
        sys.stdout.flush()  # the ✗ line before the message, when both go to one log
        raise ProjectError(_nothing_changed(project, target, results))
    print("\n  Ready. Run ml build to use the new data.\n")


@contextmanager
def _stopped_by_signals() -> Iterator[None]:
    """SIGTERM and SIGHUP (a job's timeout, a closed terminal) stop `ml ingest` the
    way Ctrl+C does: the child is stopped and the copy thrown away. Only the main
    thread can set handlers; elsewhere this does nothing."""

    def stop(signum, frame):
        raise KeyboardInterrupt

    saved = {}
    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP"):
            number = getattr(signal, name, None)
            if number is not None:
                saved[number] = signal.signal(number, stop)
    try:
        yield
    finally:
        for number, handler in saved.items():
            signal.signal(number, handler)


def _where(project: Project, target: Target) -> str:
    if target.type == "duckdb":
        return _relative(project, target.raw_path)
    database, schema = target.raw_location("x")
    return f"{database}, one schema per source ({schema[:-1]}<SOURCE>)"


def check_raw_schemas(target: Target, names: Iterable[str]) -> None:
    """Snowflake: dlt names a source's schema with its snake_case naming, so a raw
    schema it would rename (a $, a doubled or trailing _) would hold the data under
    a name ml never looks for. 2.1 allows such target schemas; ingestion doesn't."""
    for name in names:
        _, schema = target.raw_location(name)
        if not RAW_SCHEMA.match(schema):
            raise ProjectError(
                f"Target {target.name} would keep {name}'s raw data in {schema}, a name dlt changes. "
                "To ingest, give the target a schema of letters and digits joined by single _ "
                "(SNOWFLAKE_SCHEMA, or schema: in ml.yml)."
            )


def ingest(
    project: Project,
    target: Target,
    sources: list[str] | None = None,
    full_refresh: bool = False,
    say: Callable[[str], None] = print,
) -> list[SourceResult]:
    """Runs the sources (all, in name order, by default) and returns a result for
    each that ran: it stops at the first failure. DuckDB: the raw store changes
    only if every source passed. Problems found before anything runs (the
    folder, a name, the source-file contract, a missing secret) raise ProjectError."""
    from . import rawstore
    from .lock import project_lock

    chosen = _pick(project, find_sources(project), sources)
    if target.type == "snowflake":
        from .targets import builder_settings

        rawstore.require_snowflake_extra()
        builder_settings(target)  # every missing SNOWFLAKE_* variable is named before anything runs
        check_raw_schemas(target, [s.name for s in chosen])
    with project_lock(project, "ml ingest"):
        _wipe_working_folders(project, [s.name for s in chosen])
        try:
            with rawstore.transaction(project, target) as copy:
                held = rawstore.drop_samples(copy, [s.name for s in chosen]) if copy is not None else []
                results = _run_child(project, target, chosen, copy, full_refresh, set(held), say)
                if not all(r.ok for r in results):
                    raise _Failed(results)
        except _Failed as failed:
            return failed.results
    return results


class _Failed(Exception):
    """A source failed: leaves the transaction so the copy is thrown away."""

    def __init__(self, results: list[SourceResult]):
        super().__init__("a source failed")
        self.results = results


def _wipe_working_folders(project: Project, names: Iterable[str]) -> None:
    """2.2's safeguard 3: dlt's local state must never outrank the raw store's."""
    for name in names:
        shutil.rmtree(project.data / "dlt" / "pipelines" / name, ignore_errors=True)


def _nothing_changed(project: Project, target: Target, results: list[SourceResult]) -> str:
    if target.type != "duckdb":
        loaded = [r.source for r in results if r.ok and r.source != PROCESS]
        if not loaded:
            return NOTHING_CHANGED
        return (f"Snowflake loads in place, so {', '.join(loaded)} kept {'its' if len(loaded) == 1 else 'their'} "
                "new rows. Fix the failing source and run ml ingest again.")
    from . import rawstore

    names = [s.name for s in find_sources(project)]
    held = {name: data for name, data in rawstore.inventory(target.raw_path, names).items() if data.has_data}
    times = [data.loaded_at for data in held.values() if data.loaded_at]
    where = _relative(project, target.raw_path)
    if not times:
        return f"Nothing was changed: {where} has no ingested data yet."
    when = _when(project, max(times))
    if all(data.sample for data in held.values()):
        samples = "samples" if len(held) > 1 else "sample"
        return f"Nothing was changed: {where} still has only the offline {samples} (loaded {when})."
    return f"Nothing was changed: {where} still has the data from {when}."


def _when(project: Project, moment: datetime) -> str:
    """17 Dec, 16:31 in the project's zone (with the year when it isn't this year)."""
    from zoneinfo import ZoneInfo

    try:
        local = moment.astimezone(ZoneInfo(project.zone()))
    except Exception:  # an unknown zone already failed elsewhere; show UTC rather than fail here
        local = moment
    year = "" if local.year == datetime.now(local.tzinfo).year else f" {local.year}"
    return f"{local.day} {local:%b}{year}, {local:%H:%M}"


# ---- the child process: the parent's side ------------------------------------------


def child_env(project: Project, base: dict[str, str] | None = None) -> dict[str, str]:
    """The child's environment (2.2's safeguards 4 and 5): telemetry off, dlt's
    working files under data/dlt, the project's .dlt/ folder for settings and
    secrets, and UTF-8 text. Everything else, SOURCES__* included, passes through."""
    env = dict(os.environ if base is None else base)
    env.update({
        "RUNTIME__DLTHUB_TELEMETRY": "false",
        "DLT_DATA_DIR": (project.data / "dlt").as_posix(),
        "DLT_PROJECT_DIR": project.root.as_posix(),
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    })
    env.setdefault("RUNTIME__LOG_LEVEL", "WARNING")
    return env


def child_command(project: Project, target: Target, *arguments: str) -> list[str]:
    """`python -P -m metric_layer.ingest --child ...`: -P keeps the project's own
    files (a secrets.py, a dlt.py at its root) from shadowing the modules ml imports."""
    return [sys.executable, "-P", "-m", "metric_layer.ingest", "--child",
            "--project", project.root.as_posix(), "--target", target.name, *arguments]


def _run_child(
    project: Project,
    target: Target,
    chosen: list[SourceFile],
    copy: Path | None,
    full_refresh: bool,
    held: set[str],
    say: Callable[[str], None],
) -> list[SourceResult]:
    arguments = ["--lifeline"]
    if copy is not None:
        arguments += ["--into", copy.as_posix()]
    if full_refresh:
        arguments.append("--full-refresh")
    arguments += [s.name for s in chosen]

    width = max(len(s.name) for s in chosen) + 3
    waiting = [s.name for s in chosen]
    results: list[SourceResult] = []
    tails = _Tails()
    # The child's stdin is its lifeline: this process never writes to it, and the
    # child ends at once when it closes, however this process ends (killed, a
    # closed terminal), so a child never outlives the lock it ran under.
    process = subprocess.Popen(
        child_command(project, target, *arguments), cwd=str(project.root), env=child_env(project),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", **_new_process_group(),
    )
    reader = threading.Thread(target=tails.collect, args=(process.stderr,), daemon=True)
    reader.start()
    code = None
    try:
        for line in process.stdout:
            report = _parse(line)
            if report is None:
                continue
            if report.get("before"):  # the contract or a missing secret, found before anything ran
                _finish(process)
                raise ProjectError(f"{_redact(str(report.get('error')))}\n{NOTHING_CHANGED}")
            tail = []
            if not report.get("ok"):
                reader.join(timeout=5)  # the child ends after a failure: wait for the end of its log
                tail = tails.last(report["source"])
            result = _result(report, held, tail)
            results.append(result)
            if result.source in waiting:
                waiting.remove(result.source)
            _say_result(result, width, say)
            if not result.ok or not waiting:
                break
        code = _finish(process)
    except BaseException:
        _stop(process)
        raise
    finally:
        reader.join(timeout=5)
        for stream in (process.stdin, process.stdout, process.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
    if all(r.ok for r in results) and waiting:
        # The child ended before it reported a source: it was killed, crashed, or a
        # source called sys.exit(). Never a pass, whatever its exit code.
        error = f"the ingest process stopped before {waiting[0]} finished (exit code {code})" + _lines(tails.last(None))
        results.append(SourceResult(waiting[0], False, {}, False, 0.0, error))
        _say_result(results[-1], width, say)
    elif all(r.ok for r in results) and code:
        error = f"the ingest process failed after its last source (exit code {code})" + _lines(tails.last(None))
        results.append(SourceResult(PROCESS, False, {}, False, 0.0, error))
        _say_result(results[-1], width, say)
    return results


def _lines(lines: list[str]) -> str:
    return "".join(f"\n{line}" for line in lines)


def _finish(process: subprocess.Popen, grace: float = 30) -> int | None:
    """Closes the lifeline and waits for the child; one that hangs (a thread a source
    left running) is stopped."""
    try:
        process.stdin.close()
    except (OSError, ValueError):
        pass
    try:
        return process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        _stop(process)
        return process.returncode


MARK = "[ml ingest] source "  # the child writes it to stderr before each source runs
PROCESS = "*"  # a result about the ingest process itself, after every source reported


class _Tails:
    """The child's stderr, kept per source (the lines after each MARK line), with
    the secrets URLs can carry taken out."""

    def __init__(self) -> None:
        self.lines: dict[str | None, deque] = {None: deque(maxlen=TAIL_LINES)}
        self.current: str | None = None

    def collect(self, stream) -> None:
        for line in stream:
            line = line.rstrip("\n")
            if line.startswith(MARK):
                self.current = line[len(MARK):].strip()
                self.lines[self.current] = deque(maxlen=TAIL_LINES)
                continue
            if line.strip():
                line = _redact(line)
                self.lines[self.current].append(line)
                if self.current is not None:
                    self.lines[None].append(line)

    def last(self, source: str | None) -> list[str]:
        return list(self.lines.get(source) or self.lines[None])


def _new_process_group() -> dict:
    """The child gets its own process group, so stopping it stops what it started."""
    return {"start_new_session": True} if os.name == "posix" else {}


def _stop(process: subprocess.Popen, grace: float = 10) -> None:
    """Stops the child and everything it started: politely, then for good. A second
    Ctrl+C meanwhile can't cut this short and leave the child running."""
    if process.poll() is not None:
        return
    previous = None
    if threading.current_thread() is threading.main_thread():
        previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        try:
            process.stdin.close()  # the lifeline
        except (OSError, ValueError):
            pass
        _signal_group(process, signal.SIGTERM)
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
    finally:
        if process.poll() is None:
            _signal_group(process, getattr(signal, "SIGKILL", signal.SIGTERM))
            process.wait()
        if previous is not None:
            signal.signal(signal.SIGINT, previous)


def _signal_group(process: subprocess.Popen, number: int) -> None:
    try:
        if os.name == "posix":
            os.killpg(process.pid, number)
        else:
            process.terminate()
    except (ProcessLookupError, PermissionError):
        pass


def _parse(line: str) -> dict | None:
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        report = json.loads(line)
    except ValueError:
        return None
    return report if isinstance(report, dict) and isinstance(report.get("source"), str) else None


def _result(report: dict, held: set[str], tail: list[str]) -> SourceResult:
    source = report["source"]
    error = _redact(str(report.get("error") or "failed"))
    if not report.get("ok") and report.get("kind") == "source":
        error += _lines(tail)
    tables = report.get("tables") if isinstance(report.get("tables"), dict) else {}
    return SourceResult(
        source=source,
        ok=bool(report.get("ok")),
        tables=tables,
        replaced_sample=bool(report.get("ok")) and source in held,
        seconds=float(report.get("seconds") or 0),
        error=None if report.get("ok") else error,
    )


def _say_result(result: SourceResult, width: int, say: Callable[[str], None]) -> None:
    if not result.ok:
        first, *rest = (result.error or "failed").splitlines() or ["failed"]
        name = "" if result.source == PROCESS else f"{result.source:<{width}}"
        say(f"  ✗ {name}{first}")
        for line in rest:
            say(f"      {line}")
        return
    parts = []
    for table, counts in result.tables.items():
        new, total = int(counts.get("new", 0)), int(counts.get("total", 0))
        if result.replaced_sample:
            parts.append(f"{table}: {_rows(total)}, replacing the offline sample")
        else:
            parts.append(f"{table}: {new:,} new row{'' if new == 1 else 's'}, {total:,} in all")
    say(f"  ✓ {result.source:<{width}}{'; '.join(parts) or 'no tables'} · {result.seconds:.1f} s")


def _rows(count: int) -> str:
    return f"{count:,} row{'' if count == 1 else 's'}"


# Where secrets travel in a URL: its query string (?api_key=…) and its user:password@.
URL = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^\s/@?#]+@)?([^\s?#]*)(\?[^\s#]*)?")


def _redact(text: str) -> str:
    """Text with every URL's query string and user:password@ part replaced by …, so
    an API key in a request never reaches the terminal or a cloud log."""

    def keep(match: re.Match) -> str:
        scheme, userinfo, rest, query = match.groups()
        return scheme + ("…@" if userinfo else "") + rest + ("?…" if query else "")

    return URL.sub(keep, text)


# ---- the child process: its own side ----------------------------------------------


class _Refused(Exception):
    """A source that can't run, said in one line. `kind` tells the parent how to show
    it; `before` means nothing ran yet, so the parent says so and stops."""

    def __init__(self, kind: str, message: str, before: bool = False):
        super().__init__(message)
        self.kind = kind
        self.before = before


def _child(argv: list[str]) -> None:
    """The child's whole life. It ends with os._exit: a thread a source left running
    must not keep it (and the parent, and the lock) waiting."""
    parser = argparse.ArgumentParser(prog="python -m metric_layer.ingest")
    parser.add_argument("--child", action="store_true", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--into", help="the DuckDB file to load (DuckDB targets)")
    parser.add_argument("--full-refresh", action="store_true")
    parser.add_argument("--list", action="store_true", help="print what the raw schemas hold (Snowflake)")
    parser.add_argument("--lifeline", action="store_true", help="end when stdin closes (the parent is gone)")
    parser.add_argument("sources", nargs="+")
    args = parser.parse_args(argv)

    out = _claim_stdout()  # stdout carries only our JSON lines; prints from sources go to stderr
    if args.lifeline:
        _watch_lifeline()
    code = 1
    try:
        code = _child_main(args, out)
    except BaseException:  # noqa: BLE001 - reported in the log; the parent sees no report and says so
        traceback.print_exc()
    finally:
        for stream in (out, sys.stderr):
            try:
                stream.flush()
            except (OSError, ValueError):
                pass
        os._exit(code)


def _watch_lifeline() -> None:
    def watch() -> None:
        try:
            while sys.stdin.buffer.read(4096):
                pass
        except (OSError, ValueError):
            pass
        os._exit(3)

    threading.Thread(target=watch, name="ml-ingest-lifeline", daemon=True).start()


def _child_main(args: argparse.Namespace, out) -> int:
    def emit(report: dict) -> None:
        out.write(json.dumps(report) + "\n")
        out.flush()

    _quiet_dlt()
    from .project import load_project

    project = load_project(Path(args.project))
    target = project.target(args.target)
    files = {s.name: s for s in find_sources(project)}
    if args.list:
        emit({"source": "*", "inventory": _list_snowflake(project, target, args.sources)})
        return 0
    _shared_code(project)

    made = {}
    for name in args.sources:  # every source is made before any runs
        if name not in files:
            emit({"source": name, "ok": False, "before": True, "kind": "name",
                  "error": f"No source named {name} in ingestion/."})
            return 1
        try:
            made[name] = _make_source(project, files[name])
        except _Refused as refused:
            emit({"source": name, "ok": False, "before": refused.before, "kind": refused.kind,
                  "error": str(refused), "seconds": 0})
            return 1
    for name, source in made.items():
        print(f"{MARK}{name}", file=sys.stderr, flush=True)
        report = _run_source(project, target, name, source, args.into, args.full_refresh)
        emit(report)
        if not report["ok"]:
            return 1
    return 0


def _claim_stdout():
    """A private copy of stdout for the JSON lines; file descriptor 1 then points
    at stderr, so print() in a source, and anything a library writes, goes to the log."""
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    sys.stdout.flush()
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return out


def _quiet_dlt() -> None:
    """2.2's safeguard 4: no telemetry and no ~/.dlt/.anonymous_id. The variable
    stops the sends; replacing the tracker stops the id file, which dlt writes
    before it checks the setting. A dlt refactor must not break ml, hence the try."""
    os.environ["RUNTIME__DLTHUB_TELEMETRY"] = "false"
    try:
        track = importlib.import_module("dlt.pipeline.track")  # never dlt.pipeline.track as an attribute
        track.dlthub_telemetry_track = lambda *args, **kwargs: None
    except Exception:  # noqa: BLE001
        pass


def _shared_code(project: Project) -> None:
    """What a source may import from ingestion/: `from _helpers import x`, or
    `from ._helpers import x` (sources are modules of the package ml_ingestion,
    which is that folder). The folder goes last on sys.path, so a source named like
    a library it uses (stripe.py importing stripe) still gets the library."""
    import types

    folder = str(project.ingestion)
    package = types.ModuleType(PACKAGE)
    package.__path__ = [folder]
    sys.modules.setdefault(PACKAGE, package)
    if folder not in sys.path:
        sys.path.append(folder)


PACKAGE = "ml_ingestion"


def _make_source(project: Project, file: SourceFile):
    """Imports the file (registered in sys.modules first: dlt's decorators need it)
    and returns its one source, called with its defaults and settings."""
    from dlt.common.configuration.exceptions import ConfigFieldMissingException
    from dlt.extract import DltResource, DltSource, SourceFactory

    where = _relative(project, file.path)
    module_name = f"{PACKAGE}.{file.name}"
    spec = importlib.util.spec_from_file_location(module_name, file.path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException as error:  # noqa: BLE001 - SystemExit too: a source that exits never passes
        raise _failure(project, file.name, error) from None

    def here(value) -> bool:
        return getattr(value, "__module__", None) == module_name

    values = list({id(v): v for v in vars(module).values()}.values())  # an object bound to two names counts once
    levels = [
        [v for v in values if isinstance(v, SourceFactory) and here(v)],
        [v for v in values if isinstance(v, DltSource)],
        [v for v in values if isinstance(v, DltResource) and here(v)],
    ]
    found = next((level for level in levels if level), [])
    if not found:
        raise _Refused("contract", f"{where} has no dlt source. Name helper files with a leading _ "
                                   "(like _helpers.py) so ml skips them.", before=True)
    if len(found) > 1:
        names = ", ".join(sorted(str(getattr(v, "name", "?")) for v in found))
        raise _Refused("contract", f"{where} defines {len(found)} dlt sources ({names}). Keep one per file: "
                                   "the file name is the source name.", before=True)
    chosen = found[0]
    if not isinstance(chosen, SourceFactory):
        return chosen
    try:
        return chosen()
    except ConfigFieldMissingException as error:
        raise _Refused("secret", _missing(file.name, error), before=True) from None
    except TypeError as error:
        if "required" in str(error) and "argument" in str(error):
            raise _Refused("contract", f"{where}: {error}. Give every argument of the source a default, "
                                       "or read it from settings.", before=True) from None
        raise _failure(project, file.name, error) from None
    except BaseException as error:  # noqa: BLE001
        raise _failure(project, file.name, error) from None


def _failure(project: Project, name: str, error: BaseException) -> _Refused:
    """A source that failed while it was made: said like a failed run (an HTTP error
    shows only its host), with its own traceback in the log."""
    kind, message = describe(project, name, error)
    if kind == "source":
        _print_innermost(error)
    return _Refused(kind, message, before=kind == "secret")


def _print_innermost(error: BaseException) -> None:
    """The source's own exception, ending at its line: dlt's wrappers would fill the tail."""
    sys.stderr.write(_redact("".join(traceback.format_exception(innermost(error), chain=False))))
    sys.stderr.flush()


def _missing(source: str, error) -> str:
    fields = list(getattr(error, "fields", None) or [])
    name = fields[0] if fields else "a setting"
    variable = f"SOURCES__{source.upper()}__{str(name).upper()}"
    place = ".dlt/secrets.toml" if _is_secret(error, name) else ".dlt/config.toml"
    return f"{source} needs {name}. Set {variable}, or add it to {place}."


def _is_secret(error, field: str) -> bool:
    """Whether the missing argument was declared = dlt.secrets.value (else dlt.config.value)."""
    try:
        from dlt.common.configuration.specs.base_configuration import is_secret_hint

        config = getattr(error, "config", None)
        hints = config.get_resolvable_fields() if config is not None else {}
        return bool(is_secret_hint(hints[field])) if field in hints else True
    except Exception:  # noqa: BLE001 - when dlt can't say, a key is the likely case
        return True


def _destination(project: Project, target: Target, name: str, into: str | None):
    """dlt's destination and dataset for a source (2.2's naming table)."""
    import dlt

    database, schema = target.raw_location(name)
    if target.type == "duckdb":
        if not into:
            raise _Refused("source", "the child needs --into for a DuckDB target")
        return dlt.destinations.duckdb(into), schema
    return dlt.destinations.snowflake(credentials=snowflake_credentials(target)), schema


def snowflake_credentials(target: Target, env: dict[str, str] | None = None) -> dict:
    """dlt's Snowflake credentials from the builder identity (SNOWFLAKE_*), which
    owns the raw schemas. Never written to a file or a command line."""
    from .targets import builder_settings

    env = os.environ if env is None else env
    settings = builder_settings(target, env)
    credentials = {
        "host": settings.account,
        "username": settings.user,
        "database": settings.database,
        "warehouse": settings.warehouse,
        "role": settings.role,
    }
    if settings.authenticator == "key_pair":
        credentials["private_key"] = settings.private_key
        if settings.private_key_passphrase:
            credentials["private_key_passphrase"] = settings.private_key_passphrase
    elif settings.authenticator in ("pat", "password"):
        credentials["password"] = settings.token if settings.authenticator == "pat" else settings.password
    elif settings.authenticator == "oauth":
        credentials["authenticator"] = "oauth"
        credentials["token"] = settings.token
    else:  # workload_identity: the provider (OIDC, AWS, AZURE, GCP) and, for OIDC, a token
        credentials["authenticator"] = settings.authenticator
        if env.get("SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER"):
            credentials["workload_identity_provider"] = env["SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER"]
        if settings.token:
            credentials["token"] = settings.token
    return credentials


def _counts(pipeline) -> dict[str, int]:
    """Rows in each data table of the pipeline's schema, at its destination."""
    try:
        tables = pipeline.default_schema.data_table_names() if pipeline.default_schema_name else []
    except Exception:  # noqa: BLE001 - no schema yet: nothing loaded
        return {}
    found: dict[str, int] = {}
    if not tables:
        return found
    with pipeline.sql_client() as client:
        for table in tables:
            try:
                rows = client.execute_sql(f"select count(*) from {client.make_qualified_table_name(table)}")
            except Exception:  # noqa: BLE001 - a table dlt knows but never created
                continue
            found[table] = int(rows[0][0]) if rows else 0
    return found


def _run_source(project: Project, target: Target, name: str, source, into: str | None, full_refresh: bool) -> dict:
    import dlt

    started = time.monotonic()
    try:
        destination, dataset = _destination(project, target, name, into)
        pipeline = dlt.pipeline(
            pipeline_name=name,
            destination=destination,
            dataset_name=dataset,
            pipelines_dir=(project.data / "dlt" / "pipelines").as_posix(),
        )
        before = {}
        if not full_refresh:
            pipeline.sync_destination()  # the state and schema the raw store holds: what "new" is measured against
            before = _counts(pipeline)
        pipeline.run(source, refresh="drop_sources" if full_refresh else None)
        after = _counts(pipeline)
        # New rows are those the table didn't have: a merge that rewrites rows adds none.
        tables = {table: {"new": max(total - before.get(table, 0), 0), "total": total}
                  for table, total in after.items()}
    except _Refused as refused:
        return {"source": name, "ok": False, "kind": refused.kind, "error": str(refused),
                "seconds": round(time.monotonic() - started, 1)}
    except BaseException as error:  # noqa: BLE001 - SystemExit too: every failure is reported, with the log's tail
        kind, message = describe(project, name, error)
        if kind == "source":
            _print_innermost(error)
        return {"source": name, "ok": False, "kind": kind, "error": message,
                "seconds": round(time.monotonic() - started, 1)}
    return {"source": name, "ok": True, "tables": tables, "seconds": round(time.monotonic() - started, 1)}


def _chain(error: BaseException) -> list[BaseException]:
    found, seen = [], set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        found.append(error)
        error = error.__cause__ or error.__context__
    return found


def innermost(error: BaseException) -> BaseException:
    """The exception the source itself raised: the last one dlt wrapped."""
    chain = _chain(error)
    return next((item for item in reversed(chain) if not type(item).__module__.startswith("dlt.")), chain[-1])


def describe(project: Project, name: str, error: BaseException) -> tuple[str, str]:
    """(kind, one line) for a failed run: what the API answered, a host that
    couldn't be reached, a missing secret, or the exception the source raised.
    URLs keep only their host and path (_redact)."""
    from urllib.parse import urlsplit

    chain = _chain(error)
    for item in chain:
        if type(item).__name__ == "ConfigFieldMissingException":
            return "secret", _missing(name, item)
    for item in chain:
        response = getattr(item, "response", None)
        status = getattr(response, "status_code", None)
        if isinstance(status, int) and status >= 400:
            reason = str(getattr(response, "reason", "") or "").strip()
            host = urlsplit(str(getattr(response, "url", "") or "")).hostname or "the API"
            return "http", f"the API answered {status}{' ' + reason if reason else ''} ({host})"
    for item in chain:
        kind = type(item).__name__
        if kind in ("ConnectionError", "ConnectTimeout", "ReadTimeout", "Timeout", "SSLError"):
            request = getattr(item, "request", None)
            host = urlsplit(str(getattr(request, "url", "") or "")).hostname
            return "http", f"couldn't reach {host or 'the API'} ({kind})"
    inner = innermost(error)
    text = _redact(str(inner).strip().splitlines()[0]) if str(inner).strip() else ""
    where = f"ingestion/{name}.py"
    return "source", f"{where} failed: {type(inner).__name__}: {text}" if text else f"{where} failed: {type(inner).__name__}"


def _list_snowflake(project: Project, target: Target, names: list[str]) -> dict:
    """What each source's raw schema holds on Snowflake, through dlt's client (the
    builder identity): {source: {"tables": {table: rows}, "loaded_at": epoch}}."""
    import dlt

    found = {}
    for name in names:
        database, schema = target.raw_location(name)
        pipeline = dlt.pipeline(
            pipeline_name=name,
            destination=dlt.destinations.snowflake(credentials=snowflake_credentials(target)),
            dataset_name=schema,
            pipelines_dir=(project.data / "dlt" / "pipelines").as_posix(),
        )
        with pipeline.sql_client() as client:
            rows = client.execute_sql(
                "select table_name, row_count from information_schema.tables "
                "where table_schema = %s and table_type = 'BASE TABLE'", schema.upper())
            tables = {str(t).lower(): int(n or 0) for t, n in rows or [] if not str(t).lower().startswith("_dlt_")}
            loaded = None
            if tables:
                try:
                    done = client.execute_sql(
                        f"select max(inserted_at) from {client.make_qualified_table_name('_dlt_loads')} where status = 0")
                    loaded = done[0][0].timestamp() if done and done[0][0] else None
                except Exception:  # noqa: BLE001
                    loaded = None
        found[name] = {"tables": tables, "loaded_at": loaded}
    return found


# ---- what ml build calls ------------------------------------------------------------

_inventories: dict[tuple[str, str], dict] = {}  # (project, target) -> the last inventory, for build_info


def inventory(project: Project, target: Target, sources: list[SourceFile] | None = None):
    """{source: rawstore.SourceData} for every source in ingestion/."""
    from . import rawstore

    names = [s.name for s in (find_sources(project) if sources is None else sources)]
    if target.type == "duckdb":
        found = rawstore.inventory(target.raw_path, names)
    elif not names:
        found = {}
    else:
        rawstore.require_snowflake_extra()
        check_raw_schemas(target, names)
        listed = _child_list(project, target, names)
        found = {
            name: rawstore.SourceData(
                dict(listed.get(name, {}).get("tables") or {}), False,
                datetime.fromtimestamp(listed[name]["loaded_at"], timezone.utc)
                if listed.get(name, {}).get("loaded_at") else None)
            for name in names
        }
    _inventories[(project.root.as_posix(), target.name)] = found
    return found


def _child_list(project: Project, target: Target, names: list[str]) -> dict:
    done = subprocess.run(child_command(project, target, "--list", *names), cwd=str(project.root),
                          env=child_env(project), stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    for line in done.stdout.splitlines():
        report = _parse(line)
        if report and isinstance(report.get("inventory"), dict):
            return report["inventory"]
    lines = [_redact(line) for line in done.stderr.splitlines() if line.strip()][-TAIL_LINES:]
    raise ProjectError("The raw schemas on Snowflake couldn't be listed:\n" + "\n".join(lines))


def prepare_for_build(project: Project, target: Target, say: Callable[[str], None]) -> list[str]:
    """Before the pipeline step: every source in ingestion/ must have data. One
    without any gets its offline sample (DuckDB), loaded into a copy of the raw
    store that is swapped in; otherwise the build stops. Then the dbt sources
    are written from what the raw store holds. Returns the sources loaded from
    samples by this call."""
    from . import rawstore

    sources = find_sources(project)
    if not sources:
        write_sources(project, target, {})
        return []
    check_profile(project, target)
    held = inventory(project, target, sources)
    empty = [s for s in sources if not held[s.name].has_data]
    for source in empty:
        if not _mentions_dlt(source):  # most likely shared code named without its leading _
            raise ProjectError(f"{_relative(project, source.path)} has no dlt source. Name helper files with a "
                               "leading _ (like _helpers.py) so ml skips them.")
        if target.type != "duckdb" or not source.has_sample:
            raise ProjectError(
                f"{source.name} has no data yet. Run ml ingest {source.name} first (it needs the network)."
            )
    loaded = []
    if empty:
        with rawstore.transaction(project, target) as copy:
            rawstore.load_samples(copy, {s.name: s.sample_tables for s in empty})
        for source in empty:
            say(f"  · {source.name} has no data yet, so this build uses its offline sample.")
            say(f"    {_sample_hint(source)}")
            loaded.append(source.name)
        held = inventory(project, target, sources)
    write_sources(project, target, held)
    return loaded


ATTACH_SNIPPET = """\
      attach:
        - path: "{{ env_var('ML_RAW_PATH', '../data/raw.duckdb') }}"
          alias: raw
          read_only: true"""


def check_profile(project: Project, target: Target) -> None:
    """A project with sources that builds with its own pipeline/profiles.yml (DuckDB)
    must attach the raw store as `raw`, or no model can read it. Profiles ml writes
    always do. A profile ml can't read is left for dbt to report."""
    from .dbt import profile_name

    if target.type != "duckdb" or project.profiles != "pipeline":
        return
    path = project.pipeline / "profiles.yml"
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        profile = document[profile_name(project)]
        name = profile.get("target") or "default"
        output = profile["outputs"][name]
    except (OSError, ValueError, yaml.YAMLError, KeyError, TypeError, AttributeError):
        return
    attached = output.get("attach") if isinstance(output, dict) else None
    if isinstance(attached, list) and any(isinstance(a, dict) and a.get("alias") == "raw" for a in attached):
        return
    raise ProjectError(
        f"{_relative(project, path)} doesn't attach the ingested data, so models can't read ingestion/'s sources. "
        f"Add this under outputs: {name}:\n{ATTACH_SNIPPET}"
    )


def _mentions_dlt(source: SourceFile) -> bool:
    """Whether the file even names dlt. ml build never imports a source (that's ml
    ingest's job), so this cheap look is how it tells a helper file from a source."""
    try:
        text = source.path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True  # unreadable: let the no-data message stand
    return re.search(r"\bdlt\b", text) is not None


def _sample_hint(source: SourceFile) -> str:
    if source.name == "exchange_rates":
        return "Run ml ingest for the European Central Bank's latest rates."
    return f"Run ml ingest {source.name} for its live data."


def write_sources(project: Project, target: Target, held: dict) -> Path | None:
    """Writes pipeline/models/ingestion/_sources.yml from what the raw store holds,
    or removes the folder when no source has data. ml build owns the folder: a file
    without ml's header is refused, never deleted. Hidden files (Finder's .DS_Store)
    go with the folder."""
    folder = project.pipeline / GENERATED
    if folder.exists():
        for path in sorted(folder.rglob("*")):
            hidden = any(part.startswith(".") for part in path.relative_to(folder).parts)
            if path.is_file() and not hidden and not _written_by_ml(path):
                raise ProjectError(
                    f"{_relative(project, path)} wasn't written by ml build. ml build owns "
                    f"{_relative(project, folder)}/: move your file elsewhere."
                )
        shutil.rmtree(folder)
    entries = [_source_entry(target, name, data) for name, data in sorted(held.items()) if data.has_data]
    if not entries:
        return None
    folder.mkdir(parents=True)
    path = folder / SOURCES_FILE
    text = HEADER + yaml.safe_dump({"version": 2, "sources": entries}, sort_keys=False, width=120)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return path


def _written_by_ml(path: Path) -> bool:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read(len(HEADER)) == HEADER
    except OSError:
        return False


def _source_entry(target: Target, name: str, data) -> dict:
    if target.type == "duckdb":
        database, schema = target.raw_location(name)
    else:  # dbt renders these for the target it runs, so one file fits every Snowflake target
        database, schema = "{{ target.database }}", "{{ target.schema }}_raw_" + name
    return {
        "name": name,
        "database": database,
        "schema": schema,
        "meta": {"ml_ingestion": True, "sample": bool(data.sample)},
        "tables": [{"name": table} for table in sorted(data.tables)],
    }


def check_pipeline(project: Project, target: Target, dbt_manifest: dict) -> None:
    """After the pipeline step: refuses a view that reads raw data (an ingested
    source, a snapshot, anything in the `raw` catalog), directly or through other
    views and ephemeral models. The engine and the cloud read the warehouse without
    data/raw.duckdb, so such a view would fail when a dashboard reads it."""
    nodes = dbt_manifest.get("nodes") or {}
    sources = dbt_manifest.get("sources") or {}
    raw_catalog = "raw"

    def raw_reason(key: str) -> str | None:
        """Why this upstream relation is raw data, or None."""
        node = sources.get(key)
        if node is not None:
            meta = node.get("meta") or {}
            if meta.get("ml_ingestion") or str(node.get("database") or "").lower() == raw_catalog:
                return f"the ingested source {node.get('source_name') or key.split('.')[-2]}"
            return None
        node = nodes.get(key) or {}
        if str(node.get("database") or "").lower() == raw_catalog and node.get("resource_type") in (
            "snapshot", "model", "seed"
        ):
            kind = "snapshot" if node.get("resource_type") == "snapshot" else "table"
            return f"the raw {kind} {node.get('name') or key.split('.')[-1]}"
        return None

    def materialized(node: dict) -> str:
        return str((node.get("config") or {}).get("materialized") or "").lower()

    def reads_raw(key: str, seen: set) -> tuple[str, list[str]] | None:
        """(what it reads, the views on the way) for a view or an ephemeral model."""
        for parent in ((nodes.get(key) or {}).get("depends_on") or {}).get("nodes") or []:
            if parent in seen:
                continue
            seen.add(parent)
            reason = raw_reason(parent)
            if reason:
                return reason, []
            node = nodes.get(parent) or {}
            if node.get("resource_type") == "model" and materialized(node) in ("view", "ephemeral"):
                found = reads_raw(parent, seen)
                if found:
                    return found[0], [node.get("name") or parent.split(".")[-1], *found[1]]
        return None

    for key, node in sorted(nodes.items()):
        if node.get("resource_type") != "model" or materialized(node) != "view":
            continue
        found = reads_raw(key, set())
        if not found:
            continue
        reason, through = found
        via = f" (through {', '.join(through)})" if through else ""
        raise _view_refused(project, node, f"{reason}{via}")

    # SQL that names raw.<source>.<table> itself leaves no trace in the manifest: bind
    # every view of the new warehouse the way dashboards read it, without raw attached.
    if target.type == "duckdb":
        from . import rawstore

        for schema, view in rawstore.views_reading_raw(target.building_warehouse):
            node = next((n for n in nodes.values() if n.get("resource_type") == "model"
                         and str(n.get("schema") or "").lower() == schema.lower()
                         and str(n.get("alias") or n.get("name") or "").lower() == view.lower()), None)
            raise _view_refused(project, node or {"name": view, "path": f"{schema}.{view}"}, "the raw catalog")


def _view_refused(project: Project, node: dict, reason: str) -> ProjectError:
    path = node.get("original_file_path")
    file = _relative(project, project.pipeline / path) if path else f"The view {node.get('path') or node.get('name')}"
    return ProjectError(
        f"{file} reads {reason} but is a view.\n"
        "Make it a table, for example with {{ config(materialized='table') }}: "
        "dashboards read the warehouse without data/raw.duckdb."
    )


def build_info(project: Project, target: Target) -> list[dict]:
    """[{"source", "sample", "loaded_at", "tables"}] for build.json. DuckDB reads the
    raw store again (cheap); Snowflake reuses what prepare_for_build listed (the raw
    schemas can't change while the build holds the project lock)."""
    found = _inventories.get((project.root.as_posix(), target.name)) if target.type != "duckdb" else None
    if found is None:
        found = inventory(project, target)
    return [
        {
            "source": name,
            "sample": data.sample,
            "loaded_at": data.loaded_at.isoformat() if data.loaded_at else None,
            "tables": dict(sorted(data.tables.items())),
        }
        for name, data in sorted(found.items())
        if data.has_data
    ]


if __name__ == "__main__":
    _child(sys.argv[1:])
