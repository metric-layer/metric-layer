# ml with a dbt project you already have

If your team has a dbt project with metrics, ml can show them without moving anything. Run this in
the folder with `dbt_project.yml`:

```bash
ml init --dashboards      # reads your project and writes ml.yml beside it
ml build                  # builds it into a place of ml's own, and tries every metric
ml dev                    # your metrics and a first dashboard, at http://localhost:4000
```

ml runs dbt Core and MetricFlow, the engine behind dbt's semantic layer, so a metric means the same
here as in dbt. It reads both of dbt's formats: metrics under `models:`, and the older
`semantic_models:`.

## What it does to your project

Nothing. `ml init` says every file it will write before it writes it, never overwrites one, and none
of yours is edited or moved:

```
  ml init · jaffle_shop (dbt project in ./)

  ✓ dbt project   13 models, 6 semantic models, 23 metrics
  ✓ warehouse     DuckDB, jaffle_shop.duckdb (profile default, output dev)
  ✓ metrics       customers, lifetime_spend, average_order_value, order_total, orders, revenue and 17 more

  Writing, and changing nothing else:
    ml.yml                    where your dbt project is, and where ml builds
    data/.gitignore           keeps what ml builds out of git
    dashboards/overview.yml   your first dashboard: revenue, customers, average_order_value and orders
  ✓ written

  Next: ml build (it builds your 13 models into ml's own file), then ml dev
```

- **Builds are ml's own.** On DuckDB they go into `data/warehouse.duckdb`; on Snowflake into the schema
  `<YOUR SCHEMA>_ML`. Your own `dbt run`, its database, `target/` and `logs/` stay as they were.
- **If your folder already uses a name ml needs** (`data/`, `dashboards/`, `jobs.yml` and a few more),
  ml's files go in a new `ml/` folder beside your project, and you run ml from there.
- **`dbt deps`** runs only when your packages aren't installed at all, and says so. Packages you have stay as
  they are, and so does `package-lock.yml`.
- **Folders of generated files** may appear later: `ml_generated/` in your models folder when you add a
  prediction or a source, and `macros/ml/` when you build on Snowflake
  ([all-or-nothing builds](snowflake.md#all-or-nothing-builds)) or use one of ml's macros, like `ml_today()`. ml writes and removes them itself; add
  them to your `.gitignore`.
- **What your project does itself still happens.** A build runs your dbt hooks, and a DuckDB `external` model
  that names its `location` writes that file, as with your own dbt; ml says so. One that names none goes to
  `data/dbt/external/`.
- **One place edits your YAML, when you ask**: saving a link on the Relationships page adds it to the
  model's own file, after showing you the change ([relationships.md](relationships.md)).

## If something is missing

`ml init` offers to write two things dbt needs, as new files in your models folder, and writes them only
when you answer yes (or run `ml init --yes`). If dbt then can't read the project, they are taken away again:

- **Metrics but no time spine.** dbt can't read metrics without a table that has one row per day. ml
  offers `metricflow_time_spine.sql` and its YAML.
- **Models but no metrics.** ml suggests a first few from one of your models: how many rows, and the sum
  of its amounts, by its date. Name another model to see that one's instead. It looks at the columns in
  your DuckDB file, so run `dbt build` once first.

## Your warehouse

ml finds your `profiles.yml` the way dbt does (`--profiles-dir`, `DBT_PROFILES_DIR`, the project's folder,
then `~/.dbt`) and uses the profile and output dbt would. `--profile NAME` and `--target NAME` choose
others, as in dbt.

| Your profile | What happens |
|---|---|
| DuckDB | Works. ml builds into a file of its own and reads your raw tables from yours, read-only. |
| Snowflake | `ml init` writes the account, role and database into `ml.yml`. This has not been tried on a real account yet: see [snowflake.md](snowflake.md). Signing in through the browser doesn't work yet; use a key pair or a token. |
| MotherDuck, DuckLake | Not yet. |
| BigQuery, Databricks, Postgres, Redshift and others | Not yet. ml says so and writes nothing. |

If the project can also run on DuckDB, `ml init --duckdb` builds it into a file here, whatever the profile
says. No `profiles.yml` is needed. dbt Labs' [Jaffle Shop](https://github.com/dbt-labs/jaffle-shop) works
like that; it keeps its raw data in seeds behind a variable:

```bash
git clone https://github.com/dbt-labs/jaffle-shop
cd jaffle-shop
ml init --duckdb --dashboards --vars '{load_source_data: true}'
ml build
ml dev
```

**Your raw tables.** A DuckDB project's sources usually sit in the same file dbt builds into. ml reads
every table there that dbt doesn't build (sources, snapshots, tables a model names outright), and never
writes to it. DuckDB lets one program write at a time, so close the file in other programs before
`ml build`. Take snapshots with your own `dbt snapshot`; ml reads them.

**Secrets** are never written to a file. A password or key written out in `profiles.yml` is left out of
`ml.yml`, along with any text ml can't be sure about, such as a plugin's own settings, and `ml init` names
each one. A value your profile reads with `env_var()` stays a variable, and if dbt prints it in an error, ml
shows the variable's name instead.

## ml.yml

`ml init` writes these; change them as you like.

```yaml
version: 1
name: jaffle_shop               # in addresses and the terminal
title: Jaffle Shop              # what people see at the top of the page
timezone: America/Los_Angeles

pipeline: ./                    # your dbt project
profiles: generate              # ml writes a dbt profile of its own for each build, in data/dbt/
dbt:
  target: dev                   # what your models see as target.name
  vars:                         # as dbt's --vars
    start_date: "2024-01-01"
  version_check: false          # only when your project asks for a dbt ml doesn't run

warehouse:
  type: duckdb
  path: data/warehouse.duckdb   # where ml builds
  threads: 4
  sources_from: jaffle_shop.duckdb   # your own database, only read
  extensions: [httpfs]
  settings: {memory_limit: 4GB}
  profile:                      # the rest of your dbt profile, for dbt
    schema: analytics
    attach: [{path: crm.duckdb, alias: crm}]   # always read-only
```

A value can read a variable, as in dbt: `"{{ env_var('S3_SECRET') }}"`. Writing the secret itself is an
error.

## What a build does differently for your project

`ml build` runs your whole dbt project with `dbt build`, its tests included, so a failing model or test
stops it and changes nothing, as in any ml project. Three things are gentler, because the project was
there first:

- **A metric that doesn't work is left out**, by name, and the rest are served:
  ```
  ! 1 metric doesn't work, so ml leaves it out. The other 22 are served.
      old_total (models/orders.yml): Binder Error: Referenced column "amount_usd" not found
  ```
- **A saved query's export ml can't write** is left out the same way.
- **A model that is a view over files**, or over your own database, is kept as a table when metrics read
  it, so `ml dev` needs only ml's file. So is a time spine.

**Numbers and names.** dbt has no number formats, so ml guesses from a metric's kind and name: `revenue` as
money, `refund_rate` as a percentage. Money is shown in dollars. Set `config: {meta: {format: number}}` on
a metric (`count`, `number`, `currency` or `percent`) to say it yourself; [dashboards.md](dashboards.md#numbers)
has the rest. A dimension without a `label` is named after its column. In `ml dev`, a file shown as
`pipeline/models/orders.yml` is `models/orders.yml` in your dbt project.

## The dbt that ml runs

ml comes with dbt Core 1.12 and never uses the dbt you have installed. A project that asks for another
version (`require-dbt-version`) is read anyway, and `ml.yml` turns that check off. Two things that dbt 2
and Fusion take stop dbt 1.12, and `ml init` names the file: a setting dbt 1.12 doesn't know
(`fill_nulls_with` under `input_metrics:`, say), and your own macros called inside YAML.

## If you use dbt Cloud

`ml init` reads the project's files and builds them. To read metrics from dbt Cloud's Semantic Layer as they
are, without building, start with `ml init NAME --dbt-cloud` ([dbt-cloud.md](dbt-cloud.md)).

## ml init

In an empty folder, or with a new name (`ml init my-company`), `ml init` starts a new project instead: this
page is about the dbt project you have.

```
ml init [PATH] [--dashboards] [--duckdb] [--profiles-dir DIR] [--profile NAME] [--target NAME] [--vars YAML] [--yes]
```

| | |
|---|---|
| `PATH` | the dbt project's folder. Default: this folder, or the only dbt project just below it |
| `--dashboards` | also write a first dashboard: up to four metrics, a chart and a split |
| `--duckdb` | build on DuckDB, a file here, whatever the dbt profile says |
| `--profiles-dir`, `--profile`, `--target` | as in dbt |
| `--vars` | dbt vars to keep in `ml.yml` |
| `--yes` | write a missing time spine or first metrics without asking |

Run it where `ml.yml` should live, usually the top of the repository. `ml.yml`, `dashboards/` and
`data/.gitignore` are yours to commit; to undo everything, delete them.
