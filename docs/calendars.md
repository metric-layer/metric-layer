# Calendars, hours and fiscal years

ml shows metrics by day, week (from Monday), month, quarter and year. It can also
show them by **hour**, **minute** and **second**, for metrics stored that finely,
and by **fiscal month**, **fiscal quarter** and **fiscal year** when `ml.yml` has a
fiscal calendar.

## Fiscal years

Add a `calendar:` section to `ml.yml`. A fiscal year of months:

```yaml
calendar:
  fiscal_year_starts: february      # a month name or 1-12; default january
  fiscal_year_named_by: end         # end (default): FY2027 runs Feb 2026 – Jan 2027. start: FY2026.
```

A retail year of weeks (4-4-5, 4-5-4 or 5-4-4):

```yaml
calendar:
  fiscal_weeks: 4-4-5
  fiscal_year_ends: last_saturday_of_january     # or nearest_saturday_to_january_31
  fiscal_year_named_by: end
```

| Setting | Values | Default |
|---|---|---|
| `fiscal_year_starts` | `january` … `december`, or 1 to 12 | `january` |
| `fiscal_year_named_by` | `end`, `start` | `end` |
| `fiscal_weeks` | `4-4-5`, `4-5-4`, `5-4-4` | none (a year of months) |
| `fiscal_year_ends` | `last_<weekday>_of_<month>`, `nearest_<weekday>_to_<month>_<day>` | required with `fiscal_weeks` |

- **A year of months** starts on the 1st of its month; its quarters are three months;
  its months are calendar months, so there is no Fiscal month grain.
- **A year of weeks** ends on the day the rule names and has 52 or 53 whole weeks;
  its quarters are 13 weeks, its months follow the pattern, and a 53rd week joins the
  year's last month. Its weeks start the day after the year's last weekday, which may
  not be Monday; only the fiscal grains use them.
- **Names:** `FY27`, quarters `Q1 FY27` to `Q4 FY27`, and the months of a year of weeks
  `P1 FY27` to `P12 FY27`.

With `fiscal_year_starts: february`, on Friday 18 Dec 2026 FY27 runs 1 Feb 2026 –
31 Jan 2027 and Q4 FY27 is 1 Nov 2026 – 31 Jan 2027 (92 days). With 4-4-5 weeks
ending the last Saturday of January, FY27 runs Sun 1 Feb 2026 – Sat 30 Jan 2027 (52
weeks; FY26 had 53), and today is in P11 (29 Nov – 26 Dec).

### The time spine's fiscal columns

dbt allows one daily time spine, so ml doesn't add another: your daily spine carries
three columns and declares them as dbt custom granularities. The template's does:

```sql
-- pipeline/models/calendar/metricflow_time_spine.sql
select date_day, {{ ml_fiscal_columns('date_day') }}
from …
```

```yaml
# pipeline/models/calendar/time_spines.yml
  - name: metricflow_time_spine
    time_spine:
      standard_granularity_column: date_day
      custom_granularities:
        - {name: fiscal_month,   column_name: fiscal_month_start}
        - {name: fiscal_quarter, column_name: fiscal_quarter_start}
        - {name: fiscal_year,    column_name: fiscal_year_start}
    columns:
      - {name: date_day, granularity: day}
      - {name: fiscal_month_start}
      - {name: fiscal_quarter_start}
      - {name: fiscal_year_start}
```

`ml_fiscal_columns` is ml's own macro: when a project uses it, ml writes it to
`pipeline/macros/ml/` (git-ignored) before it runs dbt, in a dbt project you already had
too. It reads the calendar ml passes to dbt and writes each period's first day. Run with
plain `dbt` (no calendar passed), the columns are calendar months, quarters and years,
so the project still builds. A project with `calendar:` whose spine lacks the columns is
refused when a fiscal grain is asked for:
`Fiscal quarter needs fiscal columns in the project's daily time spine. Add {{ ml_fiscal_columns('date_day') }} to its select and the custom_granularities in docs/calendars.md.`

### Fiscal ranges

| Range | On Fri 18 Dec 2026 (FY from 1 Feb) |
|---|---|
| `this_fiscal_quarter` (`fiscal_quarter_to_date`, `fqtd`, `this FQ`) | 1 Nov – 18 Dec |
| `previous_fiscal_quarter` | 1 Aug – 31 Oct |
| `next_fiscal_quarter` | 1 Feb – 30 Apr 2027 |
| `last_4_fiscal_quarters` | 1 Feb – 18 Dec |
| `previous_2_fiscal_years` | 1 Feb 2024 – 31 Jan 2026 |
| `this_fiscal_year` (`fiscal_year_to_date`, `fytd`, `fiscal ytd`) | 1 Feb – 18 Dec |
| `this_fiscal_month` (a year of weeks only) | 29 Nov – 18 Dec |

Without a calendar: `this_fiscal_quarter needs a fiscal calendar. Add calendar: fiscal_year_starts: <month> to ml.yml.`

A fiscal grain is offered only for ranges at least one such period long. A metric
stored by month can be shown by fiscal quarter or year with a year of months; one
stored by week, with a year of weeks whose weeks start on Monday. Otherwise:
`Predicted visits is stored by week, so it can't be shown by fiscal quarter. Use grain: week or month.`

Comparing fiscal ranges: whole periods compare with the whole periods just before;
a fiscal period to date compares the same number of days from the start of the one
before (`this_fiscal_quarter` on day 48 compares with days 1 to 48 of the previous
one); `previous_year` is 12 months back for a year of months and 364 days for a year
of weeks.

## Hours, minutes and seconds

A metric whose time dimension has `granularity: hour` (or `minute`, `second`) in dbt
can be shown by that grain and anything coarser. The grain switch offers **Hour**
for ranges of 31 days or less, **Minute** for 16 hours or less and **Second** for 16
minutes or less, so a chart has at most 960 points. A metric stored by day on an
hour page is shown by day, with a note; `grain: hour` on a daily metric in a file is
refused with its line.

| Range | Now: Fri 18 Dec 2026, 14:30 (seconds: 10:20:30), America/Los_Angeles |
|---|---|
| `last_24_hours` | 17 Dec 15:00 – 18 Dec 14:30 |
| `previous_6_hours` | 08:00 – 13:59 |
| `this_hour` | 14:00 – 14:30 |
| `last_30_minutes` | 09:51 – 10:20:30 |
| `previous_15_minutes` | 10:05 – 10:19:59 |
| `last_90_seconds` | 10:19:01 – 10:20:30 |
| `between_2026-12-18T10:15_2026-12-18T10:20` | 10:15:00 – 10:20:59 |

- Counts: hours 1 to 744, minutes 1 to 1,440, seconds 1 to 3,600. `Last 24 hours`,
  `last-30-minutes` and `last_30_mins` work too.
- Times are `YYYY-MM-DDTHH:MM` (seconds optional), wall clock in the project's zone.
  Both ends of `between_` are included at the precision written.
- Hours, minutes and seconds count from now in the project's zone. `ML_NOW` fixes now,
  and today with it, for tests (`ML_NOW=2026-12-18T14:30`, seconds optional); with only
  `ML_TODAY`, now is noon of that day.
- An `as_of` date means the end of that day.
- A daily metric shown for an hour range shows the days the range covers.

### Daylight saving

Hours are counted on the clock's real time, so a spring-forward day has 23 hours
(no 02:00 in Los Angeles) and a fall-back day 25: the repeated hour shows twice,
`01:00` and `01:00 (2nd)`, keyed with different offsets
(`2026-11-01T01:00:00-07:00` and `-08:00`). A written time that repeats means the
first unless you add the offset (`2026-11-01T01:30-08:00`); one that doesn't exist is
refused: `2027-03-14T02:30 doesn't exist in America/Los_Angeles (clocks move from 02:00 to 03:00).`
Bounds on hours, minutes and seconds are written with the zone's offset, so a
repeated hour is never ambiguous.

Store such times as `timestamptz` (DuckDB) or `TIMESTAMP_TZ` (Snowflake). A plain
`timestamp` column is read as the project's clock time: its hours are the clock's,
but it can't tell the two 01:00s of a fall-back night apart, so they show as one
hour, with the note `Clock visits is stored as clock time, without a time zone, so the
two 01:00 hours of 1 Nov show as one.` In a zone whose offset has half an hour
(Asia/Kolkata), hours start on the zone's clock either way. The few zones whose
offset moves by half an hour with daylight saving (Australia/Lord_Howe) start DuckDB's
hours by the offset the zone has when the project is built.

### Time spines finer than a day

Charts by hour work with a daily spine, and ml build's check step only warns:
`orders is stored by hour, but the project has no hourly time spine. Charts work; cumulative metrics by hour need one (docs/calendars.md).`
A running total or an offset of a metric
stored by the hour (or minute, second) needs a spine at that grain, whatever grain it is
shown by: MetricFlow can't run it otherwise, and ml's check step says so:
`Ticks to date is a running total stored by second, so it needs a time spine by second. This project's finest time spine is by hour; docs/calendars.md shows how to add one.`
dbt declares a spine with its own `time_spine` entry; the template's hourly sample
brings `pipeline/models/calendar/metricflow_time_spine_hour.sql` and its entry in `time_spines.yml`:

```sql
-- pipeline/models/calendar/metricflow_time_spine_hour.sql: one row per hour
select cast(... as timestamp) as ts_hour from ...
```

```yaml
  - name: metricflow_time_spine_hour
    time_spine:
      standard_granularity_column: ts_hour
    columns:
      - name: ts_hour
        granularity: hour
```

A spine by second for years would be very large: keep it to the days such a metric
covers.

## Snowflake

Fiscal grains (dbt custom granularities) and hour, minute and second bounds compile
for Snowflake and were checked offline (V26), but haven't run on an account yet. The
sessions ml opens use the project's zone (`TIMEZONE`); dbt's use the builder's own
default, which docs/snowflake.md says to set to the project's zone.
