"""Every writer's output passes `ml format --check` (contract Part 12, NEW-21.7;
track CC1).

Each writer writes a sample here, through the call its contract names, and the
written files are checked with `ml format --check`. A writer whose track hasn't
merged yet is skipped by name; at the package acceptance none may be skipped.
The writers' own tests call yamlformat.assert_formatted as well."""

from __future__ import annotations

import importlib
from types import ModuleType

import pytest

from metric_layer import yamlio
from metric_layer.yamlformat import format_paths


def merged(name: str, track: str) -> ModuleType:
    """The writer's module, or a skip that names it while its track hasn't merged."""
    try:
        module = importlib.import_module(f"metric_layer.{name}")
    except ModuleNotFoundError:
        pytest.skip(f"{name} ({track}) isn't merged yet")
    if getattr(module, "STUB", None):
        pytest.skip(f"{name} ({track}) isn't merged yet")
    return module


def assert_check_passes(root, paths) -> None:
    results = format_paths(root, [root / p for p in paths], check=True, diff=True)
    assert [(r.path, r.changes, r.error, r.diff) for r in results if r.changed or r.error] == []


def test_yamlio(project_copy):
    """The one YAML writer (CC1): an edit, a new key in its place and a moved block."""
    root = project_copy.root
    dashboard = root / "dashboards" / "growth.yml"
    data = yamlio.load(dashboard.read_text(encoding="utf-8"), "dashboards/growth.yml")
    yamlio.set_in(data, ["description"], "Gross adds and spend.", order=yamlio.KEY_ORDERS["dashboard"])
    yamlio.set_in(data, ["dates"], "last_30_days")
    yamlio.move_block(data["blocks"], 4, 0)
    dashboard.write_text(yamlio.dump(data), encoding="utf-8", newline="")
    metrics = root / "pipeline" / "models" / "metrics.yml"
    data = yamlio.load(metrics.read_text(encoding="utf-8"), "pipeline/models/metrics.yml")
    model = next(m for m in data["models"] if m.get("metrics"))
    yamlio.set_in(model["metrics"][0], ["description"], "A new description.", order=yamlio.KEY_ORDERS["dbt_metric"])
    metrics.write_text(yamlio.dump(data), encoding="utf-8", newline="")
    assert_check_passes(root, ["dashboards/growth.yml", "pipeline/models/metrics.yml"])


def test_relationships(project_copy):
    """D15's writer (PD6): a link written into dbt's YAML."""
    relationships = merged("relationships", "PD6")
    text = ("version: 2\nmodels:\n  - name: fct_orders\n    semantic_model: {enabled: true}\n    columns:\n"
            "      - name: order_id\n        entity: {type: primary, name: order}\n      - name: customer_id\n\n"
            "  - name: dim_customers\n    semantic_model: {enabled: true}\n    columns:\n      - name: customer_id\n")
    change = {"kind": "link", "from": {"model": "fct_orders", "column": "customer_id"},
              "to": {"model": "dim_customers", "column": "customer_id"}, "entity": "customer"}
    written = relationships.apply_to_text(text, change, "models")
    path = project_copy.root / "pipeline" / "models" / "orders.yml"
    path.write_text(written, encoding="utf-8", newline="")  # as ml writes it: Windows would make every \n a \r\n
    assert_check_passes(project_copy.root, ["pipeline/models/orders.yml"])


def test_layout_edit(project_copy):
    """The layout editor (XC-api): a new dashboard saved from the page."""
    layout_edit = merged("layout_edit", "XC-api")
    from metric_layer.workspace import Workspace

    workspace = Workspace.for_project(project_copy)
    try:
        layout_edit.create(workspace, {"name": "format_sample", "title": "Format sample", "description": None,
                                       "blocks": [{"line": "gross_adds", "by": "brand__name"}], "filters": None,
                                       "dates": {"default": "last_90_days"}, "grain": None, "perRow": 1})
    finally:
        workspace.close()
    assert_check_passes(project_copy.root, ["dashboards/format_sample.yml"])


def test_metric_settings(project_copy):
    """Metric settings (CC2): a format written locally."""
    metric_settings = merged("metric_settings", "CC2")
    from metric_layer.workspace import Workspace

    workspace = Workspace.for_project(project_copy)
    try:
        change = metric_settings.Change(metric="gross_adds", set={"format": "number", "decimals": 1})
        plan = metric_settings.plan_local(project_copy, workspace, [change])
        metric_settings.apply_local(project_copy, plan, {edit.path: edit.base_sha for edit in plan.edits})
    finally:
        workspace.close()
    assert_check_passes(project_copy.root, [edit.path for edit in plan.edits])


def test_generate(project_copy, monkeypatch):
    """Generate (CC5): staging models, semantic models and metrics from ingested tables."""
    merged("generate", "CC5")
    from metric_layer.cli import main

    monkeypatch.chdir(project_copy.root)
    before = {p for p in (project_copy.root / "pipeline").rglob("*.yml")}
    assert main(["generate", "models", "--all"]) == 0
    written = [p.relative_to(project_copy.root).as_posix() for p in (project_copy.root / "pipeline").rglob("*.yml")
               if p not in before]
    assert written
    assert_check_passes(project_copy.root, written)
