# Dashboards

A dashboard is a YAML file in `dashboards/`: a title, the filters and date range at the top
of the page, and a list of blocks, each naming metrics from `pipeline/models/`. Save the file
and the page updates while `ml dev` runs. `ml build` checks every dashboard against the
metrics, and every error names the file, the line and a fix:

```
dashboards/growth.yml, line 14
No metric named gross_add. Did you mean gross_adds?
```

## Versions

Start the file with `version: 2`. Files that say `version: 1` (the first format: a title,
filters as a list of names, one of `last_30_days`, `last_90_days`, `next_14_days` or `all`,
and stat, line, table, bar and footnote blocks) keep working and show the same thing. A
version 1 file that uses anything below that is new says so, with its line:

```
dashboards/spend.yml, line 9
compare needs version: 2. Change the first line to version: 2 (needs ml 0.2 or later).
```

## A whole example

```yaml
version: 2
title: Growth overview
description: Gross adds, spend and cost per acquisition, with a 14-day forecast.

filters:
  - brand__name                     # a dimension: people pick values, All to start
  - dimension: channel__group_name
    label: Channel
    default: [Social, Paid Search]

dates:
  default: last_90_days
  presets: [last_7_days, last_30_days, last_90_days, last_10_weeks, year_to_date, all]
grain:
  default: day
  options: [day, week, month]
compare: previous_period

blocks:
  - stat: gross_adds
    sparkline: week
  - line: [gross_adds, predicted_gross_adds]
    title: Gross adds, actual and predicted
  - table:
      - {sparkline: gross_adds, label: Weekly gross adds}
      - gross_adds
      - spend
      - cpa
    by: brand__name
    sort: -gross_adds
  - bar: gross_adds
    by: channel__group_name
    sublabel: channel_count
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

## The grain and comparisons

`grain` is the page's switch: `day`, `week`, `month`, `quarter`, `year`, limited by
`options`. A grain is disabled when the range is shorter than one period of it. A metric
stored by week is shown by week, with a note. Every number is exact to the day: when a
range cuts a week or a month, that bucket is marked partial (`16 – 22 Nov: 4 of 7 days`),
never widened, so stats, lines and tables always agree.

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
| `table` | columns: metric names, `{metric, label}`, `{sparkline, label, grain, periods}` | `by` (one or a list), `totals`, `sort`, `limit` |
| `bar` | one metric | `by` (required), `sort` (`desc`, `asc`, `label`), `limit`, `sublabel` |
| `footnote` | text | `forecast_note` |

Every block takes `title`, `subtitle`, `dates` and `grain` (pinned), `time` (another time
dimension) and `filters`. Without a title a block is titled from its metrics. `by` on a
chart splits one metric, one series per value, the largest `limit` (10) values.

Charts also take `legend`, `grid`, `axes`, `labels`, `decimals`, `ticks`, `opacity` and
`colors`; `line`, `area` and `column` take `x` (a dimension instead of time, with `sort`),
`right` (up to two metrics on a right-hand axis), `right_type`, `right_by` and
`right_stack`. Colours are tokens (`series-1` to `series-8`, `accent`, `ok`, `bad`,
`muted`), `#RRGGBB`, or `{light: …, dark: …}`, and must reach 3:1 on the card in each theme.

## Predicted metrics

A predicted metric continues past today in a line, to its last predicted day; in a stat
or a table column it shows the days ahead unless the block pins `dates:`. The held-out days
come from a fit trained before them, so their error says how good the forecast was; the
days ahead come from a fit trained on all the data. A footnote adds a line per predicted
metric: `Predicted gross adds is a weekday average, trained on data up to 18 Dec. Over the
14 held-out days, each day was off by 6.9% on average, and the total by 0.4%.`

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
ml query gross_adds spend --by brand__name --dates last_30_days
ml query gross_adds --dates last_10_weeks --grain week
ml query spend gross_adds --by brand__name --order=-spend --limit 3 --format csv
ml query gross_adds --filter brand__name=Aurora --filter brand__name=Bolt --format json --output adds.json
```

`--format csv` and `json` put only the data on stdout; `--output` writes it to a UTF-8 file.
`--order` sorts by columns of the result, `-` for descending, blanks last.
