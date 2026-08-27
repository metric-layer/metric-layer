# Metric Layer

Beautiful dashboards that live in your repo and get every number from your dbt semantic layer. Open source, local-first, cloud optional.

> **Status: scaffold.** This repo holds the package layout and nothing else yet. The working code currently lives in a private lab repo and moves here in Phase 1. Neither package is published, so there is nothing to install today.

## The shape of it

Two executables with one artifact between them:

| Executable | Does |
| --- | --- |
| `metric-layer-build` | runs dbt for a source, then snapshots its artifacts immutably |
| `metric-layer-server` | reads that snapshot, compiles metrics to warehouse SQL in-process with MetricFlow, executes it, serves HTTP |

Everything else is a consumer of that HTTP surface — the React dashboard, the Catalog, MCP, a Python script — rather than another tier of the system. The server compiles metrics **in-process**, so there is no dbt subprocess and no round trip to a hosted semantic layer.

## Packages

| Package | Registry | What it is |
| --- | --- | --- |
| [`packages/react`](packages/react) | `@metric-layer/react` | file-based router over `pages/**/*.tsx`, shell, widgets, Catalog, Vite plugin |
| [`packages/server`](packages/server) | `metric-layer-server` | FastAPI query server, the in-process MetricFlow compiler, warehouse execution, and the `metric-layer-build` snapshot step |
| [`packages/cli`](packages/cli) | `create-metric-layer` | `npx create-metric-layer` to scaffold, then `metric-layer dev` / `build` / `link` |

They share a repo because they version in lockstep against one HTTP contract.

## What a consuming project writes

Four things. Everything else is a dependency.

```
pages/**/*.tsx                    your dashboards
app.config.ts                     app config
styles.css                        theme tokens
sources/<name>/connection.yaml    your warehouse and your dbt project
```

Only the last one takes real thought. A source can name its dbt project as a local path, a git repo and revision, or a set of prebuilt artifacts.

## Not in this repo

- **`metric-layer/template`** — what `create-metric-layer` clones.
- **`metric-layer/dbt`** — the community dbt package of ingestion models and mapping macros. A separate repo because a dbt package has to sit at a repo root to be installable from hub.getdbt.com, and because its version tracks source-platform churn rather than our HTTP contract.
- **`metric-layer/ingestion`** — a thin wrapper over an existing OSS extractor. We do not write connectors.
- **`metric-layer/cloud`** — the hosted control plane. Private.

The last three are created when they earn a first commit.

## License

Apache 2.0.
