# Working on ml

This is the open-source package with the `ml` command. Two branches: `dev`, where work happens, and
`main`, which every release is cut from. Speed while building is the point; the checks belong to
the release steps.

## While building (almost always)

- Work on `dev`. Make the change, look at it in the browser, give the maintainer the link. That is
  the whole loop.
- `make demo` makes the sample project fresh from this checkout and serves it at
  http://127.0.0.1:4031 (127.0.0.1, not localhost: the maintainer looks in Safari). The pages in
  `src/metric_layer/web` are served as they are on disk, so a change shows on reload.
- The sample is `src/metric_layer/template/`: change it there and run `make demo` again. What it
  makes is in `scratch/demo`, which git ignores and the next run replaces.
- Do not run the test suites, the browser tests, pictures at several sizes, or a second chat to
  review. Do not rewrite docs, the changelog or tests for each change. Run one test only when
  hunting one specific failure.
- Commit to `dev` when the maintainer likes what they see, and push `dev` freely: nothing runs on
  GitHub for it.
- When two chats work at once, each takes its own short branch in a worktree outside this folder
  and merges back into `dev`.
- Say things in plain words, and make small changes directly instead of briefing another chat.
- Ask only what is the maintainer's to decide, in plain words. "You decide" means: take the option
  you would recommend, and say which.
- Never drop something that was asked for, or that an earlier round built, without saying so.

## The pages

- Simple above all: it should feel like an Apple product. A page says what a person needs and no
  more.
- Standard words where a developer looks, dbt's where it has one: Columns, Upstream, Downstream,
  Facts, Dimensions, Seeds, Steps. "Group by", never "split by".
- Metrics is for everyone and Developers (Overview, Tables, Exports) is for developers.
- One colour for each kind of thing. Violet is the accent. No yellow or gold. A bookmark is berry
  and is never a star.
- A pick, a filter or a fold must never move the page. Safari moves where Chromium doesn't, so a
  part that is drawn again goes through `steadily()` in `web/dom.js`.
- A name is a link to its page, and a count that stands for more (`+3`) opens what it stands for.
- Dark first; light and a phone have to work too. It has to stay readable in a project with
  hundreds of tables, so nothing draws everything.

## "Release it to staging" (only when the maintainer says so)

1. Update the tests, the docs and `CHANGELOG.md` (under Unreleased) for the whole batch.
2. Open a pull request from `dev` into `main`. GitHub runs the checks once, on it. Merge with a
   merge commit.
3. The hosted service then takes that commit: the steps are in its own repository's `CLAUDE.md`.

## Releasing a version (only when the maintainer says so)

A pull request from `dev` into `main` that sets the new version in `src/metric_layer/__init__.py`
and names its section in `CHANGELOG.md`. Wait for its checks: merging it publishes, and publishing
refuses a version whose checks did not all pass (`docs/releasing.md`). Until that pull request, the
version stays as it is on `dev`, whatever the batch holds.

## What never bends

- Nothing reaches `main` except by a pull request from `dev`. No direct push, no force push.
- This repository is public. Nothing from a private project on this computer goes into it: no
  names, no data, no screenshots, in files, commits, tests, pull requests or outside services.
