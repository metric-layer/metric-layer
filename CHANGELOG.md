# Changelog

What changed in each release of ml (the `metric-layer` package). Each release is a tag `v<version>`;
its GitHub release has its section here as the notes.

## Unreleased

### Added

- **`ml init`, for a dbt project you already have**: run it in the project's folder, then `ml build` and
  `ml dev`, and see your own metrics. It reads `dbt_project.yml` and `profiles.yml` as dbt does, writes
  `ml.yml` beside the project and changes none of its files; `--dashboards` adds a first dashboard. It
  works with DuckDB and Snowflake profiles and with both of dbt's metric formats, and says so plainly
  for a warehouse ml doesn't support. If a time spine or metrics are missing, it offers to write them.
  Snowflake has not been tried on a real account.
  ([dbt projects](https://github.com/metric-layer/metric-layer/blob/main/docs/dbt.md))
- **Builds of such a project** read its raw tables from its own DuckDB file, which ml never writes to,
  leave out a metric that doesn't work instead of failing, and give metrics a number format and
  dimensions a label when they have none.
- **`ml.yml`** takes `dbt:` (`target`, `vars`, `version_check`), and `sources_from` and `profile` under a
  DuckDB target.

### Changed

- A secret written out under a DuckDB target's `settings:` in `ml.yml` is refused, with its line, as it
  already was for Snowflake. Read it from a variable: `"{{ env_var('S3_SECRET') }}"`.
- `ml dev` notices changes in a dbt project that isn't in `pipeline/`.

## 0.2.0

The first public release, on GitHub. Install it with:
`curl -LsSf https://metric-layer.github.io/install.sh | sh` on macOS and Linux,
`powershell -ExecutionPolicy ByPass -c "irm https://metric-layer.github.io/install.ps1 | iex"` on Windows.

### Not proven yet

Snowflake and dbt Cloud support were built and tested without a real account of either.

### Added

- **Ingestion with dlt** (`ml ingest`): each file in `ingestion/` is a source that loads data from
  an API or another system into a raw store your dbt models read, so `ml build` stays offline. A
  source's settings file adds a history floor, a lookback, a schema rule, freshness and checks that
  run before new data replaces the old; `--start` and `--end` backfill a range, and `--dev` tries a
  source without touching the raw store. On DuckDB a run is all or nothing; on Snowflake, each source.
  ([ingestion](https://github.com/metric-layer/metric-layer/blob/main/docs/ingestion.md))
- **Jobs**: `jobs.yml` lists what to run and when. `ml run JOB` runs one step by step, retrying a
  failed step if the job asks (`--from-step` starts later, `--events` writes each step as JSON), and
  `ml jobs` shows each job's triggers and next runs.
  ([jobs](https://github.com/metric-layer/metric-layer/blob/main/docs/jobs.md))
- **Schedules on your computer**: `ml dev --schedule` and `ml schedule` run `jobs.yml`'s schedules,
  and the page's Jobs view shows each run with its live log.
  ([schedules](https://github.com/metric-layer/metric-layer/blob/main/docs/schedules.md))
- **The rest of dbt**: `ml test`, `ml build --test`, `ml build --select/--exclude`, `ml freshness`,
  `ml snapshot`, `ml dbt` and dbt packages, each keeping a build all or nothing; `ml bundle` packs
  the last build without rebuilding, and `ml bundle --restore` makes a bundle the current build.
  ([dbt steps](https://github.com/metric-layer/metric-layer/blob/main/docs/dbt-steps.md))
- **Targets and Snowflake**: the same project builds into and serves from another DuckDB file or a
  Snowflake schema (`--target`, `ml targets`), all or nothing, signing in as a builder that writes
  and a reader that only selects (the `snowflake` extra).
  ([Snowflake](https://github.com/metric-layer/metric-layer/blob/main/docs/snowflake.md),
  [targets](https://github.com/metric-layer/metric-layer/blob/main/docs/targets.md))
- **Parts in other repositories**: `ml.yml` can point at a dbt project, or any other part of a
  project, kept in a repository of its own; `ml sync` fetches it.
  ([parts](https://github.com/metric-layer/metric-layer/blob/main/docs/parts.md))
- **The dashboard page in `ml dev`**: a new page for dashboards, with filters that exclude values,
  take number ranges, keep or drop blanks, keep only what passes a metric condition, or switch on a
  named group of conditions. `ml query` takes the same filters (`--filter`, `--where`), and
  `--dates`, `--as-of`, `--order`, `--format` and `--output`.
  ([dashboards](https://github.com/metric-layer/metric-layer/blob/main/docs/dashboards.md),
  [filters](https://github.com/metric-layer/metric-layer/blob/main/docs/filters.md))
- **The metric catalog**: search, featured metrics, categories and models, on the Metrics and
  Models pages, in `ml metrics` (`--search`, `--tag`, `--featured`, `--category`, `--kind`) and in
  the AI tools.
  ([catalog](https://github.com/metric-layer/metric-layer/blob/main/docs/catalog.md))
- **MCP while `ml dev` runs**: `ml dev` also serves the AI tools at `http://localhost:4000/mcp`, and
  its MCP page shows what to add to Claude, with your paths, and a live log of every call.
  ([MCP](https://github.com/metric-layer/metric-layer/blob/main/docs/mcp.md))
- **Data-lake sources**: a settings file, with no Python, loads Parquet, CSV, JSON Lines, Iceberg or
  Delta from S3, Google Cloud Storage, Azure or a folder (the `lake` extra).
  ([lake](https://github.com/metric-layer/metric-layer/blob/main/docs/lake.md))
- **Relationships and new models**: the Relationships page shows how your tables join and writes the
  YAML for a link, and `ml generate` writes staging models, semantic models and marts.
  ([relationships](https://github.com/metric-layer/metric-layer/blob/main/docs/relationships.md))
- **Exports**: dbt saved queries become tables or views at every build, and `ml dev` downloads each
  as CSV. ([exports](https://github.com/metric-layer/metric-layer/blob/main/docs/exports.md))
- **Comparisons and calendars**: charts and tables compare with an earlier period, and metrics show by
  hour, minute, second or fiscal period.
  ([comparisons](https://github.com/metric-layer/metric-layer/blob/main/docs/comparisons.md),
  [calendars](https://github.com/metric-layer/metric-layer/blob/main/docs/calendars.md))
- **dbt Cloud's Semantic Layer**: a `dbt_cloud` target and `ml dbt-cloud sync` read metrics from a dbt
  Cloud environment. ([dbt Cloud](https://github.com/metric-layer/metric-layer/blob/main/docs/dbt-cloud.md))
- **`ml format`**: every YAML file ml reads in one style, comments kept.
  ([format](https://github.com/metric-layer/metric-layer/blob/main/docs/format.md))
- **Windows**: ml runs natively on Windows 10 and 11.
  ([Windows](https://github.com/metric-layer/metric-layer/blob/main/docs/windows.md))
- **Installers**: `install.sh` (macOS and Linux) and `install.ps1` (Windows) install uv if needed,
  then ml from this repository. On Windows shells (Git Bash, MSYS2, Cygwin),
  `install.sh` gives the PowerShell line.

## 0.1.0

The first version, as a tag on GitHub only: `ml setup` with sample data, `ml build` (the dbt
pipeline, predictions and checks, swapped in only when everything passes, and `--bundle`),
`ml query`, `ml dev` with dashboards from YAML files, `@model`, and `ml mcp` with six tools for AI
clients.
