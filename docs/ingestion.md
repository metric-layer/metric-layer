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

  On Snowflake dlt loads in place: sources that passed before the failing one keep their rows.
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
`ml dev` shows a banner while any source is still on its sample.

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
| `models/dim_currencies.sql` | `code, name`, the `currency` entity |
| `models/fct_exchange_rates.sql` | one row per calendar day and currency: the latest rate on or before the day, carried forward with no limit (weekends, holidays, and after the last rate) |
| `models/fct_spend_fx.sql` | ad spend converted into every currency, one row per marketing row and currency; US dollars at 1 on every day, so they always equal `spend` |
| `models/fx.yml` | the semantic models and the metrics `spend_converted` and `exchange_rate` |

`currency__code` (label "Currency") filters both metrics at once. Adding amounts across currencies
makes no sense, so each metric keeps exactly one: `spend_converted` is in the currency picked, else
US dollars (where it equals `spend`), and `exchange_rate` is units per US dollar of the currency
picked, else euros. The dashboard `dashboards/currencies.yml` shows them.
