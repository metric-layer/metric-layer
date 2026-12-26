"""Publishes the version on main as a GitHub release, once (publish.yml).

It stops, and publishes nothing, unless the commit came from a merged pull request whose full checks
passed. A version that is already published, or that isn't a plain 1.2.3, needs nothing.

    python3 .github/publish.py             in the workflow
    python3 .github/publish.py --try SHA   says what it would do for a commit, and changes nothing
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

CHECKS = ("CI", "Portability")  # the workflows a pull request runs, by name


def version_in(text: str) -> str:
    return re.search(r'^__version__ = "([^"]+)"$', text, re.M).group(1)


def notes_for(version: str, changelog: str) -> str:
    """The changelog's section for a version, without its heading; "" when there is none."""
    found = re.search(rf"^## {re.escape(version)}(?!\S)[^\n]*\n(.*?)(?=^## |\Z)", changelog, re.M | re.S)
    return found.group(1).strip() if found else ""


def problem_with(pull: dict | None, runs: list[dict]) -> str | None:
    """Why the merged code may not be published: no pull request, or checks that didn't all pass."""
    if pull is None:
        return "This version reached main without a pull request, so its full checks never ran."
    for name in CHECKS:
        newest = max((run for run in runs if run["name"] == name), key=lambda run: run["run_number"], default=None)
        ended = newest and (newest["conclusion"] or newest["status"])
        if ended != "success":
            return (f"{name} on pull request {pull['number']} is {ended or 'missing'}, not success. "
                    "Let it finish, or run its failed jobs again, and then run this job again.")
    return None


def stop(sentence: str) -> None:
    print(f"::error title=publish::{sentence}")
    sys.exit(1)


def gh(*args: str) -> str:
    done = subprocess.run(["gh", *args], capture_output=True, encoding="utf-8")
    if done.returncode:
        stop(f"gh {' '.join(args[:2])} failed: {done.stderr.strip()}")
    return done.stdout


def main(args: list[str]) -> None:
    trying = args[:1] == ["--try"]
    repo = os.environ.get("GITHUB_REPOSITORY", "metric-layer/metric-layer")
    sha = args[1] if trying else os.environ["GITHUB_SHA"]
    version = version_in(Path("src/metric_layer/__init__.py").read_text(encoding="utf-8"))
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        print(f"{version} isn't a release's version: nothing to publish.")
        return
    tags = {ref["ref"] for ref in json.loads(gh("api", f"repos/{repo}/git/matching-refs/tags/v{version}"))}
    if f"refs/tags/v{version}" in tags:
        print(f"ml {version} is already published.")
        return
    notes = notes_for(version, Path("CHANGELOG.md").read_text(encoding="utf-8"))
    if not notes:
        stop(f"CHANGELOG.md has no section ## {version} that says what changed.")
    pulls = json.loads(gh("api", f"repos/{repo}/commits/{sha}/pulls"))
    pull = next((each for each in pulls if each["merged_at"] and each["merge_commit_sha"] == sha), None)
    runs = json.loads(gh("api", f"repos/{repo}/actions/runs?event=pull_request&per_page=100"
                                f"&head_sha={pull['head']['sha']}"))["workflow_runs"] if pull else []
    problem = problem_with(pull, runs)
    if problem:
        stop(problem)
    if trying:
        print(f"Would publish ml {version} from {sha[:7]}, with these notes:\n\n{notes}")
        return
    with tempfile.TemporaryDirectory() as folder:
        text = Path(folder, "notes.md")
        text.write_text(notes + "\n", encoding="utf-8")
        print(gh("release", "create", f"v{version}", "--repo", repo, "--target", sha, "--title", f"ml {version}",
                 "--notes-file", str(text)))


if __name__ == "__main__":
    main(sys.argv[1:])
