"""`ml dbt-cloud sync`: fetch a dbt Cloud environment's metrics (contract Part 12,
NEW-1.4).

    $ ml dbt-cloud sync
      ml dbt-cloud sync · acme (dbt Cloud environment 123456 · semantic-layer.cloud.getdbt.com)

      ✓ 1/4  connect        Snowflake, service token set (DBT_CLOUD_TOKEN)
      ✓ 2/4  metrics        214 metrics, 1,032 dimensions, 41 entities (3 pages)
      ✓ 3/4  saved queries  12
      ✓ 4/4  lineage        88 semantic models, 380 measures, 140 models (Discovery API)

      Synced in 18.4 s. +3 metrics (net_revenue, refund_rate, aov), −1 (old_cac), 2 changed.
      Next: ml dev

Only on a dbt_cloud target, and not D21's `ml sync` (the two share no flag). It
holds the project lock (data/.lock), writes into the target's building/ folder,
and swaps sl_snapshot.json, lineage.json, catalog.json and sync.json into
data/targets/<name>/ only when every step passed: a failed sync changes nothing.
Each page fetched prints a line and, under `ml run --events`, a step_progress
event. Names that aren't names are skipped and listed; dashboards that name a
metric that went upstream are warnings with their lines, not failures. Metadata
requests run no SQL, so dbt doesn't bill them; the dashboard check here asks
dbt Cloud nothing.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Callable, Mapping

from .. import __version__, buildinfo, oscompat
from ..files import FileError, ProjectError, UsageError
from ..planner import is_name
from . import lineage as lineages
from . import snapshot as snapshots
from .client import Client, DbtCloudError, pages
from .where import dialect_name

if TYPE_CHECKING:
    from ..project import Project
    from ..targets import Target

DEFAULT_TIMEOUT = 900  # the old apps' "this could take up to 10 minutes", plus room
TIMEOUT_RANGE = (1, 86_400)
PAGE_SIZE = 200
STEPS = 4
NOTHING_CHANGED = "Nothing was changed."
FILES = ("lineage.json", "catalog.json", snapshots.FILE, "sync.json")  # swapped in this order: sync.json last
TOKEN_REFUSED = ("dbt Cloud refused the token ({status}). Use a service token with the Semantic Layer Only and "
                 "Metadata Only permissions.")
PERSONAL = "This is a personal access token. It stops working when its owner leaves dbt Cloud; use a service token."
NOT_DBT_CLOUD = ("The target {name} reads a warehouse. ml dbt-cloud sync reads metrics from dbt Cloud; run ml build "
                 "here.")
OVERVIEW = "overview.yml"
# The template's dashboards/overview.yml until the first sync writes the first three metrics into it.
PLACEHOLDER_MARK = "# ml: filled in by the first ml dbt-cloud sync"


@dataclass
class Synced:
    """What a sync did: sync.json's content, its warnings and the snapshot."""

    info: dict
    snapshot: dict
    warnings: list[str] = field(default_factory=list)


class _Steps:
    def __init__(self, say: Callable[[str], None], total: int = STEPS):
        self.say = say
        self.total = total
        self.lines: list[dict] = []
        self.running: tuple[int, str] | None = None

    def start(self, number: int, name: str) -> None:
        self.running = (number, name)

    def done(self, name: str, detail: str, mark: str = "✓") -> None:
        self.lines.append({"name": name, "detail": detail, **({"skipped": True} if mark != "✓" else {})})
        number = len(self.lines)
        self.say(f"  {mark} {number}/{max(self.total, number)}  {name:<14} {detail}")
        self.running = None

    def failed(self) -> None:
        if self.running is not None:
            number, name = self.running
            self.say(f"  ✗ {number}/{max(self.total, number)}  {name}")
            self.running = None


def _progress(message: str, done: int | None = None, total: int | None = None) -> None:
    from .. import jobs

    jobs.progress(message, done, total)


def _warn(text: str) -> None:
    from .. import jobs

    jobs.warn(text)


def run(args: Any) -> None:
    """`ml dbt-cloud sync [--target NAME] [--timeout SECONDS] [--no-lineage]`."""
    from ..project import find_project

    timeout = getattr(args, "timeout", DEFAULT_TIMEOUT)
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not TIMEOUT_RANGE[0] <= timeout <= TIMEOUT_RANGE[1]:
        raise UsageError(f"--timeout is a number of seconds from {TIMEOUT_RANGE[0]} to {TIMEOUT_RANGE[1]:,}.")
    project = find_project()
    target = project.target(getattr(args, "target", None))
    try:
        sync(project, target, timeout=timeout, lineage=not getattr(args, "no_lineage", False))
    except KeyboardInterrupt:
        print(f"\n  Stopped. {NOTHING_CHANGED}\n", file=sys.stderr)
        raise


def sync(project: Project, target: Target, *, timeout: int = DEFAULT_TIMEOUT, lineage: bool = True,
         say: Callable[[str], None] = print, env: Mapping[str, str] | None = None, client: Client | None = None,
         clock: Callable[[], float] = time.monotonic) -> Synced:
    """Fetches the target's dbt Cloud metadata and swaps it in; raises
    ProjectError (and changes nothing) when a step fails."""
    import os

    from ..lock import project_lock
    from ..targets import dbt_cloud_settings

    env = os.environ if env is None else env
    if target.type != "dbt_cloud":
        raise ProjectError(NOT_DBT_CLOUD.format(name=target.name))
    settings = client.settings if client is not None else dbt_cloud_settings(target, env)
    started = clock()
    deadline = started + float(timeout)
    say("")
    say(f"  ml dbt-cloud sync · {project.name} (dbt Cloud environment {settings.environment_id} · {settings.host})")
    say("")
    steps = _Steps(say)
    try:
        with project_lock(project, "ml dbt-cloud sync"):
            building = target.building
            shutil.rmtree(building, ignore_errors=True)
            building.mkdir(parents=True, exist_ok=True)
            try:
                result = _steps(project, target, settings, steps, say, env, deadline, timeout, lineage, client, clock,
                                started)
            except BaseException:
                steps.failed()
                shutil.rmtree(building, ignore_errors=True)
                raise
            _swap(target, building, result)
    except DbtCloudError as error:
        raise ProjectError(f"{_sentence(error, timeout)}\n{NOTHING_CHANGED}") from None
    except ProjectError as error:
        if NOTHING_CHANGED not in str(error) and not getattr(error, "after_swap", False):
            error.args = (f"{error}\n{NOTHING_CHANGED}",)
        raise
    wrote = _write_overview(project, result)
    for text in result.warnings:
        say(f"  ! {text}")
    if wrote:
        say(f"  {wrote}")
    say("")
    say(f"  {_summary(result, clock() - started)}")
    say("  Next: ml dev")
    say("")
    return result


def _sentence(error: DbtCloudError, timeout: int) -> str:
    if error.kind == "token":
        return TOKEN_REFUSED.format(status=error.status or 401)
    if error.kind == "deadline":
        return f"dbt Cloud took longer than {timeout:,} s, so the sync was stopped. Give it longer with --timeout."
    return str(error)


def _steps(project: Project, target: Target, settings, steps: _Steps, say, env, deadline: float, timeout: int,
           lineage: bool, client: Client | None, clock, started: float) -> Synced:
    warnings: list[str] = []
    own_client = client is None
    client = client or Client(settings, local=True, env=env)
    try:
        client.default_deadline = deadline
        # 1. connect: the schema's names (V-CS1) and the warehouse behind dbt Cloud
        steps.start(1, "connect")
        api = client.introspect()
        client.api = api
        info = client.environment_info()
        dialect = str(info.get("dialect") or "")
        personal = settings.token.startswith("dbtu_")
        kind = "personal access token" if personal else "service token"
        if personal:
            warnings.append(PERSONAL)
        steps.done("connect", f"{dialect_name(dialect) if dialect else 'connected'}, {kind} set (DBT_CLOUD_TOKEN)")

        # 2. metrics, with their dimensions and entities
        steps.start(2, "metrics")
        seen_pages = [0]

        def metrics_page(page: int, total: int, count: int) -> None:
            seen_pages[0] = page
            say(f"    metrics: page {page} of {total}")
            _progress(f"metrics: page {page} of {total}", count, None)

        metrics = list(pages(lambda page: client.metrics_page(page, PAGE_SIZE), metrics_page))
        if not metrics:
            raise ProjectError(f"dbt Cloud environment {settings.environment_id} has no metrics. Define some in "
                               "your dbt project and run a job there, then sync again.")
        now = buildinfo.now()

        def snapshot_of(saved: list[dict], semantic_models: list[dict] | None) -> snapshots.Built:
            return snapshots.from_api(host=settings.host, environment_id=int(settings.environment_id),
                                      dialect=dialect, metrics=metrics, saved_queries=saved,
                                      semantic_models=semantic_models, synced_at=now, ml_version=__version__,
                                      api=api.as_dict())

        counts = snapshot_of([], None).data["counts"]
        page_count = max(seen_pages[0], 1)
        steps.done("metrics", f"{snapshots.describe_counts(counts)} ({page_count} page{'s' * (page_count != 1)})")

        # 3. saved queries
        steps.start(3, "saved queries")

        def saved_page(page: int, total: int, count: int) -> None:
            say(f"    saved queries: page {page} of {total}")
            _progress(f"saved queries: page {page} of {total}", count, None)

        saved = list(pages(lambda page: client.saved_queries_page(page, PAGE_SIZE), saved_page))
        steps.done("saved queries", f"{sum(1 for q in saved if is_name(q.get('name'))):,}")

        # 4. lineage, from the Discovery API; skipped, not failed, when it can't be read
        semantic_models: list[dict] | None = None
        models: list[dict] = []
        if lineage:
            steps.start(4, "lineage")

            def discovery_page(kind: str, page: int, count: int) -> None:
                what = "semantic models" if kind == "semantic_models" else "models"
                say(f"    lineage: {what} page {page}")
                _progress(f"lineage: {what} page {page}", count, None)

            try:
                semantic_models, models = lineages.fetch(client, deadline, discovery_page)
            except lineages.Skipped as reason:
                steps.done("lineage", f"skipped: {reason}", mark="–")
            else:
                steps.done("lineage", f"{lineages.counts(semantic_models, models)} (Discovery API)")
        else:
            steps.done("lineage", "skipped (--no-lineage)", mark="–")
        built = snapshot_of(saved, semantic_models)
        data = built.data
        warnings += built.notes
        counts = data["counts"]
        skipped_lineage = None if semantic_models is not None else "skipped"

        # the files, into building/, then the build's steps that need no warehouse
        building = target.building
        snapshots.write(building / snapshots.FILE, data)
        if skipped_lineage is None:
            graph = lineages.graph(data, semantic_models or [], models)
            (building / "lineage.json").write_text(_json(graph), encoding="utf-8", newline="\n")
        from .engine import DbtCloudEngine

        engine = DbtCloudEngine(building / snapshots.FILE, settings, client=client, check_environment=False,
                                lineage=building / "lineage.json")
        # By name, as the app lists them. dbt Cloud's own order means nothing: dbt reads a project's files
        # in the order its disk lists them, which differs from one computer to the next.
        first = sorted(engine.metrics)[:3]
        overview = _overview_text(project, first, engine)
        dashboards, problems = _check_dashboards(project, engine, overview)
        warnings += problems
        _catalog(project, target, engine, building, warnings)
        react_line = _react(project, target, building)
        if react_line:
            steps.total += 1
            steps.done("react", react_line)

        old = None
        if target.snapshot.is_file():
            try:
                old = snapshots.load(target.snapshot)
            except Exception:  # noqa: BLE001 - a broken last sync is what this one replaces
                old = None
        changes = snapshots.diff(old, data)
        from ..build import _checked_files

        info = buildinfo.collect(
            project, target, today=project.today(env), timezone=project.zone(env),
            metrics=[{"name": n, "label": m.label, "format": m.format, "predicted": False}
                     for n, m in engine.metrics.items()],
            dashboards=dashboards, predictions=[], data=None, ingestion=[], steps=steps.lines,
            seconds=clock() - started, env=env, checked=_checked_files(project))
        info["warehouse"].update(host=settings.host, environment_id=int(settings.environment_id),
                                 dialect=dialect or None)
        info["target"]["label"] = f"dbt Cloud · {dialect_name(dialect)}" if dialect else "dbt Cloud"
        info.update(source="dbt_cloud", synced_at=info["built_at"], counts=counts, diff=changes, first=old is None,
                    lineage=skipped_lineage is None, warnings=list(warnings))
        buildinfo.write(building / "sync.json", info)
        return Synced(info, data, warnings) if overview is None else _with_overview(Synced(info, data, warnings),
                                                                                    overview)
    finally:
        if own_client:
            client.close()


def _json(value: object) -> str:
    return json.dumps(value, indent=1, ensure_ascii=False) + "\n"


def _swap(target: Target, building: Path, result: Synced) -> None:
    """Moves the new files in: the snapshot first (what is served), then lineage,
    the catalog and React dashboards, and sync.json last (the dev server reloads
    on it). A sync without lineage, a catalog or React code removes the last one,
    which would describe other metrics. If a move fails after the snapshot moved,
    the error says what is new and what isn't."""
    target.folder.mkdir(parents=True, exist_ok=True)
    moved: list[str] = []
    try:
        for name in (snapshots.FILE, "lineage.json", "catalog.json"):
            source, destination = building / name, target.folder / name
            if source.exists():
                oscompat.replace(source, destination)
                moved.append(name)
            elif name != snapshots.FILE:
                destination.unlink(missing_ok=True)
        react, old_react = building / "react", target.folder / "react"
        if old_react.exists():
            shutil.rmtree(old_react)
        if react.is_dir():
            oscompat.replace(react, old_react)
            moved.append("react/")
        oscompat.replace(building / "sync.json", target.folder / "sync.json")
    except OSError as error:
        why = error.strerror or type(error).__name__
        if not moved:  # the outer handler adds "Nothing was changed."
            raise ProjectError(f"The sync couldn't move its files into place ({why}).") from None
        failed = ProjectError(f"The new metrics are in place, but the rest of the sync couldn't be ({why}). "
                              "Run ml dbt-cloud sync again.")
        failed.after_swap = True
        raise failed from None
    finally:
        shutil.rmtree(building, ignore_errors=True)


def _summary(result: Synced, seconds: float) -> str:
    info = result.info
    text = f"Synced in {seconds:.1f} s."
    if info.get("first"):
        count = len(result.snapshot.get("metrics") or [])
        return f"{text} {count:,} metric{'s' * (count != 1)}."
    changes = info.get("diff") or {}
    parts = []
    if changes.get("added"):
        parts.append(f"+{len(changes['added'])} metric{'s' * (len(changes['added']) != 1)} ({_names(changes['added'])})")
    if changes.get("removed"):
        parts.append(f"−{len(changes['removed'])} ({_names(changes['removed'])})")
    if changes.get("changed"):
        parts.append(f"{len(changes['changed'])} changed")
    return f"{text} {', '.join(parts)}." if parts else f"{text} No metric changed."


def _names(names: list[str], most: int = 5) -> str:
    """'a, b and c'; past `most`, 'a, b, c, d, e and 3 more'."""
    if len(names) > most:
        return f"{', '.join(names[:most])} and {len(names) - most} more"
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


# ---- the dashboards, the catalog, React dashboards (the build's steps without a warehouse) --------------------


def _check_dashboards(project: Project, engine, overview: str | None) -> tuple[list[dict], list[str]]:
    """Every dashboard's entry for sync.json, and the problems found: names only,
    against the new metadata (no query, so nothing billed). A dashboard naming a
    metric that went upstream is a warning with its line."""
    from ..dashboards import check_dashboard, parse_dashboard
    from ..workspace import FileStore, read_dashboard_file

    entries, problems = [], []
    for path in FileStore(project.dashboards).paths(strict=True):
        file = buildinfo.relative(project, path)
        try:
            raw = overview.encode("utf-8") if overview is not None and path == project.dashboards / OVERVIEW else \
                read_dashboard_file(path, file)
        except (ProjectError, OSError, ValueError) as error:  # not UTF-8, a link, a folder: said, not fatal
            problems.append(f"{file}: {error}")
            continue
        digest = hashlib.sha256(raw).hexdigest()
        entry = {"name": path.stem, "title": path.stem, "file": file, "sha256": digest, "kind": "blocks"}
        try:
            dashboard = parse_dashboard(raw.decode("utf-8"), path.stem, file)
            entry["title"] = dashboard.title
            check_dashboard(dashboard, engine)
        except FileError as error:  # dashboards/growth.yml, line 12: No metric named old_cac.
            problems.append(f"{error.file}, line {error.line}: {error.message}")
        except ProjectError as error:
            problems.append(f"{file}: {error}")
        if "dashboards" in project.parts:
            from .. import parts

            entry.update(part="dashboards", file=parts.repo_file(project, "dashboards", path))
        entries.append(entry)
    return entries, problems


def _catalog(project: Project, target: Target, engine, building: Path, warnings: list[str]) -> None:
    """catalog.json from the snapshot (D25), into building/."""
    from .. import catalog

    try:
        catalog.write(project, target, {}, engine, into=building)
    except ProjectError as error:
        warnings.append(f"catalog.json wasn't written: {error}")


def _react(project: Project, target: Target, building: Path) -> str | None:
    """React dashboards compiled as a build compiles them (D18, PD7), without a
    warehouse: the context names the target and its building/ folder."""
    from .. import react

    context = SimpleNamespace(project=project, target=target, building=building, folder=building,
                              react=building / "react", warehouse=None, dbt_cloud=True)
    return react.compile_all(project, context)


# ---- dashboards/overview.yml at the first sync (NEW-1.3) -------------------------------------------------------


def _overview_text(project: Project, metrics: list[str], engine) -> str | None:
    """The overview's new text when dashboards/overview.yml is still the
    template's placeholder: the first three metrics by name, as stats and a line."""
    from ..ranges import SUBDAY

    path = project.dashboards / OVERVIEW
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    if PLACEHOLDER_MARK not in text or not metrics:
        return None
    first = metrics[0]
    base = engine.metrics[first].base_grain
    grain = "week" if base in (*SUBDAY, "day", "week") else base  # 90 days by the hour is more than ml draws
    lines = ["# Made by the first ml dbt-cloud sync from dbt Cloud's first metrics. Change it as you like.",
             "# Reference: docs/dashboards.md", "version: 2", "title: Overview",
             "description: The first metrics synced from dbt Cloud.", "", "dates: last_90_days", "", "blocks:"]
    for name in metrics:
        lines.append(f"  - stat: {name}")
    label = " ".join("".join(ch if ch.isprintable() else " " for ch in engine.metrics[first].label).split())
    title = json.dumps(f"{label} by {grain}", ensure_ascii=False)  # dbt Cloud's text: a quoted YAML string
    lines += ["", f"  - line: {first}", f"    title: {title}", f"    grain: {grain}", ""]
    return "\n".join(lines)


def _with_overview(result: Synced, overview: str) -> Synced:
    result.info["overview"] = overview
    return result


def _write_overview(project: Project, result: Synced) -> str | None:
    """Writes the first sync's overview over the placeholder; the line that says so."""
    text = result.info.pop("overview", None)
    if text is None:
        return None
    path = project.dashboards / OVERVIEW
    try:
        path.write_text(text, encoding="utf-8", newline="\n")
    except OSError as error:
        result.warnings.append(f"dashboards/{OVERVIEW} couldn't be written ({error.strerror or error}).")
        return None
    return f"Wrote dashboards/{OVERVIEW} with {_names(_overview_metrics(text))}."


def _overview_metrics(text: str) -> list[str]:
    return [line.split(":", 1)[1].strip() for line in text.splitlines() if line.startswith("  - stat:")]
