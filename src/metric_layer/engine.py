"""The metric engine: compiles metric requests to SQL with MetricFlow, in this
process, and runs that SQL on DuckDB.

Dashboards, predictions and `ml query` all ask for metrics through here by name, so
none of them defines a metric in its own SQL. MetricFlow only compiles: it is
given a client that refuses to run anything, and this module runs the SQL itself.

Metric and dimension definitions are SQL written by whoever owns the project, and
that SQL runs on every query. `Engine(..., locked=True)` opens the warehouse
read-only with DuckDB's external access off, so such SQL can't read local files,
load extensions or reach the network. The hosted service always queries locked.
"""

from __future__ import annotations

import difflib
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import Iterator, Sequence

import duckdb
import pandas as pd
from metricflow.engine.metricflow_engine import MetricFlowEngine, MetricFlowQueryRequest
from metricflow.protocols.sql_client import SqlClient, SqlEngine
from metricflow.sql.render.duckdb_renderer import DuckDbSqlPlanRenderer
from metricflow_semantic_interfaces.implementations.semantic_manifest import PydanticSemanticManifest
from metricflow_semantics.model.semantic_manifest_lookup import SemanticManifestLookup

from .project import ProjectError

_RENDERER = DuckDbSqlPlanRenderer()

# DuckDB settings for a locked engine. With external access off, DuckDB refuses
# read_csv, read_text, COPY, ATTACH, INSTALL and LOAD; with the configuration
# locked, SQL can't turn any setting back on.
LOCKED = {"enable_external_access": False, "lock_configuration": True}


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
    kind: str = "simple"  # simple, ratio, derived, cumulative or conversion
    agg: str | None = None  # sum, count, average... for simple metrics
    predicts: str | None = None  # for a predicted metric, the metric it predicts


def _own_label(metric) -> str | None:
    """The label a metric's definition sets. dbt fills a missing label with the name."""
    return metric.label if metric.label and metric.label != metric.name else None


def _lower_first(label: str) -> str:
    """'Gross adds' -> 'gross adds', but 'CPA' stays 'CPA'."""
    if len(label) > 1 and label[1].isupper():
        return label
    return label[:1].lower() + label[1:]


def suggestion(name: str, known: Sequence[str]) -> str:
    close = difflib.get_close_matches(name, known, n=1)
    return f" Did you mean {close[0]}?" if close else ""


class Engine:
    def __init__(
        self,
        manifest: Path,
        warehouse: Path,
        connection: duckdb.DuckDBPyConnection | None = None,
        locked: bool = False,
    ):
        if connection is not None and locked:
            raise ValueError("A locked engine opens its own connections; don't pass one.")
        if not manifest.exists():
            raise ProjectError("No metrics yet. Run `ml build` first.")
        parsed = PydanticSemanticManifest.parse_raw(manifest.read_text())
        self._mf = MetricFlowEngine(
            semantic_manifest_lookup=SemanticManifestLookup(parsed), sql_client=_CompileOnly()
        )
        self.warehouse = warehouse
        self.locked = locked
        self._connection = connection
        self._dimensions: dict[str, list[str]] = {}
        self.time_dimensions: set[str] = set()
        self.dimension_labels: dict[str, str] = {}
        self.metrics: dict[str, MetricInfo] = {}
        self._entities: dict[str, list[str]] = {}
        self._row_entities: dict[str, set[str]] = {}
        metas = {}
        for metric in parsed.metrics:
            meta = (metric.config.meta if metric.config else None) or {}
            metas[metric.name] = meta
            aggregation = metric.type_params.metric_aggregation_params
            self.metrics[metric.name] = MetricInfo(
                name=metric.name,
                label=_own_label(metric) or metric.name.replace("_", " ").capitalize(),
                description=metric.description or "",
                format=str(meta.get("format", "count")),
                predicted=bool(meta.get("predicted", False)),
                kind=str(getattr(metric.type, "value", metric.type)).lower(),
                agg=str(getattr(aggregation.agg, "value", aggregation.agg)).lower() if aggregation else None,
                predicts=meta.get("predicts"),
            )
        # A predicted metric takes its label and format from the metric it predicts,
        # unless its own definition sets them.
        for metric in parsed.metrics:
            info = self.metrics[metric.name]
            source = self.metrics.get(info.predicts or "")
            if source is None:
                continue
            self.metrics[metric.name] = replace(
                info,
                label=_own_label(metric) or f"Predicted {_lower_first(source.label)}",
                format=str(metas[metric.name].get("format", source.format)),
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
                if str(getattr(item.type, "value", item.type)).lower() == "time":
                    self.time_dimensions.add(item.dunder_name)
        return self._dimensions[metric]

    def entities(self, metric: str) -> list[str]:
        """Entities a metric can be grouped by, like brand. Grouping by one gives its key."""
        self.check_metric(metric)
        if metric not in self._entities:
            found = self._mf.entities_for_metrics([metric])
            self._entities[metric] = sorted({e.name for e in found})
            self._row_entities[metric] = {
                e.name for e in found if str(getattr(e.type, "value", e.type)).lower() == "primary"
            }
        return self._entities[metric]

    def row_entities(self, metric: str) -> set[str]:
        """Entities that name single rows of the metric's own table, like fact.
        Grouping by one gives every row, so they are left out of lists for people."""
        self.entities(metric)
        return self._row_entities[metric]

    def dimension_label(self, name: str) -> str:
        label = self.dimension_labels.get(name)
        return label or name.split("__")[0].replace("_", " ").capitalize()

    def check_dimension(self, name: str, metrics: Sequence[str]) -> None:
        if name.startswith("metric_time"):
            return
        for metric in metrics:
            known = self.dimensions(metric) + self.entities(metric)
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
        with self.connect() as connection:
            return connection.execute(sql).df()

    @contextmanager
    def connect(self) -> Iterator[duckdb.DuckDBPyConnection]:
        """The connection queries run on: the one given, or the warehouse opened
        read-only (and locked, if asked) for this query only, so `ml build` can
        swap the file."""
        if self._connection is not None:
            yield self._connection
            return
        if not self.warehouse.exists():
            raise ProjectError("No warehouse yet. Run `ml build` first.")
        with duckdb.connect(str(self.warehouse), read_only=True, config=LOCKED if self.locked else {}) as connection:
            yield connection


def _as_datetime(day: date | None) -> datetime | None:
    if day is None or isinstance(day, datetime):
        return day
    return datetime(day.year, day.month, day.day)
