# Parts in other repositories: `ml sync`

A project's dbt project, or any other part of it, can live in a repository of its own. A team
that keeps its dbt project in `acme/analytics-dbt` points `ml.yml` at it, and keeps dashboards,
predictions and jobs in a small repository of their own:

```yaml
# ml.yml in acme/metrics (the repository you connect to the cloud)
version: 1
name: acme-metrics
timezone: America/New_York
pipeline:
  git: https://github.com/acme/analytics-dbt.git
  branch: main
  path: dbt                 # the folder that holds dbt_project.yml; leave out for the repo's root
dashboards: ./dashboards    # folders still work as before
```

```
$ ml sync

  Syncing 1 part

  ✓ pipeline     acme/analytics-dbt@main   1a2b3c4 → 9f8e7d6 (3 new commits)

  ml.lock updated. Commit it so the cloud builds the same commits.
```

From then on `ml build`, `ml dev` and every other command use that commit of the dbt repository.
`ml.lock` is committed, so a pull request that moves a part shows the change, and the cloud builds
exactly the commits in it.

## The `ml.yml` form

`pipeline`, `predictions`, `dashboards`, `ingestion` and `queries` are each a folder, as before, or
a mapping:

| Key | Rule |
|---|---|
| `git` | `https://<host>/<path>`, `ssh://[user@]<host>[:port]/<path>` or `git@<host>:<path>`. No credentials: git uses your own sign-in (a credential helper or an SSH key). |
| `branch`, `tag`, `rev` | Exactly one. `rev` is a full 40-character commit. |
| `path` | The folder inside that repository, written with `/`; leave it out for the repository's root. A pipeline's path is the folder that holds `dbt_project.yml`. |

`ml.yml`, `jobs.yml`, `formats.yml`, `catalog.yml`, `plans/`, `pyproject.toml` and `.dlt/` always
stay in the project's own repository.

## `ml.lock`

Written only by `ml sync`, and committed:

```yaml
# Written by ml sync. Commit it: builds use exactly these commits.
version: 1
parts:
  pipeline:
    git: https://github.com/acme/analytics-dbt.git
    branch: main
    path: dbt
    sha: 9f8e7d6c5b4a39281706f5e4d3c2b1a098f7e6d5
    synced_at: 2026-12-19T10:02:11+00:00
```

When `ml.lock` is missing, or `ml.yml` changed a part's address, ref or path since the last sync,
every command says so and what to do:

```
pipeline comes from another repository, but there's no ml.lock. Run ml sync and commit ml.lock.
ml.lock is out of date for pipeline: ml.yml says branch main, ml.lock was synced for branch develop. Run ml sync and commit ml.lock.
```

A merge that leaves conflict markers in `ml.lock` is fixed by running `ml sync` again: it writes
the file from `ml.yml`.

## `ml sync`

```
ml sync [PART ...] [--check]
```

For each part in another repository (or each one named), `ml sync` finds the commit its ref names
now: a branch's head, a tag's commit (an annotated tag is peeled), or the `rev` as written. It
fetches that one commit into `data/parts/<part>/<sha>/`, checks it, and writes `ml.lock`. The
three newest commits of each part stay under `data/parts/`. If a part can't be synced, its line
says why, nothing else changes, and ml exits 1:

```
  ✗ pipeline     acme/analytics-dbt has a symbolic link at dbt/models/x.sql. The cloud can't build links; replace it with the file.
  ✗ pipeline     git couldn't read https://github.com/acme/analytics-dbt.git: sign-in failed. git uses your own sign-in (a credential helper or an SSH key).

  ml.lock wasn't changed.
```

`ml sync` refuses symbolic links and submodules in the part's folder (the cloud keeps regular files
only), a repository over 200 MB at that commit (the cloud's limit), and a path that isn't in the
commit, with its folders named in the same case (the cloud's disk tells `DBT` from `dbt`). A `rev`
pins exactly that commit: an `ml.lock` whose commit differs is out of date. It needs git: `ml sync needs git. Install it from https://git-scm.com and run this again.`

### In CI: `--check`

`--check` fetches nothing. It exits 1 when `ml.lock` is out of date or a part's branch or tag has
moved, naming each part:

```yaml
# .github/workflows/ci.yml, a step
- run: ml sync --check
```

```
$ ml sync --check

  ✗ pipeline     acme/analytics-dbt@main moved: ml.lock has 1a2b3c4, the branch is at 9f8e7d6

  ml.lock is out of date. Run ml sync and commit ml.lock.
```

When it's current: `✓ ml.lock is up to date (1 part).`

## How commands find a part

| Commands | A locked commit that isn't in `data/parts/` yet |
|---|---|
| `ml build`, `ml ingest`, `ml run`, `ml test`, `ml freshness`, `ml snapshot`, `ml dbt`, `ml export`, `ml check`, `ml sync` | fetched (git and the network) |
| `ml dev`, `ml query`, `ml mcp`, `ml metrics`, `ml dashboards`, `ml targets`, `ml jobs`, `ml bundle` | never fetched, so they start fast and never run git: `pipeline comes from acme/analytics-dbt at 9f8e7d6, which isn't fetched yet. Run ml sync.` |
| any command with `ML_PARTS_OFFLINE=1` (the cloud's runner sets it) | never fetched; `ml sync` refuses to run, and `ml sync --check` still works |

A file inside a part is named by its repository in messages: `acme/analytics-dbt:dbt/models/fct_orders.sql`,
never by its folder under `data/parts/`. `build.json` and `bundle.json` list each part with its
repository, ref, path and commit.

## Working on both repositories at once

`ML_PART_<PART>` uses a local folder instead of the locked commit, one variable per part:

```
$ ML_PART_PIPELINE=../analytics-dbt/dbt ml build

  · pipeline from ../analytics-dbt/dbt (ML_PART_PIPELINE), not ml.lock
  · Add models/predictions/, models/ingestion/, models/plans/ and macros/ml/ to its .gitignore.

  Building acme-metrics
```

A relative folder is read from the project's root. Every command prints the first line (on
stderr, so `ml mcp` and JSON output stay clean); the second comes the first time, because builds
write those generated folders into the pipeline. `build.json` records `"local": true` for the part.
No `ml.lock` is needed for a part that comes from a local folder. The cloud never sets these
variables.

## Git, safely

ml runs git only for `ml sync` and for the commands that fetch, always by its full path (never one
in the current folder; on Windows only `git.exe`), with only the https and ssh transports allowed,
hooks pointed at an empty folder, links checked out as plain files, and no submodules. An address
must start with `https://`, `ssh://` or `git@`, so it can't become an option, and it comes after
`--`. A part's `.gitattributes` runs no filter (Git LFS included): its files come out as committed.
git never sees the variables a git hook sets (`GIT_DIR`, `GIT_INDEX_FILE` and the like), so `ml
build` in a pre-commit hook leaves your own repository alone. Each commit is fetched alone (depth
1), and checked before its files are written. git uses your own sign-in (a credential helper or an
SSH key); ml never asks for or stores credentials.

## In the cloud

An admin links the part's repository once on the repository's page; the cloud builds the commits
in `ml.lock`, or, for an environment that follows the branches of parts, each part's branch head.
Parts in the cloud must be GitHub repositories.

## For code

- `parts.parse_parts(ml_yml_text, lock_text)` reads the part mappings of `ml.yml` and `ml.lock`
  and runs nothing (the cloud calls it); `parts.github_repo(url)` gives `owner/name` for a GitHub
  address.
- `parts.local_override(part, root)` is the `ML_PART_<PART>` folder, or None: a writer writes a
  part's files there, never into `data/parts/`, whose copies `ml.lock` pins.
- `parts.display(path, project)` names a file for messages; `parts.check(project)` gives `ml check`
  its part problems.
