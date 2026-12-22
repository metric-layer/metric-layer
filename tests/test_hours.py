"""Hours, minutes and seconds (contract Part 11, D11; Part 12, NEW-18): the range
grammar's times, buckets across daylight-saving changes, exact bounds, and the
engine on the hourly and second-grain fixtures (V27, V-EC9).

ML_NOW fixes "now" (the conftest sets ML_TODAY=2026-12-18; now is then noon unless a
test passes its own)."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from metric_layer import ranges
from metric_layer.files import ProjectError
from metric_layer.ranges import RangeError

LA = ZoneInfo("America/Los_Angeles")
LONDON = ZoneInfo("Europe/London")
NOW = datetime(2026, 12, 18, 14, 30, tzinfo=LA)
TODAY = NOW.date()


def at(phrase: str, now: datetime = NOW, **more) -> ranges.DateRange:
    return ranges.resolve(phrase, now.date(), now=now, **more)


# ---- the grammar (D11.5, 12.2.11) ---------------------------------------------------------


def test_hour_phrases_count_from_now():
    found = at("last_24_hours")
    assert (found.start_at, found.end_at) == (datetime(2026, 12, 17, 15, tzinfo=LA), NOW)
    assert found.describe() == "Last 24 hours · 17 Dec 15:00 – 18 Dec 14:30"
    found = at("previous_6_hours")
    assert (found.start_at, found.end_at) == (datetime(2026, 12, 18, 8, tzinfo=LA),
                                              datetime(2026, 12, 18, 13, 59, 59, tzinfo=LA))
    assert found.describe() == "Previous 6 hours · 08:00 – 13:59"
    assert at("this_hour").describe() == "This hour · 14:00 – 14:30"
    for spelling in ("Last 24 hours", "last-24-hours", "last_24_hrs"):
        assert ranges.canonical(spelling) == "last_24_hours"
    with pytest.raises(RangeError, match=r"counts 1 to 744 hours, not 745"):
        ranges.parse("last_745_hours")


def test_minute_and_second_phrases():
    now = datetime(2026, 12, 18, 10, 20, 30, tzinfo=LA)
    cases = {
        "last_30_minutes": ("09:51:00", "10:20:30", "Last 30 minutes · 09:51 – 10:20"),
        "previous_15_minutes": ("10:05:00", "10:19:59", "Previous 15 minutes · 10:05 – 10:19"),
        "this_minute": ("10:20:00", "10:20:30", "This minute · 10:20:00 – 10:20:30"),
        "last_90_seconds": ("10:19:01", "10:20:30", "Last 90 seconds · 10:19:01 – 10:20:30"),
    }
    for phrase, (first, last, shown) in cases.items():
        found = at(phrase, now)
        assert (found.start_at.strftime("%H:%M:%S"), found.end_at.strftime("%H:%M:%S")) == (first, last), phrase
        assert found.describe() == shown
    for spelling in ("last 30 minutes", "last-30-minutes", "last_30_mins", "Last 30 Minutes"):
        assert ranges.canonical(spelling) == "last_30_minutes"
    assert ranges.canonical("Last 90 seconds") == "last_90_seconds"
    with pytest.raises(RangeError, match=r"counts 1 to 1,440 minutes"):
        ranges.parse("last_1441_minutes")
    with pytest.raises(RangeError, match=r"counts 1 to 3,600 seconds"):
        ranges.parse("previous_3601_seconds")


def test_written_times_include_their_last_minute_or_second():
    now = datetime(2026, 12, 18, 10, 20, 30, tzinfo=LA)
    found = at("between_2026-12-18T10:15_2026-12-18T10:20", now)
    assert (found.start_at.strftime("%H:%M:%S"), found.end_at.strftime("%H:%M:%S")) == ("10:15:00", "10:20:59")
    assert found.label == "18 Dec 2026, 10:15 – 10:20"
    found = at("between_2026-12-18T10:15:30_2026-12-18T10:15:40", now)
    assert found.end_at.strftime("%H:%M:%S") == "10:15:40"
    assert at("after_2026-12-18T10:15", now).start_at.strftime("%H:%M:%S") == "10:16:00"
    assert at("before_2026-12-18T10:15", now).end_at.strftime("%H:%M:%S") == "10:14:59"
    on = at("on_2026-12-18T10:15", now)
    assert (on.start_at.strftime("%H:%M:%S"), on.end_at.strftime("%H:%M:%S")) == ("10:15:00", "10:15:59")
    with pytest.raises(RangeError, match="mixes a date and a time"):
        ranges.parse("between_2026-12-18_2026-12-18T10:20")


def test_daylight_saving_times_in_phrases():
    """12.2.11: a repeated time means the first unless an offset says otherwise; a time
    that doesn't exist is refused."""
    now = datetime(2026, 11, 1, 12, tzinfo=LA)
    first = at("on_2026-11-01T01:30", now)
    second = at("on_2026-11-01T01:30-08:00", now)
    assert first.start_at.utcoffset() == timedelta(hours=-7) and second.start_at.utcoffset() == timedelta(hours=-8)
    with pytest.raises(RangeError, match=r"^2027-03-14T02:30 doesn't exist in America/Los_Angeles \(clocks move "
                                         r"from 02:00 to 03:00\)\.$"):
        at("on_2027-03-14T02:30", datetime(2027, 3, 14, 12, tzinfo=LA))


def test_hours_need_now():
    with pytest.raises(RangeError, match="last_24_hours counts from now"):
        ranges.resolve("last_24_hours", TODAY)
    assert ranges.needs("last_24_hours") == {"now"} and ranges.needs("this_fiscal_quarter") == {"calendar"}
    assert ranges.needs("last_30_days") == set()


def test_as_of_means_the_end_of_that_day():
    """D11.5: as_of stays a date; at hour grain it means the end of that day."""
    found = ranges.resolve("last_24_hours", date(2026, 12, 10), now=NOW)
    assert found.end_at == datetime(2026, 12, 10, 23, 59, 59, tzinfo=LA)
    assert found.start_at == datetime(2026, 12, 10, 0, tzinfo=LA)


# ---- buckets (D11.6 rule 2, 12.2.11 rule 2) ------------------------------------------------


def labels(found: ranges.DateRange, grain: str, now: datetime, zone=LA) -> list[str]:
    return [ranges.period_label(b.start_at, grain, zone=zone)
            for b in ranges.buckets(found, grain, now.date(), now=now)]


@pytest.mark.parametrize("zone,fall,spring", [
    (LA, date(2026, 11, 1), date(2026, 3, 8)),
    (LONDON, date(2026, 10, 25), date(2026, 3, 29)),
])
def test_hour_buckets_across_daylight_saving(zone, fall, spring):
    """Spring forward has no hour that the clocks skip; fall back has the repeated
    hour twice, keyed with different offsets and labelled 01:00 and 01:00 (2nd)."""
    late = datetime.combine(fall, datetime.min.time()).replace(hour=23, minute=59, second=59, tzinfo=zone)
    shown = labels(at("today", late), "hour", late, zone)
    repeated = "01:00" if zone is LA else "01:00"
    assert len(shown) == 25 and shown.count(repeated) == 1 and shown.count(f"{repeated} (2nd)") == 1
    keys = [b.key for b in ranges.buckets(at("today", late), "hour", fall, now=late)]
    assert len(set(keys)) == 25  # every hour its own key
    late = datetime.combine(spring, datetime.min.time()).replace(hour=23, minute=59, second=59, tzinfo=zone)
    shown = labels(at("today", late), "hour", late, zone)
    skipped = "02:00" if zone is LA else "01:00"
    assert len(shown) == 23 and skipped not in shown


def test_minute_buckets_across_fall_back():
    """12.2.11's test: on 1 Nov 2026 the minutes 01:00 to 01:59 appear twice in Los Angeles."""
    found = at("between_2026-11-01T00:30_2026-11-01T02:29", datetime(2026, 11, 1, 12, tzinfo=LA))
    stamps = ranges.buckets(found, "minute", date(2026, 11, 1), now=datetime(2026, 11, 1, 12, tzinfo=LA))
    assert len(stamps) == 180  # 00:30 to 02:29 holds a repeated hour: 3 hours of real time
    offsets = {b.start_at.utcoffset() for b in stamps if b.start_at.strftime("%H") == "01"}
    assert offsets == {timedelta(hours=-7), timedelta(hours=-8)}


def test_the_current_hour_and_minute_are_to_date():
    stamps = ranges.buckets(at("today"), "hour", TODAY, now=NOW)
    assert stamps[-1].key == "2026-12-18T14:00:00-08:00" and len(stamps) == 15
    assert stamps[-1].payload() == {"minutes": 30, "of": 60, "toDate": True}
    now = datetime(2026, 12, 18, 10, 20, 30, tzinfo=LA)
    minutes = ranges.buckets(at("last_30_minutes", now), "minute", now.date(), now=now)
    assert len(minutes) == 30 and minutes[-1].payload() == {"seconds": 30, "of": 60, "toDate": True}
    seconds = ranges.buckets(at("last_90_seconds", now), "second", now.date(), now=now)
    assert len(seconds) == 90 and seconds[-1].payload() == {"toDate": True}


def test_grain_limits_and_their_sentences():
    assert ranges.grain_refusal(at("last_31_days"), "hour") is None
    assert ranges.grain_refusal(at("last_32_days"), "hour") == "Hour needs a range of 31 days or less."
    assert ranges.grain_refusal(at("last_16_hours"), "minute") is None
    assert ranges.grain_refusal(at("last_17_hours"), "minute") == "Minute needs a range of 16 hours or less."
    now = datetime(2026, 12, 18, 10, 20, 30, tzinfo=LA)
    assert ranges.grain_refusal(at("last_16_minutes", now), "second") is None
    assert ranges.grain_refusal(at("last_17_minutes", now), "second") == "Second needs a range of 16 minutes or less."
    with pytest.raises(RangeError, match="Hour needs a range of 31 days or less."):
        ranges.buckets(at("last_90_days"), "hour", TODAY, now=NOW)


def test_hour_labels_with_the_day_at_midnight():
    assert ranges.period_label("2026-12-18T14:00:00-08:00", "hour") == "14:00"
    assert ranges.period_label("2026-12-18T00:00:00-08:00", "hour") == "18 Dec 00:00"
    assert ranges.period_label("2026-12-18T10:15:00-08:00", "minute") == "10:15"
    assert ranges.period_label("2026-12-18T10:15:30-08:00", "second") == "10:15:30"
    assert ranges.period_label("2026-11-01T01:00:00-08:00", "hour", zone="America/Los_Angeles") == "01:00 (2nd)"
    assert ranges.period_label(date(2026, 12, 14), "week") is None  # days to years: their first day names them


def test_both_browser_zones_see_the_same_labels():
    """2.4.7 extended to times: labels come from the key's own clock and the project's
    zone, never from the reader's."""
    key = "2026-12-18T14:00:00-08:00"
    assert ranges.period_label(key, "hour", zone="America/Los_Angeles") == "14:00"
    assert ranges.period_label(datetime.fromisoformat(key).astimezone(timezone.utc), "hour",
                               zone="America/Los_Angeles") == "14:00"


# ---- comparisons (D11.7, 12.2.11 rule 8) ----------------------------------------------------


def test_hours_compare_hour_by_hour():
    today = at("today")
    before = ranges.compare(today, "previous_period", TODAY)
    assert (before.start_at, before.end_at) == (datetime(2026, 12, 17, 0, tzinfo=LA), datetime(2026, 12, 17, 14, 30, tzinfo=LA))
    last_year = ranges.compare(today, "previous_year", TODAY)
    assert (last_year.start_at, last_year.end_at) == (datetime(2025, 12, 19, 0, tzinfo=LA),
                                                      datetime(2025, 12, 19, 14, 30, tzinfo=LA))
    day = ranges.compare(at("last_24_hours"), "previous_period", TODAY)
    assert (day.start_at, day.end_at, day.label) == (datetime(2026, 12, 16, 15, tzinfo=LA),
                                                     datetime(2026, 12, 17, 14, 30, tzinfo=LA), "previous 24 hours")
    year = ranges.compare(at("last_24_hours"), "previous_year", TODAY)
    assert year.start_at == datetime(2025, 12, 18, 15, tzinfo=LA)  # 364 days, same time of day
    now = datetime(2026, 12, 18, 10, 20, 30, tzinfo=LA)
    minutes = ranges.compare(at("last_30_minutes", now), "previous_period", now.date())
    assert (minutes.start_at.strftime("%H:%M:%S"), minutes.end_at.strftime("%H:%M:%S")) == ("09:21:00", "09:50:30")


# ---- the engine on the hourly fixture (V27, D11.6 rules 1, 6 and 7) -----------------------


@pytest.fixture(scope="module")
def hourly(hourly_project):
    from metric_layer.workspace import Workspace

    workspace = Workspace.for_project(hourly_project)  # the project's zone on a locked DuckDB connection
    yield workspace.engine()
    workspace.close()


def raw_visits(raw, project, start: datetime, end: datetime) -> float:
    """visits between two instants, straight from the table (end exclusive)."""
    [(value,)] = raw(project.warehouse, "select sum(visits) from main.fct_site_visits "
                     "where visit_at >= cast(? as timestamptz) and visit_at < cast(? as timestamptz)",
                     [start.isoformat(), end.isoformat()])
    return float(value or 0)


def test_hour_buckets_from_the_warehouse_across_fall_back(hourly, hourly_project, raw):
    """V27: on a locked DuckDB connection in the project's zone, the fall-back day has 25
    hours, two of them 01:00 with different offsets, and the totals equal raw SQL."""
    late = datetime(2026, 11, 1, 23, 59, 59, tzinfo=LA)
    day = ranges.resolve("today", late.date(), now=late)
    frame = hourly.query(["visits"], ["metric_time__hour"], start=day.start, end=day.end,
                         start_at=day.start_at, end_at=day.end_at)
    hours = pd.to_datetime(frame["metric_time__hour"])
    assert len(frame) == 25
    local = [h.tz_convert(LA) if h.tzinfo else h.tz_localize(timezone.utc).tz_convert(LA) for h in hours]
    assert sum(1 for h in local if h.hour == 1) == 2
    assert {h.utcoffset() for h in local if h.hour == 1} == {timedelta(hours=-7), timedelta(hours=-8)}
    first = datetime(2026, 11, 1, 0, tzinfo=LA)
    assert frame["visits"].sum() == raw_visits(raw, hourly_project, first, datetime(2026, 11, 2, 0, tzinfo=LA))
    keys = {b.key for b in ranges.buckets(day, "hour", late.date(), now=late)}
    assert {h.isoformat() for h in local} == keys  # every row is a bucket, keyed as the buckets are


def test_last_24_hours_equals_raw_sql_and_its_stat(hourly, hourly_project, raw):
    """D11.11: last_24_hours against raw SQL; rule 6: the stat is the sum of its buckets."""
    found = ranges.resolve("last_24_hours", TODAY, now=NOW)
    bounds = dict(start=found.start, end=found.end, start_at=found.start_at, end_at=found.end_at)
    lines = hourly.query(["visits"], ["metric_time__hour"], **bounds)
    stat = hourly.query(["visits"], **bounds)["visits"].iloc[0]
    truth = raw_visits(raw, hourly_project, found.start_at, datetime(2026, 12, 18, 15, tzinfo=LA))
    assert len(lines) == 24 and lines["visits"].sum() == stat == truth


def test_hour_bounds_carry_the_zones_offset(hourly):
    found = ranges.resolve("last_24_hours", TODAY, now=NOW)
    sql = hourly.compile(["visits"], ["metric_time__hour"], start=found.start, end=found.end,
                         start_at=found.start_at, end_at=found.end_at)
    assert "'2026-12-17 15:00:00-08:00'" in sql and "'2026-12-18 14:00:00-08:00'" in sql


def test_hourly_and_daily_metrics_share_a_request_by_day(hourly):
    """D11.6 rule 7: by day, an hourly and a daily metric over whole days are one
    request; by hour, the hourly metric is its own (and a daily one is refused)."""
    found = ranges.resolve("last_7_days", TODAY, now=NOW)
    whole = dict(start=found.start, end=found.end)
    plan = hourly.plan(["visits", "gross_adds"], ["metric_time__day"], **whole)
    assert len(plan.parts) == 1
    with pytest.raises(ProjectError, match=r"^Gross adds is stored by day, so it can't be shown by hour"):
        hourly.plan(["visits", "gross_adds"], ["metric_time__hour"], **whole)


# ---- minutes and seconds on the sub-day fixture (12.2.11, V-EC9) ----------------------------


@pytest.fixture(scope="module")
def subday(subday_project):
    from metric_layer.workspace import Workspace

    workspace = Workspace.for_project(subday_project)
    yield workspace.engine()
    workspace.close()


def raw_events(raw, project, start: datetime, end: datetime) -> float:
    [(value,)] = raw(project.warehouse, "select count(*) from main.fct_events "
                     "where event_at >= cast(? as timestamptz) and event_at < cast(? as timestamptz)",
                     [start.isoformat(), end.isoformat()])
    return float(value or 0)


def test_a_second_bound_keeps_fractions_of_that_second(subday, subday_project, raw):
    """V-EC9: an end at 10:20:30 at second grain keeps the event at 10:20:30.4."""
    now = datetime(2026, 12, 18, 10, 20, 30, tzinfo=LA)
    found = ranges.resolve("between_2026-12-18T10:20:30_2026-12-18T10:20:30", now.date(), now=now)
    bounds = dict(start=found.start, end=found.end, start_at=found.start_at, end_at=found.end_at)
    stat = subday.query(["events"], **bounds)["events"].iloc[0]
    end = datetime(2026, 12, 18, 10, 20, 31, tzinfo=LA)
    assert stat == raw_events(raw, subday_project, found.start_at, end) and stat >= 5  # the five at .4 among them


def test_events_by_minute_and_second_equal_raw_sql(subday, subday_project, raw):
    now = datetime(2026, 12, 18, 10, 20, 30, tzinfo=LA)
    for phrase, grain, rows in (("last_30_minutes", "minute", 30), ("last_90_seconds", "second", 90)):
        found = ranges.resolve(phrase, now.date(), now=now)
        bounds = dict(start=found.start, end=found.end, start_at=found.start_at, end_at=found.end_at)
        frame = subday.query(["events"], [f"metric_time__{grain}"], **bounds)
        stat = subday.query(["events"], **bounds)["events"].iloc[0]
        truth = raw_events(raw, subday_project, found.start_at, datetime(2026, 12, 18, 10, 20, 31, tzinfo=LA))
        assert frame["events"].sum() == stat == truth, phrase
        assert len(frame) <= rows
    with pytest.raises(ProjectError, match=r"is stored by hour, so it can't be shown by minute"):
        subday.query(["hourly_visits"], ["metric_time__minute"])  # 12.2.11 rule 4


# ---- instants and clock times, in a zone with daylight saving and a half-hour one (V27) ----

CLOCK_SQL = """\
-- 12 days of hours from 24 Oct 2026 00:00 UTC (London falls back on 25 Oct, Los
-- Angeles on 1 Nov): as instants, or as the zone's clock time ({kind}).
select i + 1 as visit_id, {value} as visit_at, (1 + i % 7)::integer as visits
from range(0, 288) t(i)
"""
CLOCK_YML = """\
version: 2
models:
{models}
  - name: metricflow_time_spine_hour
    time_spine:
      standard_granularity_column: ts_hour
    columns:
      - name: ts_hour
        granularity: hour
"""
CLOCK_MODEL = """\
  - name: {table}
    semantic_model: {{enabled: true, name: {name}}}
    agg_time_dimension: visit_at
    columns:
      - name: visit_id
        entity: {{type: primary, name: {name}_row}}
      - name: visit_at
        granularity: hour
        dimension: {{type: time}}
    metrics:
      - name: {name}
        label: {label}
        type: simple
        agg: sum
        expr: visits
        config: {{meta: {{format: count}}}}
"""
SPINE_HOUR = """\
select cast(gs as timestamp) as ts_hour
from generate_series(timestamp '2026-01-01 00:00:00', timestamp '2027-12-31 23:00:00', interval 1 hour) as t(gs)
"""
EPOCH = 1792800000  # 2026-10-24 00:00 UTC


@pytest.fixture(scope="module", params=["America/Los_Angeles", "Asia/Kolkata", "Europe/London"])
def clocks(request, tmp_path_factory):
    """A project in the zone with `visits` stored as instants (timestamptz) and
    `clock_visits` as the zone's clock time (timestamp), by hour, and an hourly spine."""
    from metric_layer.build import build
    from metric_layer.project import load_project
    from metric_layer.scaffold import create_project
    from metric_layer.workspace import Workspace

    zone = request.param
    root = create_project(tmp_path_factory.mktemp("clocks") / "clocks", zone=zone)
    models = root / "pipeline" / "models"
    instants = f"to_timestamp({EPOCH} + 3600 * i)"
    files = {
        "fct_site_visits.sql": CLOCK_SQL.format(kind="timestamptz", value=instants),
        "fct_clock_visits.sql": CLOCK_SQL.format(kind="timestamp", value=f"timezone('{zone}', {instants})"),
        "metricflow_time_spine_hour.sql": SPINE_HOUR,
        "visits.yml": CLOCK_YML.format(models="".join([
            CLOCK_MODEL.format(table="fct_site_visits", name="visits", label="Site visits"),
            CLOCK_MODEL.format(table="fct_clock_visits", name="clock_visits", label="Clock visits")])),
    }
    for name, text in files.items():
        (models / name).write_text(text, encoding="utf-8")
    (root / "dashboards" / "today.yml").unlink()  # the template's Today splits visits by brand
    project = load_project(root)
    build(project, say=lambda line: None)
    workspace = Workspace.for_project(project)
    yield SimpleNamespace(zone=ZoneInfo(zone), project=project, engine=workspace.engine())
    workspace.close()


def _by_hour(clocks, metric: str, day: date):
    late = datetime.combine(day, datetime.max.time().replace(microsecond=0), tzinfo=clocks.zone)
    found = ranges.resolve("today", day, now=late)
    return clocks.engine.query([metric], ["metric_time__hour"], start=found.start, end=found.end,
                               **ranges.instants(found))


def test_instants_by_hour_follow_the_zone_and_equal_raw_sql(clocks, raw):
    """V27: Los Angeles' fall-back day has 25 hours; Kolkata's hours start at :30 UTC.
    Every row is an hour of the zone's clock, and the day's total equals raw SQL."""
    day = date(2026, 11, 1)
    frame = _by_hour(clocks, "visits", day)
    keys = [ranges.period_key(v, "hour", clocks.zone) for v in frame["metric_time__hour"]]
    assert len(frame) == (25 if clocks.zone.key == "America/Los_Angeles" else 24)
    assert all(k.endswith(":00:00" + k[19:]) and k[14:16] == "00" for k in keys)  # whole hours of the zone
    first = datetime.combine(day, time(0), tzinfo=clocks.zone)
    after = datetime.combine(day + timedelta(days=1), time(0), tzinfo=clocks.zone)
    [(total,)] = raw(clocks.project.warehouse, "select sum(visits) from main.fct_site_visits where visit_at >= "
                     "cast(? as timestamptz) and visit_at < cast(? as timestamptz)", [first.isoformat(), after.isoformat()])
    assert frame["visits"].sum() == total
    assert not frame.attrs["notes"]


def test_clock_times_by_hour_merge_the_repeated_hour_and_say_so(clocks, raw):
    """A plain timestamp can't tell Los Angeles' two 01:00s apart: one row, with a note.
    Kolkata has no such night: 24 hours on the clock, no note."""
    day = date(2026, 11, 1)
    frame = _by_hour(clocks, "clock_visits", day)
    hours = [pd.Timestamp(v) for v in frame["metric_time__hour"]]
    assert all((h.minute, h.second) == (0, 0) for h in hours) and len(set(hours)) == len(hours) == 24
    [(total,)] = raw(clocks.project.warehouse, "select sum(visits) from main.fct_clock_visits "
                     "where visit_at >= ? and visit_at < ?", [f"{day} 00:00:00", f"{day + timedelta(days=1)} 00:00:00"])
    assert frame["clock_visits"].sum() == total
    if clocks.zone.key == "America/Los_Angeles":
        assert frame.attrs["notes"] == ["Clock visits is stored as clock time, without a time zone, so the two "
                                        "01:00 hours of 1 Nov show as one."]
    else:
        assert not frame.attrs["notes"]


# ---- running totals finer than the project's time spines (12.2.11 rule 11, V-EC6) ----------

TICKS_SQL = """\
-- A tick every 20 seconds on 18 Dec 2026, Los Angeles.
select i + 1 as tick_id, to_timestamp(1797616800 + 20 * i) as tick_at, 1 as ticks
from range(0, 4320) t(i)
"""
TICKS_YML = """\
version: 2
models:
  - name: fct_ticks
    semantic_model: {enabled: true, name: ticks}
    agg_time_dimension: tick_at
    columns:
      - name: tick_id
        entity: {type: primary, name: tick}
      - name: tick_at
        granularity: second
        dimension: {type: time}
    metrics:
      - name: ticks
        label: Ticks
        type: simple
        agg: sum
        expr: ticks
      - name: ticks_to_date
        label: Ticks to date
        type: cumulative
        input_metric: ticks
"""


def test_a_running_total_finer_than_the_time_spines_is_refused_with_the_spine_it_needs(tmp_path):
    """V-EC6: MetricFlow runs a running total only with a time spine as fine as its metric
    is stored by, at any grain ("This query requires a time spine with granularity SECOND
    or smaller…"); ml's check step says which spine in its own words. The template's
    finest is by hour."""
    from metric_layer.build import build
    from metric_layer.project import load_project
    from metric_layer.scaffold import create_project

    root = create_project(tmp_path / "running", zone="America/Los_Angeles")
    (root / "pipeline" / "models" / "fct_ticks.sql").write_text(TICKS_SQL, encoding="utf-8")
    (root / "pipeline" / "models" / "ticks.yml").write_text(TICKS_YML, encoding="utf-8")
    sentence = ("Ticks to date is a running total stored by second, so it needs a time spine by second. "
                "This project's finest time spine is by hour; docs/calendars.md shows how to add one.")
    with pytest.raises(ProjectError, match=re.escape(sentence)):
        build(load_project(root), say=lambda line: None)


HOURLY_NOTE = ("visits is stored by hour, but the project has no hourly time spine. Charts work; cumulative metrics "
               "by hour need one (docs/calendars.md).")


def test_hours_without_an_hourly_spine_build_with_a_warning(tmp_path, project):
    """D11.4: hour queries work with a daily time spine, so the check step only warns,
    on the line after its own, in the contract's words. The template brings its
    hourly spine, so it gets no warning."""
    from metric_layer.build import build
    from metric_layer.calendar import spine_notes
    from metric_layer.project import load_project
    from metric_layer.scaffold import create_project
    from metric_layer.workspace import Workspace

    workspace = Workspace.for_project(project)
    try:
        assert spine_notes(workspace.engine()) == []
    finally:
        workspace.close()
    root = create_project(tmp_path / "daily", zone="America/Los_Angeles")
    models = root / "pipeline" / "models"
    (models / "metricflow_time_spine_hour.sql").unlink()
    text = (models / "visits.yml").read_text(encoding="utf-8")
    (models / "visits.yml").write_text(text[:text.index("  - name: metricflow_time_spine_hour")], encoding="utf-8")
    lines: list[str] = []
    build(load_project(root), say=lines.append)
    check = next(at for at, line in enumerate(lines) if line.startswith("  ✓ 3/") and "check" in line)
    assert lines[check + 1] == f"    ! {HOURLY_NOTE}"
    assert sum("time spine" in line for line in lines) == 1


def test_the_spine_warning_names_each_grain_finer_than_the_finest_spine():
    from metric_layer.calendar import spine_notes

    def engine(finest, **grains):
        return SimpleNamespace(finest_spine=finest, metrics={n: SimpleNamespace(base_grain=g) for n, g in grains.items()})

    assert spine_notes(engine("day", visits="hour", adds="day")) == [HOURLY_NOTE]
    assert spine_notes(engine("hour", visits="hour", ticks="second")) == [
        ("ticks is stored by second, but the project has no time spine by second. Charts work; cumulative metrics by "
         "second need one (docs/calendars.md).")]
    assert spine_notes(engine("day", d="minute", c="minute", b="minute", a="minute", e="hour", f="hour"))[1] == (
        "a, b, c and 1 more are stored by minute, but the project has no time spine by minute. Charts work; "
        "cumulative metrics by minute need one (docs/calendars.md).")
    assert spine_notes(engine("day", e="hour", f="hour"))[0].startswith("e and f are stored by hour, but")
    assert spine_notes(engine("second", ticks="second")) == spine_notes(engine(None, visits="hour")) == []


def test_a_pinned_grain_against_a_longer_default_range():
    """12.2.11 rule 3: the sentence a file's line gets when it pins hours, minutes or
    seconds with a default range longer than the grain allows."""
    assert ranges.pinned_grain_problem("last_7_days", "minute") == \
        "grain: minute needs a range of 16 hours or less; dates: last_7_days is longer."
    assert ranges.pinned_grain_problem("last_90_days", "hour") == \
        "grain: hour needs a range of 31 days or less; dates: last_90_days is longer."
    assert ranges.pinned_grain_problem("last_30_minutes", "second") == \
        "grain: second needs a range of 16 minutes or less; dates: last_30_minutes is longer."
    for phrase, grain in (("today", "hour"), ("this_month", "hour"), ("last_30_minutes", "minute"),
                          ("last_90_seconds", "second"), ("last_7_days", "day"), ("this_fiscal_quarter", "hour")):
        assert ranges.pinned_grain_problem(phrase, grain) is None, (phrase, grain)


def test_ml_query_by_hour_names_hours_and_its_csv_keeps_their_instants(hourly_project, monkeypatch, capsys):
    """D11.8: the table names hours ("18 Dec 00:00", "14:00"); CSV keeps each hour's
    first instant with the zone's offset."""
    from metric_layer.cli import main

    monkeypatch.chdir(hourly_project.root)
    monkeypatch.setenv("ML_NOW", "2026-12-18T14:30")
    asked = ["query", "visits", "--grain", "hour", "--dates", "last_24_hours"]
    assert main(asked) == 0
    table = capsys.readouterr().out
    assert "18 Dec 00:00" in table and "  14:00 " in table and "-08:00" not in table
    assert main([*asked, "--format", "csv"]) == 0
    rows = capsys.readouterr().out.splitlines()
    assert len(rows) == 25 and rows[0] == "metric_time__hour,visits"
    assert rows[1].startswith("2026-12-17T15:00:00-08:00,") and rows[-1].startswith("2026-12-18T14:00:00-08:00,")


SECONDS_BOARD = """\
version: 2
title: Events
dates: {default: last_15_minutes, presets: [last_15_minutes]}
grain: {default: second, options: [second, minute, hour]}
blocks:
  - line: events
"""


def test_a_line_by_second_over_minutes_takes_its_partial_flags_from_the_range(subday_project, raw, monkeypatch):
    """A range of minutes shown by second: the partial flags come from the range's own
    instants, not its days (the page said "Second needs a range of 16 minutes or less."
    for last_15_minutes, because 00:00 to now is longer)."""
    from metric_layer import dashboard_api
    from metric_layer.dashboards import parse_dashboard
    from metric_layer.workspace import Workspace

    monkeypatch.setenv("ML_NOW", "2026-12-18T10:20:30")
    monkeypatch.delenv("ML_TODAY", raising=False)
    workspace = Workspace.for_project(subday_project)
    try:
        board = parse_dashboard(SECONDS_BOARD, "events", "dashboards/events.yml")
        found = dashboard_api.run_block(workspace, board, board.blocks[0], {})
    finally:
        workspace.close()
    assert found["grain"] == "second" and found["rows"], found.get("notes")
    keys = [row["period"] for row in found["rows"]]
    assert keys[0] >= "2026-12-18T10:06:00-08:00" and keys[-1] == "2026-12-18T10:20:30-08:00"
    assert found["partial"] == {"2026-12-18T10:20:30-08:00": {"toDate": True}}
    start, end = "2026-12-18T10:06:00-08:00", "2026-12-18T10:20:31-08:00"
    [(total,)] = raw(subday_project.warehouse, "select count(*) from main.fct_events where event_at >= "
                     "cast(? as timestamptz) and event_at < cast(? as timestamptz)", [start, end])
    assert sum(row["events"] for row in found["rows"]) == total  # agreement with the range's own instants


# ---- daylight saving on UTC's clock (the review's findings 1, 2, 12 and 15) ----------------


def test_fall_back_hours_are_whole_and_only_the_current_one_runs_to_date():
    late = datetime(2026, 11, 1, 14, 30, tzinfo=LA)
    found = ranges.buckets(ranges.resolve("today", late.date(), now=late), "hour", late.date(), now=late)
    assert len(found) == 16 and all(b.minutes == 60 for b in found[:-1])  # two 01:00s
    assert {b.key: b.payload() for b in found if b.partial or b.to_date} == {
        "2026-11-01T14:00:00-08:00": {"minutes": 30, "of": 60, "toDate": True}}
    early = datetime(2026, 11, 1, 1, 30, tzinfo=LA)  # the first 01:30, in daylight time
    found = ranges.buckets(ranges.resolve("today", early.date(), now=early), "hour", early.date(), now=early)
    assert [(b.key, b.payload()) for b in found] == [
        ("2026-11-01T00:00:00-07:00", {"minutes": 60, "of": 60, "toDate": False}),
        ("2026-11-01T01:00:00-07:00", {"minutes": 30, "of": 60, "toDate": True})]
    spring = datetime(2026, 3, 8, 14, 30, tzinfo=LA)
    found = ranges.buckets(ranges.resolve("today", spring.date(), now=spring), "hour", spring.date(), now=spring)
    assert [b.key[11:13] for b in found] == ["00", "01", *(f"{h:02d}" for h in range(3, 15))]
    assert all(b.minutes == 60 for b in found[:-1])


def test_a_second_before_and_after_a_clock_change_is_a_second():
    spring = datetime(2026, 3, 8, 3, 30, tzinfo=LA)
    found = at("previous_2_hours", spring)
    assert (found.start_at.isoformat(), found.end_at.isoformat()) == ("2026-03-08T00:00:00-08:00",
                                                                      "2026-03-08T01:59:59-08:00")
    early = datetime(2026, 11, 1, 0, 30, tzinfo=LA)
    found = at("next_2_hours", early)  # the two 01:00 hours
    assert (found.start_at.isoformat(), found.end_at.isoformat()) == ("2026-11-01T01:00:00-07:00",
                                                                      "2026-11-01T01:59:59-08:00")
    found = at("between_2026-11-01T01:00_2026-11-01T01:59", NOW)  # the first 01:00, as written
    assert (found.start_at.isoformat(), found.end_at.isoformat()) == ("2026-11-01T01:00:00-07:00",
                                                                      "2026-11-01T01:59:59-07:00")
    found = at("on_2026-03-08T01:59", NOW)
    assert found.end_at - found.start_at == timedelta(seconds=59)
    santiago = ZoneInfo("America/Santiago")  # clocks move from 00:00 to 01:00 on 6 Sep 2026
    found = at("between_2026-09-01_2026-09-05", datetime(2026, 9, 10, 12, tzinfo=santiago))
    assert found.end_at.isoformat() == "2026-09-05T23:59:59-04:00" and ranges.instants(found) == {}


def test_the_grain_limits_count_the_clocks_days():
    london = datetime(2026, 11, 18, 12, tzinfo=LONDON)  # October 2026: 31 days and the fall-back hour
    october = at("previous_month", london)
    assert ranges.grain_allowed(october, "hour") and len(ranges.buckets(october, "hour", london.date(),
                                                                         now=london)) == 31 * 24 + 1
    late = datetime(2026, 11, 20, 23, 30, tzinfo=LA)
    assert ranges.grain_allowed(at("last_31_days", late), "hour")
    assert ranges.pinned_grain_problem("last_31_days", "hour") is None
    assert not ranges.grain_allowed(at("last_32_days", late), "hour")


def test_the_repeated_hour_comes_in_order_east_of_utc(clocks):
    """The review's finding 6: London's second 01:00 is "+00:00", which sorts before
    "+01:00" as text; the page's rows come in the instants' order."""
    from metric_layer import dashboard_api
    from metric_layer.dashboards import parse_dashboard
    from metric_layer.workspace import Workspace

    if clocks.zone.key != "Europe/London":
        pytest.skip("London's clocks go back on 25 Oct")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("ML_NOW", "2026-10-26T12:00")
        workspace = Workspace.for_project(clocks.project)
        try:
            board = parse_dashboard("version: 2\ndates: today\ngrain: {default: hour, options: [hour, day]}\nblocks:\n"
                                    "  - line: visits\n", "hours", "dashboards/hours.yml")
            found = dashboard_api.run_block(workspace, board, board.blocks[0], {"dates": "yesterday"})
        finally:
            workspace.close()
    keys = [row["period"] for row in found["rows"]]
    assert len(keys) == 25 and keys[1:4] == ["2026-10-25T01:00:00+01:00", "2026-10-25T01:00:00+00:00",
                                             "2026-10-25T02:00:00+00:00"]
    assert found["labels"]["2026-10-25T01:00:00+00:00"] == "01:00 (2nd)"


RUNNING_METRIC = """      - name: visits_to_date
        label: Visits to date
        type: cumulative
        input_metric: visits

"""


@pytest.fixture(scope="module")
def running_hours(tmp_path_factory):
    """The template built on 15 Nov 2026 (its 28 days of visits hold the 1 Nov fall-back
    night) with a running total of visits."""
    from metric_layer.build import build
    from metric_layer.project import load_project
    from metric_layer.scaffold import create_project
    from metric_layer.workspace import Workspace

    root = create_project(tmp_path_factory.mktemp("running") / "running", zone="America/Los_Angeles")
    visits = root / "pipeline" / "models" / "visits.yml"
    text = visits.read_text(encoding="utf-8")
    anchor = "  - name: metricflow_time_spine_hour"
    assert anchor in text
    visits.write_text(text.replace(anchor, RUNNING_METRIC + anchor), encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("ML_TODAY", "2026-11-15")
        patch.delenv("ML_NOW", raising=False)
        project = load_project(root)
        build(project, say=lambda line: None)
    workspace = Workspace.for_project(project)
    yield SimpleNamespace(project=project, workspace=workspace, engine=workspace.engine())
    workspace.close()


def test_a_running_total_by_hour_is_one_number_at_the_last_hour(running_hours):
    """The review's finding 3: one number for a range that runs to now is the running
    total at its last hour, not any hour of the day."""
    now = datetime(2026, 11, 15, 14, 30, tzinfo=LA)
    found = ranges.resolve("today", now.date(), now=now)
    bounds = dict(start=found.start, end=found.end, **ranges.instants(found))
    hours = running_hours.engine.query(["visits_to_date"], ["metric_time__hour"], **bounds)
    hours = hours.sort_values("metric_time__hour")
    one = running_hours.engine.query(["visits_to_date"], [], **bounds)
    assert len(one) == 1 and one["visits_to_date"].iloc[0] == hours["visits_to_date"].iloc[-1]
    assert any("at 14:00" in note for note in one.attrs["notes"])


def test_running_totals_by_hour_keep_both_fall_back_hours(running_hours):
    """The review's finding 10: the template's hourly spine holds instants, so a running
    total by hour has 25 hours on 1 Nov, and no clock-time note."""
    late = datetime(2026, 11, 1, 23, 59, 59, tzinfo=LA)
    found = ranges.resolve("today", late.date(), now=late)
    frame = running_hours.engine.query(["visits_to_date"], ["metric_time__hour"], start=found.start,
                                       end=found.end, **ranges.instants(found)).sort_values("metric_time__hour")
    keys = [ranges.period_key(v, "hour", LA) for v in frame["metric_time__hour"]]
    assert len(keys) == 25 and {"2026-11-01T01:00:00-07:00", "2026-11-01T01:00:00-08:00"} <= set(keys)
    assert frame["visits_to_date"].is_monotonic_increasing
    assert not any("clock time" in note for note in frame.attrs["notes"])


def test_a_daily_metric_over_hours_shows_whole_days_says_so_and_compares_whole_days(project, monkeypatch):
    """The review's finding 5 (D11.5): gross adds over last_24_hours is 17 and 18 Dec in
    full, with the note, compared with 15 and 16 Dec, not with days that overlap."""
    from metric_layer import dashboard_api
    from metric_layer.dashboards import parse_dashboard
    from metric_layer.workspace import Workspace

    monkeypatch.setenv("ML_NOW", "2026-12-18T14:30")
    workspace = Workspace.for_project(project)
    try:
        board = parse_dashboard("version: 2\ndates: last_24_hours\ncompare: previous_period\nblocks:\n"
                                "  - stat: gross_adds\n", "hours", "dashboards/hours.yml")
        found = dashboard_api.run_block(workspace, board, board.blocks[0], {})
    finally:
        workspace.close()
    assert "Gross adds is daily, so it shows whole days: 17 – 18 Dec." in found["notes"]
    assert found["compare"]["range"] == {"start": "2026-12-15", "end": "2026-12-16"}


def test_hour_metrics_by_minute_and_fiscal_grains_without_a_calendar_say_why(project, monkeypatch):
    """The review's findings 13 and 17: the page's note for a metric stored by hour asked
    by minute, and fiscal grains refused where the calendar has none."""
    from metric_layer import dashboard_api
    from metric_layer.dashboards import parse_dashboard
    from metric_layer.workspace import Workspace

    monkeypatch.setenv("ML_NOW", "2026-12-18T14:30")
    workspace = Workspace.for_project(project)
    try:
        board = parse_dashboard("version: 2\ndates: last_30_minutes\ngrain: {default: minute, options: [minute, "
                                "hour]}\nblocks:\n  - line: visits\n", "minutes", "dashboards/minutes.yml")
        found = dashboard_api.run_block(workspace, board, board.blocks[0], {})
        assert "Site visits is stored by hour, so it is shown by hour." in found["notes"]
        with pytest.raises(ProjectError, match=r"^Fiscal quarter needs a fiscal calendar\. Add calendar: "
                                               r"fiscal_year_starts: <month> to ml\.yml\.$"):
            workspace.engine().query(["gross_adds"], ["metric_time__fiscal_quarter"])
    finally:
        workspace.close()


def test_ranges_of_hours_minutes_and_seconds_carry_their_times_for_the_date_button():
    """12.2.11's labels, as the page's date button shows them (page seams): the range's
    times, with seconds when needed; days to years carry none."""
    seconds = datetime(2026, 12, 18, 10, 20, 30, tzinfo=LA)
    assert ranges.extras(at("last_30_minutes", seconds)) == {"times": "09:51 – 10:20"}
    assert ranges.extras(at("last_90_seconds", seconds)) == {"times": "10:19:01 – 10:20:30"}
    assert ranges.extras(at("last_24_hours", seconds)) == {"times": "17 Dec 11:00 – 18 Dec 10:20"}
    assert ranges.extras(at("today", seconds)) == {}


def test_a_file_pinning_hours_minutes_or_seconds_for_a_longer_range_is_refused_on_its_line():
    """12.2.11 rule 3 in files: the page's default grain against its default dates, and a
    block's pinned grain against its own range (or the page's)."""
    from metric_layer.dashboards import DashboardError, parse_dashboard

    def refused(text: str) -> tuple[int, str]:
        with pytest.raises(DashboardError) as raised:
            parse_dashboard(text, "x", "dashboards/x.yml")
        return raised.value.line, raised.value.message

    assert refused("version: 2\ndates: last_7_days\ngrain: {default: minute, options: [minute, hour]}\n"
                   "blocks:\n  - line: visits\n") == (
        3, "grain: minute needs a range of 16 hours or less; dates: last_7_days is longer.")
    assert refused("version: 2\nblocks:\n  - line: visits\n    grain: second\n    dates: last_30_minutes\n") == (
        3, "grain: second needs a range of 16 minutes or less; dates: last_30_minutes is longer.")
    assert refused("version: 2\ndates: last_90_days\nblocks:\n  - line: visits\n    grain: hour\n") == (
        4, "grain: hour needs a range of 31 days or less; dates: last_90_days is longer.")  # the block's line
    fits = parse_dashboard("version: 2\ndates: today\ngrain: {default: hour, options: [hour, day]}\nblocks:\n"
                           "  - line: visits\n  - line: visits\n    grain: second\n    dates: last_15_minutes\n",
                           "x", "dashboards/x.yml")
    assert [b.grain for b in fits.blocks] == [None, "second"] and fits.blocks[0].extra is None
