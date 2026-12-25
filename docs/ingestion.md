# Ingestion: `ingestion/` and `ml ingest`

`ml ingest` loads data from APIs and other systems with [dlt](https://dlthub.com) into a raw
store that your dbt models read. `ml build` never calls an API: it reads what the last
`ml ingest` stored, so builds stay quick, repeatable and offline.

```
my-project/
  ingestion/
    exchange_rates.py           # one dlt source per file; the file name is the source name
    _helpers.py                 # files starting with _ are skipped (shared code)
    samples/
      exchange_rates/
        rates.csv               # optional offline sample: one CSV per table
  .dlt/
    config.toml                 # optional, committed: settings for sources (dlt's format)
    secrets.toml                # optional, git-ignored: API keys for sources
```

## A source file

Each file in `ingestion/` defines **one** dlt source: a function decorated with `@dlt.source`, or
a single `@dlt.resource`. ml finds it by its type, so the function's name doesn't matter.

```python
import dlt
from dlt.sources.helpers import requests


@dlt.source
def shop(api_key: str = dlt.secrets.value, page_size: int = 100):
    @dlt.resource(primary_key="id", write_disposition="merge")
    def orders(updated=dlt.sources.incremental("updated_at", initial_value="2026-01-01")):
        response = requests.get("https://api.example.com/orders",
                                params={"since": updated.last_value, "limit": page_size},
                                headers={"Authorization": f"Bearer {api_key}"}, timeout=30)
        response.raise_for_status()
        yield response.json()["orders"]

    return orders
```

- **The file name is the source name**: lowercase letters and digits, words joined by single `_`,
  starting with a letter, at most 40 characters (dlt would rename `my__api` or `stripe_`, and ml
  would then look for the data under the wrong name). `main`, `predictions`, `raw`, `ml`,
  `information_schema`, `snapshots`, names starting with `pg_` and names ending in `_staging`
  (dlt's own schemas) are taken. On Snowflake the target's schema follows the same rule, since
  each source's schema is `<SCHEMA>_RAW_<SOURCE>`.
- **Shared code** goes in files starting with `_`: a source imports it with
  `from _helpers import rows` (or `from ._helpers import rows`). Files at the project's root are
  never imported in their place.
- **Every argument has a default.** Settings come from `.dlt/config.toml`
  (`[sources.shop] page_size = 50`) or from `SOURCES__SHOP__PAGE_SIZE`; the variable wins.
- **Secrets** are arguments declared `= dlt.secrets.value`. They come from `.dlt/secrets.toml`
  (`[sources.shop] api_key = "…"`, git-ignored) or from `SOURCES__SHOP__API_KEY`. In the cloud, an
  environment's extra secrets reach sources as these variables.
- Use `dlt.sources.helpers.requests` for HTTP (it retries) and `dlt.sources.incremental` to load
  only what's new. `merge` with a primary key is the recommended write disposition; `append` and
  `replace` work too.
- **Don't call `dlt.pipeline` yourself.** ml makes the pipeline: named after the source, with the
  raw store as its destination.

A file that breaks these rules fails before anything runs:

```
ingestion/helpers.py has no dlt source. Name helper files with a leading _ (like _helpers.py) so ml skips them.
```

## Where the data lands

| | DuckDB target | Snowflake target |
|---|---|---|
| Raw store | `data/raw.duckdb` (catalog `raw`) | the target's database |
| Schema of source `S` | `S` | `<SCHEMA>_RAW_<S>`, like `ML_DEV_RAW_EXCHANGE_RATES` |
| Table `T` | `raw.S.T` | `ANALYTICS.ML_DEV_RAW_EXCHANGE_RATES.T` |
| dlt's state | `raw.S._dlt_pipeline_state` | the same schema |
| In dbt | `{{ source('S', 'T') }}` | the same |

Every DuckDB target of a project shares `data/raw.duckdb`. On Snowflake, raw data is per
environment, like predictions, so a branch environment can't touch production's raw data. dlt's
own tables (`_dlt_*`) and its `<S>_staging` schemas are never declared to dbt.

## The dbt sources ml writes

Before dbt runs, `ml build` writes `pipeline/models/ingestion/_sources.yml` from the tables the raw
store really holds, so your models can say `{{ source('exchange_rates', 'rates') }}` right away:

```yaml
# Written by ml build from the ingested data. Edit ingestion/, not this file.
version: 2
sources:
- name: exchange_rates
  database: raw                 # Snowflake: "{{ target.database }}"
  schema: exchange_rates        # Snowflake: "{{ target.schema }}_raw_exchange_rates"
  meta: {ml_ingestion: true, sample: false}
  tables:
  - name: rates
```

The folder belongs to `ml build`, like `pipeline/models/predictions/`: a file in it that ml didn't
write stops the build (it is never deleted). The template's `.gitignore` leaves the folder out.

`pipeline/profiles.yml` attaches the raw store read-only as `raw`. ml sets `ML_RAW_PATH` and makes
an empty `data/raw.duckdb` when there is none, so the attach never fails; the defaults
(`../data/raw.duckdb`, relative to `pipeline/`) keep plain `dbt` working from `pipeline/`.

**Models that read ingested data must be tables.** Dashboards, `ml query` and the cloud read the
warehouse without `data/raw.duckdb`, so a view over raw data would fail when it's read. `ml build`
refuses one, also through other views and ephemeral models, and also when its SQL names the raw
catalog itself (`from raw.exchange_rates.rates`):

```
pipeline/models/fct_exchange_rates.sql reads the ingested source exchange_rates but is a view.
Make it a table, for example with {{ config(materialized='table') }}: dashboards read the warehouse without data/raw.duckdb.
Nothing was changed.
```

## `ml ingest`

```
ml ingest [SOURCE ...] [--full-refresh] [--target NAME]
```

| Argument | Meaning |
|---|---|
| `SOURCE` | Source names (file names in `ingestion/`). Default: all, in name order. |
| `--full-refresh` | Drop each source's data and state first, then load from scratch. |
| `--target` | The target to load for, as everywhere. |

```
  Ingesting into data/raw.duckdb (local · duckdb)

  ✓ exchange_rates   rates: 90 new rows, 2,580 in all · 1.2 s

  Ready. Run ml build to use the new data.
```

How a run stays safe:

- **One command at a time.** `ml ingest`, `ml build` and `ml run` hold the project lock
  (`data/.lock`); a second one stops at once and says who holds it.
- **All or nothing** (DuckDB). Every source runs into this run's own copy of `data/raw.duckdb`
  (`data/building/raw-<pid>/`), and the copy replaces the file only when every source passed. A
  source that fails, raises, or calls `sys.exit()` changes nothing:

  ```
    ✗ exchange_rates   the API answered 503 Service Unavailable (api.frankfurter.dev)

    Nothing was changed: data/raw.duckdb still has the data from 17 Dec, 16:31.
  ```

  On Snowflake each source is all or nothing on its own (see [below](#dev-schemas-on-snowflake)):
  a failing source changes nothing, and sources that passed before it keep their new rows.
- **The raw store is the only state.** dlt's working folder, `data/dlt/pipelines/<source>`, is
  deleted before each run (a kept folder can make dlt skip days for good), so a laptop run and a
  fresh cloud run behave the same.
- **dlt runs in a child process**, with its telemetry turned off and its working files under
  `data/`. Nothing is written to `~/.dlt`. The child ends as soon as `ml ingest` does, however it
  ends (Ctrl+C, a job's timeout, a closed terminal), and a thread a source leaves running never
  keeps it waiting. A source that raises shows the last 15 lines of its output (what it printed,
  then where it failed); URLs in messages keep their host and path, never their query string,
  where API keys travel.
- **"New rows"** are rows a table didn't have: a `merge` that rewrites rows adds none.

| Problem | What ml says (exit 1) |
|---|---|
| No `ingestion/` | `No ingestion/ folder. Add one with a dlt source, like ingestion/my_api.py. See docs/ingestion.md.` |
| Unknown source | `No source named exchange_rate in ingestion/. Did you mean exchange_rates?` |
| Missing secret | `exchange_rates needs api_key. Set SOURCES__EXCHANGE_RATES__API_KEY, or add it to .dlt/secrets.toml.` |
| Missing setting | `regional needs region. Set SOURCES__REGIONAL__REGION, or add it to .dlt/config.toml.` |
| The source raises | `ingestion/exchange_rates.py failed: KeyError: 'rates'`, then the last 15 lines of its output |
| Another command holds the project | `ml build is running in this project (since 11:42:07, pid 4123). Try again when it finishes.` |
| Snowflake without the extra | `Snowflake targets need the snowflake extra. Re-run the installer with ML_EXTRAS=snowflake.` |

## Settings and data checks: `ingestion/<source>.yml`

Each source may have a settings file next to it. Every key is optional; a mistake names the file
and the line.

```yaml
# ingestion/exchange_rates.yml
version: 1
start: -400d          # the history floor: where the very first load starts (a date, or -<n>d)
lookback: 3d          # re-read the last 3 days on every load; rows with the same key are replaced
schema: evolve        # evolve (the default) or freeze: refuse new tables, new columns, changed types
freshness:            # checked after each load, and by ml freshness
  column: date        # a date or timestamp column, or loaded_at (when ml loaded the rows)
  warn_after: 4d
  error_after: 7d
checks:               # run on the new data before it replaces the old
  - table: rates
    not_null: [date, base, quote, rate]
  - table: rates
    unique: [date, quote]
  - table: rates
    accepted_values: {column: base, values: [USD]}
  - table: rates
    range: {column: rate, min: 0}
  - table: rates
    min_new_rows: 1
    severity: warn    # weekends and holidays bring no new rows
```

| Check | Value | Fails when |
|---|---|---|
| `not_null` | a list of columns | a row has a null in one of them |
| `unique` | a list of columns (one key) | a key appears twice |
| `accepted_values` | `{column, values}` | a value isn't in the list |
| `range` | `{column, min, max}` (either; inclusive) | a value is outside |
| `min_rows` | a number | the table has fewer rows after the load |
| `min_new_rows` | a number | this load added fewer rows |
| `relationship` | `{column, to: <source>.<table>.<column>}` | a non-null value is missing from that raw table |
| `expression` | one SQL condition | a row for which it isn't true |

Each check may also have a `name` and a `severity` (`error`, the default, or `warn`). Checks run on
the new data before it replaces the old: an error fails the source and nothing changes; a warning
is printed under the source (`! rates: 0 new rows (min_new_rows 1)`) and recorded in `build.json`; in
a job, the step's `step_finished` event carries it in `warnings` (see [jobs](jobs.md)).
The row checks (`not_null`, `accepted_values`, `range`, `relationship`, `expression`) judge the rows
this load wrote, so an old row a warning let through doesn't fail every later load; `unique` and
`min_rows` judge the whole table. A table with no rows passes the row checks. In `values`, quote
`yes`, `no`, `on`, `off`, `true` and `false` (YAML reads them as true or false): `values: ['NO']`.
A check whose SQL fails, a misspelled column in an `expression` say, names its line.

```
  ✗ exchange_rates   check failed: rates.rate has 2 rows below 0 (range, ingestion/exchange_rates.yml, line 18)

  Nothing was changed: data/raw.duckdb still has the data from 17 Dec, 16:31.
```

- **`start`** applies only to a source's very first load, the one that finds no cursor position
  yet (a backfill leaves none, so it doesn't count), or a `--full-refresh`. Later, a note says so
  once, and `ml ingest SOURCE --start DATE` loads older days.
- **`lookback`** (1 hour to 90 days; whole days for a date cursor) re-reads that window on every
  load, so restated rows replace the old ones. It needs `merge` with a primary key and a date or
  timestamp cursor (a numeric cursor can't look back). `--lookback 7d` does it for one run.
- **`schema: freeze`** refuses a new table, a new column or a changed type once the source has
  data; the first load creates the tables. A refused load fails with one line:
  `schema: freeze refused a new column source in rates. Allow it with schema: evolve for one load,
  then freeze again.`
- **`freshness`**, after a load, warns when the newest row is older than `warn_after` or
  `error_after`; `ml freshness` is the command that fails a job on stale data. `ml build` writes it
  into the generated `_sources.yml`, as dbt's `freshness`.

## Backfills: `ml ingest SOURCE --start DATE [--end DATE]`

```
  Backfilling exchange_rates, 1 Jan – 30 Jun 2025 (local · duckdb)

  ✓ exchange_rates   rates: 3,720 rows loaded · checks: 5 passed · 4.2 s
    The incremental state didn't move: the next ml ingest continues from 18 Dec.

  Ready. Run ml build to use the new data.
```

One source at a time; `--end` defaults to today; both days are included; at most 3,660 days. The
daily loads carry on where they were: ml gives each resource a cursor bounded to the range, and dlt
doesn't move its state for a bounded load. Copy and swap and the checks apply as for every ingest.

A source can be backfilled when every resource loads by a date or timestamp cursor declared as a
parameter (`def rates(day=dlt.sources.incremental("date", initial_value="2025-01-01"))`) and merges
on a primary key, so a day loaded twice replaces its rows. The `initial_value` shows how the
cursor's values are written: ml writes the range's bounds the same way (a date, or a timestamp in
the same layout and offset, from midnight in the project's time zone), and includes both days
whatever `range_start` or `range_end` the resource declares. A transformer loads for its parent's
rows, so it needs only the merge key. A source reads the range from its cursor: the template's
`exchange_rates.py` sends `to=` to the API when `day.end_value` is set.

| Problem | What ml says (exit 1) |
|---|---|
| an append resource | `exchange_rates.rates appends rows, so a backfill could load days twice. Give it a primary_key and write_disposition="merge".` |
| a replace resource | `exchange_rates.rates replaces all its rows on each load. Use ml ingest exchange_rates --full-refresh instead.` |
| no cursor parameter | `exchange_rates.rates has no incremental cursor ml can set. Declare it as a parameter, like def rates(day=dlt.sources.incremental("date")). See docs/ingestion.md.` |
| a numeric cursor | `exchange_rates.rates counts with a number, so --start and --end, which are dates, don't apply.` |
| no `initial_value` | `exchange_rates.rates's cursor date has no initial_value, so ml can't tell how its days are written. Give it one, like initial_value="2025-01-01".` |
| an `initial_value` ml can't read | `exchange_rates.rates's cursor date has no type ml can tell, so its days can't be set. Give it a date or timestamp initial_value, like initial_value="2025-01-01".` |
| several sources | `--start backfills one source at a time. Name one, like ml ingest exchange_rates --start 2025-01-01.` |

## Trying a source: `ml ingest SOURCE --dev`

```
  Trying exchange_rates in data/dev/raw.duckdb (nothing else changes)

  ✓ exchange_rates   rates: 2,580 rows · checks: 5 passed · 1.6 s

    rates   date (date) · rate (double) · base (text) · quote (text)
            2026-12-18   0.9512   USD   EUR
            2026-12-18   0.7891   USD   GBP
            … 2,578 more rows

  Inspect data/dev/raw.duckdb with DuckDB; the next --dev run replaces it.
```

A fresh `data/dev/raw.duckdb` each time, with no state carried; the raw store and the builds are
untouched. On Snowflake the trial loads into a transient schema `<SCHEMA>_RAW_<SOURCE>__ML_DEV`,
dropped at the end unless `--keep`. `--dev` isn't allowed in `jobs.yml`.

## Dev schemas on Snowflake

On Snowflake, `ml ingest` prints the target's line under its heading, as `ml run` and `ml check` do:
the database and schema, the identity, and where each setting came from (`Target snowflake ·
ANALYTICS.ML_DEV as ML_READER (…)`, see [targets](targets.md)).

Two settings of a Snowflake target in `ml.yml`, which apply only when the schema comes from
`ml.yml` (any `SNOWFLAKE_SCHEMA` turns them off, so they never reach a cloud environment):

| Setting | Effect |
|---|---|
| `schema_suffix: user` | `ML_DEV` becomes `ML_DEV_<USER>` (`ML_USER`, else your login, upper case): raw schemas follow, `ML_DEV_FRANK_RAW_<SOURCE>`. |
| `raw_from: ML_PROD` | This target reads ingested sources from `ML_PROD_RAW_<SOURCE>` (the generated `_sources.yml` names them), read-only; `ml ingest` refuses except with `--dev`: `This target reads raw data from ML_PROD (raw_from in ml.yml), so ml ingest would change another environment's data. Ingest there, or try the source with --dev.` |

**All or nothing on Snowflake.** With the target's `atomic` on (the default, as for builds; see
[snowflake.md](snowflake.md#all-or-nothing-builds)), each source loads a clone of its raw schema:
`ML_DEV_RAW_EXCHANGE_RATES__ML_I<id>`, or an empty schema on the first load, with the raw schema's
grants. dlt's state travels inside the clone, the checks run there, and the clone is swapped in
only when they pass, with one line under the source:

```
  ✓ exchange_rates   rates: 30 new rows, 8,461 in all · checks: 5 passed · 4.2 s
    · swapped in ML_DEV_RAW_EXCHANGE_RATES · 0.3 s
```

Any failure drops the clone, so the raw schema never changed; sources that passed before the
failing one were swapped in already and keep their new rows. The builder role must own the raw
schemas (Snowflake swaps only schemas the role owns): `ml ingest` says which `grant ownership`
to run, or set `atomic: false`. A clone left by an ingest that crashed is dropped by a later one
after a day. If the swap's reply is lost and can't be checked, the source's line says the raw
schema `may or may not have the new rows`: run `ml ingest` again, and the source loads from
wherever its data now is.

With `atomic: false` (or `SNOWFLAKE_ATOMIC=false`) dlt loads in place, so the checks run after the
load, and a failed check says the new rows stayed: `The new rows are already in
ML_DEV_RAW_EXCHANGE_RATES because atomic is off; fix the source and ingest again.`

## What builds record

`build.json` and `bundle.json` list each source with `sample`, `loaded_at` and its tables' rows,
and what its last load recorded: `backfill` (whether it can be backfilled), `lookback_days`,
`checks` (`passed`, `warned`, `warnings`) and `freshness` (`column`, `newest`, `warn_after`,
`error_after`). The cloud's Sources tab shows them.

## Other kinds of sources (for ml's extensions)

A module may add a kind of source besides `ingestion/<source>.py` (lake sources do):
`ingest.register_source_kind(kind, find, make)`, where `find(project)` lists the kind's sources
without importing anything heavy, and `make(project, source, settings, credentials, limits)` builds
the dlt source inside `ml ingest`'s child process. `ingest_settings.register_keys(keys, parse,
check)` adds keys to `ingestion/<source>.yml`. A registering module registers when imported, and
`ml ingest`'s child imports it again before making sources. `rawstore.describe_tables(project,
target, stats, limits)` describes the raw tables, read-only, at build (columns, types, dlt's
primary keys, rows and approximate distinct and null counts). It reads every schema in
`data/raw.duckdb`, including those of sources whose files are gone; on Snowflake it returns an
empty list for now.

## Samples and the first offline build

A source may ship an offline sample: `ingestion/samples/<source>/<table>.csv`, one file per table,
named after the table, with a header row. DuckDB's CSV reader loads it; ISO dates are read as
dates. Give the sample the live table's columns, so your models work on both.

Before the pipeline step, `ml build` checks every source:

| The source | What `ml build` does |
|---|---|
| has data in the raw store | nothing |
| has no data, and has a sample (DuckDB) | loads the sample into a copy of the raw store, records it in `raw._ml.samples`, swaps the copy in, and says so |
| has no data and no sample, or the target is Snowflake | stops: `exchange_rates has no data yet. Run ml ingest exchange_rates first (it needs the network).` |

```
  · exchange_rates has no data yet, so this build uses its offline sample.
    Run ml ingest for the European Central Bank's latest rates.
```

The first live `ml ingest` of a source drops its sample first, so sample and live data never mix:

```
  ✓ exchange_rates   rates: 2,580 rows, replacing the offline sample · 1.6 s
```

`build.json` and `bundle.json` list each source with `sample`, `loaded_at` and its tables' rows;
the dashboards and metrics that read a source still on its sample say so on the page, with what to
run to load the real data; the others don't.

## In the cloud

- **DuckDB environments:** the runner downloads the environment's `raw.duckdb` into `data/` before
  a job, and uploads it after a job in which an `ml ingest` step passed. One job runs at a time per
  environment. A first run with no raw file builds on the samples.
- **Snowflake environments:** nothing to carry: raw data and dlt's state live in the
  environment's schemas.
- **Secrets for sources** are an environment's extra secrets, passed as `SOURCES__…` variables.

The template's `jobs.yml` runs `ml ingest` then `ml build` every weekday after the ECB publishes.

## The demo source: daily exchange rates

`ingestion/exchange_rates.py` reads the European Central Bank's daily reference rates through
[Frankfurter](https://frankfurter.dev) (`GET https://api.frankfurter.dev/v2/providers/ecb/rates?base=USD&from=<day>`):
no key, free for commercial use, 30 currencies with the US dollar at 1.0, business days only, final
once published. The first run loads the last 400 days; each later run asks only for the days after
the last one it has. The range is left open, so the API's cache ends at midnight UTC.

**Attribution** (the ECB's terms ask that it be cited, and that changes be stated):

> Exchange rates: European Central Bank reference rates via Frankfurter (frankfurter.dev), rebased
> to US dollars by ml. Weekends and holidays use the previous business day.

The sample (`samples/exchange_rates/rates.csv`) holds real ECB rates for EUR, GBP, JPY, CAD, AUD and
USD, so the first build works offline.

The models that use it (in `pipeline/`, portable SQL with dbt's own cross-database macros):

| File | Holds |
|---|---|
| `seeds/currencies.csv` | `code,name`: the currencies the ECB publishes, and the US dollar |
| `models/currencies/dim_currencies.sql` | `code, name`, the `currency` entity |
| `models/currencies/fct_exchange_rates.sql` | one row per calendar day and currency: the latest rate on or before the day, carried forward with no limit (weekends, holidays, and after the last rate) |
| `models/currencies/fct_revenue_by_currency.sql` | revenue converted into every currency, one row per day, channel and currency; US dollars at 1 on every day, so they always equal `revenue` |
| `models/currencies/currencies.yml` | the semantic models and the metrics `revenue_converted` and `exchange_rate` |

`currency__code` (label "Currency") filters both metrics at once. Adding amounts across currencies
makes no sense, so each metric keeps exactly one: `revenue_converted` is in the currency picked, else
US dollars (where it equals `revenue`), and `exchange_rate` is units per US dollar of the currency
picked, else euros. They are on the Metrics page under Currencies.
