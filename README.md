<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/metric-layer/metric-layer/main/docs/brand/mark-on-dark.svg">
  <img alt="Metric Layer" src="https://raw.githubusercontent.com/metric-layer/metric-layer/main/docs/brand/mark-on-light.svg" width="72" height="72">
</picture>

# ml

One local data project: a dbt pipeline, metrics, predictions made from those metrics, and dashboards written as short files. Everything runs on your machine on DuckDB. Open source, Apache 2.0.

> **Status: early MVP.** It works end to end on sample data. The plan and what's left are in [docs/mvp.md](https://github.com/metric-layer/metric-layer/blob/main/docs/mvp.md).

## Try it

```bash
curl -LsSf https://metric-layer.github.io/install.sh | sh   # installs the ml command
ml demo --open               # My Business, a sample project: made, built and opened in your browser
```

`ml demo --open` is three commands in one: `ml demo` makes the project in `demo/`, and there `ml build` builds
it and `ml dev` serves it on http://localhost:4000.

The first line is for macOS and Linux; on Windows, see [docs/windows.md](https://github.com/metric-layer/metric-layer/blob/main/docs/windows.md).

## Start your own

```bash
ml init my-company           # a new project with no data in it
```

Its README takes you from there to your first metric and dashboard, in four small files.

**Already have a dbt project?** Run `ml init --dashboards` in its folder, then `ml build` and `ml dev`, to see your own metrics. It adds `ml.yml` beside your project and changes none of your files. It works with DuckDB, and with Snowflake, which hasn't been tried on a real account yet: [docs/dbt.md](https://github.com/metric-layer/metric-layer/blob/main/docs/dbt.md).

## What the demo shows

`ml demo` creates a project with the made-up numbers of a small app business: its traffic, marketing cost,
customers and payments since it launched, and the metrics you'd ask about first (sales, revenue, CPA,
conversion rate, churn and lifetime value). `ml build` runs it in three steps:

1. **Pipeline**: the sample data, models and metrics in `pipeline/`.
2. **Predictions**: each prediction in `predictions/predictions.yml` reads its metric, stores what it predicts and becomes a metric too.
3. **Check**: every metric runs and every dashboard names real metrics.

It builds into a new DuckDB file and moves it into place only if every step passes, so `ml dev` can keep running during a build. `ml build --bundle DIR` then copies what another machine needs to serve the project into `DIR`: the warehouse, the metrics, the dashboards and a `bundle.json` listing them.

```bash
ml query sales revenue cpa --by channel__name
ml query sales predicted_sales --grain week --dates last_90_days_and_next_30_days
ml query aov --by customer__plan --sql      # show the SQL instead
```

In zsh, ml can suggest as you type: its commands, your metrics, the dimensions that work for them and the dates. Add this line to `~/.zshrc` and open a new terminal:

```bash
source <(ml completion zsh)
```

## A project

```
my-project/
  ml.yml          the warehouse, and where each part lives
  pipeline/       the dbt project; each table has its metrics beside it, in models/marts/
  predictions/    predictions.yml: metrics to predict
  dashboards/     one YAML file per dashboard
  data/           the DuckDB warehouse ml build makes; not committed
```

Everything asks for metrics by name through one engine (MetricFlow, compiled in process), so a dashboard, a forecast and `ml query` always agree.

A prediction is one entry, and it becomes a metric like any other:

```yaml
version: 1
predictions:
  predicted_sales:
    metric: sales            # read through the semantic layer
    by: [channel]            # one series per channel
    grain: day
    horizon: 92              # days ahead
    holdout: 14              # recent days also predicted, to show accuracy
    method: recent_weekday_average  # or weekday_average, recent_average, or your own file: my_forecast.py
```

`ml build` writes the dbt files for it, reads `sales` per channel and day, runs the method, stores the result and builds the metric `predicted_sales`. It is joined to `channel`, so every channel dimension applies to it, and it adds up to weeks and months like the actuals. Your own method is a file in `predictions/` with `def predict(history, periods)` that returns a pandas DataFrame. Predictions are stored in the warehouse schema `predictions`, and the generated dbt model `fct_predicted_sales` puts each one on the semantic layer.

For anything that isn't a prediction, a function marked `@model(output="name")` in `predictions/<folder>/model.py` can read metrics with `query()` and return any table. It is stored next to the predictions, and dbt models read it as `source('predictions', 'name')` without declaring that source. The demo has one: `predictions/customer_ltv/model.py` learns which customers stay, and `models/marts/fct_customer_ltv` makes its answer the metric `predicted_ltv`. Such a file can use the libraries that come with `ml`, pandas and numpy among them.

A dashboard looks like this:

```yaml
version: 2
title: Company Overview
filters: [channel__name, channel__medium]
dates: last_90_days_and_next_30_days    # what happened, and how far ahead forecasts show
blocks:
  - stat: sales
  - line: [sales, predicted_sales]
  - table: [sales, revenue, visits, conversion_rate, cpa]
    by: channel__name
```

Blocks are `stat`, `line`, `table` and `bar`. Filters are dimensions people pick values from, never free text.

## Dashboards from AI

`ml mcp` lets an AI client read your metrics and save dashboards, through the same engine and checks as everything else. For Claude Code, run this in the project folder:

```bash
claude mcp add ml -- ml mcp        # add --scope project to share it with your team in .mcp.json
```

Then ask for something like "a dashboard of conversion rate by channel and medium". The server has six tools: `list_metrics`, `list_dimensions`, `query_metrics`, `list_dashboards`, `get_dashboard` and `save_dashboard`. The AI asks for metrics by name and picks filter values that exist in the data; it never writes SQL. `save_dashboard` checks a dashboard before writing it to `dashboards/`, and a mistake comes back with its line, so the AI can fix it.

## Working on ml

```bash
uv sync
uv run pytest -n auto   # builds sample projects and checks them end to end, a process per core
uv run pytest -m timed  # the few tests with a tight time limit, which need the computer to themselves
```

| Module | Does |
|---|---|
| `cli.py` | the `ml` command |
| `scaffold.py` | `ml demo`, from `template/`, and the new project `ml init` starts, from `template_new/` |
| `init.py` | `ml init`: a new project, or ml beside a dbt project you already have |
| `dbtprofile.py`, `existing.py` | reading that project's `profiles.yml`, and what its builds need |
| `build.py` | `ml build`: the pipeline, the predictions, the checks, then the file swap |
| `dbt.py` | runs the dbt installed with ml, in its own process |
| `engine.py` | compiles metrics with MetricFlow and runs them on DuckDB; locked, it reads no files |
| `predictions.py` | `predictions/predictions.yml`: the dbt files, the run, the held-out error |
| `methods.py` | the built-in prediction methods |
| `models.py` | `@model`, `query()`, and running models during a build |
| `dashboards.py` | reads and checks dashboard files, with line numbers |
| `devserver/` + `web/` | `ml dev`: a small local server (Starlette) and one page of plain ES modules in a shadow root, no Node |
| `dashboard_api.py` | the page's API as plain functions, and its route table, which the hosted service serves too |
| `tools.py` | the six AI tools as plain functions, the dashboard store, and the filter checks `ml dev` shares |
| `mcp_server.py` | `ml mcp`: the tools as an MCP server over stdio |
| `bundle.py` | `ml build --bundle`: the built files in one folder, for a server elsewhere |

Needs Python 3.11 to 3.14. Uses dbt Core 1.12, dbt-duckdb, MetricFlow, DuckDB and the MCP Python SDK.
