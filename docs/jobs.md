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

  hourly_fx:
    title: Exchange rates, hourly on weekdays
    steps:
      - ml ingest exchange_rates
      - ml build --select +fct_spend_fx   # part of the pipeline: these models and what they read
    schedule: "0 * * * 1-5"

  slow_models:
    title: Slow models, after the daily refresh
    after: daily                      # runs when daily succeeds in the same environment
    steps:
      - ml build --select tag:slow
```

`ml setup` writes a `jobs.yml` with two jobs: `daily` (`ml ingest`, then `ml build`, on
weekday afternoons) and `build` (`ml build` on every push). A project without `jobs.yml`
has one job, `build: {steps: [ml build], on_push: true}`.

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
| `ml ingest [SOURCE ...]` | `--full-refresh` |
| `ml build` | `--select SELECTOR ...`, `--exclude SELECTOR ...` |

`--target` is refused (the target comes from the environment), and so is `--bundle` (the
cloud bundles each build itself). Write flags in full: `--select`, not `--sel`, so a flag a
later ml adds can't make your file ambiguous. Source names are the file names in
`ingestion/`: a lowercase letter, then lowercase letters, digits and `_`, at most 40
characters. A step is at most 4,000 characters and 100 words, on one line.

ml stores each step in one form: `ml ingest --full-refresh exchange_rates` becomes
`ml ingest exchange_rates --full-refresh`.

### Building part of the pipeline

`ml build --select` and `--exclude` take dbt node selectors: `fct_marketing`,
`+fct_spend_fx` (a model and what it reads), `fct_marketing+` (a model and what reads it),
`tag:slow`, `path:models/fx`, `fct_a,fct_b` (models in both). At most 20 per flag. A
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
- **By hand**: Run now in the cloud, or `ml run` here. A job with no trigger runs only
  this way.

Only the cloud starts jobs. `ml dev` runs no schedules, and `ml run daily` runs `daily`
alone: it lists the jobs that run after it, which the cloud would start next.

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
  ✓ 1/3  pipeline     7 models, 3 sample tables
  ✓ 2/3  predictions  predicted_gross_adds (140 rows, held-out error 6.9%)
  ✓ 3/3  check        8 metrics run, 3 dashboards valid

  Job daily passed in 9.4 s.
  Next in the cloud: slow_models runs after daily.
```

When a step fails:

```
  ── 2/2  ml build
  ✗ 1/3  pipeline
  ✗ Step 2/2 (ml build) failed.
    pipeline/models/fct_spend_fx.sql, line 12
    No column named ad_spnd in fct_marketing. Did you mean ad_spend?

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
{"event": "step_finished", "index": 1, "command": "ml ingest", "attempt": 1, "ok": true, "seconds": 1.4, "at": "2026-12-18T15:30:04+00:00"}
{"event": "step_started", "index": 2, "command": "ml build", "attempt": 1, "at": "2026-12-18T15:30:04+00:00"}
{"event": "step_finished", "index": 2, "command": "ml build", "attempt": 1, "ok": false, "seconds": 3.2, "error": "pipeline/models/fct_spend_fx.sql, line 12\n...", "at": "2026-12-18T15:30:07+00:00"}
{"event": "job_finished", "job": "daily", "ok": false, "failed_step": 2, "seconds": 4.6, "at": "2026-12-18T15:30:07+00:00"}
```

Step indexes count from 1, as everywhere. `steps` in `job_started` lists every step of the
job, and `from_step` says where this run began. Each attempt of a step has its own
`step_started` and `step_finished`: a failed attempt that will be tried again is followed
by a `step_started` with the next `attempt`. `failed_step` is `null` when the job passed.
Times are UTC. When another command holds the project, `ml run` exits 1 before writing
any event.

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

  Schedules and pushes run in the cloud. Run a job here with ml run JOB.
```

Next runs are shown in the job's own time zone. `ml jobs --json` prints the parsed file
(`{"file", "implicit", "jobs": [{"name", "title", "steps", "schedules", "timezone",
"on_push", "after", "environments", "retries", "timeout_minutes", "line"}]}`).

The cloud doesn't read a `jobs.yml` larger than 100 KB; `ml jobs` and `ml run` still do,
and say so.

## Mistakes, and what ml says

Every mistake names the file, the line and the fix:

```
jobs.yml, line 10
Unknown setting shedule. Did you mean schedule?
(If this is a new setting, it may need a newer ml; you have 0.2.0.)
```

| Mistake | Message |
|---|---|
| `- dbt run` | `Steps run ml commands only, like "ml build". Shell commands such as "dbt run" aren't allowed.` |
| `- ml buld` | `Unknown step "ml buld". Steps are ml ingest or ml build. Did you mean ml build?` |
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
jobs.downstream(parsed, "daily")            # jobs whose after is daily
jobs.parse_job_file(text)                   # one job as JSON, for ml run --job-file
```
