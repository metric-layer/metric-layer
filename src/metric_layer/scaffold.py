"""`ml setup`: copies the sample project into a new folder.

The template ships inside the package, so setup works offline and always matches
the installed version of ml. ml.yml gets the project's name and this computer's
time zone, which "today" comes from.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from .files import ProjectError

TEMPLATE = Path(__file__).parent / "template"
TEMPLATE_DBT_CLOUD = Path(__file__).parent / "template_dbt_cloud"  # CS1's (Part 12, NEW-1.3)

# Stored under other names so packaging tools don't treat them as their own.
RENAMES = {"gitignore": ".gitignore"}
NAMED_FILES = ("ml.yml", "README.md")


def create_project(target: Path, zone: str | None = None, template: Path | None = None) -> Path:
    """Copies `template` (TEMPLATE, the sample business, when none is given) into a new folder."""
    from .project import computer_zone, friendly_title

    target = Path(target).resolve()
    if target.exists() and any(target.iterdir()):
        raise ProjectError(f"{target} already exists and isn't empty.")

    shutil.copytree(
        template or TEMPLATE,
        target,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "target", "data", "logs"),
    )
    for stored, real in RENAMES.items():
        if (target / stored).exists():
            (target / stored).rename(target / real)
    for name in NAMED_FILES:
        path = target / name
        # In ml.yml the name is quoted, so names YAML reads otherwise (on, null, 2026-12-18) stay names.
        quoted = json.dumps if name == "ml.yml" else str
        text = path.read_text(encoding="utf-8")
        for mark, value in (("__NAME__", quoted(target.name)), ("__TITLE__", quoted(friendly_title(target.name))),
                            ("__TIMEZONE__", zone or computer_zone())):
            text = text.replace(mark, value)
        path.write_text(text, encoding="utf-8", newline="\n")
    return target


def run(args) -> None:
    """`ml setup NAME [--empty] [--git]`."""
    if getattr(args, "empty", False):
        raise ProjectError("ml setup --empty isn't built yet in this branch.")
    if getattr(args, "git", False):
        raise ProjectError("ml setup --git isn't built yet in this branch.")
    if getattr(args, "dbt_cloud", False):  # CS1's template_dbt_cloud/ (Part 12, NEW-1.3)
        root = create_project(Path(args.name), template=TEMPLATE_DBT_CLOUD)
        print(f"\n  New ml project in {root.name}/, reading its metrics from dbt Cloud")
        print("    ml.yml        the dbt Cloud target: set its host and environment ID")
        print("    dashboards/   overview.yml, which the first sync fills in")
        print("    jobs.yml      sync_dbt_cloud, every 6 hours")
        print(f"\n  Next: cd {args.name}, set DBT_CLOUD_TOKEN, then ml dbt-cloud sync\n")
        return
    root = create_project(Path(args.name))
    print(f"\n  New ml project in {root.name}/")
    print("    A made-up small business: its traffic, sales and payments, and the metrics on them.")
    print("    ml.yml        the warehouse, and where each part lives")
    print("    pipeline/     dbt: the data, and metrics such as sales, revenue, CPA, churn and lifetime value")
    print("    predictions/  forecasts of sales and revenue, 92 days ahead")
    print("    dashboards/   Company Overview, and Transactions: every payment")
    print(f"\n  Next: cd {args.name} && ml build\n")
