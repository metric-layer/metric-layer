"""The MCP endpoint while ml dev runs, at /mcp (/p/<name>/mcp with several
projects), and the MCP page's routes under /api/mcp/ (contracts.md 2.6.2, 2.6.3).
Track P2 writes it.

Until then this module serves nothing: the /api/mcp/ rows of ROUTES answer 501
and /api/project reports `"mcp": false`, so the page hides its MCP item and
`ml dev` prints no MCP address. app.py calls two hooks for each project:
`routes(ctx)` returns Starlette routes with full paths (the SDK's route at
exactly ctx.mcp_path, and ctx.api + "/mcp/tools" and the rest), and
`lifespan(ctx)` returns an async context manager that runs the SDK's session
manager. Build a fresh server in each call: a session manager runs only once.
Serve nothing unless ctx.mcp is on. GET ctx.mcp_path with Accept: text/html
already gets the page (app.py), so the address people paste into Claude also opens
the MCP page in a browser.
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
