"""Running ml in the project's own environment (track P5-rest).

When a project's pyproject.toml lists packages besides metric-layer, `ml build`,
`ml ingest` and `ml run` re-run themselves as `uv run --project <root> -- ml ...`
with ML_NO_DELEGATE=1, so the project's predictions and sources get the packages
they import. cli.py calls `maybe_reexec` before those three commands only.
"""

from __future__ import annotations


def maybe_reexec(argv: list[str]) -> None:
    """Re-runs the command under the project's environment when it needs one, and
    then never returns. Not yet: it does nothing."""
    return None
