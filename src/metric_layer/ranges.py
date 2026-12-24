"""Date ranges: one grammar and one resolver for every surface.

The dashboards' YAML, the page's URL, the HTTP API, `ml query`, MCP and the cloud's
chat all name a range with one phrase, like `last_30_days` or
`between_2026-01-01_2026-03-31`, and only this module turns a phrase into dates
(and times), so every surface shows the same numbers. Weeks start on Monday.

Canonical forms (lowercase, `_` between parts, safe in URLs):

    last_<n>_<units>         the n most recent units, counting the current one to date
    previous_<n>_<units>     n complete units before the current one
    next_<n>_<units>         n units after the current one
    next_<n>_<units>_incl    n units starting with the current one
    <range>_and_next_<n>_<units>   both ways from today: a range that runs to today
                             (last_…, this_…, all), and n units after the current one
    today, yesterday, tomorrow
    this_<unit>, previous_<unit>, next_<unit>
    on_<date>, before_<date>, after_<date>, between_<date>_<date>
    on_<time>, before_<time>, after_<time>, between_<time>_<time>
    all

Units are seconds, minutes and hours (1 to 3,600, 1,440 and 744), days, weeks,
months, quarters and years (calendar quarters), and fiscal months, quarters and
years from ml.yml's `calendar:` (Part 11, D11; Part 12, NEW-18); n is 1 to 999
otherwise. A time is `YYYY-MM-DDTHH:MM` with optional `:SS`, wall clock in the
project's zone, with an offset (`-08:00`) to pick the second of a repeated time.
Older and looser spellings (`Last 10 weeks`, `last_30_days_incl`,
`following_14_days`, `mtd`, `FYTD`, `this FQ`, `last_30_mins`, the old app's
`Last_30_days_incl`) are accepted and turned into these.

Hours, minutes and seconds count from now (`calendar.now(zone)`): `last_24_hours`
at 14:30 runs from 15:00 yesterday to 14:30. Their arithmetic is on the clock's
instants, so a day with a daylight-saving change has 23 or 25 hours, and buckets
are keyed with the zone's offset (`2026-12-18T14:00:00-08:00`).

Comparisons (`compare`) follow two rules: a range made of whole periods compares
with the same number of whole periods just before it, and a range that runs to
today compares the same days of the earlier periods, clamped to their last day.
`previous_year` moves month, quarter, year and `between` ranges back 12 months and
day and week ranges back 364 days, so weekdays line up. Hours move back by the
range's length, or 364 days at the same time of day; fiscal periods compare whole
periods with whole periods, and to-date ones day by day (Part 11, D11.7).

A range both ways (`last_12_months_and_next_2_months`) runs from the first part's
first day to the second part's last. Its `past` is the part that runs to today: what
happened is read, totalled and compared over that part alone, and only forecasts use
the days after it, so a predicted number never counts in an actual total.

Imports nothing heavy: the cloud's API and the page's routes use it directly.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from .files import ProjectError

SUBDAY = ("second", "minute", "hour")
FISCAL = ("fiscal_month", "fiscal_quarter", "fiscal_year")
UNITS = (*SUBDAY, "day", "week", "month", "quarter", "year", *FISCAL)
GRAINS = UNITS
# How fine each grain is (GRAINS lists the fiscal grains last): a fiscal month sits
# with months, a fiscal quarter with quarters, a fiscal year with years.
RANK = {"second": 0, "minute": 1, "hour": 2, "day": 3, "week": 4, "month": 5, "fiscal_month": 5,
        "quarter": 6, "fiscal_quarter": 6, "year": 7, "fiscal_year": 7}
WEEK_START = 0  # Monday (date.weekday())
MAX_COUNT = 999
MAX_COUNTS = {"second": 3_600, "minute": 1_440, "hour": 744}
FIRST_DAY, LAST_DAY = date(1900, 1, 1), date(2199, 12, 31)
EXAMPLES = "Ranges look like last_30_days, this_month or between_2026-01-01_2026-03-31."
COMPARE = ("none", "previous_period", "previous_year")
OPEN_RANGE = "Comparing needs a range with a start and an end."
OUTSIDE = "is outside the dates ml handles (1900-01-01 to 2199-12-31)"
# The longest range each grain finer than a day can show (D11.6 rule 3, 12.2.11 rule 3):
# at most 744 hours, 960 minutes or 960 seconds on one chart.
GRAIN_LIMITS = {"hour": (timedelta(days=31), "31 days"), "minute": (timedelta(hours=16), "16 hours"),
                "second": (timedelta(minutes=16), "16 minutes")}
_PLURAL = {u: u + "s" for u in UNITS}
_SECONDS = {"second": 1, "minute": 60, "hour": 3_600}
_DATE = r"\d{4}-\d{2}-\d{2}"
# A date, or a time at minute or second precision with an optional offset (lowercased: t, z).
_MOMENT = r"\d{4}-\d{2}-\d{2}(?:t\d{2}:\d{2}(?::\d{2})?(?:[+-]\d{2}:\d{2}|z)?)?"
_UNIT = r"(second|minute|hour|day|week|month|quarter|year|fiscal_month|fiscal_quarter|fiscal_year)s?"
_TO_DATE = {"wtd": "week", "mtd": "month", "qtd": "quarter", "ytd": "year",
            "fmtd": "fiscal_month", "fqtd": "fiscal_quarter", "fytd": "fiscal_year"}
# Short words people type, as the canonical ones (whole words between underscores).
_WORDS = {"mins": "minutes", "min": "minute", "secs": "seconds", "sec": "second", "hrs": "hours", "hr": "hour",
          "fm": "fiscal_month", "fq": "fiscal_quarter", "fy": "fiscal_year"}
# The shortest period of each grain, in days (sub-daily grains: a day holds many).
_LENGTH = {"second": 0, "minute": 0, "hour": 0, "day": 1, "week": 7, "month": 28, "quarter": 90, "year": 365,
           "fiscal_month": 28, "fiscal_quarter": 89, "fiscal_year": 364}
_MONTHS = {"month": 1, "quarter": 3, "year": 12}
_DAY = timedelta(days=1)
_SECOND = timedelta(seconds=1)
_NO_CALENDAR = "{phrase} needs a fiscal calendar. Add calendar: fiscal_year_starts: <month> to ml.yml."
_NO_FISCAL_MONTHS = ("{phrase} needs a fiscal year of weeks (fiscal_weeks in ml.yml): in a year of months the "
                     "fiscal months are calendar months.")
_NEEDS_NOW = "{phrase} counts from now, which this request doesn't know. Ask with the project's time."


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
    start_time: datetime | None = None  # absolute times (12.2.11): wall clock, an offset when written
    end_time: datetime | None = None
    precision: str | None = None  # "minute" or "second": how a written time was given
    ahead: Spec | None = None  # both ways: the part after today; the other fields are the part before


@dataclass(frozen=True)
class DateRange:
    phrase: str
    label: str  # "Last 10 weeks"
    start: date | None  # inclusive; None = open
    end: date | None  # inclusive; None = open
    unit: str | None
    includes_today: bool
    today: date | None = field(default=None, compare=False, repr=False)
    # Times (aware, the project's zone), when the range was resolved with `now`: the first
    # and last instants it holds (to the second). Hours, minutes and seconds need them.
    start_at: datetime | None = None
    end_at: datetime | None = None
    fiscal: str | None = None  # the fiscal period's name when the range is within one: "Q4 FY27"
    past: DateRange | None = None  # both ways: the part that runs to today; None for every other range

    def describe(self, data_range: tuple[date, date] | None = None) -> str:
        """The label and the dates: "Last 30 days · 19 Nov – 18 Dec", or the times
        for a range counted in hours, minutes or seconds: "Last 30 minutes · 09:51 –
        10:20". Open ends take the data's first or last day when `data_range` is given."""
        name = f"{self.label} · {self.fiscal}" if self.fiscal else self.label
        if "T" in self.phrase:  # written times: the label says them
            return name
        if self.unit in SUBDAY:
            if self.start_at is not None and self.end_at is not None:
                return f"{name} · {time_span(self.start_at, self.end_at, self.today, seconds=self.unit == 'second')}"
            return name
        if self.phrase.startswith(("between_", "on_")) or self.phrase in ("today", "yesterday", "tomorrow"):
            if self.phrase in ("today", "yesterday", "tomorrow") and self.start:
                return f"{name} · {_day(self.start, self._show_year(self.start, self.start))}"
            return name
        start = self.start or (data_range[0] if data_range else None)
        end = self.end or (data_range[1] if data_range else None)
        if start is None or end is None or start > end:  # an open range outside the data: the label alone
            return name
        return f"{name} · {span(start, end, self.today)}"

    def days(self) -> int | None:
        if self.start is None or self.end is None:
            return None
        return (self.end - self.start).days + 1

    def length(self) -> timedelta | None:
        """How long the range is: its instants when it has them, else its whole days."""
        if self.start_at is not None and self.end_at is not None:
            return self.end_at.astimezone(timezone.utc) - self.start_at.astimezone(timezone.utc) + _SECOND
        days = self.days()
        return None if days is None else timedelta(days=days)

    def _show_year(self, start: date, end: date) -> bool:
        return start.year != end.year or (self.today is not None and end.year != self.today.year)


@dataclass(frozen=True)
class Bucket:
    start: date  # the period's first day (an hour's, minute's or second's day)
    days: int  # days of the period inside the range (0 for periods shorter than a day)
    of: int  # days in the period; 60 for an hour (minutes) or a minute (seconds); 1 for a second
    partial: bool
    to_date: bool  # holds today (now, for hours, minutes and seconds)
    start_at: datetime | None = None  # hours, minutes, seconds: the first instant (aware)
    minutes: int | None = None  # an hour's minutes inside the range
    seconds: int | None = None  # a minute's seconds inside the range

    @property
    def key(self) -> str:
        """The period as payloads key it: "2026-12-14", "2026-12-18T14:00:00-08:00"."""
        return self.start_at.isoformat() if self.start_at is not None else self.start.isoformat()

    def payload(self) -> dict:
        """The partial flag as payloads say it (2.4.2 rules 5 and 6; D11.6 rule 2)."""
        if self.start_at is None:
            found: dict = {"days": self.days, "of": self.of}
        elif self.minutes is not None:
            found = {"minutes": self.minutes, "of": self.of}
        elif self.seconds is not None:
            found = {"seconds": self.seconds, "of": self.of}
        else:
            found = {}
        found["toDate"] = self.to_date
        return found


# ---- parsing ------------------------------------------------------------------------


def _normalize(text: str) -> str:
    """Lowercase, `_` between words, dates and times kept whole."""
    lowered = str(text).strip().lower()
    moments = re.findall(_MOMENT, lowered)
    words = re.sub(_MOMENT, "\0", lowered)
    words = re.sub(r"[\s\-_]+", "_", words).strip("_")
    words = "_".join(_WORDS.get(word, word) for word in words.split("_"))
    words = words.replace("fiscal_ytd", "fytd").replace("fiscal_qtd", "fqtd").replace("fiscal_mtd", "fmtd")
    for moment in moments:
        words = words.replace("\0", moment, 1)
    return words


def _date(text: str, phrase: str) -> date:
    try:
        day = date.fromisoformat(text)
    except ValueError:
        raise RangeError(f"{text} in {phrase} isn't a date. Dates look like 2026-01-31.") from None
    if not FIRST_DAY <= day <= LAST_DAY:
        raise RangeError(f"{text} {OUTSIDE}.")
    return day


def _moment(text: str, phrase: str) -> tuple[date, datetime | None, str | None]:
    """A written date or time: (its day, the time or None, its precision)."""
    if "t" not in text:
        return _date(text, phrase), None, None
    day = _date(text[:10], phrase)
    shown = text[:10] + "T" + text[11:].upper().replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(shown)
    except ValueError:
        raise RangeError(f"{shown} in {phrase} isn't a time. Times look like 2026-12-18T10:15 or "
                         "2026-12-18T10:15:30.") from None
    precision = "second" if len(text[11:].split("+")[0].split("-")[0].rstrip("z")) > 5 else "minute"
    return day, moment, precision


def _canonical_moment(moment: datetime, precision: str | None) -> str:
    text = moment.strftime("%Y-%m-%dT%H:%M:%S" if precision == "second" else "%Y-%m-%dT%H:%M")
    if moment.tzinfo is not None:
        offset = moment.utcoffset() or timedelta(0)
        minutes = int(offset.total_seconds() // 60)
        sign = "-" if minutes < 0 else "+"
        text += f"{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"
    return text


def _count(text: str, phrase: str, unit: str | None = None) -> int:
    most = MAX_COUNTS.get(unit or "", MAX_COUNT)
    if len(text) > len(str(most)):  # never int() a huge number
        what = _unit_text(unit, 2) if unit in SUBDAY else "periods"  # day to year: as before
        raise RangeError(f"{phrase}: a range counts 1 to {most:,} {what}, not {text[:12]}….")
    count = int(text)
    if not 1 <= count <= most:
        what = _unit_text(unit, 2) if unit in SUBDAY else "periods"
        raise RangeError(f"{phrase}: a range counts 1 to {most:,} {what}, not {count}.")
    return count


def _unit_word(unit: str, count: int) -> str:
    return unit if count == 1 else _PLURAL[unit]


def _unit_text(unit: str | None, count: int = 1) -> str:
    """A unit as words: "fiscal quarters"."""
    return _unit_word(unit, count).replace("_", " ") if unit else ""


def parse(text: str) -> Spec:
    """A phrase, in any accepted spelling, as a Spec with its canonical phrase."""
    if not isinstance(text, str) or not text.strip():
        raise RangeError(f"A date range can't be empty. {EXAMPLES}")
    if len(text) > 200:  # no phrase is this long; never run the patterns over a page of text
        raise RangeError(f'"{text[:40]}…" isn\'t a date range. {EXAMPLES}')
    words = _normalize(text)

    match = re.fullmatch(r"(.+?)_(?:and|plus)_(?:the_)?((?:next|following)_.+)", words)
    if match:
        return _both_ways(parse(match.group(1)), parse(match.group(2)), text)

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
        count = _count(number, text, unit)
        how = "next" if how == "following" else how
        if how == "last" and suffix == "excl":
            how = "previous"
        if how == "previous" and suffix == "incl":
            raise RangeError(f'"{text}" mixes previous with incl. Use last_{count}_{_PLURAL[unit]} to count the '
                             f"current {_unit_text(unit)}.")
        incl = how == "next" and suffix == "incl"
        return _relative(how, count, unit, incl)

    match = re.fullmatch(rf"(?:this|current)_{_UNIT}|{_UNIT}_to_date|(wtd|mtd|qtd|ytd|fmtd|fqtd|fytd)", words)
    if match:
        unit = match.group(1) or match.group(2) or _TO_DATE[match.group(3)]
        return Spec("today" if unit == "day" else f"this_{unit}", "this", 1, unit, True, None, None)

    match = re.fullmatch(rf"(last|previous|next)_{_UNIT}", words)
    if match:
        how, unit = match.groups()
        how = "previous" if how == "last" else how  # last_month means the previous month
        return _relative(how, 1, unit, False)

    match = re.fullmatch(rf"(on|before|after)_({_MOMENT})", words)
    if match:
        kind = match.group(1)
        day, moment, precision = _moment(match.group(2), text)
        if moment is None:
            return Spec(f"{kind}_{day.isoformat()}", kind, None, None, None, day, day)
        return Spec(f"{kind}_{_canonical_moment(moment, precision)}", kind, None, None, None, day, day,
                    moment, moment, precision)

    match = re.fullmatch(rf"(?:between|custom)_({_MOMENT})_(?:and_)?({_MOMENT})", words)
    if match:
        first, first_at, first_precision = _moment(match.group(1), text)
        last, last_at, last_precision = _moment(match.group(2), text)
        if (first_at is None) != (last_at is None):
            raise RangeError(f'"{text}" mixes a date and a time. Give both ends as dates, or both as times.')
        if first_at is None:
            if first > last:
                raise RangeError(f'"{text}" starts after it ends. Put the earlier date first.')
            return Spec(f"between_{first.isoformat()}_{last.isoformat()}", "between", None, None, None, first, last)
        if (first_at.tzinfo is None) == (last_at.tzinfo is None) and first_at > last_at:
            raise RangeError(f'"{text}" starts after it ends. Put the earlier time first.')
        precision = "second" if "second" in (first_precision, last_precision) else "minute"
        phrase = (f"between_{_canonical_moment(first_at, first_precision)}_"
                  f"{_canonical_moment(last_at, last_precision)}")
        return Spec(phrase, "between", None, None, None, first, last, first_at, last_at, precision)

    found = suggest(text)
    hint = f" Did you mean {found[0]}?" if found else ""
    raise RangeError(f'"{text}" isn\'t a date range.{hint} {EXAMPLES}', found)


def _both_ways(back: Spec, ahead: Spec, text: str) -> Spec:
    """last_12_months and next_2_months as one range around today."""
    if back.kind not in ("last", "this", "all") or back.unit in SUBDAY or back.ahead is not None:
        raise RangeError(f'"{text}": only a range of days or longer that runs to today can look ahead too, like '
                         "last_12_months_and_next_2_months.")
    if ahead.unit in SUBDAY or ahead.ahead is not None:
        raise RangeError(f'"{text}" looks ahead by {_unit_text(ahead.unit, 2) or "two ranges"}. Look ahead by days, weeks, '
                         "months, quarters or years, like last_12_months_and_next_2_months.")
    if ahead.include_current:  # next_2_months_incl starts with this month, which the first part already holds
        raise RangeError(f'"{text}": the first part already runs to today, so leave out _incl.')
    if ahead.phrase in ("tomorrow", "next_day"):
        ahead = replace(ahead, phrase="next_1_day")
    return replace(back, phrase=f"{back.phrase}_and_{ahead.phrase}", ahead=ahead)


def looks_ahead(phrase: str | Spec) -> bool:
    """Whether a phrase goes both ways: last_90_days_and_next_30_days."""
    return (phrase if isinstance(phrase, Spec) else parse(phrase)).ahead is not None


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


def needs(phrase: str) -> set[str]:
    """What a phrase needs to resolve: {"now"} for hours, minutes and seconds and for
    times, {"calendar"} for fiscal units."""
    spec = parse(phrase)
    found = set()
    if spec.unit in SUBDAY or spec.start_time is not None:
        found.add("now")
    if spec.unit in FISCAL or (spec.ahead is not None and spec.ahead.unit in FISCAL):
        found.add("calendar")
    return found


# ---- date arithmetic ----------------------------------------------------------------


def _month_days(year: int, month: int) -> int:
    if month == 12:
        return 31
    return (date(year, month + 1, 1) - date(year, month, 1)).days


def shift(day: date, unit: str, count: int, calendar: Any = None) -> date:
    """`day` moved by `count` units (back when negative). Months, quarters and
    years keep the day of the month, clamped to the month's last day: 31 Mar back
    one month is 28 Feb (29 Feb in a leap year). A fiscal unit moves a period's
    first day to the first day of the period `count` periods away."""
    if unit in FISCAL:
        return _fiscal(calendar, unit).shift(day, unit, count)
    if unit == "day":
        return day + timedelta(days=count)
    if unit == "week":
        return day + timedelta(weeks=count)
    if unit in SUBDAY:
        raise RangeError(f"{unit}s count from a time, not a day.")
    index = day.year * 12 + day.month - 1 + count * _MONTHS[unit]
    year, month = divmod(index, 12)
    if not 1 <= year <= 9999:
        raise RangeError(f"That range {OUTSIDE}.")
    return date(year, month + 1, min(day.day, _month_days(year, month + 1)))


def _fiscal(calendar: Any, unit: str, phrase: str | None = None):
    """The calendar a fiscal unit needs, or the sentence that says it's missing."""
    if calendar is None or getattr(calendar, "kind", "calendar") == "calendar":
        raise RangeError(_NO_CALENDAR.format(phrase=phrase or f"this_{unit}"))
    if unit == "fiscal_month" and getattr(calendar, "kind", None) != "weeks":
        raise RangeError(_NO_FISCAL_MONTHS.format(phrase=phrase or "this_fiscal_month"))
    return calendar


def _check_today(today: date) -> None:
    if not isinstance(today, date):
        raise TypeError("today must be a date.")
    if not FIRST_DAY <= today <= LAST_DAY:
        raise RangeError(f"{today.isoformat()} {OUTSIDE}.")


def _check_days(label: str, start: date | None, end: date | None) -> None:
    for day in (start, end):
        if day is not None and not FIRST_DAY <= day <= LAST_DAY:
            raise RangeError(f"{label} reaches {day.isoformat()}, which {OUTSIDE}.")


# ---- times --------------------------------------------------------------------------


def floor(moment: datetime, unit: str) -> datetime:
    """The first instant of the hour, minute or second holding `moment`, on the
    zone's clock (fold kept, so the second 01:00 of a fall-back day stays second)."""
    if unit == "hour":
        return moment.replace(minute=0, second=0, microsecond=0)
    if unit == "minute":
        return moment.replace(second=0, microsecond=0)
    if unit == "second":
        return moment.replace(microsecond=0)
    raise RangeError(f"{unit} isn't an hour, a minute or a second.")


def _add(moment: datetime, unit: str, count: int) -> datetime:
    """`moment` moved by `count` hours, minutes or seconds of real time, shown on the
    zone's clock: an hour after 01:00 on a fall-back day is the second 01:00."""
    zone = moment.tzinfo
    return (moment.astimezone(timezone.utc) + timedelta(seconds=count * _SECONDS[unit])).astimezone(zone)


def _wall(moment: datetime, days: int) -> datetime:
    """The same time of day `days` days away, on the zone's clock."""
    return localize(moment.replace(tzinfo=None) + timedelta(days=days), moment.tzinfo)


def localize(naive: datetime, zone, *, strict: bool = False, written: str | None = None) -> datetime:
    """A wall-clock time in `zone`: the first of a repeated time (fall back), and for a
    time that doesn't exist (spring forward) the time the clocks moved to, or with
    `strict` a sentence that says so."""
    first = naive.replace(tzinfo=zone, fold=0)
    if first.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) != naive:
        if strict:
            before = (first.astimezone(timezone.utc) - timedelta(hours=3)).astimezone(zone)
            after = (first.astimezone(timezone.utc) + timedelta(hours=3)).astimezone(zone)
            gap = (after.utcoffset() or timedelta(0)) - (before.utcoffset() or timedelta(0))
            moved = naive.replace(minute=0, second=0)  # where the clocks jump: on the hour in every zone ml has met
            shown = written or naive.strftime("%Y-%m-%dT%H:%M")
            name = getattr(zone, "key", str(zone))
            raise RangeError(f"{shown} doesn't exist in {name} (clocks move from {moved:%H:%M} to "
                             f"{moved + gap:%H:%M}).")
        return first.astimezone(timezone.utc).astimezone(zone)
    return first


def _at(moment: datetime, zone, written: str) -> datetime:
    """A written time as an instant in the zone: an offset picks between the two of a
    repeated time; a time that doesn't exist is refused."""
    if moment.tzinfo is not None:
        local = moment.astimezone(zone)
        if local.replace(tzinfo=None) != moment.replace(tzinfo=None):
            name = getattr(zone, "key", str(zone))
            raise RangeError(f"{written} isn't a time in {name}: the offset doesn't match its clock then.")
        return local
    return localize(moment, zone, strict=True, written=written)


def _now(now: datetime | None, today: date, phrase: str) -> datetime:
    """Now for a range: `now`, or the end of `today` when today is an "as of" date
    (D11.5: as_of stays a date, and at hour grain it means the end of that day)."""
    if now is None or now.tzinfo is None:
        raise RangeError(_NEEDS_NOW.format(phrase=phrase))
    if now.date() != today:
        return localize(datetime.combine(today, time(23, 59, 59)), now.tzinfo)
    return now.replace(microsecond=0)


def _day_start(day: date, zone) -> datetime:
    return localize(datetime.combine(day, time(0)), zone)


def _day_end(day: date, zone) -> datetime:
    return _later(_day_start(day + _DAY, zone), -1) if day < LAST_DAY else localize(
        datetime.combine(day, time(23, 59, 59)), zone)


# ---- resolving ----------------------------------------------------------------------


def resolve(phrase_or_spec: str | Spec, today: date, *, now: datetime | None = None,
            calendar: Any = None) -> DateRange:
    """The dates a phrase means when today is `today` (an "as of" date works the
    same way). `now` (aware, in the project's zone; calendar.now) is needed by hours,
    minutes, seconds and times, and gives every range its first and last instants;
    `calendar` (the project's Calendar) by fiscal units."""
    spec = phrase_or_spec if isinstance(phrase_or_spec, Spec) else parse(phrase_or_spec)
    _check_today(today)
    label = _label(spec)
    if spec.ahead is not None:
        past = resolve(replace(spec, phrase=spec.phrase.split("_and_next_")[0], ahead=None), today, now=now, calendar=calendar)
        ahead = resolve(spec.ahead, today, now=now, calendar=calendar)
        return DateRange(spec.phrase, label, past.start, ahead.end, past.unit, True, today, past.start_at, ahead.end_at, past=past)
    if spec.kind == "all":
        return DateRange(spec.phrase, label, None, None, None, True, today)
    if spec.start_time is not None:
        return _times(spec, label, today, _now(now, today, spec.phrase))
    if spec.kind in ("on", "between"):
        return _range(spec, label, spec.start, spec.end, None, today, now, calendar)
    if spec.kind == "before":
        return _range(spec, label, None, spec.start - _DAY, None, today, now, calendar)
    if spec.kind == "after":
        return _range(spec, label, spec.start + _DAY, None, None, today, now, calendar)
    unit, count = spec.unit, spec.count or 1
    if unit in SUBDAY:
        return _subday(spec, label, today, _now(now, today, spec.phrase))
    if unit in FISCAL:
        calendar = _fiscal(calendar, unit, spec.phrase)
    try:
        current = period_start(today, unit, calendar)
        if spec.kind == "this":
            start, end = current, today
        elif spec.kind == "last":
            start, end = shift(current, unit, -(count - 1), calendar), today
        elif spec.kind == "previous":
            start, end = shift(current, unit, -count, calendar), current - _DAY
        elif spec.include_current:  # next_<n>_<units>_incl
            start, end = current, shift(current, unit, count, calendar) - _DAY
        else:
            start, end = shift(current, unit, 1, calendar), shift(current, unit, count + 1, calendar) - _DAY
    except (OverflowError, ValueError):
        raise RangeError(f"{label} {OUTSIDE}.") from None
    _check_days(label, start, end)
    return _range(spec, label, start, end, unit, today, now, calendar)


def _range(spec: Spec, label: str, start: date | None, end: date | None, unit: str | None, today: date,
           now: datetime | None = None, calendar: Any = None) -> DateRange:
    includes = (start is None or start <= today) and (end is None or today <= end)
    start_at = end_at = None
    if now is not None and now.tzinfo is not None:  # the range's instants, for buckets by hour
        moment = _now(now, today, spec.phrase)
        zone = moment.tzinfo
        start_at = _day_start(start, zone) if start is not None else None
        if end is not None:  # a range that runs to today ends now; one that ends later runs to its last day's end
            end_at = min(_day_end(end, zone), moment, key=_utc) if end == today else _day_end(end, zone)
    fiscal = _fiscal_name(start, end, calendar) if unit in FISCAL else None  # fiscal ranges only (D11.8)
    return DateRange(spec.phrase, label, start, end, unit, includes, today, start_at, end_at, fiscal)


def _fiscal_name(start: date | None, end: date | None, calendar: Any) -> str | None:
    """The fiscal period a range lies within, named ("Q4 FY27"), the finest that
    holds it; None without a fiscal calendar or when it spans periods."""
    if calendar is None or getattr(calendar, "kind", "calendar") == "calendar" or start is None or end is None:
        return None
    grains = ("fiscal_month", "fiscal_quarter", "fiscal_year") if calendar.kind == "weeks" else (
        "fiscal_quarter", "fiscal_year")
    for grain in grains:
        first = calendar.start(start, grain)
        if calendar.start(end, grain) == first:
            return calendar.label(grain, first)
    return None


def _subday(spec: Spec, label: str, today: date, now: datetime) -> DateRange:
    unit, count = spec.unit, spec.count or 1
    current = floor(now, unit)
    if spec.kind == "this":
        start_at, end_at = current, now
    elif spec.kind == "last":
        start_at, end_at = _add(current, unit, -(count - 1)), now
    elif spec.kind == "previous":
        start_at, end_at = _add(current, unit, -count), _later(current, -1)
    elif spec.include_current:
        start_at, end_at = current, _later(_add(current, unit, count), -1)
    else:
        start_at, end_at = _add(current, unit, 1), _later(_add(current, unit, count + 1), -1)
    start, end = start_at.date(), end_at.date()
    _check_days(label, start, end)
    includes = _utc(start_at) <= _utc(now) <= _utc(end_at)
    return DateRange(spec.phrase, label, start, end, unit, includes, today, start_at, end_at)


def _times(spec: Spec, label: str, today: date, now: datetime) -> DateRange:
    zone = now.tzinfo
    step = _SECONDS[spec.precision or "minute"]
    first = _at(spec.start_time, zone, _canonical_moment(spec.start_time, spec.precision))
    last = _at(spec.end_time, zone, _canonical_moment(spec.end_time, spec.precision))
    if spec.kind == "on":
        start_at, end_at = first, _later(first, step - 1)
    elif spec.kind == "before":
        start_at, end_at = None, _later(first, -1)
    elif spec.kind == "after":
        start_at, end_at = _later(first, step), None
    else:
        start_at, end_at = first, _later(last, step - 1)
        if _utc(start_at) > _utc(end_at):
            raise RangeError(f'"{spec.phrase}" starts after it ends. Put the earlier time first.')
    start = start_at.date() if start_at is not None else None
    end = end_at.date() if end_at is not None else None
    includes = (start_at is None or _utc(start_at) <= _utc(now)) and (end_at is None or _utc(now) <= _utc(end_at))
    return DateRange(spec.phrase, label, start, end, None, includes, today, start_at, end_at)


def _later(moment: datetime, seconds: int) -> datetime:
    return (moment.astimezone(timezone.utc) + timedelta(seconds=seconds)).astimezone(moment.tzinfo)


def _utc(moment: datetime) -> datetime:
    """The instant on UTC's clock. Python compares and subtracts two times of one zone
    on the wall clock, without daylight saving's fold: ranges compare instants here."""
    return moment.astimezone(timezone.utc)


def _wall_length(start_at: datetime, end_at: datetime) -> timedelta:
    """A range's length on the zone's clock, as the grain limits count it: 31 days that
    hold a fall-back night are 31 days, not 31 days and an hour."""
    return end_at.replace(tzinfo=None, fold=0) - start_at.replace(tzinfo=None, fold=0) + _SECOND


def _label(spec: Spec) -> str:
    if spec.ahead is not None:
        ahead = _label(replace(spec.ahead, phrase="next")) if spec.ahead.count != 1 else f"next {_unit_text(spec.ahead.unit)}"
        return f"{_label(replace(spec, ahead=None, phrase=spec.phrase.split('_and_next_')[0]))} and {ahead[:1].lower()}{ahead[1:]}"
    if spec.kind == "all":
        return "All dates"
    if spec.phrase in ("today", "yesterday", "tomorrow"):
        return spec.phrase.capitalize()
    if spec.start_time is not None:
        return _time_label(spec)
    if spec.kind == "on":
        return f"On {_day(spec.start, True)}"
    if spec.kind == "before":
        return f"Before {_day(spec.start, True)}"
    if spec.kind == "after":
        return f"After {_day(spec.start, True)}"
    if spec.kind == "between":
        return span(spec.start, spec.end, None, always_year=True)
    unit = _unit_text(spec.unit, spec.count or 1)
    single = _unit_text(spec.unit)
    if spec.kind == "this":
        return f"This {single}"
    if spec.count == 1 and spec.kind in ("previous", "next") and not spec.include_current:
        return f"{spec.kind.capitalize()} {single}"
    if spec.kind == "next" and spec.include_current:
        current = "today" if spec.unit == "day" else f"this {single}"
        return f"Next {spec.count} {unit}, starting {current}"
    return f"{spec.kind.capitalize()} {spec.count} {unit}"


def _time_label(spec: Spec) -> str:
    def shown(moment: datetime) -> str:
        clock = moment.strftime("%H:%M:%S" if spec.precision == "second" else "%H:%M")
        return f"{_day(moment.date(), True)}, {clock}"

    if spec.kind == "between":
        first, last = spec.start_time, spec.end_time
        if first.date() == last.date():
            clock = "%H:%M:%S" if spec.precision == "second" else "%H:%M"
            return f"{_day(first.date(), True)}, {first.strftime(clock)} – {last.strftime(clock)}"
        return f"{shown(first)} – {shown(last)}"
    return f"{spec.kind.capitalize()} {shown(spec.start_time)}"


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


def time_span(start: datetime, end: datetime, today: date | None = None, seconds: bool = False) -> str:
    """"09:51 – 10:20" today, "17 Dec 15:00 – 18 Dec 14:30" across days; seconds when
    asked for (a range counted in seconds) or when both ends are in one minute
    (12.2.11's labels: "seconds shown when needed")."""
    seconds = seconds or floor(start, "minute") == floor(end, "minute")
    clock = "%H:%M:%S" if seconds else "%H:%M"
    if start.date() == end.date():
        day = "" if today is not None and start.date() == today else f"{_day(start.date(), start.year != (today or start).year)}, "
        return f"{day}{start.strftime(clock)} – {end.strftime(clock)}"
    year = today is not None and (start.year != today.year or end.year != today.year)
    return f"{_day(start.date(), year)} {start.strftime(clock)} – {_day(end.date(), year)} {end.strftime(clock)}"


# ---- comparisons --------------------------------------------------------------------


def compare(range: DateRange, how: str, today: date, *, now: datetime | None = None,  # noqa: A002
            calendar: Any = None) -> DateRange | None:
    """The range to compare with (2.4.3): "previous_period" or "previous_year".
    None for "none", and for a range open at either end (OPEN_RANGE says why).
    The result's label is what a caption follows "vs" with: "previous 30 days",
    "1 – 18 Nov" or "the same days last year"."""
    if how not in COMPARE:
        close = difflib.get_close_matches(str(how), COMPARE, n=1)
        hint = f" Did you mean {close[0]}?" if close else ""
        raise RangeError(f"compare must be one of: {', '.join(COMPARE)}, not {str(how)[:40]}.{hint}", close)
    if range.past is not None:  # the days ahead have nothing to compare: what happened is
        range = range.past  # noqa: A001
    if how == "none" or range.start is None or range.end is None:
        return None
    _check_today(today)
    spec = parse(range.phrase)
    if spec.unit in SUBDAY or (spec.start_time is not None and range.start_at is not None):
        return _compare_times(range, spec, how, today)
    if spec.unit in FISCAL:
        return _compare_fiscal(range, spec, how, today, _fiscal(calendar, spec.unit, spec.phrase))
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
    return _compared(range, found, label, today, calendar)


def _compared(range: DateRange, found: tuple[date, date], label: str, today: date, calendar: Any = None,  # noqa: A002
              start_at: datetime | None = None, end_at: datetime | None = None) -> DateRange:
    """The compared range. Its instants, when the range has them and none are given,
    are the compared days at the range's own times of day: today to 14:30 compares
    with yesterday to 14:30, on the zone's clock."""
    _check_days(f"Comparing {range.label[:1].lower()}{range.label[1:]}", *found)
    first, last = found
    phrase = f"on_{first.isoformat()}" if first == last else f"between_{first.isoformat()}_{last.isoformat()}"
    if start_at is None and range.start_at is not None:
        start_at = localize(datetime.combine(first, range.start_at.time()), range.start_at.tzinfo)
    if end_at is None and range.end_at is not None:
        end_at = localize(datetime.combine(last, range.end_at.time()), range.end_at.tzinfo)
    fiscal = _fiscal_name(first, last, calendar)
    return DateRange(phrase, label, first, last, range.unit, first <= today <= last, today, start_at, end_at, fiscal)


def _compare_times(range: DateRange, spec: Spec, how: str, today: date) -> DateRange:  # noqa: A002
    """Hours, minutes, seconds and times: back by the range's length, or 364 days at
    the same time of day (12.2.11 rule 8; D11.7)."""
    if range.start_at is None or range.end_at is None:
        raise RangeError(OPEN_RANGE)
    if how == "previous_year":
        start_at, end_at = _wall(range.start_at, -364), _wall(range.end_at, -364)
        label = "the same time last year"
    elif spec.unit in SUBDAY:  # as many whole units back, so each hour (minute, second) meets its partner
        back = (spec.count or 1) * _SECONDS[spec.unit]
        start_at, end_at = _later(range.start_at, -back), _later(range.end_at, -back)
        count = spec.count or 1
        label = (f"previous {count} {_PLURAL[spec.unit]}" if spec.kind in ("last", "previous") and count > 1
                 else time_span(start_at, end_at, today, seconds=spec.unit == "second"))
    else:
        length = range.length()
        start_at = (range.start_at.astimezone(timezone.utc) - length).astimezone(range.start_at.tzinfo)
        end_at = (range.end_at.astimezone(timezone.utc) - length).astimezone(range.end_at.tzinfo)
        count = spec.count or 1
        if spec.unit in SUBDAY and spec.kind in ("last", "previous") and count > 1:
            label = f"previous {count} {_PLURAL[spec.unit]}"
        else:
            label = time_span(start_at, end_at, today)
    found = (start_at.date(), end_at.date())
    return _compared(range, found, label, today, None, start_at, end_at)


def _compare_fiscal(range: DateRange, spec: Spec, how: str, today: date, calendar: Any) -> DateRange:  # noqa: A002
    """Fiscal ranges (D11.7): whole periods with the whole periods just before; to
    date, the same number of days from the earlier period's start; previous_year,
    12 months back for a year of months and 364 days for a year of weeks."""
    unit, count = spec.unit, spec.count or 1
    start, end = range.start, range.end
    try:
        if how == "previous_year":
            if calendar.kind == "weeks":  # 364 days back; a 53rd week compares with nothing (D11.7)
                found = start - timedelta(days=364), min(end - timedelta(days=364), start - _DAY)
            elif spec.kind in ("previous", "next"):
                found = shift(start, "year", -1), shift(end + _DAY, "year", -1) - _DAY
            else:
                found = shift(start, "year", -1), shift(end, "year", -1)
            return _compared(range, found, "the same days last year", today, calendar)
        if spec.kind in ("last", "this"):  # to date: day for day from the earlier periods' start
            first = shift(start, unit, -count, calendar)
            found = first, min(first + (end - start), start - _DAY)  # clamped to the earlier periods' last day
            label = (f"previous {count} {_unit_text(unit, count)}" if spec.kind == "last" and count > 1
                     else span(*found, today))
        else:  # whole periods
            found = shift(start, unit, -count, calendar), start - _DAY
            label = _fiscal_name(*found, calendar) or span(*found, today)
    except (OverflowError, ValueError):
        raise RangeError(f"Comparing {range.label.lower()} {OUTSIDE}.") from None
    return _compared(range, found, label, today, calendar)


# ---- periods ------------------------------------------------------------------------


def period_start(day: date, grain: str, calendar: Any = None) -> date:
    """The first day of the period holding `day`: Monday, the 1st of the month,
    the quarter or the year, or the fiscal period's (with the project's calendar).
    A grain finer than a day has the day itself."""
    if grain in ("day", *SUBDAY):
        return day
    if grain == "week":
        return day - timedelta(days=(day.weekday() - WEEK_START) % 7)
    if grain == "month":
        return day.replace(day=1)
    if grain == "quarter":
        return date(day.year, 3 * ((day.month - 1) // 3) + 1, 1)
    if grain == "year":
        return date(day.year, 1, 1)
    if grain in FISCAL:
        return _fiscal(calendar, grain).start(day, grain)
    raise RangeError(f"grain must be one of: {', '.join(GRAINS)}, not {grain}.")


def period_end(day: date, grain: str, calendar: Any = None) -> date:
    """The last day of the period holding `day`."""
    if grain in ("day", *SUBDAY):
        return day
    return shift(period_start(day, grain, calendar), grain, 1, calendar) - _DAY


def buckets(range: DateRange, grain: str, today: date, data_range=None, *,  # noqa: A002
            now: datetime | None = None, calendar: Any = None) -> list[Bucket]:
    """The periods of `grain` a range covers, each with the days of it inside the
    range, marked partial when that is fewer than the period's own (2.4.2 rule 5)
    and to_date when it holds today (rule 6). An open end takes the data's first or
    last day from `data_range`; a range that stays open has no buckets.

    Hours, minutes and seconds (D11.6 rule 2): the range's instants (from `now` for a
    range that runs to today), one bucket per hour of the clock's real time, so a
    spring-forward day has no 02:00 and a fall-back day two 01:00s; a bucket cut by
    the range says how many minutes (or seconds) of it are inside."""
    if grain not in GRAINS:
        raise RangeError(f"grain must be one of: {', '.join(GRAINS)}, not {grain}.")
    if grain in SUBDAY:
        return _time_buckets(range, grain, today, data_range, now)
    start = range.start or (data_range[0] if data_range else None)
    end = range.end or (data_range[1] if data_range else None)
    if start is None or end is None or start > end:
        return []
    found = []
    period = period_start(start, grain, calendar)
    while period <= end:
        following = shift(period, grain, 1, calendar)
        days = (min(following - _DAY, end) - max(period, start)).days + 1
        of = (following - period).days
        found.append(Bucket(period, days, of, days < of, period <= today < following))
        period = following
    return found


def _time_buckets(range: DateRange, grain: str, today: date, data_range, now: datetime | None) -> list[Bucket]:  # noqa: A002
    start_at, end_at = range.start_at, range.end_at
    zone = (start_at or end_at or now).tzinfo if (start_at or end_at or now) is not None else None
    if zone is None:
        raise RangeError(_NEEDS_NOW.format(phrase=range.phrase))
    moment = _now(now, today, range.phrase) if now is not None else None
    if start_at is None:
        first = range.start or (data_range[0] if data_range else None)
        start_at = _day_start(first, zone) if first is not None else None
    if end_at is None:
        last = range.end or (data_range[1] if data_range else None)
        end_at = _day_end(last, zone) if last is not None else None
        if end_at is not None and moment is not None and range.start is not None and range.start <= today <= last:
            end_at = min(end_at, moment, key=_utc)
    if start_at is None or end_at is None or _utc(start_at) > _utc(end_at):
        return []
    limit, words = GRAIN_LIMITS[grain]
    if _wall_length(start_at, end_at) > limit:
        raise RangeError(f"{grain_label(grain)} needs a range of {words} or less.")
    size = _SECONDS[grain]
    found = []
    first, last = _utc(start_at), _utc(end_at)
    instant = _utc(moment) if moment is not None else None
    cursor = floor(start_at, grain)
    while _utc(cursor) <= last:  # every comparison on UTC's clock: the two 01:00s of a fall-back night differ there
        following = _add(cursor, grain, 1)
        begins, ends = _utc(cursor), _utc(following)
        to_date = instant is not None and begins <= instant < ends
        stop = min(ends, instant if to_date and instant <= last else last + _SECOND)  # to date: up to now
        inside = (stop - max(begins, first)).total_seconds()
        if grain == "hour":
            minutes = int(inside // 60)
            bucket = Bucket(cursor.date(), 0, 60, inside < size, to_date, cursor, minutes=minutes)
        elif grain == "minute":
            seconds = int(inside)
            bucket = Bucket(cursor.date(), 0, 60, inside < size, to_date, cursor, seconds=seconds)
        else:
            bucket = Bucket(cursor.date(), 0, 1, False, to_date, cursor)
        found.append(bucket)
        cursor = following
    return found


def grain_allowed(range: DateRange, grain: str) -> bool:  # noqa: A002
    """False when the range is shorter than one period of the grain (last_7_days
    can't be shown by month), or too long for a grain finer than a day (hours: 31
    days; minutes: 16 hours; seconds: 16 minutes). A range counted in a unit can
    always be shown by it and anything finer down to a day: this_month on the 3rd
    still shows by month."""
    return grain in GRAINS and grain_refusal(range, grain) is None


def pinned_grain_problem(phrase: str | Spec, grain: str) -> str | None:
    """A file's pinned hour, minute or second grain against its default range (12.2.11
    rule 3), checked where the range is longest (a day's end, with no fiscal calendar):
    "grain: minute needs a range of 16 hours or less; dates: last_7_days is longer.";
    None when it fits, or for other grains."""
    if grain not in SUBDAY:
        return None
    spec = phrase if isinstance(phrase, Spec) else parse(phrase)
    late = datetime(2026, 12, 18, 23, 59, 59, tzinfo=timezone.utc)
    try:
        found = resolve(spec, late.date(), now=late)
    except RangeError:
        return None  # a fiscal range: the page refuses it with the calendar's own sentence
    limit, words = GRAIN_LIMITS[grain]
    length = _wall_length(found.start_at, found.end_at) if found.start_at and found.end_at else found.length()
    if length is not None and length <= limit:
        return None
    return f"grain: {grain} needs a range of {words} or less; dates: {spec.phrase} is longer."


def grain_refusal(range: DateRange, grain: str) -> str | None:  # noqa: A002
    """Why a range can't be shown by `grain`, as the page says it; None when it can."""
    if grain not in GRAINS:
        return f"grain must be one of: {', '.join(GRAINS)}, not {grain}."
    name = grain_label(grain)
    if grain in SUBDAY:
        limit, words = GRAIN_LIMITS[grain]
        length = _wall_length(range.start_at, range.end_at) if range.start_at and range.end_at else range.length()
        if length is None or length > limit:
            return f"{name} needs a range of {words} or less."
        return None
    if range.unit in GRAINS and RANK[range.unit] >= RANK[grain] and range.unit not in SUBDAY:
        if grain not in FISCAL or range.unit in FISCAL or RANK[range.unit] > RANK[grain]:
            return None
    days = range.days()
    if days is None or days >= _LENGTH[grain]:
        return None
    return f"{name} needs a range of at least one {name.lower()}."


def grain_label(grain: str) -> str:
    """A grain as the grain switch names it: "Hour", "Fiscal quarter"."""
    return grain.replace("_", " ").capitalize()


def period_label(period: date | datetime | str, grain: str, calendar: Any = None, zone: Any = None) -> str | None:
    """A period's own name where its first day doesn't say it: "14:00" ("18 Dec
    00:00" at a day's start, "01:00 (2nd)" for the repeated hour of a fall-back day),
    "10:15:30", "Q4 FY27". None for days to years: their first day is their name
    (Part 11, D11.5). `zone` (a ZoneInfo or its name) tells the two 01:00s apart for a
    period given with a fixed offset."""
    if grain in SUBDAY:
        moment = period if isinstance(period, datetime) else _parse_time(period)
        if moment is None:
            return None
        if zone is not None:
            if isinstance(zone, str):
                from zoneinfo import ZoneInfo

                zone = ZoneInfo(zone)
            moment = moment.astimezone(zone)
        clock = moment.strftime("%H:%M:%S" if grain == "second" else "%H:%M")
        if moment.fold:
            clock += " (2nd)"
        if (moment.hour, moment.minute, moment.second) == (0, 0, 0):
            return f"{_day(moment.date(), False)} {clock}"
        return clock
    if grain in FISCAL:
        if calendar is None or getattr(calendar, "kind", "calendar") == "calendar":
            return None
        day = period.date() if isinstance(period, datetime) else period
        if isinstance(day, str):
            try:
                day = date.fromisoformat(day[:10])
            except ValueError:
                return None
        return calendar.label(grain, calendar.start(day, grain))
    return None


def _parse_time(text: object) -> datetime | None:
    if isinstance(text, date) and not isinstance(text, datetime):
        return None
    try:
        moment = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def available_grains(workspace=None, metrics=None) -> list[str]:
    """The grains the grain switch can offer (D11.1; 12.2.11): day to year always;
    hours, minutes and seconds down to the finest grain one of `metrics` (default:
    every metric) is stored by; the fiscal grains of the project's calendar (fiscal
    months only for a year of weeks)."""
    calendar = _calendar_of(workspace)
    finest = RANK["day"]
    if workspace is not None:
        try:
            engine = workspace.engine()
            found = [engine.metrics[m] for m in (engine.metrics if metrics is None else metrics) if m in engine.metrics]
        except ProjectError:  # not built yet: every grain, as the files may ask for any
            found, finest = [], RANK["second"]
        finest = min([finest, *(RANK[g] for m in found if (g := getattr(m, "base_grain", None)) in SUBDAY)])
    return [g for g in GRAINS if g not in FISCAL and RANK[g] >= finest] + _fiscal_grains(calendar)


def grains_from(base: str | None, calendar: Any = None) -> list[str]:
    """The grains a metric stored by `base` can be shown by: its own and coarser, and
    the fiscal grains of `calendar` whose periods hold its periods whole (D11.6 rule 5)."""
    if base not in RANK or base in FISCAL:
        return [g for g in GRAINS if g not in FISCAL] + _fiscal_grains(calendar)
    plain = [g for g in GRAINS if g not in FISCAL and RANK[g] >= RANK[base]]
    return plain + [g for g in _fiscal_grains(calendar) if fits(base, g, calendar)]


def fits(stored: str, grain: str, calendar: Any = None) -> bool:
    """Whether a metric stored by `stored` can be shown by `grain` (D11.6 rule 5): any
    plain grain as coarse or coarser; a fiscal grain of the calendar when its periods
    hold whole stored ones: days and finer always, weeks in a year of weeks whose
    weeks start on Monday, months in a year of months."""
    if grain not in FISCAL:
        return RANK.get(grain, -1) >= RANK.get(stored, len(RANK))
    if grain not in _fiscal_grains(calendar):
        return False
    if RANK.get(stored, len(RANK)) <= RANK["day"]:
        return True
    kind = getattr(calendar, "kind", "calendar")
    if stored == "week":
        return kind == "weeks" and getattr(calendar, "week_start", None) == WEEK_START
    if stored == "month":
        return kind == "months" and grain != "fiscal_month"
    if stored == "quarter":  # calendar quarters inside fiscal ones: a year from January, April, July or October
        return kind == "months" and getattr(calendar, "start_month", 0) % 3 == 1 and grain != "fiscal_month"
    if stored == "year":
        return kind == "months" and getattr(calendar, "start_month", 0) == 1 and grain == "fiscal_year"
    return False


def fiscal_grain_refusal(grain: str, calendar: Any) -> str | None:
    """Why a fiscal grain can't be shown with this calendar (none; fiscal months in a
    year of months), in the range grammar's words; None when it can, or for other grains."""
    if grain not in FISCAL:
        return None
    try:
        _fiscal(calendar, grain, grain_label(grain))
    except RangeError as error:
        return str(error)
    return None


def timed(found: DateRange) -> bool:
    """Whether a range starts or ends within a day: units of hours, minutes or seconds,
    or times written in it (between_2026-12-18T10:15_…)."""
    return found.unit in SUBDAY or "T" in (found.phrase or "")


def instants(range: DateRange, start: date | None = None, end: date | None = None) -> dict:  # noqa: A002
    """Engine options that bound a query by a range's first and last instant (D11.6):
    ranges of hours, minutes and seconds, and ranges that run to now. The planner
    applies them to metrics stored by the hour or finer; metrics stored by day keep
    whole days. {} when the query reads other days than the range's own (`start`,
    `end`), and for ranges of whole days."""
    if range.start_at is None and range.end_at is None:
        return {}
    if (start is not None and start != range.start) or (end is not None and end != range.end):
        return {}
    starts = range.start_at is None or range.start_at.time() == time(0)
    ends = range.end_at is None or range.end_at.time() == time(23, 59, 59)
    if starts and ends and not timed(range):
        return {}
    found = {key: value for key, value in (("start_at", range.start_at), ("end_at", range.end_at)) if value is not None}
    if timed(range):  # hours, minutes or seconds: a daily metric shows whole days, and says so
        found["partial_days"] = True
    return found


def period_order(key: object) -> tuple:
    """How payload keys sort: hours, minutes and seconds by their instant, so the two
    01:00s of a fall-back night come in order whatever the zone's offset; days by date."""
    try:
        moment = datetime.fromisoformat(str(key))
    except ValueError:
        return (1, str(key))
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return (0, moment)


def days_of(found: DateRange) -> DateRange:
    """A range of hours, minutes or seconds as the whole days it touches, which a
    metric stored by day shows for it; any other range as it is."""
    if found.start is None or found.end is None or not timed(found):
        return found
    return resolve(f"between_{found.start.isoformat()}_{found.end.isoformat()}", found.today)


def extras(found: DateRange) -> dict:
    """What a range adds to the payloads that show it (D11.8): the fiscal period it
    lies within, {"fiscal": {"label": "Q4 FY27"}}; for hours, minutes and seconds its
    times for the date button (12.2.11), {"times": "09:51 – 10:20"}."""
    extra: dict = {"fiscal": {"label": found.fiscal}} if found.fiscal else {}
    if found.unit in SUBDAY and found.start_at is not None and found.end_at is not None:  # the date button's times
        extra["times"] = time_span(found.start_at, found.end_at, found.today, seconds=found.unit == "second")
    return extra


def period_key(value: object, grain: str, zone: Any = None) -> str | None:
    """A period read from the warehouse, as payloads key it, for hours, minutes and
    seconds (D11.5): its first instant with the zone's offset,
    "2026-11-01T01:00:00-08:00". A value without a zone is the zone's clock time.
    None for days to years: the caller writes the first day."""
    if grain not in SUBDAY:
        return None
    moment = _instant(value, zone)
    return moment.isoformat(timespec="seconds") if moment is not None else None


def _instant(value: object, zone: Any) -> datetime | None:
    import pandas as pd

    try:
        if value is None or pd.isna(value):
            return None
        moment = pd.Timestamp(value).to_pydatetime()
    except (TypeError, ValueError):
        return None
    if isinstance(zone, str):
        from zoneinfo import ZoneInfo

        zone = ZoneInfo(zone)
    if zone is None:
        return moment
    return moment.replace(tzinfo=zone) if moment.tzinfo is None else moment.astimezone(zone)


def labels(keys, grain: str, calendar: Any = None, zone: Any = None) -> dict[str, str]:
    """{key: label} for the periods (keyed by period_key or their first day) that
    have a name of their own (period_label): "14:00", "01:00 (2nd)", "Q4 FY27"."""
    found = {}
    for key in keys:
        if not key:
            continue
        period: Any = key
        if grain not in SUBDAY:
            try:
                period = date.fromisoformat(str(key)[:10])
            except ValueError:
                continue
        label = period_label(period, grain, calendar, zone)
        if label:
            found[key] = label
    return found


def periods_ending(end: date, grain: str, count: int, today: date, *, now: datetime | None = None,
                   calendar: Any = None) -> DateRange:
    """`count` periods of `grain`, the last one holding `end` (a sparkline's span): for
    hours, minutes and seconds the last one holds the range's last instant, now when
    `end` is today."""
    if grain in SUBDAY and now is not None and now.tzinfo is not None:
        moment = _now(now, today, f"last_{count}_{grain}s")
        stop = min(_day_end(end, moment.tzinfo), moment) if end >= moment.date() else _day_end(end, moment.tzinfo)
        start_at = _add(floor(stop, grain), grain, -(count - 1))
        first = start_at.date()
        return DateRange(f"between_{first}_{end}", "", first, end, grain, first <= today <= end, today,
                         start_at, stop)
    last = period_start(end, grain, calendar)
    start = shift(last, grain, -(count - 1), calendar)
    return DateRange(f"between_{start}_{end}", "", start, end, grain, start <= today <= end, today)


def _calendar_of(workspace) -> Any:
    calendar = getattr(workspace, "calendar", None)
    if calendar is None:
        calendar = getattr(getattr(workspace, "project", None), "calendar", None)
    return calendar


def _fiscal_grains(calendar: Any) -> list[str]:
    kind = getattr(calendar, "kind", "calendar")
    if kind == "weeks":
        return list(FISCAL)
    if kind == "months":
        return ["fiscal_quarter", "fiscal_year"]
    return []


def units(workspace=None, grains: list[str] | None = None) -> list[dict]:
    """The date popover's units (D11.8's `GET /project`): each with its words and
    whether this project can use it."""
    grains = available_grains(workspace) if grains is None and workspace is not None else grains
    allowed = set(grains or [g for g in GRAINS if g not in FISCAL])
    return [{"unit": _PLURAL[u], "label": _unit_text(u, 2), "available": u in allowed} for u in UNITS]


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
    "this_hour", "this_minute", "last_N_hours", "last_N_minutes", "last_N_seconds",
    "previous_N_hours", "previous_N_minutes", "previous_N_seconds",
    "this_fiscal_month", "this_fiscal_quarter", "this_fiscal_year", "previous_fiscal_quarter", "previous_fiscal_year",
    "next_fiscal_quarter", "next_fiscal_year", "last_N_fiscal_quarters", "last_N_fiscal_years",
    "previous_N_fiscal_quarters", "previous_N_fiscal_years",
    "last_N_days_and_next_N_days", "last_N_months_and_next_N_months",
)


def suggest(text: str) -> list[str]:
    """Close canonical phrases for a phrase that doesn't parse."""
    words = _normalize(str(text)[:200])
    numbers = re.findall(r"\d+", words)
    shape = re.sub(r"\d+", "N", words, count=2 if "_and_" in words else 1)
    found = [f for f in difflib.get_close_matches(shape, _VOCABULARY, n=3, cutoff=0.6) if f.count("N") <= len(numbers)]
    return [_filled(f, numbers) for f in found]


def _filled(shape: str, numbers: list[str]) -> str:
    for number in numbers[:shape.count("N")]:
        shape = shape.replace("N", number, 1)
    return shape
