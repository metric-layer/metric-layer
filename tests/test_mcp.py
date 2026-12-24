"""`ml mcp`: the tools as an MCP server, through the MCP SDK's own client, in
process and as the real command over stdio."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import anyio
import pytest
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
            assert set(SIX) <= set(listed)  # and other tracks' tools, like the catalog's two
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
            assert bad.is_error and "Values with {{ or {% can't be used as filters." in bad.content[0].text

            unsaved = await client.call_tool("save_dashboard", {"name": "x", "yaml": "version: 1\nblocks:\n  - stat: spnd\n"})
            assert unsaved.structured_content["line"] == 3 and not (folder / "x.yml").exists()

    anyio.run(talk)


def test_ml_mcp_command_over_stdio(project):
    ml = Path(sys.executable).parent / "ml"
    command = [str(ml), "mcp"] if ml.exists() else [sys.executable, "-m", "metric_layer.cli", "mcp"]
    params = StdioServerParameters(command=command[0], args=command[1:], cwd=project.root / "dashboards")

    async def talk():
        async with Client(params) as client:
            assert set(SIX) <= {t.name for t in (await client.list_tools()).tools}
            result = await client.call_tool("list_dashboards", {})
            assert {"name": "growth", "title": "Growth overview", "origin": "file", "editable": True, "version": None} in result.structured_content["dashboards"]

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
    good = (folder / "growth.yml").read_text(encoding="utf-8")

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
    assert set(SIX) <= {s["name"] for s in specs}
    for spec in specs:
        assert set(spec) == {"name", "description", "input_schema"} and spec["input_schema"]["type"] == "object"
        assert spec["description"].endswith(DATA)
    save = next(s for s in specs if s["name"] == "save_dashboard")
    assert set(save["input_schema"]["properties"]) == {"name", "yaml", "message"}  # never context
    assert save["input_schema"]["required"] == ["name", "yaml"]
    unknown = anyio.run(ToolRunner(make_server(workspace)).call, "list_environments", {})
    assert unknown.is_error and unknown.structured is None


# ---- the transports and the activity log (contracts.md 2.6, 7.2's P2 row) --------------------


def ml_command() -> list[str]:
    ml = Path(sys.executable).parent / "ml"
    return [str(ml)] if ml.exists() else [sys.executable, "-m", "metric_layer.cli"]


def test_ml_mcp_project_from_any_folder_logs_each_call(project_copy, tmp_path):
    """Claude Desktop starts servers with no working folder: --project names it."""
    from metric_layer.mcp_server import clear_log, read_log

    clear_log(project_copy)  # the copy brings the shared project's log along
    command = ml_command() + ["mcp", "--project", str(project_copy.root)]
    params = StdioServerParameters(command=command[0], args=command[1:], cwd=tmp_path)

    async def talk():
        async with Client(params) as client:
            assert set(SIX) <= {t.name for t in (await client.list_tools()).tools}
            assert not (await client.call_tool("list_metrics", {})).is_error
            rows = await client.call_tool("query_metrics", {"metrics": ["spend"], "group_by": ["brand__name"]})
            assert len(rows.structured_content["rows"]) == 5

    anyio.run(talk)
    calls = read_log(project_copy)
    assert [(c["transport"], c["tool"], c["ok"]) for c in calls] == [("stdio", "query_metrics", True),
                                                                     ("stdio", "list_metrics", True)]
    assert calls[0]["rows"] == 5 and calls[0]["client"] and calls[0]["arguments"]["metrics"] == ["spend"]


def test_ml_dev_serves_mcp_over_http_for_this_machine_only(project_copy, free_port):
    import threading

    import httpx2 as httpx  # the MCP SDK's HTTP client
    import uvicorn

    from metric_layer.devserver.app import create_app
    from metric_layer.mcp_server import clear_log, read_log

    clear_log(project_copy)
    app = create_app(Workspace.for_project(project_copy), project=project_copy, port=free_port)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=free_port, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(300):
            if server.started:
                break
            anyio.run(anyio.sleep, 0.05)
        url = f"http://127.0.0.1:{free_port}/mcp"

        async def talk():
            async with Client(url) as client:
                assert set(SIX) <= {t.name for t in (await client.list_tools()).tools}
                rows = await client.call_tool("query_metrics", {"metrics": ["spend"], "group_by": ["brand__name"],
                                                                "dates": "last_30_days"})
                assert not rows.is_error and rows.structured_content["range"]["phrase"] == "last_30_days"

        anyio.run(talk)
        ping = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        assert httpx.post(url, json=ping, headers=headers).status_code == 200
        assert httpx.post(url, json=ping, headers={**headers, "Origin": "http://evil.example"}).status_code == 403
        assert httpx.post(url, json=ping, headers={**headers, "Host": f"evil.example:{free_port}"}).status_code == 421
    finally:
        server.should_exit = True
        thread.join(15)
    calls = read_log(project_copy)
    assert [(c["transport"], c["tool"]) for c in calls] == [("http", "query_metrics")]
    assert calls[0]["rows"] == 5


def test_the_mcp_pages_routes(project_copy):
    from starlette.testclient import TestClient

    from metric_layer import tools as tools_module

    from metric_layer.devserver.app import create_app
    from metric_layer.mcp_server import clear_log
    from metric_layer.tools import REGISTRY

    clear_log(project_copy)
    app = create_app(Workspace.for_project(project_copy), project=project_copy, port=4000)
    with TestClient(app, base_url="http://127.0.0.1:4000") as client:
        assert client.get("/api/project").json()["features"]["mcp"] is True
        listed = client.get("/api/mcp/tools").json()
        assert set(SIX) <= {t["name"] for t in listed["tools"]}
        assert {t["name"]: t["readOnly"] for t in listed["tools"]} == {n: e.read_only for n, e in REGISTRY.items()}
        assert all(t["inputSchema"]["type"] == "object" and t["description"] for t in listed["tools"])
        connect = listed["connect"]
        assert connect["httpUrl"] == "http://localhost:4000/mcp" and connect["projectPath"] == str(project_copy.root)
        # the page's status line and Claude Code card (2.6.3 items 1 and 2)
        status = listed["status"]
        assert status["built"] is True and status["builtAt"] and status["dashboards"] == len(
            Workspace.for_project(project_copy).store.names())
        assert status["metrics"] == len(tools_module.list_metrics(Workspace.for_project(project_copy), limit=1000)["metrics"])
        assert connect["mcpJson"] is (project_copy.root / ".mcp.json").exists() and connect["bundle"] is False
        assert connect["desktopConfig"] == {"mcpServers": {"ml": {"command": connect["mlPath"],
                                                                  "args": ["mcp", "--project", str(project_copy.root)]}}}
        call = client.post("/api/mcp/call", json={"tool": "query_metrics",
                                                  "arguments": {"metrics": ["spend"], "group_by": ["brand__name"]}}).json()
        assert call["isError"] is False and len(call["structured"]["rows"]) == 5 and call["ms"] >= 0
        assert call["text"] == json.dumps(call["structured"])
        refused = client.post("/api/mcp/call", json={"tool": "save_dashboard", "arguments": {"name": "Bad Name", "yaml": "x"}}).json()
        assert refused["isError"] and refused["structured"] is None and "can't be a dashboard name" in refused["text"]
        for body in ([], {"tool": 5}, {"tool": "list_metrics", "arguments": []}):
            assert client.post("/api/mcp/call", json=body).status_code == 400
        assert client.post("/api/mcp/call", content=b"{", headers={"Content-Type": "application/json"}).status_code == 400
        newest = client.get("/api/mcp/log?limit=1").json()["calls"]
        assert [(c["transport"], c["tool"], c["ok"]) for c in newest] == [("playground", "save_dashboard", False)]
        assert client.get("/api/mcp/log?limit=0").status_code == 400
        assert client.delete("/api/mcp/log").json() == {"cleared": True}
        assert client.get("/api/mcp/log").json() == {"calls": []}
    off = create_app(Workspace.for_project(project_copy), project=project_copy, port=4000, mcp=False)  # ml dev --no-mcp
    with TestClient(off, base_url="http://127.0.0.1:4000") as client:
        assert client.get("/api/project").json()["features"]["mcp"] is False
        assert client.get("/api/mcp/tools").status_code == 501


def test_the_activity_log_rotates_and_cuts_long_arguments(project_copy, monkeypatch):
    from metric_layer import mcp_server
    from metric_layer.mcp_server import CallRecord, activity_log, log_file, read_log

    monkeypatch.setattr(mcp_server, "LOG_LIMIT", 600)
    mcp_server.clear_log(project_copy)
    log = activity_log(project_copy, "stdio")
    for i in range(12):
        log(CallRecord("query_metrics", {"metrics": ["spend"], "i": i}, True, None, 3, 5, "claude-code"))
    path = log_file(project_copy)
    assert path.with_name("mcp.jsonl.1").exists() and path.stat().st_size < 600 + 300
    assert [c["arguments"]["i"] for c in read_log(project_copy, 3)] == [11, 10, 9]
    log(CallRecord("save_dashboard", {"name": "big", "yaml": "x" * 5000}, False, "y" * 5000, 1, None, None))
    [cut] = read_log(project_copy, 1)
    assert isinstance(cut["arguments"], str) and len(cut["arguments"]) == 2048 and cut["arguments"].endswith("…")
    assert len(cut["error"]) == 1000 and (cut["ok"], cut["client"]) == (False, None)
    # A line that isn't a call is skipped, whatever it holds.
    with open(path, "ab") as file:
        file.write(b"\xff\xfe broken\n42\nnull\n[1, 2]\n{\"cut short\n")
    assert read_log(project_copy, 1)[0]["tool"] == "save_dashboard"
    mcp_server.clear_log(project_copy)
    path.mkdir()  # a folder where the log goes reads as empty, and clearing it says why
    assert read_log(project_copy) == []
    with pytest.raises(mcp_server.ProjectError, match="mcp.jsonl can't be cleared"):
        mcp_server.clear_log(project_copy)
    path.rmdir()


def test_registered_tools_reach_every_server_and_fail_closed(project, tmp_path, monkeypatch):
    """Part 11's register_tool: a new tool reaches make_server and ToolRunner, its
    guide joins GUIDE, and one that doesn't say it only reads counts as writing."""
    from metric_layer import tools
    from metric_layer.mcp_server import ToolRunner

    monkeypatch.setattr(tools, "REGISTRY", dict(tools.REGISTRY))
    monkeypatch.setattr(tools, "TOOLS", dict(tools.TOOLS))
    monkeypatch.setattr(tools, "GUIDE", tools.GUIDE)

    def count_dashboards(workspace) -> dict:
        """Counts the dashboards."""
        return {"count": len(workspace.store.names())}

    tools.register_tool(count_dashboards, guide="count_dashboards says how many dashboards there are.")
    assert "count_dashboards says how many" in tools.GUIDE and tools.GUIDE.rstrip().endswith(tools.DATA)
    workspace, _ = copied_workspace(project, tmp_path)
    server = make_server(workspace)

    async def talk():
        async with Client(server) as client:
            assert "count_dashboards says how many" in client.instructions
            return {t.name: t.annotations.read_only_hint for t in (await client.list_tools()).tools}

    # Every tool's annotation (Part 11, 11.6.5 item 8): the unmarked new tool counts as writing.
    assert anyio.run(talk) == {"list_metrics": True, "list_dimensions": True, "query_metrics": True,
                               "list_dashboards": True, "get_dashboard": True, "save_dashboard": False,
                               "search_metrics": True, "describe_metric": True,  # the catalog's (D25.5)
                               "count_dashboards": False}
    counted = anyio.run(ToolRunner(server).call, "count_dashboards", {})
    assert counted.structured == {"count": len(workspace.store.names())}

    def names(workspace) -> list:
        """The dashboards' names, as a list."""
        return workspace.store.names()

    tools.register_tool(names, read_only=True)
    listed = anyio.run(ToolRunner(make_server(workspace)).call, "names", {})
    assert listed.structured == {"result": workspace.store.names()}  # MCP's structured content is an object
    assert "growth" in listed.structured["result"]


def test_every_call_reaches_after_call_as_the_client_sent_it(project, tmp_path):
    """Unknown tools and arguments the schema refuses are logged too (2.6.3: one
    line per call), with the client's arguments, not the defaults filled in."""
    from metric_layer.mcp_server import ToolRunner
    from metric_layer.tools import DATA

    workspace, _ = copied_workspace(project, tmp_path)
    records, seen = [], []
    server = make_server(workspace, instructions="Custom words.", after_call=records.append,
                         before_call=lambda tool, arguments: seen.append((tool, arguments)))
    runner = ToolRunner(server)
    calls = [("list_environments", {}), ("query_metrics", {"metrics": []}), ("query_metrics", {"metrics": ["spend"], "limit": True}),
             ("save_dashboard", {"name": "x"}), ("query_metrics", {"metrics": ["spend"]})]
    answers = [anyio.run(runner.call, tool, arguments) for tool, arguments in calls]
    assert [a.is_error for a in answers] == [True, True, True, True, False]
    assert [(r.tool, r.arguments, r.ok) for r in records] == [(t, a, t == "query_metrics" and a == {"metrics": ["spend"]})
                                                            for t, a in calls]
    assert all(r.error for r in records[:4]) and records[4].rows == 1 and records[4].client == "ml"
    assert seen == calls  # before_call gets what the client sent

    async def instructions():
        async with Client(server) as client:
            return client.instructions

    assert anyio.run(instructions).rstrip() == f"Custom words.\n\n{DATA}"


def test_schemas_keep_2_7_1s_defaults(project, tmp_path):
    from metric_layer.mcp_server import ToolRunner

    workspace, _ = copied_workspace(project, tmp_path)
    specs = {s["name"]: s["input_schema"]["properties"] for s in anyio.run(ToolRunner(make_server(workspace)).specs)}
    assert specs["query_metrics"]["group_by"]["default"] == [] and specs["query_metrics"]["filters"]["default"] == {}
    assert specs["query_metrics"]["limit"]["default"] == 200 and specs["list_dimensions"]["limit"]["default"] == 50


def test_a_bundle_keeps_its_activity_log_in_memory(project, tmp_path):
    from starlette.testclient import TestClient

    from metric_layer.bundle import write_bundle
    from metric_layer.devserver.app import create_app

    folder = tmp_path / "bundle"
    write_bundle(project, folder)
    app = create_app(Workspace.for_bundle(folder), port=4000)
    with TestClient(app, base_url="http://127.0.0.1:4000") as client:
        assert client.post("/api/mcp/call", json={"tool": "list_dashboards", "arguments": {}}).json()["isError"] is False
        calls = client.get("/api/mcp/log").json()["calls"]
        assert [(c["transport"], c["tool"], c["ok"]) for c in calls] == [("playground", "list_dashboards", True)]
        assert client.delete("/api/mcp/log").json() == {"cleared": True}
        assert client.get("/api/mcp/log").json() == {"calls": []}
    assert not (folder / "data").exists() and not (folder / "logs").exists()  # nothing written into the bundle


def test_the_grain_enum_is_ranges_grains(project, tmp_path):
    from metric_layer import ranges
    from metric_layer.mcp_server import ToolRunner

    workspace, _ = copied_workspace(project, tmp_path)
    specs = {s["name"]: s["input_schema"] for s in anyio.run(ToolRunner(make_server(workspace)).specs)}
    grain = specs["query_metrics"]["properties"]["grain"]
    choices = next(option["enum"] for option in grain["anyOf"] if "enum" in option)
    assert choices == list(ranges.GRAINS)
    assert specs["query_metrics"]["properties"]["band"]["default"] is False



def test_importing_the_tools_imports_no_module_a_track_fills():
    # 12.5.1 item 2: a track fills its module and registers at import, so tools.py and
    # mcp_server.py import none of them (or a module importing tools would find it half made)
    import subprocess

    code = ("import sys, metric_layer.mcp_server, metric_layer.tools; from metric_layer import extensions; "
            "print([m for m in (*extensions.MODULES, 'calendar') if 'metric_layer.' + m in sys.modules])")
    found = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", check=True)
    assert found.stdout.strip() == "[]"


def test_a_bug_never_sends_its_text_to_the_client(project, tmp_path, capsys, monkeypatch):
    from metric_layer import tools
    from metric_layer.mcp_server import BUG, ToolRunner
    from metric_layer.project import ProjectError

    workspace, folder = copied_workspace(project, tmp_path)
    records = []
    good = (folder / "growth.yml").read_text(encoding="utf-8")

    def before(tool, arguments):
        if tool == "list_dashboards":
            raise RuntimeError("connect to postgres://admin:hunter2@db failed")

    def who():
        raise ProjectError("Sign in again to save.")

    server = make_server(workspace, before_call=before, after_call=records.append, save_context=who)
    runner = ToolRunner(server)

    async def talk():
        hook = await runner.call("list_dashboards", {})
        assert hook.is_error and hook.text == BUG
        refused = await runner.call("save_dashboard", {"name": "mine", "yaml": good})
        assert refused.is_error and refused.text == "Sign in again to save."  # the sentence, no SDK prefix

    anyio.run(talk)
    assert [(r.tool, r.error) for r in records] == [("list_dashboards", BUG), ("save_dashboard", "Sign in again to save.")]
    err = capsys.readouterr().err
    assert "hunter2" in err and "Traceback" in err  # the developer still sees it, on stderr

    def broken(workspace) -> dict:
        """Fails for a test."""
        raise KeyError("SELECT secret FROM warehouse")

    monkeypatch.setattr(tools, "REGISTRY", dict(tools.REGISTRY))
    monkeypatch.setattr(tools, "TOOLS", dict(tools.TOOLS))
    monkeypatch.setattr(tools, "GUIDE", tools.GUIDE)
    tools.register_tool(broken, read_only=True)
    answer = anyio.run(ToolRunner(make_server(workspace)).call, "broken", {})
    assert answer.is_error and answer.text == BUG and "SELECT" in capsys.readouterr().err


def test_numbers_json_cant_hold_never_break_the_log(project_copy):
    from metric_layer import mcp_server
    from metric_layer.mcp_server import CallRecord, activity_log, log_file, read_log

    mcp_server.clear_log(project_copy)
    write = activity_log(project_copy, "http")
    write(CallRecord("query_metrics", {"metrics": ["spend"], "limit": float("inf"), "x": [float("nan")]}, False,
                     "limit must be a whole number", 1, None))
    path = log_file(project_copy)
    with open(path, "a", encoding="utf-8") as file:  # a line an older ml wrote
        file.write('{"tool": "query_metrics", "arguments": {"limit": Infinity}, "ok": false}\n')
    entries = read_log(project_copy)
    assert entries[0]["arguments"] == {"limit": "Infinity"}
    assert entries[1]["arguments"] == {"metrics": ["spend"], "limit": "inf", "x": ["nan"]}
    json.dumps(entries, allow_nan=False)  # what the page's JSON response needs
    with open(path, "a", encoding="utf-8") as file:  # json.dumps escapes a lone surrogate as \\ud800
        file.write(json.dumps({"tool": "get_dashboard", "arguments": {"name": "\ud800"}, "ok": False}) + "\n")
    newest = read_log(project_copy)[0]
    assert newest["arguments"] == {"name": "?"}
    json.dumps(newest, ensure_ascii=False).encode("utf-8")


def test_every_log_entry_and_live_log_event_is_encodable(monkeypatch):
    """A lone surrogate is valid JSON ("\\ud800") but can't be written as UTF-8: a
    client's name, a tool's name or an error that echoes one still makes an entry a
    response can send (a bundle's log is served straight from memory), and a line
    an older ml wrote still makes an event the page's stream can send."""
    from metric_layer.devserver import events
    from metric_layer.devserver import mcp as page
    from metric_layer.mcp_server import CallRecord, log_entry

    odd = "\ud800"
    entry = log_entry(CallRecord(f"get{odd}", {f"name{odd}": [odd]}, False, f"No tool named get{odd}.", 3, None,
                                 f"client{odd}"), "http")
    assert (entry["tool"], entry["client"], entry["error"]) == ("get?", "client?", "No tool named get?.")
    assert entry["arguments"] == {"name?": ["?"]}
    json.dumps(entry, ensure_ascii=False).encode("utf-8")  # what JSONResponse and the stream write
    sent = []
    monkeypatch.setattr(events, "publish", lambda event, data, project=None: sent.append(
        events._event(event, data).encode("utf-8")))  # the stream's own framing, then the bytes it sends
    page._send({"tool": f"older{odd}", "arguments": {odd: odd}, "ok": False}, "demo")
    assert len(sent) == 1 and b'"tool": "older?"' in sent[0]


def test_the_live_log_follows_the_file_whoever_writes_it(tmp_path):
    """2.6.3 item 4: ml mcp in another process only writes mcp.jsonl, so ml dev
    follows the file and sends each new call to the page as an mcp-call event."""
    import os

    from metric_layer.devserver import mcp as page

    path = tmp_path / "logs" / "mcp.jsonl"
    path.parent.mkdir()
    path.write_text('{"tool": "old"}\n', encoding="utf-8")
    sent = []
    watcher = page._LogWatcher(path, sent.append)
    watcher.check()
    assert sent == []  # it starts at the end: earlier calls are the log's, not news

    def append(text):
        with open(path, "a", encoding="utf-8") as file:
            file.write(text)

    append('{"tool": "list_metrics"}\n{"tool": "query_')
    watcher.check()
    assert sent == [{"tool": "list_metrics"}]  # a line still being written waits for its end
    append('metrics"}\nnot json\n[1]\n')
    watcher.check()
    assert sent == [{"tool": "list_metrics"}, {"tool": "query_metrics"}]
    os.replace(path, path.with_name("mcp.jsonl.1"))  # rotated at 1 MB
    watcher.check()
    path.write_text('{"tool": "save_dashboard"}\n', encoding="utf-8")
    watcher.check()
    path.unlink()  # cleared
    watcher.check()
    path.write_text('{"tool": "get_dashboard"}\n', encoding="utf-8")
    watcher.check()
    assert [s["tool"] for s in sent] == ["list_metrics", "query_metrics", "save_dashboard", "get_dashboard"]


def test_ml_dev_sends_each_call_to_its_own_projects_page(project_copy, tmp_path, monkeypatch):
    """Each call reaches the live log of the project it was made in, and only that
    one's, when ml dev serves several (P1's publish, by project)."""
    import time

    from starlette.testclient import TestClient

    from metric_layer.devserver import events
    from metric_layer.devserver import mcp as page
    from metric_layer.devserver.app import create_app
    from metric_layer.mcp_server import clear_log
    from metric_layer.project import load_project
    from metric_layer.scaffold import create_project

    monkeypatch.setattr(page, "POLL", 0.05)
    sent = []
    monkeypatch.setattr(events, "publish", lambda event, data, project=None: sent.append((event, data, project)))
    other = load_project(create_project(tmp_path / "other"))
    assert other.name != project_copy.name
    clear_log(project_copy)
    app = create_app([Workspace.for_project(project_copy), Workspace.for_project(other)],
                     project=[project_copy, other], port=4000)
    with TestClient(app, base_url="http://127.0.0.1:4000") as client:
        for name, tool in ((project_copy.name, "list_dashboards"), (other.name, "list_metrics")):
            assert client.post(f"/api/p/{name}/mcp/call", json={"tool": tool, "arguments": {}}).status_code == 200
        deadline = time.monotonic() + 5
        while len(sent) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
    assert sorted((event, data["tool"], data["transport"], project) for event, data, project in sent) == [
        ("mcp-call", "list_dashboards", "playground", project_copy.name),
        ("mcp-call", "list_metrics", "playground", other.name)]


def test_the_mcp_page_says_what_a_broken_build_or_a_bundle_can_do(project_copy, tmp_path):
    """A manifest cut short reads as not built, never a 500; a bundle has no folder
    for ml mcp, so the page offers HTTP only."""
    from starlette.testclient import TestClient

    from metric_layer.bundle import write_bundle
    from metric_layer.devserver.app import create_app

    write_bundle(project_copy, tmp_path / "bundle")
    manifest = project_copy.manifest
    manifest.write_text(manifest.read_text(encoding="utf-8")[:500], encoding="utf-8")
    app = create_app(Workspace.for_project(project_copy), project=project_copy, port=4000, watch=False)
    with TestClient(app, base_url="http://127.0.0.1:4000") as client:
        answer = client.get("/api/mcp/tools")
        assert answer.status_code == 200 and answer.json()["status"]["built"] is False
        assert answer.json()["status"]["metrics"] is None and len(answer.json()["tools"]) >= 6
    bundle = create_app(Workspace.for_bundle(tmp_path / "bundle"), port=4000, watch=False)
    with TestClient(bundle, base_url="http://127.0.0.1:4000") as client:
        connect = client.get("/api/mcp/tools").json()["connect"]
    assert connect["bundle"] is True and connect["projectPath"] is None and connect["desktopConfig"] is None
    assert connect["mcpJson"] is None and connect["httpUrl"] == "http://localhost:4000/mcp"


def test_the_playgrounds_bodies_are_public_for_the_cloud(project, tmp_path):
    """D41.3: the bodies of /api/mcp/tools and /api/mcp/call are functions the cloud
    calls with its own server, so both validate and answer the same way."""
    from metric_layer.dashboard_api import BadRequest
    from metric_layer.mcp_server import playground_call, playground_tools
    from metric_layer.project import ProjectError

    workspace, folder = copied_workspace(project, tmp_path)
    records = []

    def viewer(tool, arguments):  # the cloud's policy hook: viewers read, saving needs explorer (D41.1)
        if tool == "save_dashboard":
            raise ProjectError("Viewers can't save dashboards. Ask an admin for Explorer.")

    server = make_server(workspace, before_call=viewer, after_call=records.append)
    listed = anyio.run(playground_tools, server)
    assert list(listed) == ["tools"] and all(
        set(t) == {"name", "description", "inputSchema", "readOnly"} for t in listed["tools"])
    read_only = {t["name"]: t["readOnly"] for t in listed["tools"]}
    assert {name: read_only[name] for name in ("list_metrics", "query_metrics", "save_dashboard")} == {
        "list_metrics": True, "query_metrics": True, "save_dashboard": False}

    body = {"tool": "query_metrics", "arguments": {"metrics": ["spend"], "group_by": ["brand__name"]}}
    answer = anyio.run(playground_call, server, body)
    assert answer["isError"] is False and answer["structured"]["columns"] == ["brand__name", "spend"]
    assert json.loads(answer["text"]) == answer["structured"] and answer["ms"] >= 0
    good = (folder / "growth.yml").read_text(encoding="utf-8")
    refused = anyio.run(playground_call, server, {"tool": "save_dashboard", "arguments": {"name": "x", "yaml": good}})
    assert (refused["isError"], refused["structured"], refused["text"]) == (
        True, None, "Viewers can't save dashboards. Ask an admin for Explorer.")
    assert [(r.tool, r.ok) for r in records] == [("query_metrics", True), ("save_dashboard", False)]

    deep: object = {}
    for _ in range(100):
        deep = {"arguments": deep}
    for wrong, sentence in [([], "The body is a JSON object"), ({"arguments": {}}, "Name the tool"),
                            ({"tool": "list_metrics", "arguments": []}, "arguments maps each argument"),
                            (deep, "nested too deeply")]:
        with pytest.raises(BadRequest, match=sentence):
            anyio.run(playground_call, server, wrong)
    assert len(records) == 2  # a body of the wrong shape runs nothing
    with pytest.raises(BadRequest, match="Name the tool"):  # a lone surrogate is valid JSON, not a name
        anyio.run(playground_call, server, {"tool": "\ud800", "arguments": {}})
    # an answer that echoes one still encodes as the JSON response's UTF-8
    echoed = anyio.run(playground_call, server, {"tool": "get_dashboard", "arguments": {"name": "\ud800"}})
    assert echoed["isError"] is True and "?" in echoed["text"]
    json.dumps(echoed, ensure_ascii=False).encode("utf-8")


def test_ml_mcp_says_where_a_snowflake_target_reads_on_stderr_only(tmp_path, project, monkeypatch, capsys):
    """2.1: ml mcp prints targets.describe(target, reader=True) for a Snowflake
    target, on stderr; stdout carries the protocol and stays clean."""
    from types import SimpleNamespace

    from metric_layer import mcp_server
    from metric_layer.project import load_project

    env = {"SNOWFLAKE_ACCOUNT": "placeholder-0000", "SNOWFLAKE_USER": "ML_BUILD_SVC", "SNOWFLAKE_ROLE": "ML_READER",
           "SNOWFLAKE_WAREHOUSE": "ML_WH", "SNOWFLAKE_DATABASE": "analytics", "SNOWFLAKE_SCHEMA": "ml_prod",
           "SNOWFLAKE_READER_USER": "ML_READER_SVC"}
    (tmp_path / "ml.yml").write_text("name: demo\n", encoding="utf-8")
    remote = load_project(tmp_path)
    target = remote.target("snowflake", env=env)
    lines = mcp_server.start_lines(remote, target, env=env)
    assert lines[0].startswith("ml mcp: Target snowflake · ANALYTICS.ML_PROD as ML_READER_SVC (")
    assert lines[1] == "ml mcp: demo isn't built yet. Run `ml build`; until then the tools say so."
    assert mcp_server.start_lines(project, project.target()) == []  # a built local target: nothing to say

    for key, value in env.items():
        monkeypatch.setenv(key, value)
    served = []
    monkeypatch.setattr(mcp_server, "make_server", lambda *args, **kwargs: SimpleNamespace(run=served.append))
    # a Snowflake workspace needs the snowflake extra; the line comes before it either way
    monkeypatch.setattr(mcp_server, "Workspace", SimpleNamespace(for_project=lambda project, target: None))
    mcp_server.serve(remote, remote.target("snowflake"))
    out, err = capsys.readouterr()
    assert served == ["stdio"] and out == ""
    assert err.splitlines()[0].startswith("ml mcp: Target snowflake · ANALYTICS.ML_PROD as ML_READER_SVC (")


# ---- the MCP page in a browser (uv run --with playwright pytest -m browser) -------------------

# EventSource as the page sees it: each stream the page opens, and a way to send it an event.
FAKE_STREAM = """(() => {
  window.streams = [];
  window.EventSource = class extends EventTarget {
    constructor(url) {
      super();
      this.url = url;
      window.streams.push(this);
      setTimeout(() => this.dispatchEvent(new Event("open")));
    }
    say(type, data) { this.dispatchEvent(new MessageEvent(type, { data: JSON.stringify(data) })); }
    close() {}
  };
})()"""


@pytest.mark.browser
def test_the_mcp_page_follows_the_pages_one_event_stream(project_copy, browser):
    """Part 11 D24: a page keeps one event stream, and no module opens its own. The MCP page's
    live log reads again on each mcp-call and each hello of ml.js's stream (registerEvent), not
    after the page has gone, and every two seconds where the server streams nothing."""
    import subprocess

    from test_web import free_port, start_ml_dev, wait_for

    from metric_layer.mcp_server import clear_log

    clear_log(project_copy)
    port = free_port()
    process = start_ml_dev(project_copy.root, port)
    context = None
    try:
        built_at = wait_for(port, process)["builtAt"]
        base = f"http://127.0.0.1:{port}"
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        errors: list[str] = []
        reads: dict[str, list[str]] = {"live": [], "polled": []}

        def opened(name: str):
            page = context.new_page()
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("request", lambda r: reads[name].append(r.url) if "/api/mcp/log" in r.url and r.method == "GET" else None)
            page.add_init_script(FAKE_STREAM)
            return page

        def log_read(page):
            return page.expect_request(lambda r: "/api/mcp/log" in r.url and r.method == "GET", timeout=5000)

        page = opened("live")
        page.goto(f"{base}/mcp")
        page.locator(".mcp-log").wait_for()  # the table shows once there is a call
        page.wait_for_function("() => window.streams.length > 0")
        page.wait_for_timeout(300)
        assert page.evaluate("window.streams.map((s) => new URL(s.url, location.href).pathname)") == ["/api/events"]  # ml.js's, only

        # A call the page didn't make shows when the stream says so, and only then: no polling.
        call = page.evaluate("""() => fetch('/api/mcp/call', {method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({tool: 'list_dashboards', arguments: {}})}).then((r) => r.json())""")
        assert call["isError"] is False
        before = len(reads["live"])
        page.wait_for_timeout(2500)
        assert len(reads["live"]) == before and "list_dashboards" not in page.locator(".mcp-log-table tbody").inner_text()
        with log_read(page):
            page.evaluate("window.streams[0].say('mcp-call', {tool: 'list_dashboards'})")
        page.locator(".mcp-log-table tbody", has_text="list_dashboards").wait_for()

        # hello (the stream is back) reads again, for the calls made while it was down.
        with log_read(page):
            page.evaluate("(at) => window.streams[0].say('hello', {builtAt: at})", built_at)

        # Another page: the MCP page that has gone reads nothing more.
        page.evaluate("history.pushState({}, '', '/metrics'); dispatchEvent(new PopStateEvent('popstate'))")
        page.locator(".metric-link").first.wait_for()
        gone = len(reads["live"])
        page.evaluate("window.streams[0].say('mcp-call', {tool: 'list_metrics'})")
        page.wait_for_timeout(500)
        assert len(reads["live"]) == gone and page.evaluate("window.streams.length") == 1

        # Without the event stream the log is read every two seconds.
        polled = opened("polled")

        def no_events(route):
            response = route.fetch()
            body = response.json()
            route.fulfill(response=response, json={**body, "features": {**body["features"], "events": False}})
        polled.route("**/api/project", no_events)
        polled.goto(f"{base}/mcp")
        polled.locator(".mcp-log").wait_for()
        polled.wait_for_timeout(2600)
        assert len(reads["polled"]) >= 2 and polled.evaluate("window.streams.length") == 0
        assert errors == []
    finally:
        if context is not None:
            context.close()
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
