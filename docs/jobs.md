# Jobs: jobs.yml, `ml run` and `ml jobs`

A job is a list of ml commands and what starts it. `jobs.yml`, next to `ml.yml`, lists a
project's jobs. `ml run JOB` runs one on your computer; the cloud runs the same file for
each environment, on a push, on a schedule, after another job, or when you click Run now.

```yaml
# Jobs: what the cloud runs for each environment, and what `ml run <job>` runs here.
# Steps are ml commands only. Run now in the cloud always works.
version: 1
jobs:
  daily:
    title: Daily refresh              # optional; shown in the cloud
    steps:
      - ml ingest
      - ml build
    schedule: "30 15 * * 1-5"         # cron: minute hour day-of-month month day-of-week
    timezone: Europe/London           # for the schedule; default UTC
    retries: 1                        # re-run a failed step once; 0 to 3, default 0

  build:
    steps:
      - ml build
    on_push: true                     # when the environment's branch gets a push

  backfill:
    steps:
      - ml ingest exchange_rates --full-refresh
      - ml build
    environments: [production]        # only these cloud environments; default: all
    timeout: 45m                      # default 20m, at most 60m

  hourly_rates:
    title: Exchange rates, hourly on weekdays
    steps:
      - ml ingest exchange_rates
      - ml build --select +fct_revenue_by_currency   # part of the pipeline: these models and what they read
    schedule: "0 * * * 1-5"

  slow_models:
    title: Slow models, after the daily refresh
    after: daily                      # runs when daily succeeds in the same environment
    steps:
      - ml build --select tag:slow
```

`ml demo` writes a `jobs.yml` with three jobs: `daily` (`ml ingest`, then `ml build`, on
weekday afternoons), `build` (`ml build` on every push) and `ci` (`ml build` on each pull
request). A new project from `ml init` has the last two. A project without `jobs.yml` has one
job, `build: {steps: [ml build], on_push: true}`.

## Settings

| Key | Type | Default | Rule |
|---|---|---|---|
| `version` | `1` | required | |
| `jobs` | mapping | required | Job names start with a lowercase letter and use lowercase letters, digits, `_` and `-`, at most 40 characters. |
| `title` | text | the name | Shown in the cloud. One line. |
| `steps` | list of text | required | 1 to 10 ml commands (below). |
| `schedule` | cron text, or a list of them | none | Five fields, in quotes. At most 20 per job; a job runs at most once every 15 minutes. |
| `timezone` | IANA name | `UTC` | The schedule's zone, spelled exactly (`Europe/London`). Only with `schedule`. |
| `on_push` | true or false | false | Run when the environment's branch gets a push. |
| `on_pull_request` | true or false | false | Run in the cloud's pull-request environments, at the pull request's head (below). |
| `after` | a job name | none | Run when that job succeeds in the same environment, at the same commit. |
| `environments` | list of names | all | The cloud environments the job runs in. |
| `retries` | 0 to 3 | 0 | A failed step runs again, up to this many times. |
| `timeout` | `<n>m` | `20m` | 1m to 60m. The cloud stops a job that runs longer; `ml run` only says so. |

There is no `on:` key on purpose: YAML reads an unquoted `on` as `true`.

## Steps

Steps are ml commands, never shell commands. Each step is read the way your shell would
split it, then by ml's own command-line parser, so a step is valid exactly when the
command is.

| Step | Allowed flags |
|---|---|
| `ml ingest [SOURCE ...]` | `--full-refresh`; `--start DATE` and `--end DATE` (a backfill of one source, ISO dates, at most 3,660 days); `--lookback DURATION` (`7d`, or `12h`; 1 hour to 90 days) |
| `ml build` | `--select SELECTOR ...`, `--exclude SELECTOR ...`, `--test`. A build already runs the tests of each model it builds (dbt build); `--test` runs every test again on the finished build, after the check, and swaps it in only if they pass (docs/dbt-steps.md) |
| `ml test` | `--select`, `--exclude`: dbt's tests on the current build |
| `ml freshness [SOURCE ...]` | — |
| `ml snapshot` | `--select`, `--exclude` |
| `ml export [NAME ...]` | — |
| `ml dbt run-operation MACRO` | `--args JSON` (a JSON object of at most 4 KB) |
| `ml dbt compile`, `ml dbt ls` | `--select`, `--exclude` |
| `ml dbt docs generate`, `ml dbt parse`, `ml dbt debug` | — |
| `ml dbt-cloud sync` | `--timeout SECONDS` (1 to 3,600; default 900), `--no-lineage` |

Refused, each with its fix:

| Step | Why |
|---|---|
| `--target` | The target comes from the environment; leave out --target. |
| `--bundle`, `ml bundle` | The cloud bundles each build itself. |
| `ml bundle --restore` | The runner restores builds itself. |
| `ml ingest --dev` (and `--keep`) | --dev is for trying a source on your computer. |
| `ml sync` | The cloud reads ml.lock; run ml sync on your computer and commit ml.lock. |
| `ml run` | A step can't run another job; give the second job `after:`. |
| `ml dbt run`, `build`, `seed` | Use ml build: it builds into a copy and swaps it in, so a failure changes nothing. |
| `ml dbt snapshot`, `test`, `source freshness` | Use ml snapshot, ml test, ml freshness. |
| `ml dbt deps` | ml build runs dbt deps itself when packages change. |
| `ml dbt retry` | Use ml run --from-step, or Rerun from step in the cloud. |
| `ml dbt show` | Use ml query, or the Metrics page's SQL view. |
| `ml dbt clone`, `init`, `clean` | Not available through ml. |

Write flags in full: `--select`, not `--sel`, so a flag a later ml adds can't make your
file ambiguous. Source names are the file names in `ingestion/`: a lowercase letter, then
lowercase letters, digits and `_`, at most 40 characters. Export names follow dbt's saved
queries (`^[a-z_][a-z0-9_]{0,62}$`). A step is at most 5,000 characters and 100 words, on one
line. Put a step in quotes when it holds `: ` or a comma in a `[ ]` list, as YAML would read
those itself: `- "ml dbt run-operation grant --args '{\"role\": \"BI\"}'"`.

ml stores each step in one form: `ml ingest --full-refresh exchange_rates` becomes
`ml ingest exchange_rates --full-refresh`.

### Building part of the pipeline

`ml build --select` and `--exclude` take dbt node selectors: `fct_orders`,
`+fct_revenue_by_currency` (a model and what it reads), `fct_orders+` (a model and what reads it),
`tag:slow`, `path:models/currencies`, `fct_a,fct_b` (models in both). At most 20 per flag. A
selector uses letters, digits and `_ . : + * @ / , -`, and doesn't start with `-`.

A partial build starts from a copy of the current build: ml copies the warehouse, has dbt
build only the selected models, then runs the predictions and the checks in full (they
read metrics, which may span models), and swaps the result in as a full build does. So
it needs a full build first:

```
Nothing built yet for target local. Run a full ml build first; --select builds part of an existing build.
```

## When jobs run

- **On a push** to the environment's branch, with `on_push: true`.
- **On a schedule**: each `schedule` is a cron text in the job's `timezone`.
- **After another job**: `after: daily` runs the job when `daily` succeeds in the same
  environment, at the same commit. It may be combined with `schedule` and `on_push`.
  Chains can't loop back on themselves.
- **On a pull request**, with `on_pull_request: true`: the cloud builds each pull request
  into a temporary environment, at the pull request's head, and runs only these jobs there
  (no schedules, no push jobs). `environments:` names the environment the pull request
  targets, so `[production]` covers Production's pull requests. An `after` chain runs there
  when both jobs have `on_pull_request`. When no job has it, the cloud runs
  `pull_request: {steps: [ml build]}`, so then no job of yours may be called `pull_request`.
- **By hand**: Run now in the cloud, or `ml run` here. A job with no trigger runs only
  this way.

The cloud starts jobs, and so do `ml dev --schedule` and `ml schedule` on your computer
([schedules.md](schedules.md)). `ml run daily` runs `daily` alone: it lists the jobs that
run after it, which a scheduler would start next.

### Schedules

Five fields: minute (0 to 59), hour (0 to 23), day of the month (1 to 31), month (1 to
12 or `JAN` to `DEC`) and day of the week (0 to 7 or `SUN` to `SAT`; 0 and 7 are Sunday).
Each field takes `*`, a value, a range (`1-5`), a list (`1,15`) and steps (`*/15`,
`0-30/10`, `5/10`). An open range of weekdays stops at Saturday, so `1/2` is Monday,
Wednesday and Friday. Put the text in quotes: YAML reads a value starting with `*` as
something else.

When both day fields name days (neither starts with `*`), a day matches when either does:
`0 9 1 * 1` runs on the 1st of each month and on every Monday. When either starts with
`*`, a day must match both.

A schedule runs at most once every 15 minutes, and so do a job's schedules together. Two
texts that mean the same times (`*/15` and `0-59/15`) are one schedule.

### Daylight saving

Schedules follow the clock of their time zone, and the day the clocks change works like
this:

- A time that doesn't exist that day (the clocks spring forward) runs at the next valid
  minute. `30 1 * * *` in Europe/London runs at 02:00 BST on 29 March 2026.
- A time that happens twice (the clocks fall back) runs once, the first time, for
  schedules that run at most once an hour: `30 1 * * *` in Europe/London runs at 01:30
  BST on 25 October 2026, not again at 01:30 GMT. A schedule that runs more often follows
  elapsed time, so `*/15 * * * *` runs every 15 minutes through both passes of the
  repeated hour.

On the two days a year the clocks change, these rules can put two runs closer than 15
minutes: `0,55 1 * * *` in New York runs at 01:55 EDT and again at 01:00 EST, five minutes
later, on 1 November 2026.

`ml jobs` and the cloud compute fire times with the same code, so they always agree.

## `ml run`

```
ml run JOB [--target NAME] [--events PATH] [--from-step N]
ml run --job-file PATH [--target NAME] [--events PATH] [--from-step N]
```

`ml run` takes the project lock, runs the job's steps in order in one process, retries a
failed step as `retries` says, and stops at the first step that still fails.

```
$ ml run daily

  Job daily · 2 steps

  ── 1/2  ml ingest
  ✓ exchange_rates   rates: 90 new rows, 2,580 in all · 1.2 s
  ── 2/2  ml build
  ✓ 1/3  pipeline     8 models, 3 sample tables
  ✓ 2/3  predictions  predicted_sales (848 rows, held-out error 3.2%)
  ✓ 3/3  check        8 metrics run, 4 dashboards valid

  Job daily passed in 9.4 s.
  Next in the cloud: slow_models runs after daily.
```

When a step fails:

```
  ── 2/2  ml build
  ✗ 1/3  pipeline
  ✗ Step 2/2 (ml build) failed.
    pipeline/models/currencies/fct_revenue_by_currency.sql, line 12
    No column named amont in fct_orders. Did you mean amount?

  Job daily stopped. Nothing after step 1 ran.
```

- `--from-step N` starts at step N (counting from 1) and says so:
  `Starting at step 2 of 2 (ml build).` The cloud's **Rerun from step N** uses it.
- `--job-file PATH` runs a job given as JSON instead of reading `jobs.yml`:
  `{"name": "daily", "title": "Daily refresh", "steps": ["ml ingest", "ml build"],
  "retries": 1, "timeout_minutes": 20}`. `name` and `steps` are required; the others
  default as in `jobs.yml`. The steps are checked with the same rules and messages. The
  cloud's runner runs each run's own copy of its job this way, so a broken or changed
  `jobs.yml` doesn't change what a run does.
- `--events PATH` also writes one JSON line per event to PATH (below).
- A job's `timeout` isn't enforced here; `ml run` says when a job took longer.

Exit codes: 0 when every step passed; 1 when a step failed (or another command holds the
project); 2 when the job can't run at all: an unknown job, an invalid `jobs.yml` or job
file, or a `--from-step` past the last step. The cloud's runner tells "this commit can't
run this job" from "a step failed" this way.

```
$ ml run dayly

  No job named dayly in jobs.yml. Did you mean daily?

$ ml run daily --from-step 3

  --from-step 3, but daily has 2 steps.
```

### Events

`--events PATH` writes JSON lines next to the human output, flushed as they happen, for a
runner to follow:

```json
{"event": "job_started", "job": "daily", "steps": ["ml ingest", "ml build"], "from_step": 1, "at": "2026-12-18T15:30:02+00:00"}
{"event": "step_started", "index": 1, "command": "ml ingest", "attempt": 1, "at": "2026-12-18T15:30:02+00:00"}
{"event": "step_finished", "index": 1, "command": "ml ingest", "attempt": 1, "ok": true, "seconds": 1.4, "warnings": ["rates: 0 new rows (min_new_rows 1)"], "at": "2026-12-18T15:30:04+00:00"}
{"event": "step_started", "index": 2, "command": "ml build", "attempt": 1, "at": "2026-12-18T15:30:04+00:00"}
{"event": "step_finished", "index": 2, "command": "ml build", "attempt": 1, "ok": false, "seconds": 3.2, "warnings": [], "error": "pipeline/models/currencies/fct_revenue_by_currency.sql, line 12\n...", "at": "2026-12-18T15:30:07+00:00"}
{"event": "job_finished", "job": "daily", "ok": false, "failed_step": 2, "seconds": 4.6, "at": "2026-12-18T15:30:07+00:00"}
```

Step indexes count from 1, as everywhere. `steps` in `job_started` lists every step of the
job, and `from_step` says where this run began. Each attempt of a step has its own
`step_started` and `step_finished`: a failed attempt that will be tried again is followed
by a `step_started` with the next `attempt`. `step_finished` always carries `warnings`, a
list (a source check that warned, a stale source). `failed_step` is `null` when the job
passed. Times are UTC. When another command holds the project, `ml run` exits 1 before
writing any event.

A long step may also report progress, which the cloud shows live (`ml dbt-cloud sync`
writes one per page it fetches):

```json
{"event": "step_progress", "step": 1, "message": "metrics: page 2 of 3", "done": 400, "total": 642, "at": "…"}
```

A step's own code reports both through `metric_layer.jobs.progress(message, done=None,
total=None)` and `metric_layer.jobs.warn(text)`; outside `ml run --events` they do nothing.

On a `dbt_cloud` target, a job with any step but `ml dbt-cloud sync` is refused before it
starts: `dbt_cloud reads metrics from dbt Cloud, which builds your project. Run ml dbt-cloud
sync to fetch its metrics.`

## `ml jobs`

```
$ ml jobs

  jobs.yml · 5 jobs

  daily          Daily refresh
    steps        ml ingest → ml build
    triggers     schedule 30 15 * * 1-5 (Europe/London)
    next runs    Mon 21 Dec 15:30 GMT · Tue 22 Dec 15:30 GMT
    retries 1

  build
    steps        ml build
    triggers     push

  backfill
    steps        ml ingest exchange_rates --full-refresh → ml build
    triggers     manual only
    production only · timeout 45m

  ...

  Schedules run here with ml schedule; pushes run in the cloud. Run a job here with ml run JOB.
```

Triggers are `push`, `pull request`, `schedule …` and `after …`; next runs are shown in the job's own time zone. `ml jobs --json` prints the parsed file
(`{"file", "implicit", "jobs": [{"name", "title", "steps", "schedules", "timezone",
"on_push", "after", "environments", "retries", "timeout_minutes", "line", "on_pull_request"}]}`).

The cloud doesn't read a `jobs.yml` larger than 100 KB; `ml jobs` and `ml run` still do,
and say so.

## Mistakes, and what ml says

Every mistake names the file, the line and the fix:

```
jobs.yml, line 10
Unknown setting shedule. Did you mean schedule?
(If this is a new setting, it may need a newer ml; you have 0.4.2.)
```

| Mistake | Message |
|---|---|
| `- dbt run` | `Steps run ml commands only, like "ml build". Shell commands such as "dbt run" aren't allowed.` |
| `- ml buld` | `Unknown step "ml buld". Steps are ml ingest, build, test, freshness, snapshot, export, dbt or dbt-cloud sync. Did you mean ml build?` |
| `- ml build --target prod` | `The target comes from the environment; leave out --target.` |
| `schedule: "30 25 * * *"` | `"30 25 * * *" isn't a valid schedule: the hour must be 0 to 23.` |
| `schedule: "*/5 * * * *"` | `"*/5 * * * *" runs every 5 minutes. A schedule can run at most once every 15 minutes.` |
| `timezone: Europe/Londn` | `Unknown time zone Europe/Londn. Did you mean Europe/London?` |
| `timezone` without `schedule` | `timezone only applies to a schedule. Add schedule:, or remove timezone.` |
| `after: dayly` | `after names dayly, but there's no such job. Did you mean daily?` |
| `a` after `b`, `b` after `a` | `after makes a loop: a runs after b, which runs after a. Remove one of them.` |
| `--select 'fct;rm'` | `"fct;rm" isn't a dbt selector. Selectors use letters, digits and _ . : + * @ / , - (not first)` |

## For the cloud: the Python API

`metric_layer.jobs` imports no engine code, so a server can read jobs files and compute
fire times without loading MetricFlow or DuckDB:

```python
from metric_layer import jobs

parsed = jobs.parse_jobs(text)              # None: the implicit job; FileError with the line otherwise
for job in jobs.jobs_for(parsed, "production"):
    jobs.next_runs(job, after=now, count=2)  # aware datetimes in UTC
    jobs.due(job, since, until)              # fire times after since, up to and including until
jobs.jobs_for_pull_request(parsed, "production")  # a pull request into production: its jobs, or the implicit one
jobs.downstream(parsed, "daily")            # jobs whose after is daily; pull_request=True: the chain in a
                                            # pull-request environment; environment="production": only its jobs
jobs.parse_job_file(text)                   # one job as JSON, for ml run --job-file
jobs.effects(job.steps, "duckdb", from_step=1)    # JobEffects(build_steps, raw_steps, needs_build)
jobs.next_fire(["0 9 * * 1"], "Europe/London", now, count=2)   # reports: the same arithmetic
jobs.due_fires(["0 9 * * 1"], "Europe/London", since, until)
jobs.step_command("ml build --select a")    # "build --select": what a step runs
```

`effects` says what a job's steps (from `from_step` on) change and need, so the runner
restores and publishes without reading the steps itself (D29.7):

| Step | Needs the current build (DuckDB) | (Snowflake) | Changes |
|---|---|---|---|
| `ml build` (full), `ml ingest`, `ml freshness`, `ml dbt ls`, `parse`, `debug`, `run-operation` | no | no | a full build: the build; `ml ingest`: the raw store |
| `ml build --select` or `--exclude` | yes | no | the build |
| `ml test`, `ml dbt compile`, `ml dbt docs generate` | yes | no | nothing |
| `ml snapshot` | yes | no | the raw store (DuckDB) |
| `ml export` | yes | yes | the build |
| `ml dbt-cloud sync` | no | no | the build (what a dbt Cloud environment serves) |

A full `ml build` earlier in the job removes the need for the current build.
