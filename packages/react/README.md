# @metric-layer/react

The app half of Metric Layer: a React SPA with a file-based router over `pages/**/*.tsx`, the shell, the widget set, the Catalog, and a Vite plugin so a consuming project writes no bootstrap code.

> **Status: scaffold.** `src/` lands here in Phase 1, moved out of the private lab repo. Not published yet.

## What it will contain

```
src/
  runtime/      app shell, router over the pages glob
  components/   Dashboard, Chart, Pivot, KpiTile, DataTable, FilterBar, DateRange
  hooks/        data binding for the widgets
  client/       HTTP client for metric-layer-server — imports no React
  catalog/      the /catalog developer surface
  vite.ts       the plugin that globs pages/ and injects the entry
```

`client/` importing no React is deliberate: it keeps the query logic testable without a DOM and leaves room for a non-React renderer to reuse the data layer.

## Consuming it

A widget names a metric. It never contains SQL.

```tsx
<KpiTile metric="cpa" />
<Chart type="area" yAxis={Metric("gross_adds")} xAxis={MetricTime()} legend={Dimension("channel__name")} />
```

The definition lives in your dbt project and only there.
