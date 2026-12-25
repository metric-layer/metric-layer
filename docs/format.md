# Formatting YAML: `ml format`

`ml format` writes every YAML file ml reads in one style: a fixed key order, the same
indentation and spacing everywhere, and dbt's enum values in lowercase. Comments stay, and a
comment moves with the key below it. Formatting changes no meaning, so the next build is the same.

```
ml format [PATH ...] [--check] [--diff]
```

| Argument | Meaning |
|---|---|
| `PATH` | Files or folders. Default: every YAML file ml reads in the project. Works outside an ml project when paths are given (any dbt project); there, `ml format` with no path stops and asks for one. |
| `--check` | Changes nothing. Exit 1 if a file would change. Use it in CI. |
| `--diff` | Prints a unified diff of each change. With `--check`, writes nothing. |

```
$ ml format

  ml format · 14 files

  ✓ formatted   pipeline/models/orders.yml     key order; 2 values lowercased
  ✓ formatted   dashboards/sales.yml           key order
  · unchanged   12 files

  Done. 2 files changed.
```

A file that doesn't parse is reported with its line and left as it is; the others are still
formatted. So is a file `ml format` can't format without changing what it means or losing a
comment (a comment inside a `{…}` or `[…]` that spans lines, a tag such as `!!str 12`): it says so
and leaves it as it is. The summary says which: `Done. 1 file changed, 1 file couldn't be read.`,
`… couldn't be formatted.`, `… couldn't be written.` Exit codes: 0 done or nothing to change; 1 a
file would change (`--check`) or couldn't be read, formatted or written; 2 a bad command line.

More than 64 files are formatted by a pool of processes (as black does), one at a time where
processes can't be started.

## In CI

```yaml
# .github/workflows/ci.yml, a step
- run: ml format --check
```

```
$ ml format --check

  ✗ pipeline/models/orders.yml would change (key order, spacing)
  ✗ dashboards/sales.yml would change (key order)

  2 files aren't formatted. Run ml format to fix them.
```

When everything is formatted: `✓ 14 files are formatted.` A fresh `ml demo` or `ml init` project is already
formatted.

## Which files

- **ml's own:** `ml.yml`, `jobs.yml`, `formats.yml`, `catalog.yml`, `predictions/predictions.yml`,
  `dashboards/*.yml`, `ingestion/*.yml`, `plans/plans.yml` (from the folders `ml.yml` names).
- **dbt's semantic YAML** under the pipeline folder: a model with `semantic_model`, `metrics`,
  `time_spine` or a column with `entity` or `dimension`; or `semantic_models:`, top-level
  `metrics:` or `saved_queries:` (dbt's older style).
- **Left alone:** `target/`, `dbt_packages/`, `dbt_modules/`, `logs/` (and the folders
  `dbt_project.yml` names for them), dbt's own settings files (`dbt_project.yml`, `profiles.yml`,
  `packages.yml`, `dependencies.yml`, `selectors.yml`), ml's generated folders
  (`pipeline/models/predictions/`, `ingestion/`, `plans/`), `data/`, a part that lives in another
  repository (it is that repository's to format), links, and YAML with nothing semantic in it, such
  as a `sources.yml` with tests only. Named on the command line, such a file says so:
  `pipeline/models/sources.yml has no semantic models or metrics, so ml format leaves it alone.`
  A folder named on the command line gives its YAML files as the project's walk finds them: the
  project's own files with their kinds, and any other file holding dbt's semantic YAML (the rest are
  left alone without a word).

## The rules

- **Indentation:** mappings 2 spaces; lists 4 with the dash at 2 (`models:` then `  - name:`), as
  the template writes them.
- **Key order:** each kind below in its order. Keys ml doesn't know stay after the ones it knows,
  in their own order. Flow mappings and lists (`{…}`, `[…]`) keep their order and stay on one line.
  Comment lines directly above a key or a list item move with it; the comment lines at the top of
  a file stay at the top, and comment lines after a block's last value stay at its end. In a file
  with aliases (dbt's files may have them) or with a `|+` or `>+` text, keys keep their order:
  moving them could put an alias above its anchor, or need a `...` line.
- **Values:** in dbt's semantic YAML only, `type`, `agg`, `granularity` and `time_granularity` values
  are lowercased (`SIMPLE` becomes `simple`, `SUM` becomes `sum`). ml's own files keep their values.
- **Spacing:** in dbt's semantic YAML, one blank line between the items of `models`,
  `semantic_models`, `metrics` and `saved_queries`. In every file, runs of blank lines become one,
  there are none at the start, and the file ends with one line break. Lines inside a `|` or `>`
  text are never touched.
- **Kept:** comments, quotes, how `null` and `true` are spelled, anchors and aliases in dbt's files,
  long lines (never re-wrapped), a byte order mark, `%YAML` and `%TAG` lines, and the lines around
  `---` and after `...`. Values under `meta` and keys a merge key (`<<:`) brings in are the project's
  own: never lowercased. Known changes, each to the same value: a plain value written over several
  lines is joined onto one line, and a tag written with a `%TAG` shorthand is written in full.
- **Refused:** anchors and aliases in ml's own files, and a key written twice
  (`Duplicate key name on lines 4 and 9.`).
- **Writes:** atomic (a new file, then a rename), UTF-8, `\n` line endings, the file's mode kept.

| Kind | Key order |
|---|---|
| dbt model | `name, description, config, semantic_model, agg_time_dimension, time_spine, derived_semantics, columns, metrics` |
| column | `name, description, data_type, granularity, entity, dimension` |
| metric | `name, label, description, type, agg, expr, agg_params, numerator, denominator, window, grain_to_date, input_metrics, metrics, type_params, filter, config` |
| semantic model (older style) | `name, label, description, model, defaults, primary_entity, entities, measures, dimensions` |
| entity, measure, dimension (older style) | `name, type, expr`; `name, label, description, agg, expr, agg_params, non_additive_dimension`; `name, label, description, type, type_params, expr` |
| saved query | `name, label, description, query_params, exports` |
| `ml.yml` | `version, name, title, timezone, warehouse, targets, target, profiles, pipeline, predictions, dashboards, ingestion, queries, formats, catalog, plans, calendar` |
| a job in `jobs.yml` | `title, steps, schedule, timezone, on_push, after, environments, retries, timeout` |
| dashboard | `version, title, description, filters, dates, grain, compare, time, refresh, blocks`; in a block, its type first, the rest as written |
| a rule in `formats.yml` | `match, format, decimals, currency, scale, pattern` |
| `catalog.yml` | `version, featured, categories` |
| `ingestion/<source>.yml` | `version, lake, tables, start, lookback, schema, freshness, checks`; a lake table: `path, format, load, cursor, primary_key, columns, csv` |

## For code that writes YAML

Every ml writer goes through `metric_layer/yamlio.py`, so its edits keep comments and change only
what they change. A new key goes where `ml format` puts it when the writer names the mapping's
kind:

```python
from metric_layer import yamlio

data = yamlio.load(text, "dashboards/growth.yml")
yamlio.set_in(data, ["description"], "Revenue and orders.", order=yamlio.KEY_ORDERS["dashboard"])
text = yamlio.dump(data)
```

A writer's tests check its output with `yamlformat.assert_formatted(text, kind)`, which raises
with the diff when `ml format` would change it. The kinds are `dbt`, `ml.yml`, `jobs`, `formats`,
`catalog`, `predictions`, `dashboard`, `ingestion` and `plans`.
