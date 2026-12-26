"""Merging a pull request that changes the version publishes it (.github/publish.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import metric_layer

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("publish", ROOT / ".github" / "publish.py")
publish = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publish)

PULL = {"number": 7}


def run(name: str, conclusion: str | None, number: int = 1) -> dict:
    return {"name": name, "conclusion": conclusion, "status": "completed" if conclusion else "in_progress",
            "run_number": number}


def test_this_version_can_be_read_and_has_notes():
    version = publish.version_in((ROOT / "src/metric_layer/__init__.py").read_text(encoding="utf-8"))
    assert version == metric_layer.__version__
    assert publish.notes_for(version, (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))


def test_the_notes_are_one_version_s_section():
    text = "# Changelog\n\n## 1.10.0\n\nTen.\n\n### Fixed\n\n- A.\n\n## 1.1.0\n\nOne.\n\n## 1.0.0\n"
    assert publish.notes_for("1.10.0", text) == "Ten.\n\n### Fixed\n\n- A."
    assert publish.notes_for("1.1.0", text) == "One."
    assert publish.notes_for("1.0.0", text) == publish.notes_for("1.1", text) == ""


def test_only_a_pull_request_whose_checks_all_passed_is_published():
    both = [run("CI", "success"), run("Portability", "success")]
    assert publish.problem_with(PULL, both) is None
    assert "without a pull request" in publish.problem_with(None, both)
    assert publish.problem_with(PULL, both[:1]).startswith("Portability on pull request 7 is missing")
    assert "CI on pull request 7 is failure" in publish.problem_with(PULL, [run("CI", "failure"), both[1]])
    assert "CI on pull request 7 is in_progress" in publish.problem_with(PULL, [run("CI", None), both[1]])
    # the newest run counts: an older one that failed doesn't, and an older one that passed doesn't either
    assert publish.problem_with(PULL, [run("CI", "failure", 1), run("CI", "success", 2), both[1]]) is None
    assert "failure" in publish.problem_with(PULL, [run("CI", "success", 1), run("CI", "failure", 2), both[1]])
