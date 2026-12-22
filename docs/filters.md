# Filters

A dashboard's filters narrow every block they apply to. Besides picking values, a filter can
exclude values, take a number range, keep or drop blank values, keep only what passes a metric
condition, or switch on a named group of conditions. **+ Filter** adds a condition on any dimension
of the dashboard's metrics, and the Metrics page's explorer has an **Advanced** builder with AND and
OR groups. MCP's `query_metrics`, `ml query` and the query API take the same filters.

## On a dashboard

```yaml
filters:
  - brand__name                                # pick values (as before)
  - dimension: channel__group_name
    exclude: true                              # starts as "not Display"; people can switch it
    default: [Display]
  - dimension: order__amount                   # a number dimension: a range control
    op: between                                # between | ">=" | "<=" | ">" | "<" | "=" | "!="
    default: [100, null]                       # null = open end
  - dimension: brand__name
    op: is_not_null                            # is_null | is_not_null: blank or not
  - label: Big brands                          # a metric condition
    metric: gross_adds
    by: brand                                  # an entity or a category dimension
    op: ">="                                   # >=, <=, >, <, top, bottom
    default: 45000                             # top and bottom take a count: default: 10
  - segment: Social or big orders              # a named OR group, switched on or off
    default: off
    any:
      - {dimension: channel__group_name, in: [Social]}
      - {dimension: order__amount, op: ">=", value: 250}
      - all:
          - {dimension: brand__name, in: [Aurora]}
          - {dimension: channel__name, not_in: [TikTok]}

blocks:
  - table: [gross_adds, spend]
    by: brand__name
    where:                                     # a fixed condition tree for one block
      any:
        - {dimension: channel__group_name, in: [Social, Search]}
        - {dimension: order__amount, op: ">=", value: 250}
```

### Operators

| Operator | Means | Dimensions |
|---|---|---|
| `in` | one of these values | any |
| `not_in` | none of these values; **blank rows are kept** (they aren't those values) | any |
| `is_null`, `is_not_null` | blank, not blank | any |
| `between` | from the first value to the second, either end open (`null`) | numbers |
| `>=`, `<=`, `>`, `<` | compared with one value | numbers |
| `=`, `!=` | equal or not to one value; `!=` keeps blank rows, as `not_in` does | numbers, true or false |

A text dimension takes `in`, `not_in`, `is_null` and `is_not_null`:
`brand__name holds text, so it takes in, not_in, is_null or is_not_null.` Whether a dimension holds
numbers, text or true or false is read from the data once per build.

In the file, `op:` is a number test, or `is_null` or `is_not_null`, which take no `default:` and
start the filter on "blank only" or "no blanks". Picking values needs no `op:`, and leaving them out
is `exclude: true` (`op: in` and `op: not_in` are refused, with the way to write them).

### Blank values

Blank means no value, and also empty text where a dimension holds `''`. `blank: true` on a page
filter, or on an `in` or `not_in` condition, also keeps (with `in`) or drops (with `not_in`) the
rows with no value:

| Picker | Condition | Keeps |
|---|---|---|
| Social | `{"op": "in", "values": ["Social"]}` | Social |
| Social and (blank) | `{"op": "in", "values": ["Social"], "blank": true}` | Social, and rows with no group |
| (blank) only | `{"op": "is_null"}` | rows with no group |
| Exclude Social | `{"op": "not_in", "values": ["Social"]}` | every group but Social, **and rows with no group** |
| Exclude Social and (blank) | `{"op": "not_in", "values": ["Social"], "blank": true}` | every group but Social |
| Exclude (blank) only | `{"op": "is_not_null"}` | rows with a group |

`blank: true` with no values is refused: `Use op: is_null for "blank only".`

### Metric conditions

`Brands with Gross adds ≥ 45,000` keeps the brands whose gross adds pass **in the dates on the
page**, with the page's other filters, segments, the block's `where:` and **+ Filter**'s conditions
that apply to that metric (never another metric condition, so their order doesn't matter). `top` and `bottom` keep that many by the metric. ml runs one query to find the
brands, then filters by them; both show in the status line. When none pass, the block says
`No data in this range.` with `No brand has Gross adds ≥ 45,000 in this range.` More than 1,000
passing values are refused: `More than 1,000 brands pass. Narrow it, or use top.` A request can
change a condition's number but not its test, and `top` and `bottom` take a count from 1 to 1,000.

### Where a condition applies

A condition applies to a metric when its dimension (or a metric condition's `by`) is one of the
metric's. A tree applies only when every condition in it does. Otherwise it is left out for that
metric, with a note when it isn't the file's default: `Social or big orders doesn't apply to Visits.`

`query_metrics`, `ml query` and the explorer refuse a tree that doesn't apply, as they refuse a filter
that doesn't, so they never give unfiltered numbers:
`gross_adds can't be filtered by order__amount, so the filter tree can't be used with it.`

`ml build` checks segments and a block's `where:` as it checks filters: every name is one the
dashboard's (or the block's) metrics can be filtered by, values exist, number tests have number
dimensions, and no value holds a template delimiter.

### Limits

| Limit | Value |
|---|---|
| Groups (`any`, `all`) inside each other | 3 |
| Conditions in one tree | 20 |
| Values in one `in` or `not_in` | 200 |
| Numbers | finite, at most 15 digits before the point and 6 after |
| Values passing a metric condition | 1,000 |

## Values ml won't write

MetricFlow reads every filter as a template, so a value holding `{{`, `{%`, `{#`, `}}`, `%}` or `#}`
is refused wherever it is picked, typed or sent: `Values with {{ or {% can't be used as filters.`
Such a value in the data is greyed out in the value list, and when one passes a metric condition it
is left out with a note: `2 brand names couldn't be used in this filter.` Values must be ones the
data holds; numbers must be digits (`"1e999"`, `"0x10"`, `"1,000"` and `NaN` are refused).

## Requests, MCP and the query API

One JSON shape everywhere: a block's request, the explorer, `query_metrics` and `POST /api/v1/query`.

```json
{"filters": {
   "brand__name": ["Aurora", "Bolt"],
   "channel__group_name": {"op": "not_in", "values": ["Display"]},
   "order__amount": {"op": "between", "values": [100, null]},
   "brand__region": {"op": "is_null"}},
 "where": {"any": [
   {"dimension": "channel__group_name", "op": "in", "values": ["Social"]},
   {"dimension": "order__amount", "op": ">=", "values": [250]},
   {"metric": "gross_adds", "by": "brand", "op": "top", "values": [10]}]},
 "conditions": [{"filter": 4, "values": [45000]}],
 "segments": [5]}
```

- `filters` means AND across dimensions; a list means `in`.
- `where` is a tree of `any` and `all` groups. On a dashboard it carries **+ Filter**'s conditions:
  conditions on the dimensions of the dashboard's metrics, never a metric condition (those come from
  the file), so a Viewer's **+ Filter** only narrows what the dashboard shows. In the explorer and the
  tools it takes any tree within the limits; its metric conditions are read over the request's dates.
- `conditions` set the file's metric conditions by their place in `filters:` (counting from 0);
  `segments` list the segments switched on.
- A number that a float can't hold exactly (up to 15 digits before the point and 6 after) comes back
  as its digits in a string, like `"999999999999999.999999"`, and reads the same when sent again.
- `GET /values/{dimension}?stats=true` gives a dimension's type, lowest and highest values, and
  whether it has blank values, for the range control:
  `{"dimension": "order__amount", "label": "Order amount", "type": "number", "min": 0, "max": 299, "nulls": 0, "step": 1}`.

## `ml query`

```
ml query orders --filter "order__amount>=100" --filter "channel__group_name!=Display" --filter "brand__region=null"
ml query orders --filter "brand__name=Aurora,null"          # Aurora or blank
ml query orders --where '{"any": [{"dimension": "channel__group_name", "op": "in", "values": ["Social"]}, {"dimension": "order__amount", "op": ">=", "values": [250]}]}'
```

Operators are `=`, `!=`, `>=`, `<=`, `>`, `<`, `=null` and `!=null`. A list after `=` or `!=` is
comma-separated, and the word `null` in it means blank. A value that is the text `null`, or that holds
a comma, is picked with `--where`.

## In SQL blocks

A SQL block binds a number filter's ends as parameters: `{{ filter_min('order__amount') }}` and
`{{ filter_max('order__amount') }}`, `null` for an open end.
