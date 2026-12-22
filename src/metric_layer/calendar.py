"""The calendar: hours, fiscal years and fiscal quarters (contract Part 11, D11).

A stub from F0-seams-11 that keeps today's behaviour: the calendar year, with no
fiscal settings. ml.yml's `calendar:` reaches parse() with its lines, and any
setting in it says fiscal calendars aren't built yet. PD1 owns this module from
that commit on and fills it behind the same calls.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import TYPE_CHECKING, Any, Literal, Mapping

from .files import FileError, ProjectError

if TYPE_CHECKING:
    from .project import Project

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"


@dataclass(frozen=True)
class YearEnd:
    """How a year of weeks ends: last_saturday_of_january, nearest_saturday_to_january_31."""

    weekday: int  # 0 is Monday
    month: int
    rule: Literal["last", "nearest"]
    day: int | None = None  # for "nearest"


@dataclass(frozen=True)
class Calendar:
    kind: Literal["calendar", "months", "weeks"] = "calendar"  # "calendar": no fiscal settings
    start_month: int = 1
    weeks: tuple[int, int, int] | None = None  # (4, 4, 5)
    year_end: YearEnd | None = None
    named_by: Literal["end", "start"] = "end"

    def _calendar_only(self) -> None:
        if self.kind != "calendar" or self.start_month != 1:
            raise ProjectError("Fiscal calendars aren't built yet in this branch.")

    def fiscal_year_start(self, day: date) -> date:
        self._calendar_only()
        return date(day.year, 1, 1)

    def fiscal_quarter_start(self, day: date) -> date:
        self._calendar_only()
        return date(day.year, 3 * ((day.month - 1) // 3) + 1, 1)

    def fiscal_month_start(self, day: date) -> date:
        self._calendar_only()
        return date(day.year, day.month, 1)

    def label(self, grain: str, start: date) -> str:
        self._calendar_only()
        if grain == "year":
            return str(start.year)
        if grain == "quarter":
            return f"Q{(start.month - 1) // 3 + 1} {start.year}"
        return start.isoformat()


CALENDAR = Calendar()


def parse(raw: Mapping | None, file: str, lines: Mapping) -> Calendar:
    """ml.yml's calendar: as a Calendar. The stub knows only the calendar year."""
    if not raw:
        return CALENDAR
    first = next(iter(raw))
    line = lines.get(first, 1) if isinstance(lines, Mapping) else 1
    raise FileError(file, line, "Fiscal calendars (calendar: in ml.yml) aren't built yet in this branch.")


def from_payload(data: object) -> Calendar:
    """The Calendar a payload describes (build.json's or bundle.json's "calendar").
    The stub knows only the calendar year, {"kind": "calendar"}."""
    if isinstance(data, Mapping) and data.get("kind") == "calendar":
        return CALENDAR
    raise ProjectError("The build's calendar can't be read. Run ml build again.")


def dbt_vars(project: Project) -> dict:
    """Variables for dbt's --vars next to ml_today ({"ml_fiscal": {...}} once built)."""
    return {}


def now(zone: str, env: Mapping[str, str] | None = None) -> datetime:
    """Now in the project's zone: ML_NOW (YYYY-MM-DDTHH:MM, seconds optional), else
    noon of ML_TODAY, else the clock (tests stay deterministic)."""
    from zoneinfo import ZoneInfo

    env = os.environ if env is None else env
    tz = ZoneInfo(zone)
    fixed = env.get("ML_NOW")
    if fixed:
        try:
            moment = datetime.fromisoformat(fixed)
        except ValueError:
            moment = None
        if moment is None or moment.tzinfo is not None or len(fixed) not in (16, 19) or fixed[10] != "T":
            raise ProjectError(f"ML_NOW must be a time like 2026-12-18T14:30 or 2026-12-18T14:30:15, not {fixed!r}.")
        return moment.replace(tzinfo=tz)
    from .project import today_override

    today = today_override(env)
    if today is not None:
        return datetime.combine(today, time(12, 0), tzinfo=tz)
    return datetime.now(tz)


def describe(workspace: Any) -> dict:
    """Top-level keys the describe tool adds (calendar, now). None until built."""
    return {}
