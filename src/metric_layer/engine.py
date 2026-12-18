"""The metric engine: compiles metric requests to SQL with MetricFlow, in this
process, and runs that SQL on DuckDB.

Dashboards, ML models and `ml query` all ask for metrics through here by name, so
none of them defines a metric in its own SQL. MetricFlow only compiles: it is
given a client that refuses to run anything, and this module runs the SQL itself.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Sequence

import duckdb
import pandas as pd
from metricflow.engine.metricflow_engine import MetricFlowEngine, MetricFlowQueryRequest
from metricflow.protocols.sql_client import SqlClient, SqlEngine
from metricflow.sql.render.duckdb_renderer import DuckDbSqlPlanRenderer
from metricflow_semantic_interfaces.implementations.semantic_manifest import PydanticSemanticManifest
from metricflow_semantics.model.semantic_manifest_lookup import SemanticManifestLookup

from .project import ProjectError

_RENDERER = DuckDbSqlPlanRenderer()


class _CompileOnly(SqlClient):
    """MetricFlow needs a client; this one only names the SQL dialect."""

    @property
    def sql_engine_type(self) -> SqlEngine:
        return SqlEngine.DUCKDB

    @property
    def sql_plan_renderer(self) -> DuckDbSqlPlanRenderer:
        return _RENDERER

    def query(self, *args, **kwargs):
        raise NotImplementedError("the engine runs SQL itself")

    execute = dry_run = render_bind_parameter_key = query

    def close(self) -> None:
        pass


@dataclass(frozen=True)
class MetricInfo:
    name: str
    label: str
    description: str
    format: str  # count, currency or percent
    predicted: bool


def suggestion(name: str, known: Sequence[str]) -> str:
    close = difflib.get_close_matches(name, known, n=1)
    return f" Did you mean {close[0]}?" if close else ""


class Engine:
    def __init__(self, manifest: Path, warehouse: Path, connection: duckdb.DuckDBPyConnection | None = None):
        if not manifest.exists():
            raise ProjectError("No metrics yet. Run `ml build` first.")
        parsed = PydanticSemanticManifest.parse_raw(manifest.read_text())
        self._mf = MetricFlowEngine(
            semantic_manifest_lookup=SemanticManifestLookup(parsed), sql_client=_CompileOnly()
        )
        self.warehouse = warehouse
        self._connection = connection
        self._dimensions: dict[str, list[str]] = {}
        self.dimension_labels: dict[str, str] = {}
        self.metrics: dict[str, MetricInfo] = {}
        for metric in parsed.metrics:
            meta = (metric.config.meta if metric.config else None) or {}
            self.metrics[metric.name] = MetricInfo(
                name=metric.name,
                label=metric.label or metric.name.replace("_", " ").capitalize(),
                description=metric.description or "",
                format=str(meta.get("format", "count")),
                predicted=bool(meta.get("predicted", False)),
            )

    def check_metric(self, name: str) -> None:
        if name not in self.metrics:
            raise ProjectError(f"No metric named {name}.{suggestion(name, list(self.metrics))}")

    def dimensions(self, metric: str) -> list[str]:
        """Dimensions a metric can be grouped or filtered by, like brand__name."""
        self.check_metric(metric)
        if metric not in self._dimensions:
            found = self._mf.simple_dimensions_for_metrics([metric])
            self._dimensions[metric] = sorted({d.dunder_name for d in found})
            for item in found:
                self.dimension_labels.setdefault(item.dunder_name, item.label or "")
        return self._dimensions[metric]

    def dimension_label(self, name: str) -> str:
        label = self.dimension_labels.get(name)
        return label or name.split("__")[0].replace("_", " ").capitalize()

    def check_dimension(self, name: str, metrics: Sequence[str]) -> None:
        if name.startswith("metric_time"):
            return
        for metric in metrics:
            known = self.dimensions(metric)
            if name not in known:
                raise ProjectError(f"{metric} can't be split by {name}.{suggestion(name, known)}")

    def compile(
        self,
        metrics: Sequence[str],
        group_by: Sequence[str] = (),
        start: date | None = None,
        end: date | None = None,
        where: Sequence[str] = (),
        order_by: Sequence[str] = (),
        limit: int | None = None,
    ) -> str:
        for name in metrics:
            self.check_metric(name)
        for name in group_by:
            self.check_dimension(name, metrics)
        request = MetricFlowQueryRequest.create(
            metric_names=list(metrics),
            group_by_names=list(group_by) or None,
            time_constraint_start=_as_datetime(start),
            time_constraint_end=_as_datetime(end),
            where_constraints=list(where) or None,
            order_by_names=list(order_by) or None,
            limit=limit,
        )
        return self._mf.explain(request).sql_statement.sql

    def query(self, metrics: Sequence[str] | str, group_by: Sequence[str] = (), **options) -> pd.DataFrame:
        if isinstance(metrics, str):
            metrics = [metrics]
        sql = self.compile(metrics, group_by, **options)
        if self._connection is not None:
            return self._connection.execute(sql).df()
        if not self.warehouse.exists():
            raise ProjectError("No warehouse yet. Run `ml build` first.")
        # Opened per query and closed at once, so `ml build` can swap the file.
        with duckdb.connect(str(self.warehouse), read_only=True) as connection:
            return connection.execute(sql).df()


def _as_datetime(day: date | None) -> datetime | None:
    if day is None or isinstance(day, datetime):
        return day
    return datetime(day.year, day.month, day.day)
