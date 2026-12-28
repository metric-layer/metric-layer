# __NAME__

A data project made with [`ml init`](https://github.com/metric-layer/metric-layer). To run it, install
`ml` once:

```bash
curl -LsSf https://metric-layer.github.io/install.sh | sh
```

Then, in this folder:

```bash
ml build    # run the pipeline and check everything
ml dev      # open the dashboards at http://localhost:4000
```

## Your first metric

The project starts empty. These four files give it a metric and a dashboard. Make them, run `ml build`,
then put your own data in their place.

`pipeline/seeds/orders.csv`, the data:

```csv
order_id,ordered_on,channel,amount
1,2026-01-05,Search,40
2,2026-01-05,Email,25
3,2026-01-06,Search,60
4,2026-01-06,Email,30
5,2026-01-07,Search,55
6,2026-01-07,Email,45
```

`pipeline/models/fct_orders.sql`, a table made from it:

```sql
select order_id, cast(ordered_on as date) as ordered_on, channel, amount
from {{ ref('orders') }}
```

`pipeline/models/metrics.yml`, what its columns mean and the metrics on it:

```yaml
version: 2
models:
  - name: fct_orders
    semantic_model: {enabled: true, name: orders}
    agg_time_dimension: ordered_on
    columns:
      - name: order_id
        entity: {type: primary, name: order}
      - name: ordered_on
        granularity: day
        dimension: {type: time, label: Ordered On}
      - name: channel
        dimension: {type: categorical, label: Channel}
    metrics:
      - name: revenue
        label: Revenue
        type: simple
        agg: sum
        expr: amount
        config: {meta: {format: currency, good: up}}
```

`dashboards/overview.yml`, a page that shows it:

```yaml
version: 2
title: Overview
dates:
  default: all
blocks:
  - stat: revenue
  - line: revenue
    by: order__channel
    title: Revenue by Channel
```

## Your real data

- **From an API, a database or files in a bucket:** `ml ingest` loads it. See
  [ingestion](https://github.com/metric-layer/metric-layer/blob/main/docs/ingestion.md) and
  [lake files](https://github.com/metric-layer/metric-layer/blob/main/docs/lake.md).
- **Already in Snowflake:** build there instead. See
  [Snowflake](https://github.com/metric-layer/metric-layer/blob/main/docs/snowflake.md).

| Folder | Holds |
|---|---|
| `pipeline/` | the dbt project: data, models, and the metrics on them |
| `predictions/` | `predictions.yml`: metrics to predict; each becomes a metric |
| `dashboards/` | one YAML file per dashboard |
| `data/` | the DuckDB warehouse that `ml build` makes; not committed |
