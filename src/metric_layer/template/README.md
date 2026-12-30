# __NAME__

A data project made with [`ml demo`](https://github.com/metric-layer/metric-layer). It comes with a
made-up business: a small app that people subscribe to, with its traffic, marketing cost, sales
and payments. To run it, install `ml` once:

```bash
curl -LsSf https://metric-layer.github.io/install.sh | sh
```

Then, in this folder:

```bash
ml build    # run the pipeline and the predictions, and check everything
ml dev      # open the dashboards at http://localhost:4000
ml query sales revenue cpa --by channel__name --last 30
```

| Folder | Holds | Who works here |
|---|---|---|
| `pipeline/` | the dbt project: `models/marts/` has each table and, beside it, its metadata and metrics; `models/metrics.yml` the metrics calculated from those; `models/sample_data/` the made-up data | analytics engineers |
| `predictions/` | `predictions.yml`: metrics to forecast; `customer_ltv/model.py`: a model of your own in Python, here one that predicts what each customer will pay | data scientists |
| `dashboards/` | one YAML file per dashboard, in folders by team | analysts |
| `data/` | the DuckDB warehouse that `ml build` makes; not committed | |
