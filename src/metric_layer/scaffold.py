"""`ml demo`, and the new project `ml init` starts: both copy files the package ships.

They ship inside the package, so both work offline and always match the installed version
of ml. ml.yml gets the project's name and this computer's time zone, which "today" comes
from. A new project's own files are in template_new/; the rest (dbt's settings, the time
spines, .gitignore) are the sample's, so they are kept in one place.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from .files import ProjectError

TEMPLATE = Path(__file__).parent / "template"
TEMPLATE_NEW = Path(__file__).parent / "template_new"
TEMPLATE_DBT_CLOUD = Path(__file__).parent / "template_dbt_cloud"  # CS1's (Part 12, NEW-1.3)

# What a new project takes from the sample, wherever the sample keeps it.
SAMPLE = TEMPLATE
SHARED = ("gitignore", ".mcp.json", "pipeline/dbt_project.yml", "pipeline/profiles.yml", "pipeline/macros/**/*.sql",
          "pipeline/models/**/metricflow_time_spine*.sql", "pipeline/models/**/time_spines.yml")

# Stored under other names so packaging tools don't treat them as their own.
RENAMES = {"gitignore": ".gitignore"}
NAMED_FILES = ("ml.yml", "README.md")
LEFT_OUT = ("__pycache__", "*.pyc", "target", "data", "logs")
DEMO, DEMO_TITLE = "demo", "My Business"

RETIRED = """ml setup is now two commands:

  ml demo        try ml with My Business, a sample project
  ml init NAME   start a project of your own"""


def create_project(target: Path, zone: str | None = None, template: Path | None = None, title: str | None = None) -> Path:
    """Copies `template` (TEMPLATE, the sample business, when none is given) into a new folder."""
    target = Path(target).resolve()
    if target.exists() and any(target.iterdir()):
        raise ProjectError(f"{target} already exists and isn't empty.")
    shutil.copytree(template or TEMPLATE, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns(*LEFT_OUT))
    return _named(target, zone, title)


def _named(target: Path, zone: str | None, title: str | None) -> Path:
    """The copied files under their real names, with the project's name, title and time zone."""
    from .project import computer_zone, friendly_title

    for stored, real in RENAMES.items():
        if (target / stored).exists():
            (target / stored).rename(target / real)
    for name in NAMED_FILES:
        path = target / name
        # In ml.yml the name is quoted, so names YAML reads otherwise (on, null, 2026-12-18) stay names.
        quoted = json.dumps if name == "ml.yml" else str
        text = path.read_text(encoding="utf-8")
        for mark, value in (("__NAME__", quoted(target.name)), ("__TITLE__", quoted(title or friendly_title(target.name))),
                            ("__TIMEZONE__", zone or computer_zone())):
            text = text.replace(mark, value)
        path.write_text(text, encoding="utf-8", newline="\n")
    return target


def is_empty(folder: Path) -> bool:
    """Whether a new project can start here: nothing in it but what a new repository has."""
    return all(path.name.startswith(".") or path.is_file() and path.name.upper().startswith(("README", "LICENSE"))
               for path in folder.iterdir())


def create_new(target: Path, zone: str | None = None, template: Path | None = None) -> Path:
    """A project with no data in it. The target may have what a new repository has: its README
    and .gitignore stay, with ml's text after theirs."""
    target = Path(target).resolve()
    kept = {path.name: path.read_text(encoding="utf-8") for path in
            (target / "README.md", target / ".gitignore") if path.is_file()}
    target.mkdir(parents=True, exist_ok=True)
    if template is None:
        for pattern in SHARED:
            for source in sorted(SAMPLE.glob(pattern)):
                copy = target / source.relative_to(SAMPLE)
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, copy)
    shutil.copytree(template or TEMPLATE_NEW, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns(*LEFT_OUT))
    if ".gitignore" in kept:
        (target / ".gitignore").unlink()  # Windows doesn't rename onto a file that is there
    _named(target, zone, None)
    for name, theirs in kept.items():
        ours = (target / name).read_text(encoding="utf-8")
        if name == "README.md":  # the title is theirs
            ours = ours.split("\n", 1)[1].lstrip("\n")
        (target / name).write_text(f"{theirs.rstrip()}\n\n{ours}".lstrip("\n"), encoding="utf-8", newline="\n")
    return target


def start_git(root: Path) -> str:
    """`--git`: a repository with everything in its first commit. -> what it did, in one line."""
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, encoding="utf-8", errors="replace", check=False)

    try:
        if git("rev-parse", "--is-inside-work-tree").returncode == 0:
            return "It is in a git repository already, so nothing was committed."
        made = git("init", "--initial-branch", "main")
    except FileNotFoundError:
        raise ProjectError(f"{root.name}/ is ready, but git isn't installed, so it isn't a repository.") from None
    if made.returncode or git("add", "--all").returncode:
        raise ProjectError(f"{root.name}/ is ready, but git couldn't make a repository: {made.stderr.strip()}")
    done = git("commit", "--quiet", "-m", "Start the project")
    if done.returncode:
        why = "set your name and email first (git config --global user.name and user.email)" if "tell me who you are" in done.stderr \
            else done.stderr.strip()
        return f"It is a git repository now, with no commit yet: {why}."
    return "It is a git repository now, with a first commit."


def demo(args) -> None:
    """`ml demo [NAME] [--open] [--git]`: the sample business, to try ml with. With --open it is one
    command from nothing to a page: made, built and served; the next time, only served."""
    name = args.name or DEMO
    target = Path(name)
    if target.exists() and any(target.iterdir()):
        there = (target / "ml.yml").is_file()
        if there and args.open:
            return _open(target, name)
        raise ProjectError(f"{name}/ already exists" + (f": cd {name} && ml build. For another copy, name it: ml demo NAME."
                                                        if there else ". Name another folder: ml demo NAME."))
    root = create_project(target, title=None if args.name else DEMO_TITLE)
    print(f"\n  The demo is in {name}/")
    print("    A made-up small business: its traffic, sales and payments, and the metrics on them.")
    print("    ml.yml        the warehouse, and where each part lives")
    print("    pipeline/     dbt: the data, and metrics such as sales, revenue, CPA, churn and lifetime value")
    print("    predictions/  forecasts of sales and revenue, 92 days ahead")
    print("    dashboards/   Company Overview, Transactions, and a folder each for marketing and finance")
    if args.git:
        print(f"\n  {start_git(root)}")
    if args.open:
        return _open(root, name)
    print(f"\n  Next: cd {name} && ml build, then ml dev")
    print("  To start a project of your own: ml init NAME\n")


def _open(root: Path, name: str) -> None:
    """Builds the demo if it isn't built, then runs `ml dev --open` on it, on the first free port."""
    from argparse import Namespace

    from . import devserver
    from .build import build
    from .dashboard_api import is_built
    from .project import find_project
    from .workspace import Workspace

    project = find_project(root)
    if not is_built(Workspace.for_project(project, project.target())):
        print("\n  Building it, which takes a few seconds\n", flush=True)
        build(project)
    port = next((n for n in range(4000, 4010) if not devserver.in_use(n)), 4000)
    print(f"\n  Opening it in your browser. To see it again later: ml demo{'' if name == DEMO else f' {name}'} --open", flush=True)
    devserver.run(Namespace(projects=[str(root)], port=port, open=True))


def new(target: Path, *, git: bool = False, dbt_cloud: bool = False) -> None:
    """`ml init` where there's no dbt project: a new one, in `target`."""
    try:
        path = Path(os.path.relpath(target)).as_posix()
    except ValueError:  # another drive (Windows)
        path = target.as_posix()
    where, first = ("this folder", "") if path == "." else (f"{path}/", f"cd {path}")
    if dbt_cloud:  # CS1's template_dbt_cloud/ (Part 12, NEW-1.3)
        root = create_new(target, template=TEMPLATE_DBT_CLOUD)
        print(f"\n  New ml project in {where}, reading its metrics from dbt Cloud")
        print("    ml.yml        the dbt Cloud target: set its host and environment ID")
        print("    dashboards/   overview.yml, which the first sync fills in")
        print("    jobs.yml      sync_dbt_cloud, every 6 hours")
        after = ", ".join(filter(None, [first, "set DBT_CLOUD_TOKEN, then ml dbt-cloud sync"]))
    else:
        root = create_new(target)
        print(f"\n  New ml project in {where}, with no data in it yet")
        print("    ml.yml        the warehouse, and where each part lives")
        print("    pipeline/     dbt: your data, models and metrics")
        print("    predictions/  metrics to predict")
        print("    dashboards/   one file per dashboard")
        print("    README.md     your first metric, in four small files")
        after = " && ".join(filter(None, [first, "ml build"])) + ", then follow README.md to add your data"
    if git:
        print(f"\n  {start_git(root)}")
    print(f"\n  Next: {after}\n")
