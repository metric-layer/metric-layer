"""The dbt Cloud engine: metrics from dbt Cloud's Semantic Layer (contract Part 12,
NEW-1.5, NEW-1.13).

`DbtCloudEngine(snapshot, settings, limits)` implements P1-api's EngineAPI, so
every surface (the page, `ml query`, MCP, the query API, the AI builder) works on
dbt Cloud's metrics unchanged. What the metrics are comes from the synced
snapshot, with no network: names, labels, dimensions, entities, grains. Queries
go through ml's own planner, as they do on the local engine, and each planned
request is one `createQuery` (a daily and a weekly metric in one line are two),
run at most `settings.concurrency` at a time, the whole query within
`settings.timeout_seconds`. Results are read as JSON (at most 1,001 rows a
block), column names as asked for, time columns as datetimes.

dbt Cloud runs metric queries only, so this engine runs none of ml's own SQL:
capabilities say sql, bound_sql, plan, nulls_last, builds and predictions are
off, and metered (dbt bills queried metrics) is on. Ordered results follow
NEW-12's rule: up to max_rows + 1 rows without dbt's order, sorted and cut here
(blanks last, ties broken), and only when there are more, dbt Cloud's orderBy and
limit, with a note.
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from .. import planner
from ..engine import Capabilities, DimensionInfo, Explained, MetricInfo, _frozen_meta, _keep_last, _mapping, \
    _merge, _sort_and_cut, _within
from ..files import ProjectError, suggestion
from ..ranges import GRAINS, period_start
from . import snapshot as snapshots
from . import where as writer
from .client import Client, GroupBy, OrderBy, QuerySpec, lower_columns

if TYPE_CHECKING:
    import pandas as pd

    from ..targets import DbtCloudSettings
    from ..warehouse import ServingLimits

NO_METRICS = "No metrics yet. Run ml dbt-cloud sync to fetch them."
ORDER_NOTE = "On dbt Cloud, rows with no value may come first in a descending order."
VALUES_TRUNCATED = "More than {count:,} values: type the exact value."
LINEAGE = "lineage.json"


class DbtCloudEngine:
    """EngineAPI over a synced snapshot and dbt Cloud's API."""

    def __init__(self, snapshot: snapshots.Snapshot | Path | str, settings: DbtCloudSettings,
                 limits: ServingLimits | None = None, *, lineage: Path | None = None, local: bool = False,
                 client: Client | None = None, check_environment: bool = True):
        from ..warehouse import ServingLimits

        if not isinstance(snapshot, snapshots.Snapshot):
            snapshot = snapshots.load(Path(snapshot))
        self.snapshot = snapshot
        self.manifest = snapshot.path  # what catalog.write reads, "as it reads a semantic manifest's"
        self.settings = settings
        self.limits = limits or ServingLimits()
        self.warehouse = None  # no warehouse: metrics come from dbt Cloud's API
        self.locked = True
        self.dialect = snapshot.dialect or "UNKNOWN"
        self.calendar = None
        if check_environment and snapshot.environment_id is not None \
                and int(snapshot.environment_id) != int(settings.environment_id):
            raise ProjectError(f"This sync was made for dbt Cloud environment {snapshot.environment_id}; this target "
                               f"reads {settings.environment_id}. Run ml dbt-cloud sync again.")
        self._lineage_file = Path(lineage) if lineage is not None else \
            (snapshot.path.parent / LINEAGE if snapshot.path is not None else None)
        has_lineage = self._lineage_file is not None and self._lineage_file.is_file()
        self.capabilities = Capabilities(sql=False, bound_sql=False, plan=False, nulls_last=False, builds=False,
                                         predictions=False, saved_queries=True, lineage=has_lineage, metered=True)
        self._client = client or Client(settings, local=local, api=snapshot.api)
        self._entity_names = frozenset(snapshot.entities)
        self._lock = threading.Lock()
        self._values: dict[str, tuple[list[str], bool]] = {}
        self._values_flights: dict[str, threading.Lock] = {}  # one query per dimension at a time
        self._lineage: tuple[object, dict] | None = None
        self._last_days: dict[str, date | None | bool] = {}
        self.time_dimensions: set[str] = set()
        self.dimension_labels: dict[str, str] = {}
        self._dimensions: dict[str, list[str]] = {}
        self._times: dict[str, dict[str, str]] = {}
        for name, entry in snapshot.dimensions.items():
            self.dimension_labels[name] = entry.get("label") or ""
        self.metrics: dict[str, MetricInfo] = {}
        self._mixed: dict[str, tuple[str, str, str]] = {}  # filled once every metric is read
        for name, entry in snapshot.metrics.items():
            self.metrics[name] = self._info(entry)
            self._index(name, entry)
        for name in self.metrics:
            needs, note = self._over_time(name, set())
            one_of = self.metrics[name].one_of
            if one_of is None:
                inherited = self._inherited_one_of(name, set())
                if inherited and inherited["dimension"] in self.dimensions(name):
                    one_of = inherited
            self.metrics[name] = replace(self.metrics[name], needs_time=needs, time_note=note, one_of=one_of)
        self._mixed = {name: found for name in self.metrics if (found := self._mixes(name, set()))}
        self._unwritable: dict[str, str] = {}  # metrics whose one_of default dbt Cloud's writer refuses
        for name, info in self.metrics.items():
            if info.one_of:
                try:
                    self.literal(info.one_of["default"])
                except ProjectError as error:
                    self._unwritable[name] = (f"{name} is always filtered to {info.one_of['dimension']} = "
                                              f"{str(info.one_of['default'])[:40]!r}, which can't be sent: {error}")

    # ---- what the metrics are -------------------------------------------------------

    def _info(self, entry: dict) -> MetricInfo:
        name = entry["name"]
        meta = dict(entry.get("meta") or {})
        label = entry.get("label")
        decimals = meta.get("decimals")
        grains = snapshots.ml_grains(entry.get("grains") or [])
        return MetricInfo(
            name=name,
            label=label if label and label != name else name.replace("_", " ").capitalize(),
            description=entry.get("description") or "",
            format=str(meta.get("format", "count")),
            predicted=False,  # predictions write tables; dbt Cloud's API only reads (NEW-1.2)
            kind=str(entry.get("type") or "simple").lower(),
            agg=entry.get("agg"),
            predicts=None,
            base_grain=grains[0] if grains else "day",
            decimals=decimals if isinstance(decimals, int) and not isinstance(decimals, bool) else None,
            currency=meta.get("currency"),
            one_of=_mapping(meta.get("one_of")) or _mapping(meta.get("currency")),
            meta=_frozen_meta(meta),
        )

    def _index(self, name: str, entry: dict) -> None:
        base = self.metrics[name].base_grain
        names, times = set(), {planner.METRIC_TIME: base}
        for dimension in entry.get("dimensions") or []:
            info = self.snapshot.dimensions.get(dimension) or {}
            if info.get("type") == "TIME":
                if dimension == planner.METRIC_TIME:
                    column = f"{planner.METRIC_TIME}__{base}"
                    names.add(column)
                    self.time_dimensions.add(column)
                    self.dimension_labels.setdefault(column, "")
                    continue
                grains = snapshots.ml_grains(info.get("grains") or [])
                times[dimension] = grains[0] if grains else "day"
                self.time_dimensions.add(dimension)
            names.add(dimension)
        self._times[name] = times
        self._dimensions[name] = sorted(names)

    def _entry(self, name: str) -> dict:
        return self.snapshot.metrics[name]

    def _inputs(self, name: str) -> list[str]:
        params = self._entry(name).get("type_params") or {} if name in self.snapshot.metrics else {}
        return [ref["name"] for ref in params.get("inputs") or []]

    def _input_refs(self, name: str) -> list[dict]:
        params = self._entry(name).get("type_params") or {} if name in self.snapshot.metrics else {}
        return list(params.get("inputs") or [])

    def _over_time(self, name: str, seen: set[str]) -> tuple[bool, str | None]:
        """Whether a metric needs a time group-by (2.4.2 rule 11), and what its value
        on a day is, as the local engine says it."""
        if name in seen or name not in self.snapshot.metrics:
            return False, None
        seen.add(name)
        entry = self._entry(name)
        kind = str(entry.get("type") or "").lower()
        params = entry.get("type_params") or {}
        if kind == "cumulative":
            word = self._running_word(entry)
            window = params.get("window")
            if window:
                return True, f"a {window['count']}-{window['granularity']} {word}"
            if params.get("grain_to_date"):
                return True, f"{params['grain_to_date']} to date"
            return True, "a running total" if word == "running total" else f"an all-time {word}"
        if kind == "derived":
            for ref in params.get("inputs") or []:
                window = ref.get("offset_window")
                if window:
                    count, grain = window["count"], window["granularity"]
                    return True, f"from {count} {grain}{'s' * (count != 1)} earlier"
                if ref.get("offset_to_grain"):
                    return True, f"from the start of the {ref['offset_to_grain']}"
        if kind in ("derived", "ratio"):
            for item in self._inputs(name):
                needs, note = self._over_time(item, seen)
                if needs:
                    return True, note
        return False, None

    def _running_word(self, entry: dict) -> str:
        params = entry.get("type_params") or {}
        agg = None
        inputs = params.get("inputs") or []
        if inputs and inputs[0]["name"] in self.snapshot.metrics:
            agg = self.snapshot.metrics[inputs[0]["name"]].get("agg")
        elif params.get("measure"):
            aggs = {m.get("agg") for model in self.snapshot.semantic_models for m in model.get("measures") or []
                    if m.get("name") == params["measure"]}
            agg = aggs.pop() if len(aggs) == 1 else None
        return {"average": "average", "max": "maximum", "min": "minimum", "median": "median",
                "percentile": "percentile", "count_distinct": "count of distinct values"}.get(agg or "", "running total")

    def _mixes(self, name: str, seen: set[str]) -> tuple[str, str, str] | None:
        if name in seen or self.metrics[name].one_of is not None:
            return None
        seen.add(name)
        for ref in self._input_refs(name):
            info = self.metrics.get(ref["name"])
            if info is None:
                continue
            if info.one_of is not None:
                dimension = info.one_of["dimension"]
                if not any(planner.pins_one_value(t, dimension) for t in ref.get("filter") or []):
                    return ref["name"], dimension, info.one_of["default"]
            elif found := self._mixes(ref["name"], seen):
                return found
        return None

    def _inherited_one_of(self, name: str, seen: set[str]) -> Mapping | None:
        if name in seen:
            return None
        seen.add(name)
        for item in self._inputs(name):
            info = self.metrics.get(item)
            found = (info.one_of if info else None) or self._inherited_one_of(item, seen)
            if found:
                return found
        return None

    def check_metric(self, name: str) -> None:
        if not self.metrics:
            raise ProjectError(NO_METRICS)
        if name not in self.metrics:
            raise ProjectError(f"No metric named {name}.{suggestion(str(name), list(self.metrics))}")
        if name in self.__dict__.get("_unwritable", {}):
            raise ProjectError(self._unwritable[name])
        if name in self._mixed:
            item, dimension, default = self._mixed[name]
            raise ProjectError(
                f"{name} is made of {item}, which is in one {dimension} at a time, but {name} can't be grouped or "
                f"filtered by {dimension}, so it would add them together. In {name}'s definition, give {item} a "
                f"filter that keeps one value, like filter: \"{{{{ Dimension('{dimension}') }}}} = '{default}'\".")

    def min_grain(self, metric: str) -> str:
        self.check_metric(metric)
        return self.metrics[metric].base_grain

    def dimensions(self, metric: str) -> list[str]:
        self.check_metric(metric)
        return list(self._dimensions[metric])

    def time_dimensions_of(self, metric: str) -> dict[str, str]:
        self.check_metric(metric)
        return dict(self._times[metric])

    def is_time_column(self, name: str, metrics: Sequence[str] = ()) -> bool:
        if name == planner.METRIC_TIME or name.startswith(f"{planner.METRIC_TIME}__"):
            return True
        base, _, grain = name.rpartition("__")
        for metric in metrics:
            times = self.time_dimensions_of(metric)
            if name in times or (grain in GRAINS and base in times):
                return True
        return False

    def entities(self, metric: str) -> list[str]:
        self.check_metric(metric)
        return list(self._entry(metric).get("entities") or [])

    def row_entities(self, metric: str) -> set[str]:
        """Entities left out of lists for people and of filters: those naming the
        metric's own rows, and every entity that doesn't name a thing (2.4.4's
        dimension_like, from the Discovery API's semantic models; without them,
        no entity is a filter, NEW-1.4)."""
        entry = self._entry(metric) if metric in self.snapshot.metrics else {}
        self.check_metric(metric)
        rows = set(entry.get("row_entities") or [])
        return rows | {e for e in entry.get("entities") or [] if not self.snapshot.entities.get(e, {}).get("dimension_like")}

    def dimension_label(self, name: str) -> str:
        label = self.dimension_labels.get(name)
        if not label and name.rpartition("__")[2] in GRAINS:
            label = self.dimension_labels.get(name.rpartition("__")[0])
        return label or name.split("__")[0].replace("_", " ").capitalize()

    def entity_paths(self, metric: str) -> dict[str, str]:
        """Each entity a metric reaches through others, with the name a group-by
        gives it ({"channel_group": "channel__channel_group"}), from its dimensions'
        names (12.2.7). One the metric's own table has too keeps its own name."""
        joins = [name.split("__")[:-1] for name in self.dimensions(metric)]
        direct = {links[0] for links in joins if links}
        found: dict[str, str] = {}
        for links in joins:
            for i in range(1, len(links)):
                if links[i] not in direct:
                    found.setdefault(links[i], "__".join(links[: i + 1]))
        return found

    # ---- writing filters (NEW-1.5) -----------------------------------------------------

    def template(self, name: str) -> str:
        return planner.template_text(name, self._entity_names)

    def literal(self, value: str) -> str:
        return writer.literal(str(value), self.dialect)

    def check_dimension(self, name: str, metrics: Sequence[str]) -> None:
        base, _, grain = name.rpartition("__")
        if name.startswith(planner.METRIC_TIME) and name != planner.METRIC_TIME \
                and not (base == planner.METRIC_TIME and grain in GRAINS):
            raise ProjectError(f"{name} isn't a time column. Use metric_time__ with one of: {', '.join(GRAINS)}.")
        for metric in metrics:
            times = self.time_dimensions_of(metric)
            if name in times:
                continue
            if grain in GRAINS and base in times:
                stored = times[base]
                if GRAINS.index(grain) < GRAINS.index(stored):
                    label = self.metrics[metric].label
                    raise ProjectError(f"{label} is stored by {stored}, so it can't be shown by {grain}. Use grain: {stored}.")
                continue
            known = self.dimensions(metric) + self.entities(metric) + list(self.entity_paths(metric).values())
            if name not in known:
                raise ProjectError(f"{metric} can't be grouped by {name}.{suggestion(name, known)}")

    # ---- running queries -------------------------------------------------------------------

    def plan(self, metrics: Sequence[str] | str, group_by: Sequence[str] = (), **options) -> planner.Plan:
        if isinstance(metrics, str):
            metrics = [metrics]
        return planner.plan(self, metrics, group_by, **options)

    def _group(self, name: str, metrics: Sequence[str]) -> GroupBy:
        """A group-by column as dbt Cloud takes it: metric_time__week ->
        {name: metric_time, grain: WEEK}; brand__name and brand as they are."""
        base, _, grain = name.rpartition("__")
        if grain in GRAINS and base and (base == planner.METRIC_TIME or
                                         any(base in self.time_dimensions_of(m) for m in metrics)):
            return GroupBy(base, grain.upper())
        return GroupBy(name)

    def _order(self, items: Sequence[object], part: planner.Part) -> tuple[OrderBy, ...]:
        found = []
        for item in items:
            if not isinstance(item, str):
                raise ProjectError("On dbt Cloud, order by column names, like -gross_adds.")
            descending = item.startswith("-")
            name = item[1:] if descending else item
            if name in part.metrics:
                found.append(OrderBy(name, descending, metric=True))
            else:
                group = self._group(name, part.metrics)
                found.append(OrderBy(group.name, descending, grain=group.grain))
        return tuple(found)

    def _spec(self, part: planner.Part, *, order: bool, limit: int | None) -> QuerySpec:
        return QuerySpec(metrics=tuple(part.metrics),
                         group_by=tuple(self._group(g, part.metrics) for g in part.group_by),
                         where=tuple(part.where),
                         order_by=self._order(part.order_by, part) if order else (),
                         limit=limit)

    def _frame(self, result, part: planner.Part) -> pd.DataFrame:
        import pandas as pd

        frame = lower_columns(result.frame(), [*part.group_by, *part.metrics])
        missing = [c for c in (*part.group_by, *part.metrics) if c not in frame.columns]
        if missing and len(frame):  # never numbers under the wrong name
            raise ProjectError(f"dbt Cloud's answer has no column for {missing[0]}. Run ml dbt-cloud sync again.")
        for column in missing:  # no rows, and dbt Cloud named no columns
            frame[column] = pd.Series(dtype="float64" if column in part.metrics else "object")
        for column in part.group_by:
            if column in frame.columns and self.is_time_column(column, part.metrics):
                frame[column] = pd.to_datetime(frame[column], errors="coerce")
        for column in part.metrics:  # a NUMBER can arrive as text ("1234.50"): numbers, as the local engine's
            if column in frame.columns and not pd.api.types.is_numeric_dtype(frame[column]):
                frame[column] = pd.to_numeric(frame[column], errors="coerce").astype("float64")
        ordered = [c for c in (*part.group_by, *part.metrics) if c in frame.columns]
        return frame[ordered + [c for c in frame.columns if c not in ordered]]

    def _run_part(self, part: planner.Part, deadline: float, single: bool) -> tuple[pd.DataFrame, list[str], list[str]]:
        """One planned request: (frame, the SQL dbt Cloud ran, notes)."""
        max_rows = int(self.limits.max_rows or 1000)
        notes: list[str] = []
        statements: list[str] = []
        ordered = single and bool(part.order_by)
        if not single:  # ml joins, keeps the last day, sorts and cuts: every row, as the local engine reads them
            result = self._client.run(self._spec(part, order=False, limit=None), deadline)
            statements.append(result.sql or "")
            return self._frame(result, part), statements, notes
        if ordered:  # NEW-12: sorted here when it fits, else by dbt Cloud, with a note
            result = self._client.run(self._spec(part, order=False, limit=max_rows + 1), deadline)
            statements.append(result.sql or "")
            frame = self._frame(result, part)
            if len(frame) <= max_rows:
                return _sort_and_cut(frame, part.order_by, part.limit), statements, notes
            cap = max_rows + 1 if part.limit is None else min(part.limit, max_rows + 1)  # the caller sees it was cut
            result = self._client.run(self._spec(part, order=True, limit=cap), deadline)
            statements.append(result.sql or "")
            return self._frame(result, part), statements, [ORDER_NOTE]
        limit = max_rows + 1 if part.limit is None else min(part.limit, max_rows) + 1
        result = self._client.run(self._spec(part, order=False, limit=limit), deadline)
        statements.append(result.sql or "")
        frame = self._frame(result, part)
        if part.limit is not None:
            frame = frame.head(part.limit)
        return frame, statements, notes

    def query(self, metrics: Sequence[str] | str, group_by: Sequence[str] = (), **options) -> pd.DataFrame:
        """Runs a query through dbt Cloud. The frame has the group-by columns, then
        the metrics; attrs hold the notes, the SQL dbt Cloud ran and the requests."""
        import pandas as pd

        plan = self.plan(metrics, group_by, **options)
        deadline = self._client.deadline()
        single = not plan.merged
        workers = max(1, min(len(plan.parts), int(self.settings.concurrency or 1)))
        if workers == 1:
            outcomes = [self._run_part(part, deadline, single) for part in plan.parts]
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ml-dbt-cloud") as pool:
                futures = [pool.submit(self._run_part, part, deadline, single) for part in plan.parts]
                outcomes = [future.result() for future in futures]
        frames, statements, notes = [], [], []
        for part, (frame, sql, said) in zip(plan.parts, outcomes):
            statements += sql
            notes += said
            if part.keep_last:
                keep_on = part.keep_on
                if keep_on is None:  # an open range: the last day of the data behind it
                    last = self._last_day(part.metrics[0], deadline)
                    keep_on = period_start(last, part.keep_grain) if last else None
                frame = _keep_last(frame, part, keep_on)
            elif part.clip and len(frame):  # a running total over an open range stops with its data
                column, grain = part.clip
                last = self._last_day(part.metrics[0], deadline)
                if last is not None and column in frame.columns:
                    frame = frame[pd.to_datetime(frame[column]).dt.date <= period_start(last, grain)]
            frames.append(frame)
        frame = _merge(frames, list(plan.group_by)) if len(frames) > 1 else frames[0]
        columns = [*plan.group_by, *plan.metrics]
        ordered = [c for c in columns if c in frame.columns]
        frame = frame[ordered + [c for c in frame.columns if c not in ordered]]
        frame = _within(frame, plan, self)
        if plan.merged:
            frame = _sort_and_cut(frame, plan.order_by, plan.limit)
        elif plan.limit == 0:
            frame = frame.iloc[0:0]
        frame = frame.reset_index(drop=True)
        frame.attrs["notes"] = list(dict.fromkeys([*plan.notes, *notes]))
        frame.attrs["sql"] = statements
        frame.attrs["requests"] = [{"metrics": list(p.metrics), "grain": p.grain, "reason": p.reason}
                                   for p in plan.parts]
        frame.attrs["join_on"] = list(plan.group_by)
        return frame

    def requests(self, metrics: Sequence[str] | str, group_by: Sequence[str] = (), **options) \
            -> list[tuple[planner.Part, Explained]]:
        """Each request a query sends, with the SQL dbt Cloud compiles for it
        (compileSql, which dbt bills like a query): Show SQL."""
        plan = self.plan(metrics, group_by, **options)
        deadline = self._client.deadline()
        single = not plan.merged
        found = []
        for part in plan.parts:
            limit = None
            if single:
                max_rows = int(self.limits.max_rows or 1000)
                limit = min(part.limit, max_rows + 1) if part.limit is not None else None
            spec = self._spec(part, order=single and bool(part.order_by), limit=limit)
            found.append((part, Explained(self._client.compile(spec, deadline), None)))
        return found

    def sql(self, metrics: Sequence[str] | str, group_by: Sequence[str] = (), **options) -> list[str]:
        return [explained.sql for _, explained in self.requests(metrics, group_by, **options)]

    def compile(self, metrics: Sequence[str] | str, group_by: Sequence[str] = (), **options) -> str:
        found = self.requests(metrics, group_by, **options)
        if len(found) == 1:
            return found[0][1].sql
        return "\n\n".join(f"-- {i} of {len(found)}: {', '.join(part.metrics)}\n{explained.sql}"
                           for i, (part, explained) in enumerate(found, 1))

    # ---- values (NEW-1.5, NEW-11) ----------------------------------------------------------

    def _known_names(self) -> set[str]:
        """Every dimension and entity a filter or a values list can name."""
        found = self.__dict__.get("_names")
        if found is None:  # from the snapshot itself: a metric check_metric refuses still has its names
            found = set()
            for metric, names in self._dimensions.items():
                found.update(names, self._entry(metric).get("entities") or ())
                for name in names:
                    links = name.split("__")[:-1]
                    found.update("__".join(links[: i + 1]) for i in range(1, len(links)))
            self.__dict__["_names"] = found
        return found

    def _values_group(self, name: str) -> tuple[GroupBy, str]:
        """A query with no metric names a dimension two joins away by its last hop,
        as MetricFlow takes it (12.2.5): channel__channel_group__owner is grouped
        as channel_group__owner and read back under its own name."""
        if not planner.is_name(name):
            raise ProjectError(f"{str(name)[:80]!r} isn't a dimension name.")
        known = self._known_names()
        if name not in known:
            listed = sorted(n for n in known if not n.startswith(planner.METRIC_TIME))
            raise ProjectError(f"No dimension named {name}.{suggestion(name, listed)}")
        kind, short, path = planner.template_parts(name, self._entity_names)
        return GroupBy(short if path else name), short if path else name

    def _all_values(self, name: str) -> tuple[list[str], bool]:
        """Every value of a dimension (at most values_max), sorted, and whether there
        were more: one dimension-only query, kept for this sync, asked once however
        many blocks want it at the same time."""
        group, column = self._values_group(name)
        with self._lock:
            cached = self._values.get(name)
            if cached is not None:
                return cached
            waiting = self._values_flights.setdefault(name, threading.Lock())
        with waiting:
            with self._lock:
                cached = self._values.get(name)
            if cached is not None:
                return cached
            cap = int(self.settings.values_max or 10_000)
            result = self._client.run(QuerySpec(group_by=(group,), limit=cap + 1))
            frame = lower_columns(result.frame(), [column])
            values = sorted({_text(v) for v in (frame[column] if column in frame.columns else []) if _present(v)})
            found = (values[:cap], len(values) > cap)
            with self._lock:
                self._values[name] = found
            return found

    def values(self, name: str, search: str | None = None, limit: int | None = None) -> list[str]:
        """Values of a dimension, sorted: those containing `search` (any case), at
        most `limit`. Searched and cut here, from the one cached list."""
        values, _ = self._all_values(name)
        if search:
            lowered = search.lower()
            values = [v for v in values if lowered in v.lower()]
        return values[:limit] if limit is not None else list(values)

    def values_truncated(self, name: str) -> bool:
        """Whether the dimension has more values than are fetched (values_max)."""
        return self._all_values(name)[1]

    def values_note(self, name: str) -> str | None:
        if not self.values_truncated(name):
            return None
        return VALUES_TRUNCATED.format(count=int(self.settings.values_max or 10_000))

    def known(self, name: str, picks: Sequence[str]) -> set[str]:
        """Which picked values exist (2.4.4): checked against the cached list, and,
        when that list is cut, with one exact-match query."""
        values, truncated = self._all_values(name)
        have = set(values)
        found = {str(p) for p in picks if str(p) in have}
        missing = [str(p) for p in dict.fromkeys(picks) if str(p) not in have]
        if missing and truncated:
            quoted = [self.literal(value) for value in missing]
            target = self.template(name)
            clause = f"{target} = {quoted[0]}" if len(quoted) == 1 else f"{target} in ({', '.join(quoted)})"
            group, column = self._values_group(name)
            result = self._client.run(QuerySpec(group_by=(group,), where=(clause,), limit=len(missing) + 1))
            frame = lower_columns(result.frame(), [column])
            if column in frame.columns:
                found |= {_text(v) for v in frame[column] if _present(v)} & set(missing)
        return found

    def has_empty_text(self, name: str) -> bool:
        """Whether the dimension holds empty text (Q-EC10), from the values list."""
        return "" in self._all_values(name)[0]

    # ---- the Metrics page and the pickers ---------------------------------------------------

    def shared_dimensions(self, metrics: Sequence[str], mode: str = "all") -> list[DimensionInfo]:
        metrics = list(dict.fromkeys(metrics))
        for name in metrics:
            self.check_metric(name)
        if mode not in ("all", "any"):
            raise ProjectError("mode is all or any.")
        found: dict[str, dict] = {}
        for name in metrics:
            own: dict[str, dict] = {}
            for dimension in self._entry(name).get("dimensions") or []:
                info = self.snapshot.dimensions.get(dimension) or {}
                time = info.get("type") == "TIME"
                key = dimension
                path = tuple(dimension.split("__")[:-1])
                label = ("Date" if key == planner.METRIC_TIME else (info.get("label") or self.dimension_label(key))) \
                    if time else (info.get("label") or self.dimension_label(key))
                own[key] = {"name": key, "label": label, "kind": "time" if time else "category", "path": path,
                            "base_grain": self.time_dimensions_of(name).get(key) if time else None}
            rows = self.row_entities(name)
            reached = self.entity_paths(name)
            for entity in self.entities(name):
                if entity in rows:
                    continue
                full = reached.get(entity, entity)
                own[full] = {"name": full, "label": f"{self.dimension_label(entity)} key", "kind": "entity",
                             "path": tuple(full.split("__")), "base_grain": None}
            for key, entry in own.items():
                found.setdefault(key, {**entry, "metrics": []})["metrics"].append(name)
        shared = [e for e in found.values() if mode == "any" or len(e["metrics"]) == len(metrics)]
        if mode == "all":
            for entry in shared:
                if entry["kind"] == "time":
                    grains = [self.time_dimensions_of(m).get(entry["name"]) for m in metrics]
                    entry["base_grain"] = max((g for g in grains if g in GRAINS), key=GRAINS.index, default="day")
        order = {"time": 0, "category": 1, "entity": 2}
        shared.sort(key=lambda e: (e["kind"] != "time", e["path"] if e["kind"] != "time" else (),
                                   order[e["kind"]], e["name"] if e["kind"] != "time" else e["name"] != planner.METRIC_TIME))
        return [DimensionInfo(e["name"], e["label"], e["kind"], () if e["kind"] == "time" else e["path"],
                              e["base_grain"], tuple(e["metrics"])) for e in shared]

    def definition(self, name: str) -> dict:
        """A metric's definition for its page: from the snapshot, with no file (it
        is defined in dbt Cloud's project)."""
        self.check_metric(name)
        entry = self._entry(name)
        params = entry.get("type_params") or {}
        kind = str(entry.get("type") or "simple").lower()
        found: dict = {"type": kind, "numerator": params.get("numerator"), "denominator": params.get("denominator"),
                       "expr": params.get("expr"), "filter": entry.get("filter"), "inputs": self._inputs(name)}
        if kind == "simple" and entry.get("agg"):
            found["agg"] = entry["agg"]
        models = entry.get("semantic_models") or []
        return {"definition": found, "model": {"semanticModel": models[0] if models else None, "relation": None,
                                               "file": None}}

    def lineage(self) -> dict | None:
        """The synced lineage.json (2.4.10's shape), or None without one."""
        path = self._lineage_file
        if path is None:
            return None
        try:
            info = path.stat()
        except OSError:
            return None
        stamp = (info.st_ino, info.st_size, info.st_mtime_ns)
        with self._lock:
            if self._lineage is not None and self._lineage[0] == stamp:
                return self._lineage[1]
        try:
            graph = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(graph, dict):
            return None
        with self._lock:
            self._lineage = (stamp, graph)
        return graph

    def saved_queries(self) -> dict:
        """dbt Cloud's saved queries, as P7-api's sqlblocks.SavedQuery (12.2's
        saved_query blocks run them through query(), so ml's planner applies)."""
        try:
            from ..sqlblocks import SavedQuery
        except ImportError:  # until P7-api's saved query blocks merge
            return {}
        found = {}
        for item in self.snapshot.saved_queries:
            group_by = tuple(f"{g['name']}__{g['grain'].lower()}" if g.get("grain") else g["name"]
                             for g in item.get("group_by") or [])
            found[item["name"]] = SavedQuery(name=item["name"], metrics=tuple(item.get("metrics") or ()),
                                             group_by=group_by, where=tuple(item.get("where") or ()),
                                             order_by=tuple(item.get("order_by") or ()), limit=item.get("limit"),
                                             label=item.get("label"), description=item.get("description"))
        return found

    def _leaves(self, name: str, seen: set[str]) -> set[str]:
        """The simple metrics a metric is made of."""
        if name in seen or name not in self.snapshot.metrics:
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
        """The last day the data behind a metric reaches: for each simple metric it
        is made of, one request for its latest period with a value (metered, kept
        for this sync). A running total has values on the time spine after it."""
        return self._last_day(metric, self._client.deadline())

    def _last_day(self, metric: str, deadline: float) -> date | None:
        import pandas as pd

        days = []
        for leaf in sorted(self._leaves(metric, set())):
            with self._lock:
                known = self._last_days.get(leaf, False)
            if known is False:
                grain = self.metrics[leaf].base_grain.upper()
                spec = QuerySpec(metrics=(leaf,), group_by=(GroupBy(planner.METRIC_TIME, grain),),
                                 order_by=(OrderBy(planner.METRIC_TIME, True, grain=grain),), limit=1)
                column = f"{planner.METRIC_TIME}__{grain.lower()}"
                frame = lower_columns(self._client.run(spec, deadline).frame(), [column, leaf])
                rows = frame[frame[leaf].notna()] if leaf in frame.columns else frame.iloc[0:0]
                last = pd.to_datetime(rows[column]).max() if column in rows.columns and len(rows) else None
                known = None if last is None or pd.isna(last) else last.date()
                with self._lock:
                    self._last_days[leaf] = known
            if known is not None:
                days.append(known)
        return max(days) if days else None

    def time_range(self, metric: str) -> tuple[date, date] | None:
        return None

    def close(self) -> None:
        self._client.close()


def _text(value: object) -> str:
    """A value as text, as the local engine's cast to varchar gives it: 3, not 3.0;
    true, not True; 2026-12-01 for a day, not 2026-12-01T00:00:00."""
    import pandas as pd

    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if hasattr(value, "isoformat") and not isinstance(value, str):
        if hasattr(value, "hour") and (value.hour, value.minute, value.second, value.microsecond) == (0, 0, 0, 0):
            return value.date().isoformat()
        return value.isoformat(sep=" ") if hasattr(value, "hour") else value.isoformat()
    return str(value)


def _present(value: object) -> bool:
    """Not None and not NaN or NaT."""
    if value is None:
        return False
    try:
        return not bool(value != value)
    except (TypeError, ValueError):
        return True

