"""The workspace and its dashboard stores (contract 2.7.4 and 2.7.5): values and
picks through bound SQL, the layered store the cloud uses, versions and who
saved, and stores written before versions existed."""

from __future__ import annotations

import pytest

from metric_layer.planner import filter_clause
from metric_layer.project import ProjectError
from metric_layer.workspace import (
    DashboardStore,
    DashboardVersion,
    FileStore,
    LayeredStore,
    SaveContext,
    VersionConflict,
    Workspace,
    read_text,
    write_text,
)


@pytest.fixture
def workspace(project):
    workspace = Workspace.for_project(project)
    yield workspace
    workspace.close()


def test_values_with_odd_characters(workspace, monkeypatch):
    real = {"50% off", "a{b}", "Au\\rora", "{{ 7 * 7 }}", "x{%y"}
    monkeypatch.setattr(workspace, "known", lambda name, picks: real)  # as if the warehouse held them
    assert workspace.where("gross_adds", {"brand__name": ["50% off", "a{b}"]}) == [
        "{{ Dimension('brand__name') }} in ('50% off', 'a{b}')"
    ]
    with pytest.raises(ProjectError, match="Values with a backslash can't be used as filters."):
        workspace.where("gross_adds", {"brand__name": ["Au\\rora"]})
    for value in ("{{ 7 * 7 }}", "x{%y"):  # literals.py's sentence (Part 12, 12.1.4 item 1)
        with pytest.raises(ProjectError, match=r"Values with \{\{ or \{% can't be used as filters\."):
            workspace.where("gross_adds", {"brand__name": [value]})


def test_every_dashboard_file_is_listed(tmp_path):
    folder = tmp_path / "dashboards"
    folder.mkdir()
    for name in ("Sales.yml", "Q4 Report.yml", "growth.yml", ".hidden.yml"):
        (folder / name).write_text("version: 1\n", encoding="utf-8", newline="\n")
    store = FileStore(folder)
    assert store.names() == ["Q4 Report", "Sales", "growth"] and store.read("Q4 Report") == "version: 1\n"
    with pytest.raises(ProjectError, match="can't be a dashboard file name"):
        store.write("Q4 Report", "version: 1\n")


def test_dashboards_in_folders_keep_the_name_of_their_file(tmp_path):
    folder = tmp_path / "dashboards"
    (folder / "marketing" / "paid").mkdir(parents=True)
    (folder / ".drafts").mkdir()
    for name in ("growth.yml", "marketing/reach.yml", "marketing/paid/ads.yml", ".drafts/mine.yml"):
        (folder / name).write_text("version: 1\n", encoding="utf-8", newline="\n")
    store = FileStore(folder)
    assert store.names() == ["ads", "growth", "reach"]
    assert store.where("ads") == "dashboards/marketing/paid/ads.yml"
    store.write("reach", "version: 2\n")  # saved where it is; a new one goes to the top
    store.write("sales", "version: 2\n")
    assert store.read("reach") == "version: 2\n" and not (folder / "reach.yml").exists()
    assert (folder / "sales.yml").exists()


def test_two_dashboards_of_one_name_are_refused(tmp_path):
    folder = tmp_path / "dashboards"
    (folder / "marketing").mkdir(parents=True)
    for name in ("reach.yml", "marketing/reach.yml"):
        (folder / name).write_text("version: 1\n", encoding="utf-8", newline="\n")
    store = FileStore(folder)
    said = r"dashboards/reach\.yml and dashboards/marketing/reach\.yml have the same name"
    assert store.names() == ["reach"]
    for refused in (lambda: store.paths(strict=True), lambda: store.read("reach"), lambda: store.write("reach", "version: 2\n")):
        with pytest.raises(ProjectError, match=said):
            refused()


def test_values_are_searched_in_the_warehouse(workspace):
    assert workspace.values("brand__name") == ["Aurora", "Bolt", "Comet", "Delta", "Ember"]
    assert workspace.values("brand__name", search="o") == ["Aurora", "Bolt", "Comet"]  # case-insensitive
    assert workspace.values("brand__name", limit=2) == ["Aurora", "Bolt"]
    assert workspace.values("brand__name", search="%") == []  # a search is text, never a pattern
    assert workspace.values("brand__name", search="_") == []
    with pytest.raises(ProjectError, match="isn't a dimension name"):
        workspace.values("brand__name') }} {{ x")


def test_picks_are_checked_with_one_bound_query(workspace):
    assert workspace.where("gross_adds", {"brand__name": ["Aurora", "Bolt"]}) == [
        "{{ Dimension('brand__name') }} in ('Aurora', 'Bolt')"
    ]
    with pytest.raises(ProjectError, match="'Nobody' isn't a value of brand__name"):
        workspace.where("gross_adds", {"brand__name": ["Aurora", "Nobody"]})
    with pytest.raises(ProjectError, match="Values with a backslash can't be used as filters."):
        workspace.where("gross_adds", {"brand__name": ["Au\\rora"]})  # refused before any query (12.2.5)
    with pytest.raises(ProjectError, match="Pick at most 200 values of brand__name; 201 were picked"):
        workspace.where("gross_adds", {"brand__name": [f"b{i}" for i in range(201)]})
    with pytest.raises(ProjectError, match=r"Values with \{\{ or \{% can't be used as filters\."):
        filter_clause("brand__name", ["{{ 7 * 7 }}"])


class Versioned(DashboardStore):
    """What the cloud's database store does, in a dict: every save is a version."""

    def __init__(self):
        self.saved: dict[str, list[tuple[str, DashboardVersion]]] = {}

    def names(self):
        return sorted(self.saved)

    def read(self, name, version=None):
        history = self.saved.get(name)
        if not history:
            return None
        return history[-1][0] if version is None else history[version - 1][0]

    def write(self, name, text, context=None):
        context = context or SaveContext()
        history = self.saved.setdefault(name, [])
        if context.base_version is not None and context.base_version != len(history):
            raise VersionConflict(len(history))
        saved = DashboardVersion(len(history) + 1, "2026-12-18T19:40:12+00:00", context.author, context.source, context.message)
        history.append((text, saved))
        return saved

    def versions(self, name):
        return [v for _, v in reversed(self.saved.get(name, []))]


class Old(DashboardStore):
    """A store written before versions: read and write take no more than they did."""

    def __init__(self):
        self.saved = {}

    def names(self):
        return sorted(self.saved)

    def read(self, name):
        return self.saved.get(name)

    def write(self, name, text):
        self.saved[name] = text


def test_the_layered_store(tmp_path):
    repo = FileStore(tmp_path / "dashboards", label="dashboards", read_only=True, origin="repo")
    (tmp_path / "dashboards").mkdir()
    (tmp_path / "dashboards" / "growth.yml").write_text("version: 1\n", encoding="utf-8", newline="\n")
    cloud = Versioned()
    store = LayeredStore(repo, cloud)
    saved = write_text(store, "spend", "version: 1\ntitle: Spend\n", SaveContext(author="ana@acme.com", source="ai", message="first"))
    assert saved.version == 1 and saved.author == "ana@acme.com"
    write_text(store, "spend", "version: 1\ntitle: Spend 2\n", SaveContext(source="web", base_version=1))
    with pytest.raises(VersionConflict) as conflict:
        write_text(store, "spend", "version: 1\n", SaveContext(base_version=1))
    assert conflict.value.current == 2 and "Someone saved version 2 while you were editing" in str(conflict.value)
    assert store.names() == ["growth", "spend"]
    assert read_text(store, "spend", 1) == "version: 1\ntitle: Spend\n"
    assert [v.version for v in store.versions("spend")] == [2, 1]
    assert store.info("growth").origin == "repo" and not store.info("growth").editable
    with pytest.raises(ProjectError, match=r"^growth comes from the repo \(dashboards/growth\.yml\), so it can't be changed here\. "
                                           r"Save it under another name, like growth_copy, or change the file in the repo\.$"):
        store.write("growth", "version: 1\n")
    cloud.write("growth", "version: 1\ntitle: Shadow\n")
    assert store.read("growth") == "version: 1\n"  # the repo wins
    with pytest.raises(ProjectError, match="has no saved versions"):
        read_text(store, "growth", 1)


def test_stores_from_before_versions_keep_working(project):
    store = Old()
    write_text(store, "spend", "version: 1\nblocks:\n  - stat: spend\n", SaveContext(source="mcp"))
    workspace = Workspace(project.manifest, project.warehouse, store, project.name)
    assert workspace.dashboard("spend").blocks[0].metrics == ["spend"]
    other = workspace.with_store(FileStore(project.dashboards))
    assert other.engine() is workspace.engine() and other.dashboard("growth").title == "Growth overview"
    workspace.close()


def test_build_info_and_today(workspace, ml_today):
    assert workspace.build_info()["today"] == "2026-12-18"
    assert workspace.today() == ml_today
    from datetime import date

    assert workspace.today(date(2026, 6, 30)) == date(2026, 6, 30)
