"""Fiscal calendars and "now" (contract Part 11, D11.2 to D11.4).

ml.yml's `calendar:` makes a Calendar, which every fiscal date in ml comes from:

- No settings: the calendar year (kind "calendar"). No fiscal grain is offered.
- A year of months (kind "months"): `fiscal_year_starts`, a month name or 1 to 12.
  Quarters are three months; fiscal months are calendar months, so there is no
  Fiscal month grain.
- A year of weeks (kind "weeks"): `fiscal_weeks` (4-4-5, 4-5-4 or 5-4-4) with
  `fiscal_year_ends` (last_saturday_of_january, nearest_saturday_to_january_31). A
  year has 52 or 53 whole weeks, a quarter 13, months follow the pattern, and a 53rd
  week joins the year's last month. Its weeks start the day after the year-end
  weekday, which only the fiscal grains use.

`fiscal_year_named_by` says whether FY2027 is the year that ends in 2027 (end, the
default) or the one that starts in it (start). A year of weeks is named by the year
its rule ends it in (the Saturday nearest 31 December 2026 ends FY2026 even when it
falls on 2 January 2027). Labels use two digits: FY27, Q4 FY27, P11 FY27.

A period is known by its first day: start() finds it, shift() and following() move
by whole periods, label() names it. The build gives dbt the same calendar (dbt_vars,
the variable ml_fiscal), and the project's daily time spine computes the same first
days with the ml_fiscal_columns() macro (dbt_macros/ml_calendar.sql, which dbtmacros writes);
tests compare the two for every day from 2000 to 2040.
"""

from __future__ import annotations

import difflib
import functools
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any, Literal, Mapping, NoReturn

from .files import FileError, ProjectError, check_keys

if TYPE_CHECKING:
    from .project import Project

MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
SHORT_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# The days a fiscal_year_ends rule may name in each month: every year has them (28 in February).
MONTH_DAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
PATTERNS = {"4-4-5": (4, 4, 5), "4-5-4": (4, 5, 4), "5-4-4": (5, 4, 4)}
KINDS = ("calendar", "months", "weeks")
GRAINS = ("fiscal_month", "fiscal_quarter", "fiscal_year")
KEYS = ("fiscal_year_starts", "fiscal_year_named_by", "fiscal_weeks", "fiscal_year_ends")
WEEK_KEYS = ("fiscal_weeks", "fiscal_year_ends")
# A year of weeks reaches dbt as the first day of every fiscal year holding a day of
# these years (D11.4): ml_fiscal_columns() looks each day up among them.
DBT_YEARS = (1990, 2100)
DAY = timedelta(days=1)

MONTH_ERROR = "fiscal_year_starts must be a month, like february or 2."
BOTH_ERROR = ("Use fiscal_year_starts for a year of months, or fiscal_weeks with fiscal_year_ends for a year of "
              "weeks, not both.")
NAMED_BY_ERROR = "fiscal_year_named_by must be end or start."
WEEKS_ERROR = "fiscal_weeks must be 4-4-5, 4-5-4 or 5-4-4."
YEAR_ENDS_ERROR = "fiscal_year_ends must be like last_saturday_of_january or nearest_saturday_to_january_31."
NEEDS_YEAR_END = "fiscal_weeks needs fiscal_year_ends, like fiscal_year_ends: last_saturday_of_january."
NEEDS_WEEKS = "fiscal_year_ends needs fiscal_weeks, like fiscal_weeks: 4-4-5."
NO_FISCAL_MONTHS = ("Fiscal months need a year of weeks (fiscal_weeks in ml.yml). In a year of months, fiscal "
                    "months are calendar months.")
SPINE_ERROR = ("calendar: needs fiscal columns in your daily time spine. Add {{ ml_fiscal_columns('date_day') }} "
               "to its select and the custom_granularities in docs/calendars.md.")

_YEAR_END = re.compile(r"(?:last_(?P<last_weekday>[a-z]+)_of_(?P<last_month>[a-z]+)"
                       r"|nearest_(?P<near_weekday>[a-z]+)_to_(?P<near_month>[a-z]+)_(?P<day>[0-9]{1,2}))")


@dataclass(frozen=True)
class YearEnd:
    """How a year of weeks ends: last_saturday_of_january, nearest_saturday_to_january_31."""

    weekday: int  # 0 is Monday
    month: int
    rule: Literal["last", "nearest"]
    day: int | None = None  # for "nearest"

    def __post_init__(self) -> None:
        if self.rule not in ("last", "nearest") or self.weekday not in range(7) or self.month not in range(1, 13):
            raise ValueError(f"Not a year end: {self!r}.")
        if (self.rule == "nearest") != (self.day is not None):
            raise ValueError("A nearest_ year end names a day; a last_ one doesn't.")
        if self.day is not None and self.day not in range(1, MONTH_DAYS[self.month - 1] + 1):
            raise ValueError(f"Not a day of every year: {MONTHS[self.month - 1]} {self.day}.")

    @property
    def text(self) -> str:
        """As ml.yml writes it: last_saturday_of_january."""
        weekday, month = WEEKDAYS[self.weekday], MONTHS[self.month - 1]
        if self.rule == "last":
            return f"last_{weekday}_of_{month}"
        return f"nearest_{weekday}_to_{month}_{self.day}"

    @property
    def words(self) -> str:
        """In a sentence: the last Saturday of January, the Saturday nearest 31 January."""
        weekday, month = WEEKDAYS[self.weekday].capitalize(), MONTHS[self.month - 1].capitalize()
        if self.rule == "last":
            return f"the last {weekday} of {month}"
        return f"the {weekday} nearest {self.day} {month}"

    def nominal(self, year: int) -> date:
        """The day the rule is about in `year`: the month's last day, or the day named."""
        if self.rule == "nearest":
            return date(year, self.month, self.day)
        return date(year, 12, 31) if self.month == 12 else date(year, self.month + 1, 1) - DAY

    def in_year(self, year: int) -> date:
        """The last day of the fiscal year this rule ends in `year` (the nearest weekday
        may fall a few days into the next month, or the next year)."""
        return _year_end(self, year)


@functools.lru_cache(maxsize=4096)
def _year_end(rule: YearEnd, year: int) -> date:
    nominal = rule.nominal(year)
    back = (nominal.weekday() - rule.weekday) % 7  # days back to the weekday
    if rule.rule == "last" or back <= 3:
        return nominal - timedelta(days=back)
    return nominal + timedelta(days=7 - back)


@dataclass(frozen=True)
class Calendar:
    kind: Literal["calendar", "months", "weeks"] = "calendar"  # "calendar": no fiscal settings
    start_month: int = 1
    weeks: tuple[int, int, int] | None = None  # (4, 4, 5)
    year_end: YearEnd | None = None
    named_by: Literal["end", "start"] = "end"
    line: int = field(default=1, compare=False, repr=False)  # ml.yml's line of the first calendar setting

    def __post_init__(self) -> None:
        if self.kind not in KINDS or self.named_by not in ("end", "start"):
            raise ValueError(f"Not a calendar: {self!r}.")
        if self.kind == "weeks":
            weeks = tuple(self.weeks or ())
            if weeks not in PATTERNS.values() or not isinstance(self.year_end, YearEnd):
                raise ValueError("A year of weeks needs weeks like (4, 4, 5) and a year_end.")
            object.__setattr__(self, "weeks", weeks)  # a list from JSON is kept as a tuple
        elif self.weeks is not None or self.year_end is not None:
            raise ValueError("Only a year of weeks has weeks and a year_end.")
        elif isinstance(self.start_month, bool) or self.start_month not in range(1, 13):
            raise ValueError("start_month is a month from 1 to 12.")
        elif self.kind == "calendar" and self.start_month != 1:
            raise ValueError("The calendar year starts in January; a fiscal year from another month is kind months.")

    # ---- what the calendar offers ------------------------------------------------------

    @property
    def fiscal(self) -> bool:
        """True when ml.yml sets a fiscal calendar."""
        return self.kind != "calendar"

    @property
    def week_start(self) -> int | None:
        """The weekday a year of weeks' weeks start on (0 is Monday): the day after
        the year-end weekday. None for months."""
        return (self.year_end.weekday + 1) % 7 if self.kind == "weeks" else None

    @property
    def grains(self) -> tuple[str, ...]:
        """The fiscal grains offered: none for the calendar year, quarters and years
        for a year of months, and months too for a year of weeks."""
        return {"weeks": GRAINS, "months": GRAINS[1:]}.get(self.kind, ())

    # ---- the spine's columns (D11.4): each period's first day ------------------------

    def fiscal_year_start(self, day: date) -> date:
        return self._year(day)[1]

    def fiscal_quarter_start(self, day: date) -> date:
        _, first, quarter, _ = self._place(day)
        if self.kind == "weeks":
            return first + timedelta(weeks=13 * quarter)
        return _add_months(first, 3 * quarter)

    def fiscal_month_start(self, day: date) -> date:
        """Weeks: the month of the pattern (P1 to P12). Months: the calendar month."""
        if self.kind != "weeks":
            return _as_date(day).replace(day=1)
        _, first, _, month = self._place(day)
        return first + timedelta(weeks=self._weeks_before(month))

    # ---- periods by grain, for ranges ------------------------------------------------

    def start(self, day: date, grain: str) -> date:
        """The first day of the fiscal_month, fiscal_quarter or fiscal_year holding `day`."""
        self._check_grain(grain)
        if grain == "fiscal_year":
            return self.fiscal_year_start(day)
        if grain == "fiscal_quarter":
            return self.fiscal_quarter_start(day)
        return self.fiscal_month_start(day)

    def shift(self, start: date, grain: str, count: int) -> date:
        """The first day of the period `count` periods after the one holding `start`
        (before it when count is negative). Raises ValueError past the years 1 to 9999."""
        self._check_grain(grain)
        if isinstance(count, bool) or not isinstance(count, int):
            raise TypeError("count must be a whole number.")
        if self.kind != "weeks":
            months = 3 if grain == "fiscal_quarter" else 12
            return _add_months(self.start(start, grain), months * count)
        year, _, quarter, month = self._place(start)
        if grain == "fiscal_year":
            return self._first_day(year + count)
        if grain == "fiscal_quarter":
            year, quarter = divmod(year * 4 + quarter + count, 4)
            return self._first_day(year) + timedelta(weeks=13 * quarter)
        year, month = divmod(year * 12 + month + count, 12)
        return self._first_day(year) + timedelta(weeks=self._weeks_before(month))

    def following(self, start: date, grain: str) -> date:
        """The first day of the next period."""
        return self.shift(start, grain, 1)

    def end(self, day: date, grain: str) -> date:
        """The last day of the period holding `day`."""
        return self.following(day, grain) - DAY

    def weeks_in_year(self, day: date) -> int:
        """52 or 53 for a year of weeks; a year of months has no whole weeks (0)."""
        if self.kind != "weeks":
            return 0
        _, first, following = self._year(day)
        return (following - first).days // 7

    # ---- names --------------------------------------------------------------------------

    def year_name(self, day: date) -> int:
        """The fiscal year holding `day`, as a number: 2027 for FY27."""
        year, first, _ = self._year(day)
        if self.named_by == "end":
            return year
        if self.kind == "weeks":
            return (self.year_end.nominal(year - 1) + DAY).year
        return first.year

    def label(self, grain: str, start: date) -> str:
        """The period's name: "FY27", "Q4 FY27", "P11 FY27" (calendar years and
        quarters: "2026", "Q4 2026"; any other grain: the day itself)."""
        if grain == "year":
            return str(start.year)
        if grain == "quarter":
            return f"Q{(start.month - 1) // 3 + 1} {start.year}"
        if grain not in GRAINS:
            return start.isoformat()
        self._check_grain(grain)
        year = f"FY{self.year_name(start) % 100:02d}"
        if grain == "fiscal_year":
            return year
        _, _, quarter, month = self._place(start)
        return f"Q{quarter + 1} {year}" if grain == "fiscal_quarter" else f"P{month + 1} {year}"

    def describe_label(self, today: date | None = None) -> str:
        """One line about the calendar, with the fiscal year holding `today` (D11.8):
        Fiscal year starts 1 Feb (FY27 = Feb 2026 – Jan 2027)."""
        if self.kind == "calendar":
            return "Calendar years: ml.yml sets no fiscal calendar"
        today = today or _today()
        _, first, following = self._year(today)
        last = following - DAY
        name = f"FY{self.year_name(today) % 100:02d}"
        if self.kind == "months":
            return (f"Fiscal year starts 1 {SHORT_MONTHS[self.start_month - 1]} "
                    f"({name} = {_month_text(first)} – {_month_text(last)})")
        return (f"{_pattern_text(self.weeks)} weeks, the year ends on {self.year_end.words} "
                f"({name} = {_day_text(first)} – {_day_text(last)})")

    # ---- what other parts are given ----------------------------------------------------

    def payload(self, today: date | None = None) -> dict:
        """The calendar as GET /project and list_metrics give it (D11.8):
        {"kind": "months", "fiscalYearStarts": 2, "namedBy": "end", "label": "…"}. A year
        of weeks gives fiscalWeeks and fiscalYearEnds instead; the calendar year,
        {"kind": "calendar"}. from_payload() reads it back."""
        if self.kind == "calendar":
            return {"kind": "calendar"}
        found: dict = {"kind": self.kind}
        if self.kind == "months":
            found["fiscalYearStarts"] = self.start_month
        else:
            found.update(fiscalWeeks=_pattern_text(self.weeks), fiscalYearEnds=self.year_end.text)
        found.update(namedBy=self.named_by, label=self.describe_label(today))
        return found

    def dbt_vars(self) -> dict:
        """dbt's --vars for this calendar (D11.4), read by ml_fiscal_columns(): nothing
        for the calendar year; a year of months gives its first month; a year of weeks
        gives each fiscal year's first day (every year holding a day of 1990 to 2100)
        and the last day they cover, with the week pattern."""
        if self.kind == "calendar":
            return {}
        if self.kind == "months":
            return {"ml_fiscal": {"kind": "months", "start_month": self.start_month, "named_by": self.named_by}}
        first = self._year(date(DBT_YEARS[0], 1, 1))[0]
        last = self._year(date(DBT_YEARS[1], 12, 31))[0]
        return {"ml_fiscal": {
            "kind": "weeks",
            "weeks": list(self.weeks),
            "year_ends": self.year_end.text,
            "named_by": self.named_by,
            "year_starts": [self._first_day(year).isoformat() for year in range(first, last + 1)],
            "last_day": (self._first_day(last + 1) - DAY).isoformat(),
        }}

    # ---- the arithmetic -----------------------------------------------------------------

    def _check_grain(self, grain: str) -> None:
        if grain not in GRAINS:
            raise ProjectError(f"{grain} isn't a fiscal grain. Use fiscal_month, fiscal_quarter or fiscal_year.")
        if grain == "fiscal_month" and self.kind != "weeks":
            raise ProjectError(NO_FISCAL_MONTHS)

    def _year(self, day: date) -> tuple[int, date, date]:
        """The fiscal year holding `day`: the year it ends in (by its rule, for weeks),
        its first day, and the next year's first day."""
        day = _as_date(day)
        if self.kind == "weeks":
            year = day.year - 1  # the year before ended at the latest a few days into this one
            while _year_end(self.year_end, year) < day:
                year += 1
            return year, self._first_day(year), self._first_day(year + 1)
        first = date(day.year if day.month >= self.start_month else day.year - 1, self.start_month, 1)
        following = _add_months(first, 12)
        return (following - DAY).year, first, following

    def _first_day(self, year: int) -> date:
        """A year of weeks: the first day of the fiscal year that ends in `year`."""
        return _year_end(self.year_end, year - 1) + DAY

    def _place(self, day: date) -> tuple[int, date, int, int]:
        """(the year it ends in, its first day, the quarter 0 to 3, the month 0 to 11)."""
        day = _as_date(day)
        year, first, _ = self._year(day)
        if self.kind != "weeks":
            months = (day.year - first.year) * 12 + day.month - first.month
            return year, first, months // 3, months
        week = (day - first).days // 7  # 0 to 52
        quarter = min(week // 13, 3)  # the 53rd week stays in the fourth quarter...
        within = week - 13 * quarter
        a, b, _ = self.weeks
        month = 0 if within < a else 1 if within < a + b else 2  # ...and in its last month
        return year, first, quarter, 3 * quarter + month

    def _weeks_before(self, month: int) -> int:
        """Weeks from the year's first day to the first day of month 0 to 11."""
        quarter, index = divmod(month, 3)
        return 13 * quarter + sum(self.weeks[:index])


CALENDAR = Calendar()


def _as_date(day: object) -> date:
    """A date; a datetime gives its own (local) date."""
    if isinstance(day, datetime):
        return day.date()
    if not isinstance(day, date):
        raise TypeError("day must be a date.")
    return day


def _add_months(day: date, months: int) -> date:
    """The 1st of the month `months` after the month of `day` (the 1st)."""
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def _pattern_text(weeks: tuple[int, ...]) -> str:
    return "-".join(str(n) for n in weeks)


def _month_text(day: date) -> str:
    return f"{SHORT_MONTHS[day.month - 1]} {day.year}"


def _day_text(day: date) -> str:
    return f"{day.day} {SHORT_MONTHS[day.month - 1]} {day.year}"


def _today() -> date:
    from .project import today_override

    return today_override(os.environ) or date.today()


# ---- ml.yml's calendar: -----------------------------------------------------------------


def parse(raw: Mapping | None, file: str, lines: Mapping) -> Calendar:
    """ml.yml's calendar: (its settings without the line bookkeeping) as a Calendar.
    `lines` holds each setting's line; a mistake raises FileError(file, line, sentence)."""
    lines = lines if isinstance(lines, Mapping) else {}
    if isinstance(raw, Mapping):  # load_yaml's mapping itself works too: its lines are used
        if not lines and isinstance(raw.get("__lines__"), Mapping):
            lines = raw["__lines__"]
        raw = {key: value for key, value in raw.items() if not (isinstance(key, str) and key.startswith("__"))}
    if not raw:
        return CALENDAR
    first_line = min((n for n in lines.values() if isinstance(n, int) and not isinstance(n, bool)), default=1)

    def line(key: object) -> int:
        found = lines.get(key) if isinstance(key, str) else None
        return found if isinstance(found, int) and not isinstance(found, bool) else first_line

    def fail(key: object, message: str) -> NoReturn:
        raise FileError(file, line(key), message)

    if not isinstance(raw, Mapping):
        raise FileError(file, first_line, "calendar is a mapping, like:\n  calendar:\n    fiscal_year_starts: february")
    check_keys(dict(raw), KEYS, fail)
    weekly = [key for key in WEEK_KEYS if key in raw]
    if "fiscal_year_starts" in raw and weekly:
        raise FileError(file, max(line("fiscal_year_starts"), min(line(key) for key in weekly)), BOTH_ERROR)

    start_month, named_by, weeks, year_end = 1, "end", None, None
    for key, value in raw.items():  # in the file's order, so the first mistake is reported
        if key == "fiscal_year_starts":
            start_month = _month(value)
            if start_month is None:
                fail(key, MONTH_ERROR + _did_you_mean(value, MONTHS))
        elif key == "fiscal_year_named_by":
            named_by = value.strip().lower() if isinstance(value, str) else None
            if named_by not in ("end", "start"):
                fail(key, NAMED_BY_ERROR)
        elif key == "fiscal_weeks":
            weeks = PATTERNS.get(value.strip()) if isinstance(value, str) else None
            if weeks is None:
                fail(key, WEEKS_ERROR)
        elif key == "fiscal_year_ends":
            try:
                year_end = _parse_year_end(value)
            except ValueError as error:
                fail(key, str(error))
    if weeks is not None and year_end is None:
        fail("fiscal_weeks", NEEDS_YEAR_END)
    if year_end is not None and weeks is None:
        fail("fiscal_year_ends", NEEDS_WEEKS)
    at = min(line(key) for key in raw)
    if weeks is not None:
        return Calendar("weeks", weeks=weeks, year_end=year_end, named_by=named_by, line=at)
    return Calendar("months", start_month=start_month, named_by=named_by, line=at)


def _month(value: object) -> int | None:
    """1 to 12 from 2, "2", "february", "February" or "feb"; None for anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip().lower()
        if text.isdigit():
            value = int(text)
        else:
            names = [name for name in MONTHS if text in (name, name[:3])]
            return MONTHS.index(names[0]) + 1 if names else None
    return value if isinstance(value, int) and 1 <= value <= 12 else None


def _did_you_mean(value: object, names: tuple[str, ...]) -> str:
    if not isinstance(value, str):
        return ""
    close = difflib.get_close_matches(value.strip().lower(), names, n=1)
    return f" Did you mean {close[0]}?" if close else ""


def _parse_year_end(value: object) -> YearEnd:
    """last_<weekday>_of_<month> or nearest_<weekday>_to_<month>_<day>; ValueError says
    what is wrong."""
    text = value.strip().lower() if isinstance(value, str) else ""
    found = _YEAR_END.fullmatch(text)
    if not found:
        raise ValueError(YEAR_ENDS_ERROR)
    rule = "last" if found.group("last_weekday") else "nearest"
    weekday_word = found.group("last_weekday") or found.group("near_weekday")
    month_word = found.group("last_month") or found.group("near_month")
    if weekday_word not in WEEKDAYS or month_word not in MONTHS:
        closest = [difflib.get_close_matches(weekday_word, WEEKDAYS, n=1), difflib.get_close_matches(month_word, MONTHS, n=1)]
        hint = ""
        if all(closest):
            weekday_word, month_word = closest[0][0], closest[1][0]
            day = found.group("day")
            hint = (f" Did you mean last_{weekday_word}_of_{month_word}?" if rule == "last"
                    else f" Did you mean nearest_{weekday_word}_to_{month_word}_{int(day)}?")
        raise ValueError(YEAR_ENDS_ERROR + hint)
    month = MONTHS.index(month_word) + 1
    day = None
    if rule == "nearest":
        day = int(found.group("day"))
        most = MONTH_DAYS[month - 1]
        if not 1 <= day <= most:
            raise ValueError(f"fiscal_year_ends: {month_word.capitalize()} {day} isn't a date in every year. "
                             f"Use a day from 1 to {most}.")
    return YearEnd(weekday=WEEKDAYS.index(weekday_word), month=month, rule=rule, day=day)


def from_payload(data: object) -> Calendar:
    """The Calendar a payload() describes (build.json's or bundle.json's "calendar"); its
    label is ignored."""
    if not isinstance(data, Mapping) or data.get("kind") not in KINDS:
        raise ProjectError("The build's calendar can't be read. Run ml build again.")
    if data["kind"] == "calendar":
        return CALENDAR
    raw = {"fiscal_year_named_by": data.get("namedBy", "end")}
    if data["kind"] == "months":
        raw["fiscal_year_starts"] = data.get("fiscalYearStarts")
    else:
        raw.update(fiscal_weeks=data.get("fiscalWeeks"), fiscal_year_ends=data.get("fiscalYearEnds"))
    try:
        return parse(raw, "build.json", {})
    except FileError as error:
        raise ProjectError(f"The build's calendar can't be read ({error.message}) Run ml build again.") from None


# ---- the build and the serving side ---------------------------------------------------


def dbt_vars(project: Project) -> dict:
    """Variables for dbt's --vars next to ml_today: the project's zone, ml_timezone
    (the template's hourly sample starts at its midnight), and for a fiscal calendar
    {"ml_fiscal": {...}} (Calendar.dbt_vars)."""
    calendar = getattr(project, "calendar", None)
    found = calendar.dbt_vars() if isinstance(calendar, Calendar) else {}
    zone = project.zone() if callable(getattr(project, "zone", None)) else None
    return {**found, "ml_timezone": zone} if zone else found


def recorded(project: Project, today: date) -> dict | None:
    """What build.json records of ml.yml's calendar, which bundles carry and
    Workspace.for_bundle reads back (from_payload): a fiscal calendar's payload;
    None for the calendar year, whose builds write what they always wrote."""
    calendar = getattr(project, "calendar", None)
    return calendar.payload(today) if isinstance(calendar, Calendar) and calendar.fiscal else None


def spine_problems(project: Project, manifest: Mapping) -> list[FileError]:
    """The check step's test of the daily time spine (D11.4), on the built metrics
    (semantic_manifest.json, parsed). With a fiscal calendar some time spine must
    declare the custom granularities its grains need (fiscal_quarter and fiscal_year,
    and fiscal_month for a year of weeks); otherwise one FileError at ml.yml's
    calendar line says how to add them. The calendar year needs none."""
    from .project import CONFIG_FILE

    calendar = getattr(project, "calendar", None)
    if not isinstance(calendar, Calendar) or not calendar.fiscal:
        return []
    if set(calendar.grains) <= spine_granularities(manifest):
        return []
    return [FileError(CONFIG_FILE, calendar.line, SPINE_ERROR)]


def spine_granularities(manifest: Mapping) -> set[str]:
    """The custom granularity names the built metrics' time spines declare."""
    config = manifest.get("project_configuration") if isinstance(manifest, Mapping) else None
    spines = config.get("time_spines") if isinstance(config, Mapping) else None
    names = set()
    for spine in spines if isinstance(spines, list) else []:
        for custom in (spine.get("custom_granularities") or []) if isinstance(spine, Mapping) else []:
            if isinstance(custom, Mapping) and isinstance(custom.get("name"), str):
                names.add(custom["name"])
    return names


def spine_notes(engine: Any) -> list[str]:
    """The check step's warning about time spines finer than a day (D11.4): metrics
    stored by the hour (or minute, second) in a project whose finest time spine is
    coarser. Charts by hour work with a daily spine; a running total or an offset
    needs a spine at its grain (the check step refuses those, V-EC6), so this only
    warns, one line per grain."""
    from .ranges import RANK, SUBDAY

    finest = getattr(engine, "finest_spine", None)
    if finest not in RANK:
        return []
    notes = []
    for grain in sorted(SUBDAY, key=RANK.__getitem__, reverse=True):
        names = sorted(name for name, info in engine.metrics.items() if getattr(info, "base_grain", None) == grain)
        if not names or RANK[grain] >= RANK[finest]:
            continue
        shown = names if len(names) <= 3 else [*names[:3], f"{len(names) - 3} more"]
        listed = shown[0] if len(shown) == 1 else f"{', '.join(shown[:-1])} and {shown[-1]}"
        spine = "hourly time spine" if grain == "hour" else f"time spine by {grain}"
        notes.append(f"{listed} {'is' if len(names) == 1 else 'are'} stored by {grain}, but the project has no {spine}. "
                     f"Charts work; cumulative metrics by {grain} need one (docs/calendars.md).")
    return notes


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


def of(workspace: Any) -> Calendar:
    """The calendar a workspace serves: its own `calendar` (Workspace.calendar, when it
    is set), its project's, the one its build recorded (build.json's or bundle.json's
    "calendar", a payload()), else the calendar year."""
    for found in (getattr(workspace, "calendar", None), getattr(getattr(workspace, "project", None), "calendar", None)):
        if isinstance(found, Calendar):
            return found
    info = workspace.build_info() if callable(getattr(workspace, "build_info", None)) else None
    recorded = info.get("calendar") if isinstance(info, dict) else None
    return from_payload(recorded) if recorded is not None else CALENDAR


def describe(workspace: Any) -> dict:
    """The top-level keys list_metrics adds (11.6.5, P2-py item 4): the calendar as
    GET /project gives it (D11.8; the calendar year is {"kind": "calendar"}) and now in
    the workspace's zone, {"calendar": {...}, "now": "2026-12-18T14:30:00-08:00"}."""
    from .project import computer_zone

    calendar = of(workspace)
    moment = now(getattr(workspace, "timezone", None) or computer_zone())
    today = workspace.today() if callable(getattr(workspace, "today", None)) else moment.date()
    return {"calendar": calendar.payload(today), "now": moment.isoformat(timespec="seconds")}
