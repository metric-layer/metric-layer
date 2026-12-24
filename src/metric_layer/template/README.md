# __NAME__

A data project made with [`ml setup`](https://github.com/metric-layer/metric-layer). It comes with a
made-up online store: four brands (Moonmug coffee, Snackhound dog treats, Sockadoodle socks and
Fernbuddy house plants) and their orders. To run it, install `ml` once:

```bash
curl -LsSf https://metric-layer.github.io/install.sh | sh
```

Then, in this folder:

```bash
ml build    # run the pipeline and the predictions, and check everything
ml dev      # open the dashboards at http://localhost:4000
ml query revenue refund_rate --by brand__name --last 30
```

| Folder | Holds | Who works here |
|---|---|---|
| `pipeline/` | the dbt project: sample orders, models, and metrics in `models/metrics.yml` | analytics engineers |
| `predictions/` | `predictions.yml`: metrics to predict; each becomes a metric | data scientists |
| `dashboards/` | one YAML file per dashboard | analysts |
| `data/` | the DuckDB warehouse that `ml build` makes; not committed | |
