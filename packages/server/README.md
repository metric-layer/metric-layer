# metric-layer-server

Both executables: a FastAPI query server that compiles dbt semantic-layer metrics to warehouse SQL **in-process**, and the build step that snapshots the dbt artifacts it reads.

> **Status: scaffold.** `metric_layer_server/` lands here in Phase 1, moved out of the private lab repo. Not published yet.

## Two entry points

```
metric-layer-build     runs dbt for a source, snapshots the artifacts
metric-layer-server    reads the snapshot, compiles, executes, serves HTTP
```

**The server never runs dbt.** A separate build step does, then hands over immutable content-addressed snapshots, so a read is never torn by a concurrent dbt or dbt-LSP write and a rollback is a pointer write.

## It is not a dashboard backend

There is no frontend coupling here — no static file serving, no `pages/`, no Node. The server reads a source's `connection.yaml` plus an artifact snapshot and answers HTTP, which makes this a governed metric API on its own:

```bash
pip install metric-layer-server
# write sources/<name>/connection.yaml
metric-layer-build
metric-layer-server
```

That is a supported surface, not a workaround. Python callers get a public `query()` from this package rather than a separate client distribution. MCP will be served from here too — a second façade over endpoints that already exist.

## Planned layout

```
metric_layer_server/
  main.py                app assembly, boot banner, warmup, lifespan
  config.py              settings, path resolution
  api/                   the HTTP layer — routes only
  metricflow_compiler/   semantic manifest -> warehouse SQL, in process
  warehouse/             connection.yaml -> SQLAlchemy engine -> rows
  model_index/           manifest.json -> browsable dbt nodes + lineage
  dbt_build/             the metric-layer-build step (the only code that runs dbt)
  artifacts.py           snapshot store: digests, `current` pointer, fallback
```

The request path runs one direction: `api/` → compiler → warehouse. A route never opens a warehouse connection and the compiler never executes SQL, so "the SQL is wrong" and "the query is slow" are always different files.

## Why dbt is never bundled

A dbt project is coupled to the dbt that built it: the adapter is per-warehouse, `dbt_packages/` were installed by that dbt, and parsing with a different one can emit a manifest that disagrees with the project's own CI. Fusion ships as a precompiled binary and cannot live in a venv at all. So the right dbt is resolved per source and detected rather than assumed.
