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
import urllib.error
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
from metric_layer.devserver import _bind, _print_start, serve
from metric_layer.devserver import events as events_module
from metric_layer.devserver import mcp as mcp_module
from metric_layer.devserver.app import create_app
from metric_layer.project import ProjectError, load_project
from metric_layer.scaffold import create_project
from metric_layer.workspace import FileStore, Workspace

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


def test_project_git_has_the_contracts_keys(project, monkeypatch):
    ws = Workspace.for_project(project)
    monkeypatch.setattr(ws, "build_info", lambda: {"git": {"repo": "r", "sha": "s", "branch": "b", "dirty": True}},
                        raising=False)
    assert dashboard_api.project_info(ws)["git"] == {"repo": "r", "sha": "s", "branch": "b"}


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
    # Only what is really served shows on the page: the MCP endpoint (P2), not yet the stubs.
    assert info["features"] == {"openFile": False, "events": False, "mcp": True, "logs": False}


def test_dashboards_describe_and_every_block(client):
    listing = client.get("/api/dashboards").json()["dashboards"]
    assert {"name": "growth", "title": "Growth overview", "file": "dashboards/growth.yml",
            "origin": "file", "editable": True, "version": None, "error": None} in listing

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
    assert client.delete("/api/mcp/log").status_code == 200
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
        (b'{"dates": ' + b"[" * 100 + b"]" * 100 + b"}", "The body is nested too deeply."),  # 3.14 reads it all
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
    for path in ("/api/dashboards/" + "n" * 8000, "/api/" + "z" * 8000):  # names in the path are cut short too
        assert len(client.get(path).json()["error"]) < 300
    assert len(client.post("/api/dashboards/growth/blocks/" + "9" * 8000, json={}).json()["error"]) < 300
    long = client.post(url, json={"asOf": "x" * 100_000}).json()["error"]  # a value is quoted short
    assert long.startswith("asOf must be a date like 2026-12-18, not 'xxx") and len(long) < 200
    for body in ({"k" * 100_000: 1}, {"filters": {"d" * 100_000: "x"}}):
        assert len(client.post(url, json=body).json()["error"]) < 300


def test_the_api_refuses_requests_nested_too_deeply(project):
    """The cloud calls dashboard_api with JSON it read itself: the same refusal."""
    deep: list = []
    for _ in range(100_000):
        deep = [deep]
    ws = Workspace.for_project(project)
    for request in ({"dates": deep}, {"asOf": deep}, deep):
        with pytest.raises(dashboard_api.BadRequest, match=r"^The request is nested too deeply\.$"):
            dashboard_api.block(ws, "growth", 0, request)
    assert not dashboard_api.too_deep({"filters": {"brand__name": ["Aurora"]}})
    assert dashboard_api.too_deep([[1]], limit=1) and not dashboard_api.too_deep([[1]], limit=2)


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


def test_versions_come_from_the_store(project):
    """A store with history (the cloud's) says each dashboard's origin and newest
    version, and ?version reads a saved one; a version it doesn't have is 404."""
    from metric_layer.workspace import DashboardInfo, DashboardVersion

    class Versioned(FileStore):
        def __init__(self, folder):
            super().__init__(folder, "dashboards")
            text = (folder / "growth.yml").read_text(encoding="utf-8")
            self.saved = {1: text, 2: text.replace("title: Growth overview", "title: Growth, take two")}

        def read(self, name, version=None):
            return self.saved.get(version) if version is not None else super().read(name)

        def versions(self, name):
            made = "2026-12-18T10:00:00+00:00"
            return [DashboardVersion(v, made, "ana@acme.com", "ai", None) for v in (2, 1)] if name == "growth" else []

        def info(self, name):
            newest = self.versions(name)
            return DashboardInfo(name, "cloud", True, newest[0] if newest else None)

    ws = Workspace(project.manifest, project.warehouse, Versioned(project.dashboards), project.name)
    with TestClient(create_app(ws, port=4000), base_url=BASE) as client:
        [growth] = [d for d in client.get("/api/dashboards").json()["dashboards"] if d["name"] == "growth"]
        assert (growth["origin"], growth["editable"], growth["version"]) == ("cloud", True, 2)
        assert client.get("/api/dashboards/growth?version=2").json()["title"] == "Growth, take two"
        assert client.get("/api/dashboards/growth?version=1").json()["title"] == "Growth overview"
        assert client.post("/api/dashboards/growth/blocks/0", json={"version": 2}).status_code == 200
        missing = client.get("/api/dashboards/growth?version=9")
        assert missing.status_code == 404
        assert missing.json()["error"] == "dashboards/growth.yml has no version 9. Its newest is version 2."
    plain = Workspace.for_project(project)  # files have no versions
    with TestClient(create_app(plain, port=4000), base_url=BASE) as client:
        [growth] = [d for d in client.get("/api/dashboards").json()["dashboards"] if d["name"] == "growth"]
        assert (growth["origin"], growth["editable"], growth["version"]) == ("file", True, None)
        assert client.get("/api/dashboards/growth?version=1").json()["error"].endswith(
            "Only dashboards saved in the cloud have versions.")


def test_a_project_an_older_ml_built(project_copy, capsys):
    """Its warehouse is there but not the built copy of the metrics: ml dev says
    Built with an older ml, in the terminal, the API and /project (contracts.md 2.1)."""
    (project_copy.root / "data" / "semantic_manifest.json").unlink()
    (project_copy.root / "data" / "build.json").unlink()
    app = create_app(Workspace.for_project(project_copy), project=project_copy, port=4000)
    with TestClient(app, base_url=BASE) as client:
        info = client.get("/api/project").json()
        assert (info["built"], info["olderBuild"], info["buildCommand"]) == (False, True, "ml build")
        answer = client.get("/api/dashboards/growth")
        assert answer.status_code == 409 and answer.json()["error"] == "Built with an older ml. Run ml build once."
    _print_start(app, 4000, None)
    assert "  Built with an older ml. Run ml build once. The page updates when it finishes." in capsys.readouterr().out


def test_a_target_before_its_first_build(project_copy, capsys):
    """ml dev --target ci, before ci's first build: the top bar and the start-up
    lines name ci, and the page says to run ml build --target ci."""
    yml = project_copy.root / "ml.yml"
    yml.write_text(yml.read_text(encoding="utf-8") + "targets:\n  ci:\n    type: duckdb\n", encoding="utf-8")
    project = load_project(project_copy.root)
    ci = project.target("ci")
    app = create_app(Workspace.for_project(project, ci), project=project, port=4000, target=ci)
    with TestClient(app, base_url=BASE) as client:
        info = client.get("/api/project").json()
        assert info["target"] == {"name": "ci", "type": "duckdb", "label": "ci · duckdb"}
        assert (info["built"], info["olderBuild"], info["buildCommand"]) == (False, False, "ml build --target ci")
        answer = client.get("/api/dashboards/growth")  # the API says the same command
        assert answer.status_code == 409 and answer.json()["error"] == "Not built yet. Run ml build --target ci."
    _print_start(app, 4000, None)
    out = capsys.readouterr().out
    assert f"  ml dev · {project.name} (ci · duckdb)" in out
    assert "  Not built yet. Run ml build --target ci in another terminal; the page updates when it finishes." in out
    default = create_app(Workspace.for_project(project), project=project, port=4000, target=project.target())
    with TestClient(default, base_url=BASE) as client:  # the default target is plain ml build
        assert client.get("/api/project").json()["buildCommand"] == "ml build"


def test_the_build_command_never_resolves_the_default(project_copy, monkeypatch):
    """ml dev --target local works even when the default target can't be resolved
    (ML_TARGET names no target), and with ML_TARGET set the command always names
    the target, since another terminal may not have it."""
    yml = project_copy.root / "ml.yml"
    yml.write_text(yml.read_text(encoding="utf-8") + "targets:\n  ci:\n    type: duckdb\n", encoding="utf-8")
    project = load_project(project_copy.root)
    local = project.target("local")
    monkeypatch.setenv("ML_TARGET", "bogus")
    app = create_app(Workspace.for_project(project, local), project=project, port=4000, target=local)
    with TestClient(app, base_url=BASE) as client:
        assert client.get("/api/project").json()["buildCommand"] == "ml build --target local"
    monkeypatch.setenv("ML_TARGET", "ci")
    app = create_app(Workspace.for_project(project), project=project, port=4000, target="ci")  # a name works too
    with TestClient(app, base_url=BASE) as client:
        info = client.get("/api/project").json()
        assert (info["target"]["name"], info["buildCommand"]) == ("ci", "ml build --target ci")


def test_several_projects_on_different_targets_say_which(project_copy, fresh, capsys):
    yml = project_copy.root / "ml.yml"
    yml.write_text(yml.read_text(encoding="utf-8") + "targets:\n  ci:\n    type: duckdb\n", encoding="utf-8")
    demo = load_project(project_copy.root)
    ci = demo.target("ci")
    app = create_app([Workspace.for_project(demo, ci), Workspace.for_project(fresh)], project=[demo, fresh],
                     port=4000, target=[ci, None])
    _print_start(app, 4000, None)
    out = capsys.readouterr().out
    assert f"  ml dev · {demo.name}, fresh\n" in out
    assert "(ci · duckdb)" in out and "(local · duckdb)" in out


def test_odd_ingestion_in_build_json_isnt_a_500(project, monkeypatch):
    ws = Workspace.for_project(project)
    for ingestion, samples in ((5, []), ([{"sample": True}, "x", {"source": "rates", "sample": True}], ["rates"])):
        monkeypatch.setattr(ws, "build_info", lambda ingestion=ingestion: {"ingestion": ingestion}, raising=False)
        assert dashboard_api.project_info(ws)["samples"] == samples


def test_project_info_comes_from_build_json(project):
    built = json.loads((project.root / "data" / "build.json").read_text(encoding="utf-8"))
    with TestClient(create_app(Workspace.for_project(project), project=project, port=4000), base_url=BASE) as client:
        info = client.get("/api/project").json()
    assert info["dataRange"] == {"first": built["data"]["first"], "last": built["data"]["last"]}
    assert info["samples"] == [i["source"] for i in built.get("ingestion") or [] if i.get("sample")]
    assert info["builtAt"] == built["built_at"] and info["target"] == built["target"]


def test_a_store_row_that_cant_be_read_never_blanks_the_list(project):
    class Flaky(FileStore):
        def info(self, name):
            raise RuntimeError("the database went away")

    ws = Workspace(project.manifest, project.warehouse, Flaky(project.dashboards, "dashboards"), project.name)
    with TestClient(create_app(ws, port=4000), base_url=BASE) as client:
        answer = client.get("/api/dashboards")
    assert answer.status_code == 200
    growth = next(d for d in answer.json()["dashboards"] if d["name"] == "growth")
    assert growth["title"] == "Growth overview" and growth["editable"] is False
    assert growth["error"]["message"] == "dashboards/growth.yml: its details can't be read (the database went away)."


def test_routes_carry_an_action_and_can_be_registered(project):
    """2.5.4: each row says what the cloud checks (view, explore, save_dashboard)
    and whether it records an audit event; register_route adds a row."""
    rows = {(row.method, row.path): row for row in ROUTES}
    assert rows[("GET", "/dashboards/{name}")].action == "view" and rows[("POST", "/explore")].action == "explore"
    assert rows[("POST", "/dashboards/{name}/blocks/{index}/sql")].action == "explore"
    assert not any(row.audit for row in ROUTES)
    saved = list(ROUTES)

    def hello(ws):
        return {"hello": ws.name}

    try:
        dashboard_api.register_route(dashboard_api.Route("GET", "/hello", hello, "local and cloud"))
        dashboard_api.register_route(dashboard_api.Route("GET", "/hello", hello, "local and cloud", "explore"))
        assert [row.action for row in ROUTES if row.path == "/hello"] == ["explore"]  # replaced, not doubled
        with TestClient(create_app(Workspace.for_project(project), project=project, port=4000), base_url=BASE) as client:
            assert client.get("/api/hello").json() == {"hello": project.name}
    finally:
        ROUTES[:] = saved


def test_a_second_signal_inside_the_first_still_ends_ml_dev(project, monkeypatch):
    """The first handler has counted itself first but not yet noted the signal
    when the second runs inside it: the second still ends the process, with
    the signal's own code."""
    import uvicorn

    from metric_layer.devserver import _server

    exits = []
    monkeypatch.setattr("metric_layer.devserver._exit_now", exits.append)
    app = create_app(Workspace.for_project(project), project=project, port=4000)
    server = _server(uvicorn.Config(app), app, True)
    server.handle_exit(signal.SIGINT, None)
    assert exits == [] and server.stop_signal == signal.SIGINT and app.state.stopping
    server.handle_exit(signal.SIGINT, None)
    assert exits == [130]
    nested = _server(uvicorn.Config(app), app, True)
    next(nested.presses)  # inside the first handler, before it set stop_signal
    nested.handle_exit(signal.SIGTERM, None)
    assert exits == [130, 143]


def test_run_takes_ctrl_c_while_ml_dev_loads(fresh, monkeypatch):
    """From the start of run(), Ctrl+C ends ml dev at once (DuckDB's import can't
    take a KeyboardInterrupt); a run that ends without one puts the handlers back."""
    seen = []
    monkeypatch.setattr("metric_layer.devserver.serve", lambda *args, **kwargs: seen.append(signal.getsignal(signal.SIGINT)))
    from metric_layer.devserver import run

    before = signal.getsignal(signal.SIGINT)
    run(argparse.Namespace(projects=[str(fresh.root)], port=4000))
    assert seen[0] is not before and seen[0].__name__ == "end"
    assert signal.getsignal(signal.SIGINT) is before


def test_409_before_the_first_build(fresh):
    app = create_app(Workspace.for_project(fresh), project=fresh, port=4000)
    with TestClient(app, base_url=BASE) as client:
        assert client.get("/").status_code == 200
        info = client.get("/api/project").json()
        assert info["built"] is False and info["builtAt"] is None
        listing = client.get("/api/dashboards").json()["dashboards"]
        assert ("growth", "Growth overview", None) in [(d["name"], d["title"], d["error"]) for d in listing]
        assert all(d["error"] is None for d in listing)
        for answer in (client.get("/api/dashboards/growth"), client.post("/api/dashboards/growth/blocks/0", json={})):
            assert answer.status_code == 409
            assert answer.json()["code"] == "not_built" and answer.json()["error"] == "Not built yet. Run ml build."
        assert client.get("/api/dashboards/nope").status_code == 404  # unknown names are still 404


def test_422_for_values_and_files(project, tmp_path):
    folder = tmp_path / "dashboards"
    folder.mkdir()
    shutil.copy(project.dashboards / "growth.yml", folder)
    (folder / "old.yml").write_text("version: 1\ntitle: Old\nblocks:\n  - stat: revenue\n", encoding="utf-8")
    (folder / "broken.yml").write_text("version: 1\ntitle: [unclosed\n", encoding="utf-8")
    (folder / "latin.yml").write_bytes("version: 1\ntitle: Caf\u00e9\nblocks:\n  - stat: spend\n".encode("latin-1"))
    (folder / "folder.yml").mkdir()
    (folder / "baddate.yml").write_text("version: 1\ntitle: 2026-02-30\nblocks:\n  - stat: spend\n", encoding="utf-8")
    (folder / "badint.yml").write_text('version: 1\ntitle: !!int ""\n', encoding="utf-8")
    (folder / "badstamp.yml").write_text("version: 1\ntitle: !!timestamp hello\n", encoding="utf-8")
    (folder / "badbool.yml").write_text("version: 1\ntitle: !!bool maybe\n", encoding="utf-8")
    ws = Workspace(project.manifest, project.warehouse, FileStore(folder, "dashboards"), project.name)
    with TestClient(create_app(ws, port=4000), base_url=BASE) as client:
        listing = {d["name"]: d for d in client.get("/api/dashboards").json()["dashboards"]}
        assert listing["growth"]["error"] is None
        assert listing["old"]["error"] == {"message": "dashboards/old.yml, line 4\nNo metric named revenue.", "line": 4}
        assert listing["broken"]["title"] == "broken"
        assert listing["broken"]["error"]["message"].startswith("dashboards/broken.yml, line ")
        # A file that can't be read or built is listed with its problem (it never blanks the list), and
        # describe and a block say the same. Python's words for the date vary, and a YAML loader that
        # refuses tags says so on their line.
        fixed = {"latin": "dashboards/latin.yml, line 1\nThis file isn't UTF-8 text. Save it as UTF-8.",
                 "folder": "dashboards/folder.yml, line 1\nThis is a folder, not a file."}
        assert listing["baddate"]["error"]["message"].startswith(
            "dashboards/baddate.yml, line 2\nA value in this file can't be read (day ")  # the date's own line
        for name in ("latin", "folder", "baddate", "badint", "badstamp", "badbool"):
            error = listing[name]["error"]
            assert error and error["message"].startswith(f"dashboards/{name}.yml, line "), (name, error)
            if name in fixed:
                assert error == {"message": fixed[name], "line": 1}
            for answer in (client.get(f"/api/dashboards/{name}"), client.post(f"/api/dashboards/{name}/blocks/0", json={})):
                assert answer.status_code == 422, (name, answer.json())
                assert answer.json() | {"requestId": None} == {"error": error["message"], "code": "file_error",
                                                                "file": f"dashboards/{name}.yml", "line": error["line"],
                                                                "requestId": None}

        bad = client.get("/api/dashboards/old")
        assert bad.status_code == 422
        assert bad.json() | {"requestId": None} == {"error": "dashboards/old.yml, line 4\nNo metric named revenue.",
                                                    "code": "file_error", "file": "dashboards/old.yml", "line": 4,
                                                    "requestId": None}
        value = client.post("/api/dashboards/growth/blocks/0", json={"filters": {"brand__name": "{{ 7 * 7 }}"}})
        assert value.status_code == 422
        assert value.json()["code"] == "invalid_value"
        assert value.json()["error"] == "'{{ 7 * 7 }}' isn't a value of brand__name."


def test_a_build_that_cant_be_read_isnt_the_dashboards_fault(project, tmp_path):
    """A metrics file cut short (dbt writing it) or from another ml: 409, with the
    first line of why, never the file's text; the list still lists every dashboard."""
    text = project.manifest.read_text(encoding="utf-8")
    for body in (text[: len(text) // 2], "{}"):
        manifest = tmp_path / "semantic_manifest.json"
        manifest.write_text(body, encoding="utf-8")
        ws = Workspace(manifest, project.warehouse, FileStore(project.dashboards, "dashboards"), project.name)
        with TestClient(create_app(ws, port=4000), base_url=BASE) as client:
            for answer in (client.get("/api/dashboards/growth"), client.post("/api/dashboards/growth/blocks/0", json={})):
                assert answer.status_code == 409, answer.json()
                error = answer.json()["error"]
                assert answer.json()["code"] == "not_built" and "growth.yml" not in error
                assert error.startswith("The last build can't be read (") and error.endswith("). Run ml build.")
                assert len(error) < 200
            listing = client.get("/api/dashboards")
            assert listing.status_code == 200
            listed = [(d["name"], d["error"]) for d in listing.json()["dashboards"]]
            assert ("growth", None) in listed and all(error is None for _, error in listed)


def test_a_bug_loading_the_metrics_is_a_500(project, monkeypatch, capfd):
    ws = Workspace.for_project(project)

    def broken():
        raise ValueError("invalid literal for int() with base 10: 'x'")

    monkeypatch.setattr(ws, "engine", broken)
    with TestClient(create_app(ws, port=4000), base_url=BASE) as client:
        answer = client.get("/api/dashboards/growth")
        assert answer.status_code == 500 and answer.json()["code"] == "internal"
    assert "invalid literal for int()" in capfd.readouterr().err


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
                         ("GET", "/api/ranges"), ("GET", "/api/events"), ("POST", "/api/open"), ("GET", "/api/logs")]:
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
    endpoints = {(m, r.path): r.endpoint.__name__ for r in app.routes if isinstance(r, Route) for m in r.methods or ()}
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
    (copy / "notes.py").write_text("# changes nothing", encoding="utf-8")
    assert web.digest(copy) == web.asset_id()
    (copy / "ml.css").write_text((copy / "ml.css").read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert web.digest(copy) != web.asset_id()


def test_every_module_the_page_imports_exists():
    """No build step: each import is a file served from the folder, and every
    module named in contracts.md 5.2 item 21 is there."""
    for path in web.FOLDER.rglob("*.js"):
        for target in re.findall(r'from "(\.[^"]+)"', path.read_text(encoding="utf-8")):
            assert (path.parent / target).resolve().is_file(), f"{path.name} imports {target}"
    for name in ("ml.js", "router.js", "api.js", "dom.js", "format.js", "shell.js", "dashboard.js", "metrics.js",
                 "sql.js", "events.js", "mcp.js", "blocks/index.js", "controls/filters.js", "controls/dates.js"):
        assert (web.FOLDER / name).is_file(), name
    assert "export function mount(root, options" in (web.FOLDER / "ml.js").read_text(encoding="utf-8")
    assert "export function registerBlock(type, render" in (web.FOLDER / "blocks/index.js").read_text(encoding="utf-8")
    assert "export function renderMcpPage(root, ctx)" in (web.FOLDER / "mcp.js").read_text(encoding="utf-8")


def test_the_page_never_builds_html_from_text():
    for path in web.FOLDER.rglob("*.js"):
        text = re.sub(r"//.*", "", path.read_text(encoding="utf-8"))  # comments may name what the code avoids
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
    return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")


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
        assert f"  MCP         http://localhost:{port}/mcp\n" in out and "Ctrl+C stops." in out
        assert f"claude mcp add --transport http ml http://localhost:{port}/mcp" in out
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


def start_slow_ml_dev(project, port: int) -> subprocess.Popen:
    """ml dev whose dashboards list takes 30 seconds, like a long query."""
    code = textwrap.dedent(f"""
        import argparse, sys, time
        from metric_layer import workspace
        def slow(self):
            time.sleep(30)
            return []
        workspace.FileStore.names = slow
        from metric_layer.devserver import run
        try:
            run(argparse.Namespace(projects=[{str(project.root)!r}], port={port}))
        except KeyboardInterrupt:
            sys.exit(130)
    """)
    return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")


def ask_in_background(url: str) -> list:
    """GETs url in a thread; the list gets (status, JSON body) when it answers."""
    import threading

    answers: list = []

    def ask():
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                answers.append((response.status, json.load(response)))
        except urllib.error.HTTPError as error:
            answers.append((error.code, json.load(error)))
        except Exception as error:  # the connection closed: no answer
            answers.append((None, repr(error)))

    threading.Thread(target=ask, daemon=True).start()
    return answers


def test_ctrl_c_doesnt_wait_for_a_running_query(project):
    """2 seconds for the query, then the request gets a JSON answer and the
    process ends once uvicorn has stopped, without waiting for the query."""
    port = free_port()
    process = start_slow_ml_dev(project, port)
    try:
        wait_for(port, process)
        answers = ask_in_background(f"http://127.0.0.1:{port}/api/dashboards")
        time.sleep(0.5)
        began = time.monotonic()
        process.send_signal(signal.SIGINT)
        assert process.wait(timeout=15) == 130
        assert time.monotonic() - began < 6
        assert "Traceback" not in process.communicate()[1]
        for _ in range(50):
            if answers:
                break
            time.sleep(0.1)
        [(status, body)] = answers
        assert status == 500, body
        assert body["code"] == "internal" and body["error"].startswith("ml dev stopped before this finished.")
    finally:
        if process.poll() is None:
            process.kill()


@pytest.mark.parametrize("after", [0.3, 1.9, 2.05, 2.15])  # while uvicorn waits for the query, and as it stops
def test_a_second_ctrl_c_stops_at_once(project, after):
    port = free_port()
    process = start_slow_ml_dev(project, port)
    try:
        wait_for(port, process)
        ask_in_background(f"http://127.0.0.1:{port}/api/dashboards")
        time.sleep(0.5)
        process.send_signal(signal.SIGINT)
        time.sleep(after)
        began = time.monotonic()
        process.send_signal(signal.SIGINT)
        assert process.wait(timeout=15) == 130
        assert time.monotonic() - began < 1.5
        err = process.communicate()[1]
        assert "Traceback" not in err and "Exception ignored" not in err, err
    finally:
        if process.poll() is None:
            process.kill()


def test_the_ml_dev_command_stops_on_ctrl_c(project):
    """Through the command itself (cli.main), not only devserver.run."""
    port = free_port()
    code = textwrap.dedent(f"""
        import sys, time
        from metric_layer import workspace
        def slow(self):
            time.sleep(30)
            return []
        workspace.FileStore.names = slow
        from metric_layer.cli import main
        sys.exit(main(["dev", "--port", "{port}"]))
    """)
    process = subprocess.Popen([sys.executable, "-c", code], cwd=project.root, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        wait_for(port, process)
        answers = ask_in_background(f"http://127.0.0.1:{port}/api/dashboards")
        time.sleep(0.5)
        began = time.monotonic()
        process.send_signal(signal.SIGINT)
        assert process.wait(timeout=15) == 130
        assert time.monotonic() - began < 6
        assert "Traceback" not in process.communicate()[1]
        for _ in range(50):
            if answers:
                break
            time.sleep(0.1)
        assert answers and answers[0][0] == 500, answers
    finally:
        if process.poll() is None:
            process.kill()


def test_serve_as_a_library_leaves_the_process_alone(project):
    """Only ml dev itself (run) ends the process after Ctrl+C; a program that
    calls serve() and carries on isn't stopped 4 seconds later."""
    port = free_port()
    code = textwrap.dedent(f"""
        import sys, time
        from pathlib import Path
        from metric_layer.devserver import serve
        from metric_layer.project import load_project
        try:
            serve(load_project(Path({str(project.root)!r})), port={port})
        except KeyboardInterrupt:
            pass
        time.sleep(5)
        print("still here", flush=True)
    """)
    process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        wait_for(port, process)
        process.send_signal(signal.SIGINT)
        assert process.wait(timeout=20) == 0
        assert "still here" in process.communicate()[0]
    finally:
        if process.poll() is None:
            process.kill()


def test_a_bug_prints_one_traceback(project):
    """Starlette raises a route's error again after the 500, for uvicorn to log:
    ml dev printed it already, with the request."""
    port = free_port()
    code = textwrap.dedent(f"""
        import argparse, sys
        from starlette.routing import Route
        from metric_layer.devserver import mcp, run
        async def crash(request):
            raise RuntimeError("the tool fell over")
        mcp.routes = lambda ctx: [Route(ctx.api + "/mcp/call", crash, methods=["POST"])]
        try:
            run(argparse.Namespace(projects=[{str(project.root)!r}], port={port}))
        except KeyboardInterrupt:
            sys.exit(130)
    """)
    process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        wait_for(port, process)
        request = urllib.request.Request(f"http://127.0.0.1:{port}/api/mcp/call", data=b"{}", method="POST",
                                         headers={"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as answer:
            urllib.request.urlopen(request, timeout=10)
        assert answer.value.code == 500 and json.load(answer.value)["code"] == "internal"
        process.send_signal(signal.SIGINT)
        assert process.wait(timeout=15) == 130
        err = process.communicate()[1]
        assert err.count("Traceback") == 1 and "the tool fell over" in err, err
    finally:
        if process.poll() is None:
            process.kill()


def test_ml_dev_runs_the_devserver(monkeypatch):
    """server.py is gone (contracts.md 5.2 item 22): `ml dev` is devserver.run(args)."""
    assert not (Path(metric_layer.__file__).parent / "server.py").exists()
    calls = []
    monkeypatch.setattr("metric_layer.devserver.run", calls.append)
    from metric_layer.cli import main

    main(["dev", "--port", "4123", "--no-mcp"])
    [args] = calls
    assert args.port == 4123 and args.no_mcp is True


def failing(*errors: BaseException, group: bool = False):
    """A part's lifespan that fails to start: raising one error, or errors from
    the tasks of a task group (as the MCP SDK's session manager runs)."""
    @asynccontextmanager
    async def lifespan(ctx):
        if not group:
            raise errors[0]
        import anyio

        async def fail(error):
            raise error

        async with anyio.create_task_group() as tasks:
            for error in errors:
                tasks.start_soon(fail, error)
            await anyio.sleep(5)
        yield

    return lifespan


GENERIC = "ml dev couldn't start. The lines above say why."
FIXABLE = "dashboards/ can't be watched: too many files."


@pytest.mark.parametrize("lifespan, says, traceback", [
    (failing(RuntimeError("the watcher couldn't start")), GENERIC, True),
    (failing(ProjectError(FIXABLE)), FIXABLE, False),
    (failing(ProjectError(FIXABLE), group=True), FIXABLE, False),
    (failing(RuntimeError("the session manager fell over"), ProjectError(FIXABLE), group=True), GENERIC, True),
])
def test_a_part_that_fails_to_start_is_a_message(project, monkeypatch, capfd, lifespan, says, traceback):
    """A bug prints uvicorn's traceback, then a line; a ProjectError is itself the
    message, as everywhere in ml, with no traceback."""
    monkeypatch.setattr(events_module, "lifespan", lifespan)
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
    [raised] = outcome
    assert isinstance(raised, ProjectError) and str(raised) == says
    printed = capfd.readouterr().err
    assert ("Traceback" in printed) is traceback, printed
    assert ("Application startup failed" in printed) is traceback, printed


def test_a_clean_up_bug_during_a_failed_start_keeps_its_traceback(project, monkeypatch, capfd):
    """The watcher started, then the MCP endpoint failed with a ProjectError, then
    the watcher's clean-up hit a bug: the bug is what shows."""
    @asynccontextmanager
    async def watcher(ctx):
        try:
            yield
        finally:
            {}["missing"]

    monkeypatch.setattr(events_module, "lifespan", watcher)
    monkeypatch.setattr(mcp_module, "lifespan", failing(ProjectError(FIXABLE)))
    outcome = []

    def start():
        try:
            serve(project, port=free_port())
        except BaseException as error:
            outcome.append(error)

    import threading

    thread = threading.Thread(target=start, daemon=True)
    thread.start()
    thread.join(30)
    assert not thread.is_alive()
    [raised] = outcome
    assert str(raised) == GENERIC
    printed = capfd.readouterr().err
    assert "Traceback" in printed and "KeyError: 'missing'" in printed, printed


def test_run_reads_the_command_line(fresh, monkeypatch):
    calls = []
    monkeypatch.setattr("metric_layer.devserver.serve", lambda *args, **kwargs: calls.append((args, kwargs)))
    from metric_layer.devserver import run

    run(argparse.Namespace(projects=[str(fresh.root / "dashboards")], port=4123, open=True, target=None, bundle=None,
                           no_mcp=True))
    [(args, kwargs)] = calls
    assert args[0].root == fresh.root
    assert kwargs == {"port": 4123, "target": None, "open_browser": True, "bundle": None, "mcp": False,
                      "ends_process": True}
    monkeypatch.chdir(fresh.root)
    run(argparse.Namespace(port=4000))  # today's flags only: the project around the current folder
    assert calls[-1][0][0].root == fresh.root
    with pytest.raises(ProjectError, match="either a bundle or projects"):
        run(argparse.Namespace(projects=[str(fresh.root)], bundle="b", port=4000))
