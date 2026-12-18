"""`ml mcp`: the tools as an MCP server, through the MCP SDK's own client, in
process and as the real command over stdio."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import anyio
from mcp import Client, StdioServerParameters

from metric_layer.mcp_server import make_server
from metric_layer.tools import FileStore, Workspace

SIX = ["get_dashboard", "list_dashboards", "list_dimensions", "list_metrics", "query_metrics", "save_dashboard"]


def test_server_lists_and_calls_the_tools(project, tmp_path):
    folder = tmp_path / "dashboards"
    shutil.copytree(project.dashboards, folder)
    server = make_server(Workspace(project.manifest, project.warehouse, FileStore(folder), project.name))

    async def talk():
        async with Client(server) as client:
            assert "save_dashboard" in client.instructions
            listed = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert sorted(listed) == SIX
            assert "version: 1" in listed["save_dashboard"].description
            assert listed["query_metrics"].input_schema["properties"]["limit"]["maximum"] == 1000
            assert listed["list_metrics"].annotations.read_only_hint
            assert not listed["save_dashboard"].annotations.read_only_hint

            metrics = await client.call_tool("list_metrics", {})
            assert not metrics.is_error
            assert "gross_adds" in [m["name"] for m in metrics.structured_content["metrics"]]
            assert '"name": "gross_adds"' in metrics.content[0].text

            rows = await client.call_tool("query_metrics", {"metrics": ["spend"], "group_by": ["brand__name"]})
            assert len(rows.structured_content["rows"]) == 5

            bad = await client.call_tool("query_metrics", {"metrics": ["spend"], "filters": {"brand__name": ["{{ 1 }}"]}})
            assert bad.is_error and "isn't a value of brand__name" in bad.content[0].text

            unsaved = await client.call_tool("save_dashboard", {"name": "x", "yaml": "version: 1\nblocks:\n  - stat: spnd\n"})
            assert unsaved.structured_content["line"] == 3 and not (folder / "x.yml").exists()

    anyio.run(talk)


def test_ml_mcp_command_over_stdio(project):
    ml = Path(sys.executable).parent / "ml"
    command = [str(ml), "mcp"] if ml.exists() else [sys.executable, "-m", "metric_layer.cli", "mcp"]
    params = StdioServerParameters(command=command[0], args=command[1:], cwd=project.root / "dashboards")

    async def talk():
        async with Client(params) as client:
            assert sorted(t.name for t in (await client.list_tools()).tools) == SIX
            result = await client.call_tool("list_dashboards", {})
            assert result.structured_content == {"dashboards": [{"name": "growth", "title": "Growth overview"}]}

    anyio.run(talk)


def test_ml_mcp_finds_the_project_claude_code_names(project, tmp_path, monkeypatch):
    from metric_layer.mcp_server import find_for_mcp

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project.root))
    assert find_for_mcp().root == project.root
