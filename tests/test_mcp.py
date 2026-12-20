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
            assert result.structured_content == {"dashboards": [
                {"name": "growth", "title": "Growth overview", "origin": "file", "editable": True, "version": None}]}

    anyio.run(talk)


def test_ml_mcp_finds_the_project_claude_code_names(project, tmp_path, monkeypatch):
    from metric_layer.mcp_server import find_for_mcp

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project.root))
    assert find_for_mcp().root == project.root


# ---- make_server's hooks and ToolRunner (contracts.md 2.7.2, 2.7.3) ------------------------


def copied_workspace(project, tmp_path):
    folder = tmp_path / "dashboards"
    shutil.copytree(project.dashboards, folder)
    return Workspace(project.manifest, project.warehouse, FileStore(folder), project.name), folder


def test_hooks_refuse_record_and_say_who_saves(project, tmp_path):
    from metric_layer.mcp_server import ToolRunner
    from metric_layer.project import ProjectError
    from metric_layer.workspace import SaveContext

    workspace, folder = copied_workspace(project, tmp_path)
    records, contexts = [], []

    def before(tool, arguments):
        if tool == "save_dashboard" and arguments.get("name") == "secret":
            raise ProjectError("Viewers can't save dashboards. Ask an admin for Explorer.")

    real = workspace.store.write

    def write(name, text, context=None):
        contexts.append(context)
        return real(name, text)

    workspace.store.write = write
    server = make_server(workspace, before_call=before, after_call=records.append,
                         save_context=lambda: SaveContext(author="ana@acme.com", source="web"))
    runner = ToolRunner(server)
    good = (folder / "growth.yml").read_text()

    async def talk():
        refused = await runner.call("save_dashboard", {"name": "secret", "yaml": good})
        assert refused.is_error and refused.text == "Viewers can't save dashboards. Ask an admin for Explorer."
        assert not (folder / "secret.yml").exists()
        saved = await runner.call("save_dashboard", {"name": "mine", "yaml": good, "message": "a copy of growth"})
        assert not saved.is_error and saved.structured["saved"] and (folder / "mine.yml").exists()
        rows = await runner.call("query_metrics", {"metrics": ["spend"], "group_by": ["brand__name"]})
        assert rows.structured["columns"] == ["brand__name", "spend"] and '"rows"' in rows.text

    anyio.run(talk)
    assert contexts == [SaveContext(author="ana@acme.com", source="web", message="a copy of growth")]
    assert [(r.tool, r.ok) for r in records] == [("save_dashboard", False), ("save_dashboard", True), ("query_metrics", True)]
    assert records[0].error.startswith("Viewers can't save") and records[2].rows == 5 and records[2].ms >= 0
    assert records[1].arguments == {"name": "mine", "yaml": good, "message": "a copy of growth"}


def test_tool_runner_specs_are_the_messages_api_format(project, tmp_path):
    from metric_layer.mcp_server import ToolRunner
    from metric_layer.tools import DATA

    workspace, _ = copied_workspace(project, tmp_path)
    specs = anyio.run(ToolRunner(make_server(workspace)).specs)
    assert sorted(s["name"] for s in specs) == SIX
    for spec in specs:
        assert set(spec) == {"name", "description", "input_schema"} and spec["input_schema"]["type"] == "object"
        assert spec["description"].endswith(DATA)
    save = next(s for s in specs if s["name"] == "save_dashboard")
    assert set(save["input_schema"]["properties"]) == {"name", "yaml", "message"}  # never context
    assert save["input_schema"]["required"] == ["name", "yaml"]
    unknown = anyio.run(ToolRunner(make_server(workspace)).call, "list_environments", {})
    assert unknown.is_error and unknown.structured is None
