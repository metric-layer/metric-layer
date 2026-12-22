"""`ml metrics` (track PD5+, where the catalog's search lives), `ml dashboards` and
`ml check` (track P5-rest)."""

from __future__ import annotations

from .files import ProjectError


def metrics(args) -> None:
    """`ml metrics [--search TEXT] [--tag TAG ...] [--featured] [--category NAME]
    [--kind KIND] [--format table|json] [--target NAME]`: the built metrics as the
    Metrics page lists them, ★ for featured ones, under their categories, or ranked
    with why each matched when searching (Part 11's D25, Part 12's NEW-5 and NEW-14)."""
    import json

    from . import catalog, extensions
    from .project import find_project
    from .workspace import Workspace

    extensions.load()
    project = find_project(fetch_parts=True)
    target = project.target(getattr(args, "target", None))
    workspace = Workspace.for_project(project, target, locked=True)
    try:
        listed = catalog.cli_metrics(workspace, search=getattr(args, "search", None), tags=getattr(args, "tag", None) or (),
                                     featured=bool(getattr(args, "featured", False)),
                                     category=getattr(args, "category", None), kind=getattr(args, "kind", None))
    finally:
        workspace.close()
    if getattr(args, "format", "table") == "json":
        print(json.dumps(listed, ensure_ascii=False, indent=2))
        return
    print()
    for line in catalog.cli_lines(listed):
        print(line)
    print()


def dashboards(args) -> None:
    """`ml dashboards [--format table|json]`."""
    raise ProjectError("ml dashboards isn't built yet in this branch.")


def check(args) -> None:
    """`ml check [--target NAME]`."""
    raise ProjectError("ml check isn't built yet in this branch.")
