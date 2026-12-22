"""`ml dbt-cloud sync`: fetch a dbt Cloud environment's metrics (contract Part 12, NEW-1.4).

A stub from F0-seams-11. CS1 owns this module from that commit on. Not D21's
`ml sync`: the two commands share no flag.
"""

from __future__ import annotations

from typing import Any

from ..files import ProjectError

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"


def run(args: Any) -> None:
    raise ProjectError("ml dbt-cloud sync isn't built yet in this branch.")
