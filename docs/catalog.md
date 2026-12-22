# The metric catalog: search, featured metrics, categories and models

With a few metrics, a list is enough. With hundreds, you need to find the right one, see why it
matched, and know which ones to trust. The catalog is what `ml dev`'s Metrics and Models pages,
`ml metrics` and the AI tools read. It never changes a number or a query: every metric stays
queryable by name.

## What you write

Everything comes from the files you already have. A metric's `config.meta` can say more:

```yaml
      - name: gross_adds
        label: Gross adds
        config:
          meta:
            format: count
            synonyms: [signups, new customers]   # words people use for it
            tags: [growth]                       # added to the metric's dbt tags
            owner: growth-team                   # else the owner of its dbt group
            certified: true                      # a Certified badge; wins ties in search
            hidden: false                        # true: left out of lists and search, still queryable by name
            featured: true                       # shown first everywhere (see catalog.yml)
            category: Growth                     # its heading on the Metrics page
```

dbt's own `tags` and `group` count too. A dbt model can say what kind of table it is:

```yaml
models:
  - name: mart_orders
    config:
      meta:
        table_type: fact          # fact, dimension or other
```

## catalog.yml: the featured set and the categories

A file at the project root (ml.yml's `catalog:` key can move it) says which metrics show first and
under which headings. New projects get this one:

```yaml
# How the Metrics page lists metrics: the featured set and the categories.
# A metric's own config.meta (featured, category) wins over this file. Reference: docs/catalog.md
version: 1
featured: [gross_adds, spend, cpa, predicted_gross_adds]
categories:
  Growth: [gross_adds, predicted_gross_adds, gross_billings]
  Marketing: [spend, cpa, channel_count, visits]
  Currencies: [spend_converted, exchange_rate]
```

| Key | Type | Default | Rule |
|---|---|---|---|
| `version` | `1` | required | |
| `featured` | `all`; a list of patterns; or `{include: all \| [patterns], exclude: [patterns]}` | nothing featured | `exclude` wins over `include`. `featured: []` features nothing. |
| `categories` | a mapping of category name to a list of patterns | none | The order is the page's order. Names: 1 to 40 characters, letters, digits, spaces and `& - / ,`. |

**Patterns** are a metric's name (`gross_adds`), a glob (`spend*`, `*_rate`), `tag:<tag>` (dbt
tags included), `group:<group>` (the dbt group) or `kind:<kind>` (`simple`, `ratio`, `derived`,
`cumulative`, `conversion`).

**Which value wins**, on every surface:

- *Featured:* a cloud override (**Apply now**, while it exists); the metric's own
  `config.meta.featured`; catalog.yml (an exact name in `exclude`, then in `include`; then patterns
  in `exclude`, then in `include`); otherwise not featured. A hidden metric is never featured.
- *Category:* a cloud override; the metric's own `config.meta.category`; catalog.yml (an exact
  name anywhere wins over patterns; among patterns, the first category in the file); the metric's
  dbt group made readable (`growth_team` becomes `Growth team`); otherwise **Other**.

The file is read when asked, not at build: save it while `ml dev` runs and the page redraws at once.
A bundle carries it as the last build saw it, so the cloud shows what was built.

**Checks.** `ml build` reads it in its check step:

| Mistake | What you see |
|---|---|
| A name that matches no metric | `catalog.yml, line 4` / `No metric named gros_adds. Did you mean gross_adds?` (the build fails, like a dashboard naming a missing metric) |
| A pattern that matches nothing | `! catalog.yml, line 7: tag:finance matches no metric.` (printed; the build goes on) |
| A hidden metric featured by name | `catalog.yml, line 3` / `spend_old is hidden (pipeline/models/metrics.yml), so it can't be featured. Remove it here, or unhide it.` |
| One name in two categories | `catalog.yml, line 9` / `gross_adds is in Growth (line 6) and Marketing (line 9). Keep one.` |
| A bad category name | `catalog.yml, line 8` / `"Growth!!" isn't a category name. Use letters, digits, spaces and & - / , (at most 40).` |
| `featured: some` | `catalog.yml, line 3` / `featured is all, a list of metrics, or include and exclude lists.` |
| `featured: "yes"` in a metric's meta | `pipeline/models/metrics.yml: featured on gross_adds must be true or false.` (YAML reads a bare `yes` as true) |
| A key given twice | `catalog.yml, line 4` / `Growth is set twice, on lines 3 and 4. Keep one.` |
| `table_type: facts` on a model | `pipeline/models/marts.yml: table_type on mart_orders must be fact, dimension or other.` |

The file is parsed, never run: no anchors, aliases or YAML tags.

## The Metrics page

- **Search** ranks as you type, over names, labels, synonyms, tags, the dbt group, descriptions,
  semantic models and dimensions. Small typos still match (`refnd` finds refunds) and so do word
  beginnings (`renew` finds renewals). Each result says why it matched: `name`, `label`,
  `synonym: new signups`, `tag: finance`, `dimension: Brand`. `/` jumps to the search box; the
  arrows move through the results and Enter opens one. The count reads `812 metrics · 23 match
  "churn"`, and results come 50 at a time.
- **Facets** narrow the list: Category, Tags, Group, Semantic model, Format and Kind, each with its
  counts, and three switches, Predicted, Plan and Certified. A facet's counts say what each of its
  values would leave, so with one tag picked the others still show what picking them instead gives.
- **Featured.** When the project features any metric, the list opens on Featured with a switch,
  `Featured 4 · All metrics 8` (`?set=all` in the link). A star marks featured metrics everywhere.
- **Kind tiles**, `All 8 · Simple 7 · Ratio 1`, filter by MetricFlow's metric type; their counts
  follow the search and the other filters.
- **Categories.** Without a search the list is grouped under the categories' headings, each with
  its count; with a search, rows are ranked and show their category.

A metric's page adds **About** (synonyms, owner, tags, group, category and its model), **Related
metrics** (its inputs, metrics made from it, metrics sharing its inputs, others in its semantic
model), **Used by** (dashboards and plans) and an **Example query** to copy, for a terminal and as
MCP arguments. Certified metrics have a badge beside their name.

## The Models page

A tab of Metrics (`/models`): every dbt model and seed of the build, labelled **FACT**, **DIM** or
**Other**, with its semantic model, materialization, `about 32,000 rows` (the warehouse's own
estimate, no scan; views have none) and how many metrics and dimensions it holds. How a model is
labelled, first rule first:

| Rule | Label |
|---|---|
| Its `config.meta.table_type` | as written |
| Its semantic model holds metrics (or measures, in the older `semantic_models:` style) | FACT |
| Its semantic model's primary entity is a foreign key in another semantic model, and it holds no metrics | DIM |
| Its name starts with `fct_` or `fact_` (FACT) or `dim_` (DIM) | as named |
| Anything else | Other |

A model's page shows its table, files (with **Open the file** in `ml dev`), semantic model,
primary entity, links out (`→ brand · Brands (dim_brands) · many to one`) and in (`← marketing
links here through brand`), dimensions, the metrics defined on it with their aggregation, and its
columns with their types.

## ml metrics

```
$ ml metrics
  ml metrics · 8 metrics, 4 featured
  Growth
    ★ gross_adds             Gross adds                     count     simple
    ★ predicted_gross_adds   Predicted gross adds           count     simple · predicts gross_adds
      gross_billings         Gross billings                 currency  simple
  Marketing
    ★ spend                  Spend                          currency  simple
    ★ cpa                    CPA                            currency  ratio
      channel_count          Channels                       count     simple
  Currencies
      spend_converted        Spend in the chosen currency   currency  simple
      exchange_rate          Exchange rate                  number    simple

$ ml metrics --search spend
  ml metrics · 3 of 8 metrics match "spend"
    ★ spend             Spend                          currency  simple  name
      spend_converted   Spend in the chosen currency   currency  simple  name
    ★ cpa               CPA                            currency  ratio   description
```

`--search TEXT`, `--tag TAG` (several narrow together), `--featured`, `--category NAME` and
`--kind KIND` narrow the list; `--format json` prints it as data.

## For Claude: search_metrics and describe_metric

Two read-only MCP tools join the six of [mcp.md](mcp.md), so Claude can work in projects with
hundreds of metrics. Viewers reach them too.

| Tool | Arguments | Result |
|---|---|---|
| `search_metrics` | `query` (words), `tags` (all must match), `limit` (1 to 50, default 20), `featured` (true or false), `category` | `{"query", "total", "metrics": [{"name", "label", "description" (at most 200 characters), "format", "kind", "tags", "predicted", "plan", "certified", "featured", "category", "matched"}], "facets": {"tags": [[tag, count]]}, "truncated"}` |
| `describe_metric` | `name` | Its label, description, synonyms, tags, group, owner, certified, format, kind, the definition in words (`"expression": "Spend ÷ Gross adds"`, inputs, filter, window), base grain and grains, dimensions with their kind and type, semantic model, dbt model, relation, file, upstream sources, the dates its data covers, the dashboards and plans that use it, what it predicts or is predicted by, related metrics, an example query (`metrics`, `group_by`, `grain`, `dates`, as `query_metrics` takes them), and where the page puts it (`featured`, `featuredFrom`, `category`, `categoryFrom`) |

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
possessive `'s`: `spend's` is `spend`); every word of a search must match, and a word, even one
letter, also matches the words it begins. A match weighs 4 in the name or label, 3 in a synonym, 2 in a tag or the
group, 1 in the description or semantic model and 0.5 in a dimension; a word's beginning counts for
less, and a typo (within difflib's 0.85, for words of four letters or more) for less again. A search
equal to a metric's name or label adds 10. Certified metrics win ties, then names in order.

### The API (ml dev and the cloud's page API)

| Route | Answer |
|---|---|
| `GET /metrics?search=&tag=&group=&model=&kind=&format=&certified=&predicted=&plan=&featured=&category=&limit=&cursor=` | `{"metrics": [...each with score, matched, tags, group, owner, certified, synonyms, featured, featuredFrom, category, categoryFrom...], "total", "nextCursor", "facets": {"tags", "groups", "models", "formats", "kinds", "featured", "categories", "certified", "predicted", "plan"}, "all", "featured", "categories"}`; each facet's counts ignore its own filter |
| `GET /metrics/{name}` | the metric with `synonyms`, `owner`, `certified`, `tags`, `group`, `related`, `dashboards`, `plans`, `example` (with its `ml query` line), `featured`, `category` |
| `GET /models?search=&type=&limit=&cursor=` | `{"total", "models": [{"name", "semanticModel", "tableType", "tableTypeFrom", "materialized", "rowsAbout", "metrics", "dimensions", "description"}], "facets": {"tableTypes": [["fact", 4], ["dimension", 3], ["other", 4]]}, "nextCursor"}` |
| `GET /models/{name}` | the row with `relation`, `file`, `primaryEntity`, `links` (`out`, `in`), `dimensions`, `metricsDefined`, `columns` |
| `POST /models/{name}/open` | `ml dev` only: opens the model's SQL file in your editor |

### For extensions

- `catalog.register_section(name, writer)`: `writer(project, target, dbt_manifest, engine)` adds a
  key to `catalog.json` at build; `catalog.load(ws).sections[name]` reads it back.
- `catalog.search(ws, query, **filters)`, `catalog.describe(ws, name)` and `catalog.load(ws)` are
  what the routes and tools call; `curation.resolve(ws)` gives each metric's featured flag and
  category.
- On the page, `web/models/page.js` exports `registerModelSection(name, render)` for sections on a
  model's page, and `web/metrics/picker.js` is the one metric picker every page embeds.
