"""`ml mcp`: the six tools in tools.py as an MCP server, so an AI client such as
Claude Code can read this project's metrics and save dashboards to dashboards/.

`ml mcp` serves it over stdio, on this machine only. The hosted service builds
the same server for each customer's Workspace and serves it over HTTP, and its AI
chat can call it in process (list_tools gives each tool's JSON schema), so every
AI sees the same tools, descriptions and checks.

Problems the AI can fix (ProjectError) go back to it as tool errors with the
message; anything else is a bug in ml, and the SDK hides its details.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Annotated, Any, Callable, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from . import __version__, tools
from .project import Project, ProjectError, find_project
from .tools import Workspace

Grain = Literal["day", "week", "month", "quarter", "year"]
READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)


def make_server(workspace: Workspace, name: str = "ml") -> MCPServer:
    from . import extensions

    extensions.load()  # the modules that register tools have run first (12.5.1 item 2)
    server = MCPServer(name, instructions=tools.GUIDE, version=__version__, log_level="WARNING")

    def run(tool: Callable[..., dict], *args: Any, **kwargs: Any) -> CallToolResult:
        try:
            value = tool(workspace, *args, **kwargs)
        except ProjectError as error:
            raise ToolError(str(error)) from error
        # Compact JSON for the model to read, and the same value as structured content.
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(value))], structured_content=value)

    def list_metrics() -> CallToolResult:
        return run(tools.list_metrics)

    def list_dimensions(
        metric: Annotated[str, Field(description="A metric name from list_metrics, like gross_adds.")],
    ) -> CallToolResult:
        return run(tools.list_dimensions, metric)

    def query_metrics(
        metrics: Annotated[list[str], Field(description="Metric names from list_metrics.", min_length=1)],
        group_by: Annotated[list[str], Field(description="Dimension or entity names from list_dimensions.")] = [],
        grain: Annotated[Grain | None, Field(description="Adds time as the first column, at this grain.")] = None,
        start: Annotated[str | None, Field(description="First date to include, like 2026-01-31.")] = None,
        end: Annotated[str | None, Field(description="Last date to include, like 2026-03-31.")] = None,
        filters: Annotated[
            dict[str, list[str]],
            Field(description='Values to keep for each dimension, like {"brand__name": ["Aurora"]}.'),
        ] = {},
        limit: Annotated[int, Field(description="Most rows to return.", ge=1, le=tools.MAX_ROWS)] = 200,
    ) -> CallToolResult:
        return run(tools.query_metrics, metrics, group_by, grain, start, end, filters, limit)

    def list_dashboards() -> CallToolResult:
        return run(tools.list_dashboards)

    def get_dashboard(
        name: Annotated[str, Field(description="A dashboard name from list_dashboards.")],
    ) -> CallToolResult:
        return run(tools.get_dashboard, name)

    def save_dashboard(
        name: Annotated[str, Field(description="Lowercase letters, digits, - and _, like spend_by_channel.")],
        yaml: Annotated[str, Field(description="The whole dashboard file, in the format above.")],
    ) -> CallToolResult:
        return run(tools.save_dashboard, name, yaml)

    for function, hints in (
        (list_metrics, READ),
        (list_dimensions, READ),
        (query_metrics, READ),
        (list_dashboards, READ),
        (get_dashboard, READ),
        (save_dashboard, WRITE),
    ):
        tool = tools.TOOLS[function.__name__]
        server.add_tool(function, description=tools.description(tool), annotations=hints)
    return server


def find_for_mcp(folder: Path | str | None = None) -> Project:
    """The project named by --project, else the one around the current folder, as
    for every command. AI clients don't always start servers in the project
    folder, so Claude Code's CLAUDE_PROJECT_DIR is tried next."""
    if folder:
        return find_project(Path(folder))
    try:
        return find_project()
    except ProjectError:
        folder = os.environ.get("CLAUDE_PROJECT_DIR")
        if not folder:
            raise
        return find_project(Path(folder))


def serve(project: Project, target=None) -> None:
    """Runs until the client closes stdin. stdout carries the protocol, so
    anything for people goes to stderr."""
    target = target or project.target()
    if not target.manifest.exists():
        print(f"ml mcp: {project.name} isn't built yet. Run `ml build`; until then the tools say so.", file=sys.stderr)
    make_server(Workspace.for_project(project, target)).run("stdio")


def run(args) -> None:
    """`ml mcp [--project PATH] [--target NAME]`."""
    project = find_for_mcp(getattr(args, "project", None))
    serve(project, project.target(getattr(args, "target", None)))
