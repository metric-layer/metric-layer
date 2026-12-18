# __NAME__

A data project made with [`ml setup`](https://github.com/metric-layer/metric-layer). To run it, install `ml` once (it needs [uv](https://docs.astral.sh/uv/)):

```bash
uv tool install git+https://github.com/metric-layer/metric-layer
```

Then, in this folder:

```bash
ml build    # run the pipeline and the predictions, and check everything
ml dev      # open the dashboards at http://localhost:4000
ml query gross_adds --by brand__name --last 30
```

| Folder | Holds | Who works here |
|---|---|---|
| `pipeline/` | the dbt project: sample data, models, and metrics in `models/metrics.yml` | analytics engineers |
| `predictions/` | `predictions.yml`: metrics to predict; each becomes a metric | data scientists |
| `dashboards/` | one YAML file per dashboard | analysts |
| `data/` | the DuckDB warehouse that `ml build` makes; not committed | |
