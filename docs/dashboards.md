# Dashboards

A dashboard is a YAML file in `dashboards/`: a title, the filters and date range at the top
of the page, and a list of blocks, each naming metrics from `pipeline/models/`. Save the file
and the page updates while `ml dev` runs. `ml build` checks every dashboard against the
metrics, and every error names the file, the line and a fix:

```
dashboards/overview.yml, line 14
No metric named revenu. Did you mean revenue?
```

**Dashboards** in the sidebar has a card for each of them. With many, keep them in folders inside
`dashboards/` (`dashboards/marketing/reach.yml`): the page has a row for each folder, by its
name made readable (`paid_media` shows as Paid Media), and past a dozen dashboards a search bar that looks in
the folders too. A dashboard's address is its file's name, so it stays
the same when the file moves to another folder, and two files can't have the same name.

## Versions

Start the file with `version: 2`. Files that say `version: 1` (the first format: a title,
filters as a list of names, one of `last_30_days`, `last_90_days`, `next_14_days` or `all`,
and stat, line, table, bar and footnote blocks) keep working and show the same thing. A
version 1 file that uses anything below that is new says so, with its line:

```
dashboards/sales.yml, line 9
compare needs version: 2. Change the first line to version: 2 (needs ml 0.2 or later).
```

The name at the top of the page is the project's `title:` in `ml.yml`, like `title: My Store`. Without
one it is the project's `name` made readable: `my-store` shows as `My Store`.

## A whole example

```yaml
version: 2
title: Company Overview
description: How sales are going, what they cost, and which channels bring them.

filters:
  - channel__medium                 # a dimension: people pick values, All to start
  - dimension: channel__name
    label: Channel
    default: [Search, Social]

dates:
  default: last_90_days_and_next_30_days   # and how far ahead forecasts show
  presets: [last_7_days, last_30_days, last_90_days, last_12_months, year_to_date, all]
grain:
  default: day
  options: [day, week, month, quarter, year]
compare: previous_period

blocks:
  - stat: sales
    sparkline: day
  - line: [sales, predicted_sales]
    title: Sales
  - table:
      - {sparkline: sales, grain: day}   # named by its grain: Daily Sales
      - sales
      - revenue
      - visits
      - cpa
    by: channel__name
    sort: -sales
  - bar: revenue
    by: customer__plan
  - footnote: Small arrows compare each number with the period before.
```

## Date ranges

One grammar everywhere: the file, the page's address, `ml query --dates` and the AI tools.
Weeks start on Monday. A range that runs to the current period ends today.

| Phrase | Today = Friday 18 Dec 2026 |
|---|---|
| `last_30_days` | 19 Nov – 18 Dec: the 30 most recent days, today included |
| `last_10_weeks` | 12 Oct – 18 Dec: this week to date and the 9 before |
| `previous_10_weeks` | 5 Oct – 13 Dec: 10 whole weeks before this one |
| `next_14_days` | 19 Dec – 1 Jan |
| `next_3_months_incl` | 1 Dec – 28 Feb: three months starting with this one |
| `last_12_months_and_next_2_months` | 1 Jan 2026 – 28 Feb 2027: both ways from today |
| `this_month`, `previous_month`, `next_week` | 1 – 18 Dec, 1 – 30 Nov, 21 – 27 Dec |
| `today`, `yesterday`, `tomorrow` | |
| `on_2026-07-01`, `before_2026-07-01`, `after_2026-07-01` | one day; open ends |
| `between_2026-01-01_2026-03-31` | both days included |
| `all` | no limits |

Units are days, weeks, months, quarters and years; counts are 1 to 999; dates are 1900-01-01
to 2199-12-31. Looser spellings are fine: `Last 10 weeks`, `last_30_days_incl`, `mtd`, `ytd`,
`following_14_days`, `between 2026-01-01 and 2026-03-31`. A phrase that doesn't parse
suggests one that does. `as_of` (on the page) and `ml query --as-of` resolve ranges as if
another day were today.

**Both ways.** A range that runs to today (`last_…`, `this_…`, `all`) can also look ahead:
`last_90_days_and_next_30_days`. On the page it is the **Look ahead** part of the dates. Only
forecasts use the days after today. Everything else reads the part up to today, so a predicted
number never counts in a total or a comparison.

## The grain and comparisons

`grain` is the page's switch: `day`, `week`, `month`, `quarter`, `year`, limited by
`options`. It changes every chart over time and every sparkline on the page. A grain is
disabled when the range is shorter than one period of it. A metric
stored by week is shown by week, with a note. Every number is exact to the
day: a week or a month that the dates cut is never widened, so stats and tables always agree.

**A chart draws whole periods, plus the one we are in so far.** The one we are in has an open
marker (a lighter column), joined by a lighter line, and the axis says it: `Dec so far`. A
period the dates cut short isn't drawn, since the last 5 days of September beside a whole
October read as a fall. The footer says so (`Sep 2026 (only 5 of 30 days) left out`), and the
download keeps it. This is the same for every metric and every kind of chart.

**A block's own grain is where it starts.** `grain: week` on a chart, or `sparkline: week`, is
what the page opens with. When somebody picks another grain, the block shows that one, and goes
back to its own when they pick the page's default again. Two exceptions: a block that also pins
its `dates:` keeps its own grain, and a metric stored by week is never shown by day.

- A sparkline then covers the page's dates by the grain picked: the last 4 years by quarter are
  its quarters. It shows at least 12 periods (28 days, so a week's shape shows) and at most 90. With `periods` in the file it keeps
  that number.
- Words in the file follow too. `Weekly revenue` reads `Quarterly revenue`, and `Orders by week`
  reads `Orders by quarter`, in a title, a subtitle and a sparkline column's label. A metric
  that is itself called `Weekly active users` keeps its name.

`compare` is `none`, `previous_period` or `previous_year`. Whole periods compare with whole
periods (`previous_month` with the month before); a range that runs to today compares the
same days of the earlier period (`this_month` on 18 Dec with 1 – 18 Nov). `previous_year`
moves months, quarters and years back 12 months and days and weeks back 52 weeks, so
weekdays line up. Stats show the change.

## Filters

| Setting | Values | Default |
|---|---|---|
| `dimension` | a dimension, or an entity that names a thing (`brand`: its keys) | required |
| `label` | text | the dimension's label |
| `select` | `many` or `one` | `many` |
| `default` | a value, or a list | All (`many`); required for `one` |
| `blank` | `true`: rows with no value too | `false` |

Defaults must be values the warehouse holds (`ml build` checks). A filter that doesn't apply
to a metric is skipped for it, with a note when it holds a pick. A block may limit the
page's filters with `filters: [brand__name]`, or ignore them with `filters: []`. Entities
that identify single rows (`fact`) and dates can't be filters; `dates:` covers time.

## Blocks

| Type | Value | Options |
|---|---|---|
| `stat` | one metric | `sparkline` (`true`, a grain, or `{grain, periods}`; it leaves out the period still under way), `compare` (`page`, `none`, `previous_period`, `previous_year`), `note`, `label` |
| `line` | a metric or a list | `by`, `y_zero`, `forecast_style` (`dashed`, `area`), `limit` |
| `area`, `column` | a metric or a list | `by`, `stack` (`true`, `false`, `percent`), `limit` |
| `table` | columns: metric names, `{metric, label}`, `{sparkline, label, grain, periods}` (without a label: `Weekly Revenue`, by its grain) | `by` (one or a list), `totals`, `sort`, `limit` |
| `bar` | one metric | `by` (required), `sort` (`desc`, `asc`, `label`), `limit`, `sublabel` |
| `footnote` | text | `forecast_note` |

A table's `by` can include a date with its grain, `metric_time__day` or `metric_time__hour`, and an
entity that names single rows. That makes a list of single things, such as every payment:

```yaml
  - table: revenue
    by: [metric_time__hour, transaction, customer__name, customer__plan]
    sort: -metric_time__hour
    limit: 200
```

A date column keeps its own grain. Tables of more than 25 rows scroll inside their card.

Every block takes `title`, `subtitle`, `dates` (pinned), `grain` (where it starts, see above),
`time` (another time dimension) and `filters`. Without a title a block is titled from its metrics. `by` on a
chart splits one metric, one series per value, the largest `limit` (10) values.

Charts also take `legend`, `grid`, `axes`, `labels`, `decimals`, `ticks`, `opacity` and
`colors`; `line`, `area` and `column` take `x` (a dimension instead of time, with `sort`),
`right` (up to two metrics on a right-hand axis), `right_type`, `right_by` and
`right_stack`. Colours are tokens (`series-1` to `series-8`, `accent`, `ok`, `bad`,
`muted`), `#RRGGBB`, or `{light: …, dark: …}`, and must reach 3:1 on the card in each theme.

**A chart's legend picks what it shows.** With everything on, a click shows that series alone. From
there each click adds one or takes one away, so you can compare any set; Reset shows them all. The
tooltip and Download PNG follow, and the picks last through other dates, another grain and full screen.

## Predicted metrics

A prediction is an entry in `predictions/predictions.yml`, which says what to predict, by which
grain and how far ahead (`horizon`). The metric's page names the file and opens it.

A predicted metric shows when the dates look ahead (`last_90_days_and_next_30_days`), and only as
far as they do. When they stop at today, a chart leaves it out. A chart, stat, bar or column with
nothing but a forecast then says how to see it. A block can also pin its own days ahead:
`dates: next_14_days`.

A `version: 1` file has no words for looking ahead, so it opens with its whole forecast.

- **In a line, by day**, it starts with its held-out days, beside what happened.
- **By week, month, quarter or year** each point is a whole period. The first is the one we are in:
  what came in so far plus what is predicted for the rest, so it shows where the period is heading.
  A period that the dates or the forecast don't fill is left out, since a part of one would read as a fall.
- **In a stat, a bar or a table column** it is the days ahead.

The held-out days
come from a fit trained before them, so their error says how good the forecast was; the
days ahead come from a fit trained on all the data. A footnote adds a line per predicted
metric: `Predicted revenue: each day is the average of the same weekday over the last 6 weeks. It
learned from data up to 18 Dec. Tried on 14 days it hadn't seen, it was off by 7.4% a day on
average, and by 5.8% in total.`

## Numbers

Each metric says its format in `config.meta`: `format` (`count`, `number`, `currency`,
`percent`), `decimals` (0 to 6), `currency` (`EUR`, or `{dimension, default}`) and `good`:
`up` or `down`, which way a change is good, so a stat's change is green when it moves the
good way and red when it moves the bad way; `neutral` never colours it.

Without `good`, ml guesses from the metric's name and says so. The name is split at
underscores and a part matches a word when it starts with it (`refunds`, `churned`). Down
words are checked first:

| Down is good | Up is good |
|---|---|
| `cost`, `spend`, `cpa`, `cac`, `churn`, `refund`, `error`, `latency` | `revenue`, `profit`, `margin`, `sales`, `gross_adds`, `conversion`, `user` |

So `revenue_churn` and `cost_per_user` guess down, `net_revenue` and `conversions` guess up,
and `exchange_rate` stays neutral. A predicted metric takes its metric's.

## ml query

```
ml query revenue orders --by channel__name --dates last_30_days
ml query revenue --dates last_10_weeks --grain week
ml query orders revenue --by channel__name --order=-orders --limit 3 --format csv
ml query revenue --filter channel__name=Search --filter channel__name=Social --format json --output revenue.json
```

`--format csv` and `json` put only the data on stdout; `--output` writes it to a UTF-8 file.
`--order` sorts by columns of the result, `-` for descending, blanks last.
