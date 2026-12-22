"""Saved-query exports (contract Part 11, D30): the specs read from dbt's manifests,
the build step, ml export, GET /exports and the CSV download."""

from __future__ import annotations

from types import SimpleNamespace


def test_a_route_function_may_answer_with_a_response_of_its_own():
    """devserver/dashboards.py's endpoint sends a route function's own Starlette Response
    as it is, for a download that streams (GET /exports/{name}.csv, D30.3); any other
    answer is JSON, as before."""
    from starlette.applications import Starlette
    from starlette.responses import StreamingResponse
    from starlette.routing import Route as Path
    from starlette.testclient import TestClient

    from metric_layer.dashboard_api import BOTH, Route
    from metric_layer.devserver.dashboards import endpoint

    def download(ws, name: str):
        return StreamingResponse(iter([b"a,b\n", f"{name},2\n".encode()]), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})

    def answer(ws, name: str):
        return {"name": name}

    ctx = SimpleNamespace(workspace=None)
    app = Starlette(routes=[Path("/d/{name}", endpoint(ctx, Route("GET", "/d/{name}", download, BOTH, "explore"))),
                            Path("/j/{name}", endpoint(ctx, Route("GET", "/j/{name}", answer, BOTH)))])
    with TestClient(app) as client:
        got = client.get("/d/kpis")
        assert got.status_code == 200 and got.headers["content-type"] == "text/csv; charset=utf-8"
        assert got.headers["content-disposition"] == 'attachment; filename="kpis.csv"'
        assert got.text == "a,b\nkpis,2\n"
        got = client.get("/j/kpis")
        assert got.json() == {"name": "kpis"} and got.headers["cache-control"] == "no-store"
