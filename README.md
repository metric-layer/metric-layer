# ml

One local data project: a dbt pipeline, metrics, ML models that read those metrics, and dashboards written as short files. Everything runs on your machine on DuckDB. Open source, Apache 2.0.

> **Status: early MVP.** It works end to end on sample data. Nothing is published to PyPI yet, so install it from GitHub. The plan and what's left are in [docs/mvp.md](docs/mvp.md).

## Try it

```bash
uv tool install git+https://github.com/metric-layer/metric-layer   # installs the ml command
ml setup my-project
cd my-project
ml build
ml dev                       # http://localhost:4000
```

`ml setup` creates a project with sample marketing data for five brands. `ml build` runs it in four steps:

1. **dbt models**: the sample data, models and metrics in `pipeline/`.
2. **ML models**: each `ml/<name>/model.py` reads metrics and returns a table.
3. **dbt models that read ML output**: the forecast becomes a metric too.
4. **Check**: every metric runs and every dashboard names real metrics.

It builds into a new DuckDB file and moves it into place only if every step passes, so `ml dev` can keep running during a build.

```bash
ml query gross_adds spend cpa --by brand__name
ml query gross_adds predicted_gross_adds --grain week --last 60
ml query cpa --by channel__group_name --sql      # show the SQL instead
```

## A project

```
my-project/
  ml.yml          the warehouse, and where each part lives
  pipeline/       the dbt project; metrics are in models/metrics.yml
  ml/forecast/    a model: reads metrics, writes ml.gross_adds_forecast
  dashboards/     one YAML file per dashboard
  data/           the DuckDB warehouse ml build makes; not committed
```

Everything asks for metrics by name through one engine (MetricFlow, compiled in process), so a dashboard, a forecast and `ml query` always agree. A model looks like this:

```python
from metric_layer import model, query

@model(output="gross_adds_forecast")
def forecast():
    actuals = query("gross_adds", group_by=["metric_time__day", "brand__name"])
    ...
    return predictions   # a pandas DataFrame
```

A dashboard looks like this:

```yaml
version: 1
title: Growth overview
filters: [brand__name, channel__group_name]
dates: last_90_days
blocks:
  - stat: gross_adds
  - line: [gross_adds, predicted_gross_adds]
  - table: [gross_adds, spend, cpa]
    by: brand__name
```

Blocks are `stat`, `line`, `table` and `bar`. Filters are dimensions people pick values from, never free text.

## Working on ml

```bash
uv sync
uv run pytest        # builds the sample project and checks it end to end
```

| Module | Does |
|---|---|
| `cli.py` | the `ml` command |
| `scaffold.py` | `ml setup`, from `template/` |
| `build.py` | `ml build`: dbt, ML, dbt, checks, then the file swap |
| `dbt.py` | runs the dbt installed with ml, in its own process |
| `engine.py` | compiles metrics with MetricFlow and runs them on DuckDB |
| `models.py` | `@model`, `query()`, and running models during a build |
| `dashboards.py` | reads and checks dashboard files, with line numbers |
| `server.py` + `web/` | `ml dev`: a small local server and one page, no Node |

Needs Python 3.11 to 3.14. Uses dbt Core 1.12, dbt-duckdb, MetricFlow and DuckDB.
