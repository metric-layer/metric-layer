# Targets

A target is a place a project builds into and serves from. Every project has
`local`, the DuckDB file under `warehouse:` in `ml.yml`. Others go under `targets:`:
another DuckDB file, or a Snowflake schema ([snowflake.md](snowflake.md)).

```yaml
warehouse:                      # the target called "local"
  type: duckdb
  path: data/warehouse.duckdb

targets:
  ci:
    type: duckdb                # builds data/targets/ci/warehouse.duckdb
  snowflake:
    type: snowflake
    account: acme-analytics
    database: ANALYTICS
    schema: ML_DEV
    warehouse: ML_WH
    role: ML_BUILDER
    user: ML_BUILD_SVC

target: local                   # the default; optional
```

Target names use lowercase letters, digits, `_` and `-`; `local` is taken.

A DuckDB target can also set `threads`, `extensions` and `settings`, which dbt gets, and two keys
`ml init` writes for a dbt project you already had: `sources_from`, your own DuckDB file, which ml
only reads, and `profile`, the rest of your dbt profile ([dbt.md](dbt.md)).

## Choosing one

Every command that builds or serves takes `--target NAME` (`build`, `bundle`,
`ingest`, `run`, `query`, `dev`, `mcp`, `check` and `targets`). Without it, ml uses
`ML_TARGET`, then `target:` in `ml.yml`, then `local`.

`--target snowflake` works even when `ml.yml` has no `snowflake` entry: the
`SNOWFLAKE_*` variables alone configure it. Any other unknown name is an error:
`No target named prod in ml.yml. Targets: local, snowflake.`

Each target builds into a folder of its own: `data/` for `local`,
`data/targets/<name>/` for the others. The folder holds the built metrics
(`semantic_manifest.json`) and `build.json`, which `ml dev`, `ml query`, `ml mcp` and
`ml bundle` read, so building one target never changes what another serves.

## Where each setting comes from

For a Snowflake target, each setting is read from the variable
`SNOWFLAKE_<SETTING>` first (for example `SNOWFLAKE_SCHEMA`), then from `ml.yml`, then
from its default. **The environment wins.** That is how a cloud environment, or a
pull request's build, points the same repo at its own schema and credentials
without touching the repo. Secrets come only from the environment; writing one in
`ml.yml` is an error.

Overrides are never silent. Commands that use a Snowflake target say where they
build or read, as whom, and where the settings came from:

```
  Target snowflake · ANALYTICS.ML_PROD as ML_BUILD_SVC, all or nothing (schema from SNOWFLAKE_SCHEMA, the rest from ml.yml)
```

`all or nothing` is how `ml build` and `ml ingest` write there: into copies of the
schemas, swapped in when every step passed ([snowflake.md](snowflake.md#all-or-nothing-builds)),
or `in place (atomic: false)`. The commands that serve (`ml dev`, `ml query`, `ml mcp`,
`ml check`) read as the reader identity, so their line names the reader and no mode.

## `ml targets`

`ml targets` lists every target with its resolved settings and where each came
from. Secrets show only as `set` or `missing`, and nothing signs in. For the
`ml.yml` above, with a token and a reader in placeholder variables and
`SNOWFLAKE_SCHEMA=ML_PR_12` (a pull request's schema, say):

```
  Targets of demo · default local (ml.yml)

  ✓ local · duckdb  (default)
      path         data/warehouse.duckdb  ml.yml
      predictions  predictions

  ✓ ci · duckdb
      path         data/targets/ci/warehouse.duckdb  default
      predictions  predictions

  ✓ snowflake · snowflake
      account            acme-analytics                              ml.yml
      user               ML_BUILD_SVC                                ml.yml
      role               ML_BUILDER                                  ml.yml
      warehouse          ML_WH                                       ml.yml
      database           ANALYTICS                                   ml.yml
      schema             ML_PR_12                                    SNOWFLAKE_SCHEMA
      authenticator      pat                                         SNOWFLAKE_AUTHENTICATOR
      threads            8                                           default
      statement_timeout  300                                         default
      pool               4                                           default
      atomic             true (builds copy, then swap in)            default
      keep_previous      true (keeps <schema>__ML_PREV)              default
      timezone           America/Los_Angeles                         the project's zone
      query_tag          ml                                          default
      token              set                                         SNOWFLAKE_TOKEN
      predictions        ANALYTICS.ML_PR_12_PREDICTIONS
      reader             ML_READ_SVC as ML_READER · pat · token set  SNOWFLAKE_READER_*
      Target snowflake · ANALYTICS.ML_PR_12 as ML_BUILD_SVC, all or nothing (schema from SNOWFLAKE_SCHEMA, the rest from ml.yml)

  Build one with ml build --target NAME. Secrets show only as set or missing.
```

A target that can't be used yet gets a `✗` and the reason, for example
`Snowflake needs SNOWFLAKE_USER and SNOWFLAKE_PRIVATE_KEY_PATH (or SNOWFLAKE_PRIVATE_KEY).`
`ml targets` still exits 0: it only reports.

- `--target NAME` shows one target (an unknown name is an error, exit 1).
- `--json` prints the same as JSON on stdout, and nothing else there: per target its
  `settings` (each with `value` and `from`), `secrets` (`set` or `missing`, with the
  variable), `builder` and `reader`, `predictions_schema`, `line`, `problems` and
  `ok`.

`snowflake` is listed when `ml.yml` names it or when a `SNOWFLAKE_*` setting variable
is set, and the default target always is, so `ML_TARGET=snowflake` with nothing set
yet lists everything Snowflake still needs. The `timezone` and `query_tag` rows are
what the target's sessions use: the project's zone and `ml`, unless
`SNOWFLAKE_TIMEZONE` or `SNOWFLAKE_QUERY_TAG` says otherwise. `atomic` and `keep_previous`
are the settings of all-or-nothing builds (`SNOWFLAKE_ATOMIC` and `SNOWFLAKE_KEEP_PREVIOUS`
win over `ml.yml`): each row says what its value does. The `reader` row adds
the reader's own when `SNOWFLAKE_READER_TIMEZONE` or `SNOWFLAKE_READER_QUERY_TAG` is
set. A value every session would refuse (a zone that doesn't exist, a tag with
template text) is a `✗` with the reason.

## Predictions, per environment

Predictions are tables that `ml build` writes and dbt reads as the source
`predictions`.

| Target | Schema | The generated dbt source says |
|---|---|---|
| DuckDB | `predictions` | `schema: predictions` |
| Snowflake | `<SCHEMA>_PREDICTIONS`, for example `ML_DEV_PREDICTIONS` | `schema: "{{ target.schema }}_predictions"` |

So two Snowflake environments in one database never share prediction tables. The
schema in `ml.yml` (or `SNOWFLAKE_SCHEMA`) must be a Snowflake name that needs no
quotes (letters, digits, `_` and `$`), since `_PREDICTIONS` is added to it.
Ingested data follows the same rule: `<SCHEMA>_RAW_<SOURCE>` on Snowflake, the
`raw` file's schema `<source>` on DuckDB.

## A schema of your own: `schema_suffix` and `raw_from`

Two more settings of a Snowflake target in `ml.yml` let each person build into their
own schema while reading production's ingested data, instead of loading every API
again:

```yaml
targets:
  dev:
    type: snowflake
    database: ANALYTICS
    schema: ML_DEV
    schema_suffix: user         # ML_DEV becomes ML_DEV_<YOU>
    raw_from: ML_PROD           # read ML_PROD_RAW_<SOURCE>, read-only
```

- `schema_suffix: user` adds `_` and your name to the schema: `ML_USER` if it is set,
  else the computer's login, in upper case, other characters as `_`, at most 32. The
  predictions, raw, snapshot and export schemas follow (`ML_DEV_FRANK_PREDICTIONS`).
- `raw_from: ML_PROD` makes the target read ingested sources from `ML_PROD_RAW_<SOURCE>`
  ([ingestion.md](ingestion.md)).

Both apply only while the schema comes from `ml.yml`: any `SNOWFLAKE_SCHEMA` turns them
off, and the cloud always sets it. `ml targets` shows them (with `ML_USER=frank`):

```
      schema             ML_DEV_FRANK                                  ml.yml ML_DEV + your user name
      schema_suffix      user                                          ml.yml
      raw_from           ML_PROD                                       ml.yml
      predictions        ANALYTICS.ML_DEV_FRANK_PREDICTIONS
      Target dev · ANALYTICS.ML_DEV_FRANK as ML_BUILD_SVC, all or nothing (all from ml.yml)
```

With `SNOWFLAKE_SCHEMA` set, both rows say `(off: SNOWFLAKE_SCHEMA is set)`.
