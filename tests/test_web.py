"""ml dev over HTTP: every route the page uses, the local-only guard, the error
table, request ids, the route table the cloud shares (dashboard_api.ROUTES), the
page's files, several projects, and `ml dev` itself started through
devserver.run(args): before a build, on a busy port and on Ctrl+C.

The HTTP tests use Starlette's TestClient at http://127.0.0.1:4000, the address
the guard expects for port 4000; nothing listens there. The process tests pick
free ports.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import signal
import socket
import subprocess
import sys
import textwrap
import time
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import metric_layer

from metric_layer import dashboard_api, web
from metric_layer.bundle import write_bundle
from metric_layer.dashboard_api import ROUTES
from metric_layer.devserver import _bind, serve
from metric_layer.devserver import events as events_module
from metric_layer.devserver import mcp as mcp_module
from metric_layer.devserver.app import create_app
from metric_layer.project import ProjectError, load_project
from metric_layer.scaffold import create_project
from metric_layer.tools import FileStore, Workspace

BASE = "http://127.0.0.1:4000"
BLOCKS = 7  # the template's growth.yml


@pytest.fixture
def client(project):
    app = create_app(Workspace.for_project(project), project=project, port=4000)
    with TestClient(app, base_url=BASE) as client:
        yield client


@pytest.fixture
def fresh(tmp_path):
    """A project that has never been built."""
    return load_project(create_project(tmp_path / "fresh"))


def api_routes(app, prefix: str = "/api") -> set[tuple[str, str]]:
    """(method, path) of every route the app serves under prefix, written as in ROUTES."""
    found = set()
    for route in app.routes:
        if isinstance(route, Route) and route.path.startswith(prefix + "/"):
            rest = route.path[len(prefix):]
            if prefix == "/api" and rest.startswith("/p/"):
                continue
            found |= {(method, rest) for method in route.methods if method != "HEAD"}
    return found


def rows(where: tuple[str, ...] = ("local and cloud", "local")) -> set[tuple[str, str]]:
    return {(row.method, row.path) for row in ROUTES if row.where in where}


# ---- every current route -----------------------------------------------------------------


def test_the_page_and_its_files(client):
    for path in ("/", "/dashboards/growth", "/metrics", "/metrics/gross_adds"):
        page = client.get(path)
        assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
        assert '<script type="module" src="/assets/start.js">' in page.text
    assert client.head("/dashboards/growth").status_code == 200
    for name in ("start.js", "ml.js", "ml.css", "router.js", "blocks/index.js", "blocks/line.js", "controls/dates.js"):
        file = client.get(f"/assets/{name}")
        assert file.status_code == 200, name
        assert file.headers["cache-control"] == "no-cache"
    assert client.get("/assets/ml.js").headers["content-type"].startswith(("text/javascript", "application/javascript"))
    # Python files, caches and anything outside the folder are never served.
    for path in ("/assets/__init__.py", "/assets/__pycache__/__init__.cpython-312.pyc", "/assets/%2e%2e/dashboard_api.py",
                 "/assets/", "/assets/blocks"):
        assert client.get(path).status_code == 404, path
    assert client.get("/nothing-here").status_code == 404


def test_health_and_project(client, project):
    health = client.get("/api/health").json()
    assert health["ok"] and health["app"] == "ml dev"
    assert health["projects"] == [{"name": project.name, "root": str(project.root), "api": "/api", "page": "/"}]

    info = client.get("/api/project")
    assert info.headers["cache-control"] == "no-store"
    info = info.json()
    assert info["name"] == project.name and info["built"] is True
    assert info["target"] == {"name": "local", "type": "duckdb", "label": "local · duckdb"}
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", info["builtAt"])
    # The stubs serve nothing yet, so the page shows nothing that wouldn't work.
    assert info["features"] == {"openFile": False, "events": False, "mcp": False, "logs": False}


def test_dashboards_describe_and_every_block(client):
    listing = client.get("/api/dashboards").json()["dashboards"]
    assert listing == [{"name": "growth", "title": "Growth overview", "file": "dashboards/growth.yml",
                        "origin": "file", "editable": True, "version": None, "error": None}]

    described = client.get("/api/dashboards/growth").json()
    assert described["title"] == "Growth overview" and described["file"] == "dashboards/growth.yml"
    assert described["dates"] == "last_90_days"
    assert described["datePresets"] == ["last_30_days", "last_90_days", "all"]
    brands = next(f for f in described["filters"] if f["name"] == "brand__name")
    assert brands["label"] == "Brand" and brands["values"] == ["Aurora", "Bolt", "Comet", "Delta", "Ember"]
    assert [b["type"] for b in described["blocks"]] == ["stat", "stat", "stat", "stat", "line", "table", "bar"]
    assert described["metrics"]["predicted_gross_adds"]["predicted"] is True

    for index in range(BLOCKS):
        answer = client.post(f"/api/dashboards/growth/blocks/{index}", json={"dates": "last_30_days"})
        assert answer.status_code == 200, answer.text
        assert answer.headers["cache-control"] == "no-store"
        assert set(answer.json()) == {"preset", "groupBy", "rows", "notes"}
    # Today's body, one value as a string, still works; so do lists, and "" or [] for All.
    one = client.post("/api/dashboards/growth/blocks/0", json={"dates": "all", "filters": {"brand__name": "Aurora"}}).json()
    two = client.post("/api/dashboards/growth/blocks/0", json={"dates": "all", "filters": {"brand__name": ["Aurora", "Bolt"]}}).json()
    every = client.post("/api/dashboards/growth/blocks/0", json={"dates": "all", "filters": {"brand__name": ""}}).json()
    none = client.post("/api/dashboards/growth/blocks/0", json={"dates": "all", "filters": {"brand__name": []}}).json()
    table = client.post("/api/dashboards/growth/blocks/5", json={"dates": "all"}).json()["rows"]
    by_brand = {r["brand__name"]: r["gross_adds"] for r in table}
    assert one["rows"][0]["gross_adds"] == by_brand["Aurora"]
    assert two["rows"][0]["gross_adds"] == by_brand["Aurora"] + by_brand["Bolt"]
    assert every["rows"] == none["rows"] and every["rows"][0]["gross_adds"] == sum(by_brand.values())
    # No body at all means the file's defaults.
    assert client.post("/api/dashboards/growth/blocks/0").json()["preset"] == "last_90_days"


def test_percent_decoded_names(client):
    assert client.get("/api/dashboards/gr%6Fwth").json()["name"] == "growth"
    assert client.post("/api/dashboards/gr%6Fwth/blocks/0", json={}).status_code == 200
    assert client.get("/dashboards/gr%6Fwth").status_code == 200
    missing = client.get("/api/dashboards/no%20such%20thing")
    assert missing.status_code == 404
    assert missing.json()["error"] == "No dashboard named no such thing."
    # An encoded slash can't reach another path.
    assert client.get("/api/dashboards/..%2F..%2Fml").status_code == 404


# ---- the guard ------------------------------------------------------------------------------


def test_only_this_machine_at_this_port(client):
    for host in ("evil.example:4000", "localhost:4001", "127.0.0.1", "localhost.evil.example:4000"):
        refused = client.get("/api/health", headers={"Host": host})
        assert refused.status_code == 421, host
        assert refused.json()["code"] == "wrong_host"
    for host in ("localhost:4000", "127.0.0.1:4000", "[::1]:4000", "LOCALHOST:4000"):
        assert client.get("/api/health", headers={"Host": host}).status_code == 200, host


def test_changes_only_from_this_page(client):
    url = "/api/dashboards/growth/blocks/0"
    for origin in ("http://evil.example", "http://localhost:4001", "null", "https://localhost:4000"):
        refused = client.post(url, json={}, headers={"Origin": origin})
        assert refused.status_code == 403, origin
        assert refused.json()["code"] == "wrong_origin"
    for origin in ("http://localhost:4000", "http://127.0.0.1:4000", "http://[::1]:4000"):
        assert client.post(url, json={}, headers={"Origin": origin}).status_code == 200, origin
    assert client.post(url, json={}).status_code == 200  # command-line clients send no Origin
    # Reading needs no Origin check: the browser keeps other sites from reading the answer.
    assert client.get("/api/dashboards", headers={"Origin": "http://evil.example"}).status_code == 200


def test_bodies_must_be_json(client):
    url = "/api/dashboards/growth/blocks/0"
    for kind in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x", None):
        headers = {"Content-Type": kind} if kind else {}
        refused = client.post(url, content=b'{"dates": "all"}', headers=headers)
        assert refused.status_code == 415, kind
        assert refused.json()["code"] == "not_json"
    assert client.post(url, content=b'{"dates": "all"}', headers={"Content-Type": "application/json; charset=utf-8"}).status_code == 200
    # A DELETE without a body needs no content type (DELETE /api/mcp/log); with one, it does.
    assert client.delete("/api/mcp/log").status_code == 501
    assert client.request("DELETE", "/api/mcp/log", content=b"x", headers={"Content-Type": "text/plain"}).status_code == 415


# ---- the error table ------------------------------------------------------------------------


def test_400_for_requests_the_page_never_sends(client):
    url = "/api/dashboards/growth/blocks/0"
    cases = [
        (b"{", "The body isn't JSON."),
        (b"[1, 2]", "The request must be a JSON object"),
        (b'{"dates": "last_30_dayz"}', "'last_30_dayz' isn't a date range"),
        (b'{"dates": 30}', "30 isn't a date range"),
        (b'{"sort": "x"}', "Unknown setting sort in the request."),
        (b'{"grain": "week"}', "growth doesn't offer a grain switch"),
        (b'{"compare": "previous_period"}', "growth doesn't offer comparisons."),
        (b'{"asOf": "18 Dec"}', "asOf must be a date like 2026-12-18"),
        (b'{"refresh": "yes"}', "refresh is true or false."),
        (b'{"version": "3"}', "version must be a whole number"),
        (b"[" * 100_000 + b"]" * 100_000, "The body is nested too deeply."),
        (b'{"filters": "Aurora"}', "filters maps dimension names to values"),
        (b'{"filters": {"channel__name": "Facebook"}}', "growth has no filter channel__name. Its filters: brand__name, channel__group_name."),
        (b'{"filters": {"brand__name": 5}}', "The values of brand__name must be text"),
        (b'{"filters": {"brand__name": ["Aurora", null]}}', "The values of brand__name must be text"),
    ]
    for body, message in cases:
        answer = client.post(url, content=body, headers={"Content-Type": "application/json"})
        assert answer.status_code == 400, body
        assert answer.json()["code"] == "bad_request"
        assert answer.json()["error"].startswith(message), answer.json()["error"]
    close = client.post(url, json={"dates": "last_30_dayz"}).json()
    assert close["suggestions"][0] == "last_30_days" and "Did you mean last_30_days?" in close["error"]
    assert client.get("/api/dashboards/growth?version=two").json()["code"] == "bad_request"


def test_the_contracts_request_is_accepted(client, project):
    """Every key of 2.5.4's block request, at its default, is fine; asOf moves today."""
    full = {"dates": "last_30_days", "grain": None, "compare": "none", "filters": {"brand__name": ["Aurora"]},
            "asOf": None, "version": None, "refresh": False}
    assert client.post("/api/dashboards/growth/blocks/0", json=full).status_code == 200
    assert client.post("/api/dashboards/growth/blocks/0", json={**full, "refresh": True}).status_code == 200

    from datetime import date, timedelta

    from metric_layer.engine import Engine

    as_of = date.today() - timedelta(days=40)
    moved = client.post("/api/dashboards/growth/blocks/0", json={"dates": "last_30_days", "asOf": as_of.isoformat()})
    engine = Engine(project.manifest, project.warehouse)
    expected = engine.query(["gross_adds"], [], start=as_of - timedelta(days=29))["gross_adds"].sum()
    assert moved.json()["rows"][0]["gross_adds"] == expected
    version = client.post("/api/dashboards/growth/blocks/0", json={"version": 2})
    assert version.status_code == 404 and "has no version 2" in version.json()["error"]


def test_a_block_type_runs_through_the_registry(client, monkeypatch):
    seen = []

    def run(block_run):
        seen.append(block_run)
        return {"type": "custom", "notes": []}

    monkeypatch.setitem(dashboard_api.RUNS, "stat", run)
    answer = client.post("/api/dashboards/growth/blocks/0", json={"dates": "all", "filters": {"brand__name": "Aurora"}})
    assert answer.json() == {"type": "custom", "notes": []}
    [block_run] = seen
    assert (block_run.dashboard.name, block_run.index, block_run.block.type) == ("growth", 0, "stat")
    assert (block_run.preset, block_run.start, block_run.end) == ("all", None, None)
    assert block_run.filters == {"brand__name": ["Aurora"]}
    monkeypatch.delitem(dashboard_api.RUNS, "stat")
    missing = client.post("/api/dashboards/growth/blocks/0", json={})
    assert missing.status_code == 501 and missing.json()["error"] == "stat blocks aren't built yet in this branch."


def test_404_with_did_you_mean(client):
    missing = client.get("/api/dashboards/grwth")
    assert missing.status_code == 404
    assert missing.json() == {"error": "No dashboard named grwth. Did you mean growth?", "code": "not_found",
                              "suggestions": ["growth"], "requestId": missing.headers["x-request-id"]}
    assert client.post("/api/dashboards/grwth/blocks/0", json={}).status_code == 404
    beyond = client.post(f"/api/dashboards/growth/blocks/{BLOCKS}", json={})
    assert beyond.status_code == 404
    assert beyond.json()["error"] == f"growth has no block {BLOCKS}. It has {BLOCKS} blocks, 0 to {BLOCKS - 1}."
    for index in ("x", "-1", "1.5", "٣", "9" * 40):
        answer = client.post(f"/api/dashboards/growth/blocks/{index}", json={})
        assert answer.status_code == 404 and answer.json()["code"] == "not_found", index
    version = client.get("/api/dashboards/growth?version=3")
    assert version.status_code == 404 and "has no version 3" in version.json()["error"]
    nowhere = client.get("/api/nowhere")
    assert nowhere.status_code == 404 and nowhere.json()["code"] == "not_found"


def test_405_says_which_method(client):
    wrong = client.get("/api/dashboards/growth/blocks/0")
    assert wrong.status_code == 405
    assert wrong.json()["code"] == "method_not_allowed"
    assert wrong.headers["allow"] == "POST"
    assert client.post("/api/dashboards", json={}).status_code == 405
    assert client.delete("/api/dashboards/growth").status_code == 405
    # A path served for two methods names both.
    both = client.put("/api/mcp/log", json={})
    assert both.status_code == 405 and both.headers["allow"] == "DELETE, GET, HEAD"
    assert both.json()["error"] == "PUT isn't allowed on /api/mcp/log. Use DELETE, GET."


def test_409_before_the_first_build(fresh):
    app = create_app(Workspace.for_project(fresh), project=fresh, port=4000)
    with TestClient(app, base_url=BASE) as client:
        assert client.get("/").status_code == 200
        info = client.get("/api/project").json()
        assert info["built"] is False and info["builtAt"] is None
        listing = client.get("/api/dashboards").json()["dashboards"]
        assert [(d["name"], d["title"], d["error"]) for d in listing] == [("growth", "Growth overview", None)]
        for answer in (client.get("/api/dashboards/growth"), client.post("/api/dashboards/growth/blocks/0", json={})):
            assert answer.status_code == 409
            assert answer.json()["code"] == "not_built" and answer.json()["error"] == "Not built yet. Run ml build."
        assert client.get("/api/dashboards/nope").status_code == 404  # unknown names are still 404


def test_422_for_values_and_files(project, tmp_path):
    folder = tmp_path / "dashboards"
    folder.mkdir()
    shutil.copy(project.dashboards / "growth.yml", folder)
    (folder / "old.yml").write_text("version: 1\ntitle: Old\nblocks:\n  - stat: revenue\n")
    (folder / "broken.yml").write_text("version: 1\ntitle: [unclosed\n")
    (folder / "latin.yml").write_bytes("version: 1\ntitle: Caf\u00e9\nblocks:\n  - stat: spend\n".encode("latin-1"))
    (folder / "folder.yml").mkdir()
    ws = Workspace(project.manifest, project.warehouse, FileStore(folder, "dashboards"), project.name)
    with TestClient(create_app(ws, port=4000), base_url=BASE) as client:
        listing = {d["name"]: d for d in client.get("/api/dashboards").json()["dashboards"]}
        assert listing["growth"]["error"] is None
        assert listing["old"]["error"] == {"message": "dashboards/old.yml, line 4\nNo metric named revenue.", "line": 4}
        assert listing["broken"]["title"] == "broken"
        assert listing["broken"]["error"]["message"].startswith("dashboards/broken.yml, line ")
        # A file that can't be read is listed with its problem; it never blanks the list.
        assert listing["latin"]["error"] == {"message": "dashboards/latin.yml isn't UTF-8 text. Save it as UTF-8.", "line": None}
        assert listing["folder"]["error"] == {"message": "dashboards/folder.yml is a folder, not a file.", "line": None}
        for name in ("latin", "folder"):
            unreadable = client.get(f"/api/dashboards/{name}")
            assert unreadable.status_code == 422 and unreadable.json()["code"] == "file_error", name

        bad = client.get("/api/dashboards/old")
        assert bad.status_code == 422
        assert bad.json() | {"requestId": None} == {"error": "dashboards/old.yml, line 4\nNo metric named revenue.",
                                                    "code": "file_error", "file": "dashboards/old.yml", "line": 4,
                                                    "requestId": None}
        value = client.post("/api/dashboards/growth/blocks/0", json={"filters": {"brand__name": "{{ 7 * 7 }}"}})
        assert value.status_code == 422
        assert value.json()["code"] == "invalid_value"
        assert value.json()["error"] == "'{{ 7 * 7 }}' isn't a value of brand__name."


def test_500_keeps_the_details_in_the_terminal(project, capfd):
    ws = Workspace.for_project(project)

    def broken():
        raise RuntimeError("the store fell over")

    ws.store.names = broken
    with TestClient(create_app(ws, port=4000), base_url=BASE) as client:
        answer = client.get("/api/dashboards")
    assert answer.status_code == 500
    assert answer.json() == {"error": "Something went wrong in ml. The terminal running ml dev has the details.",
                             "code": "internal", "requestId": answer.headers["x-request-id"]}
    assert "the store fell over" in capfd.readouterr().err


def test_501_for_routes_not_built_yet(client):
    for method, path in [("GET", "/api/metrics"), ("GET", "/api/values/brand__name"), ("POST", "/api/explore"),
                         ("GET", "/api/ranges"), ("GET", "/api/events"), ("POST", "/api/open"), ("GET", "/api/logs"),
                         ("GET", "/api/mcp/tools")]:
        answer = client.request(method, path, json={} if method == "POST" else None)
        assert answer.status_code == 501, path
        assert answer.json()["code"] == "not_implemented"
        assert answer.json()["error"].endswith("isn't built yet in this branch.")


def test_error_body_is_one_table_for_every_server():
    from metric_layer.dashboards import FileError

    assert dashboard_api.error_body(dashboard_api.BadRequest("x", ["y"])) == (400, {"error": "x", "code": "bad_request", "suggestions": ["y"]})
    assert dashboard_api.error_body(dashboard_api.NotFound("x"))[0] == 404
    assert dashboard_api.error_body(dashboard_api.NotBuilt("x"))[0] == 409
    assert dashboard_api.error_body(FileError("f.yml", 3, "x")) == (422, {"error": "f.yml, line 3\nx", "code": "file_error", "file": "f.yml", "line": 3})
    assert dashboard_api.error_body(ProjectError("x")) == (422, {"error": "x", "code": "invalid_value"})
    assert dashboard_api.error_body(KeyError("secret"))[1] == {"error": dashboard_api.INTERNAL, "code": "internal"}


# ---- request ids -----------------------------------------------------------------------------


def test_every_response_has_a_request_id(client):
    answers = [
        client.get("/"), client.get("/assets/ml.js"), client.get("/api/health"), client.get("/api/project"),
        client.get("/api/dashboards/growth"), client.post("/api/dashboards/growth/blocks/0", json={}),
        client.get("/api/dashboards/nope"), client.get("/api/dashboards/growth/blocks/0"), client.get("/api/metrics"),
        client.get("/nothing-here"), client.get("/api/health", headers={"Host": "evil.example:4000"}),
        client.post("/api/dashboards/growth/blocks/0", json={}, headers={"Origin": "http://evil.example"}),
        client.post("/api/dashboards/growth/blocks/0", content=b"x", headers={"Content-Type": "text/plain"}),
    ]
    ids = [a.headers.get("x-request-id") for a in answers]
    assert all(re.fullmatch(r"r-[0-9a-f]{6}", i or "") for i in ids), ids
    assert len(set(ids)) == len(ids)
    for answer in answers:
        if answer.status_code >= 400 and answer.headers["content-type"].startswith("application/json"):
            assert answer.json()["requestId"] == answer.headers["x-request-id"]


# ---- the route table -------------------------------------------------------------------------


def test_the_app_serves_exactly_the_route_table(project):
    ws = Workspace.for_project(project)
    assert api_routes(create_app(ws, project=project, port=4000)) == rows()
    # Without the local-only rows, the app serves what the cloud serves.
    cloud = create_app(ws, project=project, port=4000, local=False)
    assert api_routes(cloud) == rows(("local and cloud",))
    with TestClient(cloud, base_url=BASE) as client:
        assert client.post("/api/dashboards/growth/blocks/0", json={}).status_code == 200
        assert client.get("/api/project").json()["features"] == {"openFile": False, "events": False, "mcp": False,
                                                                 "logs": False}
        assert client.get("/api/events").status_code == 404
    # Rows with a function are served by it, not by a stub.
    app = create_app(ws, project=project, port=4000)
    endpoints = {(m, r.path): r.endpoint.__name__ for r in app.routes if isinstance(r, Route) for m in r.methods}
    for row in ROUTES:
        if row.function is not None:
            assert endpoints[(row.method, "/api" + row.path)] == row.function.__name__, row
    # Every function row has the workspace first and the contract's arguments.
    for row in ROUTES:
        assert row.method in ("GET", "POST", "DELETE") and row.path.startswith("/")
        if row.function is not None:
            assert row.function.__code__.co_varnames[0] == "ws", row


def test_a_module_that_serves_a_row_replaces_its_stub(project, monkeypatch):
    seen = []

    def routes(ctx):
        async def tools(request):
            return JSONResponse({"tools": []})

        return [Route(ctx.api + "/mcp/tools", tools, methods=["GET"])]

    @asynccontextmanager
    async def lifespan(ctx):
        seen.append(("start", ctx.name))
        yield
        seen.append(("stop", ctx.name))

    monkeypatch.setattr(mcp_module, "routes", routes)
    monkeypatch.setattr(events_module, "lifespan", lifespan)
    app = create_app(Workspace.for_project(project), project=project, port=4000)
    assert api_routes(app) == rows()
    with TestClient(app, base_url=BASE) as client:
        assert client.get("/api/mcp/tools").json() == {"tools": []}
        assert client.get("/api/project").json()["features"]["mcp"] is True
        # The address people paste into Claude opens the page in a browser.
        assert client.get("/mcp", headers={"Accept": "text/html,*/*"}).headers["content-type"].startswith("text/html")
        assert client.get("/mcp", headers={"Accept": "application/json"}).status_code == 404
    assert seen == [("start", project.name), ("stop", project.name)]
    # ml dev --no-mcp: the module isn't asked, whatever it would serve.
    seen.clear()
    with TestClient(create_app(Workspace.for_project(project), project=project, port=4000, mcp=False), base_url=BASE) as client:
        assert client.get("/mcp", headers={"Accept": "text/html"}).status_code == 404
        assert client.get("/api/mcp/tools").status_code == 501
        assert client.get("/api/project").json()["features"]["mcp"] is False
    assert seen == [("start", project.name), ("stop", project.name)]  # events still run without --no-mcp's switch


def test_errors_from_a_modules_routes(project, monkeypatch, capfd):
    def routes(ctx):
        async def missing(request):
            raise dashboard_api.NotFound("No tool named nope.")

        async def crash(request):
            raise RuntimeError("the tool fell over")

        return [Route(ctx.api + "/mcp/tools", missing, methods=["GET"]),
                Route(ctx.api + "/mcp/call", crash, methods=["POST"])]

    monkeypatch.setattr(mcp_module, "routes", routes)
    app = create_app(Workspace.for_project(project), project=project, port=4000)
    with TestClient(app, base_url=BASE, raise_server_exceptions=False) as client:
        missing = client.get("/api/mcp/tools")
        assert missing.status_code == 404
        assert missing.json() == {"error": "No tool named nope.", "code": "not_found",
                                  "requestId": missing.headers["x-request-id"]}
        assert "Traceback" not in capfd.readouterr().err  # a problem the user can fix prints no traceback
        crash = client.post("/api/mcp/call", json={})
        assert crash.status_code == 500 and crash.json()["code"] == "internal"
        assert crash.json()["requestId"] == crash.headers["x-request-id"]
        assert "the tool fell over" in capfd.readouterr().err


def test_websockets_pass_the_same_guard(client):
    local = "127.0.0.1:4000"
    for headers in ({"Host": "evil.example:4000"}, {"Host": local, "Origin": "http://evil.example"}):
        with pytest.raises(WebSocketDisconnect) as refused:
            with client.websocket_connect("/api/anything", headers=headers):
                pass
        assert refused.value.code == 1008, headers
    for headers in ({"Host": local}, {"Host": local, "Origin": f"http://{local}"}):
        with pytest.raises(WebSocketDisconnect) as no_route:  # let through, then there's no such route
            with client.websocket_connect("/api/anything", headers=headers):
                pass
        assert no_route.value.code != 1008, headers


def test_several_projects(project, tmp_path):
    other = load_project(create_project(tmp_path / "other"))
    app = create_app([Workspace.for_project(project), Workspace.for_project(other)], project=[project, other], port=4000)
    for name in (project.name, "other"):
        assert api_routes(app, f"/api/p/{name}") == rows()
    assert api_routes(app) == {("GET", "/health")}
    with TestClient(app, base_url=BASE, follow_redirects=False) as client:
        assert client.get("/").headers["location"] == f"/p/{project.name}/"
        health = client.get("/api/health").json()
        assert [p["api"] for p in health["projects"]] == [f"/api/p/{project.name}", "/api/p/other"]
        assert client.get(f"/api/p/{project.name}/project").json()["built"] is True
        assert client.get("/api/p/other/project").json()["built"] is False
        assert client.post(f"/api/p/{project.name}/dashboards/growth/blocks/0", json={}).status_code == 200
        assert client.post("/api/p/other/dashboards/growth/blocks/0", json={}).status_code == 409
        for path in (f"/p/{project.name}", f"/p/{project.name}/", "/p/other/dashboards/growth", "/p/other/metrics"):
            assert client.get(path).status_code == 200, path
        assert client.get("/api/project").status_code == 404
    with pytest.raises(ProjectError, match="Two projects are called"):
        create_app([Workspace.for_project(project), Workspace.for_project(project)], port=4000)


def test_a_bundle_is_served_like_a_project(project, tmp_path):
    write_bundle(project, tmp_path / "bundle")
    app = create_app(Workspace.for_bundle(tmp_path / "bundle"), port=4000, watch=False)
    with TestClient(app, base_url=BASE) as client:
        assert client.get("/api/project").json()["built"] is True
        assert client.post("/api/dashboards/growth/blocks/0", json={}).status_code == 200


# ---- the page's files ------------------------------------------------------------------------


def test_asset_id_is_a_hash_of_the_page(tmp_path):
    assert re.fullmatch(r"[0-9a-f]{12}", web.asset_id())
    assert web.asset_id() == web.digest(web.FOLDER)
    names = {p.relative_to(web.FOLDER).as_posix() for p in web.files()}
    assert {"index.html", "ml.js", "ml.css", "blocks/index.js"} <= names
    assert not any(n.endswith(".py") or "__pycache__" in n for n in names)

    copy = tmp_path / "web"
    shutil.copytree(web.FOLDER, copy, ignore=shutil.ignore_patterns("__pycache__"))
    assert web.digest(copy) == web.asset_id()
    (copy / "__pycache__").mkdir()
    (copy / "__pycache__" / "x.pyc").write_bytes(b"changes nothing")
    (copy / "notes.py").write_text("# changes nothing")
    assert web.digest(copy) == web.asset_id()
    (copy / "ml.css").write_text((copy / "ml.css").read_text() + "\n")
    assert web.digest(copy) != web.asset_id()


def test_every_module_the_page_imports_exists():
    """No build step: each import is a file served from the folder, and every
    module named in contracts.md 5.2 item 21 is there."""
    for path in web.FOLDER.rglob("*.js"):
        for target in re.findall(r'from "(\.[^"]+)"', path.read_text()):
            assert (path.parent / target).resolve().is_file(), f"{path.name} imports {target}"
    for name in ("ml.js", "router.js", "api.js", "dom.js", "format.js", "shell.js", "dashboard.js", "metrics.js",
                 "sql.js", "events.js", "mcp.js", "blocks/index.js", "controls/filters.js", "controls/dates.js"):
        assert (web.FOLDER / name).is_file(), name
    assert "export function mount(root, options" in (web.FOLDER / "ml.js").read_text()
    assert "export function registerBlock(type, render" in (web.FOLDER / "blocks/index.js").read_text()
    assert "export function renderMcpPage(root, ctx)" in (web.FOLDER / "mcp.js").read_text()


def test_the_page_never_builds_html_from_text():
    for path in web.FOLDER.rglob("*.js"):
        text = re.sub(r"//.*", "", path.read_text())  # comments may name what the code avoids
        for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            assert unsafe not in text, f"{path.name} uses {unsafe}"


# ---- ml dev itself ---------------------------------------------------------------------------


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def start_ml_dev(root: Path, port: int) -> subprocess.Popen:
    """`ml dev` as the command runs it: devserver.run(args), in its own process."""
    code = textwrap.dedent(f"""
        import argparse, sys
        from metric_layer.devserver import run
        try:
            run(argparse.Namespace(projects=[{str(root)!r}], port={port}, open=False, target=None, bundle=None,
                                   no_mcp=False))
        except KeyboardInterrupt:
            sys.exit(130)
    """)
    return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def wait_for(port: int, process: subprocess.Popen) -> dict:
    for _ in range(200):
        if process.poll() is not None:
            raise AssertionError(f"ml dev stopped: {process.communicate()}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/project", timeout=1) as response:
                return json.load(response)
        except OSError:
            time.sleep(0.05)
    raise AssertionError("ml dev didn't start")


def test_ml_dev_starts_before_the_first_build_and_stops_on_ctrl_c(fresh, project):
    port = free_port()
    process = start_ml_dev(fresh.root, port)
    try:
        info = wait_for(port, process)
        assert info["built"] is False and info["name"] == "fresh"
        with urllib.request.urlopen(f"http://localhost:{port}/") as page:
            assert page.status == 200 and page.headers["X-Request-Id"]

        # The same project again: it says where. Another project: the port is busy.
        with pytest.raises(ProjectError, match=rf"^ml dev is already running for fresh at http://localhost:{port}\.$"):
            serve(fresh, port=port)
        with pytest.raises(ProjectError, match=rf"^Port {port} is busy\. Try ml dev --port {port + 1}\.$"):
            serve(project, port=port)

        began = time.monotonic()
        process.send_signal(signal.SIGINT)
        assert process.wait(timeout=10) == 130
        assert time.monotonic() - began < 5
        out, err = process.communicate()
        assert f"  ml dev · fresh (local · duckdb)\n\n  Dashboards  http://localhost:{port}\n" in out
        assert "Not built yet. Run ml build in another terminal" in out
        assert "MCP" not in out and "Ctrl+C stops." in out
        assert "Traceback" not in err, err
    finally:
        if process.poll() is None:
            process.kill()


@pytest.mark.parametrize("address", ["127.0.0.1", "0.0.0.0", "::", "::1"])
def test_a_port_another_program_holds_is_busy(project, address):
    """macOS lets ml dev bind 127.0.0.1 while another program listens on every
    address or on ::1, and localhost would reach that program: still busy."""
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    try:
        other = socket.socket(family, socket.SOCK_STREAM)
        other.bind((address, 0))
    except OSError:
        pytest.skip(f"this machine can't listen on {address}")
    with other:
        other.listen()
        port = other.getsockname()[1]
        with pytest.raises(ProjectError, match=rf"^Port {port} is busy\. Try ml dev --port {port + 1}\.$"):
            _bind(port, [project]).close()  # bound after all: pytest.raises fails


def test_ports_that_arent(project):
    for port in (0, -1, 70000):
        with pytest.raises(ProjectError, match=rf"^{port} isn't a port\."):
            serve(project, port=port)


def test_ctrl_c_doesnt_wait_for_a_running_query(project):
    port = free_port()
    code = textwrap.dedent(f"""
        import argparse, sys, time
        from metric_layer import tools
        def slow(self):
            time.sleep(30)
            return []
        tools.FileStore.names = slow
        from metric_layer.devserver import run
        try:
            run(argparse.Namespace(projects=[{str(project.root)!r}], port={port}))
        except KeyboardInterrupt:
            sys.exit(130)
    """)
    process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        wait_for(port, process)
        import threading

        def ask():
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/dashboards", timeout=60)
            except Exception:
                pass  # cut off by Ctrl+C, as it should be

        threading.Thread(target=ask, daemon=True).start()
        time.sleep(0.5)
        began = time.monotonic()
        process.send_signal(signal.SIGINT)
        assert process.wait(timeout=15) == 130
        assert time.monotonic() - began < 6
        assert "Traceback" not in process.communicate()[1]
    finally:
        if process.poll() is None:
            process.kill()


def test_the_server_py_bridge_goes_when_cli_no_longer_needs_it():
    """server.py only bridges this branch's cli.py to devserver; once cli.py calls
    devserver.run(args), the bridge must go (contracts.md 5.2 item 22)."""
    package = Path(metric_layer.__file__).parent
    if "from .server import" not in (package / "cli.py").read_text():
        assert not (package / "server.py").exists(), "cli.py no longer uses server.py: delete it"


def test_a_part_that_fails_to_start_is_a_message(project, monkeypatch):
    @asynccontextmanager
    async def broken(ctx):
        raise RuntimeError("the watcher couldn't start")
        yield

    monkeypatch.setattr(events_module, "lifespan", broken)
    outcome = []

    def start():  # in a thread, so a start that doesn't fail can't hang the tests
        try:
            serve(project, port=free_port())
        except BaseException as error:
            outcome.append(error)

    import threading

    thread = threading.Thread(target=start, daemon=True)
    thread.start()
    thread.join(30)
    assert not thread.is_alive(), "ml dev started although a part of it failed"
    [error] = outcome
    assert isinstance(error, ProjectError) and str(error) == "ml dev couldn't start. The lines above say why."


def test_run_reads_the_command_line(fresh, monkeypatch):
    calls = []
    monkeypatch.setattr("metric_layer.devserver.serve", lambda *args, **kwargs: calls.append((args, kwargs)))
    from metric_layer.devserver import run

    run(argparse.Namespace(projects=[str(fresh.root / "dashboards")], port=4123, open=True, target=None, bundle=None,
                           no_mcp=True))
    [(args, kwargs)] = calls
    assert args[0].root == fresh.root
    assert kwargs == {"port": 4123, "target": None, "open_browser": True, "bundle": None, "mcp": False}
    monkeypatch.chdir(fresh.root)
    run(argparse.Namespace(port=4000))  # today's flags only: the project around the current folder
    assert calls[-1][0][0].root == fresh.root
    with pytest.raises(ProjectError, match="either a bundle or projects"):
        run(argparse.Namespace(projects=[str(fresh.root)], bundle="b", port=4000))
