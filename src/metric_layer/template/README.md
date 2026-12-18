# __NAME__

A data project made with `ml setup`.

```bash
ml build    # run the pipeline, the ML models, and check everything
ml dev      # open the dashboards at http://localhost:4000
ml query gross_adds --by brand__name --last 30
```

| Folder | Holds | Who works here |
|---|---|---|
| `pipeline/` | the dbt project: sample data, models, and metrics in `models/metrics.yml` | analytics engineers |
| `ml/` | one folder per model; each reads metrics and writes a table | ML people |
| `dashboards/` | one YAML file per dashboard | analysts |
| `data/` | the DuckDB warehouse that `ml build` makes; not committed | |
