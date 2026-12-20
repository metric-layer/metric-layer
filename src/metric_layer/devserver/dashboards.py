"""The page's API routes, made from the rows of dashboard_api.ROUTES that name a
function: the dashboards, their blocks, values, metrics, explore, SQL and ranges.

One endpoint wraps every function the same way: the path's names (decoded) and
the query's values become arguments by name, a whole number where the function
asks for one; the JSON body goes to the parameter called request or body; the
answer is JSON, and an error is a row of the error table. The functions read
files and run queries, so they run in Starlette's thread pool. The cloud wraps the
same functions in its own routes (contracts.md 3.10.3).
"""

from __future__ import annotations

import inspect
import json
import typing
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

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
            result = await run_in_threadpool(function, ctx.workspace, **arguments)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except Exception as error:
            return error_response(request, error)

    answer.__name__ = function.__name__
    return answer


async def _json_body(request: Request) -> object:
    """The body as JSON; no body at all means every setting takes its default.
    Deep nesting is refused here whatever the Python: up to 3.13 json.loads
    can't read it, and 3.14 reads it but nothing can print it."""
    raw = await request.body()
    if not raw.strip():
        return None
    try:
        body = json.loads(raw)
    except ValueError:
        raise BadRequest("The body isn't JSON.") from None
    except RecursionError:
        raise BadRequest("The body is nested too deeply.") from None
    if too_deep(body):
        raise BadRequest("The body is nested too deeply.")
    return body


def _number(name: str, value: str, error: type[Exception]) -> int:
    if value.isascii() and value.isdigit() and len(value) <= 12:
        return int(value)
    if error is NotFound:
        raise NotFound(f"There's no {WHAT.get(name, name)} {clip(value)}.")
    raise BadRequest(f"{name} must be a whole number, like 3, not {shown(value)}.")


def _is_int(hint: object) -> bool:
    return hint is int or int in typing.get_args(hint)
