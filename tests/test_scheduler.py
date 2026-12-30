"""The local scheduler: `ml dev --schedule`, `ml schedule` and the Jobs view's routes
(track PP-sched; contract Part 11, D24.7).

Runs are real children (`python -m metric_layer run JOB --events FILE`) with fake
steps: a sitecustomize.py on the children's PYTHONPATH replaces jobs._run_step, so
ml run's own lock, events, retries and exit codes run for real and a step takes
milliseconds. What a fake step does is in its text:

    ml build                       passes, and writes data/build.json (a build landed)
    ml ingest                      passes, and writes data/raw.duckdb
    ml build --select tag:warn     passes with a warning
    ml build --select tag:fail     fails
    ml build --select tag:nap      passes after 1.2 seconds
    ml build --select tag:slow     sleeps a minute (stopped by a timeout, Cancel or Ctrl+C)
    ml build --select tag:family   starts a grandchild, then sleeps a minute

Fire times use a fake clock and tick(); the browser test of the Jobs view is
tests/test_page_jobs.py's.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from metric_layer import oscompat
from metric_layer import scheduler as sched
from metric_layer.cli import main
from metric_layer.devserver import _print_start
from metric_layer.devserver import events as events_module
from metric_layer.devserver import scheduler as dev
from metric_layer.devserver.app import create_app
from metric_layer.files import ProjectError
from metric_layer.lock import project_lock
from metric_layer.project import load_project
from metric_layer.scaffold import create_project
from metric_layer.scheduler import Scheduler, UnknownJob
from metric_layer.workspace import Workspace

UTC = timezone.utc
BASE = "http://127.0.0.1:4000"
LINE = re.compile(r"^\d\d:\d\d:\d\d  ")

FAKE_STEPS = '''\
import os
if os.environ.get("ML_FAKE_STEPS"):
    import json, subprocess, sys, time
    from pathlib import Path
    from metric_layer import jobs
    from metric_layer.files import ProjectError

    def fake(project, target, step, say):
        say(f"  \\u2713 fake {step}")
        if step == "ml build":
            project.data.mkdir(parents=True, exist_ok=True)
            (project.data / "build.json").write_text(json.dumps({"built_at": time.time()}), encoding="utf-8")
        elif step == "ml ingest":
            project.data.mkdir(parents=True, exist_ok=True)
            (project.data / "raw.duckdb").write_bytes(b"raw")
        elif step.endswith("tag:warn"):
            jobs.warn("3 rows had no date")
        elif step.endswith("tag:fail"):
            raise ProjectError("pipeline/models/fct_x.sql, line 12\\nfct_x broke.")
        elif step.endswith("tag:nap"):
            time.sleep(1.2)
        elif step.endswith("tag:slow"):
            time.sleep(60)
        elif step.endswith("tag:family"):
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            Path(os.environ["ML_FAKE_DIR"], "grandchild.pid").write_text(str(child.pid), encoding="utf-8")
            time.sleep(60)

    jobs._run_step = fake
'''

JOBS = """\
version: 1
jobs:
  daily:
    title: Daily refresh
    steps: [ml ingest, ml build]
    schedule: "30 15 * * 1-5"
  hourly_fx:
    steps: [ml build --select tag:warn]
    schedule: "0 * * * 1-5"
  slow_models:
    steps: [ml build]
    after: daily
  build:
    steps: [ml build]
    on_push: true
  slow:
    steps: [ml build --select tag:slow]
  broken:
    steps: [ml build, ml build --select tag:fail]
  backfill:
    steps: [ml build]
    environments: [production]
    timeout: 45m
"""


# ---- fixtures -------------------------------------------------------------------------------------


@pytest.fixture
def fake_steps(tmp_path, monkeypatch) -> Path:
    """Children see the fake steps; returns the folder they write grandchild.pid to."""
    folder = tmp_path / "fake"
    folder.mkdir()
    (folder / "sitecustomize.py").write_text(FAKE_STEPS, encoding="utf-8")
    pids = tmp_path / "pids"
    pids.mkdir()
    paths = [str(folder)] + ([os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else [])
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(paths))
    monkeypatch.setenv("ML_FAKE_STEPS", "1")
    monkeypatch.setenv("ML_FAKE_DIR", str(pids))
    monkeypatch.delenv("ML_ENVIRONMENT", raising=False)
    monkeypatch.delenv("ML_TARGET", raising=False)
    return pids


@pytest.fixture
def options():
    """ml dev's job flags, put back after the test."""
    before = dev.OPTIONS
    yield
    dev.OPTIONS = before


def make_project(root: Path, jobs: str = JOBS):
    create_project(root, zone="UTC")
    (root / "jobs.yml").write_text(jobs, encoding="utf-8")
    return load_project(root)


@pytest.fixture
def proj(tmp_path, fake_steps):
    return make_project(tmp_path / "p")


class Lines(list):
    def __call__(self, line: str) -> None:
        self.append(line)

    def texts(self) -> list[str]:
        """The lines without their time."""
        return [LINE.sub("", line) for line in self]


def at(text: str) -> datetime:
    return datetime.fromisoformat(text)


def write_state(project, **state) -> None:
    data = {"version": 1, "last_tick": None, "paused": False, "jobs": {}, **state}
    project.data.mkdir(parents=True, exist_ok=True)
    (project.data / "schedule.json").write_text(json.dumps(data), encoding="utf-8")


def read_state(project) -> dict:
    return json.loads((project.data / "schedule.json").read_text(encoding="utf-8"))


def wait_until(check, seconds: float = 20.0, what: str = "it"):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(f"{what} didn't happen in {seconds} s")


def gone(pid: int, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not oscompat.running(pid):
            return True
        time.sleep(0.05)
    return False


# ---- fire times: daylight saving, catch-up, the state file --------------------------------------------

# (zone, the night the clocks go back, the night they go forward, a daily time that repeats, one that is skipped)
ZONES = [
    ("Europe/London", "2026-10-25", "2026-03-29", "30 1 * * *", "30 1 * * *"),
    ("America/New_York", "2026-11-01", "2026-03-08", "30 1 * * *", "30 2 * * *"),
]


def ticked(project, start: datetime, hours: int) -> dict[str, list[datetime]]:
    """Ticks once a minute for `hours` from `start` (a fake clock), and returns each
    job's fire times, as the runs tick() queued say."""
    now = [start]
    scheduler = Scheduler(project, clock=lambda: now[0], say=Lines())
    assert scheduler.tick(start) == []  # the first tick a project has only starts the clock
    fired: dict[str, list[datetime]] = {}
    for minute in range(1, hours * 60 + 1):
        now[0] = start + timedelta(minutes=minute)
        for run in scheduler.tick(now[0]):
            assert run.trigger == "schedule" and run.status == "queued"
            fired.setdefault(run.job, []).append(run.scheduled_for)
    return fired


def dst_jobs(zone: str, repeated: str, skipped: str) -> str:
    return (f'version: 1\njobs:\n  daily:\n    steps: [ml build]\n    schedule: "{repeated}"\n    timezone: {zone}\n'
            f'  skipped:\n    steps: [ml build]\n    schedule: "{skipped}"\n    timezone: {zone}\n'
            f'  quarter:\n    steps: [ml build]\n    schedule: "*/15 * * * *"\n    timezone: {zone}\n')


@pytest.mark.parametrize("zone, back, forward, repeated, skipped", ZONES, ids=[z[0] for z in ZONES])
def test_fire_times_through_both_clock_changes(tmp_path, zone, back, forward, repeated, skipped):
    tz = ZoneInfo(zone)
    project = make_project(tmp_path / "p", dst_jobs(zone, repeated, skipped))
    # Fall back: the daily time that happens twice runs once, at its first pass; */15 follows
    # elapsed time, so the repeated hour gets its four runs in each pass.
    start = datetime.fromisoformat(f"{back}T00:00").replace(tzinfo=tz).astimezone(UTC)
    fired = ticked(project, start, 5)
    hour = int(repeated.split()[1])
    assert len(fired["daily"]) == 1
    first = fired["daily"][0].astimezone(tz)
    assert (first.hour, first.minute) == (hour, 30) and first.utcoffset() > (first + timedelta(hours=3)).utcoffset()
    quarter = fired["quarter"]
    assert {b - a for a, b in zip(quarter, quarter[1:])} == {timedelta(minutes=15)}
    in_repeated_hour = [t for t in quarter if t.astimezone(tz).hour == hour]
    assert len(in_repeated_hour) == 8
    for offset in {t.astimezone(tz).utcoffset() for t in in_repeated_hour}:  # four in each pass
        assert len([t for t in in_repeated_hour if t.astimezone(tz).utcoffset() == offset]) == 4
    # Spring forward: the skipped time runs once, at the next valid minute (the moment the
    # clocks jump), and */15 keeps 15 minutes of elapsed time between runs.
    project = make_project(tmp_path / "q", dst_jobs(zone, repeated, skipped))
    start = datetime.fromisoformat(f"{forward}T00:00").replace(tzinfo=tz).astimezone(UTC)
    fired = ticked(project, start, 5)
    jump = int(skipped.split()[1]) + 1
    assert [t.astimezone(tz).strftime("%H:%M") for t in fired["skipped"]] == [f"{jump:02d}:00"]
    quarter = fired["quarter"]
    assert {b - a for a, b in zip(quarter, quarter[1:])} == {timedelta(minutes=15)}
    assert len(quarter) == 20  # five hours of elapsed time, one of them skipped by the clocks


def test_missed_fires_run_once_and_the_state_file_says_so(proj):
    now = [at("2026-12-18T15:00:00+00:00")]  # a Friday
    scheduler = Scheduler(proj, clock=lambda: now[0], say=Lines())
    scheduler.tick(now[0])
    # A laptop asleep from Friday 15:00 to Tuesday 16:10: each job runs once, for its latest fire.
    now[0] = at("2026-12-22T16:10:00+00:00")
    runs = {run.job: run for run in scheduler.tick(now[0])}
    assert set(runs) == {"daily", "hourly_fx"}
    assert runs["daily"].scheduled_for == at("2026-12-22T15:30:00+00:00")
    assert runs["hourly_fx"].scheduled_for == at("2026-12-22T16:00:00+00:00")
    assert runs["daily"].id == "20261222-161000-daily"
    state = read_state(proj)
    assert state == {"version": 1, "last_tick": "2026-12-22T16:10:00+00:00", "paused": False, "jobs": {
        "daily": {"last_fire": "2026-12-22T15:30:00+00:00", "last_run": "20261222-161000-daily"},
        "hourly_fx": {"last_fire": "2026-12-22T16:00:00+00:00", "last_run": "20261222-161000-hourly_fx"}}}
    # The same minute again, or a second scheduler on the project (ml schedule beside ml dev): nothing twice.
    assert scheduler.tick(now[0]) == []
    assert Scheduler(proj, clock=lambda: now[0], say=Lines()).tick(now[0]) == []


def test_catch_up_on_and_off(proj):
    friday = at("2026-12-18T15:00:00+00:00")
    monday = at("2026-12-21T10:00:00+00:00")
    write_state(proj, last_tick=friday.isoformat())
    off = Scheduler(proj, clock=lambda: monday, say=Lines())
    assert off.startup(monday) == []  # start-up never runs anything by itself
    assert read_state(proj)["last_tick"] == "2026-12-21T10:00:00+00:00"
    assert off.tick(monday + timedelta(minutes=1)) == []  # and what it forgot stays forgotten
    write_state(proj, last_tick=friday.isoformat())
    lines = Lines()
    on = Scheduler(proj, catch_up=True, clock=lambda: monday, say=lines)
    runs = {run.job: run for run in on.startup(monday)}
    assert runs["daily"].scheduled_for == at("2026-12-18T15:30:00+00:00")
    assert runs["daily"].note == "catch-up: missed Fri 18 Dec 15:30 UTC"
    assert runs["hourly_fx"].scheduled_for == monday  # its latest fire is now: once, too
    assert on.tick(monday + timedelta(minutes=1)) == []
    # No record of an earlier tick: nothing to catch up.
    (proj.data / "schedule.json").unlink()
    assert Scheduler(proj, catch_up=True, clock=lambda: monday, say=Lines()).startup(monday) == []


def test_paused_schedules_never_catch_up(proj):
    now = [at("2026-12-21T15:00:00+00:00")]
    scheduler = Scheduler(proj, clock=lambda: now[0], say=Lines())
    scheduler.tick(now[0])
    scheduler.pause(True)
    assert scheduler.status() == {"on": True, "environment": "local", "onCommit": False, "paused": True}
    now[0] = at("2026-12-21T15:31:00+00:00")
    assert scheduler.tick(now[0]) == []
    scheduler.pause(False)
    now[0] = at("2026-12-21T15:40:00+00:00")
    assert scheduler.tick(now[0]) == []  # 15:30 came while paused
    now[0] = at("2026-12-21T16:00:00+00:00")
    assert [run.job for run in scheduler.tick(now[0])] == ["hourly_fx"]


def test_a_newer_queued_run_replaces_an_older_one(proj):
    monday = at("2026-12-21T15:00:00+00:00")
    scheduler = Scheduler(proj, say=Lines(), clock=lambda: monday)
    first = scheduler.run_now("broken")
    other = scheduler.run_now("slow")
    second = scheduler.run_now("broken")
    assert (first.status, first.summary) == ("canceled", "canceled: a newer run replaced it")
    assert [run.id for run in scheduler._queue] == [other.id, second.id]  # first in, first out
    assert first.id != second.id and second.id.startswith(first.id)  # same second: a suffix keeps ids apart
    assert [run.id for run in scheduler.runs(3)][0] in (other.id, second.id)
    scheduler.stop()
    assert {run.status for run in (other, second)} == {"canceled"}


# ---- runs: steps, after chains, the lines ----------------------------------------------------------------


def test_after_chains_and_what_a_run_says(proj):
    lines = Lines()
    published: list[tuple[str, dict]] = []
    scheduler = Scheduler(proj, say=lines, publish=lambda event, data: published.append((event, data)))
    daily = scheduler.run_now("daily")
    ended = scheduler.run_queue()
    assert [(run.job, run.trigger, run.status) for run in ended] == [("daily", "manual", "succeeded"),
                                                                       ("slow_models", "after", "succeeded")]
    texts = lines.texts()
    assert texts[0] == "job daily started (Run now)"
    assert re.fullmatch(r"job daily passed in \d+\.\d s   reloaded", texts[1])  # its ml build landed
    assert texts[2] == "job slow_models started (after daily)"
    assert daily.steps == [
        {"index": 1, "command": "ml ingest", "status": "succeeded", "seconds": daily.steps[0]["seconds"],
         "warnings": []},
        {"index": 2, "command": "ml build", "status": "succeeded", "seconds": daily.steps[1]["seconds"],
         "warnings": []}]
    assert daily.summary.startswith("passed in ") and daily.started_at <= daily.finished_at
    kinds = [event for event, _ in published]
    assert kinds[:2] == ["job-queued", "job-started"] and "job-step" in kinds and "job-finished" in kinds
    assert "job-log" in kinds
    logged = [line for event, data in published if event == "job-log" for line in data["lines"]]
    assert "  Job daily · 2 steps" in logged
    finished = next(data["run"] for event, data in published if event == "job-finished")
    assert set(finished) == {"id", "job", "trigger", "status", "scheduledFor", "startedAt", "finishedAt", "seconds",
                             "steps", "summary"}
    assert finished["summary"] == f"passed in {finished['seconds']:.1f} s"
    assert "Job daily passed in" in scheduler.log_text(daily.id)
    assert json.loads(daily.events.read_text(encoding="utf-8").splitlines()[0])["event"] == "job_started"
    # A failed step names its log, and says which jobs didn't start after it.
    lines.clear()
    scheduler = Scheduler(proj, say=lines)
    report = "  report:\n    steps: [ml build]\n    after: broken\n"
    (proj.root / "jobs.yml").write_text(JOBS + report, encoding="utf-8")
    broken = scheduler.run_now("broken")
    assert [run.status for run in scheduler.run_queue()] == ["failed"]
    texts = lines.texts()
    assert re.fullmatch(rf"job broken failed at step 2 of 2 \(ml build --select tag:fail\) in \d+\.\d s   "
                        rf"log: data/logs/runs/{broken.id}\.log", texts[1])
    assert lines[2] == "          report didn't start: it runs after broken passes."
    assert [s["status"] for s in broken.steps] == ["succeeded", "failed"]
    assert broken.summary.startswith("failed at step 2 of 2 (ml build --select tag:fail) in ")
    assert "fct_x broke." in scheduler.log_text(broken.id)
    # Without a page (ml schedule) a build that lands says nothing about reloading.
    lines.clear()
    plain = Scheduler(proj, say=lines)
    plain.run_now("build")
    plain.run_queue()
    assert re.fullmatch(r"job build passed in \d+\.\d s", lines.texts()[-1])


def test_warnings_and_steps_come_from_the_events(proj):
    scheduler = Scheduler(proj, say=Lines())
    run = scheduler.run_now("hourly_fx")
    assert run.steps == []  # a step is listed once its events say it started
    scheduler.run_queue()
    assert run.steps == [{"index": 1, "command": "ml build --select tag:warn", "status": "succeeded",
                          "seconds": run.steps[0]["seconds"], "warnings": ["3 rows had no date"]}]
    assert isinstance(run.steps[0]["seconds"], float)
    saved = json.loads((proj.data / "logs" / "runs" / f"{run.id}.json").read_text(encoding="utf-8"))
    assert saved["status"] == "succeeded" and saved["steps"] == run.steps
    assert Scheduler(proj, say=Lines()).run(run.id).as_json() == run.as_json()  # read back after a restart


def test_a_late_schedule_run_says_when_it_was_due(proj):
    now = [at("2026-12-21T19:59:00+00:00")]
    lines = Lines()
    scheduler = Scheduler(proj, clock=lambda: now[0], say=lines)
    scheduler.tick(now[0])
    now[0] = at("2026-12-21T20:15:01+00:00")
    (run,) = scheduler.tick(now[0])
    scheduler.run_queue()
    assert lines.texts()[0] == "job hourly_fx started (schedule, due 20:00 UTC)"
    assert run.id == "20261221-201501-hourly_fx"


def test_retention_and_the_log_cap(proj, monkeypatch):
    monkeypatch.setattr(sched, "KEEP_RUNS", 3)
    monkeypatch.setattr(sched, "LOG_LIMIT", 40)
    scheduler = Scheduler(proj, say=Lines())
    made = []
    for _ in range(5):
        made.append(scheduler.run_now("build"))
        scheduler.run_queue()
    kept = sorted(path.name for path in (proj.data / "logs" / "runs").glob("*.json"))
    assert kept == sorted(f"{run.id}.json" for run in made[-3:])
    assert not (proj.data / "logs" / "runs" / f"{made[0].id}.log").exists()
    log = scheduler.log_text(made[-1].id)
    assert len(log.encode("utf-8")) < 40 + len(sched.LOG_CUT) and log.endswith(sched.LOG_CUT.decode("utf-8"))


def test_a_run_whose_scheduler_died_is_recorded_canceled(proj):
    folder = proj.data / "logs" / "runs"
    folder.mkdir(parents=True)
    dead = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True,
                          encoding="utf-8", check=True)
    run = {"version": 1, "id": "20261221-153000-daily", "job": "daily", "trigger": "schedule", "status": "running",
           "scheduled_for": "2026-12-21T15:30:00+00:00", "queued_at": "2026-12-21T15:30:00+00:00",
           "started_at": "2026-12-21T15:30:01+00:00", "finished_at": None, "summary": None, "note": None,
           "steps": [{"index": 1, "command": "ml ingest", "status": "running", "seconds": None, "warnings": []}],
           "pid": int(dead.stdout)}
    (folder / "20261221-153000-daily.json").write_text(json.dumps(run), encoding="utf-8")
    found = Scheduler(proj, say=Lines()).run("20261221-153000-daily")
    assert (found.status, found.summary) == ("canceled", "canceled: ml stopped before it finished")
    assert found.steps[0]["status"] == "canceled"


# ---- the busy lock, timeouts, Cancel and Ctrl+C -----------------------------------------------------------


@pytest.fixture
def quick_retries(monkeypatch):
    monkeypatch.setattr(sched, "RETRY_SECONDS", 0.2)
    monkeypatch.setattr(sched, "BUSY_SECONDS", 1.0)


def hold_lock(project, command: str = "ml build"):
    held, release = threading.Event(), threading.Event()

    def hold():
        with project_lock(project, command):
            held.set()
            release.wait(30)

    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    assert held.wait(10)
    return release, thread


def test_a_busy_project_waits_then_skips(proj, quick_retries):
    lines = Lines()
    published = []
    scheduler = Scheduler(proj, say=lines, publish=lambda event, data: published.append((event, data["run"]["status"])
                                                                                       if "run" in data else None))
    release, thread = hold_lock(proj)
    try:
        run = scheduler.run_now("build")
        assert scheduler.run_queue() == [run]
    finally:
        release.set()
        thread.join()
    assert (run.status, run.summary, run.started_at) == ("skipped", "skipped: the project was busy", None)
    assert lines.texts() == ["job build waiting: ml build is running in another terminal (trying again every 0.2 s)",
                             "job build skipped: the project was busy"]
    assert ("job-queued", "waiting") in published and ("job-finished", "skipped") in published


def test_a_waiting_run_starts_when_the_project_is_free(proj, quick_retries, monkeypatch):
    monkeypatch.setattr(sched, "BUSY_SECONDS", 30.0)
    lines = Lines()
    scheduler = Scheduler(proj, say=lines)
    release, thread = hold_lock(proj, "ml ingest")
    run = scheduler.run_now("build")
    threading.Timer(0.6, release.set).start()
    scheduler.run_queue()
    thread.join()
    assert run.status == "succeeded"
    assert lines.texts()[0] == "job build waiting: ml ingest is running in another terminal (trying again every 0.2 s)"
    assert lines.texts()[1] == "job build started (Run now)"


def test_the_lock_taken_after_the_look_is_the_childs_message(proj, quick_retries, monkeypatch):
    """The child fails fast with the lock's message: the run waits, as when the look saw it."""
    monkeypatch.setattr(Scheduler, "_lock_holder", lambda self: None)  # the look says free; the lock isn't
    lines = Lines()
    scheduler = Scheduler(proj, say=lines)
    release, thread = hold_lock(proj)
    try:
        run = scheduler.run_now("build")
        scheduler.run_queue()
    finally:
        release.set()
        thread.join()
    assert run.status == "skipped"
    assert lines.texts()[0] == "job build started (Run now)"
    assert lines.texts()[1] == "job build waiting: ml build is running in another terminal (trying again every 0.2 s)"
    assert lines.texts()[-1] == "job build skipped: the project was busy"


def test_a_timeout_stops_the_child_and_what_it_started(proj, fake_steps, monkeypatch):
    jobs = "version: 1\njobs:\n  family:\n    steps: [ml build --select tag:family]\n    timeout: 1m\n"
    (proj.root / "jobs.yml").write_text(jobs, encoding="utf-8")
    monkeypatch.setattr(Scheduler, "_timeout", lambda self, job: 2.0)
    lines = Lines()
    scheduler = Scheduler(proj, say=lines)
    run = scheduler.run_now("family")
    began = time.monotonic()
    scheduler.run_queue()
    assert time.monotonic() - began < 20
    assert (run.status, run.summary) == ("timed_out", "timed_out after 1m, and was stopped")
    assert lines.texts()[-1] == "job family timed_out after 1m, and was stopped"
    assert run.steps[0]["status"] == "timed_out"
    grandchild = int((fake_steps / "grandchild.pid").read_text(encoding="utf-8"))
    assert gone(grandchild), "the grandchild kept running"


def test_cancel_a_queued_run_and_a_running_one(proj):
    lines = Lines()
    scheduler = Scheduler(proj, say=lines, schedules=False)
    scheduler.start()
    try:
        slow = scheduler.run_now("slow")
        queued = scheduler.run_now("build")
        wait_until(lambda: slow.status == "running", what="the slow job starting")
        assert queued.status == "queued"  # one run at a time
        assert scheduler.cancel(queued.id).status == "canceled"
        wait_until(lambda: slow.steps and slow.steps[0]["status"] == "running", what="the slow step")
        pid = scheduler._controls[slow.id].process.pid
        began = time.monotonic()
        assert scheduler.cancel(slow.id).status == "canceled"
        assert time.monotonic() - began < 12 and gone(pid)
        assert slow.summary == "canceled" and slow.steps[0]["status"] == "canceled"
        assert scheduler.cancel(slow.id) is not None  # a run that ended comes back as it is
    finally:
        scheduler.stop()
    assert "job slow canceled" in lines.texts()
    with pytest.raises(sched.UnknownRun, match="There's no run nope"):
        scheduler.cancel("nope")


def test_stop_records_canceled_and_says_stopped(proj):
    lines = Lines()
    scheduler = Scheduler(proj, say=lines, schedules=False)
    scheduler.start()
    run = scheduler.run_now("slow")
    later = scheduler.run_now("build")
    wait_until(lambda: run.status == "running", what="the slow job starting")
    began = time.monotonic()
    scheduler.stop(timeout=5)
    assert time.monotonic() - began < 5
    assert (run.status, run.summary) == ("canceled", "canceled. Stopped.")
    assert later.status == "canceled"
    assert lines.texts()[-1] == "job slow canceled. Stopped."
    saved = json.loads((proj.data / "logs" / "runs" / f"{run.id}.json").read_text(encoding="utf-8"))
    assert saved["status"] == "canceled"


@pytest.mark.skipif(sys.platform == "win32", reason="Ctrl+C is SIGINT here; Windows' console events are PP-win's")
def test_ctrl_c_in_ml_schedule_records_canceled(proj):
    write_state(proj, last_tick=(datetime.now(UTC) - timedelta(minutes=20)).isoformat())
    (proj.root / "jobs.yml").write_text(
        'version: 1\njobs:\n  slow:\n    steps: [ml build --select tag:slow]\n    schedule: "*/15 * * * *"\n',
        encoding="utf-8")
    # A test run started with Ctrl+C ignored (a script's background job, `pytest … &`) hands that on to
    # its children, and Python keeps an ignored SIGINT ignored, so ml schedule would never see this
    # Ctrl+C (it stops on SIGTERM either way). The child starts with the default instead: a caught
    # signal is reset to it when the child execs.
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        process = subprocess.Popen([sys.executable, "-m", "metric_layer", "schedule", "--catch-up", "--project",
                                    str(proj.root)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
                                   env=oscompat.child_env(dict(os.environ)))
    finally:
        if before is not None:
            signal.signal(signal.SIGINT, before)
    try:
        folder = proj.data / "logs" / "runs"

        def running():
            for path in folder.glob("*.json"):
                if json.loads(path.read_text(encoding="utf-8")).get("status") == "running":
                    return path
            return None

        path = wait_until(running, what="the job starting")
        time.sleep(0.3)
        process.send_signal(signal.SIGINT)
        assert process.wait(timeout=20) == 130
        out, err = process.communicate()
    finally:
        if process.poll() is None:
            process.kill()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert (saved["status"], saved["summary"]) == ("canceled", "canceled. Stopped.")
    assert re.search(r"  \d\d:\d\d:\d\d  job slow started \(catch-up: missed \w{3} \d+ \w{3} \d\d:\d\d UTC\)\n", out)
    assert re.search(r"  \d\d:\d\d:\d\d  job slow canceled\. Stopped\.\n", out)
    assert "  ml schedule · p (local · duckdb)\n\n  Schedules   slow    every 15 minutes · next " in out
    assert "Traceback" not in err, err


# ---- ml schedule --once, environments, --on-commit -----------------------------------------------------


def schedule(*argv: str) -> int:
    try:
        return main(["schedule", *argv])
    except SystemExit as stop:
        return stop.code


def test_once_exit_codes(proj, capsys):
    root = str(proj.root)
    assert schedule("--once", "--project", root) == 0
    assert capsys.readouterr().out == "\n  Nothing was due.\n\n"
    assert read_state(proj)["last_tick"]  # the first one starts the clock
    assert schedule("--once", "--project", root) == 0
    assert "Nothing was due." in capsys.readouterr().out
    quarter = 'version: 1\njobs:\n  fx:\n    steps: [ml build{select}]\n    schedule: "*/15 * * * *"\n'
    (proj.root / "jobs.yml").write_text(quarter.format(select=""), encoding="utf-8")
    write_state(proj, last_tick=(datetime.now(UTC) - timedelta(minutes=20)).isoformat())
    assert schedule("--once", "--project", root) == 0
    out = capsys.readouterr().out
    assert re.search(r"^\n  \d\d:\d\d:\d\d  job fx started \(schedule(, due (\w{3} \d+ \w{3} )?\d\d:\d\d UTC)?\)\n"
                     r"  \d\d:\d\d:\d\d  job fx passed in \d+\.\d s\n\n$", out), out
    (proj.root / "jobs.yml").write_text(quarter.format(select=" --select tag:fail"), encoding="utf-8")
    write_state(proj, last_tick=(datetime.now(UTC) - timedelta(minutes=20)).isoformat())
    assert schedule("--once", "--project", root) == 1
    assert re.search(r"job fx failed at step 1 of 1 \(ml build --select tag:fail\) in \d+\.\d s   "
                     r"log: data/logs/runs/\d{8}-\d{6}-fx(-\d+)?\.log\n", capsys.readouterr().out)
    write_state(proj, last_tick=(datetime.now(UTC) - timedelta(minutes=20)).isoformat(), paused=True)
    assert schedule("--once", "--project", root) == 0
    assert capsys.readouterr().out == "\n  Schedules are paused on the Jobs page, so nothing ran.\n\n"
    assert schedule("--once", "--project", str(proj.root / "nowhere")) == 1
    assert "--project " in capsys.readouterr().err
    (proj.root / "jobs.yml").write_text(quarter.format(select="") + "    shedule: x\n", encoding="utf-8")
    assert schedule("--once", "--project", root) == 1  # a jobs.yml nothing can run from is an error, for cron to see
    assert capsys.readouterr().err.startswith("\n  jobs.yml, line 6\n  Unknown setting shedule.")


def test_environment_filtering(proj, capsys, monkeypatch):
    local = Scheduler(proj, say=Lines())
    names = [job["name"] for job in local.jobs()]
    assert "backfill" not in names and names[:2] == ["daily", "hourly_fx"]
    assert local.elsewhere() == [{"name": "backfill", "environments": ["production"]}]
    with pytest.raises(UnknownJob, match=r"^backfill runs only in production, not in local\. To run it here, start ml "
                                         r"with --environment production\.$"):
        local.run_now("backfill")
    with pytest.raises(UnknownJob, match=r"^No job named dayly in jobs\.yml\. Did you mean daily\?$"):
        local.run_now("dayly")
    production = Scheduler(proj, environment="production", say=Lines())
    assert "backfill" in [job["name"] for job in production.jobs()] and production.elsewhere() == []
    monkeypatch.setenv("ML_ENVIRONMENT", "production")
    assert sched.environment_name(None) == "production"
    with pytest.raises(ProjectError, match=r"^--environment is Prod, which isn't an environment name\."):
        sched.environment_name("Prod")
    # --once runs a job limited to production only with --environment production.
    jobs = 'version: 1\njobs:\n  prod_fx:\n    steps: [ml build]\n    schedule: "*/15 * * * *"\n' \
           '    environments: [production]\n'
    (proj.root / "jobs.yml").write_text(jobs, encoding="utf-8")
    monkeypatch.delenv("ML_ENVIRONMENT")
    for environment, ran in (("local", False), ("production", True)):
        write_state(proj, last_tick=(datetime.now(UTC) - timedelta(minutes=20)).isoformat())
        assert schedule("--once", "--project", str(proj.root), "--environment", environment) == 0
        assert ("job prod_fx passed" in capsys.readouterr().out) is ran


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "user.name=Ada", "-c",
                           "user.email=ada@example.test", *args], cwd=root, capture_output=True, text=True,
                          encoding="utf-8", check=True)
    return done.stdout.strip()


@pytest.mark.git
def test_on_commit_runs_push_jobs_and_a_checkout_doesnt(proj, capsys):
    root = proj.root
    assert sched.git_head(root) is None
    with pytest.raises(ProjectError, match=r"^--on-commit runs jobs on each new commit, but p isn't in a git "
                                           r"repository\. Run git init there, or leave out --on-commit\.$"):
        Scheduler(proj, on_commit=True, schedules=False, say=Lines()).start()
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "First")
    lines = Lines()
    scheduler = Scheduler(proj, on_commit=True, schedules=False, say=lines)
    assert scheduler.entries() == [("build", "on each new commit on main")]
    assert scheduler.poll_commit() == []  # the first look only notes where the branch is
    (root / "dashboards" / "note.yml").write_text("# a change\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "Second")
    sha = git(root, "rev-parse", "HEAD")
    (run,) = scheduler.poll_commit()
    assert (run.job, run.trigger, run.note) == ("build", "commit", f"commit {sha[:7]} on main")
    assert scheduler.poll_commit() == []
    scheduler.run_queue()
    assert lines.texts()[0] == f"job build started (commit {sha[:7]} on main)"
    # A checkout to another branch, and back, runs nothing.
    git(root, "checkout", "-q", "-b", "feature")
    assert scheduler.poll_commit() == []
    git(root, "checkout", "-q", "main")
    assert scheduler.poll_commit() == []
    # A rebase in progress runs nothing; the commit it leaves runs the jobs once.
    git(root, "commit", "-q", "--allow-empty", "-m", "Third")
    rebase = Path(sched.git_dir(root)) / "rebase-merge"
    rebase.mkdir()
    assert scheduler.poll_commit() == []
    rebase.rmdir()
    assert [run.trigger for run in scheduler.poll_commit()] == ["commit"]
    # A checkout in progress holds index.lock: nothing until it's done.
    git(root, "commit", "-q", "--allow-empty", "-m", "Fourth")
    lock = Path(sched.git_dir(root)) / "index.lock"
    lock.write_text("", encoding="utf-8")
    assert scheduler.poll_commit() == []
    lock.unlink()
    assert len(scheduler.poll_commit()) == 1
    # ml schedule --once --on-commit sees commits made between two of its runs.
    scheduler.stop()
    assert schedule("--once", "--on-commit", "--project", str(root)) == 0
    assert "Nothing was due." in capsys.readouterr().out
    git(root, "commit", "-q", "--allow-empty", "-m", "Fifth")
    assert schedule("--once", "--on-commit", "--project", str(root)) == 0
    assert re.search(r"job build started \(commit [0-9a-f]{7} on main\)", capsys.readouterr().out)
    # Packed refs read the same as loose ones.
    git(root, "pack-refs", "--all")
    assert sched.git_head(root).sha == git(root, "rev-parse", "HEAD")


# ---- ml dev: the flags, the start-up lines, the watcher ---------------------------------------------------


def test_ml_devs_flags_are_checked_and_kept(options):
    for flag, attribute, value in (("--schedule", "schedule", True), ("--environment", "environment", "production"),
                                   ("--on-commit", "on_commit", True), ("--catch-up", "catch_up", True)):
        with pytest.raises(ProjectError) as refused:
            dev.check_args(argparse.Namespace(bundle="../bundle", **{attribute: value}))
        assert str(refused.value) == (f"{flag} doesn't work with --bundle: a bundle is a finished build, "
                                      "so there are no jobs to run.")
    with pytest.raises(ProjectError, match=r"^--catch-up runs schedules ml dev missed, so it needs --schedule\."):
        dev.check_args(argparse.Namespace(catch_up=True))
    with pytest.raises(ProjectError, match="isn't an environment name"):
        dev.check_args(argparse.Namespace(environment="no way"))
    dev.check_args(argparse.Namespace(schedule=True, environment="production", on_commit=False, catch_up=True,
                                      bundle=None))
    assert dev.OPTIONS == dev.Options(schedule=True, environment="production", on_commit=False, catch_up=True)
    dev.check_args(argparse.Namespace(bundle="../bundle"))  # a bundle alone is fine
    assert dev.OPTIONS == dev.Options()
    assert main(["dev", "--bundle", "../bundle", "--schedule"]) == 1


def test_the_start_up_lines(proj, monkeypatch, capsys, options):
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    saturday = at("2026-12-19T12:00:00+00:00")
    scheduler = Scheduler(proj, say=Lines(), clock=lambda: saturday)
    assert sched.schedule_block(scheduler.entries()) == [
        "  Schedules   daily        Mon–Fri 15:30 UTC · next Mon 21 Dec 15:30 UTC (07:30 here)",
        "              hourly_fx    every hour Mon–Fri · next Mon 21 Dec 00:00 UTC (Sun 16:00 here)"]
    monday = at("2026-12-21T10:30:00+00:00")
    assert scheduler.entries(monday)[1] == ("hourly_fx", "every hour Mon–Fri · next 11:00 UTC (03:00 here)")
    # ml dev: off without --schedule, with how to turn them on; the jobs with it.
    app = create_app(Workspace.for_project(proj), project=proj, port=4000)
    _print_start(app, 4000, None)
    out = capsys.readouterr().out
    assert ("  MCP         http://localhost:4000/mcp\n              claude mcp add --transport http ml "
            "http://localhost:4000/mcp\n  Schedules   off · 2 jobs have schedules. Turn them on with ml dev "
            "--schedule.\n  Watching    ") in out
    dev.check_args(argparse.Namespace(schedule=True, environment="production", on_commit=False, catch_up=False))
    app = create_app(Workspace.for_project(proj), project=proj, port=4000)
    _print_start(app, 4000, None)
    out = capsys.readouterr().out
    assert f"  ml dev · {proj.name} (local · duckdb) · environment production\n" in out
    assert re.search(r"\n  Schedules   daily        Mon–Fri 15:30 UTC · next .+\n"
                     r"              hourly_fx    every hour Mon–Fri · next .+\n  Watching    ", out)
    # A project without schedules says nothing about them.
    (proj.root / "jobs.yml").write_text("version: 1\njobs:\n  build:\n    steps: [ml build]\n", encoding="utf-8")
    dev.check_args(argparse.Namespace())
    _print_start(create_app(Workspace.for_project(proj), project=proj, port=4000), 4000, None)
    assert "Schedules" not in capsys.readouterr().out
    # A mistake in jobs.yml is said, with its line.
    (proj.root / "jobs.yml").write_text("version: 1\njobs:\n  build:\n    steps: [ml build]\n    shedule: x\n",
                                        encoding="utf-8")
    _print_start(create_app(Workspace.for_project(proj), project=proj, port=4000), 4000, None)
    assert "  Schedules   jobs.yml, line 5: Unknown setting shedule. Did you mean schedule?" in capsys.readouterr().out


def test_the_watcher_keeps_a_running_jobs_changes_quiet(proj, capsys):
    from metric_layer.devserver.app import Context

    ctx = Context(Workspace.for_project(proj), proj, proj.name, 4000, "/api", "", True, False, True)
    dev.routes(ctx)
    scheduler = dev.scheduler_for(ctx)
    hub = events_module.Hub(ctx)
    sent = []
    hub.send = lambda event, data: sent.append(event)
    proj.data.mkdir(parents=True, exist_ok=True)
    (proj.data / "raw.duckdb").write_bytes(b"raw")
    events_module.handle(ctx, hub, ["data/raw.duckdb"])
    assert sent == ["needs-build"] and "new data from ml ingest" in capsys.readouterr().out
    sent.clear()
    scheduler._ended_at = time.monotonic()  # a job has just ended
    events_module.handle(ctx, hub, ["data/raw.duckdb"])
    events_module.handle(ctx, hub, ["data/build.json"])
    assert sent == ["built"]  # the page still reloads when the build lands
    out = capsys.readouterr().out
    assert "new data" not in out and "build finished" not in out
    events_module.handle(ctx, hub, ["pipeline/models/fct_marketing.sql"])  # what people edit still says so
    assert "pipeline/ changed" in capsys.readouterr().out


# ---- HTTP ------------------------------------------------------------------------------------------------


def test_every_route(proj, monkeypatch):
    got: list[tuple[str, dict]] = []
    listener = lambda event, data: got.append((event, data))  # noqa: E731
    events_module._listeners.append(listener)
    app = create_app(Workspace.for_project(proj), project=proj, port=4000)
    try:
        with TestClient(app, base_url=BASE) as client:
            assert client.get("/api/project").json()["features"]["jobs"] is True
            overview = client.get("/api/jobs")
            assert overview.headers["cache-control"] == "no-store"
            body = overview.json()
            assert body["scheduler"] == {"on": False, "environment": "local", "onCommit": False, "paused": False}
            assert body["jobsFile"] == {"error": None}
            assert body["elsewhere"] == [{"name": "backfill", "environments": ["production"]}]
            daily = next(job for job in body["jobs"] if job["name"] == "daily")
            assert daily["title"] == "Daily refresh" and daily["steps"] == ["ml ingest", "ml build"]
            assert daily["triggers"] == {"schedules": ["30 15 * * 1-5"], "timezone": "UTC", "push": False,
                                         "pullRequest": False, "after": None}
            assert len(daily["nextRuns"]) == 2 and daily["lastRun"] is None
            assert next(job for job in body["jobs"] if job["name"] == "slow_models")["triggers"]["after"] == "daily"

            answer = client.post("/api/jobs/daily/run")  # Run now, without --schedule
            assert answer.status_code == 202
            run = answer.json()["run"]
            assert (run["job"], run["trigger"]) == ("daily", "manual")
            assert run["status"] in ("queued", "running", "succeeded")  # the queue may have taken it already

            def ended(run_id):
                found = client.get(f"/api/jobs/runs/{run_id}").json()
                return found if found["status"] not in ("queued", "waiting", "running") else None

            done = wait_until(lambda: ended(run["id"]), what="the run")
            assert done["status"] == "succeeded" and done["summary"].startswith("passed in ")
            assert [(s["index"], s["command"], s["status"]) for s in done["steps"]] == [
                (1, "ml ingest", "succeeded"), (2, "ml build", "succeeded")]
            assert done["startedAt"] and done["finishedAt"] and done["scheduledFor"] is None
            after = wait_until(lambda: [r for r in client.get("/api/jobs/runs?limit=5").json()["items"]
                                        if r["job"] == "slow_models" and r["status"] == "succeeded"], what="after")
            assert after[0]["trigger"] == "after"
            log = client.get(f"/api/jobs/runs/{run['id']}/log")
            assert log.headers["content-type"] == "text/plain; charset=utf-8" and "Job daily · 2 steps" in log.text
            last = next(job for job in client.get("/api/jobs").json()["jobs"] if job["name"] == "daily")["lastRun"]
            assert last == {"id": run["id"], "status": "succeeded", "finishedAt": done["finishedAt"]}

            slow = client.post("/api/jobs/slow/run").json()["run"]
            wait_until(lambda: client.get(f"/api/jobs/runs/{slow['id']}").json()["status"] == "running", what="slow")
            canceled = client.post(f"/api/jobs/runs/{slow['id']}/cancel")
            assert canceled.status_code == 200 and canceled.json()["run"]["status"] == "canceled"

            paused = client.post("/api/jobs/schedules", json={"paused": True})
            assert paused.json() == {"on": False, "environment": "local", "onCommit": False, "paused": True}
            assert client.get("/api/jobs").json()["scheduler"]["paused"] is True
            assert client.post("/api/jobs/schedules", json={"paused": "yes"}).status_code == 400
            assert client.post("/api/jobs/schedules", json={"paused": False}).json()["paused"] is False

            missing = client.post("/api/jobs/dayly/run")
            assert missing.status_code == 404 and missing.json()["error"] == \
                "No job named dayly in jobs.yml. Did you mean daily?"
            assert client.post("/api/jobs/backfill/run").status_code == 404
            assert client.get("/api/jobs/runs/nope").status_code == 404
            assert client.get("/api/jobs/runs/nope/log").status_code == 404
            assert client.post("/api/jobs/runs/nope/cancel").status_code == 404
            for limit in ("0", "51", "x"):
                assert client.get(f"/api/jobs/runs?limit={limit}").status_code == 400
            assert len(client.get("/api/jobs/runs?limit=1").json()["items"]) == 1
            # The local-only guard (2.5.3): another website can't start a run, and DNS rebinding can't reach one.
            foreign = client.post("/api/jobs/daily/run", headers={"Origin": "http://evil.example"})
            assert foreign.status_code == 403 and foreign.json()["code"] == "wrong_origin"
            assert client.post("/api/jobs/daily/run", headers={"Host": "evil.example:4000"}).status_code == 421
            assert client.get("/api/jobs", headers={"Host": "evil.example:4000"}).status_code == 421
            assert client.post("/api/jobs/daily/run", headers={"Origin": "http://localhost:4000"}).status_code == 202
    finally:
        events_module._listeners.remove(listener)
    kinds = {event for event, _ in got}
    assert {"job-queued", "job-started", "job-step", "job-log", "job-finished"} <= kinds
    assert all(set(data) == {"run"} for event, data in got if event != "job-log")
    assert all(set(data) == {"id", "lines"} for event, data in got if event == "job-log")
    seen: dict[str, list[tuple[str, str]]] = {}
    for event, data in got:  # each run's events come in order, each with the run as it was then
        if "run" in data:
            seen.setdefault(data["run"]["id"], []).append((event, data["run"]["status"]))
    for events in seen.values():
        assert events[0] == ("job-queued", "queued") and events[-1][0] == "job-finished", events
        assert all(status == "running" for event, status in events if event in ("job-started", "job-step")), events


def test_a_broken_jobs_yml_keeps_the_last_good_jobs(proj):
    app = create_app(Workspace.for_project(proj), project=proj, port=4000)
    with TestClient(app, base_url=BASE) as client:
        assert len(client.get("/api/jobs").json()["jobs"]) == 6
        (proj.root / "jobs.yml").write_text(JOBS.replace("    timeout: 45m", "    timeout: 45m\n    shedule: x"),
                                            encoding="utf-8")
        body = client.get("/api/jobs").json()
        error = body["jobsFile"]["error"]
        assert (error["file"], error["line"]) == ("jobs.yml", 24)
        assert error["message"].startswith("Unknown setting shedule. Did you mean schedule?")
        assert len(body["jobs"]) == 6  # the last good ones


def test_ml_dev_stopping_records_the_running_job_canceled(proj, capsys, monkeypatch):
    # What it records, not how fast: a busy computer can need longer than ml dev's 1.5 s to end a process
    # (the next reader then records the run as canceled: _recover).
    monkeypatch.setattr(dev, "STOP_SECONDS", 30)
    app = create_app(Workspace.for_project(proj), project=proj, port=4000)
    with TestClient(app, base_url=BASE) as client:
        run = client.post("/api/jobs/slow/run").json()["run"]
        wait_until(lambda: client.get(f"/api/jobs/runs/{run['id']}").json()["status"] == "running", what="slow")
    saved = json.loads((proj.data / "logs" / "runs" / f"{run['id']}.json").read_text(encoding="utf-8"))
    assert (saved["status"], saved["summary"]) == ("canceled", "canceled. Stopped.")
    assert re.search(r"\d\d:\d\d:\d\d  job slow canceled\. Stopped\.\n", capsys.readouterr().out)


@pytest.mark.skipif(sys.platform == "win32", reason="Ctrl+C is SIGINT here; Windows' console events are PP-win's")
def test_ctrl_c_in_ml_dev_records_canceled_in_time(proj):
    """ml dev ends within GRACE + CLEAN_UP seconds of Ctrl+C: the running job is stopped
    and recorded canceled inside that budget."""
    import socket
    import urllib.request

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    code = ("import sys\nfrom metric_layer.cli import main\n"
            f"sys.exit(main(['dev', {str(proj.root)!r}, '--port', '{port}']))")
    process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               encoding="utf-8", env=oscompat.child_env(dict(os.environ)))
    api = f"http://127.0.0.1:{port}/api/jobs"

    def ask(path: str, method: str = "GET") -> dict:
        request = urllib.request.Request(api + path, method=method, data=b"" if method == "POST" else None)
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.load(response)

    def up():
        try:
            return ask("")
        except OSError:
            return None

    try:
        wait_until(up, what="ml dev starting")
        run = ask("/slow/run", "POST")["run"]
        wait_until(lambda: ask(f"/runs/{run['id']}")["status"] == "running", what="the slow job")
        began = time.monotonic()
        process.send_signal(signal.SIGINT)
        assert process.wait(timeout=15) == 130
        assert time.monotonic() - began < 5
        out, err = process.communicate()
    finally:
        if process.poll() is None:
            process.kill()
    saved = json.loads((proj.data / "logs" / "runs" / f"{run['id']}.json").read_text(encoding="utf-8"))
    assert (saved["status"], saved["summary"]) == ("canceled", "canceled. Stopped.")
    assert re.search(r"\d\d:\d\d:\d\d  job slow canceled\. Stopped\.\n", out), out
    assert "Traceback" not in err, err


def test_ml_dev_schedule_runs_what_comes_due(proj, options, monkeypatch):
    """--schedule: the clock thread ticks and the queue runs what came due."""
    now = [at("2026-12-21T15:29:00+00:00")]
    real = Scheduler.__init__

    def with_clock(self, *args, **kwargs):
        real(self, *args, **{**kwargs, "clock": lambda: now[0]})

    monkeypatch.setattr(Scheduler, "__init__", with_clock)
    monkeypatch.setattr(sched, "WAKE", 0.2)  # the clock thread looks at the (fake) clock more often
    dev.check_args(argparse.Namespace(schedule=True))
    app = create_app(Workspace.for_project(proj), project=proj, port=4000)
    with TestClient(app, base_url=BASE) as client:
        assert client.get("/api/jobs").json()["scheduler"]["on"] is True
        now[0] = at("2026-12-21T15:30:00+00:00")
        done = wait_until(lambda: [r for r in client.get("/api/jobs/runs").json()["items"]
                                   if r["job"] == "daily" and r["status"] == "succeeded"], seconds=30, what="daily")
        assert done[0]["trigger"] == "schedule" and done[0]["scheduledFor"] == "2026-12-21T15:30:00+00:00"


def test_a_bundle_has_no_jobs(project, tmp_path, options):
    from metric_layer.bundle import write_bundle

    write_bundle(project, tmp_path / "bundle")
    app = create_app(Workspace.for_bundle(tmp_path / "bundle"), port=4000, watch=False)
    assert not any(getattr(route, "path", "").startswith("/api/jobs") and route.endpoint.__module__ == dev.__name__
                   for route in app.routes)
    with TestClient(app, base_url=BASE) as client:
        assert client.get("/api/project").json()["features"]["jobs"] is False
        assert client.get("/api/jobs").json()["code"] == "not_implemented"  # app.py's answer for a row nobody serves
    cloud = create_app(Workspace.for_project(project), project=project, port=4000, local=False)
    with TestClient(cloud, base_url=BASE) as client:
        assert client.get("/api/jobs").status_code == 404
        assert client.get("/api/project").json()["features"]["jobs"] is False


def test_two_projects(tmp_path, fake_steps, capsys):
    growth = make_project(tmp_path / "growth")
    finance = make_project(tmp_path / "finance")
    app = create_app([Workspace.for_project(growth), Workspace.for_project(finance)], project=[growth, finance],
                     port=4000)
    with TestClient(app, base_url=BASE) as client:
        assert client.get("/api/jobs").status_code == 404
        slow = client.post("/api/p/growth/jobs/slow/run").json()["run"]
        quick = client.post("/api/p/growth/jobs/build/run").json()["run"]
        other = client.post("/api/p/finance/jobs/build/run").json()["run"]
        wait_until(lambda: client.get(f"/api/p/finance/jobs/runs/{other['id']}").json()["status"] == "succeeded",
                   what="finance's run")  # a project's runs don't wait for another's
        assert client.get(f"/api/p/growth/jobs/runs/{quick['id']}").json()["status"] == "queued"  # one at a time
        client.post(f"/api/p/growth/jobs/runs/{slow['id']}/cancel")
        wait_until(lambda: client.get(f"/api/p/growth/jobs/runs/{quick['id']}").json()["status"] == "succeeded",
                   what="growth's second run")
        assert client.get(f"/api/p/finance/jobs/runs/{slow['id']}").status_code == 404  # each project its own runs
    assert (growth.data / "logs" / "runs" / f"{quick['id']}.json").exists()
    assert (finance.data / "logs" / "runs" / f"{other['id']}.json").exists()
    assert not (finance.data / "logs" / "runs" / f"{slow['id']}.json").exists()
    out = capsys.readouterr().out
    assert re.search(r"\d\d:\d\d:\d\d  finance: job build started \(Run now\)", out)
    assert re.search(r"\d\d:\d\d:\d\d  growth: job slow canceled\n", out)


# ---- the review's findings ----------------------------------------------------------------------------------


def test_the_clock_and_the_page_never_deadlock(proj):
    """tick() queues runs while it holds data/schedule.json's lock; meanwhile Run now,
    Cancel and the page's reads save and read runs. Bounded: it fails, never hangs."""
    jobs = 'version: 1\njobs:\n  q:\n    steps: [ml build]\n    schedule: "*/15 * * * *"\n' \
           '  build:\n    steps: [ml build]\n'
    (proj.root / "jobs.yml").write_text(jobs, encoding="utf-8")
    moment, guard = [at("2026-12-21T00:00:00+00:00")], threading.Lock()

    def now():
        with guard:
            return moment[0]

    scheduler = Scheduler(proj, clock=now, say=Lines())
    scheduler.tick(now())
    counts = {"tick": 0, "run now": 0, "cancel": 0, "read": 0}
    stop, errors = threading.Event(), []

    def tick():
        with guard:
            moment[0] += timedelta(minutes=15)
        scheduler.tick(now())

    def cancel():
        for run in scheduler.runs(3):
            if run.status in ("queued", "waiting"):
                scheduler.cancel(run.id)

    def read():
        scheduler.jobs()
        scheduler.runs(50)

    def loop(name, step):
        def body():
            try:
                while not stop.is_set():
                    step()
                    counts[name] += 1
            except Exception as error:  # noqa: BLE001
                errors.append(error)
        return threading.Thread(target=body, name=name, daemon=True)

    threads = [loop("tick", tick), loop("run now", lambda: scheduler.run_now("build")), loop("cancel", cancel),
               loop("read", read)]
    for thread in threads:
        thread.start()
    time.sleep(6)
    stop.set()
    for thread in threads:
        thread.join(15)
    assert [thread.name for thread in threads if thread.is_alive()] == [], f"deadlocked; counts {counts}"
    assert errors == []
    assert all(counts.values()), counts


def test_canceling_a_run_while_a_newer_one_replaces_it(proj, monkeypatch):
    """The newer run takes it out of the queue, then ends it. A Cancel in between waits for that end;
    it used to say that ml schedule runs it in another terminal."""
    scheduler = Scheduler(proj, say=Lines())
    first, end, between = scheduler.run_now("build"), scheduler._end, threading.Event()

    def slowly(run, *args, **kwargs):
        between.set()
        time.sleep(0.5)
        end(run, *args, **kwargs)

    monkeypatch.setattr(scheduler, "_end", slowly)
    newer = threading.Thread(target=scheduler.run_now, args=("build",), daemon=True)
    newer.start()
    assert between.wait(10)
    assert scheduler.cancel(first.id).status == "canceled"
    newer.join(10)
    assert not newer.is_alive()


def test_a_runs_last_record_is_never_taken_for_a_dead_ones(proj):
    """A reader of data/logs/runs (GET /api/jobs) while runs end: each record says
    what its run says, never "ml stopped before it finished"."""
    names = [f"j{n:02d}" for n in range(30)]
    (proj.root / "jobs.yml").write_text("version: 1\njobs:\n" + "".join(f"  {n}:\n    steps: [ml build]\n"
                                                                     for n in names), encoding="utf-8")
    for _ in range(3):
        scheduler = Scheduler(proj, say=Lines())
        runs = [scheduler.run_now(name) for name in names]
        stop = threading.Event()

        def read():
            while not stop.is_set():
                scheduler.runs(50)

        readers = [threading.Thread(target=read, daemon=True) for _ in range(2)]
        for thread in readers:
            thread.start()
        for run in runs:
            scheduler.cancel(run.id)
        stop.set()
        for thread in readers:
            thread.join(10)
        for run in runs:
            saved = json.loads((proj.data / "logs" / "runs" / f"{run.id}.json").read_text(encoding="utf-8"))
            assert (saved["status"], saved["summary"]) == ("canceled", "canceled"), (run.id, saved["summary"])


def test_ended_runs_keep_their_records_while_the_page_reads(proj, monkeypatch):
    """The same with real runs that pass and one that times out."""
    real_timeout = Scheduler._timeout
    monkeypatch.setattr(Scheduler, "_timeout", lambda self, job: 1.5 if job.name == "slow" else real_timeout(self, job))
    scheduler = Scheduler(proj, say=Lines())
    stop = threading.Event()

    def read():
        while not stop.is_set():
            scheduler.runs(50)
            scheduler.jobs()

    readers = [threading.Thread(target=read, daemon=True) for _ in range(2)]
    for thread in readers:
        thread.start()
    ended = []
    try:
        for name in ("build", "build", "slow", "build"):
            run = scheduler.run_now(name)
            scheduler.run_queue()
            ended.append(run)
    finally:
        stop.set()
        for thread in readers:
            thread.join(10)
    assert [run.status for run in ended] == ["succeeded", "succeeded", "timed_out", "succeeded"]
    for run in ended:
        saved = json.loads((proj.data / "logs" / "runs" / f"{run.id}.json").read_text(encoding="utf-8"))
        assert (saved["status"], saved["summary"], saved["seconds"]) == (run.status, run.summary, run.seconds)


def test_a_cancel_that_comes_as_a_busy_child_ends_cancels_the_run(proj, quick_retries, monkeypatch):
    """Cancel after the child failed on the lock, before the run would go back to
    waiting: the run is canceled, not queued again to run later."""
    monkeypatch.setattr(sched, "BUSY_SECONDS", 30.0)
    monkeypatch.setattr(Scheduler, "_lock_holder", lambda self: None)  # the child's message decides
    original, injected, answers = Scheduler._finish, [], []

    def finish(self, run, job, code, reason, tail, control, seconds, before):
        if not injected:
            injected.append(True)
            threading.Thread(target=lambda: answers.append(self.cancel(run.id).status), daemon=True).start()
            wait_until(lambda: control.stop is not None, what="the cancel")
        return original(self, run, job, code, reason, tail, control, seconds, before)

    monkeypatch.setattr(Scheduler, "_finish", finish)
    lines = Lines()
    scheduler = Scheduler(proj, say=lines)
    release, thread = hold_lock(proj)
    try:
        run = scheduler.run_now("build")
        assert scheduler.run_queue() == [run]
    finally:
        release.set()
        thread.join()
    wait_until(lambda: answers, what="the cancel's answer")
    assert answers == ["canceled"] and (run.status, run.summary) == ("canceled", "canceled")
    assert [text for text in lines.texts() if "waiting" in text] == []


@pytest.mark.git
def test_on_commit_in_a_reftable_repository(proj):
    root = proj.root
    made = subprocess.run(["git", "init", "-q", "--ref-format=reftable", "-b", "main", str(root)], capture_output=True,
                          text=True, encoding="utf-8")
    if made.returncode != 0 or not (root / ".git" / "reftable").is_dir():
        pytest.skip("this git can't make a reftable repository")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "First")
    head = sched.git_head(root)
    assert (head.branch, head.sha, head.busy) == ("main", git(root, "rev-parse", "HEAD"), False)
    lines = Lines()
    scheduler = Scheduler(proj, on_commit=True, schedules=False, say=lines)
    assert scheduler.entries() == [("build", "on each new commit on main")]
    assert scheduler.poll_commit() == []
    git(root, "commit", "-q", "--allow-empty", "-m", "Second")
    (run,) = scheduler.poll_commit()
    assert run.note == f"commit {git(root, 'rev-parse', 'HEAD')[:7]} on main"
    git(root, "checkout", "-q", "-b", "feature")
    assert scheduler.poll_commit() == []
    git(root, "checkout", "-q", "--detach")
    assert sched.git_head(root).branch is None and scheduler.poll_commit() == []
    scheduler.stop()


def test_a_runs_seconds_are_the_jobs_own(proj):
    """The summary, the run's seconds, ml run's log and job_finished say one number;
    finishedAt less startedAt rounds to it, as the page's Took does."""
    (proj.root / "jobs.yml").write_text("version: 1\njobs:\n  nap:\n    steps: [ml build --select tag:nap]\n",
                                        encoding="utf-8")
    scheduler = Scheduler(proj, say=Lines())
    run = scheduler.run_now("nap")
    scheduler.run_queue()
    events = [json.loads(line) for line in run.events.read_text(encoding="utf-8").splitlines()]
    took = next(event for event in events if event["event"] == "job_finished")["seconds"]
    assert took >= 1.2 and run.seconds == took and run.summary == f"passed in {took:.1f} s"
    assert f"Job nap passed in {took:.1f} s." in scheduler.log_text(run.id)
    body = scheduler.snapshot(run)
    assert body["seconds"] == took and body["summary"] == run.summary
    started, finished = (datetime.fromisoformat(body[key]) for key in ("startedAt", "finishedAt"))
    assert (finished - started).total_seconds() == int(took + 0.5)
    assert run.steps[0]["seconds"] <= took
    queued = scheduler.run_now("nap")
    scheduler.cancel(queued.id)
    assert queued.seconds is None and scheduler.snapshot(queued)["seconds"] is None  # it never ran


def test_the_start_up_lines_are_ready_before_ml_dev_listens(proj, capsys, options, monkeypatch):
    """ml dev prints them from another thread once it listens, so the lifespan works
    them out first; printing reads nothing."""
    dev.check_args(argparse.Namespace(schedule=True))
    app = create_app(Workspace.for_project(proj), project=proj, port=4000)
    with TestClient(app, base_url=BASE):
        for name in ("entries", "mistake", "scheduled_count", "jobs_error"):
            monkeypatch.setattr(Scheduler, name, lambda *args, **kwargs: pytest.fail("worked out while printing"))
        _print_start(app, 4000, None)
    out = capsys.readouterr().out
    assert re.search(r"\n  Schedules   daily        Mon–Fri 15:30 UTC · next .+\n"
                     r"              hourly_fx    every hour Mon–Fri · next .+\n  Watching    ", out), out


def test_a_running_jobs_row_says_so(proj):
    """GET /api/jobs: each job's activeRun is its queued, waiting or running run (the
    running one first); lastRun stays the newest that ended."""
    app = create_app(Workspace.for_project(proj), project=proj, port=4000)
    with TestClient(app, base_url=BASE) as client:
        def row(name):
            return next(job for job in client.get("/api/jobs").json()["jobs"] if job["name"] == name)

        assert row("slow")["activeRun"] is None
        slow = client.post("/api/jobs/slow/run").json()["run"]
        wait_until(lambda: client.get(f"/api/jobs/runs/{slow['id']}").json()["status"] == "running", what="slow")
        again = client.post("/api/jobs/slow/run").json()["run"]  # queued behind it
        active = row("slow")["activeRun"]
        assert (active["id"], active["status"]) == (slow["id"], "running") and active["startedAt"]
        assert row("slow")["lastRun"] is None and row("daily")["activeRun"] is None
        client.post(f"/api/jobs/runs/{again['id']}/cancel")
        client.post(f"/api/jobs/runs/{slow['id']}/cancel")
        assert row("slow")["activeRun"] is None
        assert (row("slow")["lastRun"]["id"], row("slow")["lastRun"]["status"]) == (slow["id"], "canceled")


def test_the_package_rules_hold_for_the_scheduler():
    """Rule 20 and 2.0 rule 12: scheduling imports no engine or project code."""
    code = ("import sys\nfrom metric_layer import scheduler, jobs\n"
            "heavy = [m for m in ('metricflow', 'duckdb', 'pandas', 'dbt', 'starlette') if m in sys.modules]\n"
            "assert not heavy, heavy\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    text = Path(sched.__file__).read_text(encoding="utf-8") + Path(dev.__file__).read_text(encoding="utf-8")
    assert "STUB" not in text and "import duckdb" not in text
