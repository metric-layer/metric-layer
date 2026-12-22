"""The page's API routes, made from the rows of dashboard_api.ROUTES that name a
function: the dashboards, their blocks, values, metrics, explore, SQL and ranges.

One endpoint wraps every function the same way: the path's names (decoded) and
the query's values become arguments by name, a whole number where the function
asks for one; the JSON body goes to the parameter called request or body; the
answer is JSON, unless the function answers with a Starlette Response of its own
(a download: GET /exports/{name}.csv, D30.3), and an error is a row of the error
table. The functions read
files and run queries, so they run in Starlette's thread pool. The cloud wraps the
same functions in its own routes (contracts.md 3.10.3).
"""

from __future__ import annotations

import asyncio
import inspect
import json
import typing
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from .. import dashboard_api
from ..dashboard_api import ROUTES, BadRequest, NotFound, clip, shown, too_deep
from ..dashboard_api import Route as ApiRoute

if TYPE_CHECKING:
    from .app import Context

BODY = ("request", "body")  # the parameter a JSON body goes to
# Parameters the server fills from the project's Context, never from the request: route
# functions (registered ones too) don't use these names for anything else.
CONTEXT = ("features", "served_target", "build_command")
WHAT = {"index": "block"}  # what a number in the path counts, for messages


def routes(ctx: Context) -> list[BaseRoute]:
    return [
        Route(ctx.api + row.path, endpoint(ctx, row), methods=[row.method])
        for row in ROUTES
        if row.function is not None and (ctx.local or row.where != "local")
    ]


@asynccontextmanager
async def lifespan(ctx: Context):
    yield


def endpoint(ctx: Context, row: ApiRoute):
    function = row.function
    parameters = list(inspect.signature(function).parameters)[1:]  # after the workspace
    whole = {name for name, hint in typing.get_type_hints(function).items() if _is_int(hint)}

    async def answer(request: Request) -> Response:
        from .app import error_response

        try:
            arguments = {}
            for name in parameters:
                if name in request.path_params:
                    arguments[name] = _number(name, request.path_params[name], NotFound) if name in whole \
                        else request.path_params[name]
                elif name in CONTEXT:
                    value = getattr(ctx, name)
                    arguments[name] = dict(value) if isinstance(value, dict) else value
                elif name in BODY:
                    arguments[name] = await _json_body(request)
                elif name in request.query_params:
                    value = request.query_params[name]
                    arguments[name] = _number(name, value, BadRequest) if name in whole else value
            result = await _until_gone(request, function, ctx.workspace, arguments)
            if isinstance(result, Response):  # a download that streams itself (D30.3): sent as it is
                return result
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except (ClientDisconnect, dashboard_api.Gone):  # nobody is listening: nothing to answer or print
            return Response(status_code=204)
        except Exception as error:
            return error_response(request, error)

    answer.__name__ = function.__name__
    return answer


async def _until_gone(request: Request, function, workspace, arguments: dict):
    """Runs a route function in the thread pool. When the page goes away first (a
    pick replaced by the next one), the block stops before its next query, so
    abandoned picks don't queue up in front of the one on screen (the F0-web
    review's ROB-4)."""
    import threading

    gone = threading.Event()

    def call():
        dashboard_api.CANCEL.event = gone
        try:
            return function(workspace, **arguments)
        finally:
            dashboard_api.CANCEL.event = None

    async def watch():
        while not gone.is_set():
            if await request.is_disconnected():
                gone.set()
                return
            await asyncio.sleep(0.1)

    watcher = asyncio.ensure_future(watch())
    try:
        return await run_in_threadpool(call)
    finally:
        watcher.cancel()


async def _json_body(request: Request) -> object:
    """The body as JSON; no body at all means every setting takes its default.
    Deep nesting is refused here whatever the Python: up to 3.13 json.loads
    can't read it, and 3.14 reads it but nothing can print it."""
    raw = await request.body()
    if not raw.strip():
        return None
    try:
        body = json.loads(raw, parse_constant=_no_constants)
    except ValueError:
        raise BadRequest("The body isn't JSON.") from None
    except RecursionError:
        raise BadRequest("The body is nested too deeply.") from None
    if too_deep(body):
        raise BadRequest("The body is nested too deeply.")
    request.state.json_body = body  # kept with a failed request for GET /api/logs
    return body


def _no_constants(name: str) -> object:
    """NaN and Infinity aren't JSON (Python's reader takes them; nothing can echo them back)."""
    raise ValueError(f"{name} isn't JSON.")


def _number(name: str, value: str, error: type[Exception]) -> int:
    if value.isascii() and value.isdigit() and len(value) <= 12:
        return int(value)
    if error is NotFound:
        raise NotFound(f"There's no {WHAT.get(name, name)} {clip(value)}.")
    raise BadRequest(f"{name} must be a whole number, like 3, not {shown(value)}.")


def _is_int(hint: object) -> bool:
    return hint is int or int in typing.get_args(hint)
