"""jobs.yml, fire times, `ml run` and `ml jobs` (track P5-jobs; contract 2.3, 7.2's P5 row).

The contract's five-job example is EXAMPLE below, line for line, so each error in
2.3's table is checked at the line the contract and board 7 give it.
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from metric_layer import jobs
from metric_layer.cli import main
from metric_layer.files import FileError, ProjectError, UsageError
from metric_layer.jobs import Job, due, jobs_for, next_runs, parse_job_file, parse_jobs
from metric_layer.project import load_project
from metric_layer.scaffold import create_project

UTC = timezone.utc

EXAMPLE = """\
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
"""


def job(schedule: str | tuple[str, ...], zone: str = "UTC", **fields) -> Job:
    schedules = (schedule,) if isinstance(schedule, str) else tuple(schedule)
    values = dict(name="j", title="j", steps=("ml build",), schedules=schedules, timezone=zone, on_push=False,
                  after=None, environments=None, retries=0, timeout_minutes=20, line=1)
    values.update(fields)
    return Job(**values)


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


def error_of(text: str) -> FileError:
    with pytest.raises(FileError) as caught:
        parse_jobs(text)
    return caught.value


def replace(old: str, new: str, text: str = EXAMPLE) -> str:
    assert old in text, old
    return text.replace(old, new, 1)


# ---- parsing ---------------------------------------------------------------------------------


def test_the_contract_example_parses():
    parsed = parse_jobs(EXAMPLE)
    assert not parsed.implicit
    assert list(parsed.jobs) == ["daily", "build", "backfill", "hourly_fx", "slow_models"]
    daily = parsed.jobs["daily"]
    assert daily == Job(name="daily", title="Daily refresh", steps=("ml ingest", "ml build"),
                        schedules=("30 15 * * 1-5",), timezone="Europe/London", on_push=False, after=None,
                        environments=None, retries=1, timeout_minutes=20, line=5)
    backfill = parsed.jobs["backfill"]
    assert backfill.steps == ("ml ingest exchange_rates --full-refresh", "ml build")
    assert backfill.environments == ("production",) and backfill.timeout_minutes == 45 and backfill.title == "backfill"
    assert parsed.jobs["build"].on_push and not parsed.jobs["build"].schedules
    assert parsed.jobs["hourly_fx"].steps == ("ml ingest exchange_rates", "ml build --select +fct_spend_fx")
    assert parsed.jobs["hourly_fx"].timezone == "UTC"
    assert parsed.jobs["slow_models"].after == "daily" and parsed.jobs["slow_models"].line == 33


def test_the_template_jobs_file_is_what_setup_writes(tmp_path):
    root = create_project(tmp_path / "x", zone="UTC")
    text = (root / "jobs.yml").read_text(encoding="utf-8")
    assert text == (Path(jobs.__file__).parent / "template" / "jobs.yml").read_text(encoding="utf-8")
    parsed = jobs.load_jobs(load_project(root))
    assert {name: (j.steps, j.schedules, j.timezone, j.on_push) for name, j in parsed.jobs.items()} == {
        "daily": (("ml ingest", "ml build"), ("30 15 * * 1-5",), "UTC", False),
        "build": (("ml build",), (), "UTC", True),
        "ci": (("ml build",), (), "UTC", False),
    }
    assert parsed.jobs["ci"].on_pull_request and not parsed.jobs["build"].on_pull_request
    assert parsed.jobs["daily"].title == "Daily refresh"


def test_without_jobs_yml_there_is_one_implicit_job(tmp_path):
    parsed = parse_jobs(None)
    assert parsed.implicit and list(parsed.jobs) == ["build"]
    assert parsed.jobs["build"] == Job("build", "build", ("ml build",), (), "UTC", True, None, None, 0, 20, 0)
    root = create_project(tmp_path / "x", zone="UTC")
    (root / "jobs.yml").unlink()
    assert jobs.load_jobs(load_project(root)).implicit


def test_jobs_for_and_downstream():
    parsed = parse_jobs(EXAMPLE)
    assert [j.name for j in jobs_for(parsed, "production")] == ["daily", "build", "backfill", "hourly_fx", "slow_models"]
    assert [j.name for j in jobs_for(parsed, "staging")] == ["daily", "build", "hourly_fx", "slow_models"]
    assert [j.name for j in jobs.downstream(parsed, "daily")] == ["slow_models"]
    assert jobs.downstream(parsed, "build") == []


# ---- 2.3's validation errors, each with its line ------------------------------------------------------

TABLE = [
    # (mistake, line, message)
    (replace("      - ml ingest\n      - ml build\n    schedule", "      - dbt run\n      - ml build\n    schedule"), 8,
     'Steps run ml commands only, like "ml build". Shell commands such as "dbt run" aren\'t allowed.'),
    (replace("      - ml build\n    schedule", "      - ml buld\n    schedule"), 9,
     'Unknown step "ml buld". Steps are ml ingest, build, test, freshness, snapshot, export, dbt or dbt-cloud sync. Did you mean ml build?'),
    (replace('"30 15 * * 1-5"', '"30 25 * * *"'), 10, '"30 25 * * *" isn\'t a valid schedule: the hour must be 0 to 23.'),
    (replace('"30 15 * * 1-5"', '"*/5 * * * *"'), 10,
     '"*/5 * * * *" runs every 5 minutes. A schedule can run at most once every 15 minutes.'),
    (replace("timezone: Europe/London", "timezone: Europe/Londn"), 11,
     "Unknown time zone Europe/Londn. Did you mean Europe/London?"),
    (replace("    schedule: \"30 15", "    shedule: \"30 15"), 10,
     "Unknown setting shedule. Did you mean schedule?\n(If this is a new setting, it may need a newer ml; you have "),
    (replace('    schedule: "30 15 * * 1-5"         # cron: minute hour day-of-month month day-of-week\n', ""), 10,
     "timezone only applies to a schedule. Add schedule:, or remove timezone."),
    (replace("after: daily", "after: dayly"), 35, "after names dayly, but there's no such job. Did you mean daily?"),
    (replace("      - ml build --select tag:slow", "      - ml build --select 'fct;rm'"), 37,
     '"fct;rm" isn\'t a dbt selector. Selectors use letters, digits and _ . : + * @ / , - (not first)'),
]


@pytest.mark.parametrize("text, line, message", TABLE, ids=[m[:40] for _, _, m in TABLE])
def test_each_mistake_in_the_contract_table(text, line, message):
    error = error_of(text)
    assert (error.file, error.line) == ("jobs.yml", line)
    assert error.message.startswith(message)
    assert str(error).startswith(f"jobs.yml, line {line}\n")


def test_the_shell_step_of_the_table_in_its_flow_form():
    error = error_of("version: 1\njobs:\n  a:\n    title: A\n    on_push: true\n    steps: [dbt run]\n")
    assert error.line == 6 and error.message.startswith('Steps run ml commands only, like "ml build".')


def test_after_loops_are_refused_with_the_line_of_the_first_job():
    text = "version: 1\njobs:\n  a:\n    steps: [ml build]\n    after: b\n  b:\n    steps: [ml build]\n    after: a\n"
    error = error_of(text)
    assert (error.line, error.message) == (5, "after makes a loop: a runs after b, which runs after a. Remove one of them.")
    three = ("version: 1\njobs:\n  x:\n    steps: [ml build]\n    after: z\n  y:\n    steps: [ml build]\n    after: x\n"
             "  z:\n    steps: [ml build]\n    after: y\n")
    assert error_of(three).message == ("after makes a loop: x runs after z, which runs after y, which runs after x. "
                                       "Remove one of them.")
    itself = error_of("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    after: daily\n")
    assert (itself.line, itself.message) == (5, "after makes a loop: daily runs after itself. Remove after from daily.")
    tail = ("version: 1\njobs:\n  a:\n    steps: [ml build]\n    after: b\n  b:\n    steps: [ml build]\n    after: c\n"
            "  c:\n    steps: [ml build]\n    after: b\n")
    assert error_of(tail).message.startswith("after makes a loop: b runs after c, which runs after b.")


def test_after_combines_with_schedule_and_push():
    text = ('version: 1\njobs:\n  a:\n    steps: [ml build]\n  b:\n    steps: [ml build]\n    after: a\n'
            '    on_push: true\n    schedule: "0 6 * * *"\n')
    b = parse_jobs(text).jobs["b"]
    assert (b.after, b.on_push, b.schedules) == ("a", True, ("0 6 * * *",))


OTHER_MISTAKES = [
    ("", 1, "jobs.yml is empty. Start it with version: 1, then jobs:."),
    ("- ml build\n", 1, "jobs.yml holds version: 1 and jobs:, each on its own line."),
    ("jobs: {}\n", 1, "Start jobs.yml with version: 1."),
    ("version: 2\njobs: {}\n", 1, "jobs.yml version 2 needs a newer ml; you have "),
    ("version: true\njobs: {}\n", 1, "Start jobs.yml with version: 1."),
    ("version: 1\n", 1, "jobs.yml needs jobs:"),
    ("version: 1\njobs: [daily]\n", 2, "jobs: holds one entry per job"),
    ("version: 1\njobs: {}\nschedule: x\n", 3, "Unknown setting schedule."),
    ("version: 1\njobs:\n  Daily:\n    steps: [ml build]\n", 3, '"Daily" isn\'t a job name. Job names start with a lowercase'),
    ("version: 1\njobs:\n  yes:\n    steps: [ml build]\n", 3, 'yes isn\'t a job name: YAML reads it as true or false.'),
    ("version: 1\njobs:\n  daily:\n", 3, "daily has no settings. Give it steps:"),
    ("version: 1\njobs:\n  daily: ml build\n", 3, "daily holds settings like steps:"),
    ("version: 1\njobs:\n  daily:\n    title: Daily\n", 3, "daily has no steps. Add steps:"),
    ("version: 1\njobs:\n  daily:\n    steps: ml build\n", 4, "steps is a list, like steps: [ml ingest, ml build]"),
    ("version: 1\njobs:\n  daily:\n    steps: []\n", 4, "daily has no steps. Add at least one"),
    ("version: 1\njobs:\n  daily:\n    steps: [" + ", ".join(["ml build"] * 11) + "]\n", 4,
     "daily has 11 steps; a job can have at most 10."),
    ("version: 1\njobs:\n  daily:\n    steps:\n      - ml build\n      - 7\n", 6, 'A step is an ml command, like "ml build".'),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    on: push\n", 5,
     "Unknown setting on. jobs.yml has no on:; use on_push: true, on_pull_request: true, schedule: or after:."),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    on_push: \"yes\"\n", 5, "on_push is true or false."),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    after: [a, b]\n", 5, "after names one job, like after: daily."),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    environments: production\n", 5,
     "environments is a list of cloud environment names"),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    environments: []\n", 5,
     "environments is a list of cloud environment names"),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    environments:\n      - production\n      - Prod_1\n", 7,
     "Prod_1 isn't an environment name."),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    retries: 4\n", 5, "retries is a number from 0 to 3."),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    retries: true\n", 5, "retries is a number from 0 to 3."),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    timeout: 61m\n", 5, "timeout is minutes, like timeout: 45m"),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    timeout: 0m\n", 5, "timeout is minutes"),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    timeout: 45\n", 5, "timeout is minutes"),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    timeout: 1h\n", 5, "timeout is minutes"),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    title: \"\"\n", 5, "title is text on one line"),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    schedule: 5\n", 5, "schedule is cron text in quotes"),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    schedule: []\n", 5, "schedule: [] names no times."),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    schedule: */30 * * * *\n", 5,
     'A schedule that starts with * needs quotes, like schedule: "*/30 * * * *".'),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    schedule:\n      - \"0 6 * * *\"\n      - */30 * * * *\n", 7,
     "A schedule that starts with * needs quotes"),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n  daily:\n    steps: [ml build]\n", 5,
     "Duplicate key daily on lines 3 and 5."),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    steps: [ml ingest]\n", 5, "Duplicate key steps on lines 4 and 5."),
    ("version: 1\njobs:\n  daily: &x\n    steps: [ml build]\n", 3, "YAML anchors and aliases (& and *) aren't allowed."),
    ("version: 1\njobs:\n  daily:\n    steps: [ml build]\n    on_pull_request: \"yes\"\n", 5,
     "on_pull_request is true or false."),
]


@pytest.mark.parametrize("text, line, message", OTHER_MISTAKES, ids=[m[:40] for _, _, m in OTHER_MISTAKES])
def test_other_mistakes_name_the_line_and_the_fix(text, line, message):
    error = error_of(text)
    assert (error.line, error.message[: len(message)]) == (line, message)


def test_an_unknown_setting_says_a_newer_ml_may_know_it():
    error = error_of(replace("retries: 1", "retry: 1"))
    assert error.message == ("Unknown setting retry. Did you mean retries?\n"
                             f"(If this is a new setting, it may need a newer ml; you have {jobs_version()}.)")


def jobs_version() -> str:
    from metric_layer import __version__

    return __version__


def test_a_job_name_suggests_a_valid_one():
    error = error_of("version: 1\njobs:\n  Daily Refresh:\n    steps: [ml build]\n")
    assert error.message.endswith("Try daily_refresh.")


# ---- steps -----------------------------------------------------------------------------------

STEPS = [
    ("ml build", "ml build"),
    ("  ml   build  ", "ml build"),
    ("ml ingest", "ml ingest"),
    ("ml ingest exchange_rates --full-refresh", "ml ingest exchange_rates --full-refresh"),
    ("ml ingest --full-refresh exchange_rates other", "ml ingest exchange_rates other --full-refresh"),
    ("ml build --select +fct_spend_fx", "ml build --select +fct_spend_fx"),
    ("ml build --select=a --select b c --exclude tag:slow", "ml build --select a b c --exclude tag:slow"),
    ("ml build --select fct_a,fct_b", "ml build --select fct_a,fct_b"),
    ("ml ingest -- exchange_rates", "ml ingest exchange_rates"),
    ("ml\u00a0build\t--select\u2009a", "ml build --select a"),  # tabs and other spaces are spaces
    ("ml build --exclude path:models/fx", "ml build --exclude path:models/fx"),
    ("ml build --select 'fct_*'", "ml build --select 'fct_*'"),
    ("ml build --select @fct_a", "ml build --select @fct_a"),
]


@pytest.mark.parametrize("step, normal", STEPS)
def test_allowed_steps_are_normalised(step, normal):
    assert jobs.parse_step(step) == normal
    assert jobs.parse_step(normal) == normal  # normalising twice changes nothing


REFUSED_STEPS = [
    ("ml build --target prod", "The target comes from the environment; leave out --target."),
    ("ml build --target=prod", "The target comes from the environment; leave out --target."),
    ("ml ingest --targ prod", "The target comes from the environment; leave out --target."),
    ("ml build --target", "The target comes from the environment; leave out --target."),
    ("ml build --sel fct_a", "Write flags in full in steps: --select, not --sel. A shorter form could mean another flag in a later ml."),
    ("ml ingest --full", "Write flags in full in steps: --full-refresh, not --full."),
    ("ml ingest rates -- --full-refresh", '"--full-refresh" isn\'t a source name. Sources are the files in ingestion/'),
    ("ml ingest -- -x", '"-x" isn\'t a source name.'),
    ("ml ingest Rates", '"Rates" isn\'t a source name.'),
    ("ml ingest " + "a" * 41, '"' + "a" * 41 + '" isn\'t a source name.'),
    ("ml ingest exchange_rates \u2014full-refresh", 'Flags start with two hyphens, like --select; "\u2014full-refresh" starts with a long dash.'),
    ("ml build \u2013select x", 'Flags start with two hyphens, like --select; "\u2013select" starts with a long dash.'),
    ("ml bu\x00ild", 'Steps can\'t hold control characters or invisible marks; "ml bu\\u0000ild" has U+0000.'),
    ("ml build \x1b[2J", "Steps can't hold control characters or invisible marks;"),
    ("ml ingest \u202eetar", "Steps can't hold control characters or invisible marks;"),
    ("ml ingest \ud800", "Steps can't hold control characters or invisible marks;"),
    ("ml ingest " + "--f " * 25000, "A step can be at most 5,000 characters long; this one has 100,010."),
    ("ml build --select " + " ".join("m" for _ in range(100)), "A step can have at most 100 words; this one has 103."),
    ("ml build --bundle out", "The cloud bundles each build itself; leave out --bundle."),
    ("ml dev", "ml dev can't be a step. Steps are ml ingest, build, test, freshness, snapshot, export, dbt or dbt-cloud sync."),
    ("ml query gross_adds", "ml query can't be a step. Steps are ml ingest, build, test, freshness, snapshot, export, dbt or dbt-cloud sync."),
    ("ml bundle out", "The cloud bundles each build itself."),
    ("ml run daily", "A step can't run another job. Steps are ml ingest, build, test, freshness, snapshot, export, dbt or dbt-cloud sync. To run a job after another, give it after:."),
    ("ml", 'Unknown step "ml". Steps are ml ingest, build, test, freshness, snapshot, export, dbt or dbt-cloud sync.'),
    ("ml --version", 'Unknown step "ml --version". Steps are ml ingest, build, test, freshness, snapshot, export, dbt or dbt-cloud sync.'),
    ("ml ingets", 'Unknown step "ml ingets". Steps are ml ingest, build, test, freshness, snapshot, export, dbt or dbt-cloud sync. Did you mean ml ingest?'),
    ("dbt run", 'Steps run ml commands only, like "ml build". Shell commands such as "dbt run" aren\'t allowed.'),
    ("ml build && dbt run", 'Steps run ml commands only, like "ml build". Shell commands such as "ml build && dbt run" aren\'t allowed.'),
    ("ml build | tee log", 'Steps run ml commands only, like "ml build". Shell commands such as "ml build | tee log" aren\'t allowed.'),
    ("ml build > out", 'Steps run ml commands only, like "ml build". Shell commands such as "ml build > out" aren\'t allowed.'),
    ("ML build", 'Steps run ml commands only, like "ml build". Shell commands such as "ML build" aren\'t allowed.'),
    ("ml build --selct x", 'Unknown flag --selct in "ml build --selct x". ml build in a step takes --select, --exclude and --test. Did you mean --select?'),
    ("ml ingest --full-refreh", 'Unknown flag --full-refreh in "ml ingest --full-refreh". ml ingest in a step takes source names, --full-refresh, --start, --end and --lookback. Did you mean --full-refresh?'),
    ("ml build fct_marketing", "ml build takes no names. To choose what runs, use --select fct_marketing."),
    ("ml build --select", "--select needs a value, like --select tag:slow."),
    ("ml build --help", "ml build in a step takes --select, --exclude and --test; leave out --help."),
    ("ml build --he", "ml build in a step takes --select, --exclude and --test; leave out --help."),
    ("ml build -h", "ml build in a step takes --select, --exclude and --test; leave out --help."),
    ("ml build --select=-x", '"-x" isn\'t a dbt selector.'),
    ("ml build --select -x", "--select needs a value, like --select tag:slow."),
    ("ml build --select -1", '"-1" isn\'t a dbt selector.'),
    ("ml build --exclude 'a b'", '"a b" isn\'t a dbt selector.'),
    ("ml build --select " + " ".join(f"m{i}" for i in range(21)), "--select takes at most 20 selectors."),
    ("ml build 'unclosed", '"ml build \'unclosed" can\'t be read as a command (no closing quotation).'),
    ("", 'A step is an ml command, like "ml build".'),
    ("ml build\nml ingest", 'A step is one ml command on one line, like "ml build"'),
]


@pytest.mark.parametrize("step, message", REFUSED_STEPS)
def test_refused_steps_say_why(step, message):
    with pytest.raises(ValueError) as caught:
        jobs.parse_step(step)
    assert str(caught.value).startswith(message)


def test_steps_never_print_and_never_exit(capsys):
    for step in ("ml build --help", "ml build --nope", "ml --version", "ml build -h"):
        with pytest.raises(ValueError):
            jobs.parse_step(step)
    assert capsys.readouterr() == ("", "")


def test_the_selector_rule_is_builds():
    from metric_layer import build

    assert jobs.SELECTOR.pattern == build.SELECTOR.pattern and jobs.MAX_SELECTORS == build.MAX_SELECTORS
    with pytest.raises(UsageError) as caught:
        build.check_selectors("--select", ["fct;rm"])
    with pytest.raises(ValueError) as ours:
        jobs.parse_step("ml build --select 'fct;rm'")
    assert str(ours.value) == str(caught.value)


# ---- cron texts ------------------------------------------------------------------------------

CRON_ERRORS = [
    ("61 * * * *", "the minute must be 0 to 59"),
    ("* 24 * * *", "the hour must be 0 to 23"),
    ("0 0 0 * *", "the day of the month must be 1 to 31"),
    ("0 0 32 * *", "the day of the month must be 1 to 31"),
    ("0 0 * 13 *", "the month must be 1 to 12 or JAN to DEC"),
    ("0 0 * foo *", "the month must be 1 to 12 or JAN to DEC"),
    ("0 0 * * 8", "the day of the week must be 0 to 7 or SUN to SAT"),
    ("0 0 * * mon-fry", "the day of the week must be 0 to 7 or SUN to SAT"),
    ("0 0 * * L", "the day of the week must be 0 to 7 or SUN to SAT"),
    ("0 0 ? * *", "the day of the month must be 1 to 31"),
    ("*/0 * * * *", "the step after / in the minute must be a whole number from 1"),
    ("0 10-5 * * *", "the hour range 10-5 goes backwards; write it from the lower value"),
    ("0 0 * * *  *", "it has 6 fields; a schedule has five fields: minute hour day-of-month month day-of-week"),
    ("0 0 * *", "it has 4 fields;"),
    ("", "it's empty;"),
    ("@daily", 'write it as five fields, "0 0 * * *"'),
    ("0 0 31 2 *", "no month it names has that day, so it never runs"),
    ("0 0 30 2,4 *", None),  # April has a 30th
    ("0 0 31 4,6,9,11 *", "no month it names has that day, so it never runs"),
    ("1,,2 * * * *", "the minute must be 0 to 59"),
    ("0 0 * * ٣", "the day of the week must be 0 to 7 or SUN to SAT"),  # digits are ASCII digits
]


@pytest.mark.parametrize("text, reason", CRON_ERRORS)
def test_cron_mistakes_say_which_field(text, reason):
    if reason is None:
        assert jobs.check_schedule(text) == text
        return
    with pytest.raises(ValueError) as caught:
        jobs.check_schedule(text)
    assert str(caught.value).startswith(f'"{" ".join(text.split())}" isn\'t a valid schedule: {reason}')


def test_names_ranges_and_steps_parse_as_cron_does():
    assert jobs.check_schedule("  0   9  *  JAN-mar Mon-FRI ") == "0 9 * JAN-mar Mon-FRI"
    for text in ("0 9 * * 0", "0 9 * * 7", "0 9 * * SUN"):  # 0 and 7 are both Sunday
        runs = next_runs(job(text), at("2026-12-18T00:00:00+00:00"), 2)
        assert [r.weekday() for r in runs] == [6, 6]
    runs = next_runs(job("0 0 5/10 * *"), at("2026-12-01T00:00:00+00:00"), 3)  # a/n: from a, every n
    assert [r.day for r in runs] == [5, 15, 25]


def test_the_15_minute_floor():
    for text in ("*/15 * * * *", "0,15,30,45 9-17 * * 1-5", "0 * * * *", "59 23 * * *"):
        jobs.check_schedule(text)
    with pytest.raises(ValueError, match=r'"0,5 \* \* \* \*" can run 5 minutes after its last run\. A schedule'):
        jobs.check_schedule("0,5 * * * *")
    with pytest.raises(ValueError, match="runs every 10 minutes"):
        jobs.check_schedule("*/10 * * * *")
    with pytest.raises(ValueError, match="can run 10 minutes after its last run"):  # 23:55, then 00:05 the next day
        jobs.check_schedule("5,55 0,23 * * *")
    jobs.check_schedule("5,55 0,23 * * 1")  # Mondays only: 23:55 Monday is never followed by 00:05 Tuesday
    with pytest.raises(ValueError, match="can run 10 minutes"):
        jobs.check_schedule("5,55 0,23 * * 1,2")


def test_a_jobs_schedules_together_keep_the_floor():
    text = 'version: 1\njobs:\n  a:\n    steps: [ml build]\n    schedule:\n      - "0 * * * *"\n      - "5 * * * *"\n'
    error = error_of(text)
    assert (error.line, error.message) == (7, '"0 * * * *" and "5 * * * *" run 5 minutes apart. '
                                              "A job's schedules can run at most once every 15 minutes.")
    fine = [
        ['"0 9 * * 1"', '"5 9 * * 2"'],  # Monday 09:00 and Tuesday 09:05 are a day apart
        ['"0 9 * * *"', '"0 9 * * 1"'],  # the same moment on Mondays is one run
        ['"55 23 * * 1"', '"5 0 * * 1"'],  # Monday 23:55 and Monday 00:05
    ]
    for pair in fine:
        parse_jobs(f"version: 1\njobs:\n  a:\n    steps: [ml build]\n    schedule: [{', '.join(pair)}]\n")
    overnight = 'version: 1\njobs:\n  a:\n    steps: [ml build]\n    schedule: ["55 23 * * 1", "5 0 * * 2"]\n'
    assert error_of(overnight).message.startswith('"55 23 * * 1" and "5 0 * * 2" run 10 minutes apart.')
    many = ", ".join(f'"{m} {h} * * *"' for m in (0, 30) for h in range(11))
    assert error_of(f"version: 1\njobs:\n  a:\n    steps: [ml build]\n    schedule: [{many}]\n").message == (
        "A job can have at most 20 schedules.")


def test_both_day_fields_follow_cron():
    # Neither starts with *: either day matches (the 1st of the month, or a Monday).
    days = [r.date().isoformat() for r in next_runs(job("0 0 1 * 1"), at("2026-12-01T00:00:00+00:00"), 4)]
    assert days == ["2026-12-07", "2026-12-14", "2026-12-21", "2026-12-28"]
    days = [r.date().isoformat() for r in next_runs(job("0 0 1 * 1"), at("2026-12-28T00:00:00+00:00"), 2)]
    assert days == ["2027-01-01", "2027-01-04"]
    # One starts with *: both must match (odd days that are Mondays).
    days = [r.date().isoformat() for r in next_runs(job("0 0 */2 * 1"), at("2026-12-01T00:00:00+00:00"), 3)]
    assert days == ["2026-12-07", "2026-12-21", "2027-01-11"]
    # Leap days.
    assert next_runs(job("0 0 29 2 *"), at("2026-12-01T00:00:00+00:00"))[0] == at("2028-02-29T00:00:00+00:00")


def test_wall_clock_times_match_croniter_away_from_clock_changes():
    """croniter is the reference on days without a clock change, for every
    expression where it reads the day fields as cron does."""
    from croniter import croniter

    rng = random.Random(20261218)
    minutes = ["0", "30", "*/15", "*/20", "5,35", "10-50/20", "45"]
    hours = ["*", "0", "9-17", "*/6", "1,13", "23", "0-23/5"]
    doms = ["*", "1", "1,15", "10-20", "31", "28-31"]
    months = ["*", "1", "2", "jan-mar", "*/4", "6,12"]
    dows = ["*", "1-5", "0", "sat,sun", "7", "mon"]
    zone = "UTC"
    for _ in range(150):
        dom, dow = rng.choice(doms), rng.choice(dows)
        if dom != "*" and dow != "*" and (dom.startswith("*") or dow.startswith("*")):
            continue
        text = f"{rng.choice(minutes)} {rng.choice(hours)} {dom} {rng.choice(months)} {dow}"
        try:
            jobs.check_schedule(text)
        except ValueError:
            continue
        start = datetime(2026, 1, 1, 0, 7)
        expected = croniter(text, start).all_next(datetime)
        expected = [next(expected) for _ in range(40)]
        ours = next_runs(job(text, zone), start.replace(tzinfo=UTC), 40)
        assert [m.replace(tzinfo=None) for m in ours] == expected, text


# ---- fire times ------------------------------------------------------------------------------


def test_next_runs_and_due_are_utc_and_follow_the_zone():
    daily = parse_jobs(EXAMPLE).jobs["daily"]
    runs = next_runs(daily, at("2026-12-18T16:00:00+00:00"), 2)
    assert runs == [at("2026-12-21T15:30:00+00:00"), at("2026-12-22T15:30:00+00:00")]
    assert all(r.tzinfo is UTC for r in runs)
    summer = next_runs(daily, at("2026-06-01T00:00:00+00:00"))[0]
    assert summer == at("2026-06-01T14:30:00+00:00")  # 15:30 BST
    assert next_runs(parse_jobs(EXAMPLE).jobs["build"], at("2026-06-01T00:00:00+00:00"), 3) == []
    assert next_runs(daily, at("2026-06-01T00:00:00+00:00"), 0) == []


def test_naive_times_are_refused():
    with pytest.raises(ValueError, match="time zone"):
        next_runs(job("0 * * * *"), datetime(2026, 12, 18))
    with pytest.raises(ValueError, match="time zone"):
        due(job("0 * * * *"), datetime(2026, 12, 18), datetime(2026, 12, 19))


def test_due_is_after_since_up_to_until():
    hourly = job("0 * * * *")
    assert due(hourly, at("2026-12-18T10:00:00+00:00"), at("2026-12-18T12:00:00+00:00")) == [
        at("2026-12-18T11:00:00+00:00"), at("2026-12-18T12:00:00+00:00")]
    # The tick asks with since = next_run_at - 1 minute and takes the latest (3.8.1).
    next_run = next_runs(hourly, at("2026-12-18T10:10:00+00:00"))[0]
    found = due(hourly, next_run - timedelta(minutes=1), at("2026-12-18T14:03:00+00:00"))
    assert found[-1] == at("2026-12-18T14:00:00+00:00") and len(found) == 4
    assert due(hourly, at("2026-12-18T12:00:00+00:00"), at("2026-12-18T12:00:00+00:00")) == []


def test_several_schedules_merge_once_each():
    both = job(("0 9 * * *", "0 9 * * 1", "30 17 * * 1-5"), "Europe/London")
    runs = next_runs(both, at("2026-12-20T00:00:00+00:00"), 4)  # a Sunday
    assert runs == [at("2026-12-20T09:00:00+00:00"), at("2026-12-21T09:00:00+00:00"),
                    at("2026-12-21T17:30:00+00:00"), at("2026-12-22T09:00:00+00:00")]


def test_the_package_job_shape_the_cloud_builds():
    """C builds Job with keywords from its rows (services/jobs.as_package_job)."""
    row = Job(name="daily", title="Daily refresh", steps=("ml ingest", "ml build"), schedules=("30 15 * * 1-5",),
              timezone="Europe/London", on_push=False, after=None, environments=None, retries=1,
              timeout_minutes=20, line=5)
    assert next_runs(row, at("2026-12-18T12:00:00+00:00")) == [at("2026-12-18T15:30:00+00:00")]
    with pytest.raises(ValueError, match="isn't a valid schedule"):
        next_runs(job("61 * * * *"), at("2026-12-18T12:00:00+00:00"))


# ---- daylight saving: both transitions, three zones -----------------------------------------------

# (zone, the night the clocks go back, the night they go forward, a time that repeats, a time that is skipped)
ZONES = [
    ("Europe/London", "2026-10-25", "2026-03-29", "30 1 * * *", "30 1 * * *"),
    ("America/New_York", "2026-11-01", "2026-03-08", "30 1 * * *", "30 2 * * *"),
    ("Europe/Berlin", "2026-10-25", "2026-03-29", "30 2 * * *", "30 2 * * *"),
]


def wall(moment: datetime, zone: str) -> str:
    return moment.astimezone(ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M%z")


@pytest.mark.parametrize("zone, back, forward, repeated, skipped", ZONES, ids=[z[0] for z in ZONES])
def test_a_daily_time_that_happens_twice_runs_once(zone, back, forward, repeated, skipped):
    night = datetime.fromisoformat(back).replace(tzinfo=ZoneInfo(zone))
    runs = due(job(repeated, zone), night - timedelta(hours=12), night + timedelta(hours=30))
    hour = repeated.split()[1].zfill(2)
    assert [wall(r, zone)[:16] for r in runs] == [f"{back} {hour}:30", f"{(night + timedelta(days=1)):%Y-%m-%d} {hour}:30"]
    first = runs[0].astimezone(ZoneInfo(zone))
    assert first.utcoffset() > (first + timedelta(hours=3)).utcoffset()  # the summer offset: the first pass


@pytest.mark.parametrize("zone, back, forward, repeated, skipped", ZONES, ids=[z[0] for z in ZONES])
def test_hourly_runs_once_in_the_repeated_hour(zone, back, forward, repeated, skipped):
    night = datetime.fromisoformat(back).replace(tzinfo=ZoneInfo(zone))
    runs = due(job("0 * * * *", zone), night, night + timedelta(hours=5))
    walls = [wall(r, zone)[11:16] for r in runs]
    assert len(walls) == len(set(walls)) == 5  # 01:00 .. 05:00 once each, in five hours and one more of clock
    gaps = {(b - a) for a, b in zip(runs, runs[1:])}
    assert gaps == {timedelta(hours=1), timedelta(hours=2)}


@pytest.mark.parametrize("zone, back, forward, repeated, skipped", ZONES, ids=[z[0] for z in ZONES])
def test_every_15_minutes_follows_elapsed_time_through_both_changes(zone, back, forward, repeated, skipped):
    for night in (back, forward):
        start = datetime.fromisoformat(night).replace(tzinfo=ZoneInfo(zone))
        runs = due(job("*/15 * * * *", zone), start, start + timedelta(hours=5))
        assert {b - a for a, b in zip(runs, runs[1:])} == {timedelta(minutes=15)}
    start = datetime.fromisoformat(back).replace(tzinfo=ZoneInfo(zone))
    runs = due(job("*/15 * * * *", zone), start, start + timedelta(hours=5))
    repeated_hour = int(repeated.split()[1])
    passes = [r for r in runs if r.astimezone(ZoneInfo(zone)).hour == repeated_hour]
    assert len(passes) == 8  # four runs in each pass of the repeated hour
    assert len({wall(r, zone)[:16] for r in passes}) == 4


@pytest.mark.parametrize("zone, back, forward, repeated, skipped", ZONES, ids=[z[0] for z in ZONES])
def test_a_skipped_time_runs_at_the_next_valid_minute(zone, back, forward, repeated, skipped):
    night = datetime.fromisoformat(forward).replace(tzinfo=ZoneInfo(zone))
    runs = due(job(skipped, zone), night - timedelta(hours=12), night + timedelta(hours=30))
    hour = int(skipped.split()[1])
    jump = f"{forward} {hour + 1:02d}:00"  # the clocks jump from hour:00 to hour+1:00
    assert [wall(r, zone)[:16] for r in runs] == [jump, f"{(night + timedelta(days=1)):%Y-%m-%d} {hour:02d}:30"]


@pytest.mark.parametrize("zone, back, forward, repeated, skipped", ZONES, ids=[z[0] for z in ZONES])
@pytest.mark.parametrize("schedule", ["30 1 * * *", "30 2 * * *", "0 * * * *", "*/15 * * * *", "0,30 1-3 * * *"])
def test_next_runs_and_due_agree_wherever_the_window_starts(zone, back, forward, repeated, skipped, schedule):
    """The rule looks only at the clock, so the cloud's tick (due from the stored
    next run, then next_runs from now) never runs the repeated time twice."""
    the_job = job(schedule, zone)
    for night in (back, forward):
        start = datetime.fromisoformat(night).replace(tzinfo=ZoneInfo(zone)) - timedelta(hours=2)
        end = start + timedelta(hours=8)
        everything = due(the_job, start, end)
        assert everything == sorted(set(everything))
        moment = start
        while moment < end - timedelta(hours=2):
            later = [r for r in everything if r > moment]
            assert due(the_job, moment, end) == later
            upcoming = next_runs(the_job, moment, 1)
            assert upcoming == later[:1] if later else upcoming[0] > end
            moment += timedelta(minutes=7)
        # Walking the way the tick does visits each run once.
        walked, cursor = [], start
        while True:
            upcoming = next_runs(the_job, cursor)
            if not upcoming or upcoming[0] > end:
                break
            walked.append(upcoming[0])
            cursor = upcoming[0]
        assert walked == everything


def test_the_repeated_time_isnt_returned_between_its_two_passes():
    london = job("30 1 * * *", "Europe/London")
    between = at("2026-10-25T01:00:00+00:00")  # after 01:30 BST, before 01:30 GMT
    assert next_runs(london, between) == [at("2026-10-26T01:30:00+00:00")]


# ---- job files -------------------------------------------------------------------------------


def test_a_job_file_is_checked_like_jobs_yml():
    text = json.dumps({"name": "daily", "title": "Daily refresh", "steps": ["ml ingest", "ml  build"],
                       "retries": 1, "timeout_minutes": 30})
    parsed = parse_job_file(text)
    assert parsed == Job("daily", "Daily refresh", ("ml ingest", "ml build"), (), "UTC", False, None, None, 1, 30, 1)
    minimal = parse_job_file('{"name": "build", "steps": ["ml build"]}')
    assert (minimal.title, minimal.retries, minimal.timeout_minutes) == ("build", 0, 20)


JOB_FILE_MISTAKES = [
    ('{"name": "daily", "steps": ["ml build"], "timeoutMinutes": 20}', 1,
     "Unknown setting timeoutMinutes. Did you mean timeout_minutes?"),
    ('{"name": "daily", "steps": ["ml build"], "startStep": 2}', 1, "Unknown setting startStep."),
    ('{\n  "name": "daily",\n  "steps": [\n    "ml build",\n    "dbt run"\n  ]\n}', 5,
     'Steps run ml commands only, like "ml build". Shell commands such as "dbt run" aren\'t allowed.'),
    ('{"name": "Daily", "steps": ["ml build"]}', 1, '"Daily" isn\'t a job name.'),
    ('{"steps": ["ml build"]}', 1, 'A job file needs "name"'),
    ('{"name": "daily"}', 1, 'A job file needs "steps"'),
    ('{"name": "daily", "steps": []}', 1, "steps is a list of ml commands"),
    ('{"name": "daily", "steps": ["ml build"], "retries": 4}', 1, "retries is a number from 0 to 3."),
    ('{"name": "daily", "steps": ["ml build"], "retries": true}', 1, "retries is a number from 0 to 3."),
    ('{"name": "daily", "steps": ["ml build"], "timeout_minutes": 61}', 1, "timeout_minutes is a number from 1 to 60."),
    ('{"name": "daily", "steps": ["ml build"], "timeout_minutes": NaN}', 1, "This isn't valid JSON"),
    ('{"name": "daily", "name": "other", "steps": ["ml build"]}', 1, "This isn't valid JSON: the key name appears twice."),
    # The line of a trailing comma depends on Python's json module (3.13 and later report the comma's
    # own line), so this case takes its line from Python itself.
    ('{"name": "daily",\n "steps": ["ml build"],\n}', None, "This isn't valid JSON:"),
    ('["ml build"]', 1, "A job file holds one JSON object"),
    ('{"name": "daily", "steps": ["ml build --target prod"]}', 1, "The target comes from the environment; leave out --target."),
]


@pytest.mark.parametrize("text, line, message", JOB_FILE_MISTAKES, ids=[m[:40] for _, _, m in JOB_FILE_MISTAKES])
def test_job_file_mistakes(text, line, message):
    with pytest.raises(FileError) as caught:
        parse_job_file(text, file="W/job.json")
    if line is None:
        try:
            json.loads(text)
        except json.JSONDecodeError as error:
            line = error.lineno
    assert (caught.value.file, caught.value.line) == ("W/job.json", line)
    assert caught.value.message.startswith(message)


# ---- ml run ----------------------------------------------------------------------------------


@pytest.fixture
def unbuilt(tmp_path, monkeypatch):
    """A fresh project, unbuilt, as the current folder."""
    root = create_project(tmp_path / "p", zone="UTC")
    monkeypatch.chdir(root)
    return root


class FakeSteps:
    """Stands in for _run_step: records the steps and fails them as told."""

    def __init__(self, failures: dict[str, int] | None = None, error: BaseException | None = None):
        self.calls: list[str] = []
        self.failures = dict(failures or {})
        self.error = error

    def __call__(self, project, target, step, say):
        self.calls.append(step)
        say(f"  ✓ ran {step}")
        if self.failures.get(step, 0) > 0:
            self.failures[step] -= 1
            raise self.error or ProjectError(f"pipeline/models/x.sql, line 12\n{step} broke.\nNothing was changed.")


def write_jobs(root: Path, text: str) -> None:
    (root / "jobs.yml").write_text(text, encoding="utf-8")


def events_of(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def run_ml(*argv: str) -> int:
    return main(["run", *argv])


def test_ml_run_runs_each_step_in_order(unbuilt, monkeypatch, capsys):
    write_jobs(unbuilt, EXAMPLE)
    fake = FakeSteps()
    monkeypatch.setattr(jobs, "_run_step", fake)
    assert run_ml("daily", "--events", "events.jsonl") == 0
    assert fake.calls == ["ml ingest", "ml build"]
    out = capsys.readouterr().out
    assert out.startswith("\n  Job daily · 2 steps\n\n  ── 1/2  ml ingest\n  ✓ ran ml ingest\n  ── 2/2  ml build\n")
    assert "\n  Job daily passed in " in out
    assert out.endswith("s.\n  Next in the cloud: slow_models runs after daily.\n\n")
    events = events_of(unbuilt / "events.jsonl")
    assert [e["event"] for e in events] == ["job_started", "step_started", "step_finished", "step_started",
                                           "step_finished", "job_finished"]
    assert events[0] | {"at": "x"} == {"event": "job_started", "job": "daily", "steps": ["ml ingest", "ml build"],
                                       "from_step": 1, "at": "x"}
    assert [(e["index"], e["command"], e["attempt"]) for e in events if e["event"] == "step_started"] == [
        (1, "ml ingest", 1), (2, "ml build", 1)]
    assert all(e["ok"] and "error" not in e for e in events if e["event"] == "step_finished")
    assert events[-1] | {"seconds": 0, "at": "x"} == {"event": "job_finished", "job": "daily", "ok": True,
                                                      "failed_step": None, "seconds": 0, "at": "x"}
    for event in events:
        assert datetime.fromisoformat(event["at"]).utcoffset() == timedelta(0) and event["at"].endswith("+00:00")


def test_ml_run_stops_at_the_first_failure(unbuilt, monkeypatch, capsys):
    write_jobs(unbuilt, replace("      - ml ingest\n      - ml build\n    schedule",
                                "      - ml ingest\n      - ml build\n      - ml build --select tag:slow\n    schedule"))
    fake = FakeSteps({"ml build": 9})
    monkeypatch.setattr(jobs, "_run_step", fake)
    assert run_ml("daily", "--events", "e.jsonl") == 1
    assert fake.calls == ["ml ingest", "ml build", "ml build"]  # retries: 1
    captured = capsys.readouterr()
    assert "  ✗ Step 2/3 (ml build) failed; trying again.\n    pipeline/models/x.sql, line 12\n    ml build broke.\n" in captured.out
    assert "  ── 2/3  ml build · attempt 2 of 2\n" in captured.out
    assert captured.out.endswith("  ✗ Step 2/3 (ml build) failed after 2 attempts.\n"
                                 "    pipeline/models/x.sql, line 12\n    ml build broke.\n")
    assert captured.err == "\n  Job daily stopped. Nothing after step 1 ran.\n\n"
    events = events_of(unbuilt / "e.jsonl")
    finished = [e for e in events if e["event"] == "step_finished"]
    assert [(e["index"], e["attempt"], e["ok"]) for e in finished] == [(1, 1, True), (2, 1, False), (2, 2, False)]
    assert finished[1]["error"] == "pipeline/models/x.sql, line 12\nml build broke.\nNothing was changed."
    assert events[-1]["ok"] is False and events[-1]["failed_step"] == 2
    assert "Next in the cloud" not in captured.out


def test_a_retry_that_passes_passes_the_job(unbuilt, monkeypatch, capsys):
    write_jobs(unbuilt, EXAMPLE)
    fake = FakeSteps({"ml ingest": 1})
    monkeypatch.setattr(jobs, "_run_step", fake)
    assert run_ml("daily", "--events", "e.jsonl") == 0
    assert fake.calls == ["ml ingest", "ml ingest", "ml build"]
    events = events_of(unbuilt / "e.jsonl")
    assert [(e["event"], e.get("index"), e.get("attempt"), e.get("ok")) for e in events[1:-1]] == [
        ("step_started", 1, 1, None), ("step_finished", 1, 1, False), ("step_started", 1, 2, None),
        ("step_finished", 1, 2, True), ("step_started", 2, 1, None), ("step_finished", 2, 1, True)]
    assert events[-1]["ok"] is True


def test_the_first_step_failing_says_nothing_was_changed(unbuilt, monkeypatch, capsys):
    write_jobs(unbuilt, EXAMPLE)
    monkeypatch.setattr(jobs, "_run_step", FakeSteps({"ml build": 1}))
    assert run_ml("build") == 1
    assert capsys.readouterr().err == "\n  Job build stopped. Nothing was changed.\n\n"
    monkeypatch.setattr(jobs, "_run_step", FakeSteps({"ml build": 1}, error=ProjectError("dbt said no.")))
    assert run_ml("build") == 1
    assert capsys.readouterr().err == "\n  Job build stopped at step 1.\n\n"


def test_from_step_skips_the_steps_before_it(unbuilt, monkeypatch, capsys):
    write_jobs(unbuilt, EXAMPLE)
    fake = FakeSteps()
    monkeypatch.setattr(jobs, "_run_step", fake)
    assert run_ml("daily", "--from-step", "2", "--events", "e.jsonl") == 0
    assert fake.calls == ["ml build"]
    assert capsys.readouterr().out.startswith(
        "\n  Job daily · 2 steps\n  Starting at step 2 of 2 (ml build).\n\n  ── 2/2  ml build\n")
    events = events_of(unbuilt / "e.jsonl")
    assert events[0]["from_step"] == 2 and events[0]["steps"] == ["ml ingest", "ml build"]
    assert [e["index"] for e in events if e["event"] == "step_started"] == [2]
    monkeypatch.setattr(jobs, "_run_step", FakeSteps({"ml build": 2}))
    assert run_ml("daily", "--from-step", "2") == 1
    assert capsys.readouterr().err == "\n  Job daily stopped. Nothing was changed.\n\n"


@pytest.mark.parametrize("argv, message", [
    (["dayly"], "No job named dayly in jobs.yml. Did you mean daily?"),
    (["daily", "--from-step", "3"], "--from-step 3, but daily has 2 steps."),
    (["build", "--from-step", "2"], "--from-step 2, but build has 1 step."),
    ([], "Name a job to run, like ml run daily, or give --job-file PATH."),
    (["daily", "--job-file", "job.json"], "Give a job name or --job-file, not both."),
    (["--job-file", "missing.json"], "--job-file missing.json can't be read (No such file or directory)."),
    (["daily", "--events", "no/such/folder/e.jsonl"], "--events no/such/folder/e.jsonl can't be written"),
])
def test_ml_run_exits_2_when_the_job_cant_run(unbuilt, monkeypatch, capsys, argv, message):
    write_jobs(unbuilt, EXAMPLE)
    fake = FakeSteps()
    monkeypatch.setattr(jobs, "_run_step", fake)
    assert run_ml(*argv) == 2
    assert capsys.readouterr().err.startswith(f"\n  {message}")
    assert fake.calls == []


def test_ml_run_exits_2_for_an_invalid_jobs_yml_and_1_for_ml_jobs(unbuilt, monkeypatch, capsys):
    write_jobs(unbuilt, replace("    schedule: \"30 15", "    shedule: \"30 15"))
    monkeypatch.setattr(jobs, "_run_step", FakeSteps())
    assert run_ml("build") == 2
    assert capsys.readouterr().err.startswith("\n  jobs.yml, line 10\n  Unknown setting shedule. Did you mean schedule?\n")
    assert main(["jobs"]) == 1
    assert capsys.readouterr().err.startswith("\n  jobs.yml, line 10\n  Unknown setting shedule.")
    (unbuilt / "jobs.yml").write_bytes(b"version: 1\njobs:\n  a:\n    title: caf\xe9\n")
    assert run_ml("a") == 2
    assert "jobs.yml, line 4\n  This file isn't UTF-8 text." in capsys.readouterr().err


def test_a_job_file_runs_its_own_job_whatever_jobs_yml_says(unbuilt, monkeypatch, capsys):
    write_jobs(unbuilt, "version: 1\njobs: [this is broken]\n")
    (unbuilt / "job.json").write_text(json.dumps({"name": "daily", "title": "Daily", "steps": ["ml ingest", "ml build"],
                                                  "retries": 0, "timeout_minutes": 20}), encoding="utf-8")
    fake = FakeSteps()
    monkeypatch.setattr(jobs, "_run_step", fake)
    assert run_ml("--job-file", "job.json", "--from-step", "2", "--events", "e.jsonl") == 0
    assert fake.calls == ["ml build"]
    out = capsys.readouterr().out
    assert "Next in the cloud" not in out and "Job daily passed in" in out
    (unbuilt / "bad.json").write_text('{"name": "daily", "steps": ["dbt run"]}', encoding="utf-8")
    assert run_ml("--job-file", "bad.json") == 2
    assert capsys.readouterr().err.startswith('\n  bad.json, line 1\n  Steps run ml commands only')


def test_without_jobs_yml_ml_run_build_is_the_implicit_job(unbuilt, monkeypatch, capsys):
    (unbuilt / "jobs.yml").unlink()
    fake = FakeSteps()
    monkeypatch.setattr(jobs, "_run_step", fake)
    assert run_ml("build") == 0 and fake.calls == ["ml build"]
    assert run_ml("daily") == 2
    assert "No job named daily: there's no jobs.yml, so the one job is build (ml build)." in capsys.readouterr().err


def test_ml_run_holds_the_project_lock(unbuilt, monkeypatch, capsys):
    from metric_layer.lock import project_lock

    write_jobs(unbuilt, EXAMPLE)
    fake = FakeSteps()
    monkeypatch.setattr(jobs, "_run_step", fake)
    project = load_project(unbuilt)
    held, release = threading.Event(), threading.Event()

    def hold():
        with project_lock(project, "ml build"):
            held.set()
            release.wait(30)

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert held.wait(30)
        assert run_ml("build", "--events", "e.jsonl") == 1
    finally:
        release.set()
        thread.join()
    assert "ml build is running in this project" in capsys.readouterr().err
    assert fake.calls == [] and (unbuilt / "e.jsonl").read_text(encoding="utf-8") == ""
    seen = []

    def check_lock(project_, target, step, say):  # another command can't take the lock while the job runs
        def other():
            try:
                with project_lock(project, "ml ingest"):
                    seen.append("it got the lock")
            except ProjectError as error:
                seen.append(str(error))

        worker = threading.Thread(target=other)
        worker.start()
        worker.join()

    monkeypatch.setattr(jobs, "_run_step", check_lock)
    assert run_ml("build") == 0
    assert seen[0].startswith("ml run build is running in this project")


def test_ctrl_c_stops_the_job_and_says_so_in_the_events(unbuilt, monkeypatch, capsys):
    write_jobs(unbuilt, EXAMPLE)
    monkeypatch.setattr(jobs, "_run_step", FakeSteps({"ml build": 1}, error=KeyboardInterrupt()))
    assert run_ml("daily", "--events", "e.jsonl") == 130
    events = events_of(unbuilt / "e.jsonl")
    assert events[-2]["error"] == "Stopped with Ctrl+C." and events[-1]["failed_step"] == 2 and not events[-1]["ok"]
    assert "Stopped at step 2 of 2 (ml build)." in capsys.readouterr().out


def test_a_bug_in_a_step_is_reported_then_raised(unbuilt, monkeypatch):
    write_jobs(unbuilt, EXAMPLE)
    monkeypatch.setattr(jobs, "_run_step", FakeSteps({"ml ingest": 2}, error=KeyError("rates")))
    with pytest.raises(KeyError):
        run_ml("daily", "--events", "e.jsonl")
    events = events_of(unbuilt / "e.jsonl")
    assert events[-1] | {"seconds": 0, "at": "x"} == {"event": "job_finished", "job": "daily", "ok": False,
                                                      "failed_step": 1, "seconds": 0, "at": "x"}
    assert events[-2]["error"] == "KeyError: 'rates'"


def test_ml_ingest_steps_fail_until_ingest_is_built_and_use_its_api(unbuilt, monkeypatch, capsys):
    from dataclasses import dataclass

    from metric_layer import ingest

    write_jobs(unbuilt, EXAMPLE)
    if not hasattr(ingest, "ingest"):
        assert run_ml("backfill") == 1
        assert "ml ingest isn't built yet in this branch." in capsys.readouterr().out
    calls = []

    @dataclass(frozen=True)
    class Result:
        source: str
        ok: bool
        error: str | None = None

    def fake_ingest(project, target, sources=None, full_refresh=False, say=print):
        calls.append((sources, full_refresh, target.name))
        say("  ✓ exchange_rates   rates: 90 new rows, 2,580 in all · 1.2 s")
        return [Result("exchange_rates", ok=sources is None)]

    monkeypatch.setattr(ingest, "ingest", fake_ingest, raising=False)
    monkeypatch.setattr("metric_layer.build.build", lambda project, say, **kw: say("  ✓ 1/3  pipeline     built"))
    assert run_ml("daily") == 0
    assert run_ml("backfill") == 1
    assert calls == [(None, False, "local"), (["exchange_rates"], True, "local")]
    captured = capsys.readouterr()
    assert "  ✗ Step 1/2 (ml ingest exchange_rates --full-refresh) failed.\n    exchange_rates: failed\n" in captured.out


def test_run_job_is_the_api_and_prints_its_last_line(unbuilt, monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "_run_step", FakeSteps({"ml build": 1}))
    project = load_project(unbuilt)
    target = project.target()
    lines: list[str] = []
    the_job = parse_job_file('{"name": "build", "steps": ["ml build"]}')
    assert jobs.run_job(project, the_job, target, events=tmp_path / "e.jsonl", say=lines.append) is False
    assert lines[-1] == "  Job build stopped. Nothing was changed."
    assert jobs.run_job(project, the_job, target, say=lines.append) is True
    assert lines[-1].startswith("  Job build passed in ")
    with pytest.raises(UsageError, match="--from-step 2, but build has 1 step."):
        jobs.run_job(project, the_job, target, from_step=2, say=lines.append)


def test_ml_run_build_builds_the_project_for_real(project_copy, monkeypatch, capsys, tmp_path):
    """The real step runner: a job whose steps build the whole project, then part
    of it, from a copy of that build."""
    monkeypatch.chdir(project_copy.root)
    write_jobs(project_copy.root, 'version: 1\njobs:\n  both:\n    steps:\n      - ml build\n'
                                  '      - ml build --select fct_marketing+\n')
    before = (project_copy.root / "data" / "build.json").stat().st_mtime_ns
    assert run_ml("both", "--events", str(tmp_path / "e.jsonl")) == 0
    out = capsys.readouterr().out
    assert "  ── 1/2  ml build\n  ✓ 1/4  pipeline" in out
    assert "  ── 2/2  ml build --select fct_marketing+\n  ✓ 1/4  pipeline     " in out
    assert "models (--select fct_marketing+)" in out and "  ✓ 3/4  check" in out and "  ✓ 4/4  exports" in out
    assert (project_copy.root / "data" / "build.json").stat().st_mtime_ns > before
    events = events_of(tmp_path / "e.jsonl")
    assert [e["ok"] for e in events if e["event"] == "step_finished"] == [True, True]


# ---- ml jobs ---------------------------------------------------------------------------------

LISTING = """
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

  hourly_fx      Exchange rates, hourly on weekdays
    steps        ml ingest exchange_rates → ml build --select +fct_spend_fx
    triggers     schedule 0 * * * 1-5 (UTC)
    next runs    Fri 18 Dec 20:00 UTC · Fri 18 Dec 21:00 UTC

  slow_models    Slow models, after the daily refresh
    steps        ml build --select tag:slow
    triggers     after daily

  Schedules run here with ml schedule; pushes run in the cloud. Run a job here with ml run JOB.

"""


def test_ml_jobs_lists_steps_triggers_and_next_runs(unbuilt, monkeypatch, capsys):
    write_jobs(unbuilt, EXAMPLE)
    monkeypatch.setenv("ML_NOW", "2026-12-18T19:40")
    monkeypatch.setenv("ML_TIMEZONE", "UTC")
    assert main(["jobs"]) == 0
    assert capsys.readouterr().out == LISTING


def test_ml_jobs_next_runs_use_ml_today_and_the_jobs_zone(unbuilt, monkeypatch, capsys):
    write_jobs(unbuilt, 'version: 1\njobs:\n  ny:\n    steps: [ml build]\n    schedule: "0 9 * * *"\n'
                        "    timezone: America/New_York\n")
    monkeypatch.delenv("ML_NOW", raising=False)
    monkeypatch.setenv("ML_TIMEZONE", "Asia/Tokyo")  # noon on 18 Dec in Tokyo is 22:00 on the 17th in New York
    assert main(["jobs"]) == 0
    assert "    next runs    Fri 18 Dec 09:00 EST · Sat 19 Dec 09:00 EST\n" in capsys.readouterr().out
    monkeypatch.setenv("ML_NOW", "2026-12-31T23:30")
    monkeypatch.setenv("ML_TIMEZONE", "America/New_York")
    assert main(["jobs"]) == 0
    assert "    next runs    Fri 1 Jan 2027 09:00 EST · Sat 2 Jan 2027 09:00 EST\n" in capsys.readouterr().out


def test_ml_jobs_json_prints_the_parsed_file(unbuilt, capsys):
    write_jobs(unbuilt, EXAMPLE)
    assert main(["jobs", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["file"] == "jobs.yml" and data["implicit"] is False
    assert [j["name"] for j in data["jobs"]] == ["daily", "build", "backfill", "hourly_fx", "slow_models"]
    assert data["jobs"][0] == {"name": "daily", "title": "Daily refresh", "steps": ["ml ingest", "ml build"],
                               "schedules": ["30 15 * * 1-5"], "timezone": "Europe/London", "on_push": False,
                               "after": None, "environments": None, "retries": 1, "timeout_minutes": 20, "line": 5,
                               "on_pull_request": False}
    (unbuilt / "jobs.yml").unlink()
    assert main(["jobs", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["implicit"] is True and data["file"] is None and [j["name"] for j in data["jobs"]] == ["build"]


def test_ml_jobs_without_jobs_yml(unbuilt, capsys):
    (unbuilt / "jobs.yml").unlink()
    assert main(["jobs"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("\n  No jobs.yml, so there is one job: build, on every push.\n\n  build\n    steps        ml build\n"
                          "    triggers     push\n")
    assert "Add a jobs.yml to schedule refreshes (docs/jobs.md)." in out


def test_a_jobs_yml_over_100_kb_gets_a_note(unbuilt, monkeypatch, capsys):
    padding = "# " + "x" * 120 + "\n"
    write_jobs(unbuilt, EXAMPLE + padding * 900)
    assert main(["jobs", "--json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["implicit"] is False
    assert "jobs.yml is larger than 100 KB, so the cloud won't read it." in captured.err
    monkeypatch.setattr(jobs, "_run_step", FakeSteps())
    assert run_ml("build") == 0
    assert "so the cloud won't read it" in capsys.readouterr().err


# ---- imports ---------------------------------------------------------------------------------


def test_the_cloud_can_parse_and_schedule_without_loading_the_engine():
    """The cloud calls these in its webhook and tick paths (2.0 rule 12)."""
    code = (
        "import sys\n"
        "from datetime import datetime, timezone\n"
        "from metric_layer import jobs\n"
        f"parsed = jobs.parse_jobs({EXAMPLE!r})\n"
        "now = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)\n"
        "for job in jobs.jobs_for(parsed, 'production'):\n"
        "    jobs.next_runs(job, now, 2); jobs.due(job, now, now.replace(day=20)); jobs.downstream(parsed, job.name)\n"
        "jobs.parse_job_file('{\"name\": \"daily\", \"steps\": [\"ml ingest\", \"ml build --select tag:slow\"]}')\n"
        "for bad in ('version: 1\\njobs:\\n  a:\\n    steps: [dbt run]\\n', 'version: 1\\njobs:\\n  a: {steps: [ml buld]}\\n'):\n"
        "    try:\n"
        "        jobs.parse_jobs(bad)\n"
        "    except jobs.FileError:\n"
        "        pass\n"
        "heavy = [m for m in ('metricflow', 'duckdb', 'pandas', 'dbt', 'starlette', 'mcp') if m in sys.modules]\n"
        "assert not heavy, heavy\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr


# ---- what the adversarial review found ----------------------------------------------------------


def test_a_normalised_step_reads_back_the_same():
    """The cloud stores parse_jobs' normalised steps and replays them with --job-file
    (3.6.1, 3.7.3): every accepted step must normalise to text that parses to the
    same command."""
    words = ["ml", "ingest", "build", "--", "--full-refresh", "--select", "--exclude", "exchange_rates", "rates",
             "-x", "+fct", "tag:slow", "fct_*", "a,b", "'a b'", "--select=fct", "--x", "-1", "path:models/fx"]
    rng = random.Random(1218)
    steps = jobs._Steps()
    accepted = 0
    for _ in range(4000):
        text = " ".join(["ml", rng.choice(["ingest", "build"])] + [rng.choice(words) for _ in range(rng.randint(0, 5))])
        try:
            normal, args = steps.check(text)
        except ValueError:
            continue
        accepted += 1
        again, args_again = steps.check(normal)
        assert again == normal and vars(args_again) == vars(args), text
    assert accepted > 500


def test_titles_refuse_control_characters_and_invisible_marks():
    for title in ('"Daily\\0refresh"', '"Daily \\e[2J"', '"Daily \\u202e"', '"Daily \\ud800"'):
        error = error_of(f"version: 1\njobs:\n  daily:\n    title: {title}\n    steps: [ml build]\n")
        assert error.line == 4 and error.message.startswith("title can't hold control characters or invisible marks")
    with pytest.raises(FileError, match="title can't hold control characters"):
        parse_job_file('{"name": "daily", "title": "a\\u0000b", "steps": ["ml build"]}')
    with pytest.raises(FileError, match=r'"ml ingest \\ud800" has U\+D800'):
        parse_job_file('{"name": "daily", "steps": ["ml ingest \\ud800"]}')


def test_messages_show_hidden_characters_escaped():
    error = error_of("version: 1\njobs:\n  a:\n    steps: [ml build]\n    after: \"b\\e[2J\"\n")
    assert error.message.startswith("after names b\\u001b[2J, but there's no such job.")
    error = error_of("version: 1\njobs:\n  a:\n    steps: [ml build]\n    environments: [\"prod\\0\"]\n")
    assert error.message.startswith("prod\\u0000 isn't an environment name.")


def test_a_step_stopped_by_another_kind_of_exception_still_closes_the_events(unbuilt, monkeypatch):
    import asyncio

    write_jobs(unbuilt, EXAMPLE)
    monkeypatch.setattr(jobs, "_run_step", FakeSteps({"ml build": 1}, error=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        run_ml("build", "--events", "e.jsonl")
    events = events_of(unbuilt / "e.jsonl")
    assert [e["event"] for e in events] == ["job_started", "step_started", "step_finished", "job_finished"]
    assert events[2]["ok"] is False and events[2]["error"].startswith("CancelledError") and events[3]["failed_step"] == 1


@pytest.mark.parametrize("code, words", [(None, "The step exited early."), (3, "The step exited early (exit code 3)."),
                                         ("no data", "The step exited early: no data")])
def test_sys_exit_in_a_step_is_a_failed_step(unbuilt, monkeypatch, capsys, code, words):
    write_jobs(unbuilt, EXAMPLE)
    monkeypatch.setattr(jobs, "_run_step", FakeSteps({"ml build": 1}, error=SystemExit(code)))
    assert run_ml("build") == 1
    assert f"  ✗ Step 1/1 (ml build) failed.\n    {words}\n" in capsys.readouterr().out


MORE_MISTAKES = [
    # an alias in a list that isn't a schedule keeps YAML's own message
    ("version: 1\njobs:\n  a:\n    steps:\n      - *build_step\n", 5, "YAML anchors and aliases (& and *) aren't allowed."),
    ("version: 1\njobs:\n  a:\n    environments:\n    - *prod\n    steps: [ml build]\n", 5, "YAML anchors and aliases"),
    # a list of schedules written on one line
    ("version: 1\njobs:\n  a:\n    steps: [ml build]\n    schedule: ['0 6 * * *', */30 * * * *]\n", 5,
     "A schedule that starts with * needs quotes"),
    # a list item under schedule: at the same indentation
    ("version: 1\njobs:\n  a:\n    steps: [ml build]\n    schedule:\n    - */30 * * * *\n", 6,
     "A schedule that starts with * needs quotes"),
    # YAML splits a flow list at each comma
    ("version: 1\njobs:\n  a:\n    steps: [ml ingest, ml build --select fct_a,fct_b]\n", 4,
     'Steps run ml commands only, like "ml build". Shell commands such as "fct_b" aren\'t allowed. YAML splits [ ] lists'),
    ("version: 1\njobs:\n  2026-01-01:\n    steps: [ml build]\n", 3, "2026-01-01 isn't a job name: YAML reads it as a date."),
    ("version: 1\njobs:\n  a:\n    steps: [ml build]\n    schedule: \"0 6 * * *\"\n    timezone:\n", 6,
     "timezone is a time zone name, like timezone: Europe/London."),
    ("version: 1\njobs:\n  a:\n    steps: [ml build]\n    schedule: \"0 6 * * *\"\n    timezone: europe/london\n", 6,
     "Unknown time zone europe/london. Did you mean Europe/London?"),
    ("version: 1\njobs:\n  a:\n    steps: [ml build]\n    schedule: \"0 6 * * *\"\n    timezone: utc\n", 6,
     "Unknown time zone utc."),
]


@pytest.mark.parametrize("text, line, message", MORE_MISTAKES, ids=[m[:40] for _, _, m in MORE_MISTAKES])
def test_more_mistakes_say_the_right_thing(text, line, message):
    error = error_of(text)
    assert (error.line, error.message[: len(message)]) == (line, message)


def test_zone_names_must_be_spelled_exactly():
    assert jobs.is_zone_name("Europe/London") and jobs.is_zone_name("UTC")
    assert not jobs.is_zone_name("europe/london") and not jobs.is_zone_name("utc") and not jobs.is_zone_name("../x")
    with pytest.raises(ValueError, match="Unknown time zone europe/london."):
        next_runs(job("0 6 * * *", "europe/london"), at("2026-12-18T00:00:00+00:00"))


def test_open_weekday_ranges_stop_at_saturday():
    def weekdays(text: str) -> list[str]:
        runs = next_runs(job(text), at("2026-12-20T00:00:00+00:00"), 4)  # from Sunday
        return [run.strftime("%a") for run in runs]

    assert weekdays("0 9 * * 1/2") == ["Mon", "Wed", "Fri", "Mon"]
    assert weekdays("0 9 * * */2") == ["Sun", "Tue", "Thu", "Sat"]
    assert weekdays("0 9 * * 6/1") == ["Sat", "Sat", "Sat", "Sat"]
    assert weekdays("0 9 * * 5-7") == ["Sun", "Fri", "Sat", "Sun"]  # an explicit 7 is still Sunday


def test_the_same_schedule_written_twice_is_followed_once():
    same = job(("*/15 * * * *", "0-59/15 * * * *", "*/15 0-23 * * *", "0,15,30,45 * * * *"))
    runs = due(same, at("2026-12-18T00:00:00+00:00"), at("2026-12-18T01:00:00+00:00"))
    assert runs == [at(f"2026-12-18T00:{m:02d}:00+00:00") for m in (15, 30, 45)] + [at("2026-12-18T01:00:00+00:00")]
    assert jobs._cron("*/15 * * * *").key == jobs._cron("0-59/15 * * * *").key


def seconds(function) -> float:
    started = time.perf_counter()
    function()
    return time.perf_counter() - started


def test_hostile_files_parse_and_schedule_quickly():
    """The cloud parses untrusted jobs.yml text (up to 100 KB) on every push and calls
    next_runs and due on every tick. These were 6 to 9 s each before the review."""
    chain = "version: 1\njobs:\n  a0: {steps: [ml build]}\n" + "".join(
        f"  a{k}: {{steps: [ml build], after: a{k - 1}}}\n" for k in range(1, 2432))
    assert len(chain) > 100_000 and seconds(lambda: parse_jobs(chain)) < 5
    variants = [f"{a} {b} {c}" for a in ["*", "1-31", "*/1", "1-31/1"] + [f"1-{k},{k + 1}-31" for k in range(1, 30)]
                for b in ["*", "1-12", "jan-dec"] for c in ["*", "0-6", "1-7", "*/1"]]
    lines, k = ["version: 1", "jobs:"], 0
    while (k + 1) * 20 <= len(variants):
        block = [f"  j{k}:", "    steps: [ml build]", "    schedule:"] + [
            f'      - "0,40 0,23 {d}"' for d in variants[k * 20:(k + 1) * 20]]
        if len("\n".join(lines + block)) > 100 * 1024:
            break
        lines, k = lines + block, k + 1
    text = "\n".join(lines) + "\n"
    jobs._cron.cache_clear()
    parsed = {}
    assert seconds(lambda: parsed.update(parse_jobs(text).jobs)) < 5
    now = at("2026-12-22T00:00:05+00:00")
    assert seconds(lambda: [(due(j, now - timedelta(minutes=2), now), next_runs(j, now)) for j in parsed.values()]) < 5
    long_step = "version: 1\njobs:\n  a:\n    steps: [\"ml ingest " + "--f " * 25000 + "\"]\n"
    assert seconds(lambda: pytest.raises(FileError, parse_jobs, long_step)) < 2


# ---- Part 11 and Part 12: the new steps (11.3.1, 12.5.3) ------------------------------------------

PART_11_STEPS = [
    ("ml build --test", "ml build --test"),
    ("ml build --test --select fct_marketing+", "ml build --select fct_marketing+ --test"),
    ("ml build --select state:modified+", "ml build --select state:modified+"),
    ("ml ingest exchange_rates --start 2025-01-01", "ml ingest exchange_rates --start 2025-01-01"),
    ("ml ingest exchange_rates --end 2025-06-30 --start 2025-01-01", "ml ingest exchange_rates --start 2025-01-01 --end 2025-06-30"),
    ("ml ingest --lookback 7d", "ml ingest --lookback 7d"),
    ("ml ingest exchange_rates --lookback 12h --full-refresh", "ml ingest exchange_rates --full-refresh --lookback 12h"),
    ("ml test", "ml test"),
    ("ml test --select tag:critical --exclude x", "ml test --select tag:critical --exclude x"),
    ("ml freshness", "ml freshness"),
    ("ml freshness exchange_rates stripe", "ml freshness exchange_rates stripe"),
    ("ml snapshot", "ml snapshot"),
    ("ml snapshot --select brands_snapshot", "ml snapshot --select brands_snapshot"),
    ("ml export", "ml export"),
    ("ml export kpis_weekly _other", "ml export kpis_weekly _other"),
    ("ml dbt compile", "ml dbt compile"),
    ("ml dbt compile --select=a --exclude b c", "ml dbt compile --select a --exclude b c"),
    ("ml dbt ls --select tag:slow", "ml dbt ls --select tag:slow"),
    ("ml dbt list", "ml dbt ls"),
    ("ml dbt docs generate", "ml dbt docs generate"),
    ("ml dbt parse", "ml dbt parse"),
    ("ml dbt debug", "ml dbt debug"),
    ("ml dbt run-operation grant_reporting", "ml dbt run-operation grant_reporting"),
    ("ml dbt run-operation my_package.grant --args '{\"role\": \"BI\"}'",
     "ml dbt run-operation my_package.grant --args '{\"role\": \"BI\"}'"),
    ("ml dbt run-operation grant --args={}", "ml dbt run-operation grant --args '{}'"),
    ("ml dbt-cloud sync", "ml dbt-cloud sync"),
    ("ml dbt-cloud sync --timeout 900", "ml dbt-cloud sync"),
    ("ml dbt-cloud sync --no-lineage --timeout 120", "ml dbt-cloud sync --timeout 120 --no-lineage"),
]


@pytest.mark.parametrize("step, normal", PART_11_STEPS)
def test_the_new_steps_are_normalised(step, normal):
    assert jobs.parse_step(step) == normal
    assert jobs.parse_step(normal) == normal


PART_11_REFUSED = [
    # 11.3.1's refusals, each with its fix
    ("ml ingest exchange_rates --dev", "--dev is for trying a source on your computer."),
    ("ml ingest exchange_rates --keep", "--keep goes with --dev, which is for trying a source on your computer."),
    ("ml sync", "The cloud reads ml.lock; run ml sync on your computer and commit ml.lock."),
    ("ml sync part --check", "The cloud reads ml.lock; run ml sync on your computer and commit ml.lock."),
    ("ml bundle W/current --restore", "The runner restores builds itself."),
    ("ml bundle --restore W/current", "The runner restores builds itself."),
    ("ml test --target prod", "The target comes from the environment; leave out --target."),
    ("ml dbt compile --target prod", "The target comes from the environment; leave out --target."),
    ("ml dbt-cloud sync --target dbt_cloud", "The target comes from the environment; leave out --target."),
    # D29.5's refused dbt commands
    ("ml dbt run", "Use ml build: it builds into a copy and swaps it in, so a failure changes nothing."),
    ("ml dbt build --select x", "Use ml build: it builds into a copy and swaps it in, so a failure changes nothing."),
    ("ml dbt seed", "Use ml build: it builds into a copy and swaps it in, so a failure changes nothing."),
    ("ml dbt snapshot", "Use ml snapshot."),
    ("ml dbt test", "Use ml test."),
    ("ml dbt source freshness", "Use ml freshness."),
    ("ml dbt deps", "ml build runs dbt deps itself when packages change."),
    ("ml dbt retry", "Use ml run --from-step, or Rerun from step in the cloud."),
    ("ml dbt show --inline 'select 1'", "Use ml query, or the Metrics page's SQL view."),
    ("ml dbt clone", "ml dbt clone isn't available through ml."),
    ("ml dbt init", "ml dbt init isn't available through ml."),
    ("ml dbt clean", "ml dbt clean isn't available through ml."),
    ("ml dbt docs serve", "ml dbt docs runs only as ml dbt docs generate in a step."),
    ("ml dbt compil", '"compil" isn\'t a dbt command ml runs. It runs compile, ls, docs generate, parse, debug or run-operation. Did you mean ml dbt compile?'),
    ("ml dbt", "ml dbt needs a dbt command: compile, ls, docs generate, parse, debug or run-operation."),
    ("ml dbt ls --output json", 'Unknown flag --output in "ml dbt ls --output json". ml dbt ls in a step takes --select and --exclude.'),
    ("ml dbt parse --select x", 'Unknown flag --select in "ml dbt parse --select x". ml dbt parse in a step takes no flags.'),
    ("ml dbt compile --sel x", "Write flags in full in steps: --select, not --sel."),
    ("ml dbt compile model_a", 'ml dbt compile takes no names here; "model_a" isn\'t a flag\'s value. Use --select to choose models.'),
    ("ml dbt compile --select 'a;b'", '"a;b" isn\'t a dbt selector.'),
    ("ml dbt run-operation", "ml dbt run-operation takes one macro"),
    ("ml dbt run-operation a b", "ml dbt run-operation takes one macro"),
    ("ml dbt run-operation 'bad name'", '"bad name" isn\'t a dbt macro name.'),
    ("ml dbt run-operation m --args '[1]'", "--args takes a JSON object of at most 4 KB"),
    ("ml dbt run-operation m --args 'not json'", "--args takes a JSON object of at most 4 KB"),
    # 4 KB is bytes: 1,400 euro signs fit in a 4,000-character step and are 4,200 bytes
    ("ml dbt run-operation m --args '{\"a\": \"" + "\u20ac" * 1400 + "\"}'", "--args takes a JSON object of at most 4 KB"),
    ("ml dbt run-operation m --args", "--args needs a value"),
    ("ml dbt-cloud", "ml dbt-cloud runs only as ml dbt-cloud sync in a step."),
    ("ml dbt-cloud other", "ml dbt-cloud runs only as ml dbt-cloud sync in a step."),
    ("ml dbt-cloud sync --timeout 0", "--timeout is a number of seconds from 1 to 3,600"),
    ("ml dbt-cloud sync --timeout 3601", "--timeout is a number of seconds from 1 to 3,600"),
    ("ml dbt-cloud sync --timeout ten", "--timeout is a number of seconds from 1 to 3,600, like --timeout 900."),
    ("ml dbt-cloud sync --no-lin", "Write flags in full in steps: --no-lineage, not --no-lin."),
    # D22's backfills and lookback
    ("ml ingest --start 2025-01-01", "--start backfills one source at a time. Name one, like ml ingest exchange_rates --start 2025-01-01."),
    ("ml ingest a b --start 2025-01-01", "--start backfills one source at a time."),
    ("ml ingest a --end 2025-06-30", "--end goes with --start"),
    ("ml ingest a --start 2025-1-1", '--start takes a date like 2025-01-01, not "2025-1-1".'),
    ("ml ingest a --start 2025-02-30", '--start takes a date like 2025-01-01, not "2025-02-30".'),
    ("ml ingest a --start 2025-07-01 --end 2025-06-30", "--start 2025-07-01 is after --end 2025-06-30."),
    ("ml ingest a --start 2015-01-01 --end 2025-01-31", "A backfill covers at most 3,660 days; 2015-01-01 to 2025-01-31 is 3,684."),
    ("ml ingest a --lookback 0d", "--lookback is a duration like 7d or 12h, from 1 hour to 90 days"),
    ("ml ingest a --lookback 2161h", "--lookback is a duration like 7d or 12h"),
    ("ml ingest a --lookback 1w", "--lookback is a duration like 7d or 12h"),
    # names
    ("ml export Weekly", '"Weekly" isn\'t an export name. Export names use lowercase letters, digits and _.'),
    ("ml export " + "a" * 64, '"' + "a" * 64 + '" isn\'t an export name.'),
    ("ml freshness 'a b'", '"a b" isn\'t a source name.'),
    ("ml test model_a", "ml test takes no names. To choose what runs, use --select model_a."),
    ("ml preview", "ml preview can't be a step."),
]


@pytest.mark.parametrize("step, message", PART_11_REFUSED)
def test_the_new_steps_refuse_with_their_fix(step, message):
    with pytest.raises(ValueError) as caught:
        jobs.parse_step(step)
    assert str(caught.value).startswith(message)


def test_refused_new_steps_name_their_line_in_jobs_yml():
    for step, message in (("ml sync", "The cloud reads ml.lock"), ("ml ingest --dev", "--dev is for trying"),
                          ("ml bundle W/current --restore", "The runner restores builds itself.")):
        error = error_of(f"version: 1\njobs:\n  a:\n    steps:\n      - ml build\n      - {step}\n")
        assert (error.line, error.message[: len(message)]) == (6, message)


def test_every_new_step_reads_back_the_same():
    words = ["ml", "build", "test", "snapshot", "dbt", "compile", "ls", "docs", "generate", "run-operation", "macro",
             "--args", "'{\"a\": 1}'", "--select", "--exclude", "--test", "tag:x", "a,b", "--", "dbt-cloud", "sync",
             "--timeout", "60", "--no-lineage", "ingest", "rates", "--start", "2025-01-01", "--end", "2025-02-01",
             "--lookback", "3d", "freshness", "export", "kpis", "-x", "--x"]
    rng = random.Random(11)
    steps = jobs._Steps()
    accepted = 0
    for _ in range(5000):
        text = " ".join(["ml"] + [rng.choice(words) for _ in range(rng.randint(1, 6))])
        try:
            normal, _ = steps.check(text)
        except ValueError:
            continue
        accepted += 1
        assert steps.check(normal)[0] == normal, text
    assert accepted > 200


def test_step_command_names_what_a_step_runs():
    assert [jobs.step_command(s) for s in ("ml build", "ml build --select a", "ml ingest x", "ml dbt list",
                                           "ml dbt docs generate", "ml dbt-cloud sync", "ml export")] == [
        "build", "build --select", "ingest", "dbt ls", "dbt docs generate", "dbt-cloud sync", "export"]


# ---- effects (D29.7) -------------------------------------------------------------------------


def test_effects_follow_d29_7_on_duckdb_and_snowflake():
    needs = {  # step: (needs the current build on DuckDB, on Snowflake)
        "ml build": (False, False), "ml build --test": (False, False), "ml ingest": (False, False),
        "ml freshness": (False, False), "ml dbt ls": (False, False), "ml dbt parse": (False, False),
        "ml dbt debug": (False, False), "ml dbt run-operation m": (False, False),
        "ml build --select a": (True, False), "ml build --exclude a": (True, False), "ml test": (True, False),
        "ml snapshot": (True, False), "ml dbt compile": (True, False), "ml dbt docs generate": (True, False),
        "ml export": (True, True), "ml dbt-cloud sync": (False, False),
    }
    for step, (duckdb, snowflake) in needs.items():
        assert jobs.effects([step], "duckdb").needs_build is duckdb, step
        assert jobs.effects([step], "snowflake").needs_build is snowflake, step


def test_effects_lists_build_and_raw_steps():
    steps = ["ml ingest", "ml snapshot", "ml build --test", "ml test", "ml export", "ml freshness", "ml dbt-cloud sync"]
    duckdb = jobs.effects(steps, "duckdb")
    assert duckdb == jobs.JobEffects(build_steps=(3, 5, 7), raw_steps=(1, 2), needs_build=True)  # the snapshot, before the build
    assert jobs.effects(steps, "snowflake") == jobs.JobEffects(build_steps=(3, 5, 7), raw_steps=(1,), needs_build=False)
    # A full build earlier in the job removes the need; from_step counts only the steps that run.
    assert not jobs.effects(["ml ingest", "ml build", "ml test", "ml export"], "duckdb").needs_build
    assert jobs.effects(["ml build", "ml test"], "duckdb", from_step=2) == jobs.JobEffects((), (), True)
    assert jobs.effects(["ml build --select a", "ml build"], "duckdb").needs_build
    assert jobs.effects(["ml dbt-cloud sync"], "dbt_cloud") == jobs.JobEffects((1,), (), False)
    # The contract's own hourly_fx job needs a build on DuckDB (D29.8's last bullet).
    hourly = parse_jobs(EXAMPLE).jobs["hourly_fx"]
    assert jobs.effects(hourly.steps, "duckdb") == jobs.JobEffects((2,), (1,), True)


def test_effects_refuse_what_isnt_a_job():
    with pytest.raises(ValueError, match="warehouse_type is duckdb, snowflake or dbt_cloud"):
        jobs.effects(["ml build"], "bigquery")
    with pytest.raises(ValueError, match="from_step 3 is outside the job's 2 steps"):
        jobs.effects(["ml build", "ml test"], "duckdb", from_step=3)
    with pytest.raises(ValueError, match="Steps run ml commands only"):
        jobs.effects(["dbt run"], "duckdb")


# ---- pull requests (D27.2) -------------------------------------------------------------------

PR_JOBS = """\
version: 1
jobs:
  build:
    steps: [ml build]
    on_push: true
  ci:
    title: Pull-request check
    steps: [ml build --select state:modified+]
    on_pull_request: true
  ci_tests:
    steps: [ml test]
    after: ci
    on_pull_request: true
  prod_only:
    steps: [ml build]
    on_pull_request: true
    environments: [production]
  notify:
    steps: [ml export]
    after: ci
"""


def test_pull_request_jobs_follow_the_base_environment():
    parsed = parse_jobs(PR_JOBS)
    assert parsed.jobs["ci"].on_pull_request and not parsed.jobs["build"].on_pull_request
    assert [j.name for j in jobs.jobs_for_pull_request(parsed, "production")] == ["ci", "ci_tests", "prod_only"]
    assert [j.name for j in jobs.jobs_for_pull_request(parsed, "staging")] == ["ci", "ci_tests"]
    # an after chain runs there only between pull-request jobs
    assert [j.name for j in jobs.downstream(parsed, "ci")] == ["ci_tests", "notify"]
    assert [j.name for j in jobs.downstream(parsed, "ci", pull_request=True)] == ["ci_tests"]
    # jobs_for is unchanged: pull-request jobs run on their other triggers too
    assert [j.name for j in jobs_for(parsed, "staging")] == ["build", "ci", "ci_tests", "notify"]


def test_without_a_pull_request_job_the_cloud_runs_the_implicit_one():
    implicit = jobs.implicit_pull_request_job()
    assert implicit == Job("pull_request", "pull_request", ("ml build",), (), "UTC", False, None, None, 0, 20, 0,
                           on_pull_request=True)
    assert jobs.jobs_for_pull_request(parse_jobs(EXAMPLE), "production") == [implicit]
    assert jobs.jobs_for_pull_request(parse_jobs(None), "production") == [implicit]
    only_prod = parse_jobs("version: 1\njobs:\n  ci:\n    steps: [ml build]\n    on_pull_request: true\n"
                           "    environments: [production]\n")
    assert jobs.jobs_for_pull_request(only_prod, "staging") == []  # pull-request jobs exist; none for staging


def test_ml_jobs_lists_the_pull_request_trigger(unbuilt, capsys):
    write_jobs(unbuilt, PR_JOBS)
    assert main(["jobs"]) == 0
    out = capsys.readouterr().out
    assert "  ci             Pull-request check\n    steps        ml build --select state:modified+\n" \
           "    triggers     pull request\n" in out
    assert "    triggers     after ci\n" in out and "    triggers     pull request · after ci\n" in out
    assert main(["jobs", "--json"]) == 0
    assert [j["on_pull_request"] for j in json.loads(capsys.readouterr().out)["jobs"]] == [False, True, True, True, False]


# ---- next_fire and due_fires (D31) -----------------------------------------------------------


@pytest.mark.parametrize("zone, back, forward", [("Europe/London", "2026-10-25", "2026-03-29"),
                                                 ("America/New_York", "2026-11-01", "2026-03-08")])
@pytest.mark.parametrize("schedules", [("30 1 * * *",), ("30 2 * * *",), ("*/15 * * * *",), ("0 * * * *", "30 1 * * *"),
                                       ("0,30 1-3 * * *",)])
def test_next_fire_and_due_fires_agree_with_next_runs_and_due(zone, back, forward, schedules):
    the_job = job(schedules, zone)
    for night in (back, forward):
        start = datetime.fromisoformat(night).replace(tzinfo=ZoneInfo(zone)) - timedelta(hours=3)
        end = start + timedelta(hours=10)
        assert jobs.due_fires(list(schedules), zone, start, end) == due(the_job, start, end)
        moment = start
        while moment < end:
            assert jobs.next_fire(schedules, zone, moment, 3) == next_runs(the_job, moment, 3)
            moment += timedelta(minutes=11)


def test_next_fire_checks_its_input():
    now = at("2026-12-18T12:00:00+00:00")
    assert jobs.next_fire([], "UTC", now) == [] and jobs.due_fires([], "UTC", now, now + timedelta(days=1)) == []
    assert jobs.next_fire(["0 9 * * *"], "Europe/London", now, 2) == [at("2026-12-19T09:00:00+00:00"),
                                                                       at("2026-12-20T09:00:00+00:00")]
    with pytest.raises(ValueError, match="schedules is a list of cron texts"):
        jobs.next_fire("0 9 * * *", "UTC", now)
    with pytest.raises(ValueError, match="isn't a valid schedule"):
        jobs.next_fire(["0 25 * * *"], "UTC", now)
    with pytest.raises(ValueError, match="Unknown time zone Europe/Londn."):
        jobs.next_fire(["0 9 * * *"], "Europe/Londn", now)
    with pytest.raises(ValueError, match="time zone"):
        jobs.due_fires(["0 9 * * *"], "UTC", datetime(2026, 12, 18), now)


# ---- running the new steps -------------------------------------------------------------------


def test_new_steps_run_their_command_in_this_process(unbuilt, monkeypatch, capsys):
    from metric_layer import dbtsteps, exports
    from metric_layer.dbtcloud import sync

    calls = []

    def recorder(name):
        def run(args):
            calls.append((name, args.target, {k: v for k, v in vars(args).items() if k not in ("run", "command")}))
            print(f"  ✓ {name} ran")
        return run

    monkeypatch.setattr(dbtsteps, "run_test", recorder("test"))
    monkeypatch.setattr(dbtsteps, "run_dbt_command", recorder("dbt"))
    monkeypatch.setattr(exports, "run", recorder("export"))
    monkeypatch.setattr(sync, "run", recorder("dbt-cloud sync"))
    write_jobs(unbuilt, 'version: 1\njobs:\n  all:\n    steps:\n      - ml test --select tag:critical\n'
                        '      - "ml dbt run-operation grant --args \'{\\"role\\": \\"BI\\"}\'"\n      - ml export kpis\n'
                        '      - ml dbt-cloud sync --no-lineage\n')
    assert run_ml("all") == 0
    names = [(name, target) for name, target, _ in calls]
    assert names == [("test", "local"), ("dbt", "local"), ("export", "local"), ("dbt-cloud sync", "local")]
    assert calls[0][2]["select"] == ["tag:critical"]
    assert calls[1][2]["dbt_command"] == "run-operation" and calls[1][2]["dbt_args"] == ["grant", "--args", '{"role": "BI"}']
    assert calls[3][2]["no_lineage"] is True and calls[3][2]["timeout"] == 900
    assert "  ✓ dbt-cloud sync ran\n" in capsys.readouterr().out


def test_a_stub_step_fails_with_its_sentence(unbuilt, monkeypatch, capsys):
    from metric_layer import dbtsteps

    if getattr(dbtsteps, "STUB", None) != "F0-seams-11":
        pytest.skip("dbtsteps is built")
    write_jobs(unbuilt, "version: 1\njobs:\n  t:\n    steps: [ml test]\n")
    assert run_ml("t") == 1
    assert "  ✗ Step 1/1 (ml test) failed.\n    ml test isn't built yet in this branch." in capsys.readouterr().out


def test_build_test_and_ingest_backfills_reach_their_functions(unbuilt, monkeypatch, capsys):
    from dataclasses import dataclass
    from datetime import date

    from metric_layer import ingest

    built, loaded = [], []
    monkeypatch.setattr("metric_layer.build.build", lambda project, say, **kw: built.append(kw))

    @dataclass(frozen=True)
    class Result:
        source: str
        ok: bool = True
        warnings: tuple = ()

    write_jobs(unbuilt, "version: 1\njobs:\n  b:\n    steps:\n      - ml build --test\n"
                        "      - ml ingest exchange_rates --start 2025-01-01 --end 2025-01-31\n")
    if "start" not in __import__("inspect").signature(ingest.ingest).parameters:
        assert run_ml("b") == 1
        assert "ml ingest --start isn't built yet in this branch." in capsys.readouterr().out
        assert built[-1]["test"] is True

    def backfill(project, target, sources=None, full_refresh=False, say=print, start=None, end=None, lookback=None):
        loaded.append((sources, start, end, lookback))
        return [Result("exchange_rates", warnings=("rates: 0 new rows (min_new_rows 1)",))]

    monkeypatch.setattr(ingest, "ingest", backfill)
    assert run_ml("b", "--events", "e.jsonl") == 0
    assert built[-1]["test"] is True
    assert loaded == [(["exchange_rates"], date(2025, 1, 1), date(2025, 1, 31), None)]
    finished = [e for e in events_of(unbuilt / "e.jsonl") if e["event"] == "step_finished"]
    assert [e["warnings"] for e in finished] == [[], ["rates: 0 new rows (min_new_rows 1)"]]


def test_steps_report_progress_and_warnings_in_the_events(unbuilt, monkeypatch):
    def step(project, target, text, say):
        jobs.progress("metrics: page 2 of 3", done=400, total=642)
        jobs.progress("lineage")
        jobs.warn("stripe.charges loaded 30 hours ago")

    monkeypatch.setattr(jobs, "_run_step", step)
    write_jobs(unbuilt, "version: 1\njobs:\n  sync:\n    steps: [ml freshness, ml dbt-cloud sync]\n")
    assert run_ml("sync", "--events", "e.jsonl", "--from-step", "2") == 0
    events = events_of(unbuilt / "e.jsonl")
    progress = [e for e in events if e["event"] == "step_progress"]
    assert [{k: v for k, v in e.items() if k != "at"} for e in progress] == [
        {"event": "step_progress", "step": 2, "message": "metrics: page 2 of 3", "done": 400, "total": 642},
        {"event": "step_progress", "step": 2, "message": "lineage"}]
    assert [e["warnings"] for e in events if e["event"] == "step_finished"] == [["stripe.charges loaded 30 hours ago"]]
    jobs.progress("outside a job")  # a step's code run by its own command: nothing happens
    jobs.warn("outside a job")


def test_ml_run_refuses_build_and_ingest_steps_on_a_dbt_cloud_target(unbuilt, monkeypatch, capsys):
    fake = FakeSteps()
    monkeypatch.setattr(jobs, "_run_step", fake)
    write_jobs(unbuilt, "version: 1\njobs:\n  b:\n    steps: [ml build]\n  s:\n    steps: [ml dbt-cloud sync]\n")
    assert run_ml("b", "--target", "dbt_cloud", "--events", "e.jsonl") == 1
    assert capsys.readouterr().err == ("\n  dbt_cloud reads metrics from dbt Cloud, which builds your project. "
                                       "Run ml dbt-cloud sync to fetch its metrics.\n\n")
    assert fake.calls == [] and (unbuilt / "e.jsonl").read_text(encoding="utf-8") == ""
    assert run_ml("s", "--target", "dbt_cloud") == 0 and fake.calls == ["ml dbt-cloud sync"]


def test_the_new_api_loads_no_engine():
    code = (
        "import sys\n"
        "from datetime import datetime, timezone\n"
        "from metric_layer import jobs\n"
        "now = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)\n"
        "jobs.effects(['ml ingest', 'ml build --select a', 'ml test', 'ml dbt compile', 'ml export'], 'duckdb')\n"
        "jobs.next_fire(['30 1 * * *'], 'Europe/London', now, 3); jobs.due_fires(['*/15 * * * *'], 'UTC', now, now.replace(day=19))\n"
        "parsed = jobs.parse_jobs('version: 1\\njobs:\\n  ci:\\n    steps: [ml build]\\n    on_pull_request: true\\n')\n"
        "jobs.jobs_for_pull_request(parsed, 'production'); jobs.step_command('ml dbt-cloud sync')\n"
        "heavy = [m for m in ('metricflow', 'duckdb', 'pandas', 'dbt', 'starlette', 'mcp', 'dlt') if m in sys.modules]\n"
        "assert not heavy, heavy\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr


def test_ml_run_says_where_a_snowflake_target_reads(project_copy, monkeypatch, capsys):
    """2.1: ml run prints the target's origin line (targets.describe with reader=True)
    under its heading. The steps are stand-ins and the values dummies: nothing connects."""
    from metric_layer import targets
    from metric_layer.cli import main

    for name, value in {"SNOWFLAKE_ACCOUNT": "a", "SNOWFLAKE_USER": "u", "SNOWFLAKE_ROLE": "r",
                        "SNOWFLAKE_WAREHOUSE": "w", "SNOWFLAKE_DATABASE": "d", "SNOWFLAKE_SCHEMA": "s",
                        "SNOWFLAKE_AUTHENTICATOR": "pat", "SNOWFLAKE_TOKEN": "t"}.items():
        monkeypatch.setenv(name, value)
    ran = []
    monkeypatch.setattr(jobs, "_run_step", lambda project, target, step, say: ran.append((target.name, step)))
    monkeypatch.chdir(project_copy.root)
    assert main(["run", "build", "--target", "snowflake"]) == 0
    line = targets.describe(project_copy.target("snowflake"), reader=True)
    assert line.startswith("Target snowflake · D.S as u (")
    out = capsys.readouterr().out
    assert " step (snowflake" in out and f"\n  {line}\n" in out and ran == [("snowflake", "ml build")]
    assert main(["run", "build"]) == 0  # a local target has no such line
    assert "Target " not in capsys.readouterr().out


# ---- what the review of P5-jobs-11 found ------------------------------------------------------------


def test_what_is_inside_quotes_stays_as_written():
    nbsp = "ml dbt run-operation set_label --args '{\"label\": \"Caf\u00e9\u00a0Ol\u00e9\"}'"
    assert jobs.parse_step(nbsp) == nbsp  # dbt gets the non-breaking space the step holds
    assert jobs.parse_step("ml\u00a0build\u3000--select a") == "ml build --select a"  # outside quotes, a space
    with pytest.raises(ValueError, match="--args takes a JSON object"):  # a raw tab isn't JSON
        jobs.parse_step("ml dbt run-operation m --args '{\"a\": \"x\ty\"}'")


def test_args_up_to_4_kb_fit_in_a_step():
    body = "x" * (4096 - len('{"a": ""}'))
    step = f"ml dbt run-operation grant --args '{{\"a\": \"{body}\"}}'"
    assert jobs.parse_step(step) == step
    with pytest.raises(ValueError, match="--args takes a JSON object of at most 4 KB"):
        jobs.parse_step(step.replace(body, body + "x"))
    for constant in ("NaN", "Infinity", "-Infinity"):
        with pytest.raises(ValueError, match="--args takes a JSON object"):
            jobs.parse_step(f"ml dbt run-operation m --args '{{\"a\": {constant}}}'")


def test_progress_and_warnings_from_a_steps_own_threads(unbuilt, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    def step(project, target, text, say):
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda n: (jobs.progress(f"node {n}", done=n, total=2), jobs.warn(f"node {n} warned")), [1, 2]))
        jobs.progress("odd counts", done=float("nan"), total="many")  # left out, never a failure
        jobs.progress("negative", done=-1)

    monkeypatch.setattr(jobs, "_run_step", step)
    write_jobs(unbuilt, "version: 1\njobs:\n  t:\n    steps: [ml test]\n")
    assert run_ml("t", "--events", "e.jsonl") == 0
    events = events_of(unbuilt / "e.jsonl")
    progress = sorted((e["message"], e.get("done"), e.get("total")) for e in events if e["event"] == "step_progress")
    assert progress == [("negative", None, None), ("node 1", 1, 2), ("node 2", 2, 2), ("odd counts", None, None)]
    finished = [e for e in events if e["event"] == "step_finished"]
    assert sorted(finished[0]["warnings"]) == ["node 1 warned", "node 2 warned"] and finished[0]["ok"]
    assert jobs._running_anywhere == []


def test_an_after_chain_in_a_pull_request_needs_both_jobs():
    parsed = parse_jobs("version: 1\njobs:\n  daily:\n    steps: [ml build]\n"
                        "  ci:\n    steps: [ml test]\n    after: daily\n    on_pull_request: true\n"
                        "  pr:\n    steps: [ml build]\n    on_pull_request: true\n"
                        "  stg:\n    steps: [ml test]\n    after: pr\n    on_pull_request: true\n    environments: [staging]\n"
                        "  prod:\n    steps: [ml test]\n    after: pr\n    on_pull_request: true\n")
    assert jobs.downstream(parsed, "daily", pull_request=True) == []  # daily doesn't run on pull requests
    assert [j.name for j in jobs.downstream(parsed, "daily")] == ["ci"]
    assert [j.name for j in jobs.downstream(parsed, "pr", pull_request=True)] == ["stg", "prod"]
    assert [j.name for j in jobs.downstream(parsed, "pr", pull_request=True, environment="production")] == ["prod"]
    assert jobs.downstream(parsed, "nope", pull_request=True) == []


def test_reports_need_a_real_zone():
    now = at("2026-12-18T12:00:00+00:00")
    for zone in ("", None):
        with pytest.raises(ValueError, match="Unknown time zone"):
            jobs.next_fire(["0 9 * * *"], zone, now)
        with pytest.raises(ValueError, match="Unknown time zone"):
            jobs.due_fires(["0 9 * * *"], zone, now, now + timedelta(days=2))


def test_a_job_called_pull_request_would_hide_the_implicit_one():
    text = "version: 1\njobs:\n  build:\n    steps: [ml build]\n  pull_request:\n    steps: [ml ingest]\n"
    error = error_of(text)
    assert (error.line, error.message) == (5, "pull_request is the job the cloud runs on pull requests when no job has "
                                              "on_pull_request: true. Rename this job, or give it on_pull_request: true.")
    parse_jobs(text + "    on_pull_request: true\n")
    parse_jobs(text + "  ci:\n    steps: [ml build]\n    on_pull_request: true\n")  # no implicit job then


def test_two_more_messages_that_say_what_to_do():
    with pytest.raises(ValueError, match='"dbt-cloud sync" in quotes is one word. Write the step without them, like '
                                         'ml dbt-cloud sync.'):
        jobs.parse_step('ml "dbt-cloud sync"')
    error = error_of("version: 1\njobs:\n  a:\n    steps:\n      - ml dbt run-operation m --args '{\"a\": 1}'\n")
    assert error.line == 5 and error.message.startswith('YAML read this step as a mapping because it holds ": ". '
                                                        "Put the whole step in quotes")


def test_a_dbt_cloud_target_runs_only_sync_steps(unbuilt, monkeypatch, capsys):
    fake = FakeSteps()
    monkeypatch.setattr(jobs, "_run_step", fake)
    write_jobs(unbuilt, "version: 1\njobs:\n  t:\n    steps: [ml dbt-cloud sync, ml test]\n")
    assert run_ml("t", "--target", "dbt_cloud") == 1
    assert "dbt_cloud reads metrics from dbt Cloud" in capsys.readouterr().err and fake.calls == []
    assert run_ml("t", "--target", "dbt_cloud", "--from-step", "1") == 1
