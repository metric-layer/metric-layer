"""Dimension pickers grouped by join path (contract Part 12, 12.2.7): the
dimensions every chosen metric shares, or any of them has, grouped Time first,
then by entity path, with entity keys and without row entities."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from metric_layer.devserver.app import create_app
from metric_layer.workspace import Workspace


@pytest.fixture(scope="module")
def ws(project):
    workspace = Workspace.for_project(project)
    yield workspace
    workspace.close()


def test_one_metric(ws):
    found = ws.engine().shared_dimensions(["gross_adds"])
    assert [(d.name, d.kind, d.path) for d in found] == [
        ("metric_time", "time", ()), ("fact__date", "time", ()),
        ("brand__name", "category", ("brand",)), ("brand", "entity", ("brand",)),
        ("channel__group_name", "category", ("channel",)), ("channel__name", "category", ("channel",)),
        ("channel", "entity", ("channel",)),
    ]
    labels = {d.name: d.label for d in found}
    assert labels["metric_time"] == "Date" and labels["brand"] == "Brand key" and labels["channel__group_name"] == "Channel group"
    assert all(d.metrics == ("gross_adds",) for d in found)
    assert next(d for d in found if d.name == "metric_time").base_grain == "day"


def test_only_what_every_metric_shares_or_any(ws):
    engine = ws.engine()
    shared = engine.shared_dimensions(["gross_adds", "predicted_gross_adds"])
    assert {d.kind for d in shared} <= {"time", "category", "entity"}
    assert not [d for d in shared if d.path and d.path[0] == "channel"]  # the prediction is by brand only
    assert {d.name for d in shared} >= {"metric_time", "brand__name", "brand"}
    either = engine.shared_dimensions(["gross_adds", "predicted_gross_adds"], mode="any")
    channel = next(d for d in either if d.name == "channel__name")
    assert channel.metrics == ("gross_adds",)
    brand = next(d for d in either if d.name == "brand__name")
    assert brand.metrics == ("gross_adds", "predicted_gross_adds")


def test_the_route(project, ws):
    with TestClient(create_app(ws, project=project, port=4000), base_url="http://127.0.0.1:4000") as client:
        answer = client.get("/api/dimensions?metrics=gross_adds,spend").json()
        assert answer["metrics"] == ["gross_adds", "spend"]
        assert [g["label"] for g in answer["groups"]] == ["Time", "Brand", "Channel"]
        time, brand, channel = answer["groups"]
        assert time["dimensions"][0] == {"name": "metric_time", "label": "Date", "kind": "time", "baseGrain": "day",
                                         "grains": ["day", "week", "month", "quarter", "year"]}
        assert brand == {"key": "brand", "label": "Brand", "path": ["brand"], "dimensions": [
            {"name": "brand__name", "label": "Brand", "kind": "category"},
            {"name": "brand", "label": "Brand key", "kind": "entity"}]}
        assert answer["counts"] == {"category": 3, "time": 2, "entity": 2}
        any_mode = client.get("/api/dimensions?metrics=gross_adds,predicted_gross_adds&mode=any").json()
        assert any("metrics" in d for g in any_mode["groups"] for d in g["dimensions"])
        assert client.get("/api/dimensions?metrics=gross_add").status_code == 404
        assert client.get("/api/dimensions").status_code == 400
        assert client.get("/api/dimensions?metrics=gross_adds&mode=some").status_code == 400
