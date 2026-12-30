# The metric catalog: search, featured metrics, categories and models

With a few metrics, a list is enough. With hundreds, you need to find the right one, see why it
matched, and know which ones to trust. The catalog is what `ml dev`'s Metrics page and the Tables of its Developers page,
`ml metrics` and the AI tools read. It never changes a number or a query: every metric stays
queryable by name.

## What you write

Everything comes from the files you already have. A metric's `config.meta` can say more:

```yaml
      - name: revenue
        label: Revenue
        config:
          meta:
            format: currency
            synonyms: [sales, takings]           # words people use for it
            tags: [finance]                      # added to the metric's dbt tags
            owner: finance-team                  # else the owner of its dbt group
            certified: true                      # a Certified badge; wins ties in search
            hidden: false                        # true: left out of lists and search, still queryable by name
            featured: true                       # the bookmark: shown first everywhere
            category: Sales                      # its group on the Metrics page, instead of its tag's
```

dbt's own `tags` and `group` count too. A dbt model can say what kind of table it is:

```yaml
models:
  - name: mart_orders
    config:
      meta:
        table_type: fact          # fact, dimension or other
```

## Bookmarks and groups

A metric says both itself, where it is defined, so renaming it breaks nothing:

```yaml
- name: cpa
  label: CPA
  config:
    tags: [marketing]          # its group on the Metrics page: Marketing
    meta: {featured: true}     # the bookmark: shown first
```

**A metric's dbt tag is its group**, made readable: `customer_success`, `customer-success` and
`customerSuccess` are all Customer Success. It needs no other file. For a name that doesn't come out
right (`cpa` makes Cpa), write the tag as it should read (`CPA`), or set `category: CPA` in `config.meta`.

- With several tags, the first one counts. A tag that every metric has, like one set for the whole
  project in `dbt_project.yml`, is skipped.
- A forecast is in the group of the metric it predicts.
- In a group, bookmarked metrics come first, then the others, in the order your files define them.

## catalog.yml: order, and more control

This file at the project root is optional (ml.yml's `catalog:` key can move it). A list puts the groups
in order; the ones it doesn't name follow A to Z. It also settles which of a metric's tags counts: the
first on the list. New projects have this one:

```yaml
version: 1
categories: [sales, marketing, customers, currencies]
```

A mapping decides everything instead: the names, and what is in each. Then a tag makes a group only
where the mapping names it. Use it for groups that don't follow the tags. Listing metrics by name works
too, but then renaming a metric means changing this file as well.

```yaml
version: 1
featured: [revenue, "*_rate"]
categories:
  Sales: ["tag:sales", revenue]
  Refunds: ["refund*"]
```

| Key | Type | Default | Rule |
|---|---|---|---|
| `version` | `1` | required | |
| `featured` | `all`; a list of patterns; or `{include: all \| [patterns], exclude: [patterns]}` | what the metrics say | `exclude` wins over `include`. `featured: []` adds nothing. |
| `categories` | a list of tags in order; or a mapping of category name to a list of patterns | the metrics' tags, A to Z | The order is the page's order. Names: 1 to 40 characters, letters, digits, spaces and `& - / ,`. |

**Patterns** are a metric's name (`revenue`), a glob (`refund*`, `*_rate`), `tag:<tag>` (dbt
tags included), `group:<group>` (the dbt group) or `kind:<kind>` (`simple`, `ratio`, `derived`,
`cumulative`, `conversion`).

**Which value wins**, on every surface:

- *Featured:* a cloud override (**Apply now**, while it exists); the metric's own
  `config.meta.featured`; catalog.yml (an exact name in `exclude`, then in `include`; then patterns
  in `exclude`, then in `include`); otherwise not featured. A hidden metric is never featured.
- *Category:* a cloud override; the metric's own `config.meta.category`; catalog.yml (an exact
  name anywhere wins over patterns; among patterns, the first category in the file); for a forecast,
  the category of the metric it predicts; the metric's dbt group made readable (`growth_team` becomes
  `Growth Team`); its tag, unless the file has a mapping; otherwise **Other**.

So to bookmark a metric, write `featured: true` in its `config.meta`; take it out to remove the
bookmark. The page says which one it was: hover the
bookmark, or open the metric, where `Bookmarked in catalog.yml` opens the file in `ml dev`.

The file is read when asked, not at build: save it while `ml dev` runs and the page redraws at once.
A bundle carries it as the last build saw it, so the cloud shows what was built.

**Checks.** `ml build` reads it in its check step:

| Mistake | What you see |
|---|---|
| A name that matches no metric | `catalog.yml, line 4` / `No metric named revenu. Did you mean revenue?` (the build fails, like a dashboard naming a missing metric) |
| A tag in the list that no metric has | `! catalog.yml, line 2: no metric has the tag salse.` (printed; the build goes on) |
| A pattern that matches nothing | `! catalog.yml, line 7: tag:finance matches no metric.` (printed; the build goes on) |
| A hidden metric featured by name | `catalog.yml, line 3` / `old_revenue is hidden (pipeline/models/metrics.yml), so it can't be featured. Remove it here, or unhide it.` |
| One name in two categories | `catalog.yml, line 9` / `orders is in Sales (line 6) and Refunds (line 7). Keep one.` |
| A bad category name | `catalog.yml, line 8` / `"Sales!!" isn't a category name. Use letters, digits, spaces and & - / , (at most 40).` |
| `featured: some` | `catalog.yml, line 3` / `featured is all, a list of metrics, or include and exclude lists.` |
| `featured: "yes"` in a metric's meta | `pipeline/models/metrics.yml: featured on revenue must be true or false.` (YAML reads a bare `yes` as true) |
| A key given twice | `catalog.yml, line 4` / `Sales is set twice, on lines 6 and 7. Keep one.` |
| `table_type: facts` on a model | `pipeline/models/marts.yml: table_type on mart_orders must be fact, dimension or other.` |

The file is parsed, never run: no anchors, aliases or YAML tags.

## The Metrics page

The list is one table, the same for every project. Each row is a metric: its name (with a
bookmark when it is featured, and the **Certified**, **Plan** and **Predicted** tags), its
description, how it's calculated (`Revenue ÷ Orders`, `Sum of amount`) and what it can be grouped by.
**Group by** names the first two dimensions and then `+60`, which opens all of them with a box to
search them; keys and time aren't counted. A long name wraps, a long description takes two lines
(the whole text is on hover and on the metric's page), and a metric with no description shows
none. A forecast nobody described says what its method does. The rows sit under the categories'
headings, the featured metrics first in each, and a click anywhere on a row opens the metric.

- **A small project** (up to 20 metrics) gets the list and nothing else.
- **A big project** also gets what it takes to find one metric among hundreds:
  - **Search** leads the page (`Find any of 800 metrics`, in the same bar every page that is searched has:
    full width under the title, with the `/` key at its right) and always searches every metric. It ranks as
    you type, over names, labels, synonyms, tags, the dbt group, descriptions, semantic models and
    dimensions. Small typos still match (`refnd` finds refunds) and so do word beginnings (`renew`
    finds renewals). The matched words are marked, and a result says why it matched when its name
    doesn't show it: `Matches synonym: new signups`, `Matches tag: finance`. `/` jumps to the
    search bar (unless you are typing in another field) and Escape empties it; the arrows move through
    the results and Enter opens one. Results come 50 at a time.
  - **One row over the list** has Featured, All metrics and every category with its count; one
    click narrows the list, and the counts follow the search and the filters. The row stays in view
    while the list scrolls. What it has no room for is behind `+3`, which opens it, and in narrow space
    the whole row is one menu, `Showing: Featured`. The page opens on Featured when the project features
    anything, and on every metric otherwise.
  - **Filter**, one button, narrows by what the project's metrics have, in plain words: **Shown
    as** (the format: money, counts, percentages, numbers), **How it's made** (the metric type:
    counted from a table, one metric divided by another, a formula of metrics, a running total, a
    conversion rate), **Table** (the semantic model), **Tags**, **Group**, and **Only show**
    forecasts, certified metrics or plans. Each value shows what picking it would leave. What is
    chosen sits under the search box as chips that each take their filter away.

Everything picked is in the link, so a reload and Back draw the same list:
`/metrics?search=churn&category=Sales&tag=finance&format=currency&kind=ratio&model=orders&group=…&certified=true&predicted=true&plan=true&page=2`.
`set=featured` is the featured metrics only and `set=all` every metric; a link with a search or a
filter and no `set` means every metric. A small project whose link carries a search or a filter
says `Showing 3 of 8 metrics`, with a chip for each and **Show all 8 metrics**. A bookmark marks
featured metrics everywhere: on the list, beside a metric's title and in the metric picker.

**How a metric is calculated.** A metric's page leads with its formula in words, and each part opens
to its own, down to the column, the table and the SQL that makes it:

| Type | How it reads |
|---|---|
| simple | `Revenue = Sum of amount`, from the table `fct_orders` |
| ratio | `Avg order value = Revenue ÷ Orders` |
| derived | `Growth = (Orders − Orders 7 days earlier) ÷ Orders 7 days earlier`; the expression as you wrote it is one click away |
| cumulative | `Running total of Revenue over the last 7 days`, `since the start of the month` or `since the first day of data` |
| conversion | `Share of Visits followed by Orders within 7 days` |
| predicted | `Forecast of Revenue`, with its method and how far off it was on recent days it hadn't seen |

Filters are said in words too, `where Channel is Website`, whether they are on the metric, on one
input or inside the SQL (`case when status = 'paid' then amount end` reads `Sum of amount, where
status is paid`). A filter ml has no words for is shown as SQL. `ml` reads all of it from the
metric's own definition, so there is nothing to write twice.

**A metric's page** (`/metrics/<name>`) reads top to bottom, plainest first:

- **What it is.** The file that defines it, over everything (a press opens it in `ml dev`, and copies its
  path elsewhere; every page starts with such a line). Its category (a link to the list narrowed to it), its
  name, a bookmark when it is
  featured, a **Certified** badge, the description, and, when it has them, what else it is called
  and who owns it. A predicted metric is tagged **Predicted**: a forecast, and a metric counted
  from a table that a Python file of your own makes (`@model`). ml sees that by itself; a metric on
  such a table that isn't a prediction says `predicted: false` in its `config.meta`. In `ml dev` this
  is also where the page says `Bookmarked in catalog.yml`, `Forecast set up in
  predictions/predictions.yml` and `Predicted by predictions/customer_ltv/model.py`; a click on the
  file's name opens it.
- **How it's calculated.** The formula above. In `ml dev` it ends with **Back to raw data**: one line from the
  metric, through the tables it is counted from, to the raw data under them. Where a table on the way is made
  from several, the line follows the one with the shortest way to raw data, a `+3` beside it opens the ones
  upstream that it did not follow, and the line is called **One way back to raw data**. A long way folds its middle to `3 more`.
  In the SQL of a table, the names inside `ref()` and `source()` are links to those tables' pages.
- **How it's doing.** The number for the last 90 days and its change against the 90 days before,
  the same figures a dashboard's stat card shows, then one chart by week. Dates, Grain, Group by
  and filters change it, and the view lives in the link. **Start at zero** says where the chart's
  axis starts: turn it off to see only the range the numbers are in (a ratio opens that way). The card's menu has what is used less:
  Show as a table, By the hour (for a metric kept by the hour), Add conditions, Show the SQL (with
  the rows and milliseconds), Download CSV and Recent explores.
- **Where it sits**, in `ml dev`: a line of stops from raw data to dashboards with the metric on it. The stops
  before it are headed **Upstream** and count what it is made from (raw data, steps, tables, other metrics);
  the ones after it are headed **Downstream** and count what is built on it (metrics, dashboards). The same
  two words head the same two ideas on every page. A count opens its list where it is, nearest first. The
  first stop is **Raw data**, raw tables and seeds alike: its list is headed by how many of each (`Raw data:
  1 raw table and 2 seeds upstream of fct_orders`).
- **The rest, folded**, each row with a one-line summary: **Group by** (every way to group it, under the
  entity it belongs to, each with its name in queries beside it: a click groups the chart, a click on the entity
  itself groups it by its key, and past a dozen there is a search box; the entity of the metric's own rows is only a
  heading, since grouping by it would be a line for every row), **Used in** (dashboards, plans, forecasts), **Related
  metrics** (each with why: part of its calculation, calculated from it, shares a part with it, from
  the same table), **Ask for it** (its name in queries, a command for a terminal and the arguments for
  an AI tool, each with Copy), **Where it's defined** (its table, the file that defines it, its tags;
  **Where it comes from** in another app's frame that hasn't turned the pages of Developers on, see
  [below](#in-another-apps-frame)) and **Recent explores**. The rows you leave open stay open in that browser.

## The tables: Developers › Tables

In `ml dev`, **Developers** in the sidebar has three tabs: **Overview** (where it opens, see
[relationships](relationships.md#overview)), **Tables** and **Exports**. Tables (`/models`) is laid out like
the Metrics list: the search bar (`Find any of 22 tables`; `/` jumps to it), the kinds of table in one row
over the list, and the tables under a heading for each kind. The kinds are
**Facts** (what you count, one row for each thing that happened), **Dimensions** (what you group by, one row
for each customer, channel or day), **Models** (a forecast, or a Python file of your own), **Other tables**,
**Steps** (tables only other tables are built from), **Seeds** (CSV files kept in the project) and **Raw
tables** (what is loaded in from outside). Each kind has one colour and one drawing, the same on every page.

The list's columns are **Table**, **Description**, **Upstream** and **Downstream**, read the way the data
flows. Description is what the project says of the table (**No description yet** where it says nothing).
Upstream is what it is made from, one step back (`2 tables`). Downstream is what leans on it (`4 metrics ·
2 tables`: the metrics defined on it and the tables built straight from it, the same two numbers wherever a
table is summed up); a table nothing is built from that other tables join says so instead (`groups 7
tables`): their numbers can be grouped by it. Where the warehouse counted them, a narrow last column,
**Rows**, says about how many rows the table holds (its own estimate, no scan; views have none); it is the
first to go when the list is narrow, and on a phone each table is a short stack with Upstream and Downstream
on a line each. What is predicted wears the **Predicted** label. Search by name or description, or pick a kind. The search box and **All tables** count the project's own tables; raw tables are a kind beside
them, and a search finds them too. A long kind shows its first hundred and **Show all**, which folds back with
**Show fewer**.

Two stops of Overview's line are several kinds together, and open the list under the stop's own name and
number: **Tables** (`/models?role=tables`: facts, dimensions and other tables) and **Raw data**
(`/models?role=raw`: raw tables and seeds).

At the end of that row is **Folder**, a menu of the project's folders as a tree, with their own names and how
many tables each holds (`pipeline › models › marts`). The first two levels are open, and further down where one
folder holds most of the project; the mark before a folder opens what is in it. A pick lists that folder and everything
under it, with its path over the list, and is kept in the address (`/models?folder=pipeline/models/marts`).
A kind and a folder are picked together (`/models?folder=pipeline/models/marts&role=fact` is the facts in that
folder): each kind then says how many it has in the folder, each folder how many of the kind, and a press on
what is picked unpicks it. With **Raw tables** picked, the folders
are the ones whose files name the raw tables. In narrow space the folders are entries of the **Showing** menu,
each indented under the one it is in.

**Back** returns to a page as you left it: as far down, with the same lists, shelves and rows open. That is
kept with the browser's history entry, not in the address. A part that was open and is read again (a
table's SQL) may come in late: the page is where you left it at once, and again when that part is in, unless
you have scrolled it yourself meanwhile. An address that names nothing says so: `No table
named …` or `No metric named …`, with the closest names and the way to the list.

A table's own page (Developers › Tables › its kind) reads top to bottom:

- the file that makes it, with its folders: a folder is a link to the Tables list on it, and a press on the
  file opens it in your editor, or copies its path;
- its name, its kind and the first paragraph of what the project says of it, on two lines at most;
  **Show all of it** opens the whole of it over the page, with its headings and lists as they were
  written. Where the project says nothing the page says **No description yet**, and what its kind means.
  Under it, between two thin lines, a strip of facts with a small caption over each:
  - what it is: **Type** (Table, View, Incremental table, Dynamic table, Materialized view, Snapshot, Seed,
    Ephemeral, Python model), then each setting the project set for it under its own caption (**Strategy**
    `merge`, **Unique key** `id`, **On schema change**, **Incremental predicates**, **Target lag**,
    **Cluster by**, its group and **Tags**), and **Rows** (`About 325K`). A setting nobody set is left out, and
    a list shows its first two with a `+3` that opens the rest;
  - where it is: **In the warehouse** (its full name, with a button that copies it) and **Described in** (the file
    that describes it: its name when it is beside the table's own file, else the way there, `../orders.yml`, with
    the whole path on hover). A table a Python file predicts has **Predicted by**. A raw table's file, over its
    name, is the file of the project that names it.

  On a phone the facts are two to a line and the places one under another;
- **where it sits**: the same line of stops a metric's page has, from raw data to dashboards, under the
  same two captions, **Upstream** and **Downstream**. A table
  nothing is built on, that other tables join, isn't the end of the line: its far side says what it
  **groups the numbers of** (the tables that join it, the metrics that can be grouped by it, and the
  dashboards that show them), tied to it by a dashed line, because that is a join and not a build. A
  stop's list shows eight, **Show all** and then **Show fewer**; its box finds a row by its name, its
  description or its formula, and Escape closes it. A table with nothing around it says so in a sentence;
- **How it's made**: `fct_orders = stg_orders + stg_payments`, one way back to raw data, and the SQL, folded,
  where the names inside `ref()` and `source()` are links, each as tall as its line. A table that reads no other says that;
- shelves of what is around it: **Metrics** (the ones defined on this table, simple ones first, each card
  with its type in dbt's words: Simple, Ratio, Derived, Cumulative or Conversion), **Group by** (the tables
  it joins, so its numbers can be grouped by them, each with the column that does it; **Joins to** on a
  table with no metrics), **Groups the numbers of** (for a dimension, the tables that join it), **Downstream
  models** (the tables built straight from it) and **Shown on** (dashboards). A long shelf shows twelve and **See
  all**, which opens where it is; its box finds a card by anything it prints, its type and formula included;
- **Columns**, with how many beside the title and, past a dozen, a box to find one: each with its type after
  its name, under what it is for (the key, links to other tables, dates, group by, other columns), each group
  with how many columns it has, each column with what the project's YAML says of it (code written in
  backticks is drawn as code, and a table named that way is a link to it) and, on its right, the table it
  links to and the metrics that count it. A column's row opens where it is: all of its description, every
  table it links to and every metric that counts it. A column whose type isn't known yet has a plain mark and
  no type;
- folded rows: **Joins** (column to column, with **Edit links**) and **Semantic model** (its name, its key
  and entities, and why the table is a fact or a dimension).

A count that stands for more than is shown (`+2` beside a column's metrics, `+ 10 more` in **How it's
made**, `2 more` on the way back to raw data) opens what it stands for: a small list beside it, or a sheet
from the bottom of a phone's screen. The page under it doesn't move, and Escape or a press outside closes it.
A name of a table, a metric, a folder or a file is a link to it wherever it is written, in the SQL too. A
column has no page: its name opens its row.

A raw table, a forecast and a Python model have the same page. A Python model is named for the table
it writes (`customer_ltv`), with its file (`model.py`) as the link beside it. With no description, a
model's page says which of the two it is: `A forecast`, or `A prediction written in Python`.

### In another app's frame

An app that mounts the page (Metric Layer Cloud does) draws its own bar around it, and the page draws a
top bar under that, with no sidebar. The app says what the page offers with `features`,
and one of them is these pages:

```js
mount(element, { apiBase, basePath, chrome: "embedded", features: { data: true }, onNavigate });
```

| `features.data` | In the page's bar | What it opens |
|---|---|---|
| off (where it starts) | **Models** and **Relationships**, as tabs of Metrics | the list of models with their labels, and the map of links, as before |
| on | **Developers**, beside Metrics | the pages described here, at the same addresses (`/relationships`, `/models`, `/exports`) |

With `data` on, the bar reads Metrics, Developers, and Developers is the same place as in `ml dev`: its
title, its tabs (**Overview** first, then **Tables**, and **Exports** where the app has that feature, which
then leaves the bar), a table's crumbs (`Developers › Tables › Facts`) and the lineage parts of a metric's
page. The feature's key is still `data`, and the addresses are the ones the pages always had.
`ml dev`'s own frame always draws these pages, whatever `data` says.

What only `ml dev` can do stays off, as the app's other features say:

- A file's link copies its path. A file is opened only where `openFile` is on, and an app turns it off.
- **Edit links** and **Set it up** show only where the app can open a pull request (it gave the page
  `propose`). The change is then proposed, never written: only `ml dev` writes the project's files.
- The history and the window's title are the app's. **Back** returns to the address, so to the table,
  the kind, the folder or the search in it, but not to how far down the page was or to what was open on
  it: `ml dev` keeps those in its own history entries, and an app's router has its own.

The app's API has to answer `GET /lineage`, beside the routes the Models pages already asked for
(`GET /models/{name}`, `GET /models/{name}/sql`).

With `data` off the list is the **Models** tab of Metrics, with the labels in the list. How a model is
labelled, first rule first:

| Rule | Label |
|---|---|
| Its `config.meta.table_type` | as written |
| Its semantic model holds metrics (or measures, in the older `semantic_models:` style) | FACT |
| Its semantic model's primary entity is a foreign key in another semantic model, and it holds no metrics | DIM |
| Its name starts with `fct_` or `fact_` (FACT) or `dim_` (DIM) | as named |
| Anything else | Other |

A model's page shows its table, files (with **Open the file** in `ml dev`), semantic model,
primary entity, links out (`→ brand · Brands (dim_brands) · many to one`) and in (`← orders
links here through brand`), dimensions, the metrics defined on it with their aggregation, and its
columns with their types.

## ml metrics

```
$ ml metrics
  ml metrics · 8 metrics, 4 featured
  Sales
    ★ revenue             Revenue                          currency  simple
    ★ orders              Orders                           count     simple
    ★ aov                 Avg order value                  currency  ratio
      predicted_revenue   Predicted revenue                currency  simple · predicts revenue
  Refunds
      refunds             Refunds                          currency  simple
    ★ refund_rate         Refund rate                      percent   ratio
  Currencies
      revenue_converted   Revenue in the chosen currency   currency  simple
      exchange_rate       Exchange rate                    number    simple

$ ml metrics --search refund
  ml metrics · 3 of 8 metrics match "refund"
      refunds       Refunds       currency  simple  name
    ★ refund_rate   Refund rate   percent   ratio   name
    ★ revenue       Revenue       currency  simple  description
```

`--search TEXT`, `--tag TAG` (several narrow together), `--featured`, `--category NAME` and
`--kind KIND` narrow the list; `--format json` prints it as data.

## For Claude: search_metrics and describe_metric

Two read-only MCP tools join the six of [mcp.md](mcp.md), so Claude can work in projects with
hundreds of metrics. Viewers reach them too.

| Tool | Arguments | Result |
|---|---|---|
| `search_metrics` | `query` (words), `tags` (all must match), `limit` (1 to 50, default 20), `featured` (true or false), `category` | `{"query", "total", "metrics": [{"name", "label", "description" (at most 200 characters), "format", "kind", "tags", "predicted", "plan", "certified", "featured", "category", "matched"}], "facets": {"tags": [[tag, count]]}, "truncated"}` |
| `describe_metric` | `name` | Its label, description, synonyms, tags, group, owner, certified, format, kind, the definition in words (`"expression": "Refunds ÷ Revenue"`, inputs, filter, window), base grain and grains, dimensions with their kind and type, semantic model, dbt model, relation, file, upstream sources, the dates its data covers, the dashboards and plans that use it, what it predicts or is predicted by, related metrics, an example query (`metrics`, `group_by`, `grain`, `dates`, as `query_metrics` takes them), and where the page puts it (`featured`, `featuredFrom`, `category`, `categoryFrom`) |

`list_metrics` entries gain `tags`, `certified`, `featured` and `category`; past 200 metrics its
`next` says to use `search_metrics`. The guide Claude reads adds: *In large projects, find metrics
with search_metrics and read one with describe_metric before querying it.* and *When a request
doesn't name metrics, start with the featured ones (featured: true).*

## How it works

`ml build` writes `catalog.json` next to the metrics it serves (`data/catalog.json`), and only if
every step passed: each metric's metadata, semantic model, dbt model, file, dimensions, inputs and
the dates its semantic model's data covers (one query per semantic model), and each dbt model's
relation, files, entities, dimensions, columns with their warehouse types and row estimate (two
questions to the warehouse's own tables). A 500-metric project spends under half a second on it.
Bundles carry it. A bundle made before it existed gets a catalog from its semantic manifest, without
tags, groups, owners or dates.

Search runs in memory over that file, with no SQL: 5,000 metrics answer in a few milliseconds.
Words are lower case, split on spaces, punctuation and `_`, with a plural `s` dropped (and a
possessive `'s`: `order's` is `order`); every word of a search must match, and a word, even one
letter, also matches the words it begins. A match weighs 4 in the name or label, 3 in a synonym, 2 in a tag or the
group, 1 in the description or semantic model and 0.5 in a dimension; a word's beginning counts for
less, and a typo (within difflib's 0.85, for words of four letters or more) for less again. A search
equal to a metric's name or label adds 10. Certified metrics win ties, then names in order.

### The API (ml dev and the cloud's page API)

| Route | Answer |
|---|---|
| `GET /metrics?search=&tag=&group=&model=&kind=&format=&certified=&predicted=&plan=&featured=&category=&limit=&cursor=` | `{"metrics": [...each with score, matched, tags, group, owner, certified, synonyms, featured, featuredFrom, category, categoryFrom, expression, and methodNote (what a forecast's method does, in a sentence; null otherwise)...], "total", "nextCursor", "facets": {"tags", "groups", "models", "formats", "kinds", "featured", "categories", "certified", "predicted", "plan"}, "all", "featured", "categories"}`; each facet's counts ignore its own filter |
| `GET /metrics/{name}` | the metric with `synonyms`, `owner`, `certified`, `tags`, `group`, `related`, `dashboards`, `plans`, `example` (with its `ml query` line), `featured`, `category`, `expression` (`Revenue ÷ Orders`), `calculation` (`{"root", "metrics": {name: {"label", "formula", "words", "where", "notes", "source", "asWritten", "inputs"}}}`, the metric and all it is made of) and `samples` (the sources it reads that still hold sample data) |
| `GET /models?search=&type=&limit=&cursor=` | `{"total", "models": [{"name", "semanticModel", "tableType", "tableTypeFrom", "materialized", "rowsAbout", "metrics", "dimensions", "description"}], "facets": {"tableTypes": [["fact", 4], ["dimension", 3], ["other", 4]]}, "nextCursor"}` |
| `GET /lineage` | the whole project as a graph: `nodes` (sources, seeds, models, your own Python files, forecasts, metrics, dashboards), `edges` the way the data goes, and `links`, the joins with their columns. A table says its `role`, `rows` and `materialized`; a raw table its `relation`; a Python file what it `writes` (the tables); a metric its `format`, `category`, `expression` (`Revenue ÷ Orders`) and `metricKind` (`simple`, `ratio`, `derived`, `cumulative` or `conversion`) |
| `GET /metrics/{name}/lineage` | one metric and everything upstream of it |
| `GET /models/{name}` | the row with `relation`, `file`, `primaryEntity`, `links` (`out`, `in`), `dimensions`, `metricsDefined`, `columns` (each with its `type`, and its `description` where the YAML says one) and `config`: the settings the project set for how the table is kept (`incremental_strategy`, `unique_key`, `on_schema_change`, `target_lag`, `cluster_by` and the like), without the defaults nobody set |
| `GET /models/{name}/sql` | `{"name", "file", "sql"}`: the model's file as its author wrote it, from the build |
| `POST /models/{name}/open` | `ml dev` only: opens the model's SQL file in your editor |

### For extensions

- `catalog.register_section(name, writer)`: `writer(project, target, dbt_manifest, engine)` adds a
  key to `catalog.json` at build; `catalog.load(ws).sections[name]` reads it back.
- `catalog.search(ws, query, **filters)`, `catalog.describe(ws, name)` and `catalog.load(ws)` are
  what the routes and tools call; `curation.resolve(ws)` gives each metric's featured flag and
  category.
- On the page, `web/models/page.js` exports `registerModelSection(name, render)` for sections on a
  model's page, and `web/metrics/picker.js` is the one metric picker every page embeds.
