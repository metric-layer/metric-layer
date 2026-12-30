"""A local scheduler: jobs.yml's schedules on this computer (contract Part 11, D24).

`ml dev --schedule` runs it beside the page (devserver/scheduler.py), and
`ml schedule` runs it alone, until Ctrl+C, or with --once from cron or Windows
Task Scheduler. Fire times come from jobs.py's next_runs and due, so this
computer, `ml jobs` and the cloud agree on every one, daylight saving included.

What starts a run (LocalRun.trigger):

    schedule   a fire time came. Fires missed while it ran (a laptop asleep) run
               once, for the latest; fires missed while nothing ran are forgotten
               at start, unless --catch-up runs them once.
    after      a job that names another in after: queues when that one passes.
    commit     --on-commit: a new commit on the checked-out branch queues the
               on_push jobs. Rebases, checkouts in progress and a switch to
               another branch queue nothing.
    manual     Run now on the page.

One run at a time per project, first in first out; a newer queued run of a job
replaces an older queued one (3.6.4). Each run is a child process,
`python -m metric_layer run JOB --events FILE`, in the project's folder and in
its own process group, so its timeout, Cancel and Ctrl+C stop it and whatever it
started (oscompat.terminate_tree). The child takes the project lock, as `ml run`
does; when `ml build` or `ml ingest` holds it, the run waits and tries again
every 30 seconds, for 10 minutes, then is skipped. This process imports no
project code (rule 20): jobs.py reads jobs.yml, the child runs it.

Files, in data/ (never committed):

    schedule.json                {"version": 1, "last_tick", "paused",
                                  "jobs": {name: {"last_fire", "last_run"}},
                                  "commit": {"branch", "sha"} with --on-commit}
    logs/runs/<id>.log           what the run printed, at most 5 MB
    logs/runs/<id>.events.jsonl  ml run's events (2.3)
    logs/runs/<id>.json          the run: what the Jobs view lists after a restart

A run's id is the UTC time it was queued and its job, 20261222-153000-daily. The
newest 50 runs are kept.

A run's `steps` are the steps its events say have started, 1-based, each
{"index", "command", "status", "seconds", "warnings"} with status running,
succeeded, failed, canceled or timed_out; a step that never started isn't there
(the Jobs view shows it from the job's own steps).
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import weakref
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator, Literal

from . import oscompat
from .files import FileError, ProjectError, suggestion

if TYPE_CHECKING:
    from .jobs import Job, JobsFile
    from .project import Project

__all__ = ["LocalRun", "Scheduler", "UnknownJob", "UnknownRun", "run", "environment_name", "schedule_block",
           "describe_schedule"]

STATE_FILE = "schedule.json"
STATE_LOCK = ".schedule.lock"
KEEP_RUNS = 50
LOG_LIMIT = 5 * 1024 * 1024  # bytes of one run's log
RETRY_SECONDS = 30.0  # a busy project: how often a waiting run tries again
BUSY_SECONDS = 600.0  # and for how long, before it is skipped
COMMIT_POLL = 2.0  # seconds between looks at .git with --on-commit
WAKE = 5.0  # most seconds between looks at the clock (a laptop that slept wakes it late)
GRACE = 10.0  # seconds a stopped run gets before it is killed
POLL = 0.1  # seconds between looks at a running child
LOG_EVERY = 1.0  # job-log events at most this often
LOG_LINES = 200  # lines in one job-log event at most
LINE_CHARACTERS = 2000  # characters of one line in a job-log event
CANCEL_WAIT = 12.0  # seconds cancel() waits for a running job to stop
QUIET_AFTER = 3.0  # seconds after a run ends that its own file changes are still its own (devserver)
CONTINUATION = " " * 10  # under the text of "HH:MM:SS  " lines

Trigger = Literal["schedule", "after", "commit", "manual"]
Status = Literal["queued", "waiting", "running", "succeeded", "failed", "canceled", "timed_out", "skipped"]
ACTIVE = ("queued", "waiting", "running")
FINISHED = ("succeeded", "failed", "canceled", "timed_out", "skipped")
TRIGGERS = ("schedule", "after", "commit", "manual")
STEP_STATUSES = ("running", "succeeded", "failed", "canceled", "timed_out")

# The project lock's message, as the child prints it when ml build or ml ingest holds the lock (lock.py).
BUSY = re.compile(r"(?:is running in this project \(since [^)\n]*\)|Another ml command is running in this project)"
                  r"\. Try again when it finishes\.")
LOG_CUT = b"\n[ml] The rest of this run's output isn't in the log: a run's log is at most 5 MB.\n"
NOT_A_REPOSITORY = ("--on-commit runs jobs on each new commit, but {name} isn't in a git repository. "
                    "Run git init there, or leave out --on-commit.")

_UTC = timezone.utc
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class UnknownJob(ProjectError):
    """Run now for a job this scheduler doesn't run (404 on the page)."""


class UnknownRun(ProjectError):
    """A run id this project has no record of (404 on the page)."""


# ---- a run ------------------------------------------------------------------------------------


@dataclass
class LocalRun:
    id: str  # "20261222-153000-daily"
    job: str
    trigger: Trigger
    scheduled_for: datetime | None
    status: Status
    started_at: datetime | None
    finished_at: datetime | None
    steps: list[dict]  # from the run's events file, 1-based
    log: Path
    summary: str | None = None  # the terminal's outcome text: "failed at step 2 of 2 (ml build) in 6.4 s"
    note: str | None = None  # why it started, for its line: "catch-up: missed Fri 18 Dec 15:30 UTC"
    queued_at: datetime | None = None
    # How long it ran, the number its summary shows: the job's own time from ml run's
    # job_finished event, else from its start to its end. None until it ends, or when it never started.
    seconds: float | None = None

    @property
    def events(self) -> Path:
        return self.log.with_name(f"{self.id}.events.jsonl")

    def as_json(self) -> dict:
        """The page's shape (D24.4), camelCase."""
        return {"id": self.id, "job": self.job, "trigger": self.trigger, "status": self.status,
                "scheduledFor": _iso(self.scheduled_for), "startedAt": _iso(self.started_at),
                "finishedAt": _iso(self.finished_at), "seconds": self.seconds,
                "steps": [dict(step) for step in list(self.steps)], "summary": self.summary}


def _iso(moment: datetime | None) -> str | None:
    return None if moment is None else moment.astimezone(_UTC).isoformat(timespec="seconds")


def _order(run: LocalRun) -> tuple:
    """Oldest first: when it was queued, then its id (20261222-153000-daily-2 after
    20261222-153000-daily)."""
    queued = run.queued_at.astimezone(_UTC).isoformat() if run.queued_at else ""
    return queued, [int(part) if part.isdigit() else part for part in re.split(r"([0-9]+)", run.id)]


def _time(text: object) -> datetime | None:
    if not isinstance(text, str):
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _to_file(run: LocalRun) -> dict:
    return {"version": 1, "id": run.id, "job": run.job, "trigger": run.trigger, "status": run.status,
            "scheduled_for": _iso(run.scheduled_for),
            "queued_at": run.queued_at.astimezone(_UTC).isoformat() if run.queued_at else None,
            "started_at": _iso(run.started_at), "finished_at": _iso(run.finished_at), "seconds": run.seconds,
            "summary": run.summary, "note": run.note, "steps": [dict(step) for step in run.steps],
            "pid": os.getpid()}


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def _took(seconds: float) -> timedelta:
    """The whole seconds a run took, as startedAt and finishedAt show it: their difference
    rounds to the run's seconds, as the page rounds it."""
    return timedelta(seconds=int(seconds + 0.5))


def _from_file(data: object, folder: Path) -> tuple[LocalRun, int | None] | None:
    if not isinstance(data, dict) or data.get("version") != 1:
        return None
    run_id, job = data.get("id"), data.get("job")
    if not isinstance(run_id, str) or not isinstance(job, str) or data.get("trigger") not in TRIGGERS \
            or data.get("status") not in (*ACTIVE, *FINISHED):
        return None
    steps = [_step_from(step) for step in data.get("steps") or [] if isinstance(step, dict)]
    run = LocalRun(id=run_id, job=job, trigger=data["trigger"], scheduled_for=_time(data.get("scheduled_for")),
                   status=data["status"], started_at=_time(data.get("started_at")),
                   finished_at=_time(data.get("finished_at")), steps=[s for s in steps if s],
                   log=folder / f"{run_id}.log",
                   summary=data.get("summary") if isinstance(data.get("summary"), str) else None,
                   note=data.get("note") if isinstance(data.get("note"), str) else None,
                   queued_at=_time(data.get("queued_at")), seconds=_number(data.get("seconds")))
    pid = data.get("pid")
    return run, pid if isinstance(pid, int) and not isinstance(pid, bool) else None


def _step_from(data: dict) -> dict | None:
    index, command, status = data.get("index"), data.get("command"), data.get("status")
    if not isinstance(index, int) or not isinstance(command, str) or status not in STEP_STATUSES:
        return None
    seconds = data.get("seconds")
    warnings = data.get("warnings")
    return {"index": index, "command": command, "status": status,
            "seconds": seconds if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) else None,
            "warnings": [str(w) for w in warnings] if isinstance(warnings, list) else []}


def _write_json(path: Path, data: object) -> None:
    """Writes a JSON file whole: to a temporary file beside it, then over it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        oscompat.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


# ---- environments ----------------------------------------------------------------------------


def environment_name(flag: str | None, env: dict | None = None) -> str:
    """Which jobs apply: --environment, else ML_ENVIRONMENT, else local (D24.2),
    checked as jobs.yml's environments: are."""
    from .jobs import ENVIRONMENT_NAME, _shown

    env = os.environ if env is None else env
    name = flag if flag is not None else env.get("ML_ENVIRONMENT") or "local"
    if not isinstance(name, str) or not ENVIRONMENT_NAME.match(name):
        where = "--environment" if flag is not None else "ML_ENVIRONMENT"
        raise ProjectError(f"{where} is {_shown(name)}, which isn't an environment name. Environment names use "
                           "lowercase letters, digits and -, like production.")
    return name


# ---- describing schedules ----------------------------------------------------------------------

_DAY_NAMES = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
_MONDAY_FIRST = (1, 2, 3, 4, 5, 6, 0)


def _day_numbers(text: str) -> set[int] | None:
    """The weekdays a cron day-of-week field names (0 is Sunday), or None when
    it says more than a list of days and ranges can."""
    if text == "*":
        return set(range(7))
    days: set[int] = set()
    for part in text.split(","):
        bounds = []
        for value in part.split("-"):
            word = value.lower()
            if word.isdigit() and int(word) <= 7:
                bounds.append(int(word))
            elif word in [name.lower() for name in _DAY_NAMES]:
                bounds.append([name.lower() for name in _DAY_NAMES].index(word))
            else:
                return None
        if len(bounds) == 1:
            days.add(bounds[0] % 7)
        elif len(bounds) == 2 and bounds[0] <= bounds[1]:
            days.update(day % 7 for day in range(bounds[0], bounds[1] + 1))
        else:
            return None
    return days


def _days_text(days: set[int]) -> str:
    """Mon–Fri, Sat and Sun, Mon, Wed and Fri."""
    order = [day for day in _MONDAY_FIRST if day in days]
    groups: list[list[int]] = []
    for day in order:
        if groups and _MONDAY_FIRST.index(day) == _MONDAY_FIRST.index(groups[-1][-1]) + 1:
            groups[-1].append(day)
        else:
            groups.append([day])
    words: list[str] = []
    for group in groups:
        if len(group) >= 3:
            words.append(f"{_DAY_NAMES[group[0]]}–{_DAY_NAMES[group[-1]]}")
        else:
            words += [_DAY_NAMES[day] for day in group]
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def describe_schedule(text: str, zone: str) -> str:
    """A cron text in words, as ml dev's start-up lines say it: "Mon–Fri 15:30 UTC",
    "every hour Mon–Fri", "every 15 minutes". What words can't say plainly
    stays cron: "0 6 1 * * (UTC)"."""
    fields = text.split()
    fallback = f"{text} ({zone})"
    if len(fields) != 5:
        return fallback
    minute, hour, day_of_month, month, day_of_week = fields
    days = _day_numbers(day_of_week) if (day_of_month, month) == ("*", "*") else None
    if not days:
        return fallback
    every_day = len(days) == 7
    on_days = "" if every_day else _days_text(days)
    step = re.fullmatch(r"(?:\*|0-59)/([0-9]{1,2})", minute)
    if minute.isdigit() and int(minute) < 60 and hour == "*":
        often = "every hour" if int(minute) == 0 else f"every hour at :{int(minute):02d}"
        return f"{often} {on_days}".strip()
    if step and hour == "*" and 60 % int(step.group(1)) == 0 and int(step.group(1)) > 0:
        return f"every {int(step.group(1))} minutes {on_days}".strip()
    hours = hour.split(",")
    if minute.isdigit() and int(minute) < 60 and all(h.isdigit() and int(h) < 24 for h in hours):
        times = [f"{int(h):02d}:{int(minute):02d}" for h in sorted(set(hours), key=int)]
        at = times[0] if len(times) == 1 else ", ".join(times[:-1]) + " and " + times[-1]
        return f"{'every day' if every_day else on_days} {at} {zone}"
    return fallback


def _day_and_time(moment: datetime, zone: str, now: datetime | None = None) -> str:
    """15:30 UTC today, else Mon 21 Dec 15:30 UTC (with the year when it isn't this one)."""
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(zone)
    local = moment.astimezone(tz)
    clock = f"{local:%H:%M} {local.tzname()}"
    if now is not None and local.date() == now.astimezone(tz).date():
        return clock
    this_year = (now or moment).astimezone(tz).year
    year = f" {local.year}" if local.year != this_year else ""
    return f"{_WEEKDAYS[local.weekday()]} {local.day} {_MONTHS[local.month - 1]}{year} {clock}"


def _here(moment: datetime, zone: str, here) -> str:
    """" (07:30 here)": the time on this computer, when it differs from the job's."""
    from zoneinfo import ZoneInfo

    local = moment.astimezone(ZoneInfo(zone))
    mine = moment.astimezone(here)
    if (mine.date(), mine.hour, mine.minute) == (local.date(), local.hour, local.minute):
        return ""
    if mine.date() == local.date():
        return f" ({mine:%H:%M} here)"
    return f" ({_WEEKDAYS[mine.weekday()]} {mine:%H:%M} here)"


def schedule_block(entries: list[tuple[str, str]]) -> list[str]:
    """`  Schedules   daily        Mon–Fri 15:30 UTC · next …`, one line an entry,
    the names in a column."""
    if not entries:
        return []
    width = max(len(label) for label, _ in entries) + 4
    lines = []
    for index, (label, text) in enumerate(entries):
        head = "  Schedules   " if index == 0 else " " * 14
        lines.append(f"{head}{label.ljust(width)}{text}" if label else f"{head}{text}")
    return lines


# ---- git, for --on-commit ------------------------------------------------------------------------


@dataclass(frozen=True)
class Head:
    branch: str | None  # None when no branch is checked out (a detached HEAD, a rebase)
    sha: str | None
    busy: bool  # a rebase, merge, cherry-pick, bisect or checkout is in progress


_IN_PROGRESS = ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG",
                "index.lock", "HEAD.lock")


def git_dir(root: Path) -> Path | None:
    """The .git folder of the repository the project is in (a worktree's too), or None."""
    for folder in (root, *root.parents):
        dot = folder / ".git"
        if dot.is_dir():
            return dot
        if dot.is_file():
            try:
                text = dot.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                return None
            if not text.startswith("gitdir:"):
                return None
            path = Path(text[len("gitdir:"):].strip())
            return path if path.is_absolute() else (folder / path).resolve()
    return None


def _common_dir(folder: Path) -> Path:
    try:
        text = (folder / "commondir").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return folder
    path = Path(text)
    return path if path.is_absolute() else (folder / path).resolve()


_SHA = re.compile(r"[0-9a-f]{40,64}\Z")


def _ref_sha(folder: Path, ref: str) -> str | None:
    """A ref's commit: its loose file, else packed-refs."""
    common = _common_dir(folder)
    for base in (folder, common):
        try:
            text = (base / ref).read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if _SHA.match(text):
            return text
    try:
        packed = (common / "packed-refs").read_text(encoding="utf-8", errors="replace")
    except OSError:
        packed = ""
    for line in packed.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == ref and _SHA.match(parts[0]):
            return parts[0]
    return None


def _git(root: Path, *args: str) -> tuple[int, str] | None:
    """git's exit code and output in the project's repository; None when git can't run."""
    env = oscompat.child_env({**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"})
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=10, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.returncode, done.stdout.strip()


def git_head(root: Path) -> Head | None:
    """The checked-out branch and its commit, read from .git/HEAD and the branch's
    ref; None outside a repository. A reftable repository keeps its refs where
    only git reads them (its HEAD file says refs/heads/.invalid), so there git
    itself answers: symbolic-ref for the branch, rev-parse for the commit."""
    folder = git_dir(root)
    if folder is None:
        return None
    busy = any((folder / name).exists() for name in _IN_PROGRESS)
    if (_common_dir(folder) / "reftable").is_dir():
        symbolic, parsed = _git(root, "symbolic-ref", "-q", "HEAD"), _git(root, "rev-parse", "-q", "--verify", "HEAD")
        if symbolic is None or parsed is None:
            return Head(None, None, True)  # git can't run now: look again next time
        ref = symbolic[1] if symbolic[0] == 0 else ""
        sha = parsed[1] if parsed[0] == 0 and _SHA.match(parsed[1]) else None
        return Head(ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else None, sha, busy)
    try:
        text = (folder / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return Head(None, None, True)
    if text.startswith("ref:"):
        ref = text[len("ref:"):].strip()
        branch = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else None
        return Head(branch, _ref_sha(folder, ref), busy)
    return Head(None, text if _SHA.match(text) else None, busy)


# ---- the scheduler ---------------------------------------------------------------------------------


@dataclass
class _Control:
    """What the scheduler keeps about a run it is handling, besides the run."""

    job: Job  # the job as it was queued
    process: subprocess.Popen | None = None  # the child, while it runs
    stop: str | None = None  # "cancel", "stop" or "timeout"
    grace: float = GRACE
    waiting_since: float | None = None  # time.monotonic()
    retry_at: float = 0.0
    lines: list[str] = field(default_factory=list)  # output not yet sent as job-log
    tail: deque = field(default_factory=lambda: deque(maxlen=40))  # the last lines, for the lock's message


class _EventsTail:
    """Reads a run's events file as the child writes it."""

    def __init__(self, path: Path):
        self.path, self.offset, self.partial = path, 0, b""
        self.events: list[dict] = []

    def read(self) -> list[dict]:
        try:
            with open(self.path, "rb") as handle:
                handle.seek(self.offset)
                chunk = handle.read(1 << 20)
        except OSError:
            return []
        if not chunk:
            return []
        self.offset += len(chunk)
        lines = (self.partial + chunk).split(b"\n")
        self.partial = lines.pop()
        found = []
        for line in lines:
            try:
                event = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if isinstance(event, dict):
                found.append(event)
        self.events += found
        return found


def _apply(run: LocalRun, event: dict) -> bool:
    """Updates the run's steps from one of ml run's events; True when they changed."""
    kind = event.get("event")
    index = event.get("index")
    if kind not in ("step_started", "step_finished") or not isinstance(index, int) or isinstance(index, bool):
        return False
    step = next((s for s in run.steps if s["index"] == index), None)
    if step is None:
        step = {"index": index, "command": str(event.get("command") or ""), "status": "running", "seconds": None,
                "warnings": []}
        run.steps = sorted([*run.steps, step], key=lambda s: s["index"])
    if kind == "step_started":
        step["status"] = "running"
        return True
    if kind == "step_finished":
        step["status"] = "succeeded" if event.get("ok") else "failed"
        seconds = event.get("seconds")
        if isinstance(seconds, (int, float)) and not isinstance(seconds, bool):
            step["seconds"] = round((step["seconds"] or 0) + seconds, 1)
        warnings = event.get("warnings")
        step["warnings"] = [str(w) for w in warnings] if isinstance(warnings, list) else []
        return True
    return False


# (runs folder, run id) -> the scheduler in this process handling the run, while it lives.
_LIVE: weakref.WeakValueDictionary[tuple[str, str], "Scheduler"] = weakref.WeakValueDictionary()
_LIVE_LOCK = threading.Lock()


class Scheduler:
    """jobs.yml's triggers for one project, and its runs, one at a time.

    `say` gets each terminal line ("15:30:02  job daily started (schedule)"),
    `publish` each event for the page (job-queued, job-started, job-step,
    job-finished with {"run"}, job-log with {"id", "lines"}), and `clock` gives
    now, aware (UTC by default). Beyond D24.5's arguments: `schedules` off makes
    a scheduler that runs only what it is asked to (Run now, and with on_commit,
    commits), and `target` is the target the children build (ML_TARGET), for
    ml dev --target."""

    def __init__(self, project: Project, environment: str = "local", on_commit: bool = False,
                 catch_up: bool = False, say: Callable[[str], None] = print,
                 publish: Callable[[str, dict], None] | None = None,
                 clock: Callable[[], datetime] | None = None, *, schedules: bool = True,
                 target: str | None = None):
        from zoneinfo import ZoneInfo

        from .project import computer_zone

        self.project = project
        self.environment = environment_name(environment)
        self.on_commit = bool(on_commit)
        self.catch_up = bool(catch_up)
        self.say = say
        self.publish = publish
        self.clock = clock or (lambda: datetime.now(_UTC))
        self.schedules = bool(schedules)
        self.target = target
        self.folder = project.data / "logs" / "runs"
        self.state_path = project.data / STATE_FILE
        self.here = ZoneInfo(computer_zone())
        # Three locks, never one taken while holding a later one: _state_lock (data/schedule.json,
        # with its file lock), then _lock (the queue and the runs), then _save_lock (writing a
        # run's record, which holds no other lock).
        self._state_lock = threading.RLock()
        self._lock = threading.RLock()
        self._changed = threading.Condition(self._lock)
        self._save_lock = threading.Lock()
        self._saves = 0  # snapshots taken, so an older one never overwrites a newer record
        self._written: dict[str, int] = {}  # run id -> the snapshot its record holds
        self._queue: list[LocalRun] = []
        self._active: LocalRun | None = None
        self._controls: dict[str, _Control] = {}
        self._ended_at = float("-inf")
        self._stopping = threading.Event()
        self._threads: list[threading.Thread] = []
        self._draining = False
        self._commit: tuple[str, str] | None = None
        self._issued: set[str] = set()  # ids this scheduler gave, never given twice
        # The runs this scheduler queued, as they are now: what it says about them, before
        # and after their records reach the disk (data/logs/runs has the others).
        self._mine: dict[str, LocalRun] = {}
        self._jobs_file: JobsFile | None = None
        self._jobs_error: ProjectError | None = None
        self._jobs_stamp: object = ()
        self._problems: set[str] = set()

    # ---- jobs.yml ---------------------------------------------------------------------------

    def _refresh_jobs(self) -> None:
        """Reads jobs.yml again when it changed. A file with a mistake keeps the
        last good jobs, as the cloud does (3.6.1), and the mistake is kept to show."""
        from .jobs import load_jobs

        path = self.project.root / "jobs.yml"
        try:
            info = path.stat()
            stamp: object = (info.st_mtime_ns, info.st_size)
        except OSError:
            stamp = None
        with self._lock:
            if stamp == self._jobs_stamp:
                return
        try:
            parsed, error = load_jobs(self.project), None
        except ProjectError as caught:
            parsed, error = None, caught
        with self._lock:
            self._jobs_stamp = stamp
            if parsed is not None:
                self._jobs_file = parsed
            self._jobs_error = error

    def _applying(self) -> list[Job]:
        from .jobs import jobs_for

        with self._lock:
            jobs = self._jobs_file
        return jobs_for(jobs, self.environment) if jobs is not None else []

    def _scheduled(self) -> list[Job]:
        return [job for job in self._applying() if job.schedules]

    def _pushed(self) -> list[Job]:
        return [job for job in self._applying() if job.on_push]

    def _downstream(self, name: str) -> list[Job]:
        from .jobs import downstream

        with self._lock:
            jobs = self._jobs_file
        return downstream(jobs, name, environment=self.environment) if jobs is not None else []

    def jobs(self) -> list[dict]:
        """The jobs that run in this environment, for the Jobs view (D24.4), each
        with its lastRun (the newest that ended) and its activeRun (one queued,
        waiting or running: the running one first)."""
        from .jobs import next_runs

        self._refresh_jobs()
        now = self.clock()
        runs = self.runs(KEEP_RUNS)
        found = []
        for job in self._applying():
            with self._lock:  # a live run changes as the queue runs: each pair read at one moment
                last = next((r for r in runs if r.job == job.name and r.status in FINISHED
                             and (r.started_at is not None or r.status == "skipped")), None)
                going = next((r for status in ("running", "waiting", "queued") for r in runs
                              if r.job == job.name and r.status == status), None)
                last_run = ({"id": last.id, "status": last.status, "finishedAt": _iso(last.finished_at)}
                            if last else None)
                active_run = ({"id": going.id, "status": going.status, "startedAt": _iso(going.started_at)}
                              if going else None)
            found.append({
                "name": job.name, "title": job.title, "steps": list(job.steps),
                "triggers": {"schedules": list(job.schedules), "timezone": job.timezone, "push": job.on_push,
                             "pullRequest": job.on_pull_request, "after": job.after},
                "nextRuns": [_iso(moment) for moment in next_runs(job, now, 2)] if job.schedules else [],
                "lastRun": last_run,
                "activeRun": active_run,
            })
        return found

    def elsewhere(self) -> list[dict]:
        """Jobs that run only in other environments: [{"name", "environments"}]."""
        with self._lock:
            jobs = self._jobs_file
        here = {job.name for job in self._applying()}
        return [{"name": job.name, "environments": list(job.environments or ())}
                for job in (jobs.jobs.values() if jobs is not None else ()) if job.name not in here]

    def jobs_error(self) -> dict | None:
        """jobs.yml's mistake, {"file", "line", "message"}, or None."""
        self._refresh_jobs()
        with self._lock:
            error = self._jobs_error
        if error is None:
            return None
        if isinstance(error, FileError):
            return {"file": error.file, "line": error.line, "message": error.message}
        return {"file": "jobs.yml", "line": None, "message": str(error)}

    def status(self) -> dict:
        """The scheduler block of GET /api/jobs."""
        return {"on": self.schedules, "environment": self.environment, "onCommit": self.on_commit,
                "paused": bool(self._read_state()["paused"])}

    # ---- state ----------------------------------------------------------------------------------

    def _read_state(self) -> dict:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict) or data.get("version") != 1:
            data = {}
        jobs = data.get("jobs") if isinstance(data.get("jobs"), dict) else {}
        state: dict = {"version": 1, "last_tick": data.get("last_tick") if _time(data.get("last_tick")) else None,
                       "paused": data.get("paused") is True,
                       "jobs": {name: dict(entry) for name, entry in jobs.items()
                                if isinstance(name, str) and isinstance(entry, dict)}}
        commit = data.get("commit")
        if isinstance(commit, dict) and isinstance(commit.get("branch"), str) and isinstance(commit.get("sha"), str):
            state["commit"] = {"branch": commit["branch"], "sha": commit["sha"]}
        return state

    @contextmanager
    def _state(self) -> Iterator[dict]:
        """data/schedule.json, read and written back under its lock, so `ml dev`
        and `ml schedule` on one project never fire one time twice. Taken before
        _lock, never inside it: tick() queues runs while it holds this."""
        with self._state_lock, oscompat.lock(self.project.data / STATE_LOCK, timeout=10):
            state = self._read_state()
            before = json.dumps(state, sort_keys=True)
            yield state
            if json.dumps(state, sort_keys=True) != before:
                _write_json(self.state_path, state)

    def _note_runs(self, runs: list[LocalRun]) -> None:
        if not runs:
            return
        with self._state() as state:
            for run in runs:
                state["jobs"].setdefault(run.job, {})["last_run"] = run.id

    # ---- triggers -------------------------------------------------------------------------------

    def tick(self, now: datetime) -> list[LocalRun]:
        """Queues a run for each job with a fire time after the last tick, up to
        `now`: one run, for the latest, however many passed (3.8.3). The first tick
        a project ever has only starts the clock. Testable with any clock."""
        from .jobs import due

        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise ValueError("now must be a datetime with a time zone, like datetime.now(timezone.utc).")
        self._refresh_jobs()
        queued: list[LocalRun] = []
        with self._state() as state:
            last = _time(state["last_tick"])
            if last is not None and not state["paused"]:
                for job in self._scheduled():
                    entry = state["jobs"].get(job.name, {})
                    since = max(t for t in (last, _time(entry.get("last_fire"))) if t is not None)
                    fires = due(job, since, now)
                    if fires:
                        run = self._enqueue(job, "schedule", scheduled_for=fires[-1])
                        state["jobs"][job.name] = {**entry, "last_fire": _iso(fires[-1]), "last_run": run.id}
                        queued.append(run)
            state["last_tick"] = _iso(now)
        return queued

    def startup(self, now: datetime) -> list[LocalRun]:
        """What start() does first. With catch_up, queues once each job whose
        latest fire time passed since the last tick data/schedule.json records,
        for that time; without it, those fires are forgotten: start-up never runs
        anything (D24.2)."""
        from .jobs import due

        self._refresh_jobs()
        queued: list[LocalRun] = []
        with self._state() as state:
            last = _time(state["last_tick"])
            if self.catch_up and not state["paused"]:
                for job in self._scheduled():
                    entry = state["jobs"].get(job.name, {})
                    known = [t for t in (last, _time(entry.get("last_fire"))) if t is not None]
                    fires = due(job, max(known), now) if known else []
                    if fires:
                        missed = _day_and_time(fires[-1], job.timezone)
                        run = self._enqueue(job, "schedule", scheduled_for=fires[-1], note=f"catch-up: missed {missed}")
                        state["jobs"][job.name] = {**entry, "last_fire": _iso(fires[-1]), "last_run": run.id}
                        queued.append(run)
            state["last_tick"] = _iso(now)
        return queued

    def poll_commit(self) -> list[LocalRun]:
        """--on-commit: queues the on_push jobs when the checked-out branch has a
        new commit since the last look. Switching branches, a detached HEAD, and a
        rebase, merge or checkout in progress queue nothing. The last commit seen
        is kept in data/schedule.json, so `ml schedule --once` sees commits made
        between two of its runs."""
        head = git_head(self.project.root)
        if head is None or head.busy or head.branch is None or head.sha is None:
            return []
        with self._lock:
            last = self._commit
        if last is None:
            saved = self._read_state().get("commit")
            last = (saved["branch"], saved["sha"]) if saved else None
        seen = (head.branch, head.sha)
        queued: list[LocalRun] = []
        if last is not None and last != seen and last[0] == head.branch:
            self._refresh_jobs()
            for job in self._pushed():
                queued.append(self._enqueue(job, "commit", note=f"commit {head.sha[:7]} on {head.branch}"))
        with self._lock:
            self._commit = seen
        if last != seen or queued:
            with self._state() as state:
                state["commit"] = {"branch": head.branch, "sha": head.sha}
                for run in queued:
                    state["jobs"].setdefault(run.job, {})["last_run"] = run.id
        return queued

    def run_now(self, job: str) -> LocalRun:
        """Queues a run of the job by hand (Run now), with or without schedules."""
        self._refresh_jobs()
        found = next((j for j in self._applying() if j.name == job), None)
        if found is None:
            raise self._unknown(job)
        run = self._enqueue(found, "manual", note="Run now")
        self._note_runs([run])
        return run

    def _unknown(self, name: str) -> ProjectError:
        with self._lock:
            jobs, error = self._jobs_file, self._jobs_error
        if jobs is None:
            return error or UnknownJob("There's no jobs.yml to run jobs from.")
        if name in jobs.jobs and jobs.jobs[name].environments:
            return UnknownJob(self._elsewhere_message(name, jobs.jobs[name].environments))
        if jobs.implicit:
            return UnknownJob(f"No job named {name}: there's no jobs.yml, so the one job is build (ml build).")
        return UnknownJob(f"No job named {name} in jobs.yml.{suggestion(name, [j.name for j in self._applying()])}")

    def _elsewhere_message(self, name: str, places: tuple[str, ...]) -> str:
        return (f"{name} runs only in {', '.join(places)}, not in {self.environment}. "
                f"To run it here, start ml with --environment {places[0]}.")

    def pause(self, paused: bool) -> None:
        """Pauses or resumes the schedules (POST /api/jobs/schedules). Resuming
        never runs what came due while they were paused (3.8.3)."""
        with self._state() as state:
            changed = state["paused"] != bool(paused)
            state["paused"] = bool(paused)
            if changed:
                state["last_tick"] = _iso(self.clock())
        if changed:
            self._line(f"schedules {'paused' if paused else 'resumed'} on the Jobs page")

    # ---- the queue ------------------------------------------------------------------------------

    def _new_id(self, name: str, now: datetime) -> str:
        base = f"{now.astimezone(_UTC):%Y%m%d-%H%M%S}-{name}"
        candidate, number = base, 1
        while candidate in self._issued or (self.folder / f"{candidate}.json").exists() \
                or (self.folder / f"{candidate}.log").exists():
            number += 1
            candidate = f"{base}-{number}"
        self._issued.add(candidate)
        return candidate

    def _enqueue(self, job: Job, trigger: Trigger, scheduled_for: datetime | None = None,
                 note: str | None = None) -> LocalRun:
        replaced: list[LocalRun] = []
        with self._lock:
            now = self.clock()
            run_id = self._new_id(job.name, now)
            run = LocalRun(id=run_id, job=job.name, trigger=trigger, scheduled_for=scheduled_for, status="queued",
                           started_at=None, finished_at=None, steps=[],
                           log=self.folder / f"{run_id}.log", note=note, queued_at=now)
            replaced = [old for old in self._queue if old.job == job.name]  # 3.6.4: the newer replaces it
            for old in replaced:
                self._queue.remove(old)
            self._queue.append(run)
            self._mine[run.id] = run
            if len(self._mine) > 2 * KEEP_RUNS:  # the oldest that ended: data/logs/runs keeps them
                for old_id in [r.id for r in sorted(self._mine.values(), key=_order)
                               if r.status in FINISHED][: len(self._mine) - 2 * KEEP_RUNS]:
                    del self._mine[old_id]
            self._controls[run.id] = _Control(job=job)
            with _LIVE_LOCK:
                _LIVE[(str(self.folder), run.id)] = self
            self._emit("job-queued", run)  # before the queue can take it: the page hears queued, then started
            self._changed.notify_all()
        for old in replaced:
            self._end(old, "canceled", "canceled: a newer run replaced it", say=False)
        self._save(run)
        return run

    def _next(self, forever: bool) -> LocalRun | None:
        """The run to handle next: the head of the queue, once a waiting run's
        next try is due. None when stopping, or (forever off) when nothing is queued."""
        with self._lock:
            while not self._stopping.is_set():
                if self._queue:
                    head = self._queue[0]
                    control = self._controls.get(head.id)
                    wait = control.retry_at - time.monotonic() if control and head.status == "waiting" else 0.0
                    if wait <= 0:
                        return head
                    self._changed.wait(min(wait, 1.0))
                    continue
                if not forever:
                    return None
                self._changed.wait(1.0)
        return None

    def run_queue(self) -> list[LocalRun]:
        """Runs what is queued, one at a time in this thread, until nothing is
        left (the jobs that run after them too), and returns the runs that ended.
        `ml schedule --once` uses it; start() runs the queue on its own thread."""
        with self._lock:
            if self._draining or any(t.is_alive() for t in self._threads):
                raise RuntimeError("This scheduler's queue is already running.")
            self._draining = True
        ended: list[LocalRun] = []
        try:
            while True:
                run = self._next(forever=False)
                if run is None:
                    return ended
                self._attempt(run)
                if run.status in FINISHED and run not in ended:
                    ended.append(run)
        finally:
            with self._lock:
                self._draining = False

    def _work(self) -> None:
        while not self._stopping.is_set():
            run = self._next(forever=True)
            if run is None:
                continue
            try:
                self._attempt(run)
            except Exception as error:  # noqa: BLE001 - a bug in ml: said, and the scheduler keeps going
                import traceback

                traceback.print_exception(error)
                if run.status in ACTIVE:
                    self._end(run, "failed", "failed: ml hit a problem running it (the terminal has the details)")

    def _attempt(self, run: LocalRun) -> None:
        holder = self._lock_holder()
        if holder is not None:
            self._wait(run, holder)
            return
        self._execute(run)

    def _lock_holder(self) -> str | None:
        """None when the project lock is free; otherwise the command holding it
        ("ml build"), or "" when it doesn't say."""
        from .lock import holder, lock_path

        path = lock_path(self.project)
        if not path.exists():
            return None
        try:
            handle = open(path, "a+", encoding="utf-8")
        except OSError:
            return None
        try:
            if oscompat.lock_exclusive(handle.fileno()):
                oscompat.unlock(handle.fileno())
                return None
        finally:
            handle.close()
        info = holder(path) or {}
        return str(info.get("command") or "")

    def _wait(self, run: LocalRun, holder: str) -> None:
        """A busy project: the run waits at the head of the queue, tries again
        every RETRY_SECONDS, and is skipped BUSY_SECONDS after it first waited."""
        with self._lock:
            control = self._controls.get(run.id)
            if control is None or run.status not in ("queued", "waiting") or run not in self._queue:
                return
            now = time.monotonic()
            first = control.waiting_since is None
            if first:
                control.waiting_since = now
            skip = not first and now - control.waiting_since >= BUSY_SECONDS
            changed = not skip and run.status != "waiting"
            if changed:
                who = f"{holder} is running in another terminal" if holder else "another ml command is running"
                run.status = "waiting"
                run.summary = f"waiting: {who} (trying again every {RETRY_SECONDS:g} s)"
                self._emit("job-queued", run)  # still queued, now waiting; a Cancel can't come in between
            control.retry_at = now + RETRY_SECONDS
            self._changed.notify_all()
        if skip:
            self._end(run, "skipped", "skipped: the project was busy")
            return
        if changed:
            self._save(run)
        if first:
            self._line(f"job {run.job} {run.summary}")

    # ---- running one --------------------------------------------------------------------------

    def _timeout(self, job: Job) -> float:
        """Seconds a run of the job may take (its timeout:)."""
        return job.timeout_minutes * 60.0

    def _build_stamp(self) -> tuple:
        """When the builds the page reads last changed: data/build.json and each target's."""
        data = self.project.data
        found = []
        for path in [data / "build.json", *sorted(data.glob("targets/*/build.json")),
                     *sorted(data.glob("targets/*/sync.json"))]:
            try:
                info = path.stat()
            except OSError:
                continue
            found.append((path.as_posix(), info.st_mtime_ns, info.st_size))
        return tuple(found)

    def _started_why(self, run: LocalRun, job: Job) -> str:
        """Run now, after daily, commit 9f8e7d6 on main, catch-up: missed …, or
        schedule (with the time it was due when it starts a minute or more late)."""
        if run.trigger == "manual":
            return "Run now"
        if run.note:
            return run.note
        if run.scheduled_for is not None and run.started_at is not None \
                and (run.started_at - run.scheduled_for).total_seconds() >= 60:
            return f"schedule, due {_day_and_time(run.scheduled_for, job.timezone, run.started_at)}"
        return "schedule"

    def _execute(self, run: LocalRun) -> None:
        self._refresh_jobs()
        latest = next((j for j in self._applying() if j.name == run.job), None)
        with self._lock:  # claimed: from here a Cancel stops the child instead of dropping the run
            control = self._controls.get(run.id)
            if run not in self._queue or self._stopping.is_set():
                return
            self._queue.remove(run)
            if control is None:  # every queued run has one; never let the queue spin on one that hasn't
                return
            if latest is not None:
                control.job = latest
            job = control.job
            control.lines, control.tail = [], deque(maxlen=40)  # a try before this one (a busy project) said its own
            self._active = run
            run.status, run.started_at, run.summary = "running", self.clock(), None
        before = self._build_stamp()
        env = {**os.environ, "PYTHONUNBUFFERED": "1"}
        if self.target:
            env["ML_TARGET"] = self.target
        argv = [sys.executable, "-m", "metric_layer", "run", run.job, "--events", str(run.events)]
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            run.events.unlink(missing_ok=True)  # an earlier try's
            log = open(run.log, "wb")
        except OSError as error:
            self._end(run, "failed", f"failed: its log can't be written ({error.strerror or error})")
            return
        try:
            process = subprocess.Popen(argv, cwd=str(self.project.root), env=oscompat.child_env(env),
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       **oscompat.popen_kwargs())
        except OSError as error:
            log.close()
            self._end(run, "failed", f"failed: ml couldn't start it ({error.strerror or error})")
            return
        control.process = process
        self._save(run)
        self._line(f"job {run.job} started ({self._started_why(run, job)})")
        self._emit("job-started", run)
        reader = threading.Thread(target=self._copy_output, args=(process, log, control),
                                  name=f"ml job output ({run.id})", daemon=True)
        reader.start()
        began = time.monotonic()
        deadline = began + self._timeout(job)
        tail = _EventsTail(run.events)
        reason: str | None = None
        last_log = began
        try:
            while True:
                try:
                    process.wait(timeout=POLL)
                    break
                except subprocess.TimeoutExpired:
                    pass
                if self._follow(run, tail):
                    self._save(run)
                    self._emit("job-step", run)
                if time.monotonic() - last_log >= LOG_EVERY:
                    self._send_log(run, control)
                    last_log = time.monotonic()
                with self._lock:
                    reason = control.stop
                if reason is None and time.monotonic() >= deadline:
                    reason = control.stop = "timeout"
                if reason is not None:
                    oscompat.terminate_tree(process, grace=control.grace)
                    break
        except KeyboardInterrupt:  # Ctrl+C in this thread (ml schedule --once): stop the child, then say so
            self._abandon(run, process, reader, log, tail, min(control.grace, 2.0), "canceled", "canceled. Stopped.",
                          began)
            raise
        except Exception:  # a bug in ml: the child doesn't outlive it
            self._abandon(run, process, reader, log, tail, control.grace, "failed",
                          "failed: ml hit a problem running it (the terminal has the details)", began)
            raise
        process.wait()
        reader.join(timeout=10)
        log.close()
        if self._follow(run, tail):  # what the child said after the last look (a quick job: all of it)
            self._emit("job-step", run)
        self._send_log(run, control)
        seconds = time.monotonic() - began
        self._finish(run, job, process.returncode, reason, tail, control, seconds, before)

    def _abandon(self, run: LocalRun, process: subprocess.Popen, reader: threading.Thread, log, tail: _EventsTail,
                 grace: float, status: Status, summary: str, began: float) -> None:
        """Stops the child and everything it started, and records how the run ended."""
        oscompat.terminate_tree(process, grace=grace)
        reader.join(timeout=5)
        log.close()
        self._follow(run, tail)
        self._end(run, status, summary, seconds=round(time.monotonic() - began, 1))

    def _finish(self, run: LocalRun, job: Job, code: int | None, reason: str | None, tail: _EventsTail,
                control: _Control, seconds: float, before: tuple) -> None:
        started = any(e.get("event") == "job_started" for e in tail.events)
        finished = next((e for e in reversed(tail.events) if e.get("event") == "job_finished"), None)
        wall = round(seconds, 1)
        # The job's own time, as ml run's log and its job_finished event say it; else from its start to its end.
        took = _number(finished.get("seconds")) if finished is not None else None
        took = round(took, 1) if took is not None else wall
        if reason == "timeout":
            self._end(run, "timed_out", f"timed_out after {job.timeout_minutes}m, and was stopped", seconds=wall)
            return
        if reason in ("stop", "cancel"):
            self._end(run, "canceled", "canceled. Stopped." if reason == "stop" else "canceled", seconds=wall)
            return
        if code == 0:  # ml run exits 0 only when every step passed
            reloaded = self.publish is not None and self._build_stamp() != before
            self._end(run, "succeeded", f"passed in {took:.1f} s", outcome="reloaded" if reloaded else "",
                      seconds=took)
            return
        with self._lock:
            said = "\n".join(control.tail)
        if not started and code == 1 and BUSY.search(said):  # the lock was taken after our look: wait, as above
            from .lock import holder, lock_path

            who = (holder(lock_path(self.project)) or {}).get("command")
            if not who:
                match = re.search(r"^\s*(.+?) is running in this project", said, re.M)
                who = match.group(1) if match else ""
            with self._lock:
                stop = control.stop  # a Cancel or Ctrl+C that came after the child ended: it wins over waiting
                if stop is None:
                    self._active = None
                    self._ended_at = time.monotonic()
                    run.status, run.started_at = "queued", None
                    run.steps = []
                    self._queue.insert(0, run)
                    self._changed.notify_all()
            if stop is not None:
                self._end(run, "canceled", "canceled. Stopped." if stop == "stop" else "canceled", seconds=wall)
                return
            self._wait(run, str(who))
            return
        where = f"log: {Path(os.path.relpath(run.log, self.project.root)).as_posix()}"
        step = finished.get("failed_step") if finished else None
        if isinstance(step, int):
            listed = next((e.get("steps") for e in tail.events if e.get("event") == "job_started"), None)
            total = len(listed) if isinstance(listed, list) else len(job.steps)
            command = next((s["command"] for s in run.steps if s["index"] == step), "")
            self._end(run, "failed", f"failed at step {step} of {total} ({command}) in {took:.1f} s", outcome=where,
                      seconds=took)
            return
        self._end(run, "failed", f"failed in {took:.1f} s", outcome=where, seconds=took)

    def _follow(self, run: LocalRun, tail: _EventsTail) -> bool:
        changed = False
        for event in tail.read():
            with self._lock:
                changed = _apply(run, event) or changed
        return changed

    def _copy_output(self, process: subprocess.Popen, log, control: _Control) -> None:
        """Copies the child's output into its log (up to LOG_LIMIT) and keeps the
        new lines for job-log events."""
        written, cut = 0, False
        stream = process.stdout
        try:
            while True:
                raw = stream.readline(65536)
                if not raw:
                    break
                if not cut:
                    try:
                        if written + len(raw) > LOG_LIMIT:
                            log.write(LOG_CUT)
                            cut = True
                        else:
                            log.write(raw)
                            written += len(raw)
                        log.flush()
                    except (OSError, ValueError):  # a full disk loses log lines, never the run
                        cut = True
                text = raw.decode("utf-8", "replace").rstrip("\r\n")
                with self._lock:
                    control.lines.append(text[:LINE_CHARACTERS])
                    control.tail.append(text)
        except (OSError, ValueError):
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def _send_log(self, run: LocalRun, control: _Control) -> None:
        with self._lock:
            lines, control.lines = control.lines, []
        if lines and self.publish is not None:
            self._publish("job-log", {"id": run.id, "lines": lines[-LOG_LINES:]})

    def _end(self, run: LocalRun, status: Status, summary: str, *, outcome: str = "", say: bool = True,
             seconds: float | None = None) -> None:
        """A run's last change: saved, said, published; then the jobs that run
        after it queue when it passed, or are named when it didn't. With `seconds`
        (how long it ran), finishedAt is startedAt plus that, in whole seconds."""
        with self._lock:
            run.status, run.summary, run.seconds = status, summary, seconds
            if seconds is not None and run.started_at is not None:
                run.finished_at = run.started_at + _took(seconds)
            else:
                run.finished_at = self.clock()
            for step in run.steps:
                if step["status"] == "running":
                    step["status"] = status if status in ("canceled", "timed_out") else \
                        "succeeded" if status == "succeeded" else "failed"
            if self._active is run:
                self._active = None
                self._ended_at = time.monotonic()
            if run in self._queue:
                self._queue.remove(run)
            self._controls.pop(run.id, None)
            self._changed.notify_all()
        self._save(run)
        with _LIVE_LOCK:  # only now: a reader that finds it no longer live finds its last record too
            _LIVE.pop((str(self.folder), run.id), None)
        self._prune()
        if say:
            self._line(f"job {run.job} {summary}" + (f"   {outcome}" if outcome else ""))
        self._emit("job-finished", run)
        later = self._downstream(run.job)
        if status == "succeeded" and not self._stopping.is_set():
            self._note_runs([self._enqueue(job, "after", note=f"after {run.job}") for job in later])
        elif say and status in ("failed", "timed_out", "skipped"):
            for job in later:
                self.say(f"{CONTINUATION}{job.name} didn't start: it runs after {run.job} passes.")

    # ---- runs on disk ---------------------------------------------------------------------------

    def _save(self, run: LocalRun) -> None:
        """Writes the run's record: a snapshot taken under _lock, written under
        _save_lock alone (it never holds both), unless a newer snapshot of the run
        was written first."""
        with self._lock:
            self._saves += 1
            number, data = self._saves, _to_file(run)
        problem = None
        with self._save_lock:
            if number > self._written.get(run.id, 0):
                try:
                    _write_json(self.folder / f"{run.id}.json", data)
                    self._written[run.id] = number
                except OSError as error:
                    problem = f"data/logs/runs can't be written ({error.strerror or error})"
        if problem:
            self._problem(problem)

    def _disk_runs(self) -> dict[str, LocalRun]:
        found: dict[str, LocalRun] = {}
        try:
            paths = sorted(self.folder.glob("*.json"))
        except OSError:
            return found
        for path in paths:
            try:
                loaded = _from_file(json.loads(path.read_text(encoding="utf-8")), self.folder)
            except (OSError, ValueError):
                continue
            if loaded is None or loaded[0].id != path.stem:
                continue
            run, pid = loaded
            if run.status in ACTIVE and not self._alive(run, pid):
                run = self._recover(run)
            found[run.id] = run
        return found

    def _alive(self, run: LocalRun, pid: int | None) -> bool:
        """Whether some scheduler still handles this run: one in this process, or
        a process that is still running (ml schedule in another terminal)."""
        with _LIVE_LOCK:
            if (str(self.folder), run.id) in _LIVE:
                return True
        return pid is not None and pid != os.getpid() and oscompat.running(pid)

    def _recover(self, run: LocalRun) -> LocalRun:
        """A run whose scheduler stopped without recording its end (killed): its
        events say how it ended, or it is recorded as canceled. Its record is read
        again first, and one that has ended since is left as it is."""
        try:
            again = _from_file(json.loads((self.folder / f"{run.id}.json").read_text(encoding="utf-8")), self.folder)
        except (OSError, ValueError):
            return run
        if again is None or again[0].id != run.id:
            return run
        run = again[0]
        if run.status not in ACTIVE:
            return run
        tail = _EventsTail(run.events)
        tail.read()
        for event in tail.events:
            _apply(run, event)
        finished = next((e for e in reversed(tail.events) if e.get("event") == "job_finished"), None)
        took = _number(finished.get("seconds")) if finished is not None else None
        took = round(took, 1) if took is not None else None
        if finished is not None and finished.get("ok") is True:
            status, summary = "succeeded", "passed"
        elif finished is not None:
            status, summary = "failed", "failed"
            step = finished.get("failed_step")
            listed = next((e.get("steps") for e in tail.events if e.get("event") == "job_started"), None)
            if isinstance(step, int) and isinstance(listed, list) and 1 <= step <= len(listed):
                summary = f"failed at step {step} of {len(listed)} ({listed[step - 1]})"
        else:
            status, summary, took = "canceled", "canceled: ml stopped before it finished", None
        if took is not None:
            summary += f" in {took:.1f} s"
        run.status, run.summary, run.seconds = status, summary, took
        if took is not None and run.started_at is not None:
            run.finished_at = run.started_at + _took(took)
        else:
            run.finished_at = run.finished_at or run.started_at or run.queued_at
        for step in run.steps:
            if step["status"] == "running":
                step["status"] = "canceled" if status == "canceled" else "failed"
        try:
            _write_json(self.folder / f"{run.id}.json", {**_to_file(run), "pid": None})
        except OSError:
            pass
        return run

    def _prune(self) -> None:
        """Keeps the newest KEEP_RUNS runs, never one still queued or running."""
        try:
            runs = self._disk_runs()
        except OSError:
            return
        ordered = sorted(runs.values(), key=_order)
        for run in ordered[:-KEEP_RUNS] if len(ordered) > KEEP_RUNS else []:
            if run.status in ACTIVE:
                continue
            run_id = run.id
            for suffix in (".json", ".log", ".events.jsonl"):
                try:
                    (self.folder / f"{run_id}{suffix}").unlink(missing_ok=True)
                except OSError:
                    pass
            with self._lock:
                self._mine.pop(run_id, None)
            with self._save_lock:
                self._written.pop(run_id, None)

    def runs(self, limit: int = 20) -> list[LocalRun]:
        """The newest runs first: what data/logs/runs records (runs ml schedule made
        in another terminal too), with this scheduler's own runs as they are now."""
        found = self._disk_runs()
        with self._lock:
            found.update(self._mine)
        ordered = sorted(found.values(), key=_order, reverse=True)
        return ordered[: max(0, limit)]

    def snapshot(self, run: LocalRun) -> dict:
        """The run's JSON for the page, read at one moment (the queue may be changing it)."""
        with self._lock:
            return run.as_json()

    def run(self, run_id: str) -> LocalRun:
        """One run by its id (UnknownRun when there's none): this scheduler's own as
        it is now, even before its last record reaches the disk."""
        with self._lock:
            mine = self._mine.get(run_id) if isinstance(run_id, str) else None
        if mine is not None:
            return mine
        found = self._disk_runs().get(run_id) if isinstance(run_id, str) else None
        if found is None:
            raise UnknownRun(f"There's no run {str(run_id)[:80]}. ml keeps the newest {KEEP_RUNS} runs.")
        return found

    def log_text(self, run_id: str) -> str:
        """What the run printed so far ("" before it starts)."""
        run = self.run(run_id)
        try:
            with open(run.log, "rb") as handle:
                data = handle.read(LOG_LIMIT + len(LOG_CUT) + 1024)
        except OSError:
            return ""
        return data.decode("utf-8", "replace")

    # ---- cancel, start and stop ----------------------------------------------------------------

    def cancel(self, run_id: str) -> LocalRun:
        """Cancels a queued or waiting run at once, or stops a running one (its
        whole process tree) and waits for that, up to CANCEL_WAIT seconds. A run
        that has ended comes back as it is."""
        with self._lock:
            mine, deadline = self._mine.get(run_id), time.monotonic() + CANCEL_WAIT
            while True:
                run = next((r for r in [*self._queue, *([self._active] if self._active else [])] if r.id == run_id), None)
                if run is not None or mine is None or mine.status not in ACTIVE or time.monotonic() >= deadline:
                    break
                self._changed.wait(0.1)  # out of the queue a moment ago: a newer run replaces it, or it starts
            if run is not None and run in self._queue and run is not self._active:
                self._queue.remove(run)
                queued = True
            elif run is not None:
                control = self._controls.get(run.id)
                if control is not None and control.stop is None:
                    control.stop = "cancel"
                queued = False
            self._changed.notify_all()
        if run is None:
            found = self.run(run_id)
            if found.status in ACTIVE:
                raise ProjectError(f"ml schedule runs {found.job} in another terminal. Stop it there with Ctrl+C.")
            return found
        if queued:
            self._end(run, "canceled", "canceled", say=False)
            return run
        deadline = time.monotonic() + CANCEL_WAIT
        with self._lock:
            while run.status == "running" and time.monotonic() < deadline:
                self._changed.wait(0.1)
        return run

    def start(self) -> None:
        """Starts the scheduler's threads: one runs the queue (Run now works
        without schedules), and with schedules or on_commit one wakes at each
        minute boundary, and every COMMIT_POLL seconds for commits."""
        with self._lock:
            if any(thread.is_alive() for thread in self._threads):
                return
            self._stopping.clear()
        if self.on_commit:
            head = git_head(self.project.root)
            if head is None:
                raise ProjectError(NOT_A_REPOSITORY.format(name=self.project.name))
        self._refresh_jobs()
        if self.schedules:
            self.startup(self.clock())
        if self.on_commit:
            head = git_head(self.project.root)
            if head is not None and head.branch and head.sha and not head.busy:
                with self._lock:
                    self._commit = (head.branch, head.sha)
                with self._state() as state:
                    state["commit"] = {"branch": head.branch, "sha": head.sha}
        threads = [threading.Thread(target=self._work, name=f"ml jobs ({self.project.name})", daemon=True)]
        if self.schedules or self.on_commit:
            threads.append(threading.Thread(target=self._clock_loop, name=f"ml schedules ({self.project.name})",
                                            daemon=True))
        with self._lock:
            self._threads = threads
        for thread in threads:
            thread.start()

    def _clock_loop(self) -> None:
        last_minute = None
        next_commit = 0.0
        while not self._stopping.is_set():
            now = self.clock()
            minute = now.replace(second=0, microsecond=0)
            if self.schedules and minute != last_minute:
                last_minute = minute
                self._guarded(self.tick, now)
            if self.on_commit and time.monotonic() >= next_commit:
                next_commit = time.monotonic() + COMMIT_POLL
                self._guarded(self.poll_commit)
            to_minute = 60.0 - now.second - now.microsecond / 1e6
            self._stopping.wait(max(0.05, min(to_minute, COMMIT_POLL if self.on_commit else WAKE)))

    def _guarded(self, function: Callable, *args: Any) -> None:
        try:
            function(*args)
        except (ProjectError, OSError) as error:  # a project problem: said once, then tried again each time
            self._problem(str(error).split("\n")[0])
        except Exception as error:  # noqa: BLE001 - a bug in ml: printed, and the clock keeps going
            import traceback

            traceback.print_exception(error)

    def stop(self, timeout: float = 15) -> None:
        """Stops the threads: a running job is stopped with its whole process tree
        and recorded canceled ("canceled. Stopped."), queued runs are canceled,
        and the state is written."""
        self._stopping.set()
        with self._lock:
            queued, self._queue = list(self._queue), []
            active = self._active
            if active is not None:
                control = self._controls.get(active.id)
                if control is not None and control.stop is None:
                    control.stop = "stop"
                    control.grace = max(0.0, min(GRACE, timeout - 0.5))
            self._changed.notify_all()
            threads = list(self._threads)
        for run in queued:
            self._end(run, "canceled", "canceled. Stopped.", say=False)
        deadline = time.monotonic() + max(timeout, 0)
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        if self.schedules and threads:
            try:
                with self._state() as state:
                    state["last_tick"] = _iso(self.clock())
            except (ProjectError, OSError):
                pass

    def running(self, within: float = 0.0) -> bool:
        """Whether a run is running, or ended less than `within` seconds ago."""
        with self._lock:
            return self._active is not None or time.monotonic() - self._ended_at < within

    # ---- what people see ------------------------------------------------------------------------

    def _line(self, text: str) -> None:
        moment = self.clock().astimezone(self.here)
        self.say(f"{moment:%H:%M:%S}  {text}")

    def _problem(self, text: str) -> None:
        if text not in self._problems:
            self._problems.add(text)
            self._line(f"schedules hit a problem: {text}")

    def _emit(self, event: str, run: LocalRun) -> None:
        if self.publish is None:
            return
        with self._lock:
            data = {"run": run.as_json()}
        self._publish(event, data)

    def _publish(self, event: str, data: dict) -> None:
        try:
            self.publish(event, data)  # type: ignore[misc]
        except Exception:  # noqa: BLE001 - a page that can't be told never stops a run
            pass

    def scheduled_count(self) -> int:
        """How many of this environment's jobs have a schedule."""
        self._refresh_jobs()
        return len(self._scheduled())

    def entries(self, now: datetime | None = None) -> list[tuple[str, str]]:
        """The start-up lines' entries: with schedules, each scheduled job with its
        next run in the job's zone and this computer's; with on_commit, each push job."""
        from .jobs import next_runs

        self._refresh_jobs()
        now = now or self.clock()
        found: list[tuple[str, str]] = []
        if self.schedules:
            for job in self._scheduled():
                text = " and ".join(describe_schedule(s, job.timezone) for s in job.schedules)
                upcoming = next_runs(job, now, 1)
                if upcoming:
                    text += f" · next {_day_and_time(upcoming[0], job.timezone, now)}"
                    text += _here(upcoming[0], job.timezone, self.here)
                found.append((job.name, text))
        if self.on_commit:
            head = git_head(self.project.root)
            branch = head.branch if head is not None and head.branch else None
            where = f"on {branch}" if branch else "on the checked-out branch"
            found += [(job.name, f"on each new commit {where}") for job in self._pushed()]
        return found

    def mistake(self) -> str | None:
        """jobs.yml's mistake in one line, when there are no good jobs to run instead."""
        error = self.jobs_error()
        with self._lock:
            if error is None or self._jobs_file is not None:
                return None
        first = (error["message"].splitlines() or [""])[0]
        return f"{error['file']}, line {error['line']}: {first}" if error["line"] else first

    def header(self, now: datetime | None = None) -> list[str]:
        """`ml schedule`'s Schedules lines."""
        mistake = self.mistake()
        if mistake:
            return schedule_block([("", mistake)])
        entries = self.entries(now)
        if not entries:
            where = "" if self.environment == "local" else f" in {self.environment}"
            return schedule_block([("", f"none · no job has a schedule{where}.")])
        return schedule_block(entries)


# ---- `ml schedule` ---------------------------------------------------------------------------------


def _project(args) -> Project:
    from .project import find_project

    folder = getattr(args, "project", None)
    if folder:
        path = Path(folder).expanduser()
        if not path.is_dir():
            raise ProjectError(f"--project {folder}: there's no such folder.")
        return find_project(path)
    return find_project()


def _printer(line: str) -> None:
    print(f"  {line}" if line else "", flush=True)


def _stop_on_term() -> dict:
    """SIGTERM (and Ctrl+Break on Windows) stop ml schedule as Ctrl+C does, so a
    service manager's stop records the running job canceled."""
    if threading.current_thread() is not threading.main_thread():
        return {}

    def stop(sig, frame):
        raise KeyboardInterrupt

    signals = [signal.SIGTERM] + ([signal.SIGBREAK] if hasattr(signal, "SIGBREAK") else [])  # SIGBREAK: Windows
    return {sig: signal.signal(sig, stop) for sig in signals}


def run(args: Any) -> None:
    """`ml schedule [--project PATH] [--environment NAME] [--on-commit] [--catch-up] [--once]`."""
    project = _project(args)
    environment = environment_name(getattr(args, "environment", None))
    scheduler = Scheduler(project, environment, on_commit=bool(getattr(args, "on_commit", False)),
                          catch_up=bool(getattr(args, "catch_up", False)), say=_printer)
    before = _stop_on_term()
    try:
        if getattr(args, "once", False):
            _once(scheduler)
        else:
            _forever(scheduler, project, environment)
    finally:
        for sig, handler in before.items():
            if handler is not None:
                signal.signal(sig, handler)


def _once(scheduler: Scheduler) -> None:
    """--once: what came due since the last tick, and the jobs after them; exit
    1 when a run didn't pass."""
    if scheduler.on_commit and git_dir(scheduler.project.root) is None:
        raise ProjectError(NOT_A_REPOSITORY.format(name=scheduler.project.name))
    paused = scheduler.status()["paused"]
    queued = scheduler.tick(scheduler.clock())
    if scheduler.mistake():  # nothing can run: say why, and exit 1 so cron or Task Scheduler says so too
        raise scheduler._jobs_error  # type: ignore[misc]
    if scheduler.on_commit:
        queued += scheduler.poll_commit()
    if not queued:
        print("\n  Schedules are paused on the Jobs page, so nothing ran.\n" if paused else "\n  Nothing was due.\n",
              flush=True)
        return
    print("", flush=True)
    try:
        ended = scheduler.run_queue()
    except KeyboardInterrupt:
        scheduler.stop()
        raise
    print("", flush=True)
    if any(run.status != "succeeded" for run in ended):
        raise SystemExit(1)


def _forever(scheduler: Scheduler, project: Project, environment: str) -> None:
    label = project.target().label
    where = "" if environment == "local" else f" · environment {environment}"
    lines = ["", f"  ml schedule · {project.name} ({label}){where}", ""]
    lines += scheduler.header()
    lines += ["", "  Ctrl+C stops.", ""]
    print("\n".join(lines), flush=True)
    try:
        scheduler.start()
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        scheduler.stop()
        raise
