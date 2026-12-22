"""Fiscal calendars (contract D11.2 to D11.4; D11.11's calendar half).

- ml.yml's calendar: as each kind of Calendar, and every mistake with its line.
- D11.2's examples (today Friday 18 Dec 2026), 53-week years, naming by end and by
  start, and that the periods of each calendar tile every day from 2000 to 2040.
- What other parts get: dbt_vars, payload and describe (list_metrics), and the
  check step's spine_problems.
- The ml_fiscal_columns() macro against calendar.py for every day from 2000 to 2040:
  dbt (DuckDB, offline) runs tests/fixtures/pd1/fiscal_days, a model over those days,
  with the template's macro and the --vars dbt_vars gives, once per calendar.
- A fiscal project built by ml build: its spine's columns, its custom granularities,
  and MetricFlow grouping by them. With -m snowflake, the macro compiles for
  Snowflake with every way to reach Snowflake blocked.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import duckdb
import pytest
import yaml

from metric_layer import calendar
from metric_layer.calendar import CALENDAR, Calendar, YearEnd
from metric_layer.files import FileError, ProjectError
from metric_layer.project import load_project
from metric_layer.scaffold import TEMPLATE

TODAY = date(2026, 12, 18)  # a Friday, as conftest's ML_TODAY
FIXTURE = Path(__file__).parent / "fixtures" / "pd1" / "fiscal_days"
MACRO = TEMPLATE / "pipeline" / "macros" / "ml_calendar.sql"
FIRST, LAST = date(2000, 1, 1), date(2040, 12, 31)
DAYS = (LAST - FIRST).days + 1  # 14,976, as models/fiscal_days.sql generates


def settings(text: str) -> Calendar:
    """A Calendar from calendar: settings written as in ml.yml (two-space indent left out)."""
    raw, lines = {}, {}
    for number, line in enumerate(text.strip().splitlines(), start=2):
        key, _, value = line.partition(":")
        raw[key.strip()] = yaml.safe_load(value)
        lines[key.strip()] = number
    return calendar.parse(raw, "ml.yml", lines)


MONTHS_FEB = "fiscal_year_starts: february\nfiscal_year_named_by: end"
WEEKS_445 = "fiscal_weeks: 4-4-5\nfiscal_year_ends: last_saturday_of_january\nfiscal_year_named_by: end"
# Each calendar the macro is run with: plain dbt (no ml_fiscal), D11.11's two, and more
# shapes (named by start, the NRF retail calendar, a year end that crosses New Year).
CALENDARS = {
    "calendar": None,
    "months_february": MONTHS_FEB,
    "months_july_by_start": "fiscal_year_starts: 7\nfiscal_year_named_by: start",
    "weeks_445_january": WEEKS_445,
    "weeks_454_nrf_by_start": "fiscal_weeks: 4-5-4\nfiscal_year_ends: nearest_saturday_to_january_31\n"
                              "fiscal_year_named_by: start",
    "weeks_544_new_year": "fiscal_weeks: 5-4-4\nfiscal_year_ends: nearest_sunday_to_december_31",
}


def of(name: str) -> Calendar:
    text = CALENDARS[name]
    return CALENDAR if text is None else settings(text)


def write_config(tmp_path: Path, text: str) -> Path:
    (tmp_path / "ml.yml").write_text(f"name: p\ntimezone: America/Los_Angeles\n{text}", encoding="utf-8")
    return tmp_path


# ---- ml.yml's calendar: ----------------------------------------------------------------------------


def test_without_calendar_settings_the_year_is_the_calendar_year(tmp_path):
    project = load_project(write_config(tmp_path, ""))
    assert project.calendar == CALENDAR and project.calendar.kind == "calendar"
    vars_ = calendar.dbt_vars(project)  # only the zone, for the template's hourly sample
    assert (project.calendar.fiscal, project.calendar.grains, vars_) == (False, (), {"ml_timezone": project.zone()})
    for empty in ("calendar:\n", "calendar: {}\n"):
        assert load_project(write_config(tmp_path, empty)).calendar == CALENDAR


def test_the_fiscal_project_fixture_loads(fiscal_project):
    months = load_project(fiscal_project.months).calendar
    weeks = load_project(fiscal_project.weeks).calendar
    assert months == Calendar("months", start_month=2, named_by="end")
    assert weeks == Calendar("weeks", weeks=(4, 4, 5), year_end=YearEnd(weekday=5, month=1, rule="last"),
                             named_by="end")
    assert (months.grains, weeks.grains) == (("fiscal_quarter", "fiscal_year"),
                                             ("fiscal_month", "fiscal_quarter", "fiscal_year"))
    for kind, cal in (("months", months), ("weeks", weeks)):  # the line of the first setting under calendar:
        text = (getattr(fiscal_project, kind) / "ml.yml").read_text(encoding="utf-8").splitlines()
        assert cal.line == 1 + next(i for i, line in enumerate(text) if line.startswith("  fiscal_"))
    assert calendar.dbt_vars(load_project(fiscal_project.months)) == {
        "ml_fiscal": {"kind": "months", "start_month": 2, "named_by": "end"}, "ml_timezone": "America/Los_Angeles"}
    assert calendar.dbt_vars(load_project(fiscal_project.weeks)) == {**weeks.dbt_vars(),
                                                                    "ml_timezone": "America/Los_Angeles"}


def test_the_ways_to_write_each_setting():
    for value in ("february", "February", "FEB", 2, "2", "02"):
        assert settings(f"fiscal_year_starts: {value!r}" if isinstance(value, str) else
                        f"fiscal_year_starts: {value}").start_month == 2
    assert settings("fiscal_year_starts: december").start_month == 12
    assert settings("fiscal_year_starts: january") == Calendar("months")  # fiscal = calendar, but a fiscal calendar
    assert settings("fiscal_year_named_by: start") == Calendar("months", named_by="start")
    for pattern in ("4-4-5", "4-5-4", "5-4-4"):
        weeks = settings(f"fiscal_weeks: {pattern}\nfiscal_year_ends: last_friday_of_june")
        assert weeks.weeks == tuple(int(n) for n in pattern.split("-"))
        assert weeks.year_end == YearEnd(weekday=4, month=6, rule="last")
    nearest = settings("fiscal_year_ends: Nearest_Saturday_To_August_31\nfiscal_weeks: 5-4-4")
    assert nearest.year_end == YearEnd(weekday=5, month=8, rule="nearest", day=31)
    assert nearest.year_end.text == "nearest_saturday_to_august_31"
    assert nearest.year_end.words == "the Saturday nearest 31 August"
    # load_yaml's own mapping, with its line bookkeeping, works as well
    assert calendar.parse({"fiscal_year_starts": 2, "__line__": 4, "__lines__": {"fiscal_year_starts": 5}},
                          "ml.yml", {}) == Calendar("months", start_month=2)
    assert calendar.parse(None, "ml.yml", {}) is CALENDAR and calendar.parse({}, "ml.yml", {}) is CALENDAR


CALENDAR_ERRORS = [
    # (calendar: settings, the line of the mistake, its message)
    ("  fiscal_year_starts: februray\n", 4, "fiscal_year_starts must be a month, like february or 2. "
                                            "Did you mean february?"),
    ("  fiscal_year_starts: 13\n", 4, calendar.MONTH_ERROR),
    ("  fiscal_year_starts: yes\n", 4, calendar.MONTH_ERROR),
    ("  fiscal_year_starts:\n", 4, calendar.MONTH_ERROR),
    ("  fiscal_year_starts: [2]\n", 4, calendar.MONTH_ERROR),
    ("  fiscal_year_starts: february\n  fiscal_weeks: 4-4-5\n  fiscal_year_ends: last_saturday_of_january\n", 5,
     "Use fiscal_year_starts for a year of months, or fiscal_weeks with fiscal_year_ends for a year of weeks, "
     "not both."),
    ("  fiscal_year_ends: last_saturday_of_january\n  fiscal_weeks: 4-4-5\n  fiscal_year_starts: 2\n", 6,
     calendar.BOTH_ERROR),
    ("  fiscal_year_named_by: end\n  fiscal_year_named_by_x: start\n", 5,
     "Unknown setting fiscal_year_named_by_x. Did you mean fiscal_year_named_by?"),
    ("  fiscal_year_start: february\n", 4, "Unknown setting fiscal_year_start. Did you mean fiscal_year_starts?"),
    ("  fiscal_year_named_by: middle\n", 4, "fiscal_year_named_by must be end or start."),
    ("  fiscal_weeks: 4-4-4\n  fiscal_year_ends: last_saturday_of_january\n", 4,
     "fiscal_weeks must be 4-4-5, 4-5-4 or 5-4-4."),
    ("  fiscal_weeks: 445\n  fiscal_year_ends: last_saturday_of_january\n", 4, calendar.WEEKS_ERROR),
    ("  fiscal_year_named_by: end\n  fiscal_weeks: 4-4-5\n", 5,
     "fiscal_weeks needs fiscal_year_ends, like fiscal_year_ends: last_saturday_of_january."),
    ("  fiscal_year_ends: last_saturday_of_january\n", 4,
     "fiscal_year_ends needs fiscal_weeks, like fiscal_weeks: 4-4-5."),
    ("  fiscal_weeks: 4-4-5\n  fiscal_year_ends: final_saturday_of_january\n", 5,
     "fiscal_year_ends must be like last_saturday_of_january or nearest_saturday_to_january_31."),
    ("  fiscal_weeks: 4-4-5\n  fiscal_year_ends: last_saturdy_of_january\n", 5,
     calendar.YEAR_ENDS_ERROR + " Did you mean last_saturday_of_january?"),
    ("  fiscal_weeks: 4-4-5\n  fiscal_year_ends: nearest_saturday_to_jan_31\n", 5,
     calendar.YEAR_ENDS_ERROR + " Did you mean nearest_saturday_to_january_31?"),
    ("  fiscal_weeks: 4-4-5\n  fiscal_year_ends: nearest_saturday_to_february_29\n", 5,
     "fiscal_year_ends: February 29 isn't a date in every year. Use a day from 1 to 28."),
    ("  fiscal_weeks: 4-4-5\n  fiscal_year_ends: nearest_friday_to_april_31\n", 5,
     "fiscal_year_ends: April 31 isn't a date in every year. Use a day from 1 to 30."),
    ("  fiscal_weeks: 4-4-5\n  fiscal_year_ends: 2027-01-30\n", 5, calendar.YEAR_ENDS_ERROR),
]


@pytest.mark.parametrize(("text", "line", "message"), CALENDAR_ERRORS)
def test_calendar_mistakes_are_refused_with_their_line(tmp_path, text, line, message):
    with pytest.raises(FileError) as found:
        load_project(write_config(tmp_path, "calendar:\n" + text))  # calendar: is line 3
    assert (found.value.file, found.value.line) == ("ml.yml", line)
    assert found.value.message.split("\n")[0] == message
    assert str(found.value).startswith(f"ml.yml, line {line}\n{message}")


def test_a_calendar_that_is_no_mapping_is_refused(tmp_path):
    with pytest.raises(FileError, match="calendar is a mapping"):
        load_project(write_config(tmp_path, "calendar: february\n"))


def test_a_calendar_needs_whole_settings_when_made_in_code():
    with pytest.raises(ValueError):
        Calendar("weeks")
    with pytest.raises(ValueError):
        Calendar("calendar", start_month=2)
    with pytest.raises(ValueError):
        Calendar("months", start_month=13)
    with pytest.raises(ValueError):
        YearEnd(weekday=5, month=2, rule="nearest", day=29)
    # a list from JSON is kept as a tuple, so equal calendars stay equal
    assert Calendar("weeks", weeks=[4, 4, 5], year_end=YearEnd(5, 1, "last")) == settings(WEEKS_445)


# ---- D11.2's examples ------------------------------------------------------------------------------


def span(cal: Calendar, day: date, grain: str) -> tuple[date, date]:
    return cal.start(day, grain), cal.end(day, grain)


def test_a_year_of_months_from_february():
    """FY27 = 1 Feb 2026 – 31 Jan 2027; Q4 FY27 = 1 Nov 2026 – 31 Jan 2027 (92 days)."""
    cal = settings(MONTHS_FEB)
    assert span(cal, TODAY, "fiscal_year") == (date(2026, 2, 1), date(2027, 1, 31))
    assert span(cal, TODAY, "fiscal_quarter") == (date(2026, 11, 1), date(2027, 1, 31))
    assert (cal.end(TODAY, "fiscal_quarter") - cal.start(TODAY, "fiscal_quarter")).days + 1 == 92
    assert (cal.label("fiscal_year", TODAY), cal.label("fiscal_quarter", date(2026, 11, 1))) == ("FY27", "Q4 FY27")
    assert cal.year_name(TODAY) == 2027
    assert [cal.label("fiscal_quarter", d) for d in (date(2026, 2, 1), date(2026, 5, 1), date(2026, 8, 1),
                                                       date(2027, 1, 31))] == ["Q1 FY27", "Q2 FY27", "Q3 FY27",
                                                                                "Q4 FY27"]
    # fiscal months are calendar months, and there is no Fiscal month grain
    assert cal.fiscal_month_start(TODAY) == date(2026, 12, 1) and cal.fiscal_quarter_start(TODAY) == date(2026, 11, 1)
    for call in (lambda: cal.start(TODAY, "fiscal_month"), lambda: cal.shift(TODAY, "fiscal_month", 1),
                 lambda: cal.label("fiscal_month", TODAY)):
        with pytest.raises(ProjectError, match="Fiscal months need a year of weeks"):
            call()
    assert cal.describe_label(TODAY) == "Fiscal year starts 1 Feb (FY27 = Feb 2026 – Jan 2027)"
    assert (cal.weeks_in_year(TODAY), cal.week_start) == (0, None)


def test_a_445_year_ending_the_last_saturday_of_january():
    """FY27 = Sun 1 Feb 2026 – Sat 30 Jan 2027 (52 weeks), FY26 had 53; Q4 FY27 =
    1 Nov 2026 – 30 Jan 2027 (13 weeks); today's period P11 = 29 Nov – 26 Dec."""
    cal = settings(WEEKS_445)
    first, last = span(cal, TODAY, "fiscal_year")
    assert (first, last) == (date(2026, 2, 1), date(2027, 1, 30))
    assert (first.strftime("%a"), last.strftime("%a")) == ("Sun", "Sat")
    assert (cal.weeks_in_year(TODAY), cal.weeks_in_year(date(2025, 6, 1))) == (52, 53)
    assert cal.week_start == 6  # its weeks start on Sunday, the day after the year-end Saturday
    assert span(cal, date(2025, 6, 1), "fiscal_year") == (date(2025, 1, 26), date(2026, 1, 31))
    assert span(cal, TODAY, "fiscal_quarter") == (date(2026, 11, 1), date(2027, 1, 30))
    assert span(cal, TODAY, "fiscal_month") == (date(2026, 11, 29), date(2026, 12, 26))
    assert [cal.label(g, TODAY) for g in calendar.GRAINS] == ["P11 FY27", "Q4 FY27", "FY27"]
    assert cal.describe_label(TODAY) == ("4-4-5 weeks, the year ends on the last Saturday of January "
                                         "(FY27 = 1 Feb 2026 – 30 Jan 2027)")
    # the months of the pattern: 4, 4 and 5 weeks in each quarter
    starts, day = [], first
    while day <= last:
        starts.append(day)
        day = cal.following(day, "fiscal_month")
    assert [(b - a).days // 7 for a, b in zip(starts, [*starts[1:], day])] == [4, 4, 5] * 4
    assert [cal.label("fiscal_month", s) for s in starts] == [f"P{n} FY27" for n in range(1, 13)]


def test_a_53rd_week_joins_the_last_month_and_quarter():
    cal = settings(WEEKS_445)
    day = date(2026, 1, 31)  # the last day of FY26, in its 53rd week
    assert span(cal, day, "fiscal_month") == (date(2025, 12, 21), date(2026, 1, 31))  # P12: 5 weeks and the 53rd
    assert span(cal, day, "fiscal_quarter") == (date(2025, 10, 26), date(2026, 1, 31))  # 14 weeks
    assert [cal.label(g, day) for g in calendar.GRAINS] == ["P12 FY26", "Q4 FY26", "FY26"]
    assert cal.following(day, "fiscal_month") == cal.following(day, "fiscal_year") == date(2026, 2, 1)
    # 53-week years from 2000 to 2040, found here day by day: the last Saturday of
    # January is 371 days after the year before's
    ends = {year: max(date(year, 1, d) for d in range(25, 32) if date(year, 1, d).weekday() == 5)
            for year in range(1999, 2041)}
    long = [year for year in range(2000, 2041) if (ends[year] - ends[year - 1]).days == 371]
    assert long == [2004, 2009, 2015, 2021, 2026, 2032, 2037]
    assert long == [y for y in range(2000, 2041) if cal.weeks_in_year(ends[y]) == 53]


def test_real_calendars_of_weeks():
    # The NRF retail calendar (4-5-4, the Saturday nearest 31 January, named by the
    # year it starts in): fiscal 2023 had 53 weeks and ended 3 February 2024.
    nrf = settings("fiscal_weeks: 4-5-4\nfiscal_year_ends: nearest_saturday_to_january_31\nfiscal_year_named_by: start")
    assert span(nrf, date(2023, 6, 1), "fiscal_year") == (date(2023, 1, 29), date(2024, 2, 3))
    assert (nrf.weeks_in_year(date(2023, 6, 1)), nrf.label("fiscal_year", date(2023, 6, 1))) == (53, "FY23")
    assert [y for y in range(2000, 2025) if nrf.weeks_in_year(date(y, 6, 1)) == 53] == [2000, 2006, 2012, 2017, 2023]
    # Apple's fiscal year ends on the last Saturday of September: FY23 had 53 weeks
    apple = settings("fiscal_weeks: 4-4-5\nfiscal_year_ends: last_saturday_of_september")
    assert span(apple, date(2023, 1, 1), "fiscal_year") == (date(2022, 9, 25), date(2023, 9, 30))
    assert span(apple, date(2024, 1, 1), "fiscal_year") == (date(2023, 10, 1), date(2024, 9, 28))
    assert apple.label("fiscal_year", date(2023, 1, 1)) == "FY23"


def test_naming_by_end_and_by_start():
    by_start = settings("fiscal_year_starts: february\nfiscal_year_named_by: start")
    assert (by_start.label("fiscal_year", TODAY), by_start.label("fiscal_quarter", TODAY)) == ("FY26", "Q4 FY26")
    assert by_start.describe_label(TODAY) == "Fiscal year starts 1 Feb (FY26 = Feb 2026 – Jan 2027)"
    weeks_by_start = settings(WEEKS_445.replace("named_by: end", "named_by: start"))
    assert (weeks_by_start.year_name(TODAY), weeks_by_start.label("fiscal_month", TODAY)) == (2026, "P11 FY26")
    assert span(weeks_by_start, TODAY, "fiscal_year") == span(settings(WEEKS_445), TODAY, "fiscal_year")
    # a year from January, or one ending with December, has one name either way
    for text in ("fiscal_year_starts: january", "fiscal_weeks: 4-4-5\nfiscal_year_ends: last_saturday_of_december"):
        assert settings(text).year_name(TODAY) == settings(text + "\nfiscal_year_named_by: start").year_name(TODAY) == 2026
    # a year of weeks is named by the year its rule ends it in: the Sunday nearest
    # 31 December 2026 is 3 January 2027, and ends FY26
    new_year = of("weeks_544_new_year")
    assert span(new_year, date(2027, 1, 2), "fiscal_year") == (date(2025, 12, 29), date(2027, 1, 3))
    assert new_year.label("fiscal_year", date(2027, 1, 3)) == "FY26"
    assert new_year.label("fiscal_year", date(2027, 1, 4)) == "FY27"
    by_start_new_year = settings(CALENDARS["weeks_544_new_year"] + "\nfiscal_year_named_by: start")
    assert by_start_new_year.label("fiscal_year", date(2027, 1, 3)) == "FY26"
    # two digits, also for the 2000s
    assert settings(MONTHS_FEB).label("fiscal_year", date(2008, 3, 1)) == "FY09"


@pytest.mark.parametrize("name", [n for n in CALENDARS if n != "calendar"])
def test_periods_tile_every_day_from_2000_to_2040(name):
    """Walking each grain with following() from before 2000 to after 2040: periods
    touch, every day's start() is its period's first day, lengths are what the
    calendar says, labels count up, and shift() by n is n steps either way."""
    cal = of(name)
    for grain in cal.grains:
        period, starts = cal.start(FIRST, grain), []
        while period <= LAST:
            following = cal.following(period, grain)
            assert following > period and cal.start(following - timedelta(days=1), grain) == period
            starts.append(period)
            period = following
        starts.append(period)
        days = [(b - a).days for a, b in zip(starts, starts[1:])]
        labels = [cal.label(grain, s) for s in starts[:-1]]
        if cal.kind == "months":
            assert set(days) <= ({89, 90, 91, 92} if grain == "fiscal_quarter" else {365, 366})
            assert all(s.day == 1 and (s.month - cal.start_month) % (3 if grain == "fiscal_quarter" else 12) == 0
                       for s in starts)
        else:
            for start, length in zip(starts, days):
                last_of_year = cal.following(start, grain) == cal.following(start, "fiscal_year")
                extra = 7 if cal.weeks_in_year(start) == 53 and last_of_year else 0
                expected = {"fiscal_year": 364, "fiscal_quarter": 91,
                            "fiscal_month": 7 * cal.weeks[cal._place(start)[3] % 3]}[grain]
                assert length == expected + extra, (grain, start)
            assert all(s.weekday() == (cal.year_end.weekday + 1) % 7 for s in starts)
        prefix = {"fiscal_month": "P", "fiscal_quarter": "Q", "fiscal_year": "FY"}[grain]
        count = {"fiscal_month": 12, "fiscal_quarter": 4, "fiscal_year": None}[grain]
        if count:
            numbers = [int(label.split()[0][1:]) for label in labels]
            assert all(b == a % count + 1 for a, b in zip(numbers, numbers[1:])), labels[:30]
            assert all(label.split()[1] == cal.label("fiscal_year", s) for label, s in zip(labels, starts))
        else:
            assert all(label.startswith(prefix) and len(label) == 4 for label in labels)
            assert all(cal.year_name(b) == cal.year_name(a) + 1 for a, b in zip(starts, starts[1:]))
        for n in (1, 5, 13, 40):
            for i in range(0, len(starts) - n - 1, 7):
                assert cal.shift(starts[i], grain, n) == starts[i + n]
                assert cal.shift(starts[i + n], grain, -n) == starts[i]
                assert cal.shift(starts[i] + timedelta(days=3), grain, n) == starts[i + n]  # any day of the period


def test_grains_and_odd_arguments():
    weeks = settings(WEEKS_445)
    with pytest.raises(ProjectError, match="quarter isn't a fiscal grain"):
        weeks.start(TODAY, "quarter")
    with pytest.raises(TypeError):
        weeks.shift(TODAY, "fiscal_year", 1.5)
    with pytest.raises(TypeError):
        weeks.start("2026-12-18", "fiscal_year")
    # a datetime counts as its day; the calendar year's quarters are January's
    assert weeks.start(datetime(2026, 12, 18, 23, 30), "fiscal_month") == date(2026, 11, 29)
    assert CALENDAR.start(TODAY, "fiscal_quarter") == date(2026, 10, 1) and CALENDAR.label("fiscal_year", TODAY) == "FY26"
    # the stub's labels for calendar grains stay
    assert (CALENDAR.label("year", date(2026, 1, 1)), CALENDAR.label("quarter", date(2026, 10, 1)),
            CALENDAR.label("day", TODAY)) == ("2026", "Q4 2026", "2026-12-18")
    # far from today, past the years 1 to 9999: ValueError, which ranges turns into its sentence
    for cal in (weeks, settings(MONTHS_FEB)):
        with pytest.raises((ValueError, OverflowError)):
            cal.shift(TODAY, "fiscal_year", 8000)
        with pytest.raises((ValueError, OverflowError)):
            cal.start(date(1, 1, 5), "fiscal_year")


# ---- what other parts get ----------------------------------------------------------------------------


def test_dbt_vars_cover_1990_to_2100():
    assert CALENDAR.dbt_vars() == {}
    assert settings("fiscal_year_starts: 7\nfiscal_year_named_by: start").dbt_vars() == {
        "ml_fiscal": {"kind": "months", "start_month": 7, "named_by": "start"}}
    for name in ("weeks_445_january", "weeks_454_nrf_by_start", "weeks_544_new_year"):
        cal = of(name)
        found = cal.dbt_vars()["ml_fiscal"]
        assert set(found) == {"kind", "weeks", "year_ends", "named_by", "year_starts", "last_day"}
        assert (found["kind"], found["weeks"], found["year_ends"]) == ("weeks", list(cal.weeks), cal.year_end.text)
        starts = [date.fromisoformat(s) for s in found["year_starts"]]
        last = date.fromisoformat(found["last_day"])
        assert starts[0] <= date(1990, 1, 1) < cal.following(starts[0], "fiscal_year")
        assert starts[-1] <= date(2100, 12, 31) <= last == cal.end(starts[-1], "fiscal_year")
        assert starts == [cal.start(s, "fiscal_year") for s in starts]
        assert all(cal.following(a, "fiscal_year") == b for a, b in zip(starts, starts[1:]))
        assert {(b - a).days for a, b in zip(starts, starts[1:])} == {364, 371}
        assert len(json.dumps(found)) < 2000  # a command-line argument, also on Windows


def test_payloads_round_trip():
    for name in CALENDARS:
        cal = of(name)
        payload = cal.payload(TODAY)
        assert calendar.from_payload(json.loads(json.dumps(payload))) == cal
    assert settings(MONTHS_FEB).payload(TODAY) == {
        "kind": "months", "fiscalYearStarts": 2, "namedBy": "end",
        "label": "Fiscal year starts 1 Feb (FY27 = Feb 2026 – Jan 2027)"}
    assert settings(WEEKS_445).payload(TODAY) == {
        "kind": "weeks", "fiscalWeeks": "4-4-5", "fiscalYearEnds": "last_saturday_of_january", "namedBy": "end",
        "label": "4-4-5 weeks, the year ends on the last Saturday of January (FY27 = 1 Feb 2026 – 30 Jan 2027)"}
    assert CALENDAR.payload(TODAY) == {"kind": "calendar"}
    for bad in (None, [], {"kind": "fortnights"}, {"kind": "months", "fiscalYearStarts": 13},
                {"kind": "weeks", "fiscalWeeks": "4-4-5"}):
        with pytest.raises(ProjectError, match="The build's calendar can't be read"):
            calendar.from_payload(bad)


def test_describe_gives_the_calendar_and_now(monkeypatch, ml_today):
    monkeypatch.delenv("ML_NOW", raising=False)
    cal = settings(MONTHS_FEB)
    workspace = SimpleNamespace(calendar=cal, timezone="America/Los_Angeles", today=lambda: TODAY)
    assert calendar.describe(workspace) == {"calendar": cal.payload(TODAY), "now": "2026-12-18T12:00:00-08:00"}
    monkeypatch.setenv("ML_NOW", "2026-12-18T14:30")
    assert calendar.describe(workspace)["now"] == "2026-12-18T14:30:00-08:00"
    monkeypatch.setenv("ML_NOW", "2026-07-01T09:05:07")
    assert calendar.describe(SimpleNamespace(timezone="Europe/London"))["now"] == "2026-07-01T09:05:07+01:00"
    # where a workspace's calendar comes from: its own, its project's, its build's, else the calendar year
    weeks = settings(WEEKS_445)
    assert calendar.of(SimpleNamespace(project=SimpleNamespace(calendar=weeks))) == weeks
    recorded = SimpleNamespace(build_info=lambda: {"calendar": weeks.payload(TODAY)})
    assert calendar.of(recorded) == weeks
    assert calendar.of(SimpleNamespace(build_info=lambda: {})) is CALENDAR
    assert calendar.of(object()) is CALENDAR


def test_list_metrics_carries_the_calendar_and_now(project, monkeypatch, ml_today):
    from metric_layer.tools import FileStore, Workspace, list_metrics

    monkeypatch.delenv("ML_NOW", raising=False)
    workspace = Workspace(project.manifest, project.warehouse, FileStore(project.dashboards), project.name,
                          timezone="America/Los_Angeles")
    listed = list_metrics(workspace)
    assert listed["calendar"] == {"kind": "calendar"} and listed["now"] == "2026-12-18T12:00:00-08:00"
    zone = Workspace(project.manifest, project.warehouse, FileStore(project.dashboards), project.name)
    moment = datetime.fromisoformat(calendar.describe(zone)["now"])
    from metric_layer.project import computer_zone

    assert moment == datetime(2026, 12, 18, 12, tzinfo=ZoneInfo(computer_zone()))


def test_spine_problems():
    with_columns = {"project_configuration": {"time_spines": [{"custom_granularities": [
        {"name": g, "column_name": f"{g}_start"} for g in calendar.GRAINS]}]}}
    quarters_only = {"project_configuration": {"time_spines": [{"custom_granularities": [
        {"name": "fiscal_quarter", "column_name": "q"}, {"name": "fiscal_year", "column_name": "y"}]}]}}
    without = {"project_configuration": {"time_spines": [{"custom_granularities": []}]}}
    months, weeks = settings(MONTHS_FEB), settings(WEEKS_445)
    assert calendar.spine_problems(SimpleNamespace(calendar=CALENDAR), without) == []
    assert calendar.spine_problems(SimpleNamespace(calendar=months), with_columns) == []
    assert calendar.spine_problems(SimpleNamespace(calendar=months), quarters_only) == []
    assert calendar.spine_problems(SimpleNamespace(calendar=weeks), with_columns) == []
    for cal, manifest in ((months, without), (weeks, quarters_only), (months, {}), (weeks, {"project_configuration": None})):
        problem, = calendar.spine_problems(SimpleNamespace(calendar=cal), manifest)
        assert str(problem) == (
            f"ml.yml, line {cal.line}\ncalendar: needs fiscal columns in your daily time spine. Add "
            "{{ ml_fiscal_columns('date_day') }} to its select and the custom_granularities in docs/calendars.md.")


def test_the_template_spine_has_calendar_columns_without_a_calendar(project):
    """The template as ml setup makes it (built once per session): its spine keeps
    its days and adds calendar months, quarters and years; its metrics declare
    the three custom granularities."""
    with duckdb.connect(str(project.warehouse), read_only=True) as connection:
        rows = connection.execute("select * from metricflow_time_spine order by date_day").fetchall()
        types = connection.execute("select column_name, data_type from information_schema.columns "
                                   "where table_name = 'metricflow_time_spine' order by ordinal_position").fetchall()
    assert types == [("date_day", "DATE"), ("fiscal_month_start", "DATE"), ("fiscal_quarter_start", "DATE"),
                     ("fiscal_year_start", "DATE")]
    assert (len(rows), rows[0][0], rows[-1][0]) == (2909, date(2020, 1, 1), date(2027, 12, 18))
    assert all(row[1:] == (CALENDAR.fiscal_month_start(row[0]), CALENDAR.fiscal_quarter_start(row[0]),
                           CALENDAR.fiscal_year_start(row[0])) for row in rows)
    manifest = json.loads(project.manifest.read_text(encoding="utf-8"))
    assert calendar.spine_granularities(manifest) == set(calendar.GRAINS)
    assert calendar.spine_problems(project, manifest) == []


# ---- the macro against calendar.py, every day from 2000 to 2040 --------------------------------------------


def _dbt_env(extra: dict[str, str]) -> dict[str, str]:
    from metric_layer import dbt, oscompat

    env = {k: v for k, v in os.environ.items() if not dbt.is_flag_variable(k)}
    env.update({"DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "DO_NOT_TRACK": "1", **extra})
    return oscompat.child_env(env)


def _fixture_project(folder: Path, profile: str) -> Path:
    shutil.copytree(FIXTURE, folder, ignore=shutil.ignore_patterns("target", "logs", "*.duckdb", "macros"))
    (folder / "macros").mkdir()
    shutil.copy2(MACRO, folder / "macros" / MACRO.name)  # the file ml ships, never a copy that could drift
    (folder / "profiles.yml").write_text(profile, encoding="utf-8", newline="\n")
    return folder


DUCKDB_PROFILE = """\
fiscal_days:
  target: local
  outputs:
    local:
      type: duckdb
      path: "{{ env_var('ML_TEST_FISCAL_DB') }}"
      threads: 1
"""


def _run(name: str, base: Path) -> tuple[str, list[tuple] | str]:
    """dbt runs fiscal_days with this calendar's --vars; the rows, or dbt's output."""
    from metric_layer.dbt import dbt_executable

    folder = _fixture_project(base / name, DUCKDB_PROFILE)
    database = base / f"{name}.duckdb"
    args = [str(dbt_executable()), "run", "--project-dir", folder.as_posix(), "--profiles-dir", folder.as_posix(),
            "--target-path", (folder / "target").as_posix(), "--no-use-colors"]
    found = of(name).dbt_vars()
    if found:  # plain dbt has no variable at all
        args += ["--vars", json.dumps(found)]
    done = subprocess.run(args, env=_dbt_env({"ML_TEST_FISCAL_DB": database.as_posix()}), cwd=folder,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    if done.returncode != 0:
        return name, done.stdout + done.stderr
    with duckdb.connect(str(database), read_only=True) as connection:
        return name, connection.execute("select * from fiscal_days order by date_day").fetchall()


@pytest.fixture(scope="module")
def fiscal_days(tmp_path_factory) -> dict[str, list[tuple]]:
    """Each calendar's 14,976 rows, from dbt runs side by side (one DuckDB file each)."""
    base = tmp_path_factory.mktemp("fiscal_days")
    with ThreadPoolExecutor(max_workers=len(CALENDARS)) as pool:
        return dict(pool.map(lambda name: _run(name, base), CALENDARS))


@pytest.mark.parametrize("name", list(CALENDARS))
def test_the_macro_agrees_with_calendar_py_every_day_from_2000_to_2040(fiscal_days, name):
    rows = fiscal_days[name]
    assert isinstance(rows, list), rows[-3000:]
    cal = of(name)
    assert len(rows) == DAYS and (rows[0][0], rows[-1][0]) == (FIRST, LAST)
    wrong = [(day, columns, expected) for day, *columns in rows
             if tuple(columns) != (expected := (cal.fiscal_month_start(day), cal.fiscal_quarter_start(day),
                                                cal.fiscal_year_start(day)))]
    assert not wrong, f"{len(wrong)} days differ, like {wrong[:3]}"


def test_a_fiscal_project_builds_with_its_calendar(fiscal_project, tmp_path, monkeypatch, capsys):
    """ml build hands dbt the calendar (dbt_vars into --vars), the template's spine
    holds its periods, its metrics declare them, and MetricFlow groups by them,
    giving each period's first day."""
    from metric_layer.build import build
    from metric_layer.engine import Engine

    root = tmp_path / "weeks"
    shutil.copytree(fiscal_project.weeks, root)
    project = load_project(root)
    lines: list[str] = []
    build(project, say=lines.append)
    assert any("✓ 3/" in line and "  check" in line for line in lines), lines  # 3/3, or 3/4 with exports
    cal = project.calendar
    with duckdb.connect(str(project.warehouse), read_only=True) as connection:
        rows = connection.execute("select * from metricflow_time_spine order by date_day").fetchall()
    assert len(rows) == 2909
    assert all(tuple(row[1:]) == (cal.fiscal_month_start(row[0]), cal.fiscal_quarter_start(row[0]),
                                  cal.fiscal_year_start(row[0])) for row in rows)
    manifest = json.loads(project.manifest.read_text(encoding="utf-8"))
    assert calendar.spine_problems(project, manifest) == []
    engine = Engine(project.manifest, project.warehouse)
    try:
        quarters = engine.query(["gross_adds"], ["metric_time__fiscal_quarter"])
        months = engine.query(["gross_adds"], ["metric_time__fiscal_month"])
        # D11.11: agreement at fiscal grains, a stat (one number) against its buckets, and a ratio's total
        from metric_layer import ranges

        engine.calendar = project.calendar
        found = ranges.resolve("this_fiscal_quarter", TODAY, calendar=project.calendar)
        asked = ["gross_adds", "spend", "cpa"]
        stat = engine.query(asked, [], start=found.start, end=found.end)
        by_month = engine.query(asked, ["metric_time__fiscal_month"], start=found.start, end=found.end)
        assert len(by_month) == 2  # P10 and P11 FY27
        assert stat["gross_adds"].iloc[0] == by_month["gross_adds"].sum()
        assert stat["spend"].iloc[0] == by_month["spend"].sum()
        assert stat["cpa"].iloc[0] == pytest.approx(stat["spend"].iloc[0] / stat["gross_adds"].iloc[0])
    finally:
        engine.close()
    found = sorted(d.date() if isinstance(d, datetime) else d for d in quarters["metric_time__fiscal_quarter"])
    assert all(cal.start(d, "fiscal_quarter") == d for d in found)  # each period's first day
    assert [cal.label("fiscal_quarter", d) for d in found] == ["Q3 FY27", "Q4 FY27"]  # the sample's 120 days
    found = sorted(d.date() if isinstance(d, datetime) else d for d in months["metric_time__fiscal_month"])
    assert all(cal.start(d, "fiscal_month") == d for d in found) and found[-1] == date(2026, 11, 29)
    assert sum(months["gross_adds"]) == sum(quarters["gross_adds"])
    # D11.10: build.json records the calendar, bundle.json carries it after today, and a served
    # bundle reads it back, so hosted pages and the MCP know its periods
    from metric_layer.bundle import write_bundle
    from metric_layer.workspace import Workspace

    built = json.loads(project.target().build_info.read_text(encoding="utf-8"))
    assert built["calendar"] == cal.payload(TODAY)
    write_bundle(project, tmp_path / "bundle")
    keys = list(json.loads((tmp_path / "bundle" / "bundle.json").read_text(encoding="utf-8")))
    assert keys[keys.index("today") + 1] == "calendar"
    served = Workspace.for_bundle(tmp_path / "bundle")
    try:
        assert served.calendar == cal and served.calendar.kind == "weeks"
    finally:
        served.close()
    # D11.8: ml query's table names fiscal periods; CSV keeps each period's first day
    from metric_layer.cli import main

    monkeypatch.chdir(root)
    asked = ["query", "gross_adds", "--grain", "fiscal_quarter", "--dates", "this_fiscal_year"]
    assert main(asked) == 0
    table = capsys.readouterr().out
    assert "Q3 FY27" in table and "Q4 FY27" in table and "2026-08-02" not in table
    assert main([*asked, "--format", "csv"]) == 0
    rows = capsys.readouterr().out.splitlines()
    assert rows[0] == "metric_time__fiscal_quarter,gross_adds" and [r[:10] for r in rows[1:]] == ["2026-08-02",
                                                                                                "2026-11-01"]


# ---- Snowflake: the macro compiles, offline ----------------------------------------------------------------

# Runs one dbt command in this process with every way to reach Snowflake blocked,
# then says whether dbt tried (test_snowflake_offline.py's guard).
GUARD = '''
import socket
import sys

import snowflake.connector

ATTEMPTS = []


class Blocked(RuntimeError):
    pass


def blocked(*args, **kwargs):
    ATTEMPTS.append(sorted(kwargs))
    raise Blocked("BLOCKED: snowflake.connector.connect was called")


snowflake.connector.connect = blocked
snowflake.connector.Connection.__init__ = blocked
_connect = socket.socket.connect


def local_only(self, address):
    host = address[0] if isinstance(address, tuple) else address
    if isinstance(host, str) and (host.startswith("/") or host in ("127.0.0.1", "::1", "localhost")):
        return _connect(self, address)
    ATTEMPTS.append(["socket", str(address)])
    raise Blocked(f"BLOCKED: socket connect to {address}")


socket.socket.connect = local_only

from dbt.cli.main import dbtRunner  # noqa: E402

result = dbtRunner().invoke(sys.argv[1:])
print(f"== success={result.success} connect_attempts={len(ATTEMPTS)}")
if result.exception is not None:
    print("exception:", type(result.exception).__name__, str(result.exception)[:800])
'''

# Placeholders only: dbt compiles with --no-introspect, and the guard refuses any connection.
SNOWFLAKE_PROFILE = """\
fiscal_days:
  target: snowflake
  outputs:
    snowflake:
      type: snowflake
      account: placeholder-0000
      user: ML_TEST
      password: placeholder-not-a-secret
      role: ML_TEST
      database: ANALYTICS
      warehouse: ML_WH
      schema: ML_TEST
      threads: 1
"""


@pytest.mark.snowflake
@pytest.mark.parametrize("name", ["calendar", "months_february", "weeks_445_january"])
def test_the_macro_compiles_for_snowflake(tmp_path, name):
    pytest.importorskip("snowflake.connector")
    pytest.importorskip("dbt.adapters.snowflake")
    folder = _fixture_project(tmp_path / "fiscal_days", SNOWFLAKE_PROFILE)
    guard = tmp_path / "guard.py"
    guard.write_text(GUARD, encoding="utf-8")
    found = of(name).dbt_vars()
    args = [sys.executable, "-I", str(guard), "compile", "--no-populate-cache", "--no-introspect",
            "--select", "fiscal_days", "--project-dir", folder.as_posix(), "--profiles-dir", folder.as_posix(),
            "--target-path", (folder / "target").as_posix(), "--no-use-colors"]
    if found:
        args += ["--vars", json.dumps(found)]
    env = _dbt_env({"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "HTTPS_PROXY": "http://127.0.0.1:9",
                    "HTTP_PROXY": "http://127.0.0.1:9"})
    done = subprocess.run(args, env=env, cwd=folder, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=600)
    assert "success=True connect_attempts=0" in done.stdout, (done.stdout + done.stderr)[-3000:]
    compiled = (folder / "target" / "compiled" / "fiscal_days" / "models" / "fiscal_days.sql").read_text(encoding="utf-8")
    columns = compiled.lower().split("select date_day,", 1)[1]
    for duckdb_only in ("::", " % ", "interval ", "//", "make_date(", "strftime("):
        assert duckdb_only not in columns, duckdb_only
    for column in ("fiscal_month_start", "fiscal_quarter_start", "fiscal_year_start"):
        assert f"as {column}" in columns
    if name == "months_february":
        assert "dateadd(" in columns and "mod(extract(month from date_day) + 10, 12)" in columns
    if name == "weeks_445_january":
        assert "when date_day >= cast('2026-11-29' as date) then cast('2026-11-29' as date)" in columns


# ---- fiscal ranges, comparisons and grains in ranges.py (D11.5, D11.6 rule 5, D11.7) ----


def range_days(phrase: str, cal: Calendar | None = None, today: date = TODAY) -> tuple[date, date]:
    from metric_layer import ranges

    found = ranges.resolve(phrase, today, calendar=cal or settings(MONTHS_FEB))
    return found.start, found.end


def test_fiscal_ranges_of_d11_5():
    """On Fri 18 Dec 2026 with fiscal years from 1 Feb, and with 4-4-5 weeks."""
    from metric_layer import ranges

    weeks = settings(WEEKS_445)
    assert range_days("this_fiscal_quarter") == (date(2026, 11, 1), TODAY)
    for same in ("fiscal_quarter_to_date", "fqtd", "this FQ"):
        assert range_days(same) == range_days("this_fiscal_quarter")
    assert range_days("previous_fiscal_quarter") == (date(2026, 8, 1), date(2026, 10, 31))
    assert range_days("next_fiscal_quarter") == (date(2027, 2, 1), date(2027, 4, 30))
    assert range_days("last_4_fiscal_quarters") == (date(2026, 2, 1), TODAY)
    assert range_days("previous_2_fiscal_years") == (date(2024, 2, 1), date(2026, 1, 31))
    for same in ("this_fiscal_year", "fiscal_year_to_date", "fytd", "FYTD", "fiscal ytd"):
        assert range_days(same) == (date(2026, 2, 1), TODAY)
    assert range_days("previous FY") == (date(2025, 2, 1), date(2026, 1, 31))
    assert range_days("this_fiscal_month", weeks) == (date(2026, 11, 29), TODAY)
    assert range_days("this_fiscal_quarter", weeks) == (date(2026, 11, 1), TODAY)
    assert range_days("this_fiscal_year", weeks) == (date(2026, 2, 1), TODAY)
    found = ranges.resolve("this_fiscal_quarter", TODAY, calendar=settings(MONTHS_FEB))
    assert (found.label, ranges.extras(found)) == ("This fiscal quarter", {"fiscal": {"label": "Q4 FY27"}})
    with pytest.raises(ranges.RangeError, match=r"^this_fiscal_quarter needs a fiscal calendar\. Add calendar: "
                                                r"fiscal_year_starts: <month> to ml\.yml\.$"):
        ranges.resolve("this_fiscal_quarter", TODAY)


def test_fiscal_ranges_at_quarter_and_year_edges():
    weeks = settings(WEEKS_445)
    first = date(2026, 11, 1)  # Q4 FY27's first day
    assert range_days("this_fiscal_quarter", today=first) == (first, first)
    assert range_days("previous_fiscal_quarter", today=first) == (date(2026, 8, 1), date(2026, 10, 31))
    last = date(2027, 1, 31)  # FY27's last day
    assert range_days("this_fiscal_year", today=last) == (date(2026, 2, 1), last)
    assert range_days("this_fiscal_quarter", today=last) == (first, last)
    assert range_days("next_fiscal_year", today=last) == (date(2027, 2, 1), date(2028, 1, 31))
    # FY26 of weeks had 53: its 53rd week is in P12 and Q4, and the next day starts FY27
    assert range_days("this_fiscal_month", weeks, date(2026, 1, 31)) == (date(2025, 12, 21), date(2026, 1, 31))
    assert range_days("this_fiscal_quarter", weeks, date(2026, 1, 31)) == (date(2025, 10, 26), date(2026, 1, 31))
    assert range_days("this_fiscal_year", weeks, date(2026, 2, 1)) == (date(2026, 2, 1), date(2026, 2, 1))


def test_fiscal_comparisons_of_d11_7():
    from metric_layer import ranges

    feb, weeks = settings(MONTHS_FEB), settings(WEEKS_445)

    def compared(phrase: str, how: str, cal: Calendar) -> tuple[date, date] | None:
        found = ranges.compare(ranges.resolve(phrase, TODAY, calendar=cal), how, TODAY, calendar=cal)
        return (found.start, found.end) if found is not None else None

    # this_fiscal_quarter is on its day 48: the previous quarter's days 1 to 48, and a year before
    assert compared("this_fiscal_quarter", "previous_period", feb) == (date(2026, 8, 1), date(2026, 9, 17))
    assert compared("this_fiscal_quarter", "previous_year", feb) == (date(2025, 11, 1), date(2025, 12, 18))
    assert compared("previous_fiscal_year", "previous_period", feb) == (date(2024, 2, 1), date(2025, 1, 31))
    assert compared("previous_fiscal_year", "previous_year", feb) == (date(2024, 2, 1), date(2025, 1, 31))
    # a year of weeks: whole periods with whole periods (P10's 4 weeks with P9's 5); 364 days for a year
    assert compared("previous_fiscal_month", "previous_period", weeks) == (date(2026, 9, 27), date(2026, 10, 31))
    assert compared("previous_fiscal_month", "previous_year", weeks) == (date(2025, 11, 2), date(2025, 11, 29))


def test_fiscal_grains_and_what_they_can_show():
    """D11.1 and D11.6 rule 5: the grains a calendar offers, which stored grains fit
    them, their labels and their buckets."""
    from metric_layer import ranges

    feb, weeks, mondays = settings(MONTHS_FEB), settings(WEEKS_445), settings(CALENDARS["weeks_544_new_year"])
    plain = ["day", "week", "month", "quarter", "year"]
    assert (weeks.week_start, mondays.week_start) == (6, 0)  # after a Saturday, after a Sunday
    assert ranges.grains_from("day", CALENDAR) == plain
    assert ranges.grains_from("day", weeks) == [*plain, "fiscal_month", "fiscal_quarter", "fiscal_year"]
    assert ranges.grains_from("month", feb) == ["month", "quarter", "year", "fiscal_quarter", "fiscal_year"]
    assert ranges.grains_from("week", feb) == plain[1:]  # weeks cross a year of months' quarters
    assert ranges.grains_from("week", weeks) == plain[1:]  # Monday weeks cross Sunday-to-Saturday weeks
    assert ranges.grains_from("week", mondays) == [*plain[1:], "fiscal_month", "fiscal_quarter", "fiscal_year"]
    assert ranges.grains_from("month", weeks) == plain[2:]
    assert ranges.labels(["2026-11-01", "2026-08-01", None], "fiscal_quarter", feb) == {
        "2026-11-01": "Q4 FY27", "2026-08-01": "Q3 FY27"}
    quarter = ranges.resolve("this_fiscal_quarter", TODAY, calendar=weeks)
    found = ranges.buckets(quarter, "fiscal_month", TODAY, calendar=weeks)
    assert [(b.key, b.payload()) for b in found] == [
        ("2026-11-01", {"days": 28, "of": 28, "toDate": False}),
        ("2026-11-29", {"days": 20, "of": 28, "toDate": True})]
    with pytest.raises(ProjectError, match="fiscal_month"):
        ranges.buckets(ranges.resolve("this_fiscal_quarter", TODAY, calendar=feb), "fiscal_month", TODAY,
                       calendar=feb)


def test_fiscal_comparisons_never_reach_into_the_range_compared():
    """The review's findings 4 and 14: to date, the earlier period is clamped to its last
    day; a year of weeks' 53rd week compares with nothing."""
    from metric_layer import ranges

    feb, weeks = settings(MONTHS_FEB), settings(WEEKS_445)

    def compared(phrase: str, how: str, cal: Calendar, today: date) -> tuple[date, date]:
        found = ranges.compare(ranges.resolve(phrase, today, calendar=cal), how, today, calendar=cal)
        return found.start, found.end

    assert compared("this_fiscal_quarter", "previous_period", feb, date(2026, 7, 31)) == (date(2026, 2, 1),
                                                                                          date(2026, 4, 30))
    assert compared("this_fiscal_month", "previous_period", weeks, date(2026, 5, 2)) == (date(2026, 3, 1),
                                                                                        date(2026, 3, 28))
    assert compared("this_fiscal_year", "previous_period", weeks, date(2026, 1, 31)) == (date(2024, 1, 28),
                                                                                        date(2025, 1, 25))
    assert compared("previous_fiscal_year", "previous_year", weeks, date(2026, 2, 1)) == (date(2024, 1, 28),
                                                                                         date(2025, 1, 25))


def test_a_weekly_metric_by_fiscal_quarter_and_a_daily_one_by_hour_are_refused(weekly_project, project):
    """D11.11's refusals: rule 5 for a metric stored by week in a year of months, and a
    file asking a daily metric by hour, on the block's line."""
    from metric_layer.dashboards import DashboardError, check_dashboard, parse_dashboard
    from metric_layer.engine import Engine

    engine = Engine(weekly_project.manifest, weekly_project.warehouse)
    try:
        engine.calendar = settings(MONTHS_FEB)
        with pytest.raises(ProjectError, match=r"is stored by week, so it can't be shown by fiscal quarter\. "
                                               r"Use grain: week or month\.$"):
            engine.check_dimension("metric_time__fiscal_quarter", ["predicted_gross_adds_weekly"])
        engine.calendar = settings(CALENDARS["weeks_544_new_year"])  # weeks from Monday: they fit
        engine.check_dimension("metric_time__fiscal_quarter", ["predicted_gross_adds_weekly"])
    finally:
        engine.close()
    board = parse_dashboard("version: 2\ndates: today\nblocks:\n  - line: gross_adds\n    grain: hour\n", "hours",
                            "dashboards/hours.yml")  # today: a range Hour can show (12.2.11 rule 3)
    engine = Engine(project.manifest, project.warehouse)
    try:
        with pytest.raises(DashboardError) as raised:
            check_dashboard(board, engine)
    finally:
        engine.close()
    assert (raised.value.line, raised.value.message) == (
        4, "Gross adds is stored by day, so it can't be shown by hour. Use grain: day.")


def test_a_project_without_a_fiscal_calendar_writes_the_same_build_and_bundle(project, tmp_path, monkeypatch):
    """D11.10's seams change nothing for the calendar year: build.json gains no key,
    and bundle.json is byte for byte what it was with ORDER as before (no "calendar")."""
    from metric_layer import buildinfo, bundle
    from metric_layer.workspace import Workspace

    built = project.target().build_info.read_text(encoding="utf-8")
    assert '"calendar"' not in built and calendar.recorded(project, TODAY) is None
    monkeypatch.setattr(buildinfo, "now", lambda: "2026-12-18T20:00:00Z")
    bundle.write_bundle(project, tmp_path / "now")
    monkeypatch.setattr(bundle, "ORDER", tuple(key for key in bundle.ORDER if key != "calendar"))
    bundle.write_bundle(project, tmp_path / "before")
    assert (tmp_path / "now" / "bundle.json").read_bytes() == (tmp_path / "before" / "bundle.json").read_bytes()
    served = Workspace.for_bundle(tmp_path / "now")
    try:
        assert served.calendar == CALENDAR
    finally:
        served.close()


def test_the_check_step_refuses_a_fiscal_calendar_without_the_spines_columns(fiscal_project, tmp_path):
    """D11.4 and D11.11: an ml init project whose daily spine declares no fiscal
    granularities is refused at the calendar's line, before anything is served."""
    from metric_layer.build import build

    root = tmp_path / "months"
    shutil.copytree(fiscal_project.months, root)
    metrics = root / "pipeline" / "models" / "metrics.yml"
    text = metrics.read_text(encoding="utf-8")
    start = text.index("      custom_granularities:")
    metrics.write_text(text[:start] + text[text.index("    columns:", start):], encoding="utf-8")
    project = load_project(root)
    with pytest.raises(FileError) as raised:
        build(project, say=lambda line: None)
    assert (raised.value.file, raised.value.line) == ("ml.yml", project.calendar.line)
    assert raised.value.message == calendar.SPINE_ERROR
