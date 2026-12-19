"""Kept only so this branch's cli.py still starts `ml dev`: the server is now
devserver/ and the page's API dashboard_api.py. The package foundation's new
cli.py calls devserver.run(args), and this file is deleted when the two branches
meet (contracts.md 5.2 item 22)."""

from __future__ import annotations

from .project import Project


def serve(project: Project, port: int = 4000) -> None:
    from .devserver import serve as serve_dev

    serve_dev(project, port=port, ends_process=True)  # this is `ml dev` itself
