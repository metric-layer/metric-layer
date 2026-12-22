"""The query plan view (contract Part 12, NEW-22).

A stub from F0-seams-11 that keeps today's behaviour: there is no plan, so tree()
returns None and SQL responses carry "plan": null. CC3 owns this module from
that commit on. It imports MetricFlow types only inside functions.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"


@dataclass(frozen=True)
class PlanContext:
    labels: Mapping[str, str]  # metric -> label
    expressions: Mapping[str, str]  # metric -> "Spend ÷ Gross adds"
    relations: Mapping[str, str]  # semantic model -> table
    ml_where: Mapping[str, str]  # where SQL ml added -> why ("exact days", "currency USD by default")


def tree(plan: Any, context: PlanContext) -> dict | None:
    return None


def render_text(tree: dict | None) -> list[str]:
    return []


def summary(tree: dict | None) -> str:
    return ""
