# __NAME__

A data project made with [`ml setup --dbt-cloud`](https://github.com/metric-layer/metric-layer): its metrics
come from a dbt Cloud environment's Semantic Layer. To run it, install `ml` once (it needs
[uv](https://docs.astral.sh/uv/)):

```bash
uv tool install git+https://github.com/metric-layer/metric-layer
```

Then, in this folder, with a dbt Cloud service token that has the Semantic Layer Only and Metadata Only
permissions (dbt Cloud › Account settings › Service tokens):

```bash
export DBT_CLOUD_TOKEN=…          # never written in a file here
ml dbt-cloud sync                 # fetch the metrics, saved queries and lineage
ml dev                            # open the dashboards at http://localhost:4000
```

Set your account's host and environment ID in `ml.yml`, or as `DBT_CLOUD_HOST` and
`DBT_CLOUD_ENVIRONMENT_ID`.

| Folder or file | Holds |
|---|---|
| `dashboards/` | one YAML file per dashboard |
| `formats.yml` | number formats for many metrics at once |
| `jobs.yml` | `sync_dbt_cloud`, which syncs every 6 hours in the cloud or under `ml schedule` |
| `data/` | what `ml dbt-cloud sync` fetched; not committed |
