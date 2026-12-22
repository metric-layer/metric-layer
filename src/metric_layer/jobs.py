"""jobs.yml, `ml run` and `ml jobs` (track P5-jobs; contract 2.3).

A job is a list of ml steps (`ml ingest`, `ml build`) and its triggers: a push,
cron schedules in a time zone, or `after` another job. The cloud reads jobs.yml
with `parse_jobs` and computes fire times with `next_runs` and `due`; its runner
runs a job's snapshot with `ml run --job-file`, so a laptop and the cloud run the
same steps with the same messages.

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
    "parse_jobs",
    "load_jobs",
    "jobs_for",
    "downstream",
    "next_runs",
    "due",
    "parse_job_file",
    "parse_step",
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
JOB_KEYS = ("title", "steps", "schedule", "timezone", "on_push", "after", "environments", "retries", "timeout")
JOB_FILE_KEYS = ("name", "title", "steps", "retries", "timeout_minutes")
STEP_COMMANDS = ("ingest", "build")
STEP_FLAGS = {"ingest": ("sources", "full_refresh"), "build": ("select", "exclude")}
STEP_TAKES = {"ingest": "source names and --full-refresh", "build": "--select and --exclude"}
STEPS_ARE = "Steps are ml ingest or ml build."
REFUSED_FLAGS = {
    "target": "The target comes from the environment; leave out --target.",
    "bundle": "The cloud bundles each build itself; leave out --bundle.",
}
SHELL_OPERATORS = frozenset({"&&", "||", "|", "|&", ";", ";;", "&", ">", ">>", "<", "<<", "<<<", "&>", ">&", "2>", "2>>", "2>&1"})
NOTHING_CHANGED = "Nothing was changed."
MAX_STEP_CHARACTERS = 4_000  # 40 selectors of 100 characters fit; argparse slows down on far longer lines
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
    line: int  # the job's line in jobs.yml; 1 in a job file; 0 for the implicit job


@dataclass(frozen=True)
class JobsFile:
    jobs: dict[str, Job]
    implicit: bool  # True when jobs.yml is missing


def implicit_jobs() -> JobsFile:
    """What a project without jobs.yml has: `build: {steps: [ml build], on_push: true}`."""
    build = Job("build", "build", ("ml build",), (), "UTC", True, None, None, 0, DEFAULT_TIMEOUT, 0)
    return JobsFile(jobs={"build": build}, implicit=True)


def jobs_for(jobs: JobsFile, environment: str) -> list[Job]:
    """The jobs that run in a cloud environment (`environments:`; default all)."""
    return [job for job in jobs.jobs.values() if job.environments is None or environment in job.environments]


def downstream(jobs: JobsFile, name: str) -> list[Job]:
    """The jobs whose `after` names this job, in file order."""
    return [job for job in jobs.jobs.values() if job.after == name]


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


def _fire_times(job: Job, after: datetime) -> Iterator[datetime]:
    """Every schedule's moments after `after`, merged, once each, as aware UTC.
    Texts that are the same schedule ("*/15" and "0-59/15") are followed once."""
    texts = {_cron(check_schedule(text)).key: check_schedule(text) for text in job.schedules}
    zone = _zone(job.timezone or "UTC")
    streams = [_schedule_times(text, zone, after) for text in texts.values()]
    last = None
    for moment in heapq.merge(*streams):
        if moment != last:
            last = moment
            yield moment.replace(tzinfo=_UTC)


def next_runs(job: Job, after: datetime, count: int = 1) -> list[datetime]:
    """The job's next `count` fire times after `after`, aware, in UTC. Empty for a
    job without a schedule."""
    _aware(after, "after")
    if count <= 0 or not job.schedules:
        return []
    found: list[datetime] = []
    for moment in _fire_times(job, after):
        found.append(moment)
        if len(found) == count:
            break
    return found


def due(job: Job, since: datetime, until: datetime) -> list[datetime]:
    """The fire times after `since`, up to and including `until`, aware, in UTC,
    in order. The cloud's tick runs a job once, for the latest of them (3.8.3)."""
    _aware(since, "since")
    _aware(until, "until")
    if until <= since or not job.schedules:
        return []
    found: list[datetime] = []
    for moment in _fire_times(job, since):
        if moment > until:
            break
        found.append(moment)
    return found


# ---- steps -----------------------------------------------------------------------------------


class _ArgumentError(Exception):
    pass


def _step_parsers() -> tuple[argparse.ArgumentParser, dict[str, argparse.ArgumentParser]]:
    """ml's own argument parser, made to raise instead of printing and exiting, so a
    step is valid exactly when the command line is."""
    from .cli import parser

    root = parser()

    def fail(message: str = "") -> None:
        raise _ArgumentError(message)

    def leave(status: int = 0, message: str | None = None) -> None:
        raise _ArgumentError(message or "help")

    commands: dict[str, argparse.ArgumentParser] = {}
    for action in root._actions:  # argparse keeps subcommands here; stable since Python 2.7
        if isinstance(action, argparse._SubParsersAction):
            commands.update(action.choices)
    for each in (root, *commands.values()):
        each.error = fail
        each.exit = leave
        each.print_help = each.print_usage = lambda file=None: None
    return root, commands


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
        if command not in self._defaults:
            self._defaults[command] = vars(self.parsers()[0].parse_args([command]))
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
        text = "".join(" " if ch.isspace() else ch for ch in text)  # tabs and non-breaking spaces are spaces
        shown = " ".join(text.split())
        try:
            tokens = shlex.split(text)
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
        command = tokens[1] if len(tokens) > 1 else ""
        if command not in STEP_COMMANDS:
            if command == "run":
                raise ValueError(f"A step can't run another job. {STEPS_ARE} To run a job after another, give it after:.")
            if command in commands:
                raise ValueError(f"ml {command} can't be a step. {STEPS_ARE}")
            close = difflib.get_close_matches(command, STEP_COMMANDS, n=1)
            hint = f" Did you mean ml {close[0]}?" if close else ""
            raise ValueError(f'Unknown step "{shown}". {STEPS_ARE}{hint}')
        sub = commands[command]
        flags = [option for action in sub._actions for option in action.option_strings if option.startswith("--")]
        for token in tokens[2:]:
            if token == "--":
                break
            if not token.startswith("--"):
                continue
            name = token.split("=", 1)[0]
            matches = [name] if name in flags else [flag for flag in flags if flag.startswith(name)]
            refused = [flag[2:].replace("-", "_") for flag in matches if flag[2:].replace("-", "_") in REFUSED_FLAGS]
            if len(matches) == 1 and refused:  # --target and --bundle get their fix, with or without a value
                raise ValueError(REFUSED_FLAGS[refused[0]])
            if name in flags:
                continue
            if matches == ["--help"]:
                raise ValueError(f"ml {command} in a step takes {STEP_TAKES[command]}; leave out --help.")
            # argparse takes --sel for --select; files keep full names, so a later flag can't make them ambiguous
            if len(matches) == 1:
                raise ValueError(f"Write flags in full in steps: {matches[0]}, not {name}. A shorter form could "
                                 "mean another flag in a later ml.")
            if matches:
                raise ValueError(f"Write flags in full in steps: {name} could be {' or '.join(matches)}.")
        try:
            args = root.parse_args(tokens[1:])
        except _ArgumentError as error:
            raise ValueError(self._explain(command, sub, tokens, shown, str(error))) from None
        defaults = self.defaults(command)
        for dest, value in vars(args).items():
            if value == defaults.get(dest) or dest in STEP_FLAGS[command]:
                continue
            if dest in REFUSED_FLAGS:
                raise ValueError(REFUSED_FLAGS[dest])
            flag = _flag_of(sub, dest)
            raise ValueError(f"ml {command} in a step takes {STEP_TAKES[command]}; leave out {flag}.")
        if command == "build":
            for flag, selectors in (("--select", args.select or []), ("--exclude", args.exclude or [])):
                if len(selectors) > MAX_SELECTORS:
                    raise ValueError(f"{flag} takes at most {MAX_SELECTORS} selectors.")
                for selector in selectors:
                    if not SELECTOR.match(selector):
                        raise ValueError(f'"{selector}" isn\'t a dbt selector. {SELECTOR_RULE}')
            words = ["ml", "build"]
            words += ["--select", *args.select] if args.select else []
            words += ["--exclude", *args.exclude] if args.exclude else []
        else:
            for source in args.sources:
                if not SOURCE_NAME.match(source) or len(source) > MAX_SOURCE_NAME:
                    raise ValueError(f'"{source}" isn\'t a source name. Sources are the files in ingestion/: a '
                                     f"lowercase letter, then lowercase letters, digits and _, at most {MAX_SOURCE_NAME} "
                                     "characters.")
            words = ["ml", "ingest", *args.sources] + (["--full-refresh"] if args.full_refresh else [])
        normal = shlex.join(words)
        if vars(root.parse_args(shlex.split(normal)[1:])) != vars(args):  # what the cloud stores must read back the same
            raise ValueError(f'"{shown}" can\'t be kept as written. Write it as one ml command with its flags in full.')
        return normal, args

    @staticmethod
    def _explain(command: str, sub: argparse.ArgumentParser, tokens: list[str], shown: str, message: str) -> str:
        takes = STEP_TAKES[command]
        allowed = [f"--{dest.replace('_', '-')}" for dest in STEP_FLAGS[command] if dest != "sources"]
        if message.startswith("unrecognized arguments:"):
            extra = message.split(":", 1)[1].split()
            first = extra[0] if extra else ""
            if first.startswith("-"):
                name = first.split("=", 1)[0]
                close = difflib.get_close_matches(name, allowed, n=1)
                hint = f" Did you mean {close[0]}?" if close else ""
                return f'Unknown flag {name} in "{shown}". ml {command} in a step takes {takes}.{hint}'
            if command == "build":
                return f"ml build takes no names. To build part of the pipeline, use --select {first}."
        if message == "help" or any(token in ("-h", "--help") or token.startswith("--h") and "--help".startswith(token)
                                    for token in tokens[2:]):
            return f"ml {command} in a step takes {takes}; leave out --help."
        needs = re.match(r"argument (--[a-z-]+)(?:/[^:]*)?: expected at least one argument", message)
        if needs:
            return f"{needs.group(1)} needs at least one selector, like {needs.group(1)} tag:slow."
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
            raise FileError(file, line, "Unknown setting on. jobs.yml has no on:; use on_push: true, schedule: or after:.")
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
    zone, on_push, after, environments, retries, timeout = "UTC", False, None, None, 0, DEFAULT_TIMEOUT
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
               timeout_minutes=timeout, line=line)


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
        self.file = None
        if path is not None:
            try:
                self.file = open(path, "w", encoding="utf-8")
            except OSError as error:
                raise UsageError(f"--events {path} can't be written ({error.strerror or error}).") from None

    def write(self, event: str, **fields) -> None:
        if self.file is None:
            return
        at = datetime.now(_UTC).isoformat(timespec="seconds")
        self.file.write(json.dumps({"event": event, **fields, "at": at}, ensure_ascii=False) + "\n")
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


def _run_step(project: Project, target: Target, step: str, say: Callable[[str], None]) -> None:
    """Runs one checked step in this process, as its command would."""
    _, args = _Steps().check(step)
    if args.command == "build":
        from .build import build

        build(project, say, target=target, select=args.select or (), exclude=args.exclude or ())
        return
    from . import ingest

    ingest_sources = getattr(ingest, "ingest", None)
    if ingest_sources is None:  # until P3's ml ingest merges
        raise ProjectError("ml ingest isn't built yet in this branch.")
    results = ingest_sources(project, target, sources=list(args.sources) or None,
                             full_refresh=bool(args.full_refresh), say=say)
    failed = [result for result in results or [] if not getattr(result, "ok", True)]
    if failed:
        raise ProjectError("\n".join(f"{getattr(r, 'source', 'A source')}: {getattr(r, 'error', None) or 'failed'}"
                                     for r in failed))


def _run(project: Project, job: Job, target: Target, events: _Events, from_step: int,
         say: Callable[[str], None]) -> _Outcome:
    from .lock import project_lock

    total = len(job.steps)
    if not 1 <= from_step <= total:
        raise UsageError(f"--from-step {from_step}, but {job.name} has {total} step{'s' * (total != 1)}.")
    with project_lock(project, f"ml run {job.name}"):
        started = time.monotonic()
        where = "" if target.name == "local" else f" ({target.label})"
        say("")
        say(f"  Job {job.name} · {total} step{'s' * (total != 1)}{where}")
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
                try:
                    _run_step(project, target, command, say)
                except KeyboardInterrupt:
                    events.write("step_finished", index=index, command=command, attempt=attempt, ok=False,
                                 seconds=_seconds(time.monotonic() - began), error="Stopped with Ctrl+C.")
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
                                 seconds=_seconds(time.monotonic() - began), error=f"{type(caught).__name__}: {caught}")
                    events.write("job_finished", job=job.name, ok=False, failed_step=index,
                                 seconds=_seconds(time.monotonic() - started))
                    raise
                seconds = _seconds(time.monotonic() - began)
                if error is None:
                    events.write("step_finished", index=index, command=command, attempt=attempt, ok=True,
                                 seconds=seconds)
                    break
                text = str(error) if isinstance(error, ProjectError) else f"{type(error).__name__}: {error}"
                events.write("step_finished", index=index, command=command, attempt=attempt, ok=False,
                             seconds=seconds, error=text)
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
    project = find_project()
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
    """push, the schedules with their zone, after: what `ml jobs` lists."""
    found = []
    if job.schedules:
        found.append(f"schedule {', '.join(job.schedules)} ({job.timezone})")
    if job.on_push:
        found.append("push")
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
        lines += ["  Schedules and pushes run in the cloud. Run a job here with ml run JOB.", ""]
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
