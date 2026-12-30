# Schedules on your computer: `ml dev --schedule` and `ml schedule`

The cloud runs `jobs.yml`'s schedules for each environment. On your own computer, `ml dev
--schedule` runs them while it serves the page, and `ml schedule` runs them without the page: on a
small server, or every 15 minutes from cron or Windows Task Scheduler. Fire times come from the
same arithmetic as the cloud and `ml jobs`, daylight saving included, so all three agree on every
run. [jobs.md](jobs.md) explains `jobs.yml` itself.

## `ml dev --schedule`

```
$ ml dev --schedule

  ml dev · my-project (local · duckdb)

  Dashboards  http://localhost:4000
  MCP         http://localhost:4000/mcp
  Schedules   daily        Mon–Fri 15:30 UTC · next Mon 21 Dec 15:30 UTC (07:30 here)
              hourly_fx    every hour Mon–Fri · next 11:00 UTC (03:00 here)
  Watching    dashboards/ pipeline/ predictions/ ingestion/

  Ctrl+C stops.
```

Each scheduled job is listed with its next run in the job's time zone and, when it differs, in
yours. When a schedule fires, the terminal says so, and the page reloads when the job's build lands:

```
15:30:02  job daily started (schedule)
15:30:14  job daily passed in 11.8 s   reloaded
15:30:14  job slow_models started (after daily)
```

Schedules are off unless you add `--schedule`. Without it nothing runs by itself, and `ml dev`
says how many jobs have schedules:

```
  Schedules   off · 2 jobs have schedules. Turn them on with ml dev --schedule.
```

The page's **Runs** view (`/jobs`) works either way: a card for each job with what starts it, how its last run
went, its runs so far as bars, its steps, which light up while it runs, and **Run now** or **Cancel**. The recent
runs are listed under the cards: all of them, the failed ones or one job's. A run has a page of its own, with its
steps, its log, which grows while it runs, and the job's other runs beside them.

`ml dev --bundle` serves a finished build, so it has no scheduler and no Runs view:

```
$ ml dev --bundle ../bundle --schedule

  --schedule doesn't work with --bundle: a bundle is a finished build, so there are no jobs to run.
```

## Flags

```
ml dev [--schedule] [--environment NAME] [--on-commit] [--catch-up] ...
ml schedule [--project PATH] [--environment NAME] [--on-commit] [--catch-up] [--once]
```

| Flag | Default | Meaning |
|---|---|---|
| `--schedule` | off | Run `jobs.yml`'s schedules while `ml dev` serves. |
| `--environment NAME` | `ML_ENVIRONMENT`, else `local` | Which jobs apply, with the cloud's own filter: a job with `environments: [production]` runs only with `--environment production`. |
| `--on-commit` | off | Jobs with `on_push` run after each new commit on the checked-out branch: the local form of a push. Switching branches, rebases and checkouts in progress run nothing. |
| `--catch-up` | off | On start, run once each job whose latest fire time passed while nothing was running. Without it, starting never runs anything. |
| `--once` (`ml schedule` only) | off | Run what came due since the last time, wait for it, and exit. |
| `--project PATH` (`ml schedule` only) | the current folder | For Task Scheduler, which can't set a working folder. |

## `ml schedule`

The same scheduler without the web server, until Ctrl+C:

```
$ ml schedule --environment production

  ml schedule · my-project (local · duckdb) · environment production

  Schedules   daily        Mon–Fri 15:30 UTC · next Mon 21 Dec 15:30 UTC
              hourly_fx    every hour Mon–Fri · next 20:00 UTC

  Ctrl+C stops.

  20:00:00  job hourly_fx started (schedule)
  20:00:07  job hourly_fx passed in 6.9 s
```

With `--once` it runs whatever came due since the last time it ran (and the jobs that run `after`
those), waits for them, and exits: 0 when every run passed or nothing ran, 1 when one didn't, so
cron or Task Scheduler can alert on it. The first `--once` only starts the clock.

```
$ ml schedule --once

  20:15:01  job hourly_fx started (schedule, due 20:00 UTC)
  20:15:08  job hourly_fx passed in 6.9 s

$ ml schedule --once

  Nothing was due.
```

Every 15 minutes:

```
# cron
*/15 * * * *  cd ~/dev/my-project && ml schedule --once
# Windows Task Scheduler
schtasks /Create /SC MINUTE /MO 15 /TN "ml schedule" /TR "ml schedule --once --project C:\dev\my-project"
```

## How runs go

- **One run at a time** in a project, first in, first out. A newer queued run of a job replaces an
  older one that hasn't started, as in the cloud.
- **Missed fires run once.** When a laptop sleeps through several fire times, the job runs once,
  for the latest. Fires missed while nothing was running are skipped, unless you start with
  `--catch-up`.
- **`after`** chains run here as in the cloud: when a job passes, the jobs that name it in `after`
  start. When it doesn't pass, the terminal says which didn't start.
- **Each run is `ml run JOB`** in its own process, in the project's folder. A job's `timeout:` is
  enforced here: at the timeout the run and everything it started are stopped.
- **A busy project:** when `ml build` or `ml ingest` is running in another terminal, the run waits
  and tries again every 30 seconds, for up to 10 minutes.
- **Ctrl+C** stops a running job and everything it started, and records it `canceled`.

What the terminal can say besides a run passing:

```
15:30:02  job daily started (schedule)
15:30:09  job daily failed at step 2 of 2 (ml build) in 6.4 s   log: data/logs/runs/20261221-153000-daily.log
          slow_models didn't start: it runs after daily passes.

16:00:00  job hourly_fx waiting: ml build is running in another terminal (trying again every 30 s)
16:10:00  job hourly_fx skipped: the project was busy

17:02:11  job backfill started (Run now)
17:47:11  job backfill timed_out after 45m, and was stopped

18:00:00  job hourly_fx started (schedule)
^C
18:00:04  job hourly_fx canceled. Stopped.
```

Other starts say why: `(after daily)`, `(commit 9f8e7d6 on main)` with `--on-commit`, and
`(catch-up: missed Fri 18 Dec 15:30 UTC)` with `--catch-up`.

## State and logs

Everything lives in `data/`, which is never committed:

| File | What it holds |
|---|---|
| `data/schedule.json` | When the scheduler last looked at the clock, whether schedules are paused (the Runs view's switch), and each job's last fire time and run. `ml dev` and `ml schedule` share it, so they never run one fire time twice. |
| `data/logs/runs/<id>.log` | What a run printed, at most 5 MB. |
| `data/logs/runs/<id>.events.jsonl` | `ml run`'s events for the run: each step as it starts and ends. |
| `data/logs/runs/<id>.json` | The run itself, so the Runs view lists it after a restart. |

A run's id is the time it was queued, in UTC, and its job: `20261222-153000-daily`. The newest 50
runs are kept.
