"""`ml dev`'s scheduler and the Jobs view's routes (contract Part 11, D24.4; W-2).

check_args(args) checks ml dev's job flags before the server starts and keeps
them (OPTIONS) for the lifespans: `--schedule` runs jobs.yml's schedules,
`--environment NAME` picks the jobs (default ML_ENVIRONMENT, else local),
`--on-commit` runs the on_push jobs on each new commit, and `--catch-up` runs a
schedule missed while ml dev was stopped, once. A bundle is a finished build:
the flags are refused with --bundle.

routes(ctx) gives each project its own Scheduler (scheduler.py) and serves, under
ctx.api (/api, or /api/p/<name> with several projects), the rows this module
registers in dashboard_api.ROUTES as local only (never the cloud's):

    GET  /jobs                    {"scheduler", "jobsFile": {"error"}, "jobs", "elsewhere"}; each job
                                  has its lastRun (ended) and activeRun (queued, waiting or running)
    GET  /jobs/runs?limit=20      {"items": [run]}, newest first
    GET  /jobs/runs/{id}          run
    GET  /jobs/runs/{id}/log      text/plain; charset=utf-8
    POST /jobs/{name}/run         202 {"run"}: Run now, with or without --schedule
    POST /jobs/runs/{id}/cancel   {"run"}
    POST /jobs/schedules          {"paused": true} -> the scheduler block

Every route passes app.py's local-only guard (2.5.3), so another website can't
start a run. lifespan(ctx) starts the project's Scheduler and stops it (and any
running job, recorded canceled) when ml dev stops. Without --schedule it runs
only Run now (U68). The page's events come through events.publish for the
project: job-queued, job-started, job-step and job-finished with {"run"}, and
job-log with {"id", "lines"} at most once a second. features.jobs is on when a
project is served locally; a bundle and the cloud have no jobs.

start_lines(contexts) and environment_note(contexts) are ml dev's start-up
lines (devserver/__init__.py). They are worked out in lifespan(ctx), before ml
dev listens, because ml dev prints them from another thread once it does, and a
Ctrl+C right after the start must not find them half done. The watcher keeps a
running job's own changes to data/raw.duckdb and data/build.json quiet
(events.QUIET).
"""

from __future__ import annotations

import fnmatch
import weakref
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import BaseRoute, Route

from .. import dashboard_api
from ..dashboard_api import LOCAL, BadRequest, NotFound, clip
from ..files import ProjectError
from ..scheduler import KEEP_RUNS, QUIET_AFTER, Scheduler, UnknownJob, UnknownRun, environment_name, schedule_block
from . import events

if TYPE_CHECKING:
    from .app import Context

STOP_SECONDS = 1.5  # what ml dev's clean-up leaves a running job to stop (devserver/__init__.py's CLEAN_UP is 2)
BUNDLE_REFUSED = "{flag} doesn't work with --bundle: a bundle is a finished build, so there are no jobs to run."
CATCH_UP_ALONE = ("--catch-up runs schedules ml dev missed, so it needs --schedule. "
                  "Add --schedule, or leave out --catch-up.")
# What a running job writes itself: no "run ml build" banner and no watcher line for these (D24.3).
JOB_FILES = ("data/raw.duckdb", "data/build.json", "data/targets/*/build.json", "data/targets/*/sync.json")

ROWS = [
    dashboard_api.Route("GET", "/jobs", None, LOCAL),
    dashboard_api.Route("GET", "/jobs/runs", None, LOCAL),
    dashboard_api.Route("GET", "/jobs/runs/{id}", None, LOCAL),
    dashboard_api.Route("GET", "/jobs/runs/{id}/log", None, LOCAL),
    dashboard_api.Route("POST", "/jobs/{name}/run", None, LOCAL),
    dashboard_api.Route("POST", "/jobs/runs/{id}/cancel", None, LOCAL),
    dashboard_api.Route("POST", "/jobs/schedules", None, LOCAL),
]
for _row in ROWS:
    dashboard_api.register_route(_row)


@dataclass(frozen=True)
class Options:
    """ml dev's job flags, as check_args kept them."""

    schedule: bool = False
    environment: str | None = None  # None: ML_ENVIRONMENT, else local
    on_commit: bool = False
    catch_up: bool = False


@dataclass(frozen=True)
class _Header:
    """What one project's scheduler adds to ml dev's start-up lines."""

    environment: str
    on: bool  # --schedule
    mistake: str | None  # jobs.yml's, when no good jobs run instead
    off: int  # jobs with schedules that aren't on
    entries: tuple[tuple[str, str], ...]  # (job, "Mon–Fri 15:30 UTC · next …")


OPTIONS = Options()
_SCHEDULERS: dict[int, Scheduler] = {}  # id(ctx) -> its project's scheduler; dropped with ctx
_HEADERS: dict[int, _Header] = {}  # id(ctx) -> its start-up lines' part, worked out as ml dev starts


def check_args(args) -> None:
    """ml dev's job flags (--schedule, --environment, --on-commit, --catch-up),
    before the server starts: checked, then kept for the lifespans."""
    global OPTIONS

    given = {"--schedule": bool(getattr(args, "schedule", False)),
             "--environment": getattr(args, "environment", None) is not None,
             "--on-commit": bool(getattr(args, "on_commit", False)),
             "--catch-up": bool(getattr(args, "catch_up", False))}
    if getattr(args, "bundle", None):
        for flag, on in given.items():
            if on:
                raise ProjectError(BUNDLE_REFUSED.format(flag=flag))
    if given["--catch-up"] and not given["--schedule"]:
        raise ProjectError(CATCH_UP_ALONE)
    environment = getattr(args, "environment", None)
    environment_name(environment)  # a name that can't be one stops ml dev before it starts
    OPTIONS = Options(schedule=given["--schedule"], environment=environment, on_commit=given["--on-commit"],
                      catch_up=given["--catch-up"])


def scheduler_for(ctx: Context) -> Scheduler | None:
    return _SCHEDULERS.get(id(ctx))


def routes(ctx: Context) -> list[BaseRoute]:
    served = ctx.local and ctx.project is not None
    ctx.features["jobs"] = served
    if not served:
        return []
    target = getattr(ctx.served_target, "name", None)
    scheduler = Scheduler(ctx.project, environment_name(OPTIONS.environment), on_commit=OPTIONS.on_commit,
                          catch_up=OPTIONS.catch_up, say=_say(ctx), publish=_publish(ctx),
                          schedules=OPTIONS.schedule, target=target)
    _SCHEDULERS[id(ctx)] = scheduler
    weakref.finalize(ctx, _SCHEDULERS.pop, id(ctx), None)
    weakref.finalize(ctx, _HEADERS.pop, id(ctx), None)
    base = ctx.api + "/jobs"
    return [
        Route(base, _overview(scheduler), methods=["GET"]),
        Route(base + "/runs", _runs(scheduler), methods=["GET"]),
        Route(base + "/runs/{id}", _run(scheduler), methods=["GET"]),
        Route(base + "/runs/{id}/log", _log(scheduler), methods=["GET"]),
        Route(base + "/runs/{id}/cancel", _cancel(scheduler), methods=["POST"]),
        Route(base + "/schedules", _schedules(scheduler), methods=["POST"]),
        Route(base + "/{name}/run", _run_now(scheduler), methods=["POST"]),
    ]


@asynccontextmanager
async def lifespan(ctx: Context):
    scheduler = _SCHEDULERS.get(id(ctx))
    if scheduler is None:
        yield
        return
    await run_in_threadpool(scheduler.start)
    _HEADERS[id(ctx)] = await run_in_threadpool(_header, scheduler)  # before ml dev listens and prints
    try:
        yield
    finally:
        await run_in_threadpool(scheduler.stop, STOP_SECONDS)


def _say(ctx: Context):
    """A scheduler's lines in ml dev's terminal and in GET /api/logs; with several
    projects each names its project."""
    several = bool(ctx.base)

    def say(line: str) -> None:
        if several and line[:2].isdigit():  # "15:30:02  job daily …" -> "15:30:02  growth: job daily …"
            line = f"{line[:10]}{ctx.name}: {line[10:]}"
        print(line, flush=True)
        book = getattr(ctx, "logbook", None)
        if book is not None:
            book.line(line)

    return say


def _publish(ctx: Context):
    def publish(event: str, data: dict) -> None:
        events.publish(event, data, project=ctx.name)

    return publish


def _quiet(ctx: Context, path: str) -> bool:
    """events.QUIET: a running job's own ingest and build (and the moments after
    it ends, until the watcher's next look) raise no banner and no line."""
    scheduler = _SCHEDULERS.get(id(ctx))
    return scheduler is not None and scheduler.running(within=QUIET_AFTER) \
        and any(fnmatch.fnmatch(path, pattern) for pattern in JOB_FILES)


events.QUIET.append(_quiet)


# ---- the routes ----------------------------------------------------------------------------


def _json(body: dict, status: int = 200) -> Response:
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


def _not_found(error: ProjectError) -> ProjectError:
    return NotFound(str(error)) if isinstance(error, (UnknownJob, UnknownRun)) else error


def _overview(scheduler: Scheduler):
    def body() -> dict:
        jobs = scheduler.jobs()
        return {"scheduler": scheduler.status(), "jobsFile": {"error": scheduler.jobs_error()}, "jobs": jobs,
                "elsewhere": scheduler.elsewhere()}

    async def endpoint(request: Request) -> Response:
        return _json(await run_in_threadpool(body))

    return endpoint


def _runs(scheduler: Scheduler):
    async def endpoint(request: Request) -> Response:
        raw = request.query_params.get("limit", "20")
        if not (raw.isascii() and raw.isdigit()) or not 1 <= int(raw) <= KEEP_RUNS:
            raise BadRequest(f"limit is a whole number from 1 to {KEEP_RUNS}, not {clip(raw)!r}.")
        runs = await run_in_threadpool(scheduler.runs, int(raw))
        return _json({"items": [scheduler.snapshot(run) for run in runs]})

    return endpoint


def _run(scheduler: Scheduler):
    async def endpoint(request: Request) -> Response:
        try:
            run = await run_in_threadpool(scheduler.run, request.path_params["id"])
        except UnknownRun as error:
            raise _not_found(error) from None
        return _json(scheduler.snapshot(run))

    return endpoint


def _log(scheduler: Scheduler):
    async def endpoint(request: Request) -> Response:
        try:
            text = await run_in_threadpool(scheduler.log_text, request.path_params["id"])
        except UnknownRun as error:
            raise _not_found(error) from None
        return PlainTextResponse(text, media_type="text/plain; charset=utf-8", headers={"Cache-Control": "no-store"})

    return endpoint


def _run_now(scheduler: Scheduler):
    async def endpoint(request: Request) -> Response:
        try:
            run = await run_in_threadpool(scheduler.run_now, request.path_params["name"])
        except UnknownJob as error:
            raise _not_found(error) from None
        return _json({"run": scheduler.snapshot(run)}, status=202)

    return endpoint


def _cancel(scheduler: Scheduler):
    async def endpoint(request: Request) -> Response:
        try:
            run = await run_in_threadpool(scheduler.cancel, request.path_params["id"])
        except UnknownRun as error:
            raise _not_found(error) from None
        return _json({"run": scheduler.snapshot(run)})

    return endpoint


def _schedules(scheduler: Scheduler):
    async def endpoint(request: Request) -> Response:
        from .dashboards import _json_body

        body = await _json_body(request)
        if not isinstance(body, dict) or set(body) != {"paused"} or not isinstance(body["paused"], bool):
            raise BadRequest('Send {"paused": true} or {"paused": false}.')
        await run_in_threadpool(scheduler.pause, body["paused"])
        return _json(await run_in_threadpool(scheduler.status))

    return endpoint


# ---- ml dev's start-up lines -----------------------------------------------------------------


def _header(scheduler: Scheduler) -> _Header:
    """Reads jobs.yml and works out the next runs: lifespan(ctx) does it as ml dev starts."""
    mistake = scheduler.mistake()
    if mistake:
        return _Header(scheduler.environment, scheduler.schedules, mistake, 0, ())
    off = 0 if scheduler.schedules else scheduler.scheduled_count()
    return _Header(scheduler.environment, scheduler.schedules, None, off, tuple(scheduler.entries()))


def _headers(contexts) -> list[tuple[Context, _Header]]:
    """Each project's part of the start-up lines: as its lifespan worked it out, or,
    for an app whose lifespans haven't run, now."""
    found = []
    for ctx in contexts:
        scheduler = _SCHEDULERS.get(id(ctx))
        if scheduler is not None:
            found.append((ctx, _HEADERS.get(id(ctx)) or _header(scheduler)))
    return found


def environment_note(contexts) -> str:
    """" · environment production" for ml dev's first line, when the jobs are
    another environment's than local."""
    for _, header in _headers(contexts):
        if header.environment != "local":
            return f" · environment {header.environment}"
    return ""


def start_lines(contexts) -> list[str]:
    """ml dev's Schedules lines, after MCP and before Watching: each scheduled job
    and its next run with --schedule; without it, how many jobs have schedules and
    how to turn them on; with --on-commit, the jobs each new commit runs."""
    found = _headers(contexts)
    if not found:
        return []
    several = len(contexts) > 1
    entries: list[tuple[str, str]] = []
    off = 0
    for ctx, header in found:
        prefix = f"{ctx.name} · " if several else ""
        if header.mistake:
            entries.append(("", f"{prefix}{header.mistake}"))
            continue
        off += header.off
        entries += [(prefix + label, text) for label, text in header.entries]
    first: list[tuple[str, str]] = []
    if off:
        have = "1 job has a schedule. Turn it on" if off == 1 else f"{off} jobs have schedules. Turn them on"
        first.append(("", f"off · {have} with ml dev --schedule."))
    elif not entries and any(header.on for _, header in found):
        environment = found[0][1].environment
        where = "" if environment == "local" else f" in {environment}"
        first.append(("", f"on · no job has a schedule{where}."))
    return schedule_block(first + entries)
