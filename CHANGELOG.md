# Changelog

What changed in each release of ml (the `metric-layer` package). Each release is a tag `v<version>`;
its GitHub release has its section here as the notes.

## Unreleased

The sample has dashboards in folders, and every page says where it is in the same way.

### Added

- `ml demo` comes with six more dashboards, in folders: Marketing, with Campaigns in it, and Finance.

### Changed

- A dashboard and a folder of them have links over the title that say where they are (**Dashboards** > **Marketing**),
  as a metric and a table do. The line under the links is only the file, everywhere: a press on any part of it opens
  it. A table's folders are in the Folder menu on **Tables**.
- A dashboard folder shows its name made readable: `paid_media` is Paid Media. Its path is shown as it is, and the
  search finds it by either.

## 0.6.0

Dashboards in folders, a page of its own for each run, and suggestions while you type. Install or upgrade with the
same line as before; your projects are unchanged.

### Added

- **Dashboards** in the sidebar opens a page with a card for each dashboard, in place of the list that was there.
  Dashboards can be kept in folders inside `dashboards/`: the page has a row for each folder, and past a dozen
  dashboards it has a search bar. A dashboard keeps its address when its file moves, so two files can't have the
  same name, and `ml build` says so when they do.
- **Suggestions while you type**, in zsh: with `source <(ml completion zsh)` in `~/.zshrc`, a list opens under the
  line with ml's commands, then your metrics, the dimensions that work for the ones picked, and the date ranges
  with the days they mean today. Tab goes into the list, and nothing is typed for you. It reads the last build,
  never the warehouse.
- `ml query` has color in a terminal: metric names in violet, dates and column names quiet, numbers bold. A pipe,
  `--format csv` and `json`, and `NO_COLOR=1` stay plain.
- Every page says where it comes from, at its top left over the title: its file, or the folder its files are in. A
  press opens the file in your editor. It takes the place of **Open the file** on a dashboard and of **In the
  project** on a table's page.
- For work on ml itself: `make dev` picks up a change to ml's own code by itself. Saving a page reloads the
  browser, and saving Python restarts the server first.

### Changed

- **Runs** is a card for each job: how its last run went, its runs so far as bars, its steps, which light up while
  it runs, and **Run now**. The recent runs are listed under the cards, all of them, the failed ones or one job's.
  A run is a page of its own with its steps, its log and the job's other runs beside them.
- The Metrics and Tables lists use the page's whole width. What was down their side is one row over the list, which
  stays in view while the list scrolls; what it has no room for is behind `+3`. The project's folders are a menu at
  the end of the Tables row.
- On a metric's page, **Group by** lists its dimensions under the entity each belongs to (Channel, Customer,
  Transaction), and a press on the entity groups the chart by its key.
- A press on a link keeps the page you are on until the next one is drawn, and that one fades in. In Developers the
  title and the tabs stay still.
- **Exports** has **Download CSV** beside the title and its columns in the color of what they hold.
- The mark and the name at the top of the sidebar fold it and open it again. **This computer** at its foot is now
  **Theme**: System, Light and Dark. When the project was built is on Runs.
- **Predicted** is a small orange label everywhere it appears.

### Fixed

- A dimension two joins away was listed by a name queries refuse (`channel_group`, not `channel__channel_group`),
  so it could not be grouped or filtered by.
- A long table's rows no longer show past its header or its Total when the page is zoomed in Safari.
- A run or a raw table opened from far down a list began as far down its own page.
- A press on Runs could be lost when news of a run drew the page again under it, the Schedules switch could turn
  itself back, and a live log said its first lines twice.
- The line that says a job is running no longer pushes every page down.
- A job that pull requests start no longer says **By hand**.
- Two or three numbers side by side on a dashboard fill their row.
- With anyio 4.17, which a new install gets, Ctrl+C dropped a request whose query was still running. It gets ml's
  answer again.
- An app that mounts the page and takes it away again gets its element back empty: a page's styles used to stay in
  it, and were missing when the page was mounted there again.

## 0.5.0

Two ways to start: `ml demo` to try ml, and `ml init` for a project of your own.

**When you upgrade:** `ml setup` is gone. Typing it names the two commands that replaced it. Your projects are
unchanged.

### Added

- **`ml demo`** makes My Business, the sample project, in a folder called `demo` or the name you give.
  **`ml demo --open`** also builds it and opens it in your browser: one command from nothing to a dashboard. Run
  again, it opens the one you have.
- **`ml init NAME`** starts a project with no data in it, and so does `ml init` in an empty folder or a new
  repository. It builds as it is, and its README leads to a first metric and dashboard in four small files. In a
  dbt project, `ml init` works as before.
- `--git` in both makes the new project a git repository with a first commit.
- The sample has a model of its own in Python: `predictions/customer_ltv/model.py` learns from every renewal who
  stays, and predicts what each customer will pay over five years. It is the metric `predicted_ltv`, beside CPA in the
  Company Overview's table.

- A metric that a Python file of your own predicts has the **Predicted** tag, like a forecast, and its page names the
  file. ml sees it by itself.
- Lineage: `ml build` writes how everything connects, from sources and seeds to tables, metrics and dashboards, your own
  Python files and forecasts included, to `lineage.json`, and `GET /lineage` answers it.
- **Developers › Overview** is where a project begins, in place of the map of links: a bar that finds any table, metric or
  dashboard, one line of stops from raw data to dashboards, and shelves of places to start (dashboards, bookmarked
  metrics, the tables most is built on, raw data by where it comes in, and the project's areas). A table's page and
  a metric's page carry the same line with the thing on it: what is **Upstream** of it and what is **Downstream**,
  each a count that opens its list. A dimension that tables only join says what it groups the numbers of, on the line and in the
  Tables list (`groups 7 tables`). Nothing draws the whole project, so hundreds of tables stay readable. Linking
  tables is under **Edit links**.
- One colour and one drawing for each kind of thing (raw data, seeds, steps, facts, dimensions, other tables, metrics
  and dashboards, and orange for what is predicted), the same on every page.
- A drawing for each type of column, and `$`, `#` or `%` beside a metric.
- A table's page shows what the project's YAML says of each column, and all of a long description opens over the
  page with its headings and lists. `GET /models/{name}` carries the columns' descriptions, and `GET /lineage` says
  how each metric is calculated and its category, how each table is kept, where a raw table is in the warehouse,
  and which tables a Python file writes: a Python model is named for its table, not its file.
- A table's page has a strip of facts under its description, a small caption over each. What it is: its **Type**
  (Table, View, Incremental table, Dynamic table and so on), each setting the project set for it (**Strategy**,
  **Unique key**, **Cluster by**…) and its **Rows**. Where it is: **In the warehouse** (its full name, with a button
  that copies it), **In the project** (its folders and its file) and **Described in** (the file that describes it).
  `GET /models/{name}` carries the settings as `config`.
- The Tables list has the project's **Folders** down the side, as a tree with their own names and counts; a pick
  is kept in the address (`/models?folder=…`), and a folder on a table's page opens the list there.
- A count that stands for more (`+2`, `+ 10 more`, `2 more`) opens what it stands for, as a small list beside it,
  or a sheet from the bottom on a phone.
- A metric's card says its type in dbt's words (Simple, Ratio, Derived, Cumulative, Conversion), and `GET /lineage`
  says it as `metricKind`.
- **Back** returns to a page as you left it: as far down, and on the Tables list, a table's page and Overview
  with the same lists, shelves, rows and folds open. Where a part that was open comes in late (a table's SQL),
  the page still ends where you left it.
- In the Tables list a kind and a folder filter together (`/models?folder=…&role=fact`), and the two stops of the
  line on Overview that are several kinds open under their own name and number (`?role=tables`, `?role=raw`).
- A column's row opens where it is: all of its description, every table it links to and every metric that counts
  it. Code written in backticks is drawn as code, and a table named that way is a link to its page.
- In a table's SQL the names inside `ref()` and `source()` are links to those tables' pages, and every folder of a
  raw table's file is a link.
- A list shown whole folds back with **Show fewer**, and Escape closes a stop's list.
- An address that names nothing says `No table named …` or `No metric named …`, with the way back to the list.
- **Start at zero**, a switch on a metric's chart: off, the axis shows only the range the numbers are in.
- An app that mounts the page in its own frame (Metric Layer Cloud does) can turn the pages of Developers on there
  with the feature `data`: `mount(element, {chrome: "embedded", features: {data: true}})`. Its bar then reads Metrics,
  **Developers**, where Models and Relationships were tabs of Metrics, and Developers is the place it is in `ml dev`:
  its title and its tabs (Overview, Tables, and Exports where the app has it) at the same addresses, a table's page
  and a metric's page. Off, which is where it starts, such a page is as it was. What only `ml dev` can do stays off there: a file's link copies its path, and **Edit links** shows only
  where the app can open a pull request. The app's API has to answer `GET /lineage`.

### Changed

- `ml setup NAME --dbt-cloud` is now `ml init NAME --dbt-cloud`.
- **Data** in the sidebar is **Developers**, and it opens on **Overview**, then Tables and Exports. The addresses
  are the ones they were (`/relationships`, `/models`, `/exports`).
- One search bar on every page that is searched (the Metrics list, Tables, Overview): full width under the title,
  `Find any of 22 tables`, with the `/` key at its right. `/` jumps to it unless you are typing in another field,
  and Escape empties it.
- The Metrics, Tables and Links pages are easier to read. The Tables list is laid out like the Metrics list: the
  search bar, the kinds of table down the side (Facts, Dimensions, Models, Other tables, Steps, Seeds and Raw data),
  and each row with its **Description**, what it is made from (**Upstream**) and what is built on it
  (**Downstream**), and its **Rows** where the warehouse counted them. A table's page reads top to bottom: what it is, where it sits between raw data and
  dashboards, how it is made, shelves of its metrics, the tables it can be grouped by and the dashboards it shows
  on, its **Columns** under what they are for, and its joins, folded. A metric's page says the way back to raw data
  under its calculation and where it sits under its chart, and ends with how to ask for it and where it is defined,
  without saying again what the page already says. On a table's page the metrics shelf is **Metrics** (the ones
  defined on that table, simple ones first), the tables built straight from it are **Downstream models**, every
  column has its type after its name and the metrics that count it on its row, and the summary is the first
  paragraph of the description.
- The pages say only what is true of the project. A thing with no description says **No description yet**. A
  table is summed up everywhere by the same two numbers, `92 metrics · 9 tables`: the metrics defined on it and the
  tables built straight from it. The way back to raw data follows the input with the shortest way and says **One
  way back to raw data** where there were others, with a `+3` that opens them.
- "Split by" is "Group by" everywhere: on the pages, in messages and in the docs. Links and `by:` work as before.
- Customers from some channels now stay longer than others, so the sample's churn, revenue and lifetime value moved a
  little. Sales, traffic and marketing cost are as they were.
- The sample's pipeline is easier to read. Each table in `models/marts` is a plain select, with its columns,
  dimensions and simple metrics in a file of the same name beside it. Metrics calculated from other metrics are in
  `models/metrics.yml`, and the made-up data is in `models/sample_data`. No metric or dimension changed its
  name. The model `fct_revenue_fx` is now `fct_revenue_by_currency`.
- ml's own dbt macros, like `ml_today()` and `ml_fiscal_columns()`, are no longer files in your project. ml writes the
  ones a project uses to `pipeline/macros/ml/`, which git ignores, before it runs dbt. A project with its own copies
  keeps them.

### Fixed

- **Add a table** no longer offers a table you added since the last build, which the server then refused.
- In a dashboard inside another web page, dates that look ahead fit their button: "Last 90 days + next month".
- A build with one metric says "1 metric run".
- Changing a filter, the grain or what a chart is grouped by no longer moves the page. A browser that was scrolled
  down jumped up, on a dashboard all the way to the top, because each chart is emptied before it is drawn again.
- Seeds, and tables that only other tables are built from, are no longer offered to be set up or suggested as links.
- Safari on a phone no longer zooms the page in when one place is tapped twice quickly, as happens with a control
  that opens and closes where it is.
- An axis that doesn't start at zero no longer writes the same label twice (1.6%, 1.6%): it uses the decimals it needs.
- dbt 2, and the dbt extension for VS Code, no longer report errors in a new project: two metrics and the sources file
  ml writes used forms dbt 2 refuses.
- A box that narrows a shelf or a list finds a thing by anything written on it (its type, its formula, its
  description), not only by its name.
- A table with no metrics says **Joins to** where it said **Group by**, and counts read right for one (`1 table`,
  `grouped by it`).
- Pressing Copy again and again leaves one message, not a pile of them. A long folder name wraps in the Tables
  list's side instead of being cut.
- The first stop of a table's or a metric's line is **Raw data**, as on Overview: it said "Raw table" for a seed
  too. Its list says how many raw tables and how many seeds.
- A model with no description says which kind it is (`A forecast`, `A prediction written in Python`), not both.

## 0.4.2

One fix. Install or upgrade with the same line as 0.4.0.

### Fixed

- The Runs page no longer shows a job as running after it ended. That happened when the job ended in the moment
  the page was drawing itself again, and lasted until the page was reloaded.

## 0.4.1

Two fixes. Install or upgrade with the same line as 0.4.0.

### Fixed

- `ml ingest` no longer calls a load that worked a failure on a busy or small computer. It could stop the loading
  process a moment before it ended by itself (`the ingest process failed after its last source (exit code 3)`),
  and then keep the old data.
- Canceling a queued job while a newer run replaces it no longer says that it runs in another terminal.

## 0.4.0

My Business is the sample, dates look ahead as well as back, one grain changes the whole page, and a chart's
legend picks any set of series. Install or upgrade with the same line:
`curl -LsSf https://metric-layer.github.io/install.sh | sh` on macOS and Linux,
`powershell -ExecutionPolicy ByPass -c "irm https://metric-layer.github.io/install.ps1 | iex"` on Windows.

**When you upgrade:** a dashboard with a forecast stops showing it until its dates look ahead. Give them a part
ahead, like `default: last_90_days_and_next_30_days`.

### Not proven yet

Snowflake and dbt Cloud support were built and tested without a real account of either.

### Added

- **Pick any set of series in a chart's legend**: the first click shows one alone, each click after that
  adds one or takes one away, and Reset shows them all. The picks last through other dates, another
  grain and full screen.
- **A project has a name for people**: `title:` in `ml.yml` (`title: My Store`) is what the page shows
  at the top. Without it, the page makes `name` readable: `my-store` shows as `My Store`. `name` stays
  the one in addresses and the terminal. `ml setup` and `ml init` write both.
- **A metric's dbt tag is its group on the Metrics page**, with no other file: `tags: [customer_success]`
  shows under Customer Success, and so does `customerSuccess`. A forecast is in its metric's group. In
  `catalog.yml`, `categories: [sales, marketing]` puts the groups in order; a mapping still decides
  everything itself. dbt groups read in capitals too: `growth_team` is Growth Team.
- **The page says where a bookmark and a forecast come from**: `Bookmarked in catalog.yml` and `Forecast
  set up in predictions/predictions.yml`, on the metric's page and when you hover the mark or the tag in
  the list. In `ml dev` a click on the file's name opens it.

- **Dates that look both ways**: `last_12_months_and_next_2_months`, in a dashboard's file, on the page
  (Look ahead, in the dates), in `ml query --dates` and for AI tools. Totals and comparisons read the
  part up to today; only forecasts use the days after it.
- **A table can list single things**, like every payment: its `by` takes a date with a grain
  (`metric_time__hour`) and up to 12 columns. A table of more than 25 rows scrolls inside its card.

### Changed

- **A forecast shows only when the dates look ahead.** It used to run past today on its own, whatever
  the dates said. To keep it on a dashboard, give the dates a part ahead: `default:
  last_90_days_and_next_30_days`. By week, month, quarter and year it now shows whole periods only,
  starting with where the one we are in is heading.
- **`ml setup` makes My Business**, the numbers of a small app business: traffic, marketing cost, sales,
  churn and payments since 2023, with two dashboards, Company Overview and Transactions. Weeks have a
  shape, and channels have stories: Social's CPA climbs while Video takes off.
  It replaces the online store and its four brands. The exchange rates are still there as metrics.
- **The grain switch changes the whole dashboard.** Picking Quarter now also changes the small lines
  on stats and in tables, and the charts whose block has a `grain:` of its own, which used to stay
  by week. A block's `grain:` and `sparkline:` say where it starts. A block that also pins its
  `dates:` keeps its own grain. A dashboard whose blocks all have a grain of their own now shows the
  switch; `options: [week]` under `grain:` takes it away.
- **Charts draw whole periods, plus the one we are in so far**, the same way for every metric. The axis
  says `Dec so far`, and its open marker is always joined to the line; for totals it used to stand alone.
  A week or a month that the dates cut short is left out, and the footer says so.
- **Titles and labels follow the grain**: `Weekly revenue` reads `Quarterly revenue`, and `Orders by
  week` reads `Orders by quarter`. A sparkline column without a label is named by its grain:
  `Weekly Revenue`.
- **Names in capitals stay in capitals** in sentences and forecasts: Net Revenue makes `Predicted Net
  Revenue`. A name like Net revenue still makes `Predicted net revenue`.
- The small line on a stat keeps one height, and fills the card's width when it drops under the number.
  A stat's last line no longer says `1 row`.
- A small line by day shows four weeks, not 12 days, unless the file sets `periods`. A table of more than
  eight columns wraps long names in its header.
- A split chart leaves out values with no numbers, in its legend too, and a table with no bar beside it
  takes the whole row.
- **The browser's tab says only the page's name**: `Store Overview`, not `Store Overview · ml`.

### Fixed

- The first dashboard `ml dbt-cloud sync` writes is the same on every computer. It used to depend on the order
  files were on the disk, and could open with an error.
- Suggesting links between tables stays quick with hundreds of them: it no longer builds millions of pairs.

## 0.3.0

`ml init` for the dbt project you already have, a simpler local app, and an online store as the sample.
Install or upgrade with the same line:
`curl -LsSf https://metric-layer.github.io/install.sh | sh` on macOS and Linux,
`powershell -ExecutionPolicy ByPass -c "irm https://metric-layer.github.io/install.ps1 | iex"` on Windows.

### Not proven yet

Snowflake and dbt Cloud support were built and tested without a real account of either.

### Added

- **`ml init`, for a dbt project you already have**: run it in the project's folder, then `ml build` and
  `ml dev`, and see your own metrics. It reads `dbt_project.yml` and `profiles.yml` as dbt does, writes
  `ml.yml` beside the project and changes none of its files; `--dashboards` adds a first dashboard. It
  works with DuckDB and Snowflake profiles and with both of dbt's metric formats, and says so plainly
  for a warehouse ml doesn't support. If a time spine or metrics are missing, it offers to write them.
  Snowflake has not been tried on a real account.
  ([dbt projects](https://github.com/metric-layer/metric-layer/blob/main/docs/dbt.md))
- **Builds of such a project** read its raw tables from its own DuckDB file, which ml never writes to,
  leave out a metric that doesn't work instead of failing, and give metrics a number format and
  dimensions a label when they have none.
- **`ml.yml`** takes `dbt:` (`target`, `vars`, `version_check`), and `sources_from` and `profile` under a
  DuckDB target.
- `method: recent_weekday_average` for predictions: the same weekday over the last 6 weeks, so a
  forecast follows a metric that grows or has seasons.
- **The small lines can be read**: hover, tap or use the arrow keys on a stat's or a table's sparkline
  for each period and its value.
- `mount()` takes `embed` (some of a dashboard's blocks and controls, for a web page) and `fetch`
  (the page's calls answered by the host).

### Changed

- **The sample project is an online store**: four made-up brands (Moonmug coffee, Snackhound dog
  treats, Sockadoodle socks and Fernbuddy house plants), one row per order, and the metrics revenue,
  orders, average order value, refunds and refund rate. Projects you already made stay as they are.
- **An unfinished period no longer looks like a fall.** On a line or area of a metric that adds up,
  the week, month or day still under way is an open marker on its own, with no line running down to it.
- **`ml dev` has the cloud's sidebar**, with four places: Dashboards (the project's own listed under
  it), Metrics, Data and Runs, and Connect AI at the foot. **Data** holds Tables, Links and Exports
  (they were Models, Relationships and Exports); Runs was Jobs, and Connect AI was MCP. Every address
  is the same. The build time, theme, Refresh and where the data lives are under **This computer**. It
  collapses to icons and remembers that; on a phone it is a sheet behind a menu button.
- Dashboards stack their cards by the room they have, not the window's width.
- **A new mark**: "ml" on three sheets, violet, pink and amber, in the app, the browser's tab, the install
  page and the README.
- **The mark's violet is the accent**: links, buttons, what is selected and the focus ring. Charts keep
  their colours, so data stays blue and never looks like a link. The brand's colours are set in one
  block at the top of `web/ml.css`.
- **The gold is gone from the charts**: the third series colour (`series-3`) is a deep sea blue, pale in the
  dark theme, and as easy to tell from the others as the gold was.
- **A forecast says how good it is in plain words**: `Off by 7.4% a day when tested`, on its chart, its
  stat and in a footnote (it was `Held-out error 7.4% a day`).
- **A metric's page leads with its calculation**: `Avg order value = Revenue ÷ Orders`, where each part
  opens in place to its own calculation, down to the column, the table and the SQL that makes it.
  Filters and time windows are said in words. Then the number, its change and one chart (now with a CSV
  download); what it can be split by, where it is used, related metrics and everything for developers
  are folded below. `describe_metric` and the API say the calculation in the same words.
- **A plainer metrics list**: name, description, how it's calculated, and what it can be split by (the
  first two, then `+N`, a searchable list). Up to 20 metrics it is only the list. With more, a search,
  the categories with their counts and one Filter button lead, and it opens on the featured metrics
  (`?set=all` is every metric; old links still draw the same metrics). `ml metrics` lists the featured
  ones first in each category.
- Featured metrics wear a bookmark instead of a star, in a second colour set on one line
  (`--second-base` in `web/ml.css`). The metrics pages have no yellow any more.
- **Sample data is said where it shows**: a dashboard or metric that reads a source still on the sample
  it shipped with says so, and how to load the real data, instead of a banner on every page.
- The sample's dashboards offer day, week, month, quarter and year.
- A secret written out under a DuckDB target's `settings:` in `ml.yml` is refused, with its line, as it
  already was for Snowflake. Read it from a variable: `"{{ env_var('S3_SECRET') }}"`.
- `ml dev` notices changes in a dbt project that isn't in `pipeline/`.

### Fixed

- A metric stored by timestamp and one stored by day (its own forecast, for example) can be asked for
  in one query: `ml query revenue predicted_revenue --grain day` ended in an error.

## 0.2.0

The first public release, on GitHub. Install it with:
`curl -LsSf https://metric-layer.github.io/install.sh | sh` on macOS and Linux,
`powershell -ExecutionPolicy ByPass -c "irm https://metric-layer.github.io/install.ps1 | iex"` on Windows.

### Not proven yet

Snowflake and dbt Cloud support were built and tested without a real account of either.

### Added

- **Ingestion with dlt** (`ml ingest`): each file in `ingestion/` is a source that loads data from
  an API or another system into a raw store your dbt models read, so `ml build` stays offline. A
  source's settings file adds a history floor, a lookback, a schema rule, freshness and checks that
  run before new data replaces the old; `--start` and `--end` backfill a range, and `--dev` tries a
  source without touching the raw store. On DuckDB a run is all or nothing; on Snowflake, each source.
  ([ingestion](https://github.com/metric-layer/metric-layer/blob/main/docs/ingestion.md))
- **Jobs**: `jobs.yml` lists what to run and when. `ml run JOB` runs one step by step, retrying a
  failed step if the job asks (`--from-step` starts later, `--events` writes each step as JSON), and
  `ml jobs` shows each job's triggers and next runs.
  ([jobs](https://github.com/metric-layer/metric-layer/blob/main/docs/jobs.md))
- **Schedules on your computer**: `ml dev --schedule` and `ml schedule` run `jobs.yml`'s schedules,
  and the page's Jobs view shows each run with its live log.
  ([schedules](https://github.com/metric-layer/metric-layer/blob/main/docs/schedules.md))
- **The rest of dbt**: `ml test`, `ml build --test`, `ml build --select/--exclude`, `ml freshness`,
  `ml snapshot`, `ml dbt` and dbt packages, each keeping a build all or nothing; `ml bundle` packs
  the last build without rebuilding, and `ml bundle --restore` makes a bundle the current build.
  ([dbt steps](https://github.com/metric-layer/metric-layer/blob/main/docs/dbt-steps.md))
- **Targets and Snowflake**: the same project builds into and serves from another DuckDB file or a
  Snowflake schema (`--target`, `ml targets`), all or nothing, signing in as a builder that writes
  and a reader that only selects (the `snowflake` extra).
  ([Snowflake](https://github.com/metric-layer/metric-layer/blob/main/docs/snowflake.md),
  [targets](https://github.com/metric-layer/metric-layer/blob/main/docs/targets.md))
- **Parts in other repositories**: `ml.yml` can point at a dbt project, or any other part of a
  project, kept in a repository of its own; `ml sync` fetches it.
  ([parts](https://github.com/metric-layer/metric-layer/blob/main/docs/parts.md))
- **The dashboard page in `ml dev`**: a new page for dashboards, with filters that exclude values,
  take number ranges, keep or drop blanks, keep only what passes a metric condition, or switch on a
  named group of conditions. `ml query` takes the same filters (`--filter`, `--where`), and
  `--dates`, `--as-of`, `--order`, `--format` and `--output`.
  ([dashboards](https://github.com/metric-layer/metric-layer/blob/main/docs/dashboards.md),
  [filters](https://github.com/metric-layer/metric-layer/blob/main/docs/filters.md))
- **The metric catalog**: search, featured metrics, categories and models, on the Metrics and
  Models pages, in `ml metrics` (`--search`, `--tag`, `--featured`, `--category`, `--kind`) and in
  the AI tools.
  ([catalog](https://github.com/metric-layer/metric-layer/blob/main/docs/catalog.md))
- **MCP while `ml dev` runs**: `ml dev` also serves the AI tools at `http://localhost:4000/mcp`, and
  its MCP page shows what to add to Claude, with your paths, and a live log of every call.
  ([MCP](https://github.com/metric-layer/metric-layer/blob/main/docs/mcp.md))
- **Data-lake sources**: a settings file, with no Python, loads Parquet, CSV, JSON Lines, Iceberg or
  Delta from S3, Google Cloud Storage, Azure or a folder (the `lake` extra).
  ([lake](https://github.com/metric-layer/metric-layer/blob/main/docs/lake.md))
- **Relationships and new models**: the Relationships page shows how your tables join and writes the
  YAML for a link, and `ml generate` writes staging models, semantic models and marts.
  ([relationships](https://github.com/metric-layer/metric-layer/blob/main/docs/relationships.md))
- **Exports**: dbt saved queries become tables or views at every build, and `ml dev` downloads each
  as CSV. ([exports](https://github.com/metric-layer/metric-layer/blob/main/docs/exports.md))
- **Comparisons and calendars**: charts and tables compare with an earlier period, and metrics show by
  hour, minute, second or fiscal period.
  ([comparisons](https://github.com/metric-layer/metric-layer/blob/main/docs/comparisons.md),
  [calendars](https://github.com/metric-layer/metric-layer/blob/main/docs/calendars.md))
- **dbt Cloud's Semantic Layer**: a `dbt_cloud` target and `ml dbt-cloud sync` read metrics from a dbt
  Cloud environment. ([dbt Cloud](https://github.com/metric-layer/metric-layer/blob/main/docs/dbt-cloud.md))
- **`ml format`**: every YAML file ml reads in one style, comments kept.
  ([format](https://github.com/metric-layer/metric-layer/blob/main/docs/format.md))
- **Windows**: ml runs natively on Windows 10 and 11.
  ([Windows](https://github.com/metric-layer/metric-layer/blob/main/docs/windows.md))
- **Installers**: `install.sh` (macOS and Linux) and `install.ps1` (Windows) install uv if needed,
  then ml from this repository. On Windows shells (Git Bash, MSYS2, Cygwin),
  `install.sh` gives the PowerShell line.

## 0.1.0

The first version, as a tag on GitHub only: `ml setup` with sample data, `ml build` (the dbt
pipeline, predictions and checks, swapped in only when everything passes, and `--bundle`),
`ml query`, `ml dev` with dashboards from YAML files, `@model`, and `ml mcp` with six tools for AI
clients.
