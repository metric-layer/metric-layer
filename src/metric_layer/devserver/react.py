"""React dashboards in `ml dev`: the frame routes, served with their own headers
(contract Part 11, D18.5; W-5). A stub from F0-seams-11 that keeps today's
behaviour: no routes, and a lifespan that does nothing. app.py collects its two
hooks like mcp.py's; PD7 owns this module from that commit on.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from starlette.routing import BaseRoute

if TYPE_CHECKING:
    from .app import Context

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"


def routes(ctx: Context) -> list[BaseRoute]:
    return []


@asynccontextmanager
async def lifespan(ctx: Context):
    yield
