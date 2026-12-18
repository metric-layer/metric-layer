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
  predictions/    predictions.yml, and model folders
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
  eng --> pred["Predictions"]
  pred -->|"predictions table"| dbt
```

The loop is the point, and one entry in `predictions/predictions.yml` declares all of it: the
metric to predict, the entities to predict for, the grain and the horizon. `ml build`
reads the metric through the engine, runs the method, stores the table, and writes the
dbt files that make the prediction a metric like any other, joined to those entities. Models never
contain their own version of a metric, so a forecast and a dashboard cannot disagree
about what `gross_adds` means.

`ml build` runs in three steps: **pipeline** (every dbt model that doesn't read a
prediction), **predictions** (each prediction writes its table, then dbt builds the
models that read it, which makes it a metric) and **check** (every metric and dashboard).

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
5. **Order of dbt and predictions:** prediction tables are dbt sources. Build runs every
   dbt model that doesn't read them, then the predictions, then the rest.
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
17. **SQL from others** (added with the AI tools): metric and dimension definitions are
    SQL that runs on every query. A server that runs someone else's project opens the
    engine locked: read-only, with DuckDB's external access off, so that SQL can't read
    files or load extensions.
18. **`ml` means only the tool** (2026-12-18): the project folder for predictions and
    `@model` functions is `predictions/`, not `ml/`, next to `ml.yml`, the tool's config.
    Their tables go in the warehouse schema `predictions`, which `ml build` declares as
    the dbt source `predictions`. The generated model for a prediction is `fct_<name>`,
    like the template's `fct_marketing`. The PyPI name `metric-layer` was free on
    2026-12-18 (decision 16).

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

1. **AI dashboards.** *Done:* `ml mcp` serves six tools to Claude: list metrics and
   their dimensions, query metrics, and list, read and save dashboards. Saving checks a
   dashboard first and returns any mistake with its line. The tools are plain functions
   in `tools.py` over a dashboard store that can be swapped, so a hosted version can
   keep the dashboards AI makes in a database, in the same format as the files.
2. **Snowflake, scheduled jobs and ingestion.** Nothing outside the warehouse setting
   assumes DuckDB, and MetricFlow already writes Snowflake SQL.
3. **A hosted version.** *Ready in this package:* `ml build --bundle DIR` gathers what a
   build made for upload, `Workspace.for_bundle` opens it, and the engine's locked mode
   (decision 17) serves it. Still to do: the service itself, its login, and an AI chat
   that uses the same tools.

Not in the MVP: login, Snowflake, ingestion, scheduling and hosting. The AI tools came
right after it.
