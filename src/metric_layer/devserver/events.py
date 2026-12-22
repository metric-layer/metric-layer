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

import json
import re
import threading
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Callable

from starlette.routing import BaseRoute

if TYPE_CHECKING:
    from .app import Context

EVENT_NAME = re.compile(r"^[a-z][a-z0-9_.-]{0,63}\Z")
# What the stream sends to each page that listens: P1's stream adds a listener per
# connection here. Until then nobody listens, and publish() drops its events.
_listeners: list[Callable[[str, dict], None]] = []
_listeners_lock = threading.Lock()


def publish(event: str, data: dict) -> None:
    """Sends a server-sent event to every page that listens (W-4; D24): another
    module's own events, such as a job's progress. The page gets `event: <event>`
    with `data` as JSON. Safe from any thread. Until P1's stream listens, the event
    is dropped."""
    if not isinstance(event, str) or not EVENT_NAME.match(event):
        raise ValueError(f"{event!r} can't be an event name: lowercase letters, digits, ., _ and -, up to 64.")
    if not isinstance(data, dict):
        raise TypeError(f"An event's data is a dict, not {type(data).__name__}.")
    json.dumps(data)  # what the stream couldn't send is refused here, where it was made
    with _listeners_lock:
        listeners = list(_listeners)
    for listener in listeners:
        listener(event, data)


def routes(ctx: Context) -> list[BaseRoute]:
    return []


@asynccontextmanager
async def lifespan(ctx: Context):
    yield
