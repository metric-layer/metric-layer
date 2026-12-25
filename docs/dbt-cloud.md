# Metrics from dbt Cloud: the `dbt_cloud` target and `ml dbt-cloud sync`

A `dbt_cloud` target reads its metrics from a dbt Cloud environment's Semantic Layer instead of a
warehouse ml builds. Dashboards, the Metrics page, `ml query`, MCP and the cloud's query API work
on dbt Cloud's metrics unchanged: they ask the same questions, and a second engine sends them to
dbt Cloud's GraphQL API. `ml dbt-cloud sync` fetches the environment's metrics, dimensions,
entities, saved queries and, when the token can read it, lineage; everything else is asked of dbt
Cloud when a block, a tool or a query needs it.

## Set up

```
$ ml init acme --dbt-cloud
$ cd acme
$ export DBT_CLOUD_TOKEN=…          # a service token
$ ml dbt-cloud sync
$ ml dev
```

The token is a dbt Cloud service token with the **Semantic Layer Only** and **Metadata Only**
permissions (dbt Cloud › Account settings › Service tokens › New token). It only ever comes from
`DBT_CLOUD_TOKEN`; ml refuses one written in `ml.yml`, with its line:

```
ml.yml, line 12
Don't write secrets in ml.yml. Set DBT_CLOUD_TOKEN in your environment instead.
```

The target names the account's Semantic Layer host and the environment:

```yaml
# ml.yml
targets:
  dbtcloud:
    type: dbt_cloud
    host: semantic-layer.cloud.getdbt.com   # dbt Cloud › Account settings › Access URLs
    environment_id: 123456                  # the dbt Cloud environment whose Semantic Layer you query
    # discovery_host: ab123.metadata.us1.dbt.com   # for lineage; derived only from a cell host or North America's
target: dbtcloud
```

Each setting comes from its variable first, then `ml.yml`: `DBT_CLOUD_HOST`,
`DBT_CLOUD_ENVIRONMENT_ID` and `DBT_CLOUD_DISCOVERY_HOST`. With them set, `--target dbt_cloud`
works with no entry in `ml.yml` at all, as `--target snowflake` does. The Discovery API's host is
derived where dbt documents it (from a cell host such as `ab123.semantic-layer.us1.dbt.com`, and from
North America's `semantic-layer.cloud.getdbt.com`); elsewhere set it, or lineage is skipped.

`ml init NAME --dbt-cloud` writes no `pipeline/`: `ml.yml` with the target (its host and environment ID
commented until you fill them in), `dashboards/overview.yml` (a placeholder the first sync fills with
the first three metrics by name), `formats.yml` with formats guessed from names (currency for revenue,
billings, price, cost and spend; percent for percent, percentage, `_rate`, `_ratio` and margin),
`jobs.yml` with one job, `sync_dbt_cloud`, every 6 hours, a README, `.gitignore` and `.mcp.json`.

## `ml dbt-cloud sync`

```
$ ml dbt-cloud sync

  ml dbt-cloud sync · acme (dbt Cloud environment 123456 · semantic-layer.cloud.getdbt.com)

  ✓ 1/4  connect        Snowflake, service token set (DBT_CLOUD_TOKEN)
    metrics: page 1 of 3
    metrics: page 2 of 3
    metrics: page 3 of 3
  ✓ 2/4  metrics        214 metrics, 1,032 dimensions, 41 entities (3 pages)
    saved queries: page 1 of 1
  ✓ 3/4  saved queries  12
    lineage: semantic models page 1
    lineage: models page 1
  ✓ 4/4  lineage        88 semantic models, 380 measures, 140 models (Discovery API)

  Synced in 18.4 s. +3 metrics (net_revenue, refund_rate and aov), −1 (old_cac), 2 changed.
  Next: ml dev
```

`--target NAME` picks the target; `--timeout SECONDS` (1 to 86,400; 900 by default) stops the whole
sync after that long; `--no-lineage` skips the Discovery API. It exits 0, 1 when something went wrong
(and nothing was changed), 2 for a bad command line, and 130 when stopped.

- **Nothing changes until every step passed.** The sync holds the project lock (`data/.lock`),
  writes into `data/targets/<name>/building/`, and only then moves `sl_snapshot.json`,
  `lineage.json`, `catalog.json` and `sync.json` into `data/targets/<name>/`. A refused token, a
  timeout or Ctrl+C leaves the last sync as it was:

  ```
    ✗ 2/4  metrics

    dbt Cloud refused the token (401). Use a service token with the Semantic Layer Only and Metadata Only permissions.
    Nothing was changed.
  ```

- **Lineage is skipped, never failed**, when the token can't read the Discovery API (`– 4/4  lineage
  skipped: the token can't read the Discovery API (Metadata Only permission).`), when there is no
  Discovery host, or when the API doesn't answer as ml expects. Without it, the Metrics page has no
  lineage, and no entity is a filter (dimensions still are): only the Discovery API's semantic
  models say which entities name a thing, like `brand`, rather than single rows.
- **Names are checked.** dbt Cloud's answers are someone else's data: a metric, dimension or entity
  whose name isn't lowercase letters, digits and `_` is skipped, said in a line
  (`! Skipped the metric Total Revenue: names must be lowercase letters, digits and _.`) and kept in
  the snapshot's `skipped` list. Labels are cut to 200 characters, descriptions to 2,000.
- **Dashboards are checked against the new metrics**, by name only (no query, so nothing billed). A
  dashboard that names a metric that went upstream is a warning with its line, not a failure:
  `! dashboards/growth.yml, line 12: No metric named old_cac.` The page shows that block's error.
- **What a build does without a warehouse runs too:** `catalog.json` (search and describe) from the
  snapshot, and React dashboards.
- **Under `ml run`** (a job's `ml dbt-cloud sync` step, in the cloud or under `ml schedule`), each
  page is also a `step_progress` event, which the cloud shows live.

Not D21's `ml sync`, which fetches a project's parts: the two share no flag, and a job may run
`ml dbt-cloud sync` but never `ml sync`. On a `dbt_cloud` target a job's steps are `ml dbt-cloud
sync` only; on any other target `ml dbt-cloud sync` says `The target local reads a warehouse. ml
dbt-cloud sync reads metrics from dbt Cloud; run ml build here.`

## What works on a dbt Cloud target

dbt Cloud runs metric queries only: ml can't run its own SQL there, build, or read the warehouse.

| Feature | On a `dbt_cloud` target |
|---|---|
| Dashboards, the Metrics page, `ml query`, MCP, the query API | Work as on any target. Every query ml plans goes to dbt Cloud: one request per grain and filter set, as on the local engine. |
| Filters | Category values, (blank), exclude, entity keys (with the Discovery API), AND/OR trees, segments and metric conditions. Every value goes through dbt Cloud's writer (below). Number filters are refused: dbt Cloud doesn't report a dimension's type. |
| Sorting | Up to 1,000 rows come back unsorted and ml sorts them, blanks last. Past that, dbt Cloud sorts, and the block says `On dbt Cloud, rows with no value may come first in a descending order.` |
| Values in a filter | One list of up to 10,000 values per dimension, kept until the next sync. Past 10,000, a picked value is checked with one exact query. |
| Show SQL | dbt Cloud's SQL (`compileSql`), which dbt bills like a query. |
| Saved queries | Available as `saved_query:` blocks. |
| Lineage | From the Discovery API, when the token has Metadata Only. |
| `ml build`, `ml ingest`, predictions, `ml test`, `ml freshness`, `ml snapshot`, `ml dbt`, SQL blocks, named queries, `values_sql`, previews, the query plan | Refused, each with a sentence: dbt Cloud builds and runs your project. A dashboard naming a predicted metric fails its check with its line, like any unknown metric. |

## What dbt bills

dbt bills the Semantic Layer in **queried metrics**: every successful request that runs or compiles
SQL counts at least one, and each metric it computes counts. A three-metric chart costs 3, its Show
SQL another 3, a list of a dimension's values 1. Requests that only read metadata, like a sync, and
failed queries cost nothing. dbt Cloud has no way to cancel a query, so one ml stopped waiting for
may still finish, and be billed; ml counts it. In the cloud, each environment has a monthly cap and
reuses results for a day unless a dashboard says otherwise.

## Filter values through dbt Cloud

ml writes every filter itself: names come from the sync and match `[a-z_][a-z0-9_]*`; values are
quoted for the warehouse behind dbt Cloud. A value holding `{{`, `{%`, `{#`, a backslash, a line
break or another control character, or longer than 500 characters, is refused before any request. A
value with a quote, like `O'Brien`, works where quotes are doubled (Snowflake, Postgres, Redshift,
Trino) and is refused on BigQuery and Databricks (`Values with a quote, like O'Brien, can't be
filtered on BigQuery through dbt Cloud yet.`).

## When dbt Cloud says no

| From dbt Cloud | ml says |
|---|---|
| 401, 403 | `dbt Cloud refused the token. Check DBT_CLOUD_TOKEN.` (in the cloud: `An admin can replace it in the environment's settings.`) |
| An environment it doesn't know | `dbt Cloud has no environment 123456 for this token, or its Semantic Layer isn't set up.` |
| A query that failed | `dbt Cloud couldn't run this query:` and dbt's own reason, at most 500 characters |
| Too slow | `dbt Cloud took longer than 60 s, so the query was stopped. Narrow the dates or the split.` |
| 429, after 3 tries | `dbt Cloud is limiting requests. Try again in a minute.` |

A whole query, every request and every wait included, stops after 60 seconds. A 429 or 5xx is
retried 3 times, waiting as `Retry-After` says, except that a query or Show SQL is sent again only
when dbt Cloud said it didn't take it (429 or 503), so it never runs, and is billed, twice. At most 4
requests are in flight at once.

## Hosts and the token

ml connects only over HTTPS on port 443, never follows a redirect, and refuses an IP address,
`localhost` or an internal name as a host. When `DBT_CLOUD_HOSTS` is set (the cloud's runner sets it)
the host must match one of its patterns, separated by spaces: by default the hosts dbt documents
for North America, EMEA, APAC and cells. Set but empty, it allows no host. The token is sent only in the `Authorization` header and
is never written to a file, a bundle, an error or a log line.

## Files

| File | What |
|---|---|
| `data/targets/<name>/sl_snapshot.json` | The synced metadata, format 1: metrics with their grains, dimensions, entities and definitions; dimensions and entities once each; saved queries; the Discovery API's semantic models; the names skipped; the argument names this account's API uses. |
| `data/targets/<name>/sync.json` | The last sync, in `build.json`'s shape: when, how long, the commit, counts, `diff` (`added`, `removed`, `changed`), warnings. `ml dev` reads it for "Synced". |
| `data/targets/<name>/lineage.json` | Metric → semantic model → model → upstream models and sources, when lineage was synced. |
| `data/targets/<name>/catalog.json` | Search and describe, from the snapshot. |

`ml bundle` packs a synced target without a warehouse: `sl_snapshot.json`, `lineage.json`,
`catalog.json`, the dashboards and `formats.yml`. The cloud serves such a bundle with the
environment's own settings and refuses one made for another environment or host.

## Trying it without an account

The tests run against a fake server that answers dbt Cloud's operations from a built ml project. It
is also a demo:

```
$ python -m metric_layer.dbtcloud.fake ../demo --port 8123

  Fake dbt Cloud on http://127.0.0.1:8123 (environment 123456), answering from demo.
```

Point a project at it with variables, never `ml.yml`:

```
$ export DBT_CLOUD_HOST=127.0.0.1:8123 DBT_CLOUD_ENVIRONMENT_ID=123456 DBT_CLOUD_TOKEN=fake-token
$ export DBT_CLOUD_ALLOW_LOCAL=true
$ ml dbt-cloud sync
```

`DBT_CLOUD_ALLOW_LOCAL=true` lets `DBT_CLOUD_HOST` and `DBT_CLOUD_DISCOVERY_HOST` name this computer
(`127.0.0.1`, `localhost` or `[::1]`, with a port) over http. It is for development: the cloud's
runner never sets it, and without it ml refuses this computer as a host with a sentence.

## Not yet checked against a real account

ml has been built and tested against the fake server only. A few names in dbt Cloud's API differ
between pages of dbt's docs, so the sync reads the account's schema first (`orderBy` or `order`, a
grain as an enum or a string, whether metrics have `config.meta`) and keeps what it found in the
snapshot. The Discovery API's field names are the ones dbt documents today; if they differ, lineage
is skipped with its sentence rather than failing the sync.
