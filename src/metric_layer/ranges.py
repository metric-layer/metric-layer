"""Date ranges: one grammar and one resolver for every surface.

The dashboards' YAML, the page's URL, the HTTP API, `ml query`, MCP and the cloud's
chat all name a range with one phrase, like `last_30_days` or
`between_2026-01-01_2026-03-31`, and only this module turns a phrase into dates,
so every surface shows the same numbers. Weeks start on Monday.

Canonical forms (lowercase, `_` between parts, safe in URLs):

    last_<n>_<units>         the n most recent units, counting the current one to date
    previous_<n>_<units>     n complete units before the current one
    next_<n>_<units>         n units after the current one
    next_<n>_<units>_incl    n units starting with the current one
    today, yesterday, tomorrow
    this_<unit>, previous_<unit>, next_<unit>
    on_<date>, before_<date>, after_<date>, between_<date>_<date>
    all

Units are days, weeks, months, quarters and years; n is 1 to 999. Older and
looser spellings (`Last 10 weeks`, `last_30_days_incl`, `following_14_days`,
`mtd`, the old app's `Last_30_days_incl`) are accepted and turned into these.

This first version resolves every day-based phrase, the absolute phrases and
`all`. Phrases counted in weeks, months, quarters or years parse, but resolving
them raises RangeError until track P1 builds them, as do `compare()` and
`buckets()`.

Imports nothing heavy: the cloud's API and the page's routes use it directly.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from .files import ProjectError

UNITS = ("day", "week", "month", "quarter", "year")
GRAINS = UNITS
WEEK_START = 0  # Monday (date.weekday())
MAX_COUNT = 999
FIRST_DAY, LAST_DAY = date(1900, 1, 1), date(2199, 12, 31)
EXAMPLES = "Ranges look like last_30_days, this_month or between_2026-01-01_2026-03-31."
_PLURAL = {u: u + "s" for u in UNITS}
_DATE = r"\d{4}-\d{2}-\d{2}"
_UNIT = r"(day|week|month|quarter|year)s?"
_TO_DATE = {"wtd": "week", "mtd": "month", "qtd": "quarter", "ytd": "year"}
_LENGTH = {"day": 1, "week": 7, "month": 28, "quarter": 90, "year": 365}


class RangeError(ProjectError):
    def __init__(self, message: str, suggestions: list[str] | None = None):
        super().__init__(message)
        self.suggestions = list(suggestions or [])


@dataclass(frozen=True)
class Spec:
    """A parsed phrase; no dates yet."""

    phrase: str  # canonical
    kind: str  # "last", "previous", "next", "this", "on", "before", "after", "between", "all"
    count: int | None
    unit: str | None
    include_current: bool | None
    start: date | None  # absolute kinds only
    end: date | None


@dataclass(frozen=True)
class DateRange:
    phrase: str
    label: str  # "Last 10 weeks"
    start: date | None  # inclusive; None = open
    end: date | None  # inclusive; None = open
    unit: str | None
    includes_today: bool
    today: date | None = field(default=None, compare=False, repr=False)

    def describe(self, data_range: tuple[date, date] | None = None) -> str:
        """The label and the dates: "Last 30 days · 19 Nov – 18 Dec". Open ends
        take the data's first or last day when `data_range` is given."""
        if self.phrase.startswith(("between_", "on_")) or self.phrase in ("today", "yesterday", "tomorrow"):
            if self.phrase in ("today", "yesterday", "tomorrow") and self.start:
                return f"{self.label} · {_day(self.start, self._show_year(self.start, self.start))}"
            return self.label
        start = self.start or (data_range[0] if data_range else None)
        end = self.end or (data_range[1] if data_range else None)
        if start is None or end is None or start > end:  # an open range outside the data: the label alone
            return self.label
        return f"{self.label} · {span(start, end, self.today)}"

    def days(self) -> int | None:
        if self.start is None or self.end is None:
            return None
        return (self.end - self.start).days + 1

    def _show_year(self, start: date, end: date) -> bool:
        return start.year != end.year or (self.today is not None and end.year != self.today.year)


@dataclass(frozen=True)
class Bucket:
    start: date  # the period's first day
    days: int  # days of the period inside the range
    of: int  # days in the period
    partial: bool
    to_date: bool  # holds today


# ---- parsing ------------------------------------------------------------------------


def _normalize(text: str) -> str:
    """Lowercase, `_` between words, dates kept whole."""
    lowered = str(text).strip().lower()
    dates = re.findall(_DATE, lowered)
    words = re.sub(_DATE, "\0", lowered)
    words = re.sub(r"[\s\-_]+", "_", words).strip("_")
    for day in dates:
        words = words.replace("\0", day, 1)
    return words


def _date(text: str, phrase: str) -> date:
    try:
        day = date.fromisoformat(text)
    except ValueError:
        raise RangeError(f"{text} in {phrase} isn't a date. Dates look like 2026-01-31.") from None
    if not FIRST_DAY <= day <= LAST_DAY:
        raise RangeError(f"{text} is outside the dates ml handles (1900-01-01 to 2199-12-31).")
    return day


def _count(text: str, phrase: str) -> int:
    if len(text) > len(str(MAX_COUNT)):  # never int() a huge number
        raise RangeError(f"{phrase}: a range counts 1 to {MAX_COUNT} periods, not {text[:12]}….")
    count = int(text)
    if not 1 <= count <= MAX_COUNT:
        raise RangeError(f"{phrase}: a range counts 1 to {MAX_COUNT} periods, not {count}.")
    return count


def _unit_word(unit: str, count: int) -> str:
    return unit if count == 1 else _PLURAL[unit]


def parse(text: str) -> Spec:
    """A phrase, in any accepted spelling, as a Spec with its canonical phrase."""
    if not isinstance(text, str) or not text.strip():
        raise RangeError(f"A date range can't be empty. {EXAMPLES}")
    words = _normalize(text)

    if words in ("all", "all_dates", "all_time"):
        return Spec("all", "all", None, None, None, None, None)
    if words == "today":
        return Spec("today", "this", 1, "day", True, None, None)
    if words == "yesterday":
        return Spec("yesterday", "previous", 1, "day", False, None, None)
    if words == "tomorrow":
        return Spec("tomorrow", "next", 1, "day", False, None, None)

    match = re.fullmatch(rf"(last|previous|next|following)_(\d+)_{_UNIT}(?:_(incl|excl))?", words)
    if match:
        how, number, unit, suffix = match.groups()
        count = _count(number, text)
        how = "next" if how == "following" else how
        if how == "last" and suffix == "excl":
            how = "previous"
        if how == "previous" and suffix == "incl":
            raise RangeError(f'"{text}" mixes previous with incl. Use last_{count}_{_PLURAL[unit]} to count the current {unit}.')
        incl = how == "next" and suffix == "incl"
        return _relative(how, count, unit, incl)

    match = re.fullmatch(rf"(?:this|current)_{_UNIT}|{_UNIT}_to_date|(wtd|mtd|qtd|ytd)", words)
    if match:
        unit = match.group(1) or match.group(2) or _TO_DATE[match.group(3)]
        return Spec("today" if unit == "day" else f"this_{unit}", "this", 1, unit, True, None, None)

    match = re.fullmatch(rf"(last|previous|next)_{_UNIT}", words)
    if match:
        how, unit = match.groups()
        how = "previous" if how == "last" else how  # last_month means the previous month
        return _relative(how, 1, unit, False)

    match = re.fullmatch(rf"(on|before|after)_({_DATE})", words)
    if match:
        kind, day = match.group(1), _date(match.group(2), text)
        return Spec(f"{kind}_{day.isoformat()}", kind, None, None, None, day, day)

    match = re.fullmatch(rf"(?:between|custom)_({_DATE})_(?:and_)?({_DATE})", words)
    if match:
        start, end = _date(match.group(1), text), _date(match.group(2), text)
        if start > end:
            raise RangeError(f'"{text}" starts after it ends. Put the earlier date first.')
        return Spec(f"between_{start.isoformat()}_{end.isoformat()}", "between", None, None, None, start, end)

    found = suggest(text)
    hint = f" Did you mean {found[0]}?" if found else ""
    raise RangeError(f'"{text}" isn\'t a date range.{hint} {EXAMPLES}', found)


def _relative(how: str, count: int, unit: str, incl: bool) -> Spec:
    if how == "last":
        if count == 1:
            return Spec("today" if unit == "day" else f"this_{unit}", "this", 1, unit, True, None, None)
        return Spec(f"last_{count}_{_PLURAL[unit]}", "last", count, unit, True, None, None)
    if how == "previous":
        if count == 1:
            return Spec("yesterday" if unit == "day" else f"previous_{unit}", "previous", 1, unit, False, None, None)
        return Spec(f"previous_{count}_{_PLURAL[unit]}", "previous", count, unit, False, None, None)
    if incl:
        if count == 1 and unit == "day":
            return Spec("today", "this", 1, "day", True, None, None)
        return Spec(f"next_{count}_{_unit_word(unit, count)}_incl", "next", count, unit, True, None, None)
    if count == 1:
        return Spec("tomorrow" if unit == "day" else f"next_{unit}", "next", 1, unit, False, None, None)
    return Spec(f"next_{count}_{_PLURAL[unit]}", "next", count, unit, False, None, None)


def canonical(text: str) -> str:
    return parse(text).phrase


# ---- resolving ----------------------------------------------------------------------


def resolve(phrase_or_spec: str | Spec, today: date) -> DateRange:
    """The dates a phrase means when today is `today` (an "as of" date works the
    same way)."""
    spec = phrase_or_spec if isinstance(phrase_or_spec, Spec) else parse(phrase_or_spec)
    label = _label(spec)
    if spec.kind == "all":
        return DateRange(spec.phrase, label, None, None, None, True, today)
    if spec.kind in ("on", "between"):
        return _range(spec, label, spec.start, spec.end, None, today)
    if spec.kind == "before":
        return _range(spec, label, None, spec.start - timedelta(days=1), None, today)
    if spec.kind == "after":
        return _range(spec, label, spec.start + timedelta(days=1), None, None, today)
    if spec.unit != "day":
        raise RangeError(f"{label}: ranges counted in {_PLURAL[spec.unit]} aren't built yet in this branch.")
    count = spec.count or 1
    if spec.kind == "this":
        start, end = today, today
    elif spec.kind == "last":
        start, end = today - timedelta(days=count - 1), today
    elif spec.kind == "previous":
        start, end = today - timedelta(days=count), today - timedelta(days=1)
    elif spec.include_current:  # next_<n>_days_incl
        start, end = today, today + timedelta(days=count - 1)
    else:
        start, end = today + timedelta(days=1), today + timedelta(days=count)
    return _range(spec, label, start, end, "day", today)


def _range(spec: Spec, label: str, start: date | None, end: date | None, unit: str | None, today: date) -> DateRange:
    includes = (start is None or start <= today) and (end is None or today <= end)
    return DateRange(spec.phrase, label, start, end, unit, includes, today)


def _label(spec: Spec) -> str:
    if spec.kind == "all":
        return "All dates"
    if spec.phrase in ("today", "yesterday", "tomorrow"):
        return spec.phrase.capitalize()
    if spec.kind == "on":
        return f"On {_day(spec.start, True)}"
    if spec.kind == "before":
        return f"Before {_day(spec.start, True)}"
    if spec.kind == "after":
        return f"After {_day(spec.start, True)}"
    if spec.kind == "between":
        return span(spec.start, spec.end, None, always_year=True)
    unit = _unit_word(spec.unit, spec.count or 1)
    if spec.kind == "this":
        return f"This {spec.unit}"
    if spec.count == 1 and spec.kind in ("previous", "next") and not spec.include_current:
        return f"{spec.kind.capitalize()} {spec.unit}"
    if spec.kind == "next" and spec.include_current:
        current = "today" if spec.unit == "day" else f"this {spec.unit}"
        return f"Next {spec.count} {unit}, starting {current}"
    return f"{spec.kind.capitalize()} {spec.count} {unit}"


def _day(day: date, year: bool) -> str:
    text = f"{day.day} {day.strftime('%b')}"
    return f"{text} {day.year}" if year else text


def span(start: date, end: date, today: date | None = None, always_year: bool = False) -> str:
    """"19 Nov – 18 Dec": day before month. The year appears when it isn't the
    current year or the span crosses a year."""
    two_years = start.year != end.year
    year = always_year or two_years or (today is not None and end.year != today.year)
    if start == end:
        return _day(start, year)
    if (start.year, start.month) == (end.year, end.month):  # "1 – 18 Dec"
        return f"{start.day} – {_day(end, year)}"
    return f"{_day(start, year and two_years)} – {_day(end, year)}"


# ---- the rest of the API ------------------------------------------------------------


def period_start(day: date, grain: str) -> date:
    """The first day of the period holding `day`: Monday, the 1st of the month,
    the quarter or the year."""
    if grain == "day":
        return day
    if grain == "week":
        return day - timedelta(days=(day.weekday() - WEEK_START) % 7)
    if grain == "month":
        return day.replace(day=1)
    if grain == "quarter":
        return date(day.year, 3 * ((day.month - 1) // 3) + 1, 1)
    if grain == "year":
        return date(day.year, 1, 1)
    raise RangeError(f"grain must be one of: {', '.join(GRAINS)}, not {grain}.")


def compare(range: DateRange, how: str, today: date) -> DateRange | None:  # noqa: A002 (the contract's name)
    """The range to compare with: "previous_period" or "previous_year" (2.4.3)."""
    raise RangeError("Comparisons aren't built yet in this branch.")


def buckets(range: DateRange, grain: str, today: date, data_range=None) -> list[Bucket]:  # noqa: A002
    """The periods of `grain` a range covers, with partial and to-date flags (2.4.2)."""
    raise RangeError("Buckets aren't built yet in this branch.")


def grain_allowed(range: DateRange, grain: str) -> bool:  # noqa: A002
    """False when the range is shorter than one period of the grain
    (last_7_days can't be shown by month)."""
    if grain not in GRAINS:
        return False
    days = range.days()
    return days is None or days >= _LENGTH[grain]


def presets_default() -> list[str]:
    """The quick list of the date popover when a dashboard names none (2.4.5's
    list, in canonical form: year_to_date is this_year)."""
    return [canonical(phrase) for phrase in ("last_7_days", "last_30_days", "last_90_days", "last_12_months",
                                              "this_month", "previous_month", "this_quarter", "year_to_date", "all")]


_VOCABULARY = (
    "today", "yesterday", "tomorrow", "all", "this_week", "this_month", "this_quarter", "this_year",
    "previous_week", "previous_month", "previous_quarter", "previous_year",
    "next_week", "next_month", "next_quarter", "next_year",
    "last_N_days", "last_N_weeks", "last_N_months", "last_N_quarters", "last_N_years",
    "previous_N_days", "previous_N_weeks", "previous_N_months", "previous_N_quarters", "previous_N_years",
    "next_N_days", "next_N_weeks", "next_N_months", "next_N_quarters", "next_N_years",
)


def suggest(text: str) -> list[str]:
    """Close canonical phrases for a phrase that doesn't parse."""
    words = _normalize(text)
    number = re.search(r"\d+", words)
    shape = re.sub(r"\d+", "N", words, count=1) if number else words
    found = difflib.get_close_matches(shape, _VOCABULARY, n=3, cutoff=0.6)
    return [f.replace("N", number.group(0)) if number else f for f in found if "N" not in f or number]
