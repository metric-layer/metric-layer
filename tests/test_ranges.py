"""The range resolver's first version (contract 2.4.7): the grammar parses every
spelling, and day ranges, absolute ranges and `all` resolve. Today is Friday
18 Dec 2026. Track P1 adds weeks to years, comparisons and buckets."""

from __future__ import annotations

from datetime import date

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


def test_weeks_to_years_parse_but_resolve_later():
    spec = parse("last_10_weeks")
    assert (spec.kind, spec.count, spec.unit, spec.include_current) == ("last", 10, "week", True)
    with pytest.raises(RangeError, match="isn't built yet|aren't built yet"):
        resolve("last_10_weeks", TODAY)
    with pytest.raises(RangeError, match="built yet"):
        ranges.compare(resolve("last_30_days", TODAY), "previous_period", TODAY)
    with pytest.raises(RangeError, match="built yet"):
        ranges.buckets(resolve("last_30_days", TODAY), "week", TODAY)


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
