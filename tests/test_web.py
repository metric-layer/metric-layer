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
import threading
import time
import urllib.error
import urllib.request
from contextlib import asynccontextmanager, contextmanager
from datetime import date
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
BLOCKS = 8  # the template's growth.yml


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
    # What ml dev really serves; MCP is P2's, Explore Part 12's XC (not built yet here).
    assert info["features"] == {"openFile": True, "events": True, "mcp": True, "logs": True, "changeColors": True,
                                "explore": False, "jobs": True, "exports": True}  # the template's build has an export


def test_dashboards_describe_and_every_block(client):
    listing = client.get("/api/dashboards").json()["dashboards"]
    assert {"channels", "growth"} <= {d["name"] for d in listing} and all(d["error"] is None for d in listing)
    growth = next(d for d in listing if d["name"] == "growth")
    assert growth.pop("description")  # a card of the Dashboards page says it
    assert growth == {"name": "growth", "title": "Growth overview", "file": "dashboards/growth.yml", "origin": "file",
                      "editable": True, "version": None, "kind": "blocks", "error": None}

    described = client.get("/api/dashboards/growth").json()
    assert described["title"] == "Growth overview" and described["file"] == "dashboards/growth.yml"
    assert described["dates"]["default"] == "last_90_days"
    assert described["dates"]["presets"][0] == {"phrase": "last_7_days", "label": "Last 7 days", "start": "2026-12-12",
                                                "end": "2026-12-18", "grains": ["day", "week"]}
    brands = next(f for f in described["filters"] if f["dimension"] == "brand__name")
    assert brands["label"] == "Brand" and brands["values"] == ["Aurora", "Bolt", "Comet", "Delta", "Ember"]
    assert [b["type"] for b in described["blocks"]] == ["stat", "stat", "stat", "stat", "line", "table", "bar", "footnote"]
    assert described["metrics"]["predicted_gross_adds"]["predicted"] is True

    for index in range(BLOCKS):
        answer = client.post(f"/api/dashboards/growth/blocks/{index}", json={"dates": "last_30_days"})
        assert answer.status_code == 200, answer.text
        assert answer.headers["cache-control"] == "no-store"
        assert {"type", "notes", "truncated", "rows", "ms", "queries"} <= set(answer.json())
    # Today's body, one value as a string, still works; so do lists, and "" or [] for All.
    one = client.post("/api/dashboards/growth/blocks/0", json={"dates": "all", "filters": {"brand__name": "Aurora"}}).json()
    two = client.post("/api/dashboards/growth/blocks/0", json={"dates": "all", "filters": {"brand__name": ["Aurora", "Bolt"]}}).json()
    every = client.post("/api/dashboards/growth/blocks/0", json={"dates": "all", "filters": {"brand__name": ""}}).json()
    none = client.post("/api/dashboards/growth/blocks/0", json={"dates": "all", "filters": {"brand__name": []}}).json()
    table = client.post("/api/dashboards/growth/blocks/5", json={"dates": "all"}).json()["rows"]
    by_brand = {r["brand__name"]: r["gross_adds"] for r in table}
    assert one["value"] == by_brand["Aurora"]
    assert two["value"] == by_brand["Aurora"] + by_brand["Bolt"]
    assert every["value"] == none["value"] == sum(by_brand.values())
    # No body at all means the file's defaults.
    assert client.post("/api/dashboards/growth/blocks/0").json()["range"]["phrase"] == "last_90_days"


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
        (b'{"dates": "last_30_dayz"}', '"last_30_dayz" isn\'t a date range'),
        (b'{"dates": 30}', "dates must be a date range"),
        (b'{"sort": "x"}', "Unknown setting sort in the request."),
        (b'{"grain": "year"}', "growth offers the grains day, week, month, not 'year'."),
        (b'{"compare": "yesterday"}', "compare is one of none, previous_period, previous_year"),
        (b'{"asOf": "0001-01-01"}', "asOf must be a date from 1900-01-01 to 2199-12-31"),
        (b'{"asOf": "9999-12-31", "dates": "next_14_days"}', "asOf must be a date from 1900-01-01"),
        (b'{"asOf": "18 Dec"}', "asOf must be a date like 2026-12-18"),
        (b'{"refresh": 5}', "refresh is true, false, or the person's window, like 6h."),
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

    # ROB-1: an asOf in the past ends a to-date range there, so later days don't count
    as_of = date(2026, 10, 1)
    moved = client.post("/api/dashboards/growth/blocks/0", json={"dates": "last_30_days", "asOf": as_of.isoformat()})
    engine = Engine(project.manifest, project.warehouse)
    expected = engine.query(["gross_adds"], [], start=as_of - timedelta(days=29), end=as_of)["gross_adds"].sum()
    assert moved.json()["value"] == expected
    assert moved.json()["range"] == {"phrase": "last_30_days", "label": "Last 30 days", "start": "2026-09-02",
                                     "end": "2026-10-01"}
    line = client.post("/api/dashboards/growth/blocks/4", json={"dates": "last_30_days", "asOf": as_of.isoformat()}).json()
    assert max(r["period"] for r in line["rows"] if r["gross_adds"] is not None) == "2026-10-01"
    version = client.post("/api/dashboards/growth/blocks/0", json={"version": 2})
    assert version.status_code == 404 and "has no version 2" in version.json()["error"]


def test_a_block_type_runs_through_the_registry(client, monkeypatch):
    seen = []

    def run(block_run):
        seen.append(block_run)
        return {"type": "custom", "notes": []}

    monkeypatch.setitem(dashboard_api.RUNS, "stat", run)
    answer = client.post("/api/dashboards/growth/blocks/0", json={"dates": "all", "filters": {"brand__name": "Aurora"}})
    assert {k: answer.json()[k] for k in ("type", "notes", "queries", "truncated")} == \
        {"type": "custom", "notes": [], "queries": [], "truncated": False}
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
    assert client.put("/api/dashboards", json={}).status_code == 405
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
        found = [(d["name"], d["title"], d["error"]) for d in listing]
        assert {("channels", "Channels and brands", None), ("growth", "Growth overview", None)} <= set(found)
        assert all(error is None for _, _, error in found)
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
        assert value.json()["error"] == "Values with {{ or {% can't be used as filters."  # before any query (12.2.5)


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
            found = [(d["name"], d["error"]) for d in listing.json()["dashboards"]]
            assert {("channels", None), ("growth", None)} <= set(found) and all(e is None for _, e in found)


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
    for method, path in [("GET", "/api/queries"),
                         ("POST", "/api/explore/block"), ("POST", "/api/explore/block/sql"), ("POST", "/api/dashboards"),
                         ("POST", "/api/dashboards/growth/layout"), ("GET", "/api/explores"),
                         ("GET", "/api/explores/x"), ("DELETE", "/api/explores/x"), ("POST", "/api/explores/recent"),
                         ("POST", "/api/explores"), ("PATCH", "/api/explores/x")]:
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
                                                                 "logs": False, "changeColors": True, "explore": False,
                                                                 "jobs": False, "exports": True}
        assert client.get("/api/events").status_code == 404
    # Rows with a function are served by it, not by a stub.
    app = create_app(ws, project=project, port=4000)
    endpoints = {(m, r.path): r.endpoint.__name__ for r in app.routes if isinstance(r, Route) for m in r.methods or ()}
    for row in ROUTES:
        if row.function is not None:
            assert endpoints[(row.method, "/api" + row.path)] == row.function.__name__, row
    # Every function row has the workspace first and the contract's arguments.
    for row in ROUTES:
        assert row.method in ("GET", "POST", "DELETE", "PATCH") and row.path.startswith("/")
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
        if "vendor" in path.relative_to(web.FOLDER).parts:  # third-party code the page vendors as it ships (ECharts)
            continue
        text = re.sub(r"//.*", "", path.read_text(encoding="utf-8"))  # comments may name what the code avoids
        for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            assert unsafe not in text, f"{path.name} uses {unsafe}"


# ---- ml dev itself ---------------------------------------------------------------------------


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# Ctrl+C reaches one process only on POSIX: Windows sends Ctrl+C to every process in the console and
# has no SIGINT to send to one. Windows' stop, Ctrl+Break, is tested in tests/test_windows.py.
posix_signals = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals; Windows' Ctrl+Break is in test_windows.py")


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
    return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")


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


@posix_signals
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
    return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")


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


@posix_signals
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


@pytest.mark.timed
@posix_signals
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


@posix_signals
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
                               stderr=subprocess.PIPE, encoding="utf-8")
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


@posix_signals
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
    process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
    try:
        wait_for(port, process)
        process.send_signal(signal.SIGINT)
        assert process.wait(timeout=20) == 0
        assert "still here" in process.communicate()[0]
    finally:
        if process.poll() is None:
            process.kill()


@posix_signals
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
    process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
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


# ---- the page API's routes and payloads (2.5.4) -------------------------------------------


def test_describe_and_blocks_have_the_contracts_shapes(client):
    described = client.get("/api/dashboards/growth").json()
    assert {"name", "title", "description", "file", "origin", "editable", "version", "kind", "today", "dataRange",
            "dates", "grain", "compare", "filters", "blocks", "metrics", "provenance"} <= set(described)
    assert described["grain"] == {"default": "day", "options": ["day", "week", "month"], "followed": True,
                                  "labels": {"day": "Day", "week": "Week", "month": "Month"}}
    assert described["compare"] == {"default": "previous_period", "options": ["none", "previous_period", "previous_year"]}
    assert described["dataRange"]["last"] == "2026-12-18"  # the build's data range (build.json)
    predicted = described["metrics"]["predicted_gross_adds"]
    assert predicted["forecast"] == {"heldOutFirst": "2026-12-05", "aheadFirst": "2026-12-19", "last": "2027-01-01"}
    assert (predicted["heldOutTrainedThrough"], predicted["trainedThrough"]) == ("2026-12-04", "2026-12-18")
    assert predicted["method"] == "weekday_average" and 0 <= predicted["heldOutError"] < 1
    stat = described["blocks"][0]
    assert stat["sparkline"] == {"grain": "week", "periods": 12} and stat["compare"] == "page"
    assert stat["summary"] == ("Gross adds, last 90 days (20 Sep – 18 Dec), compared with the previous 90 days "
                               "(22 Jun – 19 Sep).")
    assert described["blocks"][7]["type"] == "footnote" and described["provenance"].startswith("dashboards/growth.yml · ")

    answer = client.post("/api/dashboards/growth/blocks/0", json={}).json()
    assert answer["range"] == {"phrase": "last_90_days", "label": "Last 90 days", "start": "2026-09-20",
                               "end": "2026-12-18"}
    compare = answer["compare"]
    assert compare["how"] == "previous_period" and compare["label"] == "vs previous 90 days"
    assert compare["range"] == {"start": "2026-06-22", "end": "2026-09-19"}
    assert compare["change"] == pytest.approx((answer["value"] - compare["value"]) / abs(compare["value"]), abs=1e-6)
    assert [q["purpose"] for q in answer["queries"]] == ["rows", "compare", "sparkline"]
    assert all(isinstance(q["ms"], int) for q in answer["queries"]) and answer["rows"] == 1
    points = answer["sparkline"]["points"]
    assert len(points) == 12 and points[-1][0] == "2026-12-14"
    assert answer["sparkline"]["partial"] == {"2026-12-14": {"days": 5, "of": 7, "toDate": True}}


def test_stats_lines_and_tables_agree_through_the_api(client):
    """2.4.2 rule 7: for one range and filters, the stat equals the table's total;
    an additive stat equals its line's buckets at any grain; CPA is a ratio of
    totals. 5 Nov (a Thursday) to 9 Dec (a Wednesday) cuts weeks and months."""
    body = {"dates": "between_2026-11-05_2026-12-09", "compare": "none"}
    stat = client.post("/api/dashboards/growth/blocks/0", json=body).json()["value"]
    spend = client.post("/api/dashboards/growth/blocks/1", json=body).json()["value"]
    cpa = client.post("/api/dashboards/growth/blocks/2", json=body).json()["value"]
    table = client.post("/api/dashboards/growth/blocks/5", json=body).json()
    assert table["totals"]["gross_adds"] == stat and table["totals"]["spend"] == spend
    assert table["totals"]["cpa"] == pytest.approx(cpa) and cpa == pytest.approx(spend / stat)
    assert sum(r["gross_adds"] for r in table["rows"]) == stat
    for grain in ("day", "week", "month"):
        line = client.post("/api/dashboards/growth/blocks/4", json={**body, "grain": grain}).json()
        assert line["grain"] == grain
        assert sum(r["gross_adds"] or 0 for r in line["rows"]) == stat, grain
    week = client.post("/api/dashboards/growth/blocks/4", json={**body, "grain": "week"}).json()
    assert week["partial"]["2026-11-02"] == {"days": 4, "of": 7, "toDate": False}  # 5 – 8 Nov
    assert week["partial"]["2026-12-07"] == {"days": 3, "of": 7, "toDate": False}  # 7 – 9 Dec
    # a filter that applies to every block: the same agreement
    aurora = {**body, "filters": {"brand__name": ["Aurora"]}}
    one = client.post("/api/dashboards/growth/blocks/0", json=aurora).json()["value"]
    rows = client.post("/api/dashboards/growth/blocks/5", json=aurora).json()["rows"]
    assert [r["brand__name"] for r in rows] == ["Aurora"] and rows[0]["gross_adds"] == one


AHEAD = "last_10_weeks_and_next_14_days"  # a forecast shows only when the dates look ahead (test_look_ahead.py)


def test_predicted_metrics_see_ahead(client):
    stat = client.post("/api/dashboards/growth/blocks/3", json={"dates": AHEAD}).json()
    assert stat["range"]["phrase"] == "next_14_days" and stat["compare"] is None
    assert set(stat["forecast"]) == {"heldOutError", "heldOutTotalError", "method", "methodNote", "heldOutTrainedThrough",
                                     "trainedThrough"}
    line = client.post("/api/dashboards/growth/blocks/4", json={"dates": AHEAD}).json()
    assert line["range"]["queryEnd"] == "2027-01-01" and line["today"] == "2026-12-18"
    assert [s["key"] for s in line["series"]] == ["gross_adds", "predicted_gross_adds"]
    assert line["series"][1]["label"] == "Predicted" and line["series"][1]["predicted"] is True
    actual = [r["period"] for r in line["rows"] if r["gross_adds"] is not None]
    ahead = [r["period"] for r in line["rows"] if r["predicted_gross_adds"] is not None]
    assert actual[-1] == "2026-12-18" and ahead[-1] == "2027-01-01"  # actuals stop at today
    assert ahead[0] == "2026-12-05"  # and the forecast starts with the days it was tried on
    table = client.post("/api/dashboards/growth/blocks/5", json={"dates": AHEAD}).json()
    column = next(c for c in table["columns"] if c["key"] == "predicted_gross_adds")
    assert column["predicted"] is True and column["range"] == {"start": "2026-12-19", "end": "2027-01-01"}
    assert table["totals"]["predicted_gross_adds"] == pytest.approx(stat["value"])


def test_the_sql_view(client):
    answer = client.post("/api/dashboards/growth/blocks/0/sql", json={"dates": "last_30_days"}).json()
    assert [q["purpose"] for q in answer["queries"]] == ["rows", "compare", "sparkline"]
    rows = answer["queries"][0]
    assert rows["metrics"] == ["gross_adds"] and "select" in rows["sql"].lower()
    assert any("TimeDimension('metric_time', 'day')" in w for w in rows["request"]["where"])
    assert rows["plan"] is None


def test_values_metrics_dimensions_and_ranges(client):
    values = client.get("/api/values/brand__name?search=or").json()
    assert values == {"dimension": "brand__name", "label": "Brand", "values": ["Aurora"], "truncated": False,
                      "blank": False, "usable": {}}
    assert client.get("/api/values/brand").json()["values"][0] == "Aurora"  # an entity's keys
    assert client.get("/api/values/fact").status_code == 404  # it names single rows
    started = time.monotonic()
    assert client.get("/api/values/a" + "_" * 60 + "%21").status_code == 404  # SEC-1: fast, whatever the name
    assert time.monotonic() - started < 2
    assert client.get("/api/values/brand__name?limit=0").status_code == 400
    stats = client.get("/api/values/brand__name?stats=true")  # D13.4's statistics (PD2)
    assert stats.status_code == 200 and stats.json()["type"] == "text"

    metrics = client.get("/api/metrics").json()["metrics"]
    gross = next(m for m in metrics if m["name"] == "gross_adds")
    assert {"growth", "channels"} <= set(gross["dashboards"]) and gross["baseGrain"] == "day"
    assert {d["name"] for d in gross["dimensions"]} >= {"brand__name", "brand", "channel__group_name"}
    assert [m["name"] for m in client.get("/api/metrics?search=BILL").json()["metrics"]] == ["gross_billings"]
    cpa = client.get("/api/metrics/cpa").json()
    assert cpa["definition"]["type"] == "ratio" and (cpa["definition"]["numerator"], cpa["definition"]["denominator"]) == \
        ("spend", "gross_adds")
    assert cpa["model"]["semanticModel"] == "marketing" and "fct_marketing" in cpa["model"]["relation"]
    assert client.get("/api/metrics/cpaa").json()["suggestions"] == ["cpa"]
    spend = next(m for m in metrics if m["name"] == "spend")
    assert spend["good"] == "down"  # guessed from its name (Q-EC1)

    found = client.get("/api/ranges?phrase=last%2010%20weeks").json()
    assert found == {"phrase": "last_10_weeks", "label": "Last 10 weeks", "start": "2026-10-12", "end": "2026-12-18",
                     "days": 68, "describe": "Last 10 weeks · 12 Oct – 18 Dec",
                     "grains": ["day", "week", "month"]}
    assert client.get("/api/ranges?phrase=this_month&as_of=2027-03-31").json()["start"] == "2027-03-01"
    bad = client.get("/api/ranges?phrase=last%2030%20dayz")
    assert bad.status_code == 400 and bad.json()["suggestions"][0] == "last_30_days"


def test_explore(client):
    body = {"metrics": ["cpa", "gross_adds"], "by": ["brand__name"], "dates": "last_30_days"}
    found = client.post("/api/explore", json=body).json()
    assert found["columns"] == ["brand__name", "cpa", "gross_adds"] and len(found["rows"]) == 5
    assert found["range"]["phrase"] == "last_30_days" and found["summary"].startswith("CPA and gross adds by brand")
    ordered = client.post("/api/explore", json={**body, "orderBy": ["-gross_adds"], "limit": 2}).json()
    assert len(ordered["rows"]) == 2 and ordered["truncated"] is True
    adds = [row[ordered["columns"].index("gross_adds")] for row in ordered["rows"]]
    assert adds == sorted(adds, reverse=True)
    sql = client.post("/api/explore/sql", json=body).json()
    assert "select" in sql["queries"][0]["sql"].lower()
    assert client.post("/api/explore", json={"metrics": "nope"}).status_code == 422
    assert client.post("/api/explore", json={"metricz": ["cpa"]}).status_code == 400


def test_the_review_findings(client, project_copy):
    """The F0-web review: an as-of in the past ends to-date ranges there (ROB-1);
    dates at the ends of the calendar are 400s (SEC-4, ROB-5); All clears a pick
    the file no longer has; a title YAML reads as a date stays text (SEC-5)."""
    for as_of in ("0001-01-01", "9999-12-31", "1899-12-31"):
        answer = client.post("/api/dashboards/growth/blocks/0", json={"asOf": as_of})
        assert answer.status_code == 400 and answer.json()["code"] == "bad_request", as_of
    stale = client.post("/api/dashboards/growth/blocks/0", json={"filters": {"channel__name": ""}})
    assert stale.status_code == 200
    assert client.post("/api/dashboards/growth/blocks/0", json={"filters": {"channel__name": "Email"}}).status_code == 400
    (project_copy.dashboards / "dated.yml").write_text(
        "version: 2\ntitle: 2026-12-18\nblocks:\n  - stat: spend\n    label: 2026-12-18\n"
        "  - line: spend\n    title: .nan\n", encoding="utf-8")
    app = create_app(Workspace.for_project(project_copy), project=project_copy, port=4000)
    with TestClient(app, base_url=BASE) as copy:
        described = copy.get("/api/dashboards/dated")
        assert described.status_code == 200
        assert described.json()["blocks"][0]["label"] == "2026-12-18" and described.json()["title"] == "2026-12-18"


def test_frames_and_port_80(client, project):
    """SEC-2: no other site may frame ml dev's pages. SEC-3: on port 80 the
    browser's bare host works."""
    for answer in (client.get("/"), client.get("/api/project"), client.get("/assets/ml.js"),
                   client.get("/api/dashboards/nope")):
        assert answer.headers["content-security-policy"] == "frame-ancestors 'self'"
        assert answer.headers["x-frame-options"] == "SAMEORIGIN"
    app = create_app(Workspace.for_project(project), project=project, port=80)
    with TestClient(app, base_url="http://localhost") as plain:
        assert plain.get("/api/project").status_code == 200
        assert plain.post("/api/dashboards/growth/blocks/0", json={}, headers={"Origin": "http://localhost"}).status_code == 200
        assert plain.get("/api/project", headers={"Host": "evil.example"}).status_code == 421


def test_logs_keep_failed_requests_and_open_the_file(client, project, monkeypatch):
    bad = client.post("/api/dashboards/growth/blocks/0", json={"dates": "last 30 dayz"})
    logs = client.get("/api/logs").json()
    assert logs["project"] == project.name and logs["target"] == "local · duckdb"
    failed = logs["failedRequests"][-1]
    assert failed["requestId"] == bad.headers["x-request-id"] and failed["status"] == 400
    assert failed["body"] == {"dates": "last 30 dayz"} and failed["path"] == "/api/dashboards/growth/blocks/0"
    assert any("/api/dashboards/growth/blocks/0" in line for line in logs["lines"])

    from metric_layer.devserver import app as app_module

    opened = []
    monkeypatch.setattr(app_module, "_editor", lambda path: opened.append(path))
    answer = client.post("/api/open", json={"dashboard": "growth"}).json()
    assert answer["opened"] and opened == [project.dashboards / "growth.yml"]
    assert client.post("/api/open", json={"dashboard": "../ml"}).status_code == 404
    assert client.post("/api/open", json={"path": "/etc/passwd"}).status_code == 400

    def fails(path):
        raise app_module.OpenFailed(path)

    monkeypatch.setattr(app_module, "_editor", fails)
    failed_open = client.post("/api/open", json={"dashboard": "growth"})
    assert failed_open.status_code == 422 and failed_open.json()["error"] == "Couldn't open an editor."
    assert failed_open.json()["path"] == str(project.dashboards / "growth.yml")


def test_a_manifest_metricflow_refuses_never_blanks_the_list(project, tmp_path):
    """A metric named twice in the built metrics (the F0-web review's note): the
    list still lists every dashboard; describe says the build can't be read."""
    manifest = json.loads(project.manifest.read_text(encoding="utf-8"))
    manifest["metrics"].append(dict(manifest["metrics"][0]))
    copy = tmp_path / "semantic_manifest.json"
    copy.write_text(json.dumps(manifest), encoding="utf-8")
    ws = Workspace(copy, project.warehouse, FileStore(project.dashboards, "dashboards"), project.name)
    with TestClient(create_app(ws, port=4000), base_url=BASE) as client:
        listing = client.get("/api/dashboards")
        assert listing.status_code == 200 and {"growth", "channels"} <= {d["name"] for d in listing.json()["dashboards"]}
        described = client.get("/api/dashboards/growth")
        assert described.status_code == 409 and described.json()["error"].startswith("The last build can't be read (")


def test_a_warehouse_another_program_holds_is_a_409(project_copy):
    """ROB-2: DuckDB's lock held by another program, then let go."""
    code = ("import duckdb, sys, time; c = duckdb.connect(sys.argv[1]); print('ready', flush=True); "
            "sys.stdin.readline()")
    holder = subprocess.Popen([sys.executable, "-c", code, str(project_copy.warehouse)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, encoding="utf-8")
    try:
        assert holder.stdout.readline().strip() == "ready"
        ws = Workspace.for_project(project_copy)
        with TestClient(create_app(ws, project=project_copy, port=4000), base_url=BASE) as client:
            held = client.post("/api/dashboards/growth/blocks/0", json={})
            assert held.status_code == 409, held.json()
            assert held.json()["error"].startswith("The last build can't be read (")
            assert "Close the program using it, or run ml build." in held.json()["error"]
    finally:
        holder.stdin.write("\n")
        holder.stdin.flush()
        holder.wait(timeout=10)


def test_a_block_that_a_build_lands_under_runs_again(project, monkeypatch):
    """ROB-3: a build swapped in while a block ran: the block runs once more, so
    one answer never mixes two builds."""
    ws = Workspace.for_project(project)
    stamps = iter([1, 2, 2, 2])
    monkeypatch.setattr(dashboard_api, "_stamp", lambda ws: next(stamps))
    calls = []
    real = dashboard_api._execute
    monkeypatch.setattr(dashboard_api, "_execute", lambda run: calls.append(1) or real(run))
    dashboard_api.block(ws, "growth", 1, {})
    assert len(calls) == 2


def test_a_page_that_went_away_stops_its_block(project, monkeypatch):
    """ROB-4: the block stops before its next query once the page is gone."""
    import threading

    ws = Workspace.for_project(project)
    gone = threading.Event()
    gone.set()
    dashboard_api.CANCEL.event = gone
    try:
        with pytest.raises(dashboard_api.Gone):
            dashboard_api.block(ws, "growth", 0, {})
    finally:
        dashboard_api.CANCEL.event = None


def test_the_watcher_turns_changes_into_events(project, capsys):
    from metric_layer.devserver.app import Context

    ctx = Context(Workspace.for_project(project), project, project.name, 4000, "/api", "", True, False, True)
    hub = events_module.Hub(ctx)
    sent = []
    hub.send = lambda event, data: sent.append((event, data))
    before = events_module.snapshot(project.root)
    assert "dashboards/growth.yml" in before and "data/build.json" in before
    assert not any(p.startswith(("pipeline/target/", "data/warehouse")) for p in before)
    events_module.handle(ctx, hub, ["dashboards/growth.yml", "pipeline/models/fct_marketing.sql", "jobs.yml",
                                    "ml.yml", "pipeline/target/manifest.json"])
    kinds = [event for event, _ in sent]
    assert kinds == ["dashboard-changed", "needs-build", "needs-restart"]
    assert sent[0][1]["name"] == "growth" and sent[1][1] == {"paths": ["pipeline/models/fct_marketing.sql"],
                                                             "message": "pipeline/ changed. Run ml build to apply."}
    out = capsys.readouterr().out
    assert re.search(r"\d\d:\d\d:\d\d  dashboards/growth\.yml changed   reloaded", out)
    assert "pipeline/ changed   run ml build to apply" in out and "jobs.yml changed   ml jobs lists them" in out
    sent.clear()
    events_module.handle(ctx, hub, ["data/build.json", "data/raw.duckdb"])
    assert [event for event, _ in sent] == ["built"] and hub.pending is None
    assert events_module.changes({"a": (1, 1), "b": (1, 1)}, {"a": (2, 1), "c": (1, 1)}) == ["a", "b", "c"]
    seen = []
    events_module.register_watch("formats.yml", lambda path, c: seen.append(path) or "catalog-changed")
    try:
        sent.clear()
        events_module.handle(ctx, hub, ["formats.yml"])
        assert seen == ["formats.yml"] and sent[0][0] == "catalog-changed"
    finally:
        events_module.WATCHES.pop()


@contextmanager
def events_stream(project):
    """GET /api/events, open, from uvicorn as `ml dev` runs it. Not Starlette's TestClient: before
    Starlette 1.0 it returns an answer only once it has ended, and this one never ends."""
    import httpx
    import uvicorn

    port = free_port()
    app = create_app(Workspace.for_project(project), project=project, port=port)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on",
                                           timeout_graceful_shutdown=1))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(600):
            if server.started:
                break
            time.sleep(0.05)
        with httpx.stream("GET", f"http://127.0.0.1:{port}/api/events", timeout=30, trust_env=False) as stream:
            yield stream
    finally:
        server.should_exit = True
        thread.join(15)


def test_the_events_stream_says_hello(project):
    with events_stream(project) as stream:
        assert stream.headers["content-type"].startswith("text/event-stream")
        lines = stream.iter_lines()
        assert next(lines) == "event: hello"
        assert json.loads(next(lines)[len("data: "):])["builtAt"]
        events_module.publish("mcp-call", {"tool": "list_metrics"}, project=project.name)
        assert next(lines) == ""
        assert next(lines) == "event: mcp-call"


def test_publish_refuses_what_the_stream_couldnt_write(project):
    """The stream writes UTF-8 JSON (ensure_ascii=False), so publish checks the same way: a lone
    surrogate passes json.dumps but can't be written, and is refused where it is published,
    before any page gets it. Text that isn't ASCII still goes through as it is."""
    with events_stream(project) as stream:
        lines = stream.iter_lines()
        assert next(lines) == "event: hello"
        next(lines)
        for bad in ({"tool": "get\ud800"}, {"get\udfff": 1}, {"calls": [{"error": "No tool named \udc80."}]}):
            with pytest.raises(UnicodeEncodeError):
                events_module.publish("mcp-call", bad, project=project.name)
        events_module.publish("mcp-call", {"tool": "naïve ✓"}, project=project.name)
        assert [next(lines), next(lines)] == ["", "event: mcp-call"]
        assert json.loads(next(lines)[len("data: "):]) == {"tool": "naïve ✓"}


def test_ml_query_matches_the_pages_line(project, monkeypatch, capsys):
    """6.5's done-when: `ml query gross_adds --dates last_10_weeks --grain week`
    gives the page's line."""
    monkeypatch.chdir(project.root)
    from metric_layer.cli import main

    assert main(["query", "gross_adds", "--dates", "last_10_weeks", "--grain", "week", "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    ws = Workspace.for_project(project)
    line = dashboard_api.block(ws, "growth", 4, {"dates": "last_10_weeks", "grain": "week"})
    page = {r["period"]: r["gross_adds"] for r in line["rows"] if r["gross_adds"] is not None}
    assert {r["metric_time__week"]: r["gross_adds"] for r in data["rows"]} == page
    assert data["summary"] == "Gross adds, weekly, last 10 weeks (12 Oct – 18 Dec)."


def test_every_option_runs(project_copy):
    """tests/fixtures/dashboards/every_option.yml: every block type and option of
    2.4.5 and 12.2.2 parses, passes the checks and answers through the page API."""
    fixture = Path(__file__).parent / "fixtures" / "dashboards" / "every_option.yml"
    shutil.copy(fixture, project_copy.dashboards / "every_option.yml")
    ws = Workspace.for_project(project_copy)
    described = dashboard_api.describe(ws, "every_option")
    assert len(described["blocks"]) == 20
    types = set()
    for block in described["blocks"]:
        answer = dashboard_api.block(ws, "every_option", block["index"], {})
        sql = dashboard_api.block_sql(ws, "every_option", block["index"], {})
        types.add(answer["type"])
        assert answer["type"] == block["type"] and isinstance(answer["notes"], list), block
        assert json.dumps(answer) and (block["type"] == "footnote" or sql["queries"]), block
    assert types == {"stat", "line", "area", "column", "table", "bar", "footnote"}


@pytest.mark.parametrize("value", ['x{{ "\\x27" }} or 1=1 --', '{{ "%c" % 39 }}', "{# c #}", "{% raw %}x{% endraw %}"])
def test_template_text_in_a_pick_is_refused(client, value, capsys, project, monkeypatch):
    """Part 11's rule 22 in 2.4.4's writer: a pick holding a template delimiter is
    a 422, never filter text; the same through ml query --filter."""
    answer = client.post("/api/dashboards/growth/blocks/0", json={"filters": {"brand__name": [value]}})
    assert answer.status_code == 422 and answer.json()["code"] == "invalid_value"
    from metric_layer.cli import main

    monkeypatch.chdir(project.root)
    assert main(["query", "gross_adds", "--filter", f"brand__name={value}"]) == 1
    capsys.readouterr()
    for safe in ("O'Brien", "50% off", "#1 brand"):  # quotes, percents and hashes are values like any other
        refused = client.post("/api/dashboards/growth/blocks/0", json={"filters": {"brand__name": [safe]}})
        assert refused.status_code == 422 and "isn't a value of" in refused.json()["error"]


def test_a_block_says_when_the_planner_split_it(weekly_project):
    """NEW-22.3: a table of a daily and a weekly metric runs as two MetricFlow
    requests, joined; the block says so and why."""
    ws = Workspace.for_project(weekly_project)
    try:
        engine = ws.engine()
        weekly = next(n for n, m in engine.metrics.items() if m.base_grain == "week")
        (weekly_project.dashboards / "split.yml").write_text(
            f"version: 2\nblocks:\n  - table: [gross_adds, {weekly}]\n    by: brand__name\n    dates: previous_4_weeks\n"
            "  - table: [gross_adds, gross_adds_7d]\n    by: brand__name\n", encoding="utf-8")
        answer = dashboard_api.block(ws, "split", 0, {})
        label = engine.metrics[weekly].label
        assert answer["planner"] == {"requests": 2, "why": f"Gross adds is daily and {label} is weekly.",
                                     "joinOn": ["brand__name"]}
        running = dashboard_api.block(ws, "split", 1, {"dates": "last_30_days"})["planner"]
        assert running["requests"] == 2 and running["why"] == ("Gross adds, 7-day total adds up over time, "
                                                               "so it is read by day.")
        assert "planner" not in dashboard_api.block(ws, "growth", 1, {})
    finally:
        (weekly_project.dashboards / "split.yml").unlink(missing_ok=True)
        ws.close()


def test_which_way_is_good_says_when_it_was_guessed(project, monkeypatch):
    """12.2.8 with Q-EC1's answer: an admin's `good` wins and isn't marked; where
    nobody set it, ml guesses from the name and says so (goodGuessed, and guessed
    on a stat's direction); `neutral` turns a wrong guess off; a name with no
    listed word stays neutral; a predicted metric takes its metric's."""
    from dataclasses import replace

    ws = Workspace.for_project(project)
    engine = ws.engine()
    monkeypatch.setitem(engine.metrics, "gross_adds", replace(engine.metrics["gross_adds"], meta={"good": "down"}))
    monkeypatch.setitem(engine.metrics, "gross_billings", replace(engine.metrics["gross_billings"],
                                                                  meta={"good": "neutral"}))
    described = dashboard_api.describe(ws, "growth")["metrics"]
    assert described["gross_adds"]["good"] == "down" and "goodGuessed" not in described["gross_adds"]  # set wins
    assert described["predicted_gross_adds"]["good"] == "down" and "goodGuessed" not in described["predicted_gross_adds"]
    assert described["spend"]["good"] == "down" and described["spend"]["goodGuessed"] is True  # guessed
    listed = {m["name"]: m for m in dashboard_api.metrics(ws)["metrics"]}
    assert listed["channel_count"]["good"] is None and "goodGuessed" not in listed["channel_count"]  # no listed word
    assert listed["gross_billings"]["good"] is None and "goodGuessed" not in listed["gross_billings"]  # neutral
    detail = dashboard_api.metric(ws, "cpa")
    assert detail["good"] == "down" and detail["goodGuessed"] is True
    spend = dashboard_api.block(ws, "growth", 1, {"dates": "last_30_days"})["compare"]
    assert spend["direction"] in ("better", "worse") and spend["guessed"] is True
    adds = dashboard_api.block(ws, "growth", 0, {"dates": "last_30_days"})["compare"]
    assert adds["direction"] in ("better", "worse") and "guessed" not in adds
    for name, good in (("revenue_churn", "down"), ("cost_per_user", "down"), ("net_revenue", "up"),
                       ("conversions", "up"), ("exchange_rate", None), ("refund_rate", "down"), ("gross_adds", "up")):
        assert dashboard_api.guess_good(name) == good, name
    assert dashboard_api.project_info(ws)["features"]["changeColors"] is True
    assert dashboard_api.project_info(ws, features={"changeColors": False})["features"]["changeColors"] is False


# ---- the P1-api review's findings (one test each, F2 to F14) ---------------------------------


def test_f2_a_weekly_prediction_shows_whole_weeks_ahead(weekly_project):
    ws = Workspace.for_project(weekly_project)
    try:
        engine = ws.engine()
        weekly = next(n for n, m in engine.metrics.items() if m.base_grain == "week" and m.predicted)
        (weekly_project.dashboards / "ahead.yml").write_text(
            f"version: 2\nblocks:\n  - stat: {weekly}\n  - table: [{weekly}]\n    by: brand__name\n", encoding="utf-8")
        dates = {"dates": "last_90_days_and_next_12_weeks"}
        stat = dashboard_api.block(ws, "ahead", 0, dates)
        assert stat["range"]["start"] == "2026-12-21"  # the Monday after today, not the held-out week of 14 Dec
        end = date.fromisoformat(stat["range"]["end"])
        assert end.weekday() == 6  # a whole week
        ahead = engine.query([weekly], [], start=date(2026, 12, 21), end=end)[weekly].iloc[0]
        assert stat["value"] == pytest.approx(ahead)
        cut = dashboard_api.block(ws, "ahead", 0, {"dates": "last_90_days_and_next_12_days"})["range"]
        assert cut["end"] == "2026-12-27"  # dates that end on Wednesday 30 Dec: the whole weeks before it
        table = dashboard_api.block(ws, "ahead", 1, dates)
        assert table["totals"][weekly] == pytest.approx(ahead)
        assert next(c for c in table["columns"] if c["key"] == weekly)["range"] == {"start": "2026-12-21",
                                                                                   "end": end.isoformat()}
    finally:
        (weekly_project.dashboards / "ahead.yml").unlink(missing_ok=True)
        ws.close()


def test_f3_ml_query_as_of_ends_actuals_there(project, monkeypatch, capsys):
    from metric_layer.cli import main

    monkeypatch.chdir(project.root)
    ws = Workspace.for_project(project)
    page = dashboard_api.block(ws, "growth", 0, {"dates": "all", "asOf": "2026-10-01"})["value"]
    for args in (["--dates", "all", "--as-of", "2026-10-01"], ["--as-of", "2026-10-01"]):
        assert main(["query", "gross_adds", *args, "--format", "json"]) == 0
        assert json.loads(capsys.readouterr().out)["rows"][0]["gross_adds"] == page


def test_f4_f5_explore_refuses_what_it_cant_apply(client):
    tree = {"all": [{"dimension": "brand__name", "op": "in", "values": ["Aurora"]}]}
    applied = client.post("/api/explore", json={"metrics": ["gross_adds"], "where": tree})
    assert applied.status_code == 200  # D13.3: the explorer's Advanced builder sends trees (PD2)
    body = {"metrics": ["gross_adds", "predicted_gross_adds"], "filters": {"channel__group_name": ["Social"]}}
    for extra in ({}, {"orderBy": ["-gross_adds"]}):
        answer = client.post("/api/explore", json={**body, **extra})
        assert answer.status_code == 422, extra
        assert "Query predicted_gross_adds on its own, without that filter." in answer.json()["error"]


def test_f6_operators_wait_for_the_filters_module(client, project_copy):
    picked = client.post("/api/dashboards/growth/blocks/0", json={"filters": {"brand__name": {"op": "not_in",
                                                                                              "values": ["Aurora"]}}})
    assert picked.status_code == 200  # D13's operators, written by PD2's filters module
    odd = client.post("/api/dashboards/growth/blocks/0", json={"filters": {"brand__name": {"Aurora": 1}}})
    assert odd.status_code == 400
    (project_copy.dashboards / "blank.yml").write_text(
        "version: 2\nfilters:\n  - dimension: brand__name\n    default: [Aurora]\n    blank: true\n"
        "blocks:\n  - stat: spend\n", encoding="utf-8")
    ws = Workspace.for_project(project_copy)
    listed = {d["name"]: d for d in dashboard_api.list_dashboards(ws)["dashboards"]}
    assert listed["blank"]["error"] is None  # blank: true, written by PD2's filters module (12.2.5)


def test_f7_partial_flags_follow_the_actuals_then_the_forecast(client):
    line = client.post("/api/dashboards/growth/blocks/4", json={"dates": "last_10_weeks", "grain": "week"}).json()
    assert line["partial"]["2026-12-14"] == {"days": 5, "of": 7, "toDate": True}  # 2.5.4's example
    ahead = client.post("/api/dashboards/growth/blocks/4", json={"dates": AHEAD, "grain": "week"}).json()
    assert ahead["partial"] == line["partial"]  # the forecast's own periods are whole ones
    past = client.post("/api/dashboards/growth/blocks/4",
                       json={"dates": "all", "asOf": "2026-10-31", "grain": "week"}).json()
    assert past["partial"]["2026-10-26"] == {"days": 6, "of": 7, "toDate": True}
    assert "2026-12-14" not in past["partial"]


def test_f8_a_build_landing_mid_block_reruns_it_without_a_data_stamp(project, monkeypatch):
    """ROB-3 on a workspace with no data stamp of its own: the built metrics' time
    and the warehouse's stamp say a build landed, and the block runs once more."""
    from types import SimpleNamespace

    ws = Workspace.for_project(project)
    bare = SimpleNamespace(manifest=ws.manifest, warehouse=ws.warehouse)  # a workspace without a stamp of its own
    assert dashboard_api._stamp(bare) == (ws.manifest.stat().st_mtime_ns, ws.warehouse.stamp())
    stamps = iter(["old", "new", "new", "new"])
    monkeypatch.setattr(dashboard_api, "_stamp", lambda ws: next(stamps))
    calls = []
    real = dashboard_api._execute
    monkeypatch.setattr(dashboard_api, "_execute", lambda run: calls.append(1) or real(run))
    dashboard_api.block(ws, "growth", 1, {})
    assert len(calls) == 2


def test_f9_nan_and_infinity_are_not_json(client):
    for text in (b'{"dates": NaN}', b'{"dates": Infinity}', b'{"dates": -Infinity}'):
        answer = client.post("/api/dashboards/growth/blocks/0", content=text, headers={"Content-Type": "application/json"})
        assert answer.status_code == 400 and answer.json()["error"] == "The body isn't JSON."
    assert client.get("/api/logs").status_code == 200


def test_f10_describe_says_what_each_block_says(client):
    described = client.get("/api/dashboards/growth").json()["blocks"]
    assert "compared with" not in described[5]["summary"]  # only stats compare (2.4.3)
    block = client.post("/api/dashboards/growth/blocks/3", json={}).json()
    assert block["summary"] == described[3]["summary"]
    ahead = client.post("/api/dashboards/growth/blocks/3", json={"dates": AHEAD}).json()
    assert ahead["summary"].startswith("Predicted gross adds, next 14 days (19 Dec 2026 – 1 Jan 2027)")


def test_f11_a_version_one_line_split_by_a_dimension_reads_and_ignores_it(project_copy):
    (project_copy.dashboards / "old_line.yml").write_text(
        "version: 1\nblocks:\n  - line: [gross_adds, spend]\n    by: brand__name\n", encoding="utf-8")
    ws = Workspace.for_project(project_copy)
    answer = dashboard_api.block(ws, "old_line", 0, {})
    assert [s["key"] for s in answer["series"]] == ["gross_adds", "spend"]  # as version 1 showed it


def test_f12_a_predicted_stat_past_its_forecast(client):
    for request, says in (({"asOf": "2027-01-05", "dates": "last_30_days_and_next_7_days"}, "Predicted gross adds has no days ahead of"),
                          ({"asOf": "2199-12-31"}, "Predicted gross adds shows when the dates look ahead")):
        answer = client.post("/api/dashboards/growth/blocks/3", json=request)
        assert answer.status_code == 200, request
        found = answer.json()
        assert found["value"] is None and found["range"] == {"phrase": None, "label": "No days ahead", "start": None,
                                                              "end": None}
        assert found["notes"][0].startswith(says)


def test_f13_dates_in_a_file_that_cant_resolve_name_the_line(project_copy):
    (project_copy.dashboards / "far.yml").write_text(
        "version: 2\ndates:\n  default: last_30_days\n  presets: [last_999_years]\nblocks:\n  - stat: spend\n"
        "  - stat: gross_adds\n    dates: last_999_years\n", encoding="utf-8")
    app = create_app(Workspace.for_project(project_copy), project=project_copy, port=4000)
    with TestClient(app, base_url=BASE) as client:
        described = client.get("/api/dashboards/far")
        assert described.status_code == 422 and described.json()["line"] == 2
        pinned = client.post("/api/dashboards/far/blocks/1", json={})
        assert pinned.status_code == 422 and pinned.json()["code"] == "file_error" and pinned.json()["line"] == 7


def test_f14_the_sql_view_shows_every_query(client):
    table = client.post("/api/dashboards/growth/blocks/5/sql", json={}).json()["queries"]
    assert "sparkline" in [q["purpose"] for q in table]
    [weekly] = [c for c in client.post("/api/dashboards/growth/blocks/5", json={}).json()["columns"] if c["kind"] == "sparkline"]
    assert weekly["partial"] == {"2026-12-14": {"days": 5, "of": 7, "toDate": True}}  # as a stat's, so the page can leave it out
    purposes = {q["purpose"] for q in client.post("/api/dashboards/growth/blocks/6/sql", json={}).json()["queries"]}
    assert purposes <= {"rows", "compare", "totals", "sparkline", "forecast"}


def test_f1_an_entity_filter_works_on_every_block(client):
    """The review's F1: channels.yml filters by the brand entity (its values are
    brand keys); every block answers, and a key picks what the name picks."""
    for index in range(5):
        answer = client.post(f"/api/dashboards/channels/blocks/{index}", json={"filters": {"brand": ["Aurora"]}})
        assert answer.status_code == 200, (index, answer.json())
    by_key = client.post("/api/explore", json={"metrics": ["gross_adds"], "filters": {"brand": ["Aurora"]}}).json()
    by_name = client.post("/api/explore", json={"metrics": ["gross_adds"], "filters": {"brand__name": ["Aurora"]}}).json()
    assert by_key["rows"] == by_name["rows"]


# ---- what the page needs (P1-page's requests, 22 Dec) --------------------------------------------------


def test_a_reload_of_a_page_path_gets_the_page(client, project):
    """A browser's reload or deep link to /explore or a page a plugin registers
    (/jobs, /models/fct_marketing) gets index.html, as the listed paths do; /api,
    /assets, file names and requests that aren't a browser's keep their 404s."""
    browser = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
    for path in ("/explore", "/jobs", "/models/fct_marketing", "/dashboards/growth/extra", "/mcp"):
        page = client.get(path, headers=browser)
        assert page.status_code == 200 and page.headers["content-type"].startswith("text/html"), path
        assert '<script type="module" src="/assets/start.js">' in page.text
    assert client.head("/explore", headers=browser).status_code == 200
    for path in ("/api/nope", "/assets/nope.js", "/favicon.ico", "/robots.txt", "/api"):
        assert client.get(path, headers=browser).status_code == 404, path
    assert client.get("/api/nope", headers=browser).json()["code"] == "not_found"
    assert client.get("/explore").status_code == 404  # not a browser's navigation
    assert client.post("/explore", json={}).status_code == 404
    wrong = client.get("/api/dashboards/growth/blocks/0", headers=browser)  # a wrong method stays a 405
    assert wrong.status_code == 405 and wrong.headers["allow"] == "POST"
    off = create_app(Workspace.for_project(project), project=project, port=4000, mcp=False)
    with TestClient(off, base_url=BASE) as plain:
        assert plain.get("/mcp", headers=browser).status_code == 404  # no MCP endpoint, no MCP page
        assert plain.get("/explore", headers=browser).status_code == 200


def test_a_reload_under_one_of_several_projects(project, tmp_path):
    other = create_project(tmp_path / "other")
    app = create_app([Workspace.for_project(project), Workspace.for_project(load_project(other))],
                     project=[project, load_project(other)], port=4000)
    browser = {"Accept": "text/html"}
    with TestClient(app, base_url=BASE) as client:
        assert client.get(f"/p/{project.name}/explore", headers=browser).status_code == 200
        assert client.get("/p/other/jobs", headers=browser).status_code == 200
        assert client.get("/explore", headers=browser).status_code == 404  # outside every project's pages


def test_describe_has_what_the_page_reads(client):
    found = client.get("/api/dashboards/growth").json()
    assert found["grain"]["labels"] == {"day": "Day", "week": "Week", "month": "Month"}
    assert found["freshness"] == {"refresh": "1d", "valuesRefresh": "1mo", "fileRefresh": None,
                                  "fileValuesRefresh": None, "defaults": {"refresh": "1d", "valuesRefresh": "1mo"}}
    brand = found["filters"][0]
    assert brand["ops"] == (["in", "not_in", "is_null", "is_not_null"] if dashboard_api.operators_built() else ["in"])
    assert brand["exclude"] is False
    bar = next(b for b in found["blocks"] if b["type"] == "bar")
    assert bar["sublabel"] == "channel_count" and found["metrics"]["channel_count"]["label"] == "Channels"
    assert dashboard_api.grain_label("fiscal_quarter") == "Fiscal quarter" and dashboard_api.grain_label("hour") == "Hour"


def test_requests_carry_the_persons_windows(client):
    """The block request's refresh is true (run it now), false, or the person's
    window; /values takes the person's window for filter values (12.4.8)."""
    assert client.post("/api/dashboards/growth/blocks/0", json={"refresh": "6h"}).status_code == 200
    assert client.post("/api/dashboards/growth/blocks/0", json={"refresh": True}).status_code == 200
    for bad in (5, "", "x" * 21, ["6h"]):
        answer = client.post("/api/dashboards/growth/blocks/0", json={"refresh": bad})
        assert answer.status_code == 400 and "refresh is true, false, or the person's window" in answer.json()["error"]
    assert client.get("/api/values/brand__name", params={"refresh": "1h"}).status_code == 200
    assert client.get("/api/values/brand__name", params={"refresh": "x" * 21}).status_code == 400


def test_explore_answers_partial_periods_and_timings(client):
    found = client.post("/api/explore", json={"metrics": ["gross_adds"], "by": ["brand__name"], "grain": "week",
                                              "dates": "last_30_days"}).json()
    assert found["columns"][0] == "metric_time__week"
    assert found["partial"]["2026-11-16"] == {"days": 4, "of": 7, "toDate": False}
    assert found["partial"]["2026-12-14"]["toDate"] is True
    assert found["rowCount"] == len(found["rows"]) and isinstance(found["ms"], int)
    assert found["queries"] == [{"purpose": "rows", "ms": found["ms"]}] and "labels" not in found
    plain = client.post("/api/explore", json={"metrics": ["gross_adds"], "by": ["brand__name"]}).json()
    assert plain["partial"] == {} and plain["rowCount"] == 5
    ordered = client.post("/api/explore", json={"metrics": ["spend"], "by": ["brand__name"], "orderBy": ["-spend"],
                                                "limit": 2}).json()
    assert ordered["rowCount"] == 2 and ordered["queries"][0]["purpose"] == "rows"


SNOWFLAKE_TARGET = """
targets:
  prod:
    type: snowflake
    account: acme-analytics
    user: ML_BUILD_SVC
    role: ML_BUILDER
    warehouse: ML_WH
    database: ANALYTICS
    schema: ML_PROD
"""


def test_a_snowflake_target_says_where_it_reads(project_copy, capsys, monkeypatch):
    """2.1: ml dev and ml query print targets.describe(target, reader=True) for a
    Snowflake target (no connection: the line reads variables only)."""
    monkeypatch.setenv("SNOWFLAKE_SCHEMA", "ML_PR_7")
    ml = project_copy.root / "ml.yml"
    ml.write_text(ml.read_text(encoding="utf-8") + SNOWFLAKE_TARGET, encoding="utf-8")
    project = load_project(project_copy.root)
    prod = project.target("prod")
    line = "  Target prod · ANALYTICS.ML_PR_7 as ML_BUILD_SVC (schema from SNOWFLAKE_SCHEMA, the rest from ml.yml)"
    app = create_app(Workspace.for_project(project), project=project, port=4000, target=prod)  # a DuckDB build serves
    _print_start(app, 4000, None)
    assert line in capsys.readouterr().out.splitlines()
    plain = create_app(Workspace.for_project(project), project=project, port=4000)
    _print_start(plain, 4000, None)
    assert "Target" not in capsys.readouterr().out  # a DuckDB target prints no such line

    from metric_layer import cli, workspace

    def stop(*args, **kwargs):
        raise SystemExit(9)  # before any connection: the line comes first

    monkeypatch.setattr(workspace.Workspace, "for_project", stop)
    monkeypatch.chdir(project_copy.root)
    with pytest.raises(SystemExit):
        cli.main(["query", "gross_adds", "--target", "prod"])
    assert capsys.readouterr().err.splitlines()[0] == line


def test_the_second_colour_is_one_line():
    """The bookmark's colour is set once, on --second-base in ml.css: every shade of it, light and
    dark, is worked out from that line, so changing the colour is changing one value."""
    web = Path(dashboard_api.__file__).parent / "web"
    sheets = {path: path.read_text(encoding="utf-8") for path in web.rglob("*.css")}
    [value] = [found for text in sheets.values() for found in re.findall(r"--second-base:\s*(#[0-9a-f]{6});", text)]
    everything = "\n".join([*sheets.values(), *(p.read_text(encoding="utf-8") for p in web.rglob("*.js") if "vendor" not in p.parts)])
    assert everything.lower().count(value) == 1
    shades = re.findall(r"--second(?:-ink|-bg)?:\s*([^;]+);", everything)
    assert len(shades) == 9 and all("var(--second-base)" in shade for shade in shades)  # three shades, three theme blocks


def test_the_brands_colours_are_set_in_one_place():
    """The accent is two lines' worth of values at the top of ml.css, one for each theme, and colors.py's
    copy (which checks the colours a dashboard's file names) says the same. Data keeps its own colour:
    what a chart draws in when a block names none is the first series, never the accent."""
    from metric_layer import colors

    web = Path(dashboard_api.__file__).parent / "web"
    sheet = (web / "ml.css").read_text(encoding="utf-8")
    [light] = re.findall(r"--accent-light:\s*(#[0-9a-f]{6});", sheet)
    [dark] = re.findall(r"--accent-dark:\s*(#[0-9a-f]{6});", sheet)
    assert colors.TOKENS["accent"] == (light.upper(), dark.upper())
    everything = "\n".join(p.read_text(encoding="utf-8") for p in web.rglob("*") if p.suffix in (".css", ".js") and "vendor" not in p.parts)
    assert everything.lower().count(light) == 1 and everything.lower().count(dark) == 1
    assert re.findall(r"--chart-accent:\s*([^;]+);", sheet) == ["var(--series-1)"]
    for theme, hexes in (("light", light), ("dark", dark)):
        assert colors.contrast(hexes.upper(), colors.CARD[theme]) >= 4.5  # it is text too: a link
