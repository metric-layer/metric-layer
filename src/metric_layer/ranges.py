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

Units are days, weeks, months, quarters and years (calendar quarters); n is 1 to
999. Older and looser spellings (`Last 10 weeks`, `last_30_days_incl`,
`following_14_days`, `mtd`, the old app's `Last_30_days_incl`) are accepted and
turned into these.

Comparisons (`compare`) follow two rules: a range made of whole periods compares
with the same number of whole periods just before it, and a range that runs to
today compares the same days of the earlier periods, clamped to their last day.
`previous_year` moves month, quarter, year and `between` ranges back 12 months and
day and week ranges back 364 days, so weekdays line up.

Imports nothing heavy: the cloud's API and the page's routes use it directly.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from .files import ProjectError

UNITS = ("day", "week", "month", "quarter", "year")
GRAINS = UNITS
# Finer to coarser: a grain can be shown by any grain of a higher rank.
RANK = {grain: rank for rank, grain in enumerate(GRAINS)}
WEEK_START = 0  # Monday (date.weekday())
MAX_COUNT = 999
FIRST_DAY, LAST_DAY = date(1900, 1, 1), date(2199, 12, 31)
EXAMPLES = "Ranges look like last_30_days, this_month or between_2026-01-01_2026-03-31."
COMPARE = ("none", "previous_period", "previous_year")
OPEN_RANGE = "Comparing needs a range with a start and an end."
OUTSIDE = "is outside the dates ml handles (1900-01-01 to 2199-12-31)"
_PLURAL = {u: u + "s" for u in UNITS}
_DATE = r"\d{4}-\d{2}-\d{2}"
_UNIT = r"(day|week|month|quarter|year)s?"
_TO_DATE = {"wtd": "week", "mtd": "month", "qtd": "quarter", "ytd": "year"}
_LENGTH = {"day": 1, "week": 7, "month": 28, "quarter": 90, "year": 365}  # the shortest period of each grain
_MONTHS = {"month": 1, "quarter": 3, "year": 12}
_DAY = timedelta(days=1)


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

    @property
    def key(self) -> str:
        """The period as payloads key it: its first day."""
        return self.start.isoformat()

    def payload(self) -> dict:
        """The page's partial flags for the period: {"days", "of", "toDate"}."""
        return {"days": self.days, "of": self.of, "toDate": self.to_date}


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
        raise RangeError(f"{text} {OUTSIDE}.")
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
    if len(text) > 200:  # no phrase is this long; never run the patterns over a page of text
        raise RangeError(f'"{text[:40]}…" isn\'t a date range. {EXAMPLES}')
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


# ---- date arithmetic ----------------------------------------------------------------


def _month_days(year: int, month: int) -> int:
    if month == 12:
        return 31
    return (date(year, month + 1, 1) - date(year, month, 1)).days


def shift(day: date, unit: str, count: int, calendar: Any = None) -> date:
    """`day` moved by `count` units (back when negative). Months, quarters and
    years keep the day of the month, clamped to the month's last day: 31 Mar back
    one month is 28 Feb (29 Feb in a leap year)."""
    if unit == "day":
        return day + timedelta(days=count)
    if unit == "week":
        return day + timedelta(weeks=count)
    index = day.year * 12 + day.month - 1 + count * _MONTHS[unit]
    year, month = divmod(index, 12)
    if not 1 <= year <= 9999:
        raise RangeError(f"That range {OUTSIDE}.")
    return date(year, month + 1, min(day.day, _month_days(year, month + 1)))


def _check_today(today: date) -> None:
    if not isinstance(today, date):
        raise TypeError("today must be a date.")
    if not FIRST_DAY <= today <= LAST_DAY:
        raise RangeError(f"{today.isoformat()} {OUTSIDE}.")


def _check_days(label: str, start: date | None, end: date | None) -> None:
    for day in (start, end):
        if day is not None and not FIRST_DAY <= day <= LAST_DAY:
            raise RangeError(f"{label} reaches {day.isoformat()}, which {OUTSIDE}.")


# ---- resolving ----------------------------------------------------------------------


def resolve(phrase_or_spec: str | Spec, today: date, *, now: datetime | None = None,
            calendar: Any = None) -> DateRange:
    """The dates a phrase means when today is `today` (an "as of" date works the
    same way). `now` (aware, the project's zone) and `calendar` (the project's
    calendar.Calendar) are for hours and fiscal periods (Part 11, D11); day to year
    ranges don't use them."""
    spec = phrase_or_spec if isinstance(phrase_or_spec, Spec) else parse(phrase_or_spec)
    _check_today(today)
    label = _label(spec)
    if spec.kind == "all":
        return DateRange(spec.phrase, label, None, None, None, True, today)
    if spec.kind in ("on", "between"):
        return _range(spec, label, spec.start, spec.end, None, today)
    if spec.kind == "before":
        return _range(spec, label, None, spec.start - _DAY, None, today)
    if spec.kind == "after":
        return _range(spec, label, spec.start + _DAY, None, None, today)
    unit, count = spec.unit, spec.count or 1
    try:
        current = period_start(today, unit)
        if spec.kind == "this":
            start, end = current, today
        elif spec.kind == "last":
            start, end = shift(current, unit, -(count - 1)), today
        elif spec.kind == "previous":
            start, end = shift(current, unit, -count), current - _DAY
        elif spec.include_current:  # next_<n>_<units>_incl
            start, end = current, shift(current, unit, count) - _DAY
        else:
            start, end = shift(current, unit, 1), shift(current, unit, count + 1) - _DAY
    except (OverflowError, ValueError):
        raise RangeError(f"{label} {OUTSIDE}.") from None
    _check_days(label, start, end)
    return _range(spec, label, start, end, unit, today)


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


# ---- comparisons --------------------------------------------------------------------


def compare(range: DateRange, how: str, today: date, *, now: datetime | None = None,  # noqa: A002 (the contract's name)
            calendar: Any = None) -> DateRange | None:
    """The range to compare with (2.4.3): "previous_period" or "previous_year".
    None for "none", and for a range open at either end (OPEN_RANGE says why).
    The result's label is what a caption follows "vs" with: "previous 30 days",
    "1 – 18 Nov" or "the same days last year"."""
    if how not in COMPARE:
        close = difflib.get_close_matches(str(how), COMPARE, n=1)
        hint = f" Did you mean {close[0]}?" if close else ""
        raise RangeError(f"compare must be one of: {', '.join(COMPARE)}, not {str(how)[:40]}.{hint}", close)
    if how == "none" or range.start is None or range.end is None:
        return None
    _check_today(today)
    spec = parse(range.phrase)
    start, end = range.start, range.end
    try:
        if how == "previous_year":
            if spec.unit in ("month", "quarter", "year") and spec.kind in ("previous", "next"):
                # whole periods: the same periods a year before, to their last day
                found = shift(start, "year", -1), shift(end + _DAY, "year", -1) - _DAY
            elif spec.unit in ("month", "quarter", "year") or spec.kind == "between":
                found = shift(start, "year", -1), shift(end, "year", -1)
            else:  # days and weeks: 52 weeks back, so weekdays line up
                found = start - timedelta(days=364), end - timedelta(days=364)
            label = "the same days last year"
        elif spec.kind in ("last", "this") and spec.unit is not None:
            # to date: the same days of the earlier periods, clamped to their last day
            count = spec.count or 1
            found = shift(start, spec.unit, -count), shift(end, spec.unit, -count)
            if spec.kind == "last" and count > 1:
                label = f"previous {count} {_PLURAL[spec.unit]}"
            else:
                label = span(*found, today)
        elif spec.unit is not None:  # whole periods: as many whole periods just before
            found = shift(start, spec.unit, -(spec.count or 1)), start - _DAY
            label = span(*found, today)
        else:  # on and between: as many days just before
            length = (end - start).days + 1
            found = start - timedelta(days=length), start - _DAY
            label = span(*found, today)
    except (OverflowError, ValueError):
        raise RangeError(f"Comparing {range.label.lower()} {OUTSIDE}.") from None
    _check_days(f"Comparing {range.label[:1].lower()}{range.label[1:]}", *found)
    first, last = found
    phrase = f"on_{first.isoformat()}" if first == last else f"between_{first.isoformat()}_{last.isoformat()}"
    return DateRange(phrase, label, first, last, range.unit, first <= today <= last, today)


# ---- periods ------------------------------------------------------------------------


def period_start(day: date, grain: str, calendar: Any = None) -> date:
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


def period_end(day: date, grain: str, calendar: Any = None) -> date:
    """The last day of the period holding `day`."""
    return shift(period_start(day, grain), grain, 1) - _DAY if grain != "day" else day


def buckets(range: DateRange, grain: str, today: date, data_range=None, *, now: datetime | None = None,  # noqa: A002
            calendar: Any = None) -> list[Bucket]:
    """The periods of `grain` a range covers, each with the days of it inside the
    range, marked partial when that is fewer than the period's own (2.4.2 rule 5)
    and to_date when it holds today (rule 6). An open end takes the data's first or
    last day from `data_range`; a range that stays open has no buckets."""
    if grain not in GRAINS:
        raise RangeError(f"grain must be one of: {', '.join(GRAINS)}, not {grain}.")
    start = range.start or (data_range[0] if data_range else None)
    end = range.end or (data_range[1] if data_range else None)
    if start is None or end is None or start > end:
        return []
    found = []
    period = period_start(start, grain)
    while period <= end:
        following = shift(period, grain, 1)
        days = (min(following - _DAY, end) - max(period, start)).days + 1
        of = (following - period).days
        found.append(Bucket(period, days, of, days < of, period <= today < following))
        period = following
    return found


def grain_allowed(range: DateRange, grain: str) -> bool:  # noqa: A002
    """False when the range is shorter than one period of the grain (last_7_days
    can't be shown by month). A range counted in a unit can always be shown by it
    and anything finer: this_month on the 3rd still shows by month."""
    if grain not in GRAINS:
        return False
    if range.unit in GRAINS and GRAINS.index(range.unit) >= GRAINS.index(grain):
        return True
    days = range.days()
    return days is None or days >= _LENGTH[grain]


def period_label(period: date, grain: str, calendar=None, zone=None) -> str | None:
    """A period's own name where its first day doesn't say it ("14:00", "Q4 FY27").
    None for days to years: their first day is their name (Part 11, D11.5)."""
    return None


def available_grains(workspace=None, metrics=None) -> list[str]:
    """The grains the grain switch can offer (Part 11, D11.1): day to year always;
    Part 11 adds hours where one of `metrics` (default: every metric) is stored by
    hour, and fiscal grains where ml.yml has a fiscal calendar."""
    return list(GRAINS)


def grains_from(base: str | None, calendar=None) -> list[str]:
    """The grains a metric stored by `base` can be shown by: its own and coarser
    (Part 11 adds the fiscal grains its calendar allows)."""
    return list(GRAINS[GRAINS.index(base):]) if base in GRAINS else list(GRAINS)


def instants(range: DateRange, start: date | None = None, end: date | None = None) -> dict:  # noqa: A002
    """Engine options that bound a query by a range's first and last instant (Part
    11, D11.6): ranges of hours, minutes and seconds, and ranges that run to now. The
    planner applies them to metrics stored by the hour or finer; metrics stored by
    day keep whole days. {} when the query reads other days than the range's own
    (`start`, `end`), and for ranges of whole days."""
    return {}


def extras(found: DateRange) -> dict:
    """What a range adds to the payloads that show it (Part 11, D11.8: a fiscal
    range's {"fiscal": {"label"}}). Nothing for days to years."""
    return {}


def period_key(value: object, grain: str, zone: str | None = None) -> str | None:
    """A period read from the warehouse, as payloads key it, for grains whose
    periods start within a day (Part 11, D11.5: the first instant with the zone's
    offset). None for days to years: the caller writes the first day."""
    return None


def labels(keys, grain: str, calendar=None, zone: str | None = None) -> dict[str, str]:
    """{key: label} for the periods (keyed by period_key or their first day) that
    have a name of their own (period_label); {} for days to years."""
    found = {}
    for key in keys:
        try:
            period = date.fromisoformat(str(key)) if key else None
        except ValueError:
            period = None
        label = period_label(period, grain, calendar, zone) if period is not None else None
        if label:
            found[key] = label
    return found


def periods_ending(end: date, grain: str, count: int, today: date, *, now: datetime | None = None,
                   calendar: Any = None) -> DateRange:
    """`count` periods of `grain`, the last one holding `end` (a sparkline's span)."""
    last = period_start(end, grain)
    start = shift(last, grain, -(count - 1))
    return DateRange(f"between_{start}_{end}", "", start, end, grain, start <= today <= end, today)


def units(workspace=None, grains: list[str] | None = None) -> list[dict]:
    """The date popover's units (GET /project's `units`): each with its words and
    whether the project can use it (Part 11, D11.8)."""
    allowed = set(grains) if grains is not None else set(UNITS)
    return [{"unit": u + "s", "label": u + "s", "available": u in allowed} for u in UNITS]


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
    words = _normalize(str(text)[:200])
    number = re.search(r"\d+", words)
    shape = re.sub(r"\d+", "N", words, count=1) if number else words
    found = difflib.get_close_matches(shape, _VOCABULARY, n=3, cutoff=0.6)
    return [f.replace("N", number.group(0)) if number else f for f in found if "N" not in f or number]
