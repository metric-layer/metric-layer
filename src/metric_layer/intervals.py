"""Prediction intervals, backtests and forecast bands (contract Part 11, D14).

A stub from F0-seams-11 that keeps today's behaviour: no bands. PD3 owns this
module from that commit on (extensions.py imports it at start).
"""

from __future__ import annotations

from typing import Any

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"


def band_columns(*args: Any, **kwargs: Any) -> list[str]:
    """The band columns a request asks for (tools.py's `band`). None until PD3."""
    return []
