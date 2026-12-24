"""The range resolver (contract 2.4.1 to 2.4.3 and 2.4.7): the grammar parses every
spelling; every phrase resolves at month, quarter and year edges, on leap days and
on every day of the week; comparisons follow 2.4.3's table; buckets mark partial
and to-date periods. Today is Friday 18 Dec 2026 unless a test says otherwise."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from metric_layer import ranges
from metric_layer.ranges import RangeError, canonical, grain_allowed, parse, period_start, resolve

TODAY = date(2026, 12, 18)


@pytest.mark.parametrize(
    "phrase, start, end, label",
    [
        ("last_30_days", date(2026, 11, 19), TODAY, "Last 30 days"),
        ("last_90_days", date(2026, 9, 20), TODAY, "Last 90 days"),
        ("previous_7_days", date(2026, 12, 11), date(2026, 12, 17), "Previous 7 days"),
        ("next_14_days", date(2026, 12, 19), date(2027, 1, 1), "Next 14 days"),
        ("next_3_days_incl", TODAY, date(2026, 12, 20), "Next 3 days, starting today"),
        ("today", TODAY, TODAY, "Today"),
        ("yesterday", date(2026, 12, 17), date(2026, 12, 17), "Yesterday"),
        ("tomorrow", date(2026, 12, 19), date(2026, 12, 19), "Tomorrow"),
        ("on_2026-07-01", date(2026, 7, 1), date(2026, 7, 1), "On 1 Jul 2026"),
        ("before_2026-07-01", None, date(2026, 6, 30), "Before 1 Jul 2026"),
        ("after_2026-07-01", date(2026, 7, 2), None, "After 1 Jul 2026"),
        ("between_2026-01-01_2026-03-31", date(2026, 1, 1), date(2026, 3, 31), "1 Jan – 31 Mar 2026"),
        ("all", None, None, "All dates"),
    ],
)
def test_resolve(phrase, start, end, label):
    found = resolve(phrase, TODAY)
    assert (found.start, found.end, found.label, found.phrase) == (start, end, label, phrase)


@pytest.mark.parametrize(
    "spelling, phrase",
    [
        ("Last 10 weeks", "last_10_weeks"),
        ("last-10-weeks", "last_10_weeks"),
        ("last 10 week", "last_10_weeks"),
        ("last_30_days_incl", "last_30_days"),
        ("last_30_days_excl", "previous_30_days"),
        ("next_14_days_excl", "next_14_days"),
        ("following_14_days", "next_14_days"),
        ("Following 2 weeks", "next_2_weeks"),
        ("last_1_month", "this_month"),
        ("current_month", "this_month"),
        ("month_to_date", "this_month"),
        ("mtd", "this_month"),
        ("wtd", "this_week"),
        ("qtd", "this_quarter"),
        ("ytd", "this_year"),
        ("year_to_date", "this_year"),
        ("last_1_day", "today"),
        ("previous_1_day", "yesterday"),
        ("next_1_day", "tomorrow"),
        ("previous_1_month", "previous_month"),
        ("next_1_quarter", "next_quarter"),
        ("last_week", "previous_week"),
        ("last_year", "previous_year"),
        ("between 2026-01-01 and 2026-03-31", "between_2026-01-01_2026-03-31"),
        ("Last_30_days_incl", "last_30_days"),
        ("Next_4_weeks", "next_4_weeks"),
        ("Current_month", "this_month"),
        ("On_2026-07-01", "on_2026-07-01"),
        ("Custom_2026-01-01_2026-03-31", "between_2026-01-01_2026-03-31"),
        ("All", "all"),
    ],
)
def test_spellings_become_canonical(spelling, phrase):
    assert canonical(spelling) == phrase


def test_phrases_that_do_not_parse_suggest_one_that_does():
    with pytest.raises(RangeError) as found:
        parse("last 30 dayz")
    assert str(found.value) == ('"last 30 dayz" isn\'t a date range. Did you mean last_30_days? '
                                "Ranges look like last_30_days, this_month or between_2026-01-01_2026-03-31.")
    assert found.value.suggestions[0] == "last_30_days"
    for bad, words in (("last_0_days", "1 to 999"), ("last_1000_days", "1 to 999"),
                       ("between_2026-03-31_2026-01-01", "starts after it ends"), ("on_2026-02-30", "isn't a date"),
                       ("on_2300-01-01", "outside the dates"), ("", "can't be empty")):
        with pytest.raises(RangeError, match=words):
            parse(bad)


def test_describe_days_and_grains():
    last = resolve("last_30_days", TODAY)
    assert last.describe() == "Last 30 days · 19 Nov – 18 Dec" and last.days() == 30 and last.includes_today
    assert resolve("next_14_days", TODAY).describe() == "Next 14 days · 19 Dec 2026 – 1 Jan 2027"
    everything = resolve("all", TODAY)
    assert everything.describe((date(2026, 8, 21), TODAY)) == "All dates · 21 Aug – 18 Dec" and everything.days() is None
    assert not resolve("previous_7_days", TODAY).includes_today
    week = resolve("last_7_days", TODAY)
    assert grain_allowed(week, "week") and not grain_allowed(week, "month") and grain_allowed(everything, "year")
    assert ranges.presets_default()[0] == "last_7_days"


@pytest.mark.parametrize(
    "day, grain, start",
    [
        (date(2026, 12, 10), "week", date(2026, 12, 7)),  # Thursday -> Monday
        (date(2026, 12, 7), "week", date(2026, 12, 7)),
        (date(2026, 12, 13), "week", date(2026, 12, 7)),  # Sunday -> the Monday before
        (date(2026, 12, 18), "month", date(2026, 12, 1)),
        (date(2026, 11, 5), "quarter", date(2026, 10, 1)),
        (date(2026, 2, 28), "quarter", date(2026, 1, 1)),
        (date(2026, 12, 18), "year", date(2026, 1, 1)),
        (date(2026, 12, 18), "day", date(2026, 12, 18)),
    ],
)
def test_period_start(day, grain, start):
    assert period_start(day, grain) == start


# ---- weeks to years (2.4.1's table and the edges) ------------------------------------

D = date


@pytest.mark.parametrize(
    "phrase, start, end, label",
    [
        ("last_10_weeks", D(2026, 10, 12), TODAY, "Last 10 weeks"),
        ("last_12_months", D(2026, 1, 1), TODAY, "Last 12 months"),
        ("previous_10_weeks", D(2026, 10, 5), D(2026, 12, 13), "Previous 10 weeks"),
        ("next_3_months_incl", D(2026, 12, 1), D(2027, 2, 28), "Next 3 months, starting this month"),
        ("this_month", D(2026, 12, 1), TODAY, "This month"),
        ("previous_month", D(2026, 11, 1), D(2026, 11, 30), "Previous month"),
        ("next_week", D(2026, 12, 21), D(2026, 12, 27), "Next week"),
        ("this_week", D(2026, 12, 14), TODAY, "This week"),
        ("this_quarter", D(2026, 10, 1), TODAY, "This quarter"),
        ("this_year", D(2026, 1, 1), TODAY, "This year"),
        ("previous_week", D(2026, 12, 7), D(2026, 12, 13), "Previous week"),
        ("previous_quarter", D(2026, 7, 1), D(2026, 9, 30), "Previous quarter"),
        ("previous_year", D(2025, 1, 1), D(2025, 12, 31), "Previous year"),
        ("next_month", D(2027, 1, 1), D(2027, 1, 31), "Next month"),
        ("next_quarter", D(2027, 1, 1), D(2027, 3, 31), "Next quarter"),
        ("next_year", D(2027, 1, 1), D(2027, 12, 31), "Next year"),
        ("last_4_quarters", D(2026, 1, 1), TODAY, "Last 4 quarters"),
        ("last_2_years", D(2025, 1, 1), TODAY, "Last 2 years"),
        ("previous_2_quarters", D(2026, 4, 1), D(2026, 9, 30), "Previous 2 quarters"),
        ("next_2_weeks", D(2026, 12, 21), D(2027, 1, 3), "Next 2 weeks"),
        ("next_2_weeks_incl", D(2026, 12, 14), D(2026, 12, 27), "Next 2 weeks, starting this week"),
        ("next_1_year_incl", D(2026, 1, 1), D(2026, 12, 31), "Next 1 year, starting this year"),
    ],
)
def test_resolve_weeks_to_years(phrase, start, end, label):
    found = resolve(phrase, TODAY)
    assert (found.start, found.end, found.label) == (start, end, label)
    assert found.includes_today == (start <= TODAY <= end)


@pytest.mark.parametrize(
    "today, phrase, start, end",
    [
        # a leap day, a Tuesday
        (D(2028, 2, 29), "this_week", D(2028, 2, 28), D(2028, 2, 29)),
        (D(2028, 2, 29), "this_month", D(2028, 2, 1), D(2028, 2, 29)),
        (D(2028, 2, 29), "last_2_months", D(2028, 1, 1), D(2028, 2, 29)),
        (D(2028, 2, 29), "previous_month", D(2028, 1, 1), D(2028, 1, 31)),
        (D(2028, 2, 29), "next_month", D(2028, 3, 1), D(2028, 3, 31)),
        (D(2028, 2, 29), "this_quarter", D(2028, 1, 1), D(2028, 2, 29)),
        (D(2028, 2, 29), "previous_year", D(2027, 1, 1), D(2027, 12, 31)),
        (D(2028, 2, 29), "last_366_days", D(2027, 3, 1), D(2028, 2, 29)),
        (D(2028, 2, 29), "next_1_month_incl", D(2028, 2, 1), D(2028, 2, 29)),
        (D(2028, 3, 15), "previous_month", D(2028, 2, 1), D(2028, 2, 29)),
        (D(2027, 3, 15), "previous_month", D(2027, 2, 1), D(2027, 2, 28)),
        # a month's last day, a Wednesday
        (D(2027, 3, 31), "this_month", D(2027, 3, 1), D(2027, 3, 31)),
        (D(2027, 3, 31), "last_2_months", D(2027, 2, 1), D(2027, 3, 31)),
        (D(2027, 3, 31), "previous_month", D(2027, 2, 1), D(2027, 2, 28)),
        (D(2027, 3, 31), "next_month", D(2027, 4, 1), D(2027, 4, 30)),
        (D(2027, 3, 31), "this_quarter", D(2027, 1, 1), D(2027, 3, 31)),
        (D(2027, 3, 31), "next_2_quarters", D(2027, 4, 1), D(2027, 9, 30)),
        # the year's last day, a Thursday, and the first day of the next, a Friday
        (D(2026, 12, 31), "this_year", D(2026, 1, 1), D(2026, 12, 31)),
        (D(2026, 12, 31), "this_week", D(2026, 12, 28), D(2026, 12, 31)),
        (D(2026, 12, 31), "next_week", D(2027, 1, 4), D(2027, 1, 10)),
        (D(2026, 12, 31), "next_14_days", D(2027, 1, 1), D(2027, 1, 14)),
        (D(2026, 12, 31), "last_10_weeks", D(2026, 10, 26), D(2026, 12, 31)),
        (D(2027, 1, 1), "this_week", D(2026, 12, 28), D(2027, 1, 1)),  # a week across two years
        (D(2027, 1, 1), "previous_week", D(2026, 12, 21), D(2026, 12, 27)),
        (D(2027, 1, 1), "this_year", D(2027, 1, 1), D(2027, 1, 1)),
        (D(2027, 1, 1), "last_12_months", D(2026, 2, 1), D(2027, 1, 1)),
        (D(2027, 1, 1), "previous_quarter", D(2026, 10, 1), D(2026, 12, 31)),
        (D(2027, 1, 1), "yesterday", D(2026, 12, 31), D(2026, 12, 31)),
        # a Monday and a Sunday: weeks start on Monday
        (D(2026, 12, 14), "this_week", D(2026, 12, 14), D(2026, 12, 14)),
        (D(2026, 12, 14), "last_2_weeks", D(2026, 12, 7), D(2026, 12, 14)),
        (D(2026, 12, 14), "previous_week", D(2026, 12, 7), D(2026, 12, 13)),
        (D(2026, 12, 14), "next_1_week_incl", D(2026, 12, 14), D(2026, 12, 20)),
        (D(2026, 12, 20), "this_week", D(2026, 12, 14), D(2026, 12, 20)),
        (D(2026, 12, 20), "previous_week", D(2026, 12, 7), D(2026, 12, 13)),
        (D(2026, 12, 20), "next_week", D(2026, 12, 21), D(2026, 12, 27)),
        # a quarter's first and last days
        (D(2026, 10, 1), "this_quarter", D(2026, 10, 1), D(2026, 10, 1)),
        (D(2026, 10, 1), "previous_quarter", D(2026, 7, 1), D(2026, 9, 30)),
        (D(2026, 10, 1), "last_2_quarters", D(2026, 7, 1), D(2026, 10, 1)),
        (D(2026, 9, 30), "this_quarter", D(2026, 7, 1), D(2026, 9, 30)),
        (D(2026, 9, 30), "next_quarter", D(2026, 10, 1), D(2026, 12, 31)),
    ],
)
def test_resolve_at_the_edges(today, phrase, start, end):
    found = resolve(phrase, today)
    assert (found.start, found.end) == (start, end)


UNITS = ("day", "week", "month", "quarter", "year")


def _days(first: date, last: date):
    day = first
    while day <= last:
        yield day
        day += timedelta(days=1)


def test_every_day_of_three_years_resolves_by_the_rules():
    """2.4.1's meanings, checked on every day from 2026 to 2028 (a leap year)
    for every unit: whole periods are whole, to-date ranges end today."""
    for today in _days(D(2026, 1, 1), D(2028, 12, 31)):
        for unit in UNITS:
            current = period_start(today, unit)
            for count in (2, 3, 13):
                plural = unit + "s"
                last = resolve(f"last_{count}_{plural}", today)
                pieces = ranges.buckets(last, unit, today)
                assert last.end == today and len(pieces) == count and pieces[-1].to_date, (today, unit, count)
                assert not pieces[0].partial and last.start == pieces[0].start
                previous = resolve(f"previous_{count}_{plural}", today)
                pieces = ranges.buckets(previous, unit, today)
                assert previous.end == current - timedelta(days=1) and len(pieces) == count
                assert not any(b.partial or b.to_date for b in pieces), (today, unit, count)
                ahead = resolve(f"next_{count}_{plural}", today)
                pieces = ranges.buckets(ahead, unit, today)
                assert ahead.start == ranges.period_end(today, unit) + timedelta(days=1) and len(pieces) == count
                assert not any(b.partial or b.to_date for b in pieces)
                incl = resolve(f"next_{count}_{plural}_incl", today)
                pieces = ranges.buckets(incl, unit, today)
                assert incl.start == current and len(pieces) == count and pieces[0].to_date
                assert not any(b.partial for b in pieces)
            this = resolve("today" if unit == "day" else f"this_{unit}", today)
            assert (this.start, this.end) == (current, today) and this.includes_today


# ---- comparisons (2.4.3) -------------------------------------------------------------


@pytest.mark.parametrize(
    "today, phrase, period, year",
    [
        # 2.4.3's table, today = Friday 18 Dec 2026
        (TODAY, "last_30_days", (D(2026, 10, 20), D(2026, 11, 18)), (D(2025, 11, 20), D(2025, 12, 19))),
        (TODAY, "last_10_weeks", (D(2026, 8, 3), D(2026, 10, 9)), (D(2025, 10, 13), D(2025, 12, 19))),
        (TODAY, "previous_month", (D(2026, 10, 1), D(2026, 10, 31)), (D(2025, 11, 1), D(2025, 11, 30))),
        (TODAY, "previous_3_months", (D(2026, 6, 1), D(2026, 8, 31)), (D(2025, 9, 1), D(2025, 11, 30))),
        (TODAY, "this_month", (D(2026, 11, 1), D(2026, 11, 18)), (D(2025, 12, 1), D(2025, 12, 18))),
        (D(2027, 3, 31), "this_month", (D(2027, 2, 1), D(2027, 2, 28)), (D(2026, 3, 1), D(2026, 3, 31))),
        (TODAY, "this_quarter", (D(2026, 7, 1), D(2026, 9, 18)), (D(2025, 10, 1), D(2025, 12, 18))),
        (TODAY, "year_to_date", (D(2025, 1, 1), D(2025, 12, 18)), (D(2025, 1, 1), D(2025, 12, 18))),
        (TODAY, "last_12_months", (D(2025, 1, 1), D(2025, 12, 18)), (D(2025, 1, 1), D(2025, 12, 18))),
        (TODAY, "between_2026-01-01_2026-03-31", (D(2025, 10, 3), D(2025, 12, 31)), (D(2025, 1, 1), D(2025, 3, 31))),
        (TODAY, "on_2026-07-01", (D(2026, 6, 30), D(2026, 6, 30)), (D(2025, 7, 2), D(2025, 7, 2))),
        (TODAY, "today", (D(2026, 12, 17), D(2026, 12, 17)), (D(2025, 12, 19), D(2025, 12, 19))),
        (TODAY, "yesterday", (D(2026, 12, 16), D(2026, 12, 16)), (D(2025, 12, 18), D(2025, 12, 18))),
        # month ends: a to-date month is clamped to the earlier month's last day
        (D(2027, 5, 31), "this_month", (D(2027, 4, 1), D(2027, 4, 30)), (D(2026, 5, 1), D(2026, 5, 31))),
        (D(2027, 4, 30), "this_month", (D(2027, 3, 1), D(2027, 3, 30)), (D(2026, 4, 1), D(2026, 4, 30))),
        (D(2027, 3, 31), "last_2_months", (D(2026, 12, 1), D(2027, 1, 31)), (D(2026, 2, 1), D(2026, 3, 31))),
        (D(2027, 3, 31), "previous_month", (D(2027, 1, 1), D(2027, 1, 31)), (D(2026, 2, 1), D(2026, 2, 28))),
        # quarters
        (TODAY, "previous_quarter", (D(2026, 4, 1), D(2026, 6, 30)), (D(2025, 7, 1), D(2025, 9, 30))),
        (D(2026, 12, 31), "this_quarter", (D(2026, 7, 1), D(2026, 9, 30)), (D(2025, 10, 1), D(2025, 12, 31))),
        (D(2027, 3, 31), "this_quarter", (D(2026, 10, 1), D(2026, 12, 31)), (D(2026, 1, 1), D(2026, 3, 31))),
        (TODAY, "next_3_months_incl", (D(2026, 9, 1), D(2026, 11, 30)), (D(2025, 12, 1), D(2026, 2, 28))),
        # leap years: 29 Feb 2028 moves to 28 Feb 2027; a whole February maps to a whole February
        (D(2028, 2, 29), "this_month", (D(2028, 1, 1), D(2028, 1, 29)), (D(2027, 2, 1), D(2027, 2, 28))),
        (D(2028, 2, 29), "this_quarter", (D(2027, 10, 1), D(2027, 11, 29)), (D(2027, 1, 1), D(2027, 2, 28))),
        (D(2028, 3, 15), "previous_month", (D(2028, 1, 1), D(2028, 1, 31)), (D(2027, 2, 1), D(2027, 2, 28))),
        (D(2029, 3, 15), "previous_month", (D(2029, 1, 1), D(2029, 1, 31)), (D(2028, 2, 1), D(2028, 2, 29))),
        (TODAY, "between_2028-02-01_2028-02-29", (D(2028, 1, 3), D(2028, 1, 31)), (D(2027, 2, 1), D(2027, 2, 28))),
        (D(2028, 2, 29), "last_7_days", (D(2028, 2, 16), D(2028, 2, 22)), (D(2027, 2, 24), D(2027, 3, 2))),
        (D(2028, 3, 31), "this_month", (D(2028, 2, 1), D(2028, 2, 29)), (D(2027, 3, 1), D(2027, 3, 31))),
    ],
)
def test_compare(today, phrase, period, year):
    found = resolve(phrase, today)
    before = ranges.compare(found, "previous_period", today)
    last_year = ranges.compare(found, "previous_year", today)
    assert (before.start, before.end) == period
    assert (last_year.start, last_year.end) == year


def test_compare_captions_open_ranges_and_bad_values():
    assert ranges.compare(resolve("last_30_days", TODAY), "previous_period", TODAY).label == "previous 30 days"
    assert ranges.compare(resolve("this_month", TODAY), "previous_period", TODAY).label == "1 – 18 Nov"
    assert ranges.compare(resolve("last_30_days", TODAY), "previous_year", TODAY).label == "the same days last year"
    for open_range in ("before_2026-07-01", "after_2026-07-01", "all"):
        assert ranges.compare(resolve(open_range, TODAY), "previous_period", TODAY) is None
    assert ranges.compare(resolve("last_30_days", TODAY), "none", TODAY) is None
    assert ranges.OPEN_RANGE == "Comparing needs a range with a start and an end."
    with pytest.raises(RangeError, match="Did you mean previous_year"):
        ranges.compare(resolve("last_30_days", TODAY), "previous_yaer", TODAY)
    with pytest.raises(RangeError, match="outside the dates"):  # 1900 has no year before it
        ranges.compare(resolve("between_1900-01-01_1900-01-31", TODAY), "previous_year", TODAY)


def test_previous_year_lines_up_weekdays_and_whole_periods_line_up_with_whole_periods():
    for today in _days(D(2026, 1, 1), D(2028, 12, 31)):
        for phrase in ("last_7_days", "last_4_weeks", "this_week", "previous_week", "today"):
            found = resolve(phrase, today)
            year = ranges.compare(found, "previous_year", today)
            assert (found.start - year.start).days == 364 and (found.end - year.end).days == 364
        for unit in ("week", "month", "quarter", "year"):
            whole = resolve(f"previous_2_{unit}s", today)
            before = ranges.compare(whole, "previous_period", today)
            assert before.end == whole.start - timedelta(days=1)
            pieces = ranges.buckets(before, unit, today)
            assert len(pieces) == 2 and not any(b.partial for b in pieces), (today, unit)


# ---- buckets, grains, bounds and labels ---------------------------------------------


def test_buckets_mark_partial_and_to_date_periods():
    weeks = ranges.buckets(resolve("last_30_days", TODAY), "week", TODAY)
    assert [(b.start, b.days, b.of, b.partial, b.to_date) for b in weeks] == [
        (D(2026, 11, 16), 4, 7, True, False),  # 16 – 22 Nov: 4 of 7 days (19 – 22 Nov)
        (D(2026, 11, 23), 7, 7, False, False),
        (D(2026, 11, 30), 7, 7, False, False),
        (D(2026, 12, 7), 7, 7, False, False),
        (D(2026, 12, 14), 5, 7, True, True),
    ]
    months = ranges.buckets(resolve("last_90_days", TODAY), "month", TODAY)
    assert [(b.start, b.days, b.of) for b in months] == [
        (D(2026, 9, 1), 11, 30), (D(2026, 10, 1), 31, 31), (D(2026, 11, 1), 30, 30), (D(2026, 12, 1), 18, 31)]
    whole = ranges.buckets(resolve("previous_4_weeks", TODAY), "week", TODAY)
    assert len(whole) == 4 and not any(b.partial or b.to_date for b in whole)
    days = ranges.buckets(resolve("last_7_days", TODAY), "day", TODAY)
    assert len(days) == 7 and [b.to_date for b in days] == [False] * 6 + [True] and not any(b.partial for b in days)
    leap = ranges.buckets(resolve("between_2028-02-01_2028-02-29", TODAY), "month", TODAY)
    assert [(b.days, b.of, b.partial) for b in leap] == [(29, 29, False)]
    # a prediction's last day cuts a week short (rule 12)
    ahead = ranges.buckets(resolve("next_14_days", TODAY), "week", TODAY)
    assert [(b.start, b.days, b.partial) for b in ahead] == [
        (D(2026, 12, 14), 2, True), (D(2026, 12, 21), 7, False), (D(2026, 12, 28), 5, True)]
    assert ranges.buckets(resolve("all", TODAY), "month", TODAY) == []
    data = ranges.buckets(resolve("all", TODAY), "month", TODAY, (D(2026, 8, 21), TODAY))
    assert data[0].start == D(2026, 8, 1) and data[0].days == 11 and data[-1].to_date


def test_grain_allowed():
    week = resolve("last_7_days", TODAY)
    assert grain_allowed(week, "day") and grain_allowed(week, "week")
    assert not any(grain_allowed(week, g) for g in ("month", "quarter", "year"))
    assert grain_allowed(resolve("this_month", D(2026, 12, 3)), "month")  # counted in months: always by month
    assert not grain_allowed(resolve("this_month", D(2026, 12, 3)), "quarter")
    assert grain_allowed(resolve("previous_month", D(2027, 3, 15)), "month")  # a 28-day February
    assert grain_allowed(resolve("previous_quarter", D(2026, 4, 2)), "quarter")  # 90 days
    assert grain_allowed(resolve("all", TODAY), "year")
    # D11.6 rule 3 and 12.2.11 rule 3: hours for 31 days or less, minutes 16 hours, seconds 16 minutes
    assert grain_allowed(week, "hour") and not grain_allowed(resolve("last_90_days", TODAY), "hour")
    assert not grain_allowed(week, "minute") and not grain_allowed(week, "second")
    assert not grain_allowed(resolve("all", TODAY), "hour")  # open: no length to check


def test_dates_outside_1900_to_2199_are_refused_not_crashed():
    """SEC-4 and ROB-5: an as-of date at either end of the calendar is a RangeError
    (a 400 in the API), never an OverflowError."""
    for today in (D(1, 1, 1), D(1899, 12, 31), D(2200, 1, 1), D(9999, 12, 31)):
        for phrase in ("last_30_days", "next_14_days", "all", "last_999_years", "between_2026-01-01_2026-01-31"):
            with pytest.raises(RangeError, match="outside the dates ml handles"):
                resolve(phrase, today)
    with pytest.raises(RangeError, match="Last 999 years reaches 1028-01-01"):
        resolve("last_999_years", TODAY)
    with pytest.raises(RangeError, match="outside the dates"):
        resolve("next_14_days", D(2199, 12, 31))
    assert resolve("last_30_days", D(1900, 1, 30)).start == D(1900, 1, 1)
    with pytest.raises(RangeError, match="isn't a date range"):
        parse("last " * 100)


def test_period_helpers():
    assert ranges.period_end(D(2028, 2, 10), "month") == D(2028, 2, 29)
    assert ranges.period_end(D(2026, 12, 18), "week") == D(2026, 12, 20)
    assert ranges.period_end(D(2026, 11, 5), "quarter") == D(2026, 12, 31)
    assert ranges.shift(D(2027, 3, 31), "month", -1) == D(2027, 2, 28)
    assert ranges.shift(D(2028, 2, 29), "year", -1) == D(2027, 2, 28)
    assert ranges.period_label(D(2026, 12, 14), "week") is None


def test_describe_weeks_to_years():
    assert resolve("last_10_weeks", TODAY).describe() == "Last 10 weeks · 12 Oct – 18 Dec"
    assert resolve("last_90_days", TODAY).describe() == "Last 90 days · 20 Sep – 18 Dec"
    assert resolve("next_3_months_incl", TODAY).describe() == "Next 3 months, starting this month · 1 Dec 2026 – 28 Feb 2027"
    assert resolve("previous_year", TODAY).describe() == "Previous year · 1 Jan – 31 Dec 2025"
    assert resolve("this_month", TODAY).describe() == "This month · 1 – 18 Dec"


# ---- both ways: what happened, and the days ahead ----------------------------------------


@pytest.mark.parametrize("text, phrase, label, start, end", [
    ("last_12_months_and_next_2_months", "last_12_months_and_next_2_months", "Last 12 months and next 2 months", "2026-01-01", "2027-02-28"),
    ("Last 90 days and the next 30 days", "last_90_days_and_next_30_days", "Last 90 days and next 30 days", "2026-09-20", "2027-01-17"),
    ("ytd plus following 3 weeks", "this_year_and_next_3_weeks", "This year and next 3 weeks", "2026-01-01", "2027-01-10"),
    ("last_4_years_and_next_month", "last_4_years_and_next_month", "Last 4 years and next month", "2023-01-01", "2027-01-31"),
    ("last_7_days_and_next_1_day", "last_7_days_and_next_1_day", "Last 7 days and next day", "2026-12-12", "2026-12-19"),
    ("all and next 2 quarters", "all_and_next_2_quarters", "All dates and next 2 quarters", None, "2027-06-30"),
])
def test_a_range_can_look_both_ways(text, phrase, label, start, end):
    today = date(2026, 12, 18)
    found = ranges.resolve(text, today)
    assert (found.phrase, found.label) == (phrase, label)
    assert (found.start and found.start.isoformat(), found.end.isoformat()) == (start, end)
    assert ranges.canonical(phrase) == phrase and ranges.looks_ahead(phrase)
    # its past is the plain range, to the letter: totals and comparisons use only that
    back = phrase.split("_and_next_")[0]
    assert found.past == ranges.resolve(back, today) and not ranges.looks_ahead(back)
    assert ranges.compare(found, "previous_period", today) == ranges.compare(found.past, "previous_period", today)


@pytest.mark.parametrize("text, says", [
    ("previous_month_and_next_2_months", "only a range of days or longer that runs to today can look ahead too"),
    ("last_24_hours_and_next_2_days", "only a range of days or longer that runs to today can look ahead too"),
    ("last_30_days_and_next_2_hours", "looks ahead by hours"),
    ("last_30_days_and_next_2_months_incl", "leave out _incl"),
])
def test_a_range_that_cant_look_both_ways_says_why(text, says):
    with pytest.raises(ranges.RangeError, match=says):
        ranges.resolve(text, date(2026, 12, 18), now=datetime(2026, 12, 18, 12, tzinfo=timezone.utc))


def test_between_still_takes_and():
    assert ranges.canonical("between 2026-01-01 and 2026-02-01") == "between_2026-01-01_2026-02-01"
