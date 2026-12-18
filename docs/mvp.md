# MVP plan

The plan for the first version of `ml`: a standalone data project on sample data,
from install to dashboard, with no warehouse account and no Node.

Status, December 2026: the first version works end to end on the sample project. What
is still missing for the MVP is listed under [Still to do](#still-to-do).

## What the MVP does

```bash
uv tool install metric-layer   # once published; for now, from a clone: uv tool install .
ml setup my-project
cd my-project
ml build
ml dev
```

After that, a new person has sample data, a dbt pipeline, metrics, a forecast trained
on those metrics, and a dashboard showing actual against predicted. All of it is
theirs to edit.

The command is `ml`. The package has the longer name `metric-layer`, and model code
imports `metric_layer`.

## One repo or several?

**One project repo by default, with a folder for each discipline.**

```
my-project/
  ml.yml          the warehouse, and where each part lives
  pipeline/       dbt project: sample data, models, metrics
  ml/forecast/    one folder per model
  dashboards/     one file per dashboard
```

The disciplines depend on each other. Renaming a metric can break a dashboard and a
model, and in one repo a single pull request shows and tests all of it.

**Separate repos come later.** Each part in `ml.yml` is a folder today. The file
format leaves room for a part to name another git repo instead:

```yaml
# Not supported yet: a team with its own dbt repo
pipeline:
  git: github.com/acme/analytics-dbt
  branch: main
```

What unifies the parts is the metric engine, not the repo. Dashboards, models and AI
tools all ask it for metrics by name, wherever their code lives.

## How the parts connect

```mermaid
flowchart LR
  seed["Sample data"] --> dbt["dbt models"]
  dbt --> eng["Metric engine"]
  eng --> dash["Dashboards"]
  eng --> ml["ML models"]
  ml -->|"predictions table"| dbt
```

The loop is the point. A model reads metrics from the engine and returns a table. dbt
picks that table up, and its predictions become metrics like any other. Models never
contain their own version of a metric, so a forecast and a dashboard cannot disagree
about what `gross_adds` means.

`ml build` runs dbt models, then ML models, then the dbt models that read ML output,
then checks every metric and dashboard.

## Build steps

| Step | Done when | Status |
|---|---|---|
| 1. Sample project | Every metric gives the same total as its raw table | Done |
| 2. CLI: `setup`, `build`, `query`, `dev` | The commands work, with clear messages when something is missing | Done |
| 3. Dashboards from files | Editing a file changes the page on refresh, with no restart | Done, with four block types |
| 4. ML | Changing the model changes the predicted line | Done |
| 5. Release | Tests, CI and docs; works on a clean Mac and a clean Linux machine | Tests and docs done; no CI yet |

## Decisions

Settled before the build:

1. **dbt:** dbt Core 1.12, its DuckDB adapter and MetricFlow, from PyPI, in one Python
   environment. Core 1.12 reads dbt's current metrics format, the same one Fusion and dbt
   Cloud read.
2. **Model packages:** each project should get its own `pyproject.toml`, so a model can
   import packages the project adds. *Not done yet: models use the packages installed
   with `ml`.*
3. **Building while dashboards are open:** `ml build` writes a new DuckDB file and swaps
   it in at the end. `ml dev` opens the file only to run each query.
4. **No Node for users:** the dashboard page ships inside the Python package.
5. **Order of dbt and ML:** prediction tables are dbt sources. Build runs every dbt model
   that doesn't read them, then the ML models, then the rest.
6. **Sample data dates:** dates run up to today. Tests compare the engine with raw SQL
   rather than with fixed figures.
7. **Where the code lives:** one package in this repo: CLI, engine, server, page and
   project template. The template ships inside, so `ml setup` works offline.
8. **Dashboard file format:** files start with `version: 1`. Filters are dimensions to
   pick values from, never free text, because MetricFlow evaluates template expressions
   inside filter text.
9. **Number formats:** each metric says once whether it is money, a percentage or a
   count.
10. **Python names:** model code imports `metric_layer`. `query()` returns a pandas
    DataFrame.
11. **ML library in the sample:** plain pandas.
12. **Platforms:** Python 3.11 to 3.14 (dbt-duckdb 1.12 needs 3.11), macOS and Linux.
13. **dbt settings:** `profiles.yml` lives in the project; dbt's anonymous usage reporting
    is off.
14. **`ml dev`:** localhost only, port 4000 by default, no login.
15. **CI:** one job runs setup, build and query on macOS and Linux. *Not done yet.*
16. **Names:** check the PyPI name before the first release. On research clusters, `ml`
    is often already a shortcut for loading software modules.

## Still to do

- Each project's own `pyproject.toml` (decision 2).
- The CI job (decision 15).
- The product name and the PyPI check (decision 16), before the first release.
- Richer dashboard blocks:

| Block | Settings |
|---|---|
| `stat` | add a sparkline, change against the previous period, and a note |
| `stat` with a forecast | horizon and held-out error, drawn with a dashed outline |
| `line` | forecast overlay styles beyond the dashed line |
| `table` | sparkline and forecast columns, totals, sort |
| `bar` | sort and secondary labels |
| `footnote` | text, plus an automatic line naming the file, engine and build time |

## After the MVP

1. **AI dashboards.** An `ml mcp` command so Claude can list metrics, run queries and
   check dashboard files, then dashboards that AI writes and a database stores, in the
   same format as the files.
2. **Snowflake, scheduled jobs and ingestion.** Nothing outside the warehouse setting
   assumes DuckDB, and MetricFlow already writes Snowflake SQL.
3. **A hosted version.**

Not in the MVP: login, AI, Snowflake, ingestion, scheduling and hosting.
