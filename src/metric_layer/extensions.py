"""The Python modules that register something at start: routes, dashboard blocks
and keys, catalog sections, MCP tools or an engine (contract Part 12, 12.5.1
item 2; web/plugins.js is the page's list).

load() imports each once, so a track adds its registrations by filling its own
module, never by editing another track's file. Every listed module exists (F0-seams-11
made a stub of each), and any import error is raised: a missing or broken module
fails loudly. load() runs from the entry points, never when a module is imported:
dashboards.py before it looks up a block or key, engines.create, the MCP server
before it lists its tools, and dashboard_api before it builds its routes. It is
idempotent and safe from many threads (ml dev serves requests at once).
"""

from __future__ import annotations

import importlib
import threading

PACKAGE = __package__ or "metric_layer"

MODULES = (
    # Part 11
    "comparisons",  # PD1: compare options, columns
    "filters",  # PD2: filter keys, value statistics
    "intervals",  # PD3: bands, backtest route
    "plans",  # PD4: target options, plan routes
    "catalog",  # PD5: search_metrics and describe_metric tools
    "relationships",  # PD6: relationship routes
    "lineage",  # GET /lineage and a metric's lineage (2.4.10)
    "react",  # PD7: the react key, frame data routes
    "exports",  # PP-export: export routes
    # Part 12
    "curation",  # PD5+: featured and category fields, Models routes
    "preview",  # CC3: the preview route
    "generate",  # CC5: generate routes, a catalog section
    "metric_settings",  # CC2: metric settings routes (its own new module)
    "dbtcloud",  # CS1: the dbt_cloud engine
)

_lock = threading.Lock()
_done = False
_loading: int | None = None  # the thread importing them now


def load() -> list[str]:
    """Imports every listed module, once; returns their names. Another thread
    waits until they have all run. A call from inside one of them while it is
    imported (it reaches an entry point) returns at once instead of starting over."""
    global _done, _loading
    if _done or _loading == threading.get_ident():
        return list(MODULES)
    with _lock:
        if not _done:
            _loading = threading.get_ident()
            try:
                for name in MODULES:
                    importlib.import_module(f"{PACKAGE}.{name}")
            finally:
                _loading = None
            _done = True
    return list(MODULES)
