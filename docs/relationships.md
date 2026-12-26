# Relationships: how your tables join

Developers › **Overview** in `ml dev` (`/relationships`) is where a project begins: its lineage, how it
connects from the raw data to the dashboards. **Edit links** there (`/relationships?edit=1`; **Relationships** in an app
that mounts the page without the pages of Developers, see [In the cloud](#in-the-cloud)) is where you change the joins: link two tables, add a table, expose dimensions and remove a
link. ml checks the data first and shows the YAML it will write. Relationships stay in dbt's YAML: the page
reads that YAML and writes it the way you would.

## Overview

The page opens on the search bar, which here finds any table, metric or dashboard (`Find any of 1,121 tables,
metrics and dashboards`; `/` puts you in it, the arrows move, Enter opens, Escape empties it), and under it **How the data flows**: one line of stops, Raw data, Steps, Tables, Models, Metrics and
Dashboards, each with its count and a line of what is in it. A stop opens its list, headed by the stop's
own name and number. The bar's matches are links, so they open in a new tab like any link, and with more
matches than fit it says how many there are (`12 of 1,121: keep typing`).

Below are shelves of places to start, each a row of cards:

- **Dashboards**, where the numbers are shown. A card opens the dashboard.
- **Bookmarked metrics**, or the metrics most others are made from when nothing is bookmarked.
- **Core tables**, the ones most of the project is built on, each with the metrics defined on it and the
  tables built straight from it.
- **Raw data**, by where it comes in: a card for each source, and one for the CSV files kept in the project.
  A card lists its tables right under the row the card is in.
- **Areas**, the parts of the project: its models' folders and its metrics' categories. A folder's card
  opens the Tables list on that folder.

A shelf never holds more than twelve cards; **See all** opens the rest where it is, with a box to narrow them.
Every kind of thing has one colour and one drawing (raw data, seeds, steps, facts, dimensions, other tables,
metrics, dashboards, and orange for what is predicted), the same on every page.

Everything opens its own page. A table's page and a metric's page both carry the same line of stops with
the thing on it: **Upstream** on one side, what it is made from, and **Downstream** on the other, what is
built on it, each a count that opens its list where it is. The first stop is **Raw data** there too, counting raw tables and seeds together. A dimension that tables only join has, on its far side, what it groups the numbers of:
those tables, their metrics and the dashboards that show them, tied to it by a dashed line. A table's page also says how it is made (`fct_orders = stg_orders + stg_payments`),
one way back to its raw data, and what it joins and by which column. See
[the catalog](catalog.md#the-tables-developers--tables). A raw table, a forecast and a Python model have no page
elsewhere, so theirs is drawn here (`/relationships?focus=source.shop.orders`); a link like that to a table
or a metric opens its own page, and one to nothing the project has says so above the page.

The pages never draw the whole project, so they read the same with twenty tables or with hundreds. It all
comes from `lineage.json`, which `ml build` writes: sources, seeds, tables, your own Python files (`@model`,
with the metrics they read and the tables they write), forecasts and metrics. `GET /lineage` answers it as a graph.

## The map

Each semantic model is a box: its table, FACT or DIM, its **Key** (the primary entity), each **Link**
(a foreign entity: a column that points to another table's key), and how many metrics and columns to
group by it has. An arrow runs from each link to its key, labelled `brand · many to one`; arrows to
one key share a line, and the ones of the table you pick are lit.
The **Links** list shows the same joins in words.

**Not set up yet** lists the models with no semantic model that nothing else is built from. The time spine
isn't listed, and neither are steps (staging and in-between tables), seeds and snapshots: dbt adds only models to the semantic layer. To add
one, make a model that selects from it.

Everything comes from `data/catalog.json`, which `ml build` writes. A table you've just added
shows up after the next build.

## Link two tables

Pick a column, `fct_marketing.group_name`, and the column it points to,
`dim_channel_groups.group_name`. ml runs two queries against the warehouse:

```
dim_channel_groups.group_name is unique (5 values). Every fct_marketing row with a group_name has a match.
```

- **Is the target unique?** A link has to point at one row. A column whose values repeat can't
  be the target, and Save is refused with:
  `dim_channels.group_name has 3 repeated values, so it can't be the column a link points to.`
- **How many rows have no match.** These rows keep their metrics but have no value for the new
  dimensions. Rows with no value in the column don't count.
- **Do the types match?** A text column can't match a number column. ml says so and doesn't
  compare the values.

Each query has the limits every page query has (30 seconds, then it stops), and in the cloud it
runs where the page's queries run. On Snowflake, the two queries cost credits like any other query.

ml picks the entity's name. It is the target column's own entity if it has one. Otherwise ml
makes a name from the column (`group_name` gives `group`); you can change it. Names follow
dbt's rules: lowercase letters, digits and `_`, starting with a letter, and no `__`.

The build gives each name one meaning: an entity, a categorical dimension or a time dimension.
So ml refuses, with a free name suggested:
- an entity name that another table uses as its key, or that is already a dimension;
- a dimension name that is already an entity, or that is a dimension of the other kind;
- a semantic model name that is already taken.

```
brand is already the key of dim_brands. Pick another name.
group_name is already a dimension of channels. Pick another name.
```

The dialog also says what becomes possible: `After the next build, Gross adds, Spend and 3 more
can be grouped by channel_group__owner.`

If the target table isn't in the semantic layer yet, linking adds it. You name its semantic
model and choose which columns become dimensions, each with a label.

## Add a table, expose dimensions, remove a link

- **Add a table** gives a table a semantic model. You choose its key (the primary entity) and
  which columns become dimensions. ml checks the key in one query: a column whose values repeat
  can't be a table's key, and Save is refused.
- **Expose dimensions** makes more columns of a semantic model into dimensions, with labels.
  Date and time columns become time dimensions, by day.
- **Remove a link** takes the entity line away. First it warns which dashboards and metrics use
  dimensions through the link:
  `Used by 3 dashboards: channels, currencies, growth. They'll show an error until you change them.`

## What ml writes

ml edits the YAML file that already describes the model, in the style it already uses, and
nothing else. A link in dbt's current style is two lines:

```diff
   - name: fct_marketing
     columns:
+      - name: group_name
+        entity: {type: foreign, name: channel_group}
```

If the target is a new table, it gets an entry:

```diff
+  - name: dim_channel_groups
+    semantic_model: {enabled: true, name: channel_groups}
+    columns:
+      - name: group_name
+        entity: {type: primary, name: channel_group}
+      - name: owner
+        dimension: {type: categorical, label: Owner}
```

A project in the older `semantic_models:` style (one adopted with `ml init`) gets list items in
the same way:

```diff
     entities:
       - name: store
         type: foreign
         expr: store_id
+      - name: customer
+        type: foreign
+        expr: customer_id
```

- **Comments, order, quotes, flow style and line endings stay.** A file with Windows line
  endings keeps them. The diff shows only the change, and the file passes `ml format --check` if
  it did before. Every ml writer goes through the same YAML module.
- **New entries go next to related ones.** A model with no YAML entry gets one in the file that
  describes the table it links to. If there isn't one, it goes in the file that describes its
  neighbours, starting with the tables it's made from. Otherwise ml creates a new
  `_<model>.yml` next to its SQL.
- **Existing entries stay as they are.** ml never moves or rewrites other entries. When a link
  is removed, the column's entry stays and only its `entity:` line goes.
- **Labels are plain text:** one line, at most 80 characters. A label can't hold `{{`, `{%` or
  `{#`, because dbt renders Jinja inside YAML. A label could otherwise read your build's secrets:
  `Labels can't contain {{ or {%.`
- **A value YAML would read as something else is quoted.** dbt would read a bare `yes`, `on` or
  `1e3` as a boolean or a number, so ml writes `'yes'`.
- **Some files ml won't edit:**
  - a file that uses YAML anchors or aliases;
  - a file over 100 KB;
  - a file in another repository (a part);
  - a file ml itself writes at each build (`pipeline/models/predictions/`, `ingestion/`, `plans/`).

```
pipeline/models/orders.yml, line 14
This file uses YAML anchors or aliases (& and *), so ml can't edit it safely. Write the values out, or edit it by hand.
```
```
pipeline/models/orders.yml is over 100 KB, so ml won't edit it. Split it, or edit it by hand.
```

Save writes every file or none. It refuses a file that changed after you looked at the change,
and then writes nothing:

```
pipeline/models/metrics.yml changed since the preview, so ml didn't save. Look at the change again, then save.
```

ml never runs dbt from the page. After Save, ml dev shows its banner, `pipeline/ changed. Run ml
build to apply.`, and the next `ml build` makes the link real.

## Suggestions

ml looks for likely links by name and data. A candidate is a column ending in `_id`, `_key`,
`_code` or `_name` that isn't linked yet, with the same name as a column of another table.
Candidates that point at an existing key go first. Each one costs one query: is the target
unique, and how many values have no match. Suggestions stop after 20 queries or 30 seconds.

A table isn't offered a link to what it's made from: `dim_brands` and the seed it selects from
share their keys. **Link these** opens the dialog with the columns filled in.

## In the cloud

The hosted page shows the same map, checks and suggestions to explorers. A change becomes a
pull request instead of a file write: the cloud reads the file from GitHub and makes the same
change with `relationships.apply_to_text`. It refuses the same files and labels, and opens the
pull request with **Propose as pull request**.

The app that mounts the page chooses what `/relationships` opens there, with the feature `data`
([catalog.md](catalog.md#in-another-apps-frame)). Off, it is this map, called **Relationships**, a tab
of Metrics. On, it is **Overview**, the first tab of Developers as in `ml dev`, and the map is under **Edit links**, which shows only
where the app can open a pull request.

## For scripts and other tracks

| Route (under /api) | Where | What |
|---|---|---|
| `GET /relationships` | ml dev and the cloud | the map: `models`, `links` (each with its `kind`, `many_to_one` or `one_to_one`), `unmodelled`, `dangling` |
| `POST /relationships/check` | ml dev and the cloud | `{from, to}`: the two queries' answer, the entity, what becomes possible; `{to}` alone: a key, in one query. A name another table uses comes back as `entityProblem` with `suggestions` |
| `POST /relationships/preview` | ml dev and the cloud | a change: each file's diff and base hash, a summary, and what uses it |
| `POST /relationships/apply` | ml dev only | `{change, files}` (`files` is the preview's, and is required): writes every file or none, refusing one that changed since its preview |
| `GET /relationships/suggestions` | ml dev and the cloud | likely links, within 20 queries and 30 seconds |

A change is one of:

```json
{"kind": "link", "from": {"model": "fct_marketing", "column": "group_name"},
 "to": {"model": "dim_channel_groups", "column": "group_name"}, "entity": "channel_group",
 "addSemanticModel": {"name": "channel_groups", "dimensions": [{"column": "owner", "label": "Owner"}]}}
{"kind": "dimensions", "model": "dim_channels", "add": [{"column": "channel_id", "label": "Channel id"}], "remove": []}
{"kind": "dimensions", "model": "dim_channel_groups", "add": [{"column": "owner", "label": "Owner"}],
 "addSemanticModel": {"name": "channel_groups", "entity": "channel_group", "key": "group_name"}}
{"kind": "unlink", "from": {"model": "fct_marketing", "column": "brand_name"}}
```

Python (`metric_layer.relationships`):

- `map(ws)` is public (Generate's marts read it).
- `check(ws, change)` runs the two queries.
- `suggestions(ws)` finds likely links.
- `preview(ws, change)` returns each file's diff.
- `apply(project, change, ws=None, base=None)` writes the files.

- `register_reader(read)` is for the cloud. `read(ws, path)` returns a project file's text, or
  `None` when there is none, so preview can show the change where only a bundle is served.

These functions are pure, so the cloud's proposals use them as well:

- `apply_to_text(text, change, style)` makes the change in one file's text;
- `plan_files(map, change)` says which files a change edits;
- `resolved(map, change)` checks the names and fills in the entity;
- `summary(change)` gives the sentence used for commits and titles.
