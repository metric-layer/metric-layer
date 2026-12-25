# Exports: saved queries as tables, and CSV downloads

A dbt saved query with an `exports:` block becomes a table (or a view) in your warehouse at
every `ml build`, for spreadsheets, BI tools and reverse ETL. dbt Core parses exports but never
runs them, and dbt Cloud runs them only on its paid plans; ml runs them itself, through the same
engine as every metric, so an export holds what a dashboard shows. `ml export` writes them again
on the current build, and `ml dev`'s **Exports** page downloads each one as CSV.

## An export

`ml setup` puts one in `pipeline/models/metrics/exports.yml`:

```yaml
saved_queries:
  - name: kpis_by_week
    label: Weekly KPIs by Channel
    description: Sales, revenue, marketing cost and CPA by week and channel, for spreadsheets and BI tools.
    query_params:
      metrics: [sales, revenue, marketing_cost, cpa]
      group_by:
        - "TimeDimension('metric_time', 'week')"
        - "Dimension('channel__name')"
    exports:
      - name: kpis_weekly
        config:
          export_as: table             # table or view, as in dbt
          schema: exports              # optional; DuckDB: schema exports; Snowflake: <SCHEMA>_EXPORTS
          alias: kpis_weekly           # optional; defaults to the export's name
    config:
      meta:
        ml_dates: last_13_weeks        # optional: ml's range grammar, resolved at build time
```

It is dbt's own saved-query format: `metrics`, `group_by`, `where`, `order_by` and `limit` under
`query_params`, and `export_as`, `schema` and `alias` under each export's `config`. dbt needs
`export_as` on every export. ml adds one setting, `config.meta.ml_dates`: a date range such as
`last_13_weeks`, `this_month` or `between_2026-01-01_2026-03-31` (the same phrases as a
dashboard's `dates:`), resolved on the build's day in the project's time zone. Without it the
export holds every date.

A project with exports gets one more build step:

```
$ ml build

  Building my-project

  ✓ 1/4  pipeline     8 models, 3 sample tables
  ✓ 2/4  predictions  predicted_sales (848 rows, held-out error 3.2%)
  ✓ 3/4  check        8 metrics run, 4 dashboards valid
  ✓ 4/4  exports      1 table: exports.kpis_weekly (52 rows)

  Ready. Run ml dev to see it.
```

Projects without exports keep their three steps.

## Rules

- **Names.** Export names and aliases use lowercase letters, digits and `_`, start with a letter
  or `_`, and have at most 63 characters (so does `schema`). Each export has a name of its own,
  across all saved queries: it is the download's file name and what `ml export` takes. A table's
  name (the alias) can't be a word Snowflake reserves, like `order` or `values`, so a project
  that builds locally also builds there.
- **Where they land.** Without `schema`, in the target's own schema: `main` on DuckDB, `<SCHEMA>`
  on Snowflake. With `schema: exports`: DuckDB writes the schema `exports`; Snowflake writes
  `<SCHEMA>_EXPORTS`, like dbt's custom schemas, so a prod build and your dev build never
  overwrite each other's exports. (dbt Cloud writes `exports` as given.) ml keeps its own tables
  in `predictions`, `snapshots`, `raw` and `raw_<source>`, so an export can't name those.
- **One relation each.** Two exports can't write the same table, and an export can't write a
  table that a dbt model, seed, snapshot or source in the warehouse already uses. Either stops the
  build at the export's `alias:` line:

  ```
  ✗ 4/4  exports
    pipeline/models/metrics/exports.yml, line 18
    kpis_weekly would write main.fct_orders, which the model fct_orders already uses. Give it another alias.
    Nothing was changed.
  ```

- **When.** Exports run after the check (and after `--test`'s tests) and before the new build is
  swapped in, so they belong to the same all-or-nothing build: DuckDB writes them into the
  building file, an all-or-nothing Snowflake build into its copies of the schemas
  ([snowflake.md](snowflake.md)). A failed export leaves the current build as it was.
- **Tables.** When a saved query runs as one query (the usual case), the table is made inside
  the warehouse with `create table … as` MetricFlow's SQL: no rows pass through ml, and there is
  no row limit. Its rows are stored in the saved query's `order_by`, else by its `group_by`
  columns.
- **Split queries.** When the metrics can't share one query (metrics stored by different
  grains, say), ml runs the parts, joins them and writes the result, as it writes predictions:
  at most 1,000,000 rows. More stops the build:

  ```
    pipeline/models/metrics/exports.yml, line 17
    kpis_daily would have 1,482,300 rows. An export that joins two queries can hold at most 1,000,000.
  ```

- **Views.** A view keeps MetricFlow's SQL with the final schema names, so it still reads the
  right tables after a Snowflake swap, and changing `export_as` replaces what the last build
  made. A saved query that needs ml to join or cut its rows can't be a view, and the build says
  so at `export_as:`:

  ```
    kpis_by_week mixes daily and weekly metrics, so it can't be a view. Use export_as: table.
  ```

Exported tables are ordinary tables: SQL blocks, BI tools and dbt models can read them like any
other.

## `ml export`

```
$ ml export

  Exporting from the build of 18 Dec, 11:40 (local · duckdb)

  ✓ kpis_weekly   table exports.kpis_weekly · 65 rows · last_13_weeks (21 Sep – 18 Dec) · 0.6 s

  Done. 1 export written.
```

`ml export [NAME ...] [--target NAME]` writes the exports again on the current build, without
rebuilding: run it daily (a job in `jobs.yml`, or `ml schedule`) and a relative range like
`last_13_weeks` moves with today. Names pick some exports; without names it writes them all. On
DuckDB it writes into a copy of the warehouse and swaps the copy in once every export is
written; if one fails, nothing changes. On Snowflake each export is replaced in place with
`create or replace table … copy grants`, which readers see all at once.

```
$ ml export kpis_wekly

  No export named kpis_wekly. Did you mean kpis_weekly?

$ ml export

  Nothing built yet for target local. Run ml build first; ml export writes into the current build.
```

## The Exports tab and CSV downloads

`ml dev` shows **Exports** as the third tab of **Data** (`/exports`) when the build has exports: each export with its
saved query, rows, columns, date range and **Download CSV**. The page reads two routes, which
the hosted page serves too (only to Explorers and above: Viewers see no exports):

| Route | Answer |
|---|---|
| `GET /api/exports` | the build's exports as `build.json` records them, each with its `download` path, and the download `limits` |
| `GET /api/exports/<name>.csv` | the export as UTF-8 CSV with a header row, as an attachment |

```
$ curl -O http://localhost:4000/api/exports/kpis_weekly.csv
```

A download reads the table the build wrote (`select *`, on the same read-only connection as
the dashboards), so only names the build lists can be downloaded. Columns come in the engine's
order: the `group_by` columns as listed, then the metrics. Commas, quotes and line breaks
in a value are quoted, blanks are empty, and days are written as `2026-12-18`. A download stops
at 1,000,000 rows, 100 MB or 5 minutes, whichever comes first, and then its last line says it
was cut; read the whole table from the warehouse instead. The variables
`EXPORT_DOWNLOAD_MAX_ROWS`, `EXPORT_DOWNLOAD_MAX_BYTES` and `EXPORT_DOWNLOAD_SECONDS` change the
limits, and every download is logged with its rows and bytes.

## What builds record

`build.json` (and a bundle's `bundle.json`) lists each export the build wrote:

```json
"exports": [{"name": "kpis_weekly", "saved_query": "kpis_by_week", "as": "table",
             "schema": "exports", "relation": "exports.kpis_weekly", "rows": 52,
             "columns": ["metric_time__week", "brand__name", "revenue", "orders", "aov", "refund_rate"],
             "dates": {"phrase": "last_13_weeks", "start": "2026-09-21", "end": "2026-12-18"},
             "label": "Weekly KPIs by brand",
             "description": "Revenue, orders, average order value and refund rate by week and brand, for spreadsheets and BI tools."}]
```

A view's `rows` is `null`: counting it would run its query.
