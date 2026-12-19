"""jobs.yml and `ml run` (track P5-jobs).

The cloud imports this module in its webhook and scheduler paths, so it imports no
engine code, starts no thread and reads no file at import (rule 12 of 2.0).

`ml run` exits 2, through files.UsageError, for an unknown job, an invalid
jobs.yml or job file, or a --from-step out of range, so the cloud's runner can
tell "this commit can't run this job" from "a step failed" (rule 8).
"""

from __future__ import annotations

from .files import ProjectError


def run(args) -> None:
    """`ml run JOB` and `ml run --job-file PATH`."""
    raise ProjectError("ml run isn't built yet in this branch.")


def run_list(args) -> None:
    """`ml jobs [--json]`."""
    raise ProjectError("ml jobs isn't built yet in this branch.")
