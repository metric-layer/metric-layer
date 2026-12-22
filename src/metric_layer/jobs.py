"""jobs.yml, `ml run` and `ml jobs` (P5-jobs, contract 2.3; P5-jobs-11, Part 11's
11.3.1, D27.2, D29.7 and D31, and Part 12's 12.5.3).

A job is a list of ml steps (ingest, build, test, freshness, snapshot, export, dbt and
dbt-cloud sync) and its triggers: a push, a pull request, cron schedules in a time
zone, or `after` another job. The cloud reads jobs.yml with `parse_jobs`, picks jobs
with `jobs_for` and `jobs_for_pull_request`, decides what a run restores and
publishes with `effects`, and computes fire times with `next_runs` and `due` (reports
use `next_fire` and `due_fires`, the same arithmetic). Its runner runs a job's
snapshot with `ml run --job-file`, so a laptop and the cloud run the same steps with
the same messages: one parser decides, never string matching.

The cloud imports this module in its webhook and scheduler paths, so it imports no
engine code, starts no thread and reads no file at import (rule 12 of 2.0), and
parsing a file or computing fire times never loads MetricFlow, DuckDB or pandas.

`ml run` exits 2, through UsageError, for an unknown job, an invalid jobs.yml or
job file, or a --from-step out of range, so the cloud's runner can tell "this
commit can't run this job" from "a step failed" (rule 8).

Fire times. Cron texts have five fields and the usual cron rules: a day matches
when both its day of the month and its day of the week do, except that when
neither field starts with `*`, either may match. Times are wall-clock times in the
job's zone, mapped to instants like this (2.3, "Daylight saving"):

- a time the clocks skip (spring forward) runs at the next valid minute, the
  moment the clocks jump (01:30 on 29 Mar 2026 in London runs at 02:00 BST);
- a time that happens twice (fall back) runs once, at its first pass, when the
  schedule fires at most once an hour; a schedule that fires more often follows
  elapsed time, so the repeated hour gets its runs too.

The rule looks at the clock only, never at earlier answers, so `next_runs` and
`due` agree wherever a window starts. Every datetime they return is aware and in
UTC: two times in one zone compare by their wall clock in Python, so the two
passes of 01:30 would compare equal.
"""

from __future__ import annotations

import argparse
import difflib
import heapq
import json
import re
import shlex
import sys
import time
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator, Sequence

import yaml

from .files import (
    ALIASES_REFUSED,
    LINE_BREAKS,
    FileError,
    LineLoader,
    ProjectError,
    UsageError,
    items,
    line_of,
    load_yaml,
    suggestion,
    unknown_setting,
)

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target

__all__ = [
    "Job",
    "JobsFile",
    "JobEffects",
    "parse_jobs",
    "load_jobs",
    "jobs_for",
    "jobs_for_pull_request",
    "implicit_pull_request_job",
    "downstream",
    "effects",
    "next_runs",
    "due",
    "next_fire",
    "due_fires",
    "parse_job_file",
    "parse_step",
    "step_command",
    "check_schedule",
    "is_zone_name",
    "progress",
    "warn",
    "run_job",
]

FILE = "jobs.yml"
JOB_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,39}\Z")
# The cloud's environment names (its environments.slug, 3.2.2): ml checks only their shape.
ENVIRONMENT_NAME = re.compile(r"^[a-z]([a-z0-9-]{0,30}[a-z0-9])?\Z")
# build.SELECTOR (a test keeps them equal): build.py imports the engine, and this module must not.
# No leading "-": dbt would read it as a flag (--exclude=--empty built an empty warehouse).
SELECTOR = re.compile(r"^[A-Za-z0-9_.:+*@/,][A-Za-z0-9_.:+*@/,-]*\Z")
SELECTOR_RULE = "Selectors use letters, digits and _ . : + * @ / , - (not first)"
MAX_SELECTORS = 20
MAX_STEPS = 10
MAX_SCHEDULES = 20
MIN_MINUTES = 15  # between two runs of a job's schedules
HOURLY = 60  # a schedule whose runs are at least this many minutes apart runs a repeated time once
RETRIES = (0, 3)
TIMEOUT = (1, 60)
DEFAULT_TIMEOUT = 20
MAX_FILE_BYTES = 100 * 1024  # the cloud doesn't read a larger jobs.yml (3.6.1)
TOP_KEYS = ("version", "jobs")
JOB_KEYS = ("title", "steps", "schedule", "timezone", "on_push", "on_pull_request", "after", "environments",
            "retries", "timeout")
JOB_FILE_KEYS = ("name", "title", "steps", "retries", "timeout_minutes")
# The steps jobs.yml allows (2.3, extended by Part 11's 11.3.1 and Part 12's 12.5.3).
STEP_COMMANDS = ("ingest", "build", "test", "freshness", "snapshot", "export", "dbt", "dbt-cloud sync")
STEPS_ARE = "Steps are ml ingest, build, test, freshness, snapshot, export, dbt or dbt-cloud sync."
# What each step may set, by argparse's names for the command's arguments.
STEP_FLAGS = {
    "ingest": ("sources", "full_refresh", "start", "end", "lookback"),
    "build": ("select", "exclude", "test"),
    "test": ("select", "exclude"),
    "freshness": ("sources",),
    "snapshot": ("select", "exclude"),
    "export": ("names",),
    "dbt": ("dbt_command", "dbt_args"),
    "dbt-cloud sync": ("dbt_cloud_command", "timeout", "no_lineage"),
}
STEP_TAKES = {
    "ingest": "source names, --full-refresh, --start, --end and --lookback",
    "build": "--select, --exclude and --test",
    "test": "--select and --exclude",
    "freshness": "source names",
    "snapshot": "--select and --exclude",
    "export": "export names",
    "dbt": "compile, ls, docs generate, parse, debug or run-operation",
    "dbt-cloud sync": "--timeout and --no-lineage",
}
REFUSED_FLAGS = {
    "target": "The target comes from the environment; leave out --target.",
    "bundle": "The cloud bundles each build itself; leave out --bundle.",
    "dev": "--dev is for trying a source on your computer.",
    "keep": "--keep goes with --dev, which is for trying a source on your computer.",
}
# ml commands that are never steps, each with its fix (11.3.1).
REFUSED_COMMANDS = {
    "sync": "The cloud reads ml.lock; run ml sync on your computer and commit ml.lock.",
    "run": f"A step can't run another job. {STEPS_ARE} To run a job after another, give it after:.",
    "bundle": "The cloud bundles each build itself.",
}
RESTORE_REFUSED = "The runner restores builds itself."
# ml dbt: the dbt commands a step may run, and what each takes (D29.5; 11.3.1 allows ls only --select/--exclude).
DBT_COMMANDS = {"compile": ("select", "exclude"), "ls": ("select", "exclude"), "docs generate": (), "parse": (),
                "debug": (), "run-operation": ("args",)}
DBT_REFUSED = {  # D29.5's fixes
    "run": "Use ml build: it builds into a copy and swaps it in, so a failure changes nothing.",
    "build": "Use ml build: it builds into a copy and swaps it in, so a failure changes nothing.",
    "seed": "Use ml build: it builds into a copy and swaps it in, so a failure changes nothing.",
    "snapshot": "Use ml snapshot.",
    "test": "Use ml test.",
    "source": "Use ml freshness.",
    "deps": "ml build runs dbt deps itself when packages change.",
    "retry": "Use ml run --from-step, or Rerun from step in the cloud.",
    "show": "Use ml query, or the Metrics page's SQL view.",
}
DBT_UNAVAILABLE = ("clone", "init", "clean")
MAX_DBT_ARGS = 4096  # bytes of --args JSON
# Names steps pass on: dbt's sources and macros, and D30.2's export names.
DBT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,199}\Z")
MACRO_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,199}(\.[A-Za-z_][A-Za-z0-9_]{0,199})?\Z")
EXPORT_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}\Z")
LOOKBACK = re.compile(r"^([1-9][0-9]{0,3})([dh])\Z")  # D22.2: 1 hour to 90 days
MAX_BACKFILL_DAYS = 3660  # D22.3
SYNC_TIMEOUT = (1, 3600)  # seconds; a job runs at most 60 minutes
SHELL_OPERATORS = frozenset({"&&", "||", "|", "|&", ";", ";;", "&", ">", ">>", "<", "<<", "<<<", "&>", ">&", "2>", "2>>", "2>&1"})
NOTHING_CHANGED = "Nothing was changed."
MAX_STEP_CHARACTERS = 5_000  # room for --args' 4 KB and 40 long selectors; argparse slows down on far longer lines
MAX_STEP_WORDS = 100
# 2.2's source names (the files in ingestion/); a step never passes anything else to ml ingest.
SOURCE_NAME = re.compile(r"^[a-z][a-z0-9_]*\Z")
MAX_SOURCE_NAME = 40
DASHES = frozenset("\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d")  # look like "-", aren't
_HIDDEN = ("Cc", "Cf", "Cs")  # control characters, invisible formatting (bidi, zero-width), lone surrogates


def _unsafe(text: str) -> str | None:
    """The first character text shown to people mustn't hold, as U+XXXX, or None."""
    import unicodedata

    for ch in text:
        if ch != "\t" and unicodedata.category(ch) in _HIDDEN:
            return f"U+{ord(ch):04X}"
    return None


def _shown(value: object) -> str:
    """A value for a message, with control and invisible characters written as \\uXXXX."""
    import unicodedata

    return "".join(f"\\u{ord(ch):04x}" if unicodedata.category(ch) in (*_HIDDEN, "Zl", "Zp") else ch
                   for ch in str(value))


# ---- what jobs.yml holds ---------------------------------------------------------------------


@dataclass(frozen=True)
class Job:
    name: str
    title: str
    steps: tuple[str, ...]  # normalised: "ml ingest exchange_rates --full-refresh"
    schedules: tuple[str, ...]  # cron texts
    timezone: str  # "UTC" by default
    on_push: bool
    after: str | None  # run when this job succeeds (cloud only)
    environments: tuple[str, ...] | None
    retries: int
    timeout_minutes: int
    line: int  # the job's line in jobs.yml; 1 in a job file; 0 for the implicit jobs
    on_pull_request: bool = False  # runs in the cloud's pull-request environments (D27.2)


@dataclass(frozen=True)
class JobsFile:
    jobs: dict[str, Job]
    implicit: bool  # True when jobs.yml is missing


def implicit_jobs() -> JobsFile:
    """What a project without jobs.yml has: `build: {steps: [ml build], on_push: true}`."""
    build = Job("build", "build", ("ml build",), (), "UTC", True, None, None, 0, DEFAULT_TIMEOUT, 0)
    return JobsFile(jobs={"build": build}, implicit=True)


def implicit_pull_request_job() -> Job:
    """The job the cloud runs in a pull-request environment when no job has
    on_pull_request (D27.2): `pull_request: {steps: [ml build]}`."""
    return Job("pull_request", "pull_request", ("ml build",), (), "UTC", False, None, None, 0, DEFAULT_TIMEOUT, 0,
               on_pull_request=True)


def jobs_for(jobs: JobsFile, environment: str) -> list[Job]:
    """The jobs that run in a cloud environment (`environments:`; default all)."""
    return [job for job in jobs.jobs.values() if job.environments is None or environment in job.environments]


def jobs_for_pull_request(jobs: JobsFile, base_environment: str) -> list[Job]:
    """The jobs a pull-request environment runs: those with on_pull_request whose
    `environments:` names the environment the pull request targets (default all).
    When no job in the file has on_pull_request, the implicit pull_request job,
    which equals implicit_pull_request_job() (D27.2)."""
    if not any(job.on_pull_request for job in jobs.jobs.values()):
        return [implicit_pull_request_job()]
    return [job for job in jobs_for(jobs, base_environment) if job.on_pull_request]


def downstream(jobs: JobsFile, name: str, pull_request: bool = False, environment: str | None = None) -> list[Job]:
    """The jobs whose `after` names this job, in file order. With pull_request, the
    chain inside a pull-request environment: only when both jobs have
    on_pull_request (D27.2). With environment, only the jobs `environments:` lets
    run there (for a pull request: the environment it targets)."""
    upstream = jobs.jobs.get(name)
    if pull_request and (upstream is None or not upstream.on_pull_request):
        return []
    return [job for job in jobs.jobs.values()
            if job.after == name and (job.on_pull_request or not pull_request)
            and (environment is None or job.environments is None or environment in job.environments)]


@dataclass(frozen=True)
class JobEffects:
    build_steps: tuple[int, ...]  # 1-based steps that change the build: ml build, ml export, ml dbt-cloud sync
    raw_steps: tuple[int, ...]  # steps that change the raw store: ml ingest, ml snapshot (DuckDB)
    needs_build: bool  # restore the current build before the first step that needs it


# The steps that need the current build before they run (D29.7), by warehouse type.
NEEDS_BUILD = {
    "duckdb": frozenset({"build --select", "test", "snapshot", "dbt compile", "dbt docs generate", "export"}),
    "snowflake": frozenset({"export"}),
    "dbt_cloud": frozenset(),
}


def effects(steps: Sequence[str], warehouse_type: str, from_step: int = 1) -> JobEffects:
    """What a job's steps, from `from_step` on, change and need (D29.7), so the
    runner restores and publishes from the package's reading of the steps, never by
    matching their text. A full ml build before the first step that needs the
    current build removes the need. ValueError for an invalid step."""
    if warehouse_type not in NEEDS_BUILD:
        raise ValueError(f"warehouse_type is duckdb, snowflake or dbt_cloud, not {warehouse_type!r}.")
    steps = list(steps)
    if not 1 <= from_step <= max(len(steps), 1):
        raise ValueError(f"from_step {from_step} is outside the job's {len(steps)} steps.")
    checker = _Steps()
    build_steps: list[int] = []
    raw_steps: list[int] = []
    needs_build, built = False, False
    for index in range(from_step, len(steps) + 1):
        _, args = checker.check(steps[index - 1])
        kind = _kind(args)
        if kind in NEEDS_BUILD[warehouse_type] and not built:
            needs_build = True
        if kind in ("build", "build --select", "export", "dbt-cloud sync"):
            build_steps.append(index)
        if kind == "build":
            built = True
        if kind == "ingest" or (kind == "snapshot" and warehouse_type == "duckdb"):
            raw_steps.append(index)
    return JobEffects(build_steps=tuple(build_steps), raw_steps=tuple(raw_steps), needs_build=needs_build)


def _kind(args: argparse.Namespace) -> str:
    if args.command == "build":
        return "build --select" if args.select or args.exclude else "build"
    if args.command == "dbt":
        return "dbt " + ("docs generate" if args.dbt_command == "docs" else "ls" if args.dbt_command == "list"
                         else args.dbt_command)
    if args.command == "dbt-cloud":
        return "dbt-cloud sync"
    return args.command


# ---- cron ------------------------------------------------------------------------------------


class _CronError(ValueError):
    """Why a cron text isn't valid; parse_jobs puts it after "isn't a valid schedule: "."""


_MONTH_NAMES = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_DAY_NAMES = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
# name, lowest, highest, names, the value of the first name, the range for messages
_FIELDS = (
    ("minute", 0, 59, (), 0, "0 to 59"),
    ("hour", 0, 23, (), 0, "0 to 23"),
    ("day of the month", 1, 31, (), 0, "1 to 31"),
    ("month", 1, 12, _MONTH_NAMES, 1, "1 to 12 or JAN to DEC"),
    ("day of the week", 0, 7, _DAY_NAMES, 0, "0 to 7 or SUN to SAT"),
)
_MACROS = {
    "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *", "@monthly": "0 0 1 * *", "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@hourly": "0 * * * *",
}
_DAYS_IN_MONTH = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)  # February: 29 in leap years
_NUMBER = re.compile(r"[0-9]{1,2}\Z")
_STEP = re.compile(r"[0-9]{1,4}\Z")
_SEARCH_YEARS = 60  # a schedule that runs at all runs again within this many years
_EVERY_WEEKDAY = frozenset(range(7))
_NO_WEEKDAY: frozenset[int] = frozenset()


@lru_cache(maxsize=1)
def _dates() -> tuple[tuple[int, int], ...]:
    """Every (month, day) of a calendar, 29 February included. Over the years each
    of them falls on every weekday, so a schedule runs on some date exactly when it
    runs on some (month, day, weekday)."""
    return tuple((month, day) for month in range(1, 13) for day in range(1, _DAYS_IN_MONTH[month - 1] + 1))


@lru_cache(maxsize=1)
def _next_dates() -> tuple[tuple[tuple[int, int], tuple[int, int]], ...]:
    """Every (date, the next date): 28 February is followed by the 29th or by 1 March."""
    pairs = []
    for month, day in _dates():
        last = _DAYS_IN_MONTH[month - 1]
        if day < last:
            pairs.append(((month, day), (month, day + 1)))
        if day == last or (month == 2 and day == 28):
            pairs.append(((month, day), (month % 12 + 1, 1)))
    return tuple(pairs)


class _Cron:
    """A five-field cron text: the values of each field and its day rule."""

    def __init__(self, text: str):
        self.text = text
        fields = text.split()
        if len(fields) == 1 and fields[0].lower() in _MACROS:
            raise _CronError(f'write it as five fields, "{_MACROS[fields[0].lower()]}"')
        if len(fields) != 5:
            count = f"it has {len(fields)} field{'s' * (len(fields) != 1)}" if fields else "it's empty"
            raise _CronError(f"{count}; a schedule has five fields: minute hour day-of-month month day-of-week")
        parsed = [_field(text_, spec) for text_, spec in zip(fields, _FIELDS)]
        self.minutes = tuple(sorted(parsed[0]))
        self.hours = tuple(sorted(parsed[1]))
        self.doms = frozenset(parsed[2])
        self.months = frozenset(parsed[3])
        self.dows = frozenset(0 if day == 7 else day for day in parsed[4])
        # Cron's day rule: when either day field starts with *, a day must match both;
        # when neither does, either one is enough.
        self.both_days = fields[2].startswith("*") or fields[4].startswith("*")
        # What makes two texts the same schedule ("*/15" and "0-59/15").
        self.key = (self.minutes, self.hours, self.doms, self.months, self.dows, self.both_days)
        if not any(self.weekdays(month, day) for month, day in _dates()):
            raise _CronError("no month it names has that day, so it never runs")
        self._gap: int | None = None

    def weekdays(self, month: int, day: int) -> frozenset[int]:
        """The weekdays (0 is Sunday) on which it runs when the date is (month, day)."""
        if month not in self.months:
            return _NO_WEEKDAY
        if day in self.doms:
            return self.dows if self.both_days else _EVERY_WEEKDAY
        return _NO_WEEKDAY if self.both_days else self.dows

    def day_matches(self, day: date) -> bool:
        return day.isoweekday() % 7 in self.weekdays(day.month, day.day)

    @property
    def times(self) -> list[int]:
        """The minutes of the day it runs at, in order."""
        return [hour * 60 + minute for hour in self.hours for minute in self.minutes]

    def shortest_gap(self) -> int:
        """The fewest minutes between two runs, on the wall clock. Exact below an
        hour, which is all the 15-minute floor and the daylight-saving rule ask."""
        if self._gap is None:
            times = self.times
            gaps = [b - a for a, b in zip(times, times[1:])]
            best = min(gaps) if gaps else 1440
            overnight = 1440 - times[-1] + times[0]  # a day's last run to the next day's first
            if overnight < min(best, HOURLY) and _runs_next_day(self, self):
                best = overnight
            self._gap = best
        return self._gap

    def regular(self) -> bool:
        """True when every run is the same number of minutes after the one before."""
        times = self.times
        gaps = {b - a for a, b in zip(times, times[1:])}
        if len(gaps) > 1:
            return False
        overnight = 1440 - times[-1] + times[0]
        return not gaps or (overnight in gaps and _runs_every_day(self))

    def next_after(self, moment: datetime) -> datetime | None:
        """The first wall-clock time after `moment` (naive) that the schedule names."""
        start = moment.replace(second=0, microsecond=0) + timedelta(minutes=1)
        year, month, day, hour, minute = start.year, start.month, start.day, start.hour, start.minute
        last_year = start.year + _SEARCH_YEARS
        while year <= last_year:
            if month not in self.months:
                year, month = (year + 1, 1) if month == 12 else (year, month + 1)
                day, hour, minute = 1, 0, 0
                continue
            if day > _month_days(year, month):
                year, month = (year + 1, 1) if month == 12 else (year, month + 1)
                day, hour, minute = 1, 0, 0
                continue
            if not self.day_matches(date(year, month, day)):
                day, hour, minute = day + 1, 0, 0
                continue
            found_hour = next((h for h in self.hours if h >= hour), None)
            if found_hour is None:
                day, hour, minute = day + 1, 0, 0
                continue
            if found_hour > hour:
                hour, minute = found_hour, 0
            found_minute = next((m for m in self.minutes if m >= minute), None)
            if found_minute is None:
                hour, minute = hour + 1, 0
                if hour > 23:
                    day, hour = day + 1, 0
                continue
            return datetime(year, month, day, hour, found_minute)
        return None


def _field(text: str, spec: tuple) -> set[int]:
    name, low, high, names, first, allowed = spec
    # An open range of weekdays (*, */2, 1/2) stops at Saturday: 7 is Sunday again, so
    # "1/2" means Monday, Wednesday and Friday, as other crons read it.
    open_high = 6 if name == "day of the week" else high
    values: set[int] = set()
    for part in text.split(","):
        span, slash, step_text = part.partition("/")
        if slash:
            if not _STEP.match(step_text) or int(step_text) < 1:
                raise _CronError(f"the step after / in the {name} must be a whole number from 1")
            step = int(step_text)
        else:
            step = 1
        if span == "*":
            start, end = low, open_high
        elif "-" in span:
            left, _, right = span.partition("-")
            start, end = _value(left, spec), _value(right, spec)
            if start > end:
                raise _CronError(f"the {name} range {span} goes backwards; write it from the lower value")
        else:
            start = _value(span, spec)
            end = max(open_high, start) if slash else start
        values.update(range(start, end + 1, step))
    if name == "day of the week":
        values = {0 if day == 7 else day for day in values}
    return values


def _value(token: str, spec: tuple) -> int:
    name, low, high, names, first, allowed = spec
    if _NUMBER.match(token):
        value = int(token)
    elif token.lower() in names:
        value = names.index(token.lower()) + first
    else:
        raise _CronError(f"the {name} must be {allowed}")
    if not low <= value <= high:
        raise _CronError(f"the {name} must be {allowed}")
    return value


def _month_days(year: int, month: int) -> int:
    if month == 2:
        return 29 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 28
    return _DAYS_IN_MONTH[month - 1]


def _shifted(weekdays: frozenset[int]) -> frozenset[int]:
    return frozenset((day + 1) % 7 for day in weekdays)


def _runs_same_day(first: _Cron, second: _Cron) -> bool:
    """True when some date has runs of both schedules."""
    return any(first.weekdays(month, day) & second.weekdays(month, day) for month, day in _dates())


def _runs_next_day(first: _Cron, second: _Cron) -> bool:
    """True when some date has a run of `first` and the next date a run of `second`."""
    return any(_shifted(first.weekdays(*today)) & second.weekdays(*tomorrow) for today, tomorrow in _next_dates())


def _runs_every_day(cron: _Cron) -> bool:
    return all(cron.weekdays(month, day) == _EVERY_WEEKDAY for month, day in _dates())


@lru_cache(maxsize=4096)
def _cron(text: str) -> _Cron:
    return _Cron(text)


def check_schedule(text: object) -> str:
    """The cron text with its spaces tidied, or ValueError with 2.3's sentence."""
    if not isinstance(text, str):
        raise ValueError('A schedule is cron text in quotes, like "30 15 * * 1-5".')
    tidy = " ".join(text.split())
    try:
        cron = _cron(tidy)
    except _CronError as error:
        raise ValueError(f'"{tidy}" isn\'t a valid schedule: {error}.') from None
    gap = cron.shortest_gap()
    if gap < MIN_MINUTES:
        how = f"runs every {gap} minutes" if cron.regular() else f"can run {gap} minutes after its last run"
        raise ValueError(f'"{tidy}" {how}. A schedule can run at most once every {MIN_MINUTES} minutes.')
    return tidy


def _closest(first: _Cron, second: _Cron) -> int | None:
    """The fewest minutes between a run of one schedule and a different run of the
    other, when that is under MIN_MINUTES; None otherwise. Runs at the same moment
    are one run."""
    from bisect import bisect_left

    b_times = second.times
    near = []
    for a in first.times:
        for b in b_times[bisect_left(b_times, a - MIN_MINUTES + 1):]:
            if b >= a + MIN_MINUTES:
                break
            if a != b:
                near.append(abs(a - b))
    best = None
    if near and _runs_same_day(first, second):
        best = min(near)
    for early, late in ((first, second), (second, first)):
        overnight = 1440 - early.times[-1] + late.times[0]
        if overnight < MIN_MINUTES and _runs_next_day(early, late):
            best = overnight if best is None else min(best, overnight)
    return best


# ---- fire times ------------------------------------------------------------------------------

_UTC = timezone.utc
# Offsets lie within -12h and +14h: an instant is never further than this from its wall-clock time.
_MARGIN = timedelta(hours=26)


@lru_cache(maxsize=1)
def _zone_names() -> frozenset[str]:
    import warnings
    from zoneinfo import available_timezones

    with warnings.catch_warnings():  # Python 3.12's zoneinfo reads tzdata's list without an encoding
        warnings.simplefilter("ignore", EncodingWarning)
        return frozenset(available_timezones())


def is_zone_name(name: object) -> bool:
    """An IANA zone name, spelled exactly: macOS finds europe/london on its
    case-insensitive disk, and the cloud's Linux doesn't."""
    from .project import is_zone

    return isinstance(name, str) and is_zone(name) and name in _zone_names()


def _zone(name: str):
    from zoneinfo import ZoneInfo

    if not is_zone_name(name):
        raise ValueError(f"Unknown time zone {_shown(name)}.")
    return ZoneInfo(name)


def _aware(moment: datetime, what: str) -> datetime:
    if not isinstance(moment, datetime) or moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(f"{what} must be a datetime with a time zone, like datetime.now(timezone.utc).")
    return moment


def _instants(wall: datetime, zone, every_pass: bool) -> tuple[datetime, ...]:
    """The moments (naive UTC) a wall-clock time in `zone` stands for."""
    first = wall.replace(tzinfo=zone, fold=0).astimezone(_UTC).replace(tzinfo=None)
    second = wall.replace(tzinfo=zone, fold=1).astimezone(_UTC).replace(tzinfo=None)
    if first == second:
        return (first,)
    if first < second:  # the clocks went back: this time happens twice
        return (first, second) if every_pass else (first,)
    return (_jump(wall, zone, second, first),)  # the clocks skipped this time


def _jump(wall: datetime, zone, low: datetime, high: datetime) -> datetime:
    """The moment the clocks jump over `wall`: the next valid minute. It lies in
    (low, high], and it is the first moment whose wall clock is past `wall`."""
    def after_wall(moment: datetime) -> bool:
        return moment.replace(tzinfo=_UTC).astimezone(zone).replace(tzinfo=None) > wall

    below, above = 0, int((high - low).total_seconds())
    while above - below > 1:
        middle = (below + above) // 2
        if after_wall(low + timedelta(seconds=middle)):
            above = middle
        else:
            below = middle
    return low + timedelta(seconds=above)


def _schedule_times(text: str, zone, after: datetime) -> Iterator[datetime]:
    """The moments one schedule fires after `after`, in order, as naive UTC."""
    cron = _cron(text)
    every_pass = cron.shortest_gap() < HOURLY
    start = after.astimezone(_UTC).replace(tzinfo=None)
    pending: list[datetime] = []
    cursor = start - _MARGIN
    last = None
    while True:
        wall = cron.next_after(cursor)
        if wall is None:
            break
        cursor = wall
        for moment in _instants(wall, zone, every_pass):
            if moment > start:
                heapq.heappush(pending, moment)
        # A later wall-clock time can't be a moment before this one minus the margin.
        while pending and pending[0] <= wall - _MARGIN:
            moment = heapq.heappop(pending)
            if moment != last:
                last = moment
                yield moment
    while pending:
        moment = heapq.heappop(pending)
        if moment != last:
            last = moment
            yield moment


def _fire_times(schedules: Sequence[str], timezone_name: str, after: datetime) -> Iterator[datetime]:
    """Every schedule's moments after `after`, merged, once each, as aware UTC.
    Texts that are the same schedule ("*/15" and "0-59/15") are followed once."""
    if isinstance(schedules, str):
        raise ValueError("schedules is a list of cron texts, like [\"30 15 * * 1-5\"].")
    texts = {_cron(check_schedule(text)).key: check_schedule(text) for text in schedules}
    zone = _zone(timezone_name)
    streams = [_schedule_times(text, zone, after) for text in texts.values()]
    last = None
    for moment in heapq.merge(*streams):
        if moment != last:
            last = moment
            yield moment.replace(tzinfo=_UTC)


def next_fire(schedules: Sequence[str], timezone: str, after: datetime, count: int = 1) -> list[datetime]:
    """The next `count` times a set of cron texts fires after `after`, in the IANA
    zone `timezone`, aware, in UTC: jobs' and reports' one arithmetic, with 2.3's
    daylight-saving rule (D31)."""
    _aware(after, "after")
    if count <= 0 or not schedules:
        return []
    found: list[datetime] = []
    for moment in _fire_times(schedules, timezone, after):
        found.append(moment)
        if len(found) == count:
            break
    return found


def due_fires(schedules: Sequence[str], timezone: str, since: datetime, until: datetime) -> list[datetime]:
    """The times a set of cron texts fires after `since`, up to and including
    `until`, aware, in UTC, in order (D31)."""
    _aware(since, "since")
    _aware(until, "until")
    if until <= since or not schedules:
        return []
    found: list[datetime] = []
    for moment in _fire_times(schedules, timezone, since):
        if moment > until:
            break
        found.append(moment)
    return found


def next_runs(job: Job, after: datetime, count: int = 1) -> list[datetime]:
    """The job's next `count` fire times after `after`, aware, in UTC. Empty for a
    job without a schedule."""
    return next_fire(job.schedules, job.timezone or "UTC", after, count)


def due(job: Job, since: datetime, until: datetime) -> list[datetime]:
    """The fire times after `since`, up to and including `until`, aware, in UTC,
    in order. The cloud's tick runs a job once, for the latest of them (3.8.3)."""
    return due_fires(job.schedules, job.timezone or "UTC", since, until)


# ---- steps -----------------------------------------------------------------------------------


class _ArgumentError(Exception):
    pass


def _step_parsers() -> tuple[argparse.ArgumentParser, dict[str, argparse.ArgumentParser]]:
    """ml's own argument parser, made to raise instead of printing and exiting, so a
    step is valid exactly when the command line is. Returns the root and every
    command's parser by name ("dbt-cloud sync" for the nested one)."""
    from .cli import parser

    root = parser()

    def fail(message: str = "") -> None:
        raise _ArgumentError(message)

    def leave(status: int = 0, message: str | None = None) -> None:
        raise _ArgumentError(message or "help")

    commands: dict[str, argparse.ArgumentParser] = {}
    pending: list[tuple[str, argparse.ArgumentParser]] = [("", root)]
    while pending:  # argparse keeps subcommands in its actions; stable since Python 2.7
        prefix, each = pending.pop()
        each.error = fail
        each.exit = leave
        each.print_help = each.print_usage = lambda file=None: None
        for action in each._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, sub in action.choices.items():
                    full = f"{prefix} {name}".strip()
                    commands[full] = sub
                    pending.append((full, sub))
    return root, commands


@lru_cache(maxsize=1)
def _spaces() -> str:
    """Every space character: outside quotes, a tab or a non-breaking space parts words."""
    return "".join(chr(code) for code in range(0x10000) if chr(code).isspace())


def _split(text: str) -> list[str]:
    """shlex.split, with every space character (not only " " and tab) parting words
    outside quotes; what is inside quotes stays exactly as written."""
    lexer = shlex.shlex(text, posix=True)
    lexer.whitespace = _spaces()
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def _long_flags(sub: argparse.ArgumentParser) -> list[str]:
    return [option for action in sub._actions for option in action.option_strings if option.startswith("--")]


def _check_flag_names(tokens: Sequence[str], flags: Sequence[str], command: str, stop_at: int | None = None) -> None:
    """Refuses --target and the like with their fix, and short forms of flags:
    argparse takes --sel for --select, and files keep full names so that a flag a
    later ml adds can't make them ambiguous."""
    for position, token in enumerate(tokens):
        if token == "--" or (stop_at is not None and position >= stop_at):
            break
        if not token.startswith("--"):
            continue
        name = token.split("=", 1)[0]
        matches = [name] if name in flags else [flag for flag in flags if flag.startswith(name)]
        refused = [flag[2:].replace("-", "_") for flag in matches if flag[2:].replace("-", "_") in REFUSED_FLAGS]
        if len(matches) == 1 and refused:
            raise ValueError(REFUSED_FLAGS[refused[0]])
        if name in flags:
            continue
        if matches == ["--help"]:
            raise ValueError(f"ml {command} in a step takes {STEP_TAKES.get(command, 'no flags')}; leave out --help.")
        if len(matches) == 1:
            raise ValueError(f"Write flags in full in steps: {matches[0]}, not {name}. A shorter form could "
                             "mean another flag in a later ml.")
        if matches:
            raise ValueError(f"Write flags in full in steps: {name} could be {' or '.join(matches)}.")


def _check_selectors(args: argparse.Namespace) -> list[str]:
    words: list[str] = []
    for flag, selectors in (("--select", getattr(args, "select", None) or []),
                            ("--exclude", getattr(args, "exclude", None) or [])):
        if len(selectors) > MAX_SELECTORS:
            raise ValueError(f"{flag} takes at most {MAX_SELECTORS} selectors.")
        for selector in selectors:
            if not SELECTOR.match(selector):
                raise ValueError(f'"{_shown(selector)}" isn\'t a dbt selector. {SELECTOR_RULE}')
        words += [flag, *selectors] if selectors else []
    return words


def _check_names(values: Sequence[str], rule: re.Pattern, what: str) -> None:
    for value in values:
        if not rule.match(value):
            raise ValueError(f'"{_shown(value)}" isn\'t {what}.')


def _date(flag: str, text: str) -> date:
    try:
        value = date.fromisoformat(text) if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text) else None
    except ValueError:
        value = None
    if value is None:
        raise ValueError(f'{flag} takes a date like 2025-01-01, not "{_shown(text)}".')
    return value


def _ingest_words(args: argparse.Namespace) -> list[str]:
    for source in args.sources:
        if not SOURCE_NAME.match(source) or len(source) > MAX_SOURCE_NAME:
            raise ValueError(f'"{_shown(source)}" isn\'t a source name. Sources are the files in ingestion/: a '
                             f"lowercase letter, then lowercase letters, digits and _, at most {MAX_SOURCE_NAME} "
                             "characters.")
    words = ["ml", "ingest", *args.sources] + (["--full-refresh"] if args.full_refresh else [])
    if args.start is not None or args.end is not None:  # a backfill (D22.3)
        if args.start is None:
            raise ValueError("--end goes with --start, like ml ingest exchange_rates --start 2025-01-01 --end 2025-06-30.")
        if len(args.sources) != 1:
            raise ValueError("--start backfills one source at a time. Name one, like ml ingest exchange_rates "
                             "--start 2025-01-01.")
        start = _date("--start", args.start)
        words += ["--start", start.isoformat()]
        if args.end is not None:
            end = _date("--end", args.end)
            if end < start:
                raise ValueError(f"--start {start.isoformat()} is after --end {end.isoformat()}.")
            if (end - start).days + 1 > MAX_BACKFILL_DAYS:
                raise ValueError(f"A backfill covers at most {MAX_BACKFILL_DAYS:,} days; {start.isoformat()} to "
                                 f"{end.isoformat()} is {(end - start).days + 1:,}.")
            words += ["--end", end.isoformat()]
    if args.lookback is not None:  # D22.4
        lookback = LOOKBACK.match(args.lookback)
        if lookback is None or int(lookback.group(1)) > (90 if lookback.group(2) == "d" else 90 * 24):
            raise ValueError(f'--lookback is a duration like 7d or 12h, from 1 hour to 90 days, not "{_shown(args.lookback)}".')
        words += ["--lookback", args.lookback]
    return words


def _dbt_words(command: str, rest: list[str], shown: str) -> list[str]:
    """`ml dbt COMMAND [ARGS ...]`: ml's argument parser passes dbt's arguments on as
    they are, so steps check them here, with D29.5's rules."""
    if command == "docs":
        if not rest or rest[0] != "generate":
            raise ValueError("ml dbt docs runs only as ml dbt docs generate in a step.")
        command, rest = "docs generate", rest[1:]
    if command == "list":
        command = "ls"
    if command in DBT_REFUSED:
        if command == "source" and rest[:1] != ["freshness"]:
            raise ValueError(f"ml dbt source isn't a dbt command ml runs. It runs {STEP_TAKES['dbt']}.")
        raise ValueError(DBT_REFUSED[command])
    if command in DBT_UNAVAILABLE:
        raise ValueError(f"ml dbt {command} isn't available through ml.")
    if command not in DBT_COMMANDS:
        close = difflib.get_close_matches(command, list(DBT_COMMANDS), n=1)
        hint = f" Did you mean ml dbt {close[0]}?" if close else ""
        raise ValueError(f'"{_shown(command)}" isn\'t a dbt command ml runs. It runs {STEP_TAKES["dbt"]}.{hint}')
    allowed = DBT_COMMANDS[command]
    takes = " and ".join(f"--{name}" for name in allowed) if allowed else "no flags"
    found: dict[str, list[str]] = {}
    positional: list[str] = []
    index = 0
    while index < len(rest):
        token = rest[index]
        if not token.startswith("-") or token == "-":
            positional.append(token)
            index += 1
            continue
        name, equals, value = token.partition("=")
        flag = name[2:] if name.startswith("--") else ""
        if flag not in allowed:
            full = [f"--{option}" for option in allowed if f"--{option}".startswith(name) and name.startswith("--")]
            if len(full) == 1:
                raise ValueError(f"Write flags in full in steps: {full[0]}, not {name}. A shorter form could mean "
                                 "another flag in a later ml.")
            raise ValueError(f'Unknown flag {_shown(name)} in "{shown}". ml dbt {command} in a step takes {takes}.')
        values: list[str] = [value] if equals else []
        index += 1
        while not equals and index < len(rest) and not rest[index].startswith("-"):
            values.append(rest[index])
            index += 1
            if flag == "args":
                break
        if not values:
            raise ValueError(f"{name} needs a value, like {name} " + ("'{\"role\": \"BI\"}'." if flag == "args" else "tag:slow."))
        found.setdefault(flag, []).extend(values)
    words = ["ml", "dbt", *command.split()]
    if command == "run-operation":
        if len(positional) != 1:
            raise ValueError("ml dbt run-operation takes one macro, like ml dbt run-operation grant_reporting "
                             "--args '{\"role\": \"BI\"}'.")
        _check_names(positional, MACRO_NAME, "a dbt macro name")
        words.append(positional[0])
        if "args" in found:
            if len(found["args"]) != 1:
                raise ValueError("--args comes once, with one JSON object.")
            words += ["--args", _dbt_args_json(found["args"][0])]
        return words
    if positional:
        raise ValueError(f'ml dbt {command} takes no names here; "{_shown(positional[0])}" isn\'t a flag\'s value.'
                         + (" Use --select to choose models." if "select" in allowed else ""))
    words += _check_selectors(argparse.Namespace(select=found.get("select"), exclude=found.get("exclude")))
    return words


def _dbt_args_json(text: str) -> str:
    """--args for run-operation: a JSON object of at most 4 KB (D29.5)."""
    def not_json(constant: str):
        raise ValueError(f"{constant} isn't JSON")

    try:
        value = json.loads(text, parse_constant=not_json) if len(text.encode("utf-8")) <= MAX_DBT_ARGS else None
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise ValueError(f"--args takes a JSON object of at most {MAX_DBT_ARGS // 1024} KB, like --args "
                         "'{\"role\": \"BI\"}'.")
    return text


class _Steps:
    """Checks steps with one parser, built when the first step needs it."""

    def __init__(self):
        self._parsers = None
        self._defaults: dict[str, dict] = {}

    def parsers(self):
        if self._parsers is None:
            self._parsers = _step_parsers()
        return self._parsers

    def defaults(self, command: str) -> dict:
        """What each argument of the command is when the step doesn't set it."""
        if command not in self._defaults:
            sub = self.parsers()[1][command]
            values = {action.dest: action.default for action in sub._actions if action.default is not argparse.SUPPRESS}
            values.update(sub._defaults)  # set_defaults(run=...)
            self._defaults[command] = values
        return self._defaults[command]

    def check(self, text: object) -> tuple[str, argparse.Namespace]:
        """(the normalised step, its arguments), or ValueError with the fix."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError('A step is an ml command, like "ml build".')
        if len(text) > MAX_STEP_CHARACTERS:  # before shlex and argparse, which slow down on huge input
            raise ValueError(f"A step can be at most {MAX_STEP_CHARACTERS:,} characters long; this one has {len(text):,}.")
        if any(ch in LINE_BREAKS for ch in text.strip()):
            raise ValueError(f'A step is one ml command on one line, like "ml build"; "{_shown(" ".join(text.split()))}" isn\'t.')
        bad = _unsafe(text)
        if bad:
            raise ValueError(f'Steps can\'t hold control characters or invisible marks; "{_shown(text.strip())}" has {bad}.')
        shown = " ".join(text.split())
        try:
            tokens = _split(text)
        except ValueError as error:
            raise ValueError(f'"{shown}" can\'t be read as a command ({str(error).lower()}).') from None
        if len(tokens) > MAX_STEP_WORDS:
            raise ValueError(f"A step can have at most {MAX_STEP_WORDS} words; this one has {len(tokens)}.")
        if not tokens or tokens[0] != "ml" or any(token in SHELL_OPERATORS for token in tokens):
            raise ValueError(
                f'Steps run ml commands only, like "ml build". Shell commands such as "{shown}" aren\'t allowed.'
            )
        dashed = next((token for token in tokens[1:] if token[:1] in DASHES), None)
        if dashed is not None:
            raise ValueError(f'Flags start with two hyphens, like --select; "{dashed}" starts with a long dash.')
        root, commands = self.parsers()
        command = self._command(tokens, commands, shown)
        sub = commands[command]
        # ml dbt hands its own arguments to dbt: ml's flags come before the dbt command
        stop = 3 if command == "dbt" else None
        _check_flag_names(tokens[2:] if command != "dbt-cloud sync" else tokens[3:], _long_flags(sub), command,
                          stop_at=stop - 2 if stop else None)
        try:
            args = root.parse_args(tokens[1:])
        except _ArgumentError as error:
            raise ValueError(self._explain(command, tokens, shown, str(error))) from None
        defaults = self.defaults(command)
        for dest, value in vars(args).items():
            if value == defaults.get(dest) or dest in STEP_FLAGS[command] or dest in ("command", "run"):
                continue
            if dest in REFUSED_FLAGS:
                raise ValueError(REFUSED_FLAGS[dest])
            raise ValueError(f"ml {command} in a step takes {STEP_TAKES[command]}; leave out {_flag_of(sub, dest)}.")
        if command == "dbt":
            for token in args.dbt_args:  # ml's own --target, written after dbt's arguments (cli.main reads it there)
                if token == "--target" or token.startswith("--target="):
                    raise ValueError(REFUSED_FLAGS["target"])
        words = self._words(command, args, shown)
        normal = shlex.join(words)
        again = root.parse_args(shlex.split(normal)[1:])  # what the cloud stores must read back the same
        if (command != "dbt" and vars(again) != vars(args)) or self._words(command, again, shown) != words:
            raise ValueError(f'"{shown}" can\'t be kept as written. Write it as one ml command with its flags in full.')
        return normal, args

    @staticmethod
    @lru_cache(maxsize=1)
    def sync_default() -> int:
        """ml dbt-cloud sync's own default --timeout (cli.py), left out of stored steps."""
        sub = _step_parsers()[1]["dbt-cloud sync"]
        return next(action.default for action in sub._actions if action.dest == "timeout")

    @staticmethod
    def _command(tokens: list[str], commands: dict, shown: str) -> str:
        command = tokens[1] if len(tokens) > 1 else ""
        if command == "dbt-cloud":
            if tokens[2:3] == ["sync"]:
                return "dbt-cloud sync"
            raise ValueError("ml dbt-cloud runs only as ml dbt-cloud sync in a step.")
        if " " in command:  # ml "dbt-cloud sync": the quotes make one word
            raise ValueError(f'"{_shown(command)}" in quotes is one word. Write the step without them, like '
                             f"ml {_shown(command)}.")
        if command in STEP_COMMANDS:
            return command
        if command == "bundle":
            raise ValueError(RESTORE_REFUSED if any(t == "--restore" or "--restore".startswith(t) and len(t) > 3
                                                    for t in tokens[2:]) else REFUSED_COMMANDS["bundle"])
        if command in REFUSED_COMMANDS:
            raise ValueError(REFUSED_COMMANDS[command])
        if command in commands:
            raise ValueError(f"ml {command} can't be a step. {STEPS_ARE}")
        close = difflib.get_close_matches(command, [c for c in STEP_COMMANDS if " " not in c], n=1)
        hint = f" Did you mean ml {close[0]}?" if close else ""
        raise ValueError(f'Unknown step "{shown}". {STEPS_ARE}{hint}')

    @staticmethod
    def _words(command: str, args: argparse.Namespace, shown: str) -> list[str]:
        if command == "ingest":
            return _ingest_words(args)
        if command in ("build", "test", "snapshot"):
            words = ["ml", command, *_check_selectors(args)]
            return words + (["--test"] if command == "build" and args.test else [])
        if command == "freshness":
            _check_names(args.sources, DBT_NAME, "a source name")
            return ["ml", "freshness", *args.sources]
        if command == "export":
            _check_names(args.names, EXPORT_NAME, "an export name. Export names use lowercase letters, digits and _")
            return ["ml", "export", *args.names]
        if command == "dbt":
            return _dbt_words(args.dbt_command, list(args.dbt_args), shown)
        if not isinstance(args.timeout, int) or not SYNC_TIMEOUT[0] <= args.timeout <= SYNC_TIMEOUT[1]:  # dbt-cloud sync
            raise ValueError(f"--timeout is a number of seconds from {SYNC_TIMEOUT[0]} to {SYNC_TIMEOUT[1]:,}; "
                             "a job runs at most 60 minutes.")
        words = ["ml", "dbt-cloud", "sync"]
        default = _Steps.sync_default()
        words += ["--timeout", str(args.timeout)] if args.timeout != default else []
        return words + (["--no-lineage"] if args.no_lineage else [])

    @staticmethod
    def _explain(command: str, tokens: list[str], shown: str, message: str) -> str:
        takes = STEP_TAKES[command]
        allowed = [f"--{dest.replace('_', '-')}" for dest in STEP_FLAGS[command]]
        if message.startswith("unrecognized arguments:"):
            extra = message.split(":", 1)[1].split()
            first = extra[0] if extra else ""
            if first.startswith("-"):
                name = first.split("=", 1)[0]
                close = difflib.get_close_matches(name, allowed, n=1)
                hint = f" Did you mean {close[0]}?" if close else ""
                return f'Unknown flag {_shown(name)} in "{shown}". ml {command} in a step takes {takes}.{hint}'
            if command in ("build", "test", "snapshot"):
                return f"ml {command} takes no names. To choose what runs, use --select {_shown(first)}."
            return f'ml {command} takes no "{_shown(first)}" here. It takes {takes}.'
        if message == "help":
            return f"ml {command} in a step takes {takes}; leave out --help."
        needs = re.match(r"argument (--[a-z-]+)(?:/[^:]*)?: expected (?:at least )?one argument", message)
        if needs:
            flag = needs.group(1)
            example = {"--select": "tag:slow", "--exclude": "tag:slow", "--start": "2025-01-01", "--end": "2025-06-30",
                       "--lookback": "7d", "--timeout": "900"}.get(flag, "VALUE")
            return f"{flag} needs a value, like {flag} {example}."
        if "invalid int value" in message and command == "dbt-cloud sync":
            return f"--timeout is a number of seconds from {SYNC_TIMEOUT[0]} to {SYNC_TIMEOUT[1]:,}, like --timeout 900."
        if "the following arguments are required" in message and command == "dbt":
            return f"ml dbt needs a dbt command: {STEP_TAKES['dbt']}."
        return f'"{shown}" isn\'t a valid step: {message}.'


def _flag_of(sub: argparse.ArgumentParser, dest: str) -> str:
    for action in sub._actions:
        if action.dest == dest and action.option_strings:
            return max(action.option_strings, key=len)
    return dest


def parse_step(text: str) -> str:
    """A step normalised ("ml ingest exchange_rates --full-refresh"), or ValueError
    with the sentence jobs.yml's errors use."""
    return _Steps().check(text)[0]


def step_command(text: str) -> str:
    """What a step runs, for whoever decides by kind: "build", "build --select" (a
    partial build), "ingest", "test", "freshness", "snapshot", "export", "dbt
    compile" (and the other dbt commands) or "dbt-cloud sync". ValueError when the
    step isn't valid."""
    return _kind(_Steps().check(text)[1])


# ---- reading jobs.yml ------------------------------------------------------------------------


class _Nodes:
    """The YAML node tree, for what load_yaml doesn't keep: the line of each list
    item, the text of keys YAML turned into something else (on: is true), and keys
    written twice."""

    def __init__(self, text: str, file: str):
        loader = LineLoader(text)
        try:
            self.root = loader.get_single_node()
        finally:
            loader.dispose()
        self.file = file
        self._check_duplicates(self.root)

    def _check_duplicates(self, node) -> None:
        stack = [node]
        while stack:
            node = stack.pop()
            if isinstance(node, yaml.MappingNode):
                seen: dict[str, int] = {}
                for key, value in node.value:
                    if isinstance(key, yaml.ScalarNode):
                        line = key.start_mark.line + 1
                        if key.value in seen:
                            raise FileError(self.file, line, f"Duplicate key {key.value} on lines {seen[key.value]} and {line}.")
                        seen[key.value] = line
                    stack.append(value)
            elif isinstance(node, yaml.SequenceNode):
                stack.extend(node.value)

    def find(self, *path):
        node = self.root
        for step in path:
            if isinstance(node, yaml.MappingNode) and isinstance(step, str):
                node = next((value for key, value in node.value if getattr(key, "value", None) == step), None)
            elif isinstance(node, yaml.SequenceNode) and isinstance(step, int) and step < len(node.value):
                node = node.value[step]
            else:
                return None
        return node

    def line(self, *path, default: int = 1) -> int:
        node = self.find(*path)
        return node.start_mark.line + 1 if node is not None else default

    def raw_keys(self, *path) -> list[str]:
        node = self.find(*path)
        if not isinstance(node, yaml.MappingNode):
            return []
        return [getattr(key, "value", "") for key, _ in node.value]


def parse_jobs(text: str | None, file: str = FILE) -> JobsFile:
    """jobs.yml's text (None when there is no jobs.yml: the implicit job). A
    problem raises FileError with the line and the fix."""
    if text is None:
        return implicit_jobs()
    try:
        data = load_yaml(text, file)
    except FileError as error:
        raise _quote_hint(error, text) from None
    nodes = _Nodes(text, file)
    if data is None:
        raise FileError(file, 1, "jobs.yml is empty. Start it with version: 1, then jobs:.")
    if not isinstance(data, dict):
        raise FileError(file, 1, "jobs.yml holds version: 1 and jobs:, each on its own line.")

    def fail_top(key, message: str) -> None:
        raise FileError(file, line_of(data, _raw(data, key, nodes, ())), message)

    _check_keys(data, TOP_KEYS, nodes, (), file)
    version = data.get("version")
    if "version" not in data:
        raise FileError(file, 1, "Start jobs.yml with version: 1.")
    if version != 1 or isinstance(version, bool):
        if isinstance(version, int) and not isinstance(version, bool) and version > 1:
            from . import __version__

            fail_top("version", f"jobs.yml version {version} needs a newer ml; you have {__version__}, which reads version 1.")
        fail_top("version", "Start jobs.yml with version: 1.")
    if "jobs" not in data:
        raise FileError(file, 1, "jobs.yml needs jobs:, with a job like daily: and its steps: under it.")
    raw_jobs = data["jobs"]
    if not isinstance(raw_jobs, dict):
        fail_top("jobs", "jobs: holds one entry per job, like daily: with its steps: under it.")
    steps = _Steps()
    jobs: dict[str, Job] = {}
    raw_names = nodes.raw_keys("jobs")
    for index, (name, spec) in enumerate(items(raw_jobs)):
        raw = raw_names[index] if index < len(raw_names) else str(name)
        line = _key_line(raw_jobs, raw)
        if not isinstance(name, str):
            kind = ("true or false" if isinstance(name, bool) else "nothing" if name is None
                    else "a date" if isinstance(name, date) else "a number" if isinstance(name, (int, float))
                    else "something other than text")
            raise FileError(file, line, f'{raw} isn\'t a job name: YAML reads it as {kind}. Put it in quotes, like "{raw}":, or rename it.')
        if not JOB_NAME.match(name):
            fixed = re.sub(r"[^a-z0-9_-]+", "_", name.strip().lower()).strip("_-")
            hint = f" Try {fixed}." if JOB_NAME.match(fixed) else ""
            raise FileError(file, line, f'"{name}" isn\'t a job name. Job names start with a lowercase letter and use '
                                        f"lowercase letters, digits, _ and -, at most 40 characters.{hint}")
        jobs[name] = _job(name, spec, line, file, nodes, steps)
    _check_after(jobs, raw_jobs, file)
    implicit = implicit_pull_request_job().name
    if implicit in jobs and not any(job.on_pull_request for job in jobs.values()):
        raise FileError(file, jobs[implicit].line, f"{implicit} is the job the cloud runs on pull requests when no job "
                                                   f"has on_pull_request: true. Rename this job, or give it "
                                                   "on_pull_request: true.")
    return JobsFile(jobs=jobs, implicit=False)


def _key_line(mapping: dict, raw: str) -> int:
    return mapping.get("__lines__", {}).get(raw, mapping.get("__line__", 1))


def _raw(mapping: dict, key, nodes: _Nodes, path: tuple) -> str:
    """The key as written: YAML reads on: as true, and 2026: as a number."""
    if isinstance(key, str):
        return key
    keys = [k for k, _ in items(mapping)]
    raw = nodes.raw_keys(*path)
    return raw[keys.index(key)] if key in keys and keys.index(key) < len(raw) else str(key)


def _check_keys(mapping: dict, allowed: Sequence[str], nodes: _Nodes, path: tuple, file: str) -> None:
    for key, _ in items(mapping):
        if key in allowed:
            continue
        raw = _raw(mapping, key, nodes, path)
        line = _key_line(mapping, raw)
        if raw.lower() == "on":
            raise FileError(file, line, "Unknown setting on. jobs.yml has no on:; use on_push: true, "
                                        "on_pull_request: true, schedule: or after:.")
        raise FileError(file, line, unknown_setting(raw, allowed))


def _quote_hint(error: FileError, text: str) -> FileError:
    """An unquoted schedule starting with * reads as a YAML alias (or as broken
    YAML when more fields follow): say to quote it."""
    if error.message not in (ALIASES_REFUSED, "This isn't valid YAML."):
        return error
    lines = text.splitlines()
    if not 0 < error.line <= len(lines):
        return error
    here = lines[error.line - 1]
    stripped = here.strip()
    if stripped.startswith("schedule"):
        value = stripped.partition(":")[2]
    elif stripped.startswith("-") and _parent_key(lines, error.line - 1) == "schedule":
        value = stripped[1:]
    else:
        return error
    if re.match(r"\s*\*", value) or re.search(r"(^|[\[,])\s*\*", value):
        return FileError(error.file, error.line, 'A schedule that starts with * needs quotes, like schedule: "*/30 * * * *". '
                                                 "Without them YAML reads * as an alias.")
    return error


def _parent_key(lines: list[str], index: int) -> str | None:
    """The key a list item on lines[index] belongs to: the nearest line above it
    that is less indented, or as indented and holds a key (YAML lets a list sit
    under its key without more indentation)."""
    indent = len(lines[index]) - len(lines[index].lstrip())
    for line in reversed(lines[:index]):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        depth = len(line) - len(line.lstrip())
        key = re.match(r"([A-Za-z_][\w-]*)\s*:", stripped)
        if depth < indent or (depth == indent and key and not stripped.startswith("-")):
            return key.group(1) if key else None
    return None


def _job(name: str, spec: object, line: int, file: str, nodes: _Nodes, steps: _Steps) -> Job:
    if spec is None:
        raise FileError(file, line, f"{name} has no settings. Give it steps:, like steps: [ml build].")
    if not isinstance(spec, dict):
        raise FileError(file, line, f"{name} holds settings like steps: and schedule:, each on its own line under it.")
    path = ("jobs", name)
    _check_keys(spec, JOB_KEYS, nodes, path, file)

    def at(key: str) -> int:
        return _key_line(spec, key)

    def fail(key: str, message: str) -> None:
        raise FileError(file, at(key), message)

    title, step_texts, schedules = name, [], []
    zone, on_push, on_pull_request, after, environments = "UTC", False, False, None, None
    retries, timeout = 0, DEFAULT_TIMEOUT
    for key, value in items(spec):  # in file order, so the first mistake in the file is the one reported
        if key == "title":
            if not isinstance(value, str) or not value.strip() or any(ch in LINE_BREAKS for ch in value):
                fail(key, "title is text on one line, like title: Daily refresh.")
            if _unsafe(value):
                fail(key, f"title can't hold control characters or invisible marks; it has {_unsafe(value)}.")
            title = value.strip()
        elif key == "steps":
            if not isinstance(value, list):
                fail(key, "steps is a list, like steps: [ml ingest, ml build], or one - ml build per line.")
            if not value:
                fail(key, f"{name} has no steps. Add at least one, like steps: [ml build].")
            if len(value) > MAX_STEPS:
                fail(key, f"{name} has {len(value)} steps; a job can have at most {MAX_STEPS}. "
                          "Split it into jobs that run after one another.")
            for index, step in enumerate(value):
                if isinstance(step, dict):  # "- ml dbt run-operation m --args '{"a": 1}'": its ": " made a mapping
                    raise FileError(file, nodes.line(*path, "steps", index, default=at(key)),
                                    'YAML read this step as a mapping because it holds ": ". Put the whole step in '
                                    "quotes, like - \"ml dbt run-operation grant --args '{\\\"role\\\": \\\"BI\\\"}'\".")
                try:
                    step_texts.append(steps.check(step)[0])
                except ValueError as error:
                    message = str(error)
                    listed = nodes.find(*path, "steps")
                    if index and message.startswith("Steps run ml commands only") and getattr(listed, "flow_style", False):
                        message += (" YAML splits [ ] lists at each comma: put a step with a comma in quotes, like "
                                    '"ml build --select fct_a,fct_b".')
                    raise FileError(file, nodes.line(*path, "steps", index, default=at(key)), message) from None
        elif key == "schedule":
            listed = value if isinstance(value, list) else [value]
            if isinstance(value, list) and not value:
                fail(key, 'schedule: [] names no times. Add one, like schedule: "30 15 * * 1-5", or remove schedule:.')
            if len(listed) > MAX_SCHEDULES:
                fail(key, f"A job can have at most {MAX_SCHEDULES} schedules.")

            def where(index: int, listed_: bool = isinstance(value, list)) -> int:
                return nodes.line(*path, "schedule", index, default=at("schedule")) if listed_ else at("schedule")

            for index, text in enumerate(listed):
                if not isinstance(text, str):
                    raise FileError(file, where(index), 'schedule is cron text in quotes, like schedule: '
                                                        '"30 15 * * 1-5", or a list of them.')
                try:
                    schedules.append((check_schedule(text), index, where))
                except ValueError as error:
                    raise FileError(file, where(index), _shown(error)) from None
        elif key == "timezone":
            from .project import zone_suggestion

            if not isinstance(value, str) or not value.strip():
                fail(key, "timezone is a time zone name, like timezone: Europe/London.")
            if not is_zone_name(value):
                fail(key, f"Unknown time zone {_shown(value)}.{zone_suggestion(value)}")
            zone = value
        elif key == "on_push":
            if not isinstance(value, bool):
                fail(key, "on_push is true or false.")
            on_push = value
        elif key == "on_pull_request":
            if not isinstance(value, bool):
                fail(key, "on_pull_request is true or false.")
            on_pull_request = value
        elif key == "after":
            if not isinstance(value, str) or not value:
                fail(key, "after names one job, like after: daily.")
            after = value
        elif key == "environments":
            if not isinstance(value, list) or not value:
                fail(key, "environments is a list of cloud environment names, like environments: [production]. "
                          "Leave it out to run in every environment.")
            for index, environment in enumerate(value):
                if not isinstance(environment, str) or not ENVIRONMENT_NAME.match(environment):
                    raise FileError(file, nodes.line(*path, "environments", index, default=at(key)),
                                    f"{_shown(environment)} isn't an environment name. Environment names use "
                                    "lowercase letters, digits and -, like production.")
            environments = tuple(value)
        elif key == "retries":
            if isinstance(value, bool) or not isinstance(value, int) or not RETRIES[0] <= value <= RETRIES[1]:
                fail(key, f"retries is a number from {RETRIES[0]} to {RETRIES[1]}.")
            retries = value
        elif key == "timeout":
            minutes = re.fullmatch(r"([0-9]{1,3})m", value) if isinstance(value, str) else None
            if minutes is None or not TIMEOUT[0] <= int(minutes.group(1)) <= TIMEOUT[1]:
                fail(key, f"timeout is minutes, like timeout: 45m, from {TIMEOUT[0]}m to {TIMEOUT[1]}m.")
            timeout = int(minutes.group(1))
    if "steps" not in spec:
        raise FileError(file, line, f"{name} has no steps. Add steps:, like steps: [ml build].")
    if "timezone" in spec and not schedules:
        fail("timezone", "timezone only applies to a schedule. Add schedule:, or remove timezone.")
    for position, (text, index, where) in enumerate(schedules):
        for other, _, _ in schedules[:position]:
            minutes = _closest(_cron(other), _cron(text))
            if minutes is not None:
                raise FileError(file, where(index), f'"{other}" and "{text}" run {minutes} minutes apart. '
                                                    f"A job's schedules can run at most once every {MIN_MINUTES} minutes.")
    return Job(name=name, title=title, steps=tuple(step_texts), schedules=tuple(text for text, _, _ in schedules),
               timezone=zone, on_push=on_push, after=after, environments=environments, retries=retries,
               timeout_minutes=timeout, line=line, on_pull_request=on_pull_request)


def _check_after(jobs: dict[str, Job], raw_jobs: dict, file: str) -> None:
    def after_line(job: Job) -> int:
        return line_of(raw_jobs.get(job.name), "after", job.line)

    for job in jobs.values():
        if job.after is not None and job.after not in jobs:
            raise FileError(file, after_line(job), f"after names {_shown(job.after)}, but there's no such job."
                                                   f"{suggestion(job.after, list(jobs))}")
    order = {name: index for index, name in enumerate(jobs)}
    done: set[str] = set()
    for start in jobs:  # each job is walked once: a chain stops at a job already checked
        path: dict[str, int] = {}
        current: str | None = start
        while current is not None and current not in done and current not in path:
            path[current] = len(path)
            current = jobs[current].after
        done.update(path)
        if current is None or current not in path:
            continue
        loop = list(path)[path[current]:]
        first = min(loop, key=order.__getitem__)
        loop = loop[loop.index(first):] + loop[: loop.index(first)]
        if len(loop) == 1:
            words = f"{first} runs after itself. Remove after from {first}."
        else:
            names = [*loop, loop[0]]
            words = f"{names[0]} runs after {names[1]}" + "".join(f", which runs after {n}" for n in names[2:])
            words += ". Remove one of them."
        raise FileError(file, after_line(jobs[first]), f"after makes a loop: {words}")


def load_jobs(project: Project) -> JobsFile:
    """The project's jobs.yml, or the implicit job when there is none."""
    path = project.root / FILE
    if not path.exists() and not path.is_symlink():
        return implicit_jobs()
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        raise FileError(FILE, path.read_bytes()[: error.start].count(b"\n") + 1,
                        "This file isn't UTF-8 text. Save it as UTF-8.") from None
    except OSError as error:
        raise ProjectError(f"jobs.yml can't be read: {error.strerror or error}.") from None
    return parse_jobs(text, FILE)


def too_large(project: Project) -> bool:
    """True when the cloud won't read this project's jobs.yml (over 100 KB)."""
    try:
        return (project.root / FILE).stat().st_size > MAX_FILE_BYTES
    except OSError:
        return False


TOO_LARGE_NOTE = (f"Note: jobs.yml is larger than {MAX_FILE_BYTES // 1024} KB, so the cloud won't read it. "
                  "Split long jobs or remove unused ones.")


# ---- job files (`ml run --job-file`) --------------------------------------------------------------


def parse_job_file(text: str, file: str = "job.json") -> Job:
    """One job as JSON, `{"name", "title", "steps", "retries", "timeout_minutes"}`,
    checked with jobs.yml's rules and messages. The cloud's runner writes the run's
    job to such a file, so what runs is exactly the run's snapshot."""

    def refuse(_constant: str):
        raise ValueError(f"{_constant} isn't a JSON number")

    def no_duplicates(pairs):
        seen = {}
        for key, value in pairs:
            if key in seen:
                raise ValueError(f"the key {key} appears twice")
            seen[key] = value
        return seen

    try:
        data = json.loads(text, object_pairs_hook=no_duplicates, parse_constant=refuse)
    except json.JSONDecodeError as error:
        raise FileError(file, error.lineno, f"This isn't valid JSON: {error.msg}.") from None
    except (ValueError, RecursionError) as error:
        raise FileError(file, 1, f"This isn't valid JSON: {error}.") from None

    def line(key: str, after: int = 0) -> int:
        found = re.compile(r'"' + re.escape(key) + r'"\s*:').search(text, after)
        return text.count("\n", 0, found.start()) + 1 if found else 1

    def fail(key: str, message: str) -> None:
        raise FileError(file, line(key), message)

    if not isinstance(data, dict):
        raise FileError(file, 1, 'A job file holds one JSON object: {"name", "title", "steps", "retries", '
                                 '"timeout_minutes"}.')
    for key in data:
        if key not in JOB_FILE_KEYS:
            fail(key, unknown_setting(key, JOB_FILE_KEYS))
    name = data.get("name")
    if "name" not in data:
        raise FileError(file, 1, 'A job file needs "name", the job\'s name.')
    if not isinstance(name, str) or not JOB_NAME.match(name):
        fail("name", f"{_shown(json.dumps(name))} isn't a job name. Job names start with a lowercase letter and use "
                     "lowercase letters, digits, _ and -, at most 40 characters.")
    title = data.get("title")
    if title is None:
        title = name
    elif not isinstance(title, str) or not title.strip() or any(ch in LINE_BREAKS for ch in title):
        fail("title", "title is text on one line, like \"title\": \"Daily refresh\".")
    elif _unsafe(title):
        fail("title", f"title can't hold control characters or invisible marks; it has {_unsafe(title)}.")
    if "steps" not in data:
        raise FileError(file, 1, 'A job file needs "steps", like "steps": ["ml build"].')
    raw_steps = data["steps"]
    if not isinstance(raw_steps, list) or not raw_steps:
        fail("steps", 'steps is a list of ml commands, like "steps": ["ml ingest", "ml build"].')
    if len(raw_steps) > MAX_STEPS:
        fail("steps", f"{name} has {len(raw_steps)} steps; a job can have at most {MAX_STEPS}.")
    checker, steps = _Steps(), []
    start = text.find('"steps"')
    for step in raw_steps:
        found = text.find(json.dumps(step, ensure_ascii=False), max(start, 0)) if isinstance(step, str) else -1
        if found < 0 and isinstance(step, str):
            found = text.find(json.dumps(step), max(start, 0))
        where = text.count("\n", 0, found) + 1 if found >= 0 else line("steps")
        try:
            steps.append(checker.check(step)[0])
        except ValueError as error:
            raise FileError(file, where, str(error)) from None
    retries = data.get("retries", 0)
    if retries is None:
        retries = 0
    if isinstance(retries, bool) or not isinstance(retries, int) or not RETRIES[0] <= retries <= RETRIES[1]:
        fail("retries", f"retries is a number from {RETRIES[0]} to {RETRIES[1]}.")
    timeout = data.get("timeout_minutes", DEFAULT_TIMEOUT)
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not TIMEOUT[0] <= timeout <= TIMEOUT[1]:
        fail("timeout_minutes", f"timeout_minutes is a number from {TIMEOUT[0]} to {TIMEOUT[1]}.")
    return Job(name=name, title=title.strip(), steps=tuple(steps), schedules=(), timezone="UTC", on_push=False,
               after=None, environments=None, retries=retries, timeout_minutes=timeout, line=line("name"))


# ---- running a job ---------------------------------------------------------------------------


class _Events:
    """`--events PATH`: one JSON line per event, flushed as it happens, for a runner."""

    def __init__(self, path: Path | None):
        import threading

        self.file = None
        self.lock = threading.Lock()  # a step's own threads may report progress
        if path is not None:
            try:
                self.file = open(path, "w", encoding="utf-8", newline="\n")  # rule 16
            except OSError as error:  # the path as typed, with / (rule 17)
                raise UsageError(f"--events {Path(path).as_posix()} can't be written ({error.strerror or error}).") from None

    def write(self, event: str, **fields) -> None:
        if self.file is None:
            return
        at = datetime.now(_UTC).isoformat(timespec="seconds")
        line = json.dumps({"event": event, **fields, "at": at}, ensure_ascii=False) + "\n"
        with self.lock:
            if self.file is not None:
                self.file.write(line)
                self.file.flush()

    def close(self) -> None:
        if self.file is not None:
            self.file.close()
            self.file = None


@dataclass(frozen=True)
class _Outcome:
    ok: bool
    summary: str  # "Job daily passed in 9.4 s." or "Job daily stopped. Nothing after step 1 ran."
    failed_step: int | None
    seconds: float


def _seconds(value: float) -> float:
    return round(value, 1)


def _indented(text: str) -> list[str]:
    lines = str(text).rstrip("\n").split("\n")
    if lines and lines[-1].strip() == NOTHING_CHANGED and len(lines) > 1:
        lines = lines[:-1]  # the job's last line says what ran
    return [f"    {line}" if line else "" for line in lines]


class _StepReport:
    """What the running step tells `ml run`: progress for its events, and warnings."""

    def __init__(self, events: _Events, index: int):
        self.events, self.index, self.warnings = events, index, []


_running: ContextVar[_StepReport | None] = ContextVar("ml_run_step", default=None)
# The step running in this process, for threads the step starts (a ContextVar isn't
# passed to them; dbt runs nodes on its own thread pool). One job runs per project.
_running_anywhere: list[_StepReport] = []


def _report() -> _StepReport | None:
    report = _running.get()
    if report is None and _running_anywhere:
        report = _running_anywhere[-1]
    return report


def _count(value: object) -> int | None:
    try:
        number = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number >= 0 else None


def progress(message: str, done: int | None = None, total: int | None = None) -> None:
    """For a step's own code (ml dbt-cloud sync's pages, a long load): under
    `ml run --events`, writes {"event": "step_progress", "step", "message", "done",
    "total"} for the cloud to show live (Part 12, 12.5.3). Does nothing otherwise,
    and never fails the step: a done or total that isn't a count is left out."""
    report = _report()
    if report is None:
        return
    fields: dict = {"step": report.index, "message": str(message)}
    for key, value in (("done", done), ("total", total)):
        if value is not None and _count(value) is not None:
            fields[key] = _count(value)
    try:
        report.events.write("step_progress", **fields)
    except OSError:
        pass  # a full disk loses a progress line, not the step


def warn(text: str) -> None:
    """For a step's own code, from any of its threads: a warning, which the step's
    step_finished event carries in "warnings" (D22.5, D29.8). Print it yourself, as
    the step's lines."""
    report = _report()
    if report is not None:
        report.warnings.append(str(text))


def _run_step(project: Project, target: Target, step: str, say: Callable[[str], None]) -> None:
    """Runs one checked step in this process, as its command would."""
    _, args = _Steps().check(step)
    if args.command == "build":
        from .build import build

        build(project, say, target=target, select=args.select or (), exclude=args.exclude or (), test=bool(args.test))
        return
    if args.command == "ingest":
        _run_ingest(project, target, args, say)
        return
    # The other steps run their command as `ml <command>` does (cli.main), in this
    # process: their modules print their own lines and raise ProjectError to fail.
    import importlib

    args.target = target.name
    module, function = args.run.split(":")
    getattr(importlib.import_module(f"{__package__}.{module}"), function)(args)


def _run_ingest(project: Project, target: Target, args: argparse.Namespace, say: Callable[[str], None]) -> None:
    import inspect

    from . import ingest

    load = getattr(ingest, "ingest", None)
    if load is None:  # until P3's ml ingest merges
        raise ProjectError("ml ingest isn't built yet in this branch.")
    extra: dict = {}
    if args.start is not None:
        extra["start"] = date.fromisoformat(args.start)
    if args.end is not None:
        extra["end"] = date.fromisoformat(args.end)
    if args.lookback is not None:
        extra["lookback"] = args.lookback
    accepted = inspect.signature(load).parameters
    for name in extra:
        if name not in accepted:  # until PP-ingest's backfills and lookback merge
            raise ProjectError(f"ml ingest --{name} isn't built yet in this branch.")
    results = load(project, target, sources=list(args.sources) or None, full_refresh=bool(args.full_refresh),
                   say=say, **extra)
    for result in results or []:
        for text in getattr(result, "warnings", None) or ():
            warn(text)
    failed = [result for result in results or [] if not getattr(result, "ok", True)]
    if failed:
        raise ProjectError("\n".join(f"{getattr(r, 'source', 'A source')}: {getattr(r, 'error', None) or 'failed'}"
                                     for r in failed))


DBT_CLOUD_REFUSED = ("{target} reads metrics from dbt Cloud, which builds your project. Run ml dbt-cloud sync to "
                     "fetch its metrics.")  # Part 12, NEW-1.3


def _run(project: Project, job: Job, target: Target, events: _Events, from_step: int,
         say: Callable[[str], None]) -> _Outcome:
    from .lock import project_lock

    total = len(job.steps)
    if not 1 <= from_step <= total:
        raise UsageError(f"--from-step {from_step}, but {job.name} has {total} step{'s' * (total != 1)}.")
    if target.type == "dbt_cloud" and any(step_command(step) != "dbt-cloud sync" for step in job.steps[from_step - 1:]):
        raise ProjectError(DBT_CLOUD_REFUSED.format(target=target.name))
    with project_lock(project, f"ml run {job.name}"):
        started = time.monotonic()
        where = "" if target.name == "local" else f" ({target.label})"
        say("")
        say(f"  Job {job.name} · {total} step{'s' * (total != 1)}{where}")
        if target.type == "snowflake":  # where it reads, as whom, and where each setting came from (2.1)
            from .targets import describe

            say(f"  {describe(target, reader=True)}")
        if from_step > 1:
            say(f"  Starting at step {from_step} of {total} ({job.steps[from_step - 1]}).")
        say("")
        events.write("job_started", job=job.name, steps=list(job.steps), from_step=from_step)
        failed, crash, said_unchanged = None, None, False
        for index in range(from_step, total + 1):
            command = job.steps[index - 1]
            attempts = job.retries + 1
            for attempt in range(1, attempts + 1):
                say(f"  ── {index}/{total}  {command}" + (f" · attempt {attempt} of {attempts}" if attempt > 1 else ""))
                events.write("step_started", index=index, command=command, attempt=attempt)
                began = time.monotonic()
                error: BaseException | None = None
                crash = None
                report = _StepReport(events, index)
                token = _running.set(report)
                _running_anywhere.append(report)
                try:
                    _run_step(project, target, command, say)
                except KeyboardInterrupt:
                    events.write("step_finished", index=index, command=command, attempt=attempt, ok=False,
                                 seconds=_seconds(time.monotonic() - began), error="Stopped with Ctrl+C.",
                                 warnings=report.warnings)
                    events.write("job_finished", job=job.name, ok=False, failed_step=index,
                                 seconds=_seconds(time.monotonic() - started))
                    say("")
                    say(f"  Stopped at step {index} of {total} ({command}).")
                    raise
                except ProjectError as caught:
                    error = caught
                except SystemExit as caught:  # code in the project called sys.exit()
                    code = caught.code
                    error = ProjectError("The step exited early." if code is None else
                                         f"The step exited early (exit code {code})." if isinstance(code, int) else
                                         f"The step exited early: {code}")
                except Exception as caught:  # a bug in ml: reported, then raised with its traceback
                    error, crash = caught, caught
                except BaseException as caught:  # asyncio.CancelledError and the like: report, then stop
                    events.write("step_finished", index=index, command=command, attempt=attempt, ok=False,
                                 seconds=_seconds(time.monotonic() - began), error=f"{type(caught).__name__}: {caught}",
                                 warnings=report.warnings)
                    events.write("job_finished", job=job.name, ok=False, failed_step=index,
                                 seconds=_seconds(time.monotonic() - started))
                    raise
                finally:
                    _running.reset(token)
                    _running_anywhere.remove(report)
                seconds = _seconds(time.monotonic() - began)
                if error is None:
                    events.write("step_finished", index=index, command=command, attempt=attempt, ok=True,
                                 seconds=seconds, warnings=report.warnings)
                    break
                text = str(error) if isinstance(error, ProjectError) else f"{type(error).__name__}: {error}"
                events.write("step_finished", index=index, command=command, attempt=attempt, ok=False,
                             seconds=seconds, error=text, warnings=report.warnings)
                if attempt < attempts:
                    say(f"  ✗ Step {index}/{total} ({command}) failed; trying again.")
                    for line in _indented(text):
                        say(line)
                    continue
                tries = f" after {attempts} attempts" if attempts > 1 else ""
                say(f"  ✗ Step {index}/{total} ({command}) failed{tries}.")
                for line in _indented(text):
                    say(line)
                failed = index
                said_unchanged = text.rstrip().endswith(NOTHING_CHANGED)
            if failed is not None:
                break
        seconds = time.monotonic() - started
        events.write("job_finished", job=job.name, ok=failed is None, failed_step=failed, seconds=_seconds(seconds))
        if failed is None:
            summary = f"Job {job.name} passed in {seconds:.1f} s."
        elif failed > from_step:
            summary = f"Job {job.name} stopped. Nothing after step {failed - 1} ran."
        elif said_unchanged:
            summary = f"Job {job.name} stopped. {NOTHING_CHANGED}"
        else:
            summary = f"Job {job.name} stopped at step {failed}."
        if seconds > job.timeout_minutes * 60:
            say(f"  It took longer than its timeout ({job.timeout_minutes}m); the cloud would have stopped it.")
        if crash is not None:
            raise crash
        return _Outcome(ok=failed is None, summary=summary, failed_step=failed, seconds=seconds)


def run_job(project: Project, job: Job, target: Target, events: Path | None = None,
            from_step: int = 1, say: Callable[[str], None] = print) -> bool:
    """Runs the job's steps in order in this process, under the project lock, with
    its retries, and stops at the first step that still fails. True when every
    step passed. `events` gets 2.3's JSON lines."""
    writer = _Events(events)
    try:
        outcome = _run(project, job, target, writer, from_step, say)
    finally:
        writer.close()
    say("")
    say(f"  {outcome.summary}")
    return outcome.ok


class JobFailed(ProjectError):
    """A step failed: exit code 1, with the job's last line."""


def _say(line: str) -> None:
    print(line, flush=True)  # the runner reads stdout and stderr through pipes: keep their order


def _as_usage(error: FileError) -> UsageError:
    """`ml run` exits 2 when jobs.yml or the job file can't run (rule 8)."""
    usage = UsageError(str(error))
    usage.file, usage.line, usage.message = error.file, error.line, error.message
    return usage


def run(args) -> None:
    """`ml run JOB` and `ml run --job-file PATH`, with --target, --events and --from-step."""
    from .project import find_project

    if args.job and args.job_file:
        raise UsageError("Give a job name or --job-file, not both.")
    if not args.job and not args.job_file:
        raise UsageError("Name a job to run, like ml run daily, or give --job-file PATH. ml jobs lists the jobs.")
    project = find_project(fetch_parts=True)  # its steps run the project's code in this process (D21.4)
    later: list[Job] = []
    if args.job_file:
        try:
            text = Path(args.job_file).read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as error:
            why = getattr(error, "strerror", None) or "it isn't UTF-8 text"
            raise UsageError(f"--job-file {args.job_file} can't be read ({why}).") from None
        try:
            job = parse_job_file(text, file=args.job_file)
        except FileError as error:
            raise _as_usage(error) from None
    else:
        try:
            jobs = load_jobs(project)
        except FileError as error:
            raise _as_usage(error) from None
        except ProjectError as error:
            raise UsageError(str(error)) from None
        if too_large(project):
            print(f"\n  {TOO_LARGE_NOTE}", file=sys.stderr, flush=True)
        if args.job not in jobs.jobs:
            if jobs.implicit:
                raise UsageError(f"No job named {args.job}: there's no jobs.yml, so the one job is build (ml build).")
            raise UsageError(f"No job named {args.job} in jobs.yml.{suggestion(args.job, list(jobs.jobs))}")
        job = jobs.jobs[args.job]
        later = downstream(jobs, job.name)
    total = len(job.steps)
    if not 1 <= args.from_step <= total:
        raise UsageError(f"--from-step {args.from_step}, but {job.name} has {total} step{'s' * (total != 1)}.")
    target = project.target(args.target)
    writer = _Events(Path(args.events) if args.events else None)
    try:
        outcome = _run(project, job, target, writer, args.from_step, _say)
    finally:
        writer.close()
    if not outcome.ok:
        raise JobFailed(outcome.summary)
    _say("")
    _say(f"  {outcome.summary}")
    if later:
        names = [other.name for other in later]
        listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        _say(f"  Next in the cloud: {listed} run{'s' * (len(names) == 1)} after {job.name}.")
    _say("")


# ---- `ml jobs` -------------------------------------------------------------------------------

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
LABEL = 13  # the width of "next runs    "


def now(project: Project) -> datetime:
    """Now, for `ml jobs`: ML_NOW, else noon of ML_TODAY, else the clock, in the
    project's zone (calendar.now), so tests see fixed next runs."""
    from .calendar import now as calendar_now

    return calendar_now(project.zone())


def _when(moment: datetime, zone_name: str, this_year: int) -> str:
    local = moment.astimezone(_zone(zone_name))
    year = f" {local.year}" if local.year != this_year else ""
    return (f"{_WEEKDAYS[local.weekday()]} {local.day} {_MONTHS[local.month - 1]}{year} "
            f"{local:%H:%M} {local.tzname()}")


def triggers(job: Job) -> list[str]:
    """push, pull request, the schedules with their zone, after: what `ml jobs` lists."""
    found = []
    if job.schedules:
        found.append(f"schedule {', '.join(job.schedules)} ({job.timezone})")
    if job.on_push:
        found.append("push")
    if job.on_pull_request:
        found.append("pull request")
    if job.after:
        found.append(f"after {job.after}")
    return found


def describe(jobs: JobsFile, moment: datetime) -> list[str]:
    """The lines `ml jobs` prints."""
    count = len(jobs.jobs)
    lines = [""]
    if jobs.implicit:
        lines += ["  No jobs.yml, so there is one job: build, on every push.", ""]
    else:
        lines += [f"  jobs.yml · {count} job{'s' * (count != 1)}", ""]
    width = max([len(name) for name in jobs.jobs] + [LABEL - 2]) + 4
    for job in jobs.jobs.values():
        title = job.title if job.title != job.name else ""
        lines.append(f"  {job.name:<{width}}{title}".rstrip())
        lines.append(f"    {'steps':<{LABEL}}{' → '.join(job.steps)}")
        lines.append(f"    {'triggers':<{LABEL}}{' · '.join(triggers(job)) or 'manual only'}")
        if job.schedules:
            upcoming = next_runs(job, moment, 2)
            if upcoming:
                when = " · ".join(_when(m, job.timezone, moment.year) for m in upcoming)
                lines.append(f"    {'next runs':<{LABEL}}{when}")
        extras = []
        if job.environments:
            extras.append(f"{', '.join(job.environments)} only")
        if job.timeout_minutes != DEFAULT_TIMEOUT:
            extras.append(f"timeout {job.timeout_minutes}m")
        if job.retries:
            extras.append(f"retries {job.retries}")
        if extras:
            lines.append(f"    {' · '.join(extras)}")
        lines.append("")
    if not jobs.jobs:
        lines += ["  No jobs yet. Add one under jobs:, like daily: with steps: [ml ingest, ml build].", ""]
    if jobs.implicit:
        lines += ["  Add a jobs.yml to schedule refreshes (docs/jobs.md). Run a job here with ml run JOB.", ""]
    else:
        lines += ["  Schedules run here with ml schedule; pushes run in the cloud. Run a job here with ml run JOB.", ""]
    return lines


def as_json(jobs: JobsFile) -> dict:
    """What `ml jobs --json` prints: the parsed file, snake_case (rule 7)."""
    return {"file": None if jobs.implicit else FILE, "implicit": jobs.implicit,
            "jobs": [asdict(job) for job in jobs.jobs.values()]}


def run_list(args) -> None:
    """`ml jobs [--json]`."""
    from .project import find_project

    project = find_project()
    jobs = load_jobs(project)
    if too_large(project):
        print(f"\n  {TOO_LARGE_NOTE}", file=sys.stderr, flush=True)
    if args.json:
        print(json.dumps(as_json(jobs), indent=2, ensure_ascii=False))
        return
    for line in describe(jobs, now(project)):
        print(line)
