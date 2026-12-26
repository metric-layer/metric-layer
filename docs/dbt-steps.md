# dbt's tests, freshness, snapshots and other commands

ml runs your dbt project for you in `ml build`. These commands run the rest of what dbt does,
in ways that keep a build all-or-nothing: a failed command never leaves half a build behind,
and what `ml dev` serves only changes when a build swaps in.

| Command | What it does |
|---|---|
| `ml test [--select …] [--exclude …]` | dbt's data tests and unit tests, against the current build |
| `ml build --test` | builds, then runs every test on the new build, and swaps it in only if they pass |
| `ml freshness [SOURCE …]` | dbt's source freshness, for the sources that set it |
| `ml snapshot [--select …] [--exclude …]` | dbt snapshots, kept with the raw data, outside builds |
| `ml dbt COMMAND [ARGS …]` | the other dbt commands ml allows (below) |
| `ml bundle --restore DIR` | makes a bundle this project's current build |

Each takes `--target NAME`, holds the project lock while it runs, and can be a step of a job
(`docs/jobs.md`). `ml test`, `ml freshness`, `ml snapshot` and `ml dbt` write
`pipeline/models/ingestion/_sources.yml` from what the raw store holds before dbt reads the
project, as `ml build` does, so they work after `ml ingest` and before the first build.

## Tests

```
$ ml test

  Testing my-project (local · duckdb), the build from 18 Dec, 11:40

  ✓ 24 tests passed
  ! 1 warning   unique_fct_marketing_marketing_id: 3 duplicate rows
  ✗ 1 failed    not_null_dim_brands_name: 2 rows

  1 test failed. Nothing was changed.
```

`ml test` runs against the current build without building. On DuckDB it works on a copy,
`data/building/test/warehouse.duckdb`, with the raw store attached read-only, so `ml dev` is
untouched and tests that store their failures write only into the copy, which is deleted
afterwards. On Snowflake it runs in place, as the builder, against what the warehouse holds,
so it needs no build on this computer. It exits 0 when every test passed or only warned, and
1 when one failed or couldn't run. On DuckDB without a build:
`Nothing built yet for target local. Run ml build first; ml test checks the current build.`

`ml build` runs dbt's tests as part of its pipeline step already (dbt build tests each model
it builds), so a failing test stops any build. `ml build --test` adds a step after the
check: every test runs again on the finished build, those outside a `--select` included, and
the build is swapped in only if they pass. Warnings don't stop it.

```
  ✓ 4/4  tests        24 passed, 1 warning
```

## Freshness

```
$ ml freshness

  Freshness of 3 sources (local · duckdb)

  ✓ exchange_rates.rates   newest row 18 Dec (1 day old) · warn after 4 days
  ! stripe.charges         loaded 30 hours ago · warn after 24 hours
  ✗ hubspot.deals          loaded 3 days ago · error after 2 days

  1 source is stale. Nothing was changed.
```

A source is checked when its dbt YAML sets `freshness`, with `loaded_at_field` (the newest
row's time) or `loaded_at_query` (for an ingested source, the time of dlt's last good load:
`select max(inserted_at) from raw.<source>._dlt_loads where status = 0`). It exits 1 when a
source is past its `error_after`; warnings exit 0, so a job can stop before building on stale
data:

```yaml
steps: [ml ingest, ml freshness, ml build --test]
```

An ingested source that `ml ingest` hasn't loaded yet (it has no data, or only its offline
sample) can't be fresh: it shows `✗ exchange_rates   hasn't been loaded yet`, and
`ml freshness` exits 1 with `exchange_rates hasn't been loaded yet. Run ml ingest.`

Each run writes `data/freshness.json`: `{"checked_at", "sources": [{"source", "status",
"newest", "age_seconds", "warn_after", "error_after"}]}`, with `status` `pass`, `warn` or
`error`. On DuckDB it needs no build: an empty scratch database with the raw store attached.

## Snapshots

dbt snapshots record how rows change over time. Builds never take them (each build replaces
the warehouse, so they would be lost), and `ml snapshot` keeps them with the raw data:

| Target | Where snapshots live |
|---|---|
| DuckDB | `data/raw.duckdb`, schema `main_snapshots` (the raw store each cloud run carries forward) |
| Snowflake | `<SCHEMA>_SNAPSHOTS`, which builds never replace |

A dbt project you already had (`ml init`, [dbt.md](dbt.md)) keeps its snapshots where they are: your
own `dbt snapshot` takes them, and builds read them from there.

The template's `pipeline/dbt_project.yml` puts every snapshot there:

```yaml
snapshots:
  pipeline:
    +database: "{{ 'raw' if target.type == 'duckdb' else target.database }}"
    +target_schema: "{{ var('ml_schema', target.schema) }}_snapshots"
```

`ml_schema` is the schema an all-or-nothing Snowflake build swaps into place, so builds and
`ml snapshot` name the same schema; as a `target_schema`, dbt takes the name as it is. A
snapshot leaves out its database and schema:

```yaml
snapshots:
  - name: brands_snapshot
    relation: ref('dim_brands')
    config:
      unique_key: brand_id
      strategy: check
      check_cols: all
```

A YAML snapshot's config can't call your project's macros (dbt renders it without them),
so the two lines above say the place out. A SQL snapshot's `config()` can, and two of ml's
own macros give the same place. ml writes them to `pipeline/macros/ml/` when a snapshot uses them:

```sql
{% snapshot channels_snapshot %}
{{ config(database=ml_snapshot_database(), target_schema=ml_snapshot_schema(),
          unique_key='channel_id', strategy='check', check_cols='all') }}
select * from {{ ref('dim_channels') }}
{% endsnapshot %}
```

```
$ ml snapshot

  Taking snapshots into data/raw.duckdb (local · duckdb)

  ✓ brands_snapshot    12 new versions, 3 closed · 0.8 s
```

On DuckDB, `ml snapshot` works on a copy of the raw store and swaps it in only if every
snapshot passed; a snapshot of a model reads a copy of the current build, so it needs one
(a snapshot of a source doesn't). Models may read snapshots like any source. Builds leave
out snapshots and the tests on them; `ml test` and `ml build --test` run those tests once the
snapshot is taken, and until then say
`brands_snapshot hasn't been taken yet, so its tests didn't run. Run ml snapshot.` `ml check`
and every build refuse a snapshot stored anywhere else, and a build stops when a snapshot its
models read hasn't been taken:

```
pipeline/snapshots/brands.yml, line 2
brands_snapshot is stored in main.main_snapshots, which the next ml build replaces. Store it with the raw data: leave out its database and schema; pipeline/dbt_project.yml sets them for every snapshot.
```

In a project whose `dbt_project.yml` doesn't set them, the sentence ends with the values
instead: `database "{{ 'raw' if target.type == 'duckdb' else target.database }}", target_schema
"{{ var('ml_schema', target.schema) }}_snapshots" (in a SQL snapshot's config:
database=ml_snapshot_database(), target_schema=ml_snapshot_schema()).`

```
brands_snapshot hasn't been taken yet. Run ml snapshot first.
```

The template's `pipeline/profiles.yml` has an output `snapshot`, the same as `local` except
that the raw store is writable: `ml snapshot` writes through it.

## Other dbt commands: `ml dbt`

```
ml dbt COMMAND [ARGS …] [--target NAME]
```

| Command | Takes | Runs against |
|---|---|---|
| `run-operation MACRO` | `--args JSON` (an object, at most 4 KB) | Snowflake, in place, as the builder |
| `compile` | `--select`, `--exclude` | DuckDB: a copy of the build; Snowflake: as the builder. Writes `pipeline/target/compiled/` |
| `docs generate` | — | as `compile`; writes dbt's docs site to `pipeline/target/` |
| `ls` (or `list`) | `--select`, `--exclude`, `--resource-type`, `--output json` | no connection |
| `parse` | — | no connection |
| `debug` | — | DuckDB: a copy of the build; Snowflake: as the builder |

Arguments reach dbt as separate items, never through a shell, with the same profile, target
and `--vars` as builds. dbt's own output is shown as it runs. The rest are refused, with what
to do instead:

| Command | Use instead |
|---|---|
| `run`, `build`, `seed` | `ml build`: it builds into a copy and swaps it in, so a failure changes nothing |
| `snapshot`, `test`, `source freshness` | `ml snapshot`, `ml test`, `ml freshness` |
| `deps` | `ml build` runs `dbt deps` itself when packages change |
| `retry` | `ml run --from-step`, or Rerun from step in the cloud |
| `show` | `ml query`, or the Metrics page's SQL view |
| `clone`, `init`, `clean` | not available through ml |

On DuckDB, `run-operation` is refused: it would change the warehouse outside a build, and the
next `ml build` replaces the file. Use an `on-run-end` hook in `dbt_project.yml` instead.

## dbt packages

When `pipeline/packages.yml` (or `dependencies.yml`) lists packages, `ml build` (and the
commands above) run `dbt deps` first, but only when the packages aren't installed yet or the
packages file or `package-lock.yml` changed since:

```
  · dbt deps: 2 packages (dbt_utils 1.3.0, dbt_date 0.10.1) · 3.1 s
```

It needs the network the first time; a failure stops the build and changes nothing, and the
next build runs `dbt deps` again.

## Restoring a build: `ml bundle --restore DIR`

`ml bundle --restore DIR` makes a bundle (`ml bundle DIR`) this project's current build: the
warehouse (DuckDB), the metrics, lineage, catalog and compiled React dashboards when the
bundle has them, and dbt's manifest, also as `data/state/manifest.json`, which
`ml build --select state:modified+` compares with. It checks the bundle first: every file's
sha256, that this ml can serve it, that it is a build of this project, for a target of the
same type (on Snowflake, the same account, database and schema). It swaps everything in at
once, or changes nothing.

```
  ✓ Restored the build of 18 Dec, 11:40 (metric-layer/demo@1a2b3c4) into data/.
```

The cloud's runner uses it before a job whose steps need the current build (`ml test`,
`ml snapshot`, `ml build --select` on DuckDB, `ml export`), so those jobs work in a fresh run.
