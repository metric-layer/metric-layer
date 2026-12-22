"""`ml dev`'s scheduler: scheduled jobs run while `ml dev` does (contract Part 11,
D24; W-2). A stub from F0-seams-11 that keeps today's behaviour: no routes, and a
lifespan that does nothing. app.py collects its two hooks like mcp.py's;
P5-jobs-11 owns this module from that commit on.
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


def check_args(args) -> None:
    """`ml dev`'s job flags (--schedule, --environment, --on-commit, --catch-up),
    before the server starts: the stub refuses each one given."""
    from ..files import ProjectError

    for flag, attribute in (("--schedule", "schedule"), ("--environment", "environment"),
                            ("--on-commit", "on_commit"), ("--catch-up", "catch_up")):
        if getattr(args, attribute, None):
            raise ProjectError(f"ml dev {flag} isn't built yet in this branch.")


def routes(ctx: Context) -> list[BaseRoute]:
    return []


@asynccontextmanager
async def lifespan(ctx: Context):
    yield
