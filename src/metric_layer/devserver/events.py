"""The file watcher and GET /api/events, the stream that tells the page a
dashboard changed or a build finished (contracts.md 2.5.6). Track P1 writes it.

Until then this module serves nothing: GET /api/events answers 501 and
/api/project reports `"events": false`, so the page doesn't listen. It shows the
two hooks app.py calls for each project: `routes(ctx)` returns Starlette routes
with full paths (ctx.api + "/events"), and `lifespan(ctx)` returns an async
context manager, where the watcher thread starts and stops. Serve nothing unless
ctx.watch is on.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from starlette.routing import BaseRoute

if TYPE_CHECKING:
    from .app import Context


def routes(ctx: Context) -> list[BaseRoute]:
    return []


@asynccontextmanager
async def lifespan(ctx: Context):
    yield
