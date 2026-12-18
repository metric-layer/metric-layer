"""`ml dev`: serves the dashboards on localhost.

The page asks for one block at a time, by dashboard name and block number, with
the filter values people picked. The server reads the block from the file itself,
so the browser never sends metric names or SQL. It only picks values, and each
value must be one the warehouse actually holds: the checks are the same ones the
AI tools use, in tools.py.

Dashboard files are read on every request, so saving a file and refreshing the
page shows the change. The metrics reload when `ml build` writes new ones.
"""

from __future__ import annotations

import json
import traceback
from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .dashboards import DATE_PRESETS, Dashboard, date_range
from .engine import Engine
from .project import Project, ProjectError
from .tools import Workspace

WEB = Path(__file__).parent / "web"
STATIC = {"/": "index.html", "/app.js": "app.js", "/app.css": "app.css"}
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}


class App:
    def __init__(self, project: Project):
        self.project = project
        self.workspace = Workspace.for_project(project)

    def engine(self) -> Engine:
        return self.workspace.engine()

    def dashboard(self, name: str) -> Dashboard:
        return self.workspace.dashboard(name)

    def listing(self) -> list[dict]:
        return [{"name": d.name, "title": d.title} for d in self.workspace.dashboards()]

    def describe(self, name: str) -> dict:
        dashboard, engine = self.dashboard(name), self.engine()
        used = {m for b in dashboard.blocks for m in b.metrics}
        return {
            "project": self.project.name,
            "name": dashboard.name,
            "title": dashboard.title,
            "file": dashboard.file,
            "dates": dashboard.dates,
            "datePresets": [p for p in DATE_PRESETS if p != "next_14_days"],
            "today": date.today().isoformat(),
            "filters": [
                {"name": f, "label": engine.dimension_label(f), "values": self.workspace.values(f)}
                for f in dashboard.filters
            ],
            "blocks": [
                {"type": b.type, "metrics": b.metrics, "title": b.title, "label": b.label, "by": b.by,
                 "byLabel": engine.dimension_label(b.by) if b.by else None, "grain": b.grain, "dates": b.dates}
                for b in dashboard.blocks
            ],
            "metrics": {
                m: {"label": engine.metrics[m].label, "format": engine.metrics[m].format,
                    "predicted": engine.metrics[m].predicted}
                for m in used
            },
        }

    def block(self, name: str, index: int, picked: dict, dates: str | None) -> dict:
        dashboard, engine = self.dashboard(name), self.engine()
        if not 0 <= index < len(dashboard.blocks):
            raise ProjectError(f"{name} has no block {index}.")
        block = dashboard.blocks[index]
        preset = block.dates or (dates if dates in DATE_PRESETS else dashboard.dates)
        start, end = date_range(preset, date.today())
        group_by = {"stat": [], "line": [f"metric_time__{block.grain}"]}.get(block.type, [block.by])

        merged, notes = None, []
        for metric in block.metrics:
            filters = {}
            for dimension, value in (picked or {}).items():
                if dimension not in dashboard.filters or value in (None, ""):
                    continue
                if dimension not in engine.dimensions(metric):
                    notes.append(f"{engine.dimension_label(dimension)} doesn't apply to {engine.metrics[metric].label}.")
                    continue
                filters[dimension] = [value]
            where = self.workspace.where(metric, filters)
            frame = engine.query(metric, group_by, start=start, end=end, where=where)
            merged = frame if merged is None else (
                merged.merge(frame, on=group_by, how="outer") if group_by else merged.join(frame)
            )
        if group_by:
            merged = merged.sort_values(group_by[0])
        rows = json.loads(merged.to_json(orient="records", date_format="iso"))
        return {"preset": preset, "groupBy": group_by, "rows": rows, "notes": notes}


class _Handler(BaseHTTPRequestHandler):
    app: App

    def log_message(self, *args) -> None:  # keep the terminal quiet
        pass

    def _send(self, status: int, body: bytes, kind: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, handler) -> None:
        try:
            self._send(HTTPStatus.OK, json.dumps(handler()).encode(), "application/json")
        except ProjectError as error:
            self._send(HTTPStatus.UNPROCESSABLE_ENTITY, json.dumps({"error": str(error)}).encode(), "application/json")
        except Exception:
            traceback.print_exc()
            body = json.dumps({"error": "Something went wrong in ml. The terminal running ml dev has the details."})
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, body.encode(), "application/json")

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path in STATIC:
            file = WEB / STATIC[path]
            self._send(HTTPStatus.OK, file.read_bytes(), TYPES[file.suffix])
        elif path == "/api/dashboards":
            self._json(self.app.listing)
        elif path.startswith("/api/dashboards/"):
            self._json(lambda: self.app.describe(path.rsplit("/", 1)[1]))
        else:
            self._send(HTTPStatus.NOT_FOUND, b"Not found", "text/plain")

    def do_POST(self) -> None:
        parts = self.path.split("?")[0].strip("/").split("/")
        if len(parts) != 5 or parts[:2] != ["api", "dashboards"] or parts[3] != "blocks" or not parts[4].isdigit():
            self._send(HTTPStatus.NOT_FOUND, b"Not found", "text/plain")
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        self._json(lambda: self.app.block(parts[2], int(parts[4]), body.get("filters") or {}, body.get("dates")))


def make_server(project: Project, port: int) -> ThreadingHTTPServer:
    if not project.warehouse.exists():
        raise ProjectError("Nothing built yet. Run `ml build` first.")
    handler = type("Handler", (_Handler,), {"app": App(project)})
    try:
        return ThreadingHTTPServer(("127.0.0.1", port), handler)
    except OSError as error:
        raise ProjectError(f"Port {port} is busy. Try `ml dev --port {port + 1}`.") from error


def serve(project: Project, port: int = 4000) -> None:
    server = make_server(project, port)
    print(f"\n  Dashboards  http://localhost:{port}")
    print("  Edit a file in dashboards/ and refresh to see it. Ctrl+C stops.\n")
    try:
        server.serve_forever()
    finally:
        server.server_close()
