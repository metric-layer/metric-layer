# Working on ml

This is the open-source package with the `ml` command. Two branches: `dev`, where work happens, and
`main`, which every release is cut from. Speed while building is the point; the checks belong to
the release steps.

## What ml is for

- One open-source data project from top to bottom: ingestion, the pipeline (dbt), the semantic
  layer, predictions, dashboards, and MCP so that any AI tool can read the metrics. Everything runs
  and is developed on a person's own computer. The hosted service (its own, private repository)
  takes over the infrastructure for a small price.
- It is for people who already use dbt, its semantic layer above all: keep dbt, drop the paid tools
  around it.
- Claim only what has been shown to work. Before a page, a doc or the README says that a
  warehouse, a version of dbt or a way to sign in works, check that it does.

## While building (almost always)

- Work on `dev`. Make the change, look at it in the browser, give the maintainer the link. That is
  the whole loop.
- `make demo` makes the sample project fresh from this checkout and serves it at
  http://127.0.0.1:4031. The pages in `src/metric_layer/web` are served as they are on disk, so a
  change shows on reload.
- Do not run the test suites, the browser tests, pictures at several sizes, or a second chat to
  review. Do not rewrite docs, the changelog or tests for each change. Run one test only when
  hunting one specific failure.
- Commit to `dev` when the maintainer likes what they see, and push `dev` freely: nothing runs on
  GitHub for it.
- One feature at a time: show it, let the maintainer say keep, change or cut, and finish it before
  the next. No swarm of parallel chats. When two do work at once, each takes its own short branch
  in a worktree outside this folder and merges back into `dev`.
- Usage is limited: no large runs of many agents, and no rounds of reviewers, unless the
  maintainer asks.
- Say things in plain words, and make small changes directly instead of briefing another chat.
- Ask only what is the maintainer's to decide, in plain words. "You decide" means: take the option
  you would recommend, and say which. An answer they already gave counts, in whichever chat and by
  voice too: don't ask again.
- For a question of taste, show a page instead of asking.
- Never drop something that was asked for, or that an earlier round built, without saying so.
- A rule or a preference that should last goes into this file, in a commit to `dev`. Notes a chat
  keeps for itself stay on one computer and are not read by the next chat elsewhere.

## The pages

- Simple above all: it should feel like an Apple product. A page says what a person needs and no
  more.
- Standard words where a developer looks, dbt's where it has one: Columns, Upstream, Downstream,
  Facts, Dimensions, Seeds, Steps. "Group by", never "split by".
- Metrics is for everyone and Developers (Overview, Tables, Exports) is for developers.
- One colour for each kind of thing. Violet is the accent. No yellow or gold. A bookmark is berry
  and is never a star.
- Use the parts that exist and make no second one. A button is `.primary` (what a page or a card is
  for, and whatever makes something new), `.plain` (any other) or either with `.danger`, and `.small`
  in a tight place (`web/ml.css`). The hosted service's `Button.tsx` is the same: change both. No
  menu is the browser's own: `ownMenus()` (`web/controls/select.js`) gives every `<select>` ours.
- A pick, a filter or a fold must never move the page. Safari moves where Chromium doesn't, so a
  part that is drawn again goes through `steadily()` in `web/dom.js`.
- Every page says where it comes from at its top left, over the title: its file, or the folder its
  files are in (`fileLine()` in `web/fileline.js`). A press opens it, and nothing in it is a link. The
  links that say where the page is ("Dashboards > Marketing", "Metrics > Sales") are a line over it.
- A dashboard folder shows a friendly name (`paid_media` is "Paid Media"); a path is shown as it is.
- A name is a link to its page, and a count that stands for more (`+3`) opens what it stands for.
- Dark first; light and a phone have to work too. It has to stay readable in a project with
  hundreds of tables, so nothing draws everything.
- The dashboards, the Metrics list and a metric's page are approved as they are: don't change them
  uninvited.

## Looking in Safari

The maintainer looks in Safari, which shows things Chromium does not. The iOS Simulator works.

- The local server listens on IPv4 only: open `127.0.0.1`, never `localhost`.
- Two quick taps in one place are a double tap to Safari, which zooms the page. Anything that opens
  and closes where it is needs `touch-action: manipulation`.
- An empty date field shows today's date in grey there, and on a phone is drawn small unless it
  has `appearance: none` and a height.
- The simulator cannot show how smooth a real phone is. Say so, and give the maintainer the address
  to try on their own.

## The sample, My Business

`src/metric_layer/template/` is the sample that `ml demo` makes. Change it there and run
`make demo` again; what that makes is in `scratch/demo`, which git ignores and the next run
replaces.

- Plain and familiar on purpose: a small app's traffic, marketing cost, sales and payments, by
  channel. No theme and no brand names: they distract from the product.
- Two dashboards at the top: Company Overview, and Transactions with one row per payment. Six smaller
  ones are in the folders `finance`, `marketing` and `marketing/campaigns`, to show folders. Sales is
  the most important metric and the first chart.
- Metrics and dimensions are named in Title Case. Dates look both ways (the last 12 months and the
  next 2); with no look ahead, no forecast shows.
- The data has shapes and stories: weeks have a rhythm, and one channel struggles while others do
  well.
- People read its code to learn ml, so it has to look like code they would write. Each table's
  `.sql` sits beside a `.yml` of the same name with its columns, dimensions and simple metrics;
  metrics calculated from other metrics are in `models/metrics.yml`. No unexplained abbreviations,
  and no ml internals or data-faking code in the files a reader opens first.
- The hosted service's landing page builds its live dashboard from this sample, by name. A change
  to its dashboards, metrics or names needs a matching look there.
- `metric-layer/demo` on GitHub is a published copy of the sample, refreshed after each release.
  Nothing is developed in it.

## Python of your own

A function marked `@model` in `predictions/<folder>/model.py` reads metrics with `query()` and
returns a table that `ml build` stores. Grow that instead of adding a second way to run Python. A
design to grow it (SQL from model code, a project's own libraries, columns that become metrics) was
proposed on 2026-12-24 and not approved: ask before building it.

## "Release it to staging" (only when the maintainer says so)

1. Update the tests, the docs and `CHANGELOG.md` (under Unreleased) for the whole batch. After a
   change to the sample, search `.github` and `tests/fixtures/windows` for old names.
2. Open a pull request from `dev` into `main`. GitHub runs the checks once, on it. Merge with a
   merge commit.
3. The hosted service then takes that commit: the steps are in its own repository's `CLAUDE.md`.

## Releasing a version (only when the maintainer says so)

A pull request from `dev` into `main` that sets the new version in `src/metric_layer/__init__.py`
and names its section in `CHANGELOG.md`. Wait for its checks: merging it publishes, and publishing
refuses a version whose checks did not all pass (`docs/releasing.md`). Until that pull request, the
version stays as it is on `dev`, whatever the batch holds. A merge into `main` without a new
version changes nothing for people who install ml. After a release, refresh `metric-layer/demo`
with what `ml demo` now makes, by a pull request there.

## What never bends

- Nothing reaches `main` except by a pull request from `dev`. No direct push, no force push.
- This repository is public. Nothing from a private project on this computer goes into it: no
  names, no data, no screenshots, in files, commits, tests, pull requests or outside services.
