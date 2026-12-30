"""The metric engine: compiles metric requests to SQL with MetricFlow, in this
process, and runs that SQL on the warehouse.

Dashboards, predictions, `ml query`, MCP and the cloud's chat all ask for metrics
through here by name, so none of them defines a metric in its own SQL. MetricFlow
only compiles: it is given a client that refuses to run anything (dialects.py),
and the SQL runs through a `Warehouse` (warehouse.py).

Every request is planned first (planner.py): metrics of different base grains or
different filters become separate MetricFlow requests whose frames are joined;
every range is exact to the day; and metrics that only mean something over time
give the value on the range's last day when asked for one number.

Metric and dimension definitions are SQL written by whoever owns the project, and
that SQL runs on every query. A locked warehouse can't read local files, load
extensions or reach the network, so such SQL can't either. The hosted service
always queries locked.
"""

from __future__ import annotations

import logging
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Iterator, Mapping, Protocol, Sequence, runtime_checkable

import pandas as pd
from metricflow.engine.metricflow_engine import MetricFlowEngine, MetricFlowQueryRequest
from metricflow_semantic_interfaces.references import MetricReference
from metricflow_semantics.errors.error_classes import MetricFlowException
from metricflow_semantics.model.semantic_manifest_lookup import SemanticManifestLookup

from . import literals, planner
from .dialects import compile_client, quote_alias
from .files import ProjectError, suggestion
from .ranges import FISCAL, GRAINS, RANK, SUBDAY, fiscal_grain_refusal, fits, grain_label, period_start
from .warehouse import DuckDbWarehouse, ServingLimits, Warehouse

if TYPE_CHECKING:
    pass

__all__ = ["Capabilities", "DimensionInfo", "Engine", "EngineAPI", "Explained", "MetricInfo", "suggestion", "FORMATS"]

FORMATS = ("count", "number", "currency", "percent")
NO_METRICS = "No metrics yet. Add one in pipeline/models/, as the project's README.md shows."


@dataclass(frozen=True)
class MetricInfo:
    name: str
    label: str
    description: str
    format: str  # count, number, currency or percent
    predicted: bool
    kind: str = "simple"  # simple, ratio, derived, cumulative or conversion
    agg: str | None = None  # sum, count, average... for simple metrics
    predicts: str | None = None  # for a predicted metric, the metric it predicts
    base_grain: str = "day"  # the finest grain it can be shown by
    needs_time: bool = False  # a running total or a time offset: one number is the value on a day
    time_note: str | None = None  # what that day's value is: "a 7-day running total"
    decimals: int | None = None  # 0 to 6, from config.meta
    currency: object = None  # "EUR", or {"dimension", "default"}
    one_of: Mapping | None = None  # {"dimension", "default"}: always filtered to one value of it
    meta: Mapping = field(default_factory=dict, compare=False, repr=False)  # config.meta as written


class ReadOnlyMeta(dict):
    """A metric's config.meta as written, read-only (contract Part 11, F-13): tracks
    read their keys (hidden, synonyms, plan, target_for, band_of) and nobody changes
    them. A dict underneath (its lists are lists), so it still turns into JSON and
    YAML."""

    def __init__(self, *args, **kwargs):
        if args or kwargs:  # filled once, by _frozen_meta
            raise TypeError("MetricInfo.meta is read-only.")
        super().__init__()

    def _refuse(self, *args, **kwargs):
        raise TypeError("MetricInfo.meta is read-only.")

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _refuse

    def __reduce__(self):
        return (_frozen_meta, (_thawed(self),))

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self


class ReadOnlyList(list):
    """A list in a metric's meta, read-only like the meta."""

    def __init__(self, *args, **kwargs):
        if args or kwargs:  # filled once, by _frozen_meta
            raise TypeError("MetricInfo.meta is read-only.")
        super().__init__()

    def _refuse(self, *args, **kwargs):
        raise TypeError("MetricInfo.meta is read-only.")

    __setitem__ = __delitem__ = __iadd__ = __imul__ = append = extend = insert = remove = pop = clear = sort = reverse = _refuse

    def __reduce__(self):
        return (_frozen_meta, (_thawed(self),))

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self


def _frozen_meta(value: object) -> object:
    if isinstance(value, Mapping):
        frozen = ReadOnlyMeta()
        for key, item in value.items():
            dict.__setitem__(frozen, key, _frozen_meta(item))
        return frozen
    if isinstance(value, list):
        listed = ReadOnlyList()
        list.extend(listed, (_frozen_meta(item) for item in value))
        return listed
    if isinstance(value, tuple):
        return tuple(_frozen_meta(item) for item in value)
    return value


def _thawed(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _thawed(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thawed(item) for item in value]
    return value


def _represent_read_only() -> None:
    """YAML writers (PyYAML's, ruamel's) write the read-only meta as plain maps and lists."""
    import yaml
    from ruamel.yaml.representer import RoundTripRepresenter, SafeRepresenter

    for dumper in (yaml.SafeDumper, yaml.Dumper):
        dumper.add_representer(ReadOnlyMeta, yaml.representer.SafeRepresenter.represent_dict)
        dumper.add_representer(ReadOnlyList, yaml.representer.SafeRepresenter.represent_list)
    for representer in (SafeRepresenter, RoundTripRepresenter):
        representer.add_representer(ReadOnlyMeta, representer.represent_dict)
        representer.add_representer(ReadOnlyList, representer.represent_list)


_represent_read_only()


@dataclass(frozen=True)
class Capabilities:
    """What an engine can do (Part 12, NEW-1.13). Features ask these, never the
    environment's kind: the dbt Cloud engine has sql, bound_sql, plan, nulls_last,
    builds and predictions off, and metered on."""

    sql: bool = True  # SQL blocks, named queries, values_sql, previews
    bound_sql: bool = True  # ml's own bound queries: value checks, empty text, types, stats
    plan: bool = True  # explain() gives MetricFlow's dataflow plan
    nulls_last: bool = True  # ml wraps ordered queries in SQL with blanks last
    builds: bool = True  # ml build, ingest, predictions, plans, exports
    predictions: bool = True
    saved_queries: bool = True
    lineage: bool = True
    metered: bool = False  # each query costs the customer (dbt bills queried metrics)


@runtime_checkable
class EngineAPI(Protocol):
    """Exactly what other modules use of an engine (Part 12, 12.5.2 item 7). The
    MetricFlow engine here and the dbt Cloud engine (CS1) implement it; the
    planner, dashboard_api, query_command and every Part 11 and 12 module call an
    engine only through it. Optional methods follow `capabilities`: values,
    explain (plan), dimension_type and has_empty_text (bound_sql), lineage."""

    metrics: Mapping[str, MetricInfo]
    time_dimensions: set[str]
    capabilities: Capabilities

    def check_metric(self, name: str) -> None: ...
    def dimensions(self, metric: str) -> list[str]: ...
    def entities(self, metric: str) -> list[str]: ...
    def row_entities(self, metric: str) -> set[str]: ...
    def entity_paths(self, metric: str) -> dict[str, str]: ...
    def dimension_label(self, name: str) -> str: ...
    def check_dimension(self, name: str, metrics: Sequence[str]) -> None: ...
    def time_dimensions_of(self, metric: str) -> dict[str, str]: ...
    def is_time_column(self, name: str, metrics: Sequence[str] = ()) -> bool: ...
    def min_grain(self, metric: str) -> str: ...
    def template(self, name: str) -> str: ...
    def literal(self, value: str) -> str: ...
    def compile(self, metrics: Sequence[str] | str, group_by: Sequence[str] = (), **options) -> str: ...
    def query(self, metrics: Sequence[str] | str, group_by: Sequence[str] = (), **options) -> pd.DataFrame: ...
    def shared_dimensions(self, metrics: Sequence[str], mode: str = "all") -> list[DimensionInfo]: ...


@dataclass(frozen=True)
class DimensionInfo:
    """A dimension or entity some chosen metrics can be grouped or filtered by
    (Part 12, 12.2.7), with the entities its join path goes through."""

    name: str  # "channel__channel_group__owner"; time dimensions without their grain
    label: str  # "Owner team"
    kind: str  # "category" | "time" | "entity"
    path: tuple[str, ...]  # ("channel", "channel_group"); () for metric_time
    base_grain: str | None  # time dimensions only
    metrics: tuple[str, ...]  # the requested metrics that have it


def listed_dimensions(engine: EngineAPI, metric: str) -> list[dict]:
    """What one metric can be grouped and filtered by, as list_dimensions and
    GET /metrics/{name} list it: its time dimensions, its category dimensions (its
    own model's too, like order__amount) and the entities that name a thing (brand:
    group by its key, or filter by keys). Left out: metric_time (a grain stands for
    it), the dates of the entity that identifies the metric's rows (metric_time
    covers them) and that entity itself (2.4.4). An entity has the name a group-by
    takes: channel__channel_group for one two joins away. Any engine: only EngineAPI's calls."""
    rows = engine.row_entities(metric)
    reached = engine.entity_paths(metric)
    found = []
    for name in engine.dimensions(metric):
        time = name in engine.time_dimensions
        if name.startswith("metric_time") or (time and name.split("__")[0] in rows):
            continue
        found.append({"name": name, "label": engine.dimension_label(name), "kind": "time" if time else "category"})
    for name in engine.entities(metric):
        if name not in rows:
            found.append({"name": reached.get(name, name), "label": f"{engine.dimension_label(name)} key", "kind": "entity"})
    return found


@dataclass(frozen=True)
class Explained:
    """What one MetricFlow request runs: its SQL and MetricFlow's plan (Part 12,
    12.5.2 item 1), which queryplan.tree draws."""

    sql: str
    plan: object = field(default=None, compare=False, repr=False)


def _own_label(metric) -> str | None:
    """The label a metric's definition sets. dbt fills a missing label with the name."""
    return metric.label if metric.label and metric.label != metric.name else None


def _predicted_label(label: str) -> str:
    """"Predicted Revenue", "Predicted Net Revenue", and "Predicted net revenue" for Net revenue:
    the capitals are the ones its metric's label has."""
    return f"Predicted {_lower_first(label) if ' ' in label.strip() else label}"


def _lower_first(label: str) -> str:
    """'Gross adds' -> 'gross adds', but 'CPA' stays 'CPA' and 'Net Revenue', a name in capitals, 'Net Revenue'."""
    if len(label) > 1 and label[1].isupper() or any(word[:1].isupper() for word in label.split()[1:]):
        return label
    return label[:1].lower() + label[1:]


def _value(enum: object) -> str:
    return str(getattr(enum, "value", enum)).lower()


def _as_datetime(day: date | None) -> datetime | None:
    if day is None or isinstance(day, datetime):
        return day
    return datetime(day.year, day.month, day.day)


def _mapping(value: object) -> Mapping | None:
    if isinstance(value, Mapping) and value.get("dimension") and value.get("default") not in (None, ""):
        return {"dimension": str(value["dimension"]), "default": str(value["default"])}
    return None


class Engine:
    capabilities = Capabilities()  # MetricFlow in this process, on a warehouse ml can query

    def __init__(
        self,
        manifest: Path,
        warehouse: Warehouse | Path | str | None = None,
        connection=None,
        locked: bool = False,
        timezone: str | None = None,
        limits: ServingLimits | None = None,
    ):
        if connection is not None and locked:
            raise ValueError("A locked engine opens its own connections; don't pass one.")
        if locked and isinstance(warehouse, Warehouse) and not getattr(warehouse, "locked", False):
            raise ValueError("locked=True needs a locked warehouse; this one isn't.")
        manifest = Path(manifest)
        if not manifest.exists():
            raise ProjectError("No metrics yet. Run `ml build` first.")
        if connection is not None:
            self.warehouse: Warehouse = DuckDbWarehouse.from_connection(connection)
            self._owns_warehouse = False
        elif isinstance(warehouse, Warehouse):
            self.warehouse, self._owns_warehouse = warehouse, False
        elif warehouse is not None:
            self.warehouse = DuckDbWarehouse(Path(warehouse), timezone=timezone, limits=limits, locked=locked)
            self._owns_warehouse = True
        else:
            raise ValueError("An engine needs a warehouse.")
        self.manifest = manifest
        self.locked = locked or bool(getattr(self.warehouse, "locked", False))
        parsed = _parse_manifest(manifest)
        # The fiscal grains the build's time spine declares (D11.4's custom granularities).
        self.custom_grains = frozenset(
            g.name for spine in (getattr(parsed.project_configuration, "time_spines", None) or [])
            for g in (getattr(spine, "custom_granularities", None) or []))
        # The finest grain of the build's time spines: running totals and offsets can't be
        # shown finer than it (12.2.11 rule 11, V-EC6).
        config = parsed.project_configuration
        spine_grains = {_value(s.primary_column.time_granularity) for s in getattr(config, "time_spines", None) or []}
        spine_grains |= {_value(t.grain) for t in getattr(config, "time_spine_table_configurations", None) or []}
        self.finest_spine = min((g for g in spine_grains if g in RANK), key=RANK.__getitem__, default=None)
        # The project's fiscal calendar (calendar.Calendar), set by whoever serves the
        # engine (Workspace.engine): D11.6 rule 5 needs it; None leaves the rule out.
        self.calendar = None
        self._entity_names = frozenset(e.name for model in parsed.semantic_models for e in model.entities)
        try:
            self._lookup = SemanticManifestLookup(parsed)
            self._mf = MetricFlowEngine(semantic_manifest_lookup=self._lookup, sql_client=compile_client(self.warehouse.dialect, getattr(self.warehouse, "timezone", None)))
        except Exception as error:  # a manifest pydantic reads and MetricFlow refuses: a metric named twice, say
            if not (type(error).__module__ or "").startswith(("metricflow", "dbt_semantic_interfaces")):
                raise
            raise ProjectError(f"{manifest.name} can't be served by MetricFlow ({_first_line(error)})"
                               "\nRun ml build again.") from None
        # MetricFlow's planner keeps state per engine (caches, node ids), and ml dev
        # serves requests on many threads: compiling takes turns, running doesn't.
        self._compiling = threading.Lock()
        self._dimensions: dict[str, list[str]] = {}
        self._times: dict[str, dict[str, str]] = {}
        self.time_dimensions: set[str] = set()
        self.dimension_labels: dict[str, str] = {}
        self._every_label = False  # whether every metric's dimension labels are read (dimension_label)
        self._entities: dict[str, list[str]] = {}
        self._row_entities: dict[str, set[str]] = {}
        self.metrics: dict[str, MetricInfo] = {}
        self._mixed: dict[str, tuple[str, str, str]] = {}  # filled once every metric is read
        metas = {}
        for metric in parsed.metrics:
            meta = dict((metric.config.meta if metric.config else None) or {})
            metas[metric.name] = meta
            aggregation = metric.type_params.metric_aggregation_params
            decimals = meta.get("decimals")
            self.metrics[metric.name] = MetricInfo(
                name=metric.name,
                label=_own_label(metric) or metric.name.replace("_", " ").capitalize(),
                description=metric.description or "",
                format=str(meta.get("format", "count")),
                predicted=bool(meta.get("predicted", False)),
                kind=_value(metric.type),
                agg=_value(aggregation.agg) if aggregation else None,
                predicts=meta.get("predicts"),
                base_grain=self._base_grain(metric.name),
                decimals=decimals if isinstance(decimals, int) and not isinstance(decimals, bool) else None,
                currency=meta.get("currency"),
                # An amount in a currency named by a dimension can't be added across
                # currencies, so `currency: {dimension, default}` implies one_of.
                one_of=_mapping(meta.get("one_of")) or _mapping(meta.get("currency")),
                meta=_frozen_meta(meta),
            )
        for name in self.metrics:
            needs, note = self._over_time(name, set())
            one_of = self.metrics[name].one_of
            if one_of is None:
                # Made of an amount in one currency, and splittable by it: in that currency too.
                inherited = self._inherited_one_of(name, set())
                if inherited and inherited["dimension"] in self.dimensions(name):
                    one_of = inherited
            self.metrics[name] = replace(self.metrics[name], needs_time=needs, time_note=note, one_of=one_of)
        self._last_days: dict[str, date | None] = {}
        # Ratio and derived metrics that would add an input's currencies together.
        self._mixed = {name: found for name in self.metrics if (found := self._mixes(name, set()))}
        # A predicted metric takes its label and format from the metric it predicts,
        # unless its own definition sets them.
        for metric in parsed.metrics:
            info = self.metrics[metric.name]
            source = self.metrics.get(info.predicts or "")
            if source is None:
                continue
            self.metrics[metric.name] = replace(
                info,
                label=_own_label(metric) or _predicted_label(source.label),
                format=str(metas[metric.name].get("format", source.format)),
                decimals=info.decimals if "decimals" in metas[metric.name] else source.decimals,
                currency=metas[metric.name].get("currency", source.currency),
            )

    # ---- what the metrics are -------------------------------------------------------

    def _base_grain(self, name: str) -> str:
        try:
            grain = self._lookup.metric_lookup.get_min_queryable_time_granularity(MetricReference(element_name=name))
        except Exception:  # a metric MetricFlow can't place in time: day, as before
            return "day"
        grain = _value(grain)
        return grain if grain in GRAINS else "day"

    def _over_time(self, name: str, seen: set[str]) -> tuple[bool, str | None]:
        """Whether a metric needs a time group-by (rule 11), and what its value on a
        day is: a running total, a period to date, or a value from earlier."""
        if name in seen:
            return False, None
        seen.add(name)
        try:
            metric = self._lookup.metric_lookup.get_metric(MetricReference(element_name=name))
        except Exception:
            return False, None
        params, kind = metric.type_params, _value(metric.type)
        inputs = []
        if kind == "cumulative":
            cumulative = params.cumulative_type_params
            window = (cumulative.window if cumulative else None) or params.window
            to_date = (cumulative.grain_to_date if cumulative else None) or params.grain_to_date
            word = self._running_word(params)
            if window:
                return True, f"a {window.count}-{window.granularity} {word}"
            if to_date:
                return True, f"{to_date} to date"
            # All-time: its one number is its value on a day.
            return True, "a running total" if word == "running total" else f"an all-time {word}"
        elif kind == "derived":
            for item in params.metrics or []:
                if item.offset_window:
                    count, grain = item.offset_window.count, item.offset_window.granularity
                    return True, f"from {count} {grain}{'s' * (count != 1)} earlier"
                if item.offset_to_grain:
                    return True, f"from the start of the {item.offset_to_grain}"
            inputs = [item.name for item in params.metrics or []]
        elif kind == "ratio":
            inputs = [m.name for m in (params.numerator, params.denominator) if m is not None]
        for item in inputs:
            needs, note = self._over_time(item, seen)
            if needs:
                return True, note
        return False, None

    def _running_word(self, params) -> str:
        """What a cumulative metric adds up over its window: a running total for
        sums and counts, an average for averages, and so on."""
        cumulative = getattr(params, "cumulative_type_params", None)
        source = getattr(cumulative, "metric", None) or getattr(params, "measure", None)
        name = getattr(source, "name", None) or next((m.name for m in params.metrics or []), None)
        agg = None
        if name:
            try:
                inner = self._lookup.metric_lookup.get_metric(MetricReference(element_name=name))
                aggregation = inner.type_params.metric_aggregation_params
                agg = _value(aggregation.agg) if aggregation else None
            except Exception:
                agg = None
        return {"average": "average", "max": "maximum", "min": "minimum", "median": "median",
                "percentile": "percentile", "count_distinct": "count of distinct values"}.get(agg or "", "running total")

    def _inputs(self, name: str) -> list[str]:
        """The metrics a ratio, derived or cumulative metric is made of."""
        try:
            metric = self._lookup.metric_lookup.get_metric(MetricReference(element_name=name))
        except Exception:
            return []
        params, kind = metric.type_params, _value(metric.type)
        if kind == "cumulative":
            cumulative = params.cumulative_type_params
            return [cumulative.metric.name] if cumulative and cumulative.metric else []
        if kind == "derived":
            return [item.name for item in params.metrics or []]
        if kind == "ratio":
            return [m.name for m in (params.numerator, params.denominator) if m is not None]
        return []

    def _input_refs(self, name: str) -> list:
        try:
            metric = self._lookup.metric_lookup.get_metric(MetricReference(element_name=name))
        except Exception:
            return []
        params, kind = metric.type_params, _value(metric.type)
        if kind == "cumulative":
            cumulative = params.cumulative_type_params
            return [cumulative.metric] if cumulative and cumulative.metric else []
        if kind == "derived":
            return list(params.metrics or [])
        if kind == "ratio":
            return [m for m in (params.numerator, params.denominator) if m is not None]
        return []

    def _mixes(self, name: str, seen: set[str]) -> tuple[str, str, str] | None:
        """(input, dimension, default) when a metric made of an amount in one currency
        at a time can't be filtered to one, so it would add the currencies up."""
        if name in seen or self.metrics[name].one_of is not None:
            return None
        seen.add(name)
        for ref in self._input_refs(name):
            info = self.metrics.get(ref.name)
            if info is None:
                continue
            if info.one_of is not None:
                dimension = info.one_of["dimension"]
                templates = [f.where_sql_template for f in getattr(ref.filter, "where_filters", None) or []]
                if not any(planner.pins_one_value(t, dimension) for t in templates):
                    return ref.name, dimension, info.one_of["default"]
            elif found := self._mixes(ref.name, seen):
                return found
        return None

    def _inherited_one_of(self, name: str, seen: set[str]) -> Mapping | None:
        """A metric built on an amount in one currency is in that currency too."""
        if name in seen:
            return None
        seen.add(name)
        for item in self._inputs(name):
            info = self.metrics.get(item)
            found = (info.one_of if info else None) or self._inherited_one_of(item, seen)
            if found:
                return found
        return None

    def _leaves(self, name: str, seen: set[str]) -> set[str]:
        """The simple metrics a metric is made of."""
        if name in seen:
            return set()
        seen.add(name)
        inputs = self._inputs(name)
        if not inputs:
            return {name}
        found: set[str] = set()
        for item in inputs:
            found |= self._leaves(item, seen)
        return found

    def last_day(self, metric: str) -> date | None:
        """The last day the data behind a metric reaches. A running total or an
        offset has values on the time spine after that day, so "the last day"
        of an open range is this one, not the last value MetricFlow returns."""
        if metric not in self._last_days:
            days = [found[1] for leaf in self._leaves(metric, set()) if (found := self.time_range(leaf))]
            self._last_days[metric] = max(days) if days else None
        return self._last_days[metric]

    def check_metric(self, name: str) -> None:
        if not self.metrics:
            raise ProjectError(NO_METRICS)
        if name not in self.metrics:
            raise ProjectError(f"No metric named {name}.{suggestion(name, list(self.metrics))}")
        if name in self._mixed:
            item, dimension, default = self._mixed[name]
            raise ProjectError(
                f"{name} is made of {item}, which is in one {dimension} at a time, but {name} can't be grouped or "
                f"filtered by {dimension}, so it would add them together. In {name}'s definition, give {item} a "
                f"filter that keeps one value, like filter: \"{{{{ Dimension('{dimension}') }}}} = '{default}'\"."
            )

    def min_grain(self, metric: str) -> str:
        """The finest grain a metric can be shown by: its base grain."""
        self.check_metric(metric)
        return self.metrics[metric].base_grain

    def dimensions(self, metric: str) -> list[str]:
        """Dimensions a metric can be grouped or filtered by, like brand__name, plus
        its time dimensions (metric_time__<base grain>, fact__date)."""
        self.check_metric(metric)
        if metric not in self._dimensions:
            with self._compiling:
                found = self._mf.simple_dimensions_for_metrics([metric])
            names, times = set(), {"metric_time": self.metrics[metric].base_grain}
            for item in found:
                names.add(item.dunder_name)
                self.dimension_labels.setdefault(item.dunder_name, item.label or "")
                if _value(item.type) == "time":
                    self.time_dimensions.add(item.dunder_name)
                    base = item.granularity_free_dunder_name
                    if base != "metric_time":
                        grain = getattr(getattr(item, "type_params", None), "time_granularity", None)
                        grain = _value(grain) if grain is not None else "day"
                        times[base] = grain if grain in GRAINS else "day"
            self._times[metric] = times  # first: dimensions() is what the others check
            self._dimensions[metric] = sorted(names)
        return self._dimensions[metric]

    def time_dimensions_of(self, metric: str) -> dict[str, str]:
        """Each time dimension of a metric with its base grain:
        {"metric_time": "day", "fact__date": "day"}."""
        self.dimensions(metric)
        return dict(self._times[metric])

    def is_time_column(self, name: str, metrics: Sequence[str] = ()) -> bool:
        """Whether a group-by item is time: metric_time__week, fact__date__month."""
        if name == "metric_time" or name.startswith("metric_time__"):
            return True
        base, _, grain = name.rpartition("__")
        for metric in metrics:
            times = self.time_dimensions_of(metric)
            if name in times or (grain in GRAINS and base in times):
                return True
        return False

    def entities(self, metric: str) -> list[str]:
        """Entities a metric can be grouped by, like brand. Grouping by one gives its key."""
        self.check_metric(metric)
        if metric not in self._entities:
            with self._compiling:
                found = self._mf.entities_for_metrics([metric])
            self._row_entities[metric] = {e.name for e in found if _value(e.type) == "primary"}
            self._entities[metric] = sorted({e.name for e in found})
        return self._entities[metric]

    def row_entities(self, metric: str) -> set[str]:
        """Entities that name single rows of the metric's own table, like fact.
        Grouping by one gives every row, so they are left out of lists for people."""
        self.entities(metric)
        return self._row_entities[metric]

    def dimension_label(self, name: str) -> str:
        label = self.dimension_labels.get(name)
        if label is None and not self._every_label:  # labels come with each metric's dimensions: read them all,
            self._every_label = True  # once, so a label never depends on which metric was asked about first
            for metric in self.metrics:
                try:
                    self.dimensions(metric)
                except Exception:  # noqa: BLE001 - a label is never worth an error about another metric
                    continue
            label = self.dimension_labels.get(name)
        return label or name.split("__")[0].replace("_", " ").capitalize()

    # ---- writing filters (Part 12, 12.5.1 item 5) ------------------------------------

    def template(self, name: str) -> str:
        """How a where template names a dimension or an entity:
        {{ Dimension('brand__name') }}, {{ Entity('brand') }}, and a name two joins
        away with its entity path, {{ Dimension('channel_group__owner',
        entity_path=['channel']) }} (Part 12, 12.2.5). Every filter's names are
        written here (filters.where_clauses)."""
        return planner.template_text(name, self._entity_names)

    def literal(self, value: str) -> str:
        """A text value as this warehouse's SQL string, through the one literal
        writer (literals.py), which refuses template delimiters and backslashes."""
        return literals.literal(str(value), self.warehouse.dialect)

    def check_dimension(self, name: str, metrics: Sequence[str]) -> None:
        """Refuses a group-by item that a metric doesn't have, or a time grain finer
        than the metric is stored by."""
        base, _, grain = name.rpartition("__")
        if name.startswith("metric_time") and name != "metric_time" and not (base == "metric_time" and grain in GRAINS):
            raise ProjectError(f"{name} isn't a time column. Use metric_time__ with one of: {', '.join(GRAINS)}.")
        if grain in FISCAL and base in {t for m in metrics for t in self.time_dimensions_of(m)} \
                and grain not in self.custom_grains:
            raise ProjectError(f"{grain_label(grain)} needs fiscal columns in the project's daily time spine. Add "
                               "{{ ml_fiscal_columns('date_day') }} to its select and the custom_granularities in "
                               "docs/calendars.md.")
        if grain in FISCAL and self.calendar is not None and (refusal := fiscal_grain_refusal(grain, self.calendar)):
            raise ProjectError(refusal)  # the template's spine has the columns; the calendar may not have the grain
        for metric in metrics:
            times = self.time_dimensions_of(metric)
            if name in times:
                continue
            if grain in GRAINS and base in times:
                stored = times[base]
                label = self.metrics[metric].label
                if RANK[grain] < RANK[stored]:
                    raise ProjectError(f"{label} is stored by {stored}, so it can't be shown by "
                                       f"{grain.replace('_', ' ')}. Use grain: {stored}.")
                if grain in FISCAL and RANK[stored] > RANK["day"] and self.calendar is not None \
                        and not fits(stored, grain, self.calendar):  # D11.6 rule 5; no calendar known: MetricFlow's
                    finer = "week or month" if stored == "week" else stored
                    raise ProjectError(f"{label} is stored by {stored}, so it can't be shown by "
                                       f"{grain.replace('_', ' ')}. Use grain: {finer}.")
                continue
            known = self.dimensions(metric) + self.entities(metric) + list(self.entity_paths(metric).values())
            if name not in known:
                raise ProjectError(f"{metric} can't be grouped by {name}.{suggestion(name, known)}")

    # ---- compiling and running ----------------------------------------------------------

    def plan(self, metrics: Sequence[str] | str, group_by: Sequence[str] = (), **options) -> planner.Plan:
        """How a request runs: see planner.py. Options: start, end, where, order_by,
        limit and time."""
        if isinstance(metrics, str):
            metrics = [metrics]
        for name in metrics:
            self._check_spine(name)
        return planner.plan(self, metrics, group_by, **options)

    def _check_spine(self, name: str) -> None:
        """12.2.11 rule 11, V-EC6: MetricFlow runs a running total or an offset only with
        a time spine as fine as its metric is stored by, whatever grain is asked for
        ("This query requires a time spine with granularity SECOND or smaller…"). ml
        says which spine, in its own words."""
        info = self.metrics.get(name)
        if info is None or not info.needs_time or self.finest_spine is None:
            return
        stored = self.time_dimensions_of(name).get("metric_time") or info.base_grain
        if stored in RANK and RANK[stored] < RANK[self.finest_spine]:
            raise ProjectError(f"{info.label} is {info.time_note or 'a running total'} stored by {stored}, so it needs "
                               f"a time spine by {stored}. This project's finest time spine is by {self.finest_spine}; "
                               "docs/calendars.md shows how to add one.")

    def _compile(self, part: planner.Part) -> str:
        return self._explain(part).sql

    def _explain(self, part: planner.Part) -> Explained:
        # Sorted by column names, the request runs without MetricFlow's order and
        # limit inside ml's ordered wrapper, so blanks go last on every warehouse
        # (Snowflake puts them first when descending) and ties break the same way.
        ordered = bool(part.order_by) and all(isinstance(o, str) for o in part.order_by)
        group_by, aliases = list(part.group_by), {}
        if not part.metrics:  # a values list: MetricFlow takes a name two joins away by its last hop (12.2.5)
            group_by = []
            for name in part.group_by:
                kind, short, path = planner.template_parts(name, self._entity_names)
                if path:
                    aliases[short] = name
                group_by.append(short if path else name)
        request = MetricFlowQueryRequest.create(
            metric_names=list(part.metrics),
            group_by_names=group_by or None,
            time_constraint_start=_as_datetime(part.start),
            time_constraint_end=_as_datetime(part.end),
            where_constraints=list(part.where) or None,
            order_by_names=None if ordered else list(part.order_by) or None,
            limit=None if ordered else part.limit,
        )
        try:
            with self._compiling:
                found = self._mf.explain(request)
                sql = found.sql_statement.sql
                if aliases:  # each column back under the name it was asked for
                    dialect = self.warehouse.dialect
                    columns = ", ".join(f"{quote_alias(g, dialect)} as {quote_alias(aliases[g], dialect)}"
                                        if g in aliases else quote_alias(g, dialect) for g in group_by)
                    sql = f"select {columns} from (\n{sql}\n) aliased"
                return Explained(_ordered(sql, part.order_by, part.limit) if ordered else sql, found.dataflow_plan)
        except MetricFlowException as error:
            raise ProjectError(_mf_message(part.metrics, error)) from None
        except ProjectError:
            raise
        except Exception as error:  # MetricFlow's own internal errors still name the metric
            raise ProjectError(_mf_message(part.metrics, error)) from None

    def explain(self, metrics: Sequence[str] | str, group_by: Sequence[str] = (), **options) -> Explained:
        """The SQL and MetricFlow's plan of a query that runs as one request
        (Part 12, 12.5.2 item 1); a query planned as several requests gives
        compile()'s text and the first request's plan."""
        found = self.requests(metrics, group_by, **options)
        if len(found) == 1:
            return found[0][1]
        return Explained(self.compile(metrics, group_by, **options), found[0][1].plan if found else None)

    def requests(self, metrics: Sequence[str] | str, group_by: Sequence[str] = (), **options) \
            -> list[tuple[planner.Part, Explained]]:
        """Each MetricFlow request a query runs, with what it compiles to: the SQL
        view's "request in words" and its SQL."""
        return [(part, self._explain(part)) for part in self.plan(metrics, group_by, **options).parts]

    def sql(self, metrics: Sequence[str] | str, group_by: Sequence[str] = (), **options) -> list[str]:
        """The SQL of every MetricFlow request a query runs."""
        return [self._compile(part) for part in self.plan(metrics, group_by, **options).parts]

    def compile(self, metrics: Sequence[str] | str, group_by: Sequence[str] = (), **options) -> str:
        """The SQL of a query, as one text. A query that is planned as several
        requests shows each, under a comment naming its metrics."""
        plan = self.plan(metrics, group_by, **options)
        statements = [self._compile(part) for part in plan.parts]
        if len(statements) == 1:
            return statements[0]
        return "\n\n".join(
            f"-- {i} of {len(statements)}: {', '.join(part.metrics)}\n{sql}"
            for i, (part, sql) in enumerate(zip(plan.parts, statements), 1)
        )

    def query(self, metrics: Sequence[str] | str, group_by: Sequence[str] = (), **options) -> pd.DataFrame:
        """Runs a query. The frame has the group-by columns, then the metrics; its
        attrs hold the notes for people ("notes") and the SQL that ran ("sql")."""
        plan = self.plan(metrics, group_by, **options)
        frames, statements = [], []
        for part in plan.parts:
            sql = self._compile(part)
            statements.append(sql)
            frame = self.warehouse.run(sql, part.metrics)
            if part.keep_last:
                keep_on = part.keep_on
                if keep_on is None:  # an open range: the last day of the data behind it
                    last = self.last_day(part.metrics[0])
                    keep_on = period_start(last, part.keep_grain) if last else None
                frame = _keep_last(frame, part, keep_on)
            elif part.clip and len(frame):  # a running total over an open range stops with its data
                column, grain = part.clip
                last = self.last_day(part.metrics[0])
                if last is not None and column in frame.columns:
                    frame = frame[pd.to_datetime(frame[column]).dt.date <= period_start(last, grain)]
            frames.append(frame)
        frame = _merge(frames, list(plan.group_by)) if len(frames) > 1 else frames[0]
        columns = [*plan.group_by, *plan.metrics]
        ordered = [c for c in columns if c in frame.columns]
        frame = frame[ordered + [c for c in frame.columns if c not in ordered]]  # keep what MetricFlow renamed
        frame = _within(frame, plan, self)
        if plan.merged:
            frame = _sort_and_cut(frame, plan.order_by, plan.limit)
        elif plan.limit == 0:  # MetricFlow reads limit 0 as no limit; ml as no rows
            frame = frame.iloc[0:0]
        frame = frame.reset_index(drop=True)
        frame.attrs["notes"] = [*plan.notes, *_clock_hours(frame, plan, self)]
        frame.attrs["sql"] = statements
        frame.attrs["requests"] = [{"metrics": list(p.metrics), "grain": p.grain, "reason": p.reason}
                                   for p in plan.parts]
        frame.attrs["join_on"] = list(plan.group_by)
        return frame

    # ---- what the Metrics page and the pickers show --------------------------------------

    def shared_dimensions(self, metrics: Sequence[str], mode: str = "all") -> list[DimensionInfo]:
        """The dimensions and entities the metrics share ("all"), or that any of
        them has ("any", each listing which), grouped by join path: time first,
        then by path (Part 12, 12.2.7). Entities that name single rows are left out."""
        metrics = list(dict.fromkeys(metrics))
        for name in metrics:
            self.check_metric(name)
        if mode not in ("all", "any"):
            raise ProjectError("mode is all or any.")
        found: dict[str, dict] = {}
        for name in metrics:
            own: dict[str, dict] = {}
            with self._compiling:
                items = self._mf.simple_dimensions_for_metrics([name])
            for item in items:
                time = _value(item.type) == "time"
                key = item.granularity_free_dunder_name if time else item.dunder_name
                path = tuple(link.element_name for link in item.entity_links or ())
                own[key] = {"name": key, "label": self._time_label(key, item) if time else
                            (item.label or self.dimension_label(key)), "kind": "time" if time else "category",
                            "path": path, "base_grain": self.time_dimensions_of(name).get(key) if time else None}
            rows = self.row_entities(name)
            reached = self.entity_paths(name)
            for entity in self.entities(name):
                if entity in rows:
                    continue
                full = reached.get(entity, entity)  # channel__channel_group: a key two joins away
                own[full] = {"name": full, "label": f"{self.dimension_label(entity)} key", "kind": "entity",
                             "path": tuple(full.split("__")), "base_grain": None}
            for key, entry in own.items():
                found.setdefault(key, {**entry, "metrics": []})["metrics"].append(name)
        shared = [e for e in found.values() if mode == "any" or len(e["metrics"]) == len(metrics)]
        if mode == "all":  # a time dimension's grains are the coarsest base grain of all of them
            for entry in shared:
                if entry["kind"] == "time":
                    grains = [self.time_dimensions_of(m).get(entry["name"]) for m in metrics]
                    entry["base_grain"] = max((g for g in grains if g in GRAINS), key=GRAINS.index, default="day")
        order = {"time": 0, "category": 1, "entity": 2}
        shared.sort(key=lambda e: (e["kind"] != "time", e["path"] if e["kind"] != "time" else (),
                                   order[e["kind"]], e["name"] if e["kind"] != "time" else e["name"] != "metric_time"))
        return [DimensionInfo(e["name"], e["label"], e["kind"], () if e["kind"] == "time" else e["path"],
                              e["base_grain"], tuple(e["metrics"])) for e in shared]

    def entity_paths(self, metric: str) -> dict[str, str]:
        """Each entity a metric reaches through others, by name, with the name a
        group-by gives it: {"channel_group": "channel__channel_group"} (12.2.7).
        MetricFlow lists such an entity by its own name only; the path comes from
        the dimensions that join through it. One the metric's own table has too
        keeps its own name."""
        self.check_metric(metric)
        cache = self.__dict__.setdefault("_entity_paths", {})
        if metric not in cache:
            with self._compiling:
                items = self._mf.simple_dimensions_for_metrics([metric])
            joins = [[link.element_name for link in item.entity_links or ()] for item in items]
            direct = {links[0] for links in joins if links}
            found: dict[str, str] = {}
            for links in joins:
                for i in range(1, len(links)):
                    if links[i] not in direct:
                        found.setdefault(links[i], "__".join(links[: i + 1]))
            cache[metric] = found
        return dict(cache[metric])

    def _time_label(self, key: str, item: object) -> str:
        if key == "metric_time":
            return "Date"
        return getattr(item, "label", None) or self.dimension_label(key)

    def definition(self, name: str) -> dict:
        """A metric's definition and model, for GET /metrics/{name}:
        {"definition": {"type", "numerator", "denominator", "expr", "filter", ...},
         "model": {"semanticModel", "relation", "file"}}."""
        self.check_metric(name)
        metric = self._lookup.metric_lookup.get_metric(MetricReference(element_name=name))
        params, kind = metric.type_params, _value(metric.type)
        filters = [f.where_sql_template for f in getattr(metric.filter, "where_filters", None) or []]
        found: dict = {"type": kind, "numerator": None, "denominator": None, "expr": params.expr,
                       "filter": " and ".join(filters) or None, "inputs": self._inputs(name)}
        if kind == "ratio":
            found["numerator"] = params.numerator.name if params.numerator else None
            found["denominator"] = params.denominator.name if params.denominator else None
        aggregation = params.metric_aggregation_params
        if aggregation is not None:
            found["agg"] = _value(aggregation.agg)
        leaves = sorted(self._leaves(name, set()))
        model = None
        for leaf in [name, *leaves]:
            try:
                leaf_params = self._lookup.metric_lookup.get_metric(MetricReference(element_name=leaf)).type_params
            except Exception:  # noqa: BLE001 (a metric MetricFlow can't place)
                continue
            if leaf_params.metric_aggregation_params is not None:
                model = leaf_params.metric_aggregation_params.semantic_model
                break
        relation = None
        for semantic in self._lookup.semantic_manifest.semantic_models:
            if semantic.name == model:
                relation = semantic.node_relation.relation_name
        return {"definition": found, "model": {"semanticModel": model, "relation": relation,
                                               "file": self._metric_file(name)}}

    def _metric_file(self, name: str) -> str | None:
        """The file that defines a metric, from dbt's manifest kept with the build
        (data/dbt_manifest.json), relative to the project: pipeline/models/metrics.yml."""
        import json

        path = self.manifest.parent / "dbt_manifest.json"
        try:
            nodes = json.loads(path.read_text(encoding="utf-8")).get("metrics") or {}
        except (OSError, ValueError, AttributeError):
            return None
        for node in nodes.values() if isinstance(nodes, dict) else ():
            if isinstance(node, dict) and node.get("name") == name and node.get("original_file_path"):
                return f"pipeline/{str(node['original_file_path']).replace(chr(92), '/')}"
        return None

    def time_range(self, metric: str) -> tuple[date, date] | None:
        """The first and last period a metric has a value for, or None. Running it
        also proves the metric runs (the build's check)."""
        grain = self.min_grain(metric)
        column = f"metric_time__{grain}"
        [sql] = self.sql([metric], [column])
        dialect = self.warehouse.dialect
        time, value = quote_alias(column, dialect), quote_alias(metric, dialect)  # Snowflake folds to upper case
        wrapped = f"select min({time}), max({time}) from ({sql}) q where {value} is not null"
        row = self.warehouse.sql(wrapped).iloc[0].tolist()
        if row[0] is None or row[0] != row[0]:  # None or NaT
            return None
        return pd.Timestamp(row[0]).date(), pd.Timestamp(row[1]).date()

    @contextmanager
    def connect(self) -> Iterator[object]:
        """A cursor on the warehouse, for one query (kept for older callers)."""
        with self.warehouse.cursor() as cursor:
            yield cursor

    def close(self) -> None:
        if self._owns_warehouse:
            self.warehouse.close()


MAX_MANIFEST_ITEMS = 10_000  # metrics, and measures: MetricFlow's transforms grow with their product
# The proxy-metric rule's notes ("should not have an expr set...") are for dbt's
# authors, and would print on every query of a project in the older measures format.
logging.getLogger("metricflow_semantic_interfaces.transformations.fix_proxy_metrics").setLevel(logging.ERROR)


def _parse_manifest(manifest: Path):
    """The semantic manifest dbt wrote, with the transforms MetricFlow's own dbt
    integration applies: dbt's file leaves count and median metrics, and the older
    measures format, for the reader to convert. A bundle's manifest is someone
    else's file, so its size is checked before the transforms run. A file that
    can't be read (gone, not UTF-8, not JSON or cut short while dbt writes it, not
    a manifest) is a ProjectError, so whoever loads the metrics treats the build as
    not built: the dashboard API's 409, the MCP page's status. Its first line says
    why, which the 409 quotes; the second, what to do."""
    import json

    from metricflow_semantic_interfaces.implementations.semantic_manifest import PydanticSemanticManifest
    from metricflow_semantics.model.dbt_manifest_parser import transform_dbt_generated_manifest

    try:
        raw = json.loads(manifest.read_bytes().decode("utf-8"))
    except RecursionError:
        raise ProjectError(f"{manifest.name} nests too deeply to be dbt's metrics. Run ml build again.") from None
    except OSError as error:  # gone between the check and the read, a folder, no permission
        raise ProjectError(f"{manifest.name} can't be opened ({error.strerror or type(error).__name__})"
                           "\nRun ml build again.") from None
    except UnicodeDecodeError as error:
        raise ProjectError(f"{manifest.name} isn't UTF-8 text ({_first_line(error)})\nRun ml build again.") from None
    except ValueError as error:  # json's JSONDecodeError: a file cut short while dbt writes it, say
        raise ProjectError(f"{manifest.name} is cut short or isn't JSON ({_first_line(error)})"
                           "\nRun ml build again.") from None

    def count(items: object) -> int:
        return len(items) if isinstance(items, list) else 0  # the wrong type is pydantic's to refuse

    metrics = raw.get("metrics") if isinstance(raw, dict) else None
    models = raw.get("semantic_models") if isinstance(raw, dict) else None
    measures = sum(count(m.get("measures")) for m in models if isinstance(m, dict)) if isinstance(models, list) else 0
    for count_of, what in ((count(metrics), "metrics"), (measures, "measures")):
        if count_of > MAX_MANIFEST_ITEMS:
            raise ProjectError(f"{manifest.name} has {count_of:,} {what}; ml serves at most {MAX_MANIFEST_ITEMS:,}.")
    try:
        parsed = PydanticSemanticManifest.parse_obj(raw)
    except ValueError as error:  # not a manifest: pydantic's ValidationError
        raise ProjectError(f"{manifest.name} isn't dbt's metrics ({_first_line(error)})\nRun ml build again.") from None
    try:
        return transform_dbt_generated_manifest(parsed)
    except Exception as error:  # a manifest from another dbt
        raise ProjectError(f"{manifest.name} can't be read as dbt's metrics ({_first_line(error)}). Run ml build again.") \
            from None


def _first_line(error: BaseException) -> str:
    """The first line of what an error says, at most 300 characters."""
    return (str(error).strip().splitlines() or [type(error).__name__])[0][:300]


def _ordered(sql: str, order_by: Sequence[str], limit: int | None) -> str:
    """`select * from (<sql>) ordered order by spend desc nulls last, brand__name asc
    nulls last limit 4` (12.2.6). The names are result columns the planner checked,
    left unquoted (they match DIMENSION_NAME) so a warehouse that upper-cases
    MetricFlow's aliases upper-cases these the same way."""
    terms = []
    for item in order_by:
        name = item[1:] if item.startswith("-") else item
        if not planner.is_name(name):
            raise ProjectError(f"Can't order by {name[:80]!r}.")
        terms.append(f"{name} {'desc' if item.startswith('-') else 'asc'} nulls last")
    text = f"select * from (\n{sql}\n) ordered\norder by {', '.join(terms)}"
    if limit is not None:
        text += f"\nlimit {int(limit)}"
    return text


def _mf_message(metrics: Sequence[str], error: Exception) -> str:
    """MetricFlow's message without its scaffolding, naming the metrics and the
    input it couldn't place."""
    text = str(error)
    message = text.split("Message:", 1)[1] if "Message:" in text else text
    for end in ("Common issues are:", "Suggestions:", "Query Input:", "Issue Location:", "Got exception:", "Error #2"):
        message = message.split(end, 1)[0]
    message = " ".join(message.split()).rstrip(".:") + "."
    found = re.search(r"Object Builder Input:\s*(\S[^\n]*)", text)
    if found:
        message += f" It couldn't place {found.group(1).strip()}."
    named = ", ".join(metrics) if metrics else "This query"
    return f"{named}: {message}"


def _within(frame: pd.DataFrame, plan: planner.Plan, engine: Engine) -> pd.DataFrame:
    """Drops rows of periods that start after the range's last day: a week stored
    by week, shown by month, or a running total over a time spine, can put a period
    there that holds no day of the range."""
    if plan.end is None or not len(frame):
        return frame
    for column in plan.group_by:
        dimension, _, grain = column.rpartition("__")
        if dimension == plan.time and grain in GRAINS and column in frame.columns:
            days = pd.to_datetime(frame[column]).dt.date
            frame = frame[days.isna() | (days <= plan.end)]
    return frame


def _clock_hours(frame: pd.DataFrame, plan: planner.Plan, engine: Engine) -> list[str]:
    """V27: a time stored without a zone is the project's clock time, so the hour a
    fall-back night repeats is one hour in the data. Says so when a result by hour,
    minute or second holds that hour."""
    zone = getattr(engine.warehouse, "timezone", None)
    if not zone or not len(frame):
        return []
    from zoneinfo import ZoneInfo

    tz, notes = ZoneInfo(zone), []
    for column in plan.group_by:
        if column.rpartition("__")[2] not in SUBDAY or column not in frame.columns:
            continue
        values = frame[column].dropna()
        if not len(values) or not pd.api.types.is_datetime64_any_dtype(values) or values.dt.tz is not None:
            continue  # instants keep the two hours apart
        hours = set(values.dt.floor("h"))
        for night, hour in _fall_backs(values.min().date(), values.max().date(), tz):
            if pd.Timestamp(datetime.combine(night, hour)) in hours:
                labels = [engine.metrics[m].label for m in plan.metrics if m in engine.metrics] or ["The data"]
                who = labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]
                verb = "is" if len(labels) == 1 else "are"
                notes.append(f"{who} {verb} stored as clock time, without a time zone, so the two "
                             f"{hour:%H:%M} hours of {night.day} {night:%b} show as one.")
    return notes


def _fall_backs(first: date, last: date, tz) -> list[tuple[date, time]]:
    """The days from `first` to `last` whose clocks go back, each with the hour that
    repeats (01:00 in Los Angeles, 02:00 in Berlin)."""
    found, day = [], first
    while day <= last:
        start = datetime.combine(day, time(0), tzinfo=tz).astimezone(timezone.utc)
        end = datetime.combine(day + timedelta(days=1), time(0), tzinfo=tz).astimezone(timezone.utc)
        moment = start
        while end - start > timedelta(hours=24) and moment < end:
            later = moment + timedelta(hours=1)
            if later.astimezone(tz).utcoffset() < moment.astimezone(tz).utcoffset():
                found.append((day, later.astimezone(tz).time().replace(minute=0, second=0, tzinfo=None)))
                break
            moment = later
        day += timedelta(days=1)
    return found


def _keep_last(frame: pd.DataFrame, part: planner.Part, keep_on: date | datetime | None) -> pd.DataFrame:
    """A one-number part: the rows of the range's last period, without the time column.
    By hour, minute or second `keep_on` is that period's first instant, compared on
    UTC's clock (the two 01:00s of a fall-back night are two periods)."""
    column = part.keep_last
    if len(frame) and isinstance(keep_on, datetime):
        stamps = pd.to_datetime(frame[column])
        if stamps.dt.tz is None:  # clock time: the zone's
            stamps = stamps.dt.tz_localize(keep_on.tzinfo, ambiguous="NaT", nonexistent="NaT")
        frame = frame[stamps.dt.tz_convert("UTC") == pd.Timestamp(keep_on).tz_convert("UTC")]
    elif len(frame):
        days = pd.to_datetime(frame[column]).dt.date
        frame = frame[days == keep_on]
    frame = frame.drop(columns=[column])
    if not len(frame) and len(frame.columns) == len(part.metrics):  # one number, and no value that day
        frame = pd.DataFrame({m: [float("nan")] for m in part.metrics})
    return frame


def _merge(frames: list[pd.DataFrame], group_by: list[str]) -> pd.DataFrame:
    if not group_by:
        return pd.concat([f.reset_index(drop=True).head(1) for f in frames], axis=1)
    frames = _one_clock(frames, group_by)
    merged = frames[0]
    for frame in frames[1:]:
        merged = merged.merge(frame, on=group_by, how="outer")
    return merged


def _one_clock(frames: list[pd.DataFrame], group_by: list[str]) -> list[pd.DataFrame]:
    """A metric stored by timestamp gives periods with a time zone, one stored by day (its own
    forecast, say) gives them without, and pandas won't join the two. Where they meet, the
    periods are days or longer, since the daily metric has nothing finer, so the project's
    clock time is enough: the zone is dropped."""
    for column in group_by:
        zoned = [isinstance(f[column].dtype, pd.DatetimeTZDtype) if column in f.columns else None for f in frames]
        if True in zoned and False in zoned:
            frames = [f.assign(**{column: f[column].dt.tz_localize(None) if has else pd.to_datetime(f[column])})
                      if has is not None else f for f, has in zip(frames, zoned)]
    return frames


def _sort_and_cut(frame: pd.DataFrame, order_by: Sequence[str], limit: int | None) -> pd.DataFrame:
    keys, ascending = [], []
    for name in order_by:
        column = name[1:] if name.startswith("-") else name
        if column in frame.columns:
            keys.append(column)
            ascending.append(not name.startswith("-"))
    if keys:
        frame = frame.sort_values(keys, ascending=ascending, na_position="last", kind="stable")
    return frame.head(limit) if limit is not None else frame
