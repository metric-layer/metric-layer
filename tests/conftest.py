"""One sample project, built once and shared by every test file. Tests that
change files copy what they change, or put it back, so the others still see the
sample as `ml setup` made it."""

from __future__ import annotations

import pytest

from metric_layer.build import build
from metric_layer.project import load_project
from metric_layer.scaffold import create_project


@pytest.fixture(scope="session")
def project(tmp_path_factory):
    root = create_project(tmp_path_factory.mktemp("projects") / "demo")
    loaded = load_project(root)
    lines: list[str] = []
    build(loaded, say=lines.append)
    assert len(lines) == 3 and all("✓" in line for line in lines)
    return loaded
