# Comparisons on charts and tables

A stat already shows its change against an earlier period. Lines, areas, columns, bars
and table columns can show the earlier period too: add `compare` to the block (or to a
table column). The earlier period follows the same rules as a stat's (see "The grain and
comparisons" in [dashboards.md](dashboards.md)).

## In a dashboard file

`compare` needs `version: 2`.

```yaml
version: 2
compare: previous_period             # the page's Compare menu starts here
blocks:
  - line: [gross_adds, spend]
    compare: page                    # none (default) | page | previous_period | previous_year
  - column: gross_adds
    compare: previous_year
  - bar: spend
    by: channel__group_name
    compare: page
  - line: gross_adds
    split: brand__name               # small multiples: each panel gets its own comparison
    compare: page                    # (split: comes with small multiples)
  - table:
      - {metric: gross_adds, compare: page}
      - spend
    by: brand__name
```

- `none`, the default, shows what the block always showed.
- `page` follows the page's **Compare** menu. The menu starts on the file's own
  top-level `compare:` (none when the file has none), and the link keeps what people pick.
- `previous_period` and `previous_year` fix the comparison, whatever the menu says.
- In a table, `compare` goes on a column: `{metric: gross_adds, compare: page}`, with an
  optional `label`. The other columns are unchanged.

ml refuses, on the line of `compare`:

| What | Message |
|---|---|
| `by` on a line, area or column | `compare and by can't be used together on a line. Use split: for one chart per value, each with its comparison.` |
| `right_by` | `compare and right_by can't be used together on a line. …` |
| `stack: true` or `stack: percent` (and `right_stack`) | `compare can't be used on a chart with stack: true. Use stack: false.` |
| more than 4 metrics (both axes) | `compare works on charts of at most 4 metrics. This line has 5.` |
| another value | `compare is one of: none, page, previous_period, previous_year.` |
| a table column without its metric | `A compared column names its metric, like {metric: gross_adds, compare: page}.` |

## What the page shows

- **Lines, areas and columns:** a dashed, lighter line in the metric's own colour, on
  the metric's axis. The legend names it, `Gross adds · previous 10 weeks`, and clicking
  it hides or isolates it like any series. A column chart gets the same dashed line over
  its columns. When a partner period is cut short by the comparison range (or holds
  today), its point is an open marker, as partial periods are on the metric's own line.
- **Bars:** a thin dashed tick at each bar's previous value, named in the key under the
  bars (`Previous 10 weeks`), in the bar's tooltip and for screen readers.
- **Tables:** the change under each value and under the total: `↗ 4.1%`, or for a
  percent metric `+0.4 pts`. `–` when there is nothing to compare with. The earlier value
  is in the change's tooltip; screen readers hear `Up 4.1% vs previous 10 weeks`.
- The tooltip lists both values, the metric's and the comparison's
  (`Gross adds · previous 10 weeks`).
- Arrows are neutral ink: comparisons on charts and tables are never green or red.

## How periods pair

The comparison range comes from the same rules as a stat's: whole periods compare with
the whole periods just before; a range that runs to today compares the same days of the
earlier period, clamped at month ends; `previous_year` moves months, quarters and years
back 12 months and days and weeks back 52 weeks.

Each period of the range pairs with the period in the same place in the comparison
range, at the chart's grain: the first week with the first week, and so on. A period
with no partner shows no comparison: `this_month` on 31 Mar compares 1 – 28 Feb, so by
day 29, 30 and 31 Mar have none, and by week the fifth week of March has none. Both
sides keep their partial flags, so `last_30_days` by month compares 19 – 30 Nov (12 of
30 days) with 20 – 31 Oct (12 of 31 days).

Hours (minutes, seconds) compared whole days away, like `today` against the same hours
yesterday or a year back, meet the same time of day: on the day the clocks go back,
today's second 01:00 has no partner, and on the day they go forward yesterday's 02:00
has none. Hours compared hours away (`last_24_hours` against the 24 before) pair in
order. Fiscal periods compare period by period (`last_4_fiscal_quarters` against the
four before, `Q1 FY26` to `Q4 FY26`).

A chart whose horizontal axis is a dimension (`x: channel__group_name`) compares each
value with the same value over the comparison range.

Predicted series never get a comparison line. A predicted bar or table column compares
only when the file names `previous_period` or `previous_year` (not `page`), and then
with the actual metric over the comparison range: `vs actual 5 – 18 Dec`.

Open ranges (`all`, `before_…`, `after_…`) have no comparison; the block says
`Comparing needs a range with a start and an end.`

## The numbers

The comparison runs through the same engine as the block, with the block's filters,
time dimension and grain: one more query whose purpose is `compare` (Show SQL lists
it), or two for a table, its rows and its total. Totals come from the engine, so a
ratio's total is a ratio of totals, never a sum of rows.

The change is `(current − previous) / |previous|`, empty when the previous value is 0
or missing; for percent metrics it is the difference in points.

## In the block's answer

For developers of other surfaces (the API is in `metric_layer/dashboard_api.py`; this
part is `metric_layer/comparisons.py`):

- A line, area or column adds a series for each compared metric, `{"key":
  "gross_adds@previous", "metric": "gross_adds", "of": "gross_adds", "compare": true,
  "label": "Gross adds · previous 10 weeks", "changeKind": "ratio"}`. Each row adds
  `gross_adds@previous` (the partner's value), `gross_adds@change` and `@previous` (the
  partner period, `"2026-10-05"`; an hour is `"2026-10-31T02:00:00-07:00"`). The block
  adds `"compare": {"how", "label": "vs previous 10 weeks", "range": {"start", "end"},
  "partial": {partner period: {"days", "of", "toDate"}}}`; for hours the range also has
  `startAt` and `endAt`, and the partial flags `minutes`.
- A bar's rows add `previous` and `change`, and the block `compare` (`how`, `label`,
  `range`, `changeKind`).
- A table's compared column becomes kind `change` with `"compare": {"how", "label",
  "range", "changeKind"}`; rows and totals add `gross_adds@previous` and
  `gross_adds@change`. When the comparison is off, the column is a plain metric column
  with `"compare": null`.
- `changeKind` is `points` for percent metrics, otherwise `ratio`.

`web/overlays/compare.js` exports `compareNotes(payload, index, page)`, which says a
period's comparison in words for a tooltip,
`Week of 14 Dec: 41,020 (5 of 7 days) · previous: week of 5 Oct, 39,400 (5 of 7 days) · ↗ 4.1%`,
and `barChange(row, payload)`, a bar's change for its label, `↗ 4.1%`.

MCP, `ml query` and the Metrics page's explorer are unchanged: a client asks for each
range itself.
