"""dbt Cloud's Semantic Layer and Discovery APIs, over GraphQL (contract Part 12,
NEW-1.4, NEW-1.5, NEW-1.8).

Every request is a `POST https://<host>/api/graphql` (the Discovery API:
`https://<discovery host>/graphql`) with `Authorization: Bearer <token>` and the
operation's `environmentId`. Before any connection the host is checked: HTTPS on
port 443, a host name only, and, when DBT_CLOUD_HOSTS is set (the cloud's runner
sets it), one of its patterns. The fake server's `http://127.0.0.1:<port>` is the
one exception (fake.py), refused when DBT_CLOUD_HOSTS is set without
DBT_CLOUD_ALLOW_LOCAL=true. Redirects are never followed.

60 seconds a request; 429 and 5xx are retried 3 times with backoff, honouring
Retry-After, never past the query's deadline. At most `settings.concurrency`
requests are in flight per client (a semaphore): the engine makes one client per
workspace. Errors are sentences (ProjectError, NEW-1.5's table); the token is
never in one, nor in a log line.

Arguments are written into the operation's text, not as variables: the input
types' names aren't documented the same way everywhere (V-CS1), and each value
is written by `_value` (strings as JSON strings, which GraphQL reads the same
way). `introspect()` reads which names this account's schema uses (`orderBy` or
`order`, a grain as an enum or a string, metric fields such as `config`), and
the sync keeps what it found in the snapshot.
"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, Sequence

from ..files import ProjectError
from ..planner import is_name

if TYPE_CHECKING:
    import httpx
    import pandas as pd

    from ..targets import DbtCloudSettings

REQUEST_SECONDS = 60
RETRIES = 3
BACKOFF = (1.0, 2.0, 4.0)
MAX_RETRY_AFTER = 30.0
POLL_DELAYS = (0.25, 0.5, 1.0)  # then 1 s
PAGE_ROWS = 1024  # dbt's page of results
MAX_PAGES = 100
MAX_RESPONSE = 64 * 1024 * 1024
MAX_MESSAGE = 500
LOCAL = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?\Z", re.IGNORECASE)  # targets.DBT_CLOUD_LOCAL_HOST
HOST = re.compile(r"^(?=.{1,253}\Z)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+\Z")
DEFAULT_HOSTS = (  # NEW-1.8: the hosts dbt documents for multi-tenant and cell accounts
    r"^semantic-layer\.cloud\.getdbt\.com$",
    r"^semantic-layer\.(emea|au)\.dbt\.com$",
    r"^[a-z0-9]{1,40}\.semantic-layer\.[a-z0-9-]{2,10}\.dbt\.com$",
    r"^metadata\.cloud\.getdbt\.com$",
    r"^[a-z0-9]{1,40}\.metadata\.[a-z0-9-]{2,10}\.dbt\.com$",
)
STATUSES_DONE = ("SUCCESSFUL", "FAILED")
TOKEN_REFUSED = "dbt Cloud refused the token. An admin can replace it in the environment's settings."
TOKEN_REFUSED_HERE = "dbt Cloud refused the token. Check DBT_CLOUD_TOKEN."
LIMITED = "dbt Cloud is limiting requests. Try again in a minute."


class DbtCloudError(ProjectError):
    """A problem talking to dbt Cloud, as a sentence. `kind`: token, environment,
    failed, deadline, limited, server, network, redirect, refused or host."""

    def __init__(self, message: str, kind: str, status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


# ---- hosts (NEW-1.8) ---------------------------------------------------------------------------------


def allowed_patterns(env: Mapping[str, str] | None = None) -> list[re.Pattern] | None:
    """DBT_CLOUD_HOSTS's patterns (split on spaces, line breaks and commas outside
    braces), or None when it isn't set."""
    env = os.environ if env is None else env
    if "DBT_CLOUD_HOSTS" not in env:
        return None
    text = str(env.get("DBT_CLOUD_HOSTS") or "").strip()
    if not text:  # set but empty: no host, rather than every host
        return []
    found = []
    for pattern in re.split(r"\s+|,(?![^{]*\})", text):
        if not pattern:
            continue
        try:
            found.append(re.compile(pattern))
        except re.error:
            raise ProjectError(f"DBT_CLOUD_HOSTS: {pattern[:80]!r} isn't a pattern.") from None
    return found


def check_host(host: str, scheme: str = "https", env: Mapping[str, str] | None = None) -> None:
    """Refuses a host ml must not connect to, before any connection."""
    env = os.environ if env is None else env
    host = str(host or "")
    if scheme == "http" or LOCAL.match(host):  # only the fake server, on this computer
        patterns = allowed_patterns(env)
        local_ok = patterns is None or str(env.get("DBT_CLOUD_ALLOW_LOCAL", "")).strip().lower() == "true"
        if scheme == "http" and LOCAL.match(host) and local_ok:  # the fake is http; this computer never https
            return
        raise DbtCloudError(f"{host[:80]} isn't a dbt Cloud Semantic Layer host. Copy it from dbt Cloud › "
                            "Account settings › Access URLs.", "host")
    if scheme != "https" or not HOST.match(host) or _ip_like(host) or host.lower() == "localhost" \
            or host.lower().endswith((".internal", ".local", ".localhost")):
        raise DbtCloudError(f"{host[:80]} isn't a dbt Cloud Semantic Layer host. Copy it from dbt Cloud › "
                            "Account settings › Access URLs.", "host")
    patterns = allowed_patterns(env)
    if patterns is not None and not any(p.fullmatch(host.lower()) for p in patterns):
        raise DbtCloudError(f"{host[:80]} isn't a dbt Cloud Semantic Layer host. Copy it from dbt Cloud › "
                            "Account settings › Access URLs.", "host")


def _ip_like(host: str) -> bool:
    """An address however it is spelled (127.1, 0x7f.0.0.1, 2130706433), or a name
    whose last label no domain could have (all digits, or hex)."""
    import socket

    try:
        socket.inet_aton(host)
        return True
    except (OSError, ValueError):
        pass
    last = host.rsplit(".", 1)[-1].lower()
    return re.fullmatch(r"\d+|0x[0-9a-f]*", last) is not None


# ---- writing operations ---------------------------------------------------------------------------------


class Enum(str):
    """A GraphQL enum value, written bare: DAY, TABLE."""


def _value(value: object) -> str:
    """A GraphQL input value. Strings are JSON strings, which GraphQL reads alike."""
    if value is None:
        return "null"
    if isinstance(value, Enum):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
            raise ValueError(f"{value!r} isn't an enum value.")
        return str(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=True)
    if isinstance(value, Mapping):
        parts = []
        for key, item in value.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(key)):
                raise ValueError(f"{key!r} isn't a field name.")
            parts.append(f"{key}: {_value(item)}")
        return "{" + ", ".join(parts) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_value(item) for item in value) + "]"
    raise ValueError(f"{type(value).__name__} can't be sent to dbt Cloud.")


def _arguments(arguments: Mapping[str, object]) -> str:
    return ", ".join(f"{key}: {_value(value)}" for key, value in arguments.items() if value is not None)


@dataclass(frozen=True)
class Api:
    """The names this account's schema uses (V-CS1), as the sync found them."""

    order: str = "orderBy"  # createQuery's and compileSql's argument
    grain: str = "enum"  # GroupByInput.grain: an enum (DAY) or a string ("DAY")
    encoded: bool = True  # jsonResult takes encoded: false
    metric_fields: tuple[str, ...] = ("name", "label", "description", "type", "queryableGranularities",
                                      "requiresMetricTime", "dimensions", "entities", "measures", "filter",
                                      "typeParams", "config")
    dimension_fields: tuple[str, ...] = ("name", "qualifiedName", "type", "label", "description",
                                         "queryableGranularities")
    environment_info: bool = True

    @classmethod
    def from_dict(cls, data: Mapping | None) -> Api:
        data = data or {}
        base = cls()
        return cls(order=data.get("order") if data.get("order") in ("orderBy", "order") else base.order,
                   grain=data.get("grain") if data.get("grain") in ("enum", "string") else base.grain,
                   encoded=data.get("encoded") is not False,
                   metric_fields=tuple(f for f in data.get("metric_fields") or base.metric_fields if isinstance(f, str)),
                   dimension_fields=tuple(f for f in data.get("dimension_fields") or base.dimension_fields
                                          if isinstance(f, str)),
                   environment_info=data.get("environment_info") is not False)

    def as_dict(self) -> dict:
        return {"order": self.order, "grain": self.grain, "encoded": self.encoded,
                "metric_fields": list(self.metric_fields), "dimension_fields": list(self.dimension_fields),
                "environment_info": self.environment_info}


@dataclass(frozen=True)
class GroupBy:
    name: str
    grain: str | None = None  # "DAY"; None for a category, an entity, or a time dimension's own grain


@dataclass(frozen=True)
class OrderBy:
    name: str
    descending: bool = False
    metric: bool = False
    grain: str | None = None


@dataclass(frozen=True)
class QuerySpec:
    """One createQuery or compileSql request."""

    metrics: tuple[str, ...] = ()
    group_by: tuple[GroupBy, ...] = ()
    where: tuple[str, ...] = ()
    order_by: tuple[OrderBy, ...] = ()
    limit: int | None = None
    saved_query: str | None = None

    def arguments(self, environment_id: int, api: Api) -> dict:
        for name in self.metrics:
            if not is_name(name):
                raise ProjectError(f"{str(name)[:80]!r} isn't a metric name.")
        for item in (*self.group_by, *self.order_by):
            if not is_name(item.name):
                what = "metric" if getattr(item, "metric", False) else "dimension"
                raise ProjectError(f"{str(item.name)[:80]!r} isn't a {what} name.")

        def grain(value: str | None) -> object:
            if value is None:
                return None
            return Enum(value.upper()) if api.grain == "enum" else value.upper()

        def group(item: GroupBy) -> dict:
            return {"name": item.name, "grain": grain(item.grain)} if item.grain else {"name": item.name}

        order = []
        for item in self.order_by:
            target = {"metric": {"name": item.name}} if item.metric else {"groupBy": group(GroupBy(item.name, item.grain))}
            order.append({**target, "descending": item.descending})
        found: dict[str, object] = {"environmentId": int(environment_id)}
        if self.saved_query:
            found["savedQuery"] = self.saved_query
        if self.metrics:
            found["metrics"] = [{"name": m} for m in self.metrics]
        if self.group_by:
            found["groupBy"] = [group(g) for g in self.group_by]
        if self.where:
            found["where"] = [{"sql": w} for w in self.where]
        if order:
            found[api.order] = order
        if self.limit is not None:
            found["limit"] = int(self.limit)
        return found


@dataclass
class Result:
    """A finished query: its rows, columns as dbt named them, and the SQL it ran."""

    columns: list[str]
    rows: list[list]
    types: dict[str, str] = field(default_factory=dict)  # column -> "datetime" | "integer" | "number" | …
    sql: str | None = None
    zones: dict[str, str] = field(default_factory=dict)  # column -> its time zone, when dbt's schema names one

    def frame(self) -> pd.DataFrame:
        import pandas as pd

        frame = pd.DataFrame(self.rows, columns=self.columns)
        for column, kind in self.types.items():
            if column not in frame.columns:
                continue
            if kind in ("datetime", "date"):
                parsed = pd.to_datetime(frame[column], errors="coerce", utc=True)
                zone = self.zones.get(column)
                if zone:  # pandas writes aware times in UTC and names their zone: the wall time there
                    try:
                        parsed = parsed.dt.tz_convert(zone)
                    except (ValueError, TypeError, KeyError):
                        pass
                frame[column] = parsed.dt.tz_localize(None)
            elif kind == "integer" and frame[column].notna().all():
                frame[column] = frame[column].astype("int64")
            elif kind == "number":
                frame[column] = pd.to_numeric(frame[column], errors="coerce").astype("float64")
        return frame


# ---- the client -----------------------------------------------------------------------------------------


class Client:
    """One connection pool to a dbt Cloud environment, with its own semaphore."""

    def __init__(self, settings: DbtCloudSettings, *, local: bool = False, api: Api | Mapping | None = None,
                 transport: httpx.BaseTransport | None = None, env: Mapping[str, str] | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        import httpx

        self.settings = settings
        self.local = local  # locally, sentences point at DBT_CLOUD_TOKEN; in the cloud, at the environment's settings
        self.api = api if isinstance(api, Api) else Api.from_dict(api)
        self._env = os.environ if env is None else env
        self._sleep = sleep
        self._clock = clock
        check_host(settings.host, settings.scheme, self._env)
        if settings.discovery_host:
            check_host(settings.discovery_host, settings.scheme, self._env)
        self._semaphore = threading.BoundedSemaphore(max(1, int(settings.concurrency or 1)))
        self.default_deadline: float | None = None  # a sync's: every request within --timeout
        self._http = httpx.Client(transport=transport, timeout=REQUEST_SECONDS, follow_redirects=False,
                                  headers={"User-Agent": "ml (metric-layer)"})

    def close(self) -> None:
        self._http.close()

    # ---- one request ----------------------------------------------------------------

    def _url(self, discovery: bool) -> str:
        host = self.settings.discovery_host if discovery else self.settings.host
        if not host:
            raise DbtCloudError("Set discovery_host (dbt Cloud › Account settings › Access URLs) to see lineage.",
                                "refused")
        return f"{self.settings.scheme}://{host}/graphql" if discovery else f"{self.settings.scheme}://{host}/api/graphql"

    def token_refused(self) -> str:
        return TOKEN_REFUSED_HERE if self.local else TOKEN_REFUSED

    def request(self, document: str, *, discovery: bool = False, deadline: float | None = None,
                retry_network: bool = True, mutation: bool = False) -> dict:
        """POSTs one GraphQL document and returns its `data`. Retries 429 and 5xx
        (and, with retry_network, a lost connection) 3 times with backoff. A
        mutation (createQuery, compileSql) is retried only when dbt Cloud said it
        didn't take it (429, 503), so it never runs, and is billed, twice."""
        import httpx

        url = self._url(discovery)
        host = self.settings.discovery_host if discovery else self.settings.host  # what the sentences name
        if deadline is None:
            deadline = self.default_deadline
        attempt = 0
        while True:
            timeout = REQUEST_SECONDS
            if deadline is not None:
                left = deadline - self._clock()
                if left <= 0:
                    raise self.deadline_error()
                timeout = max(0.1, min(timeout, left))
            status: int | None = None
            wait: float | None = None
            if not self._semaphore.acquire(timeout=timeout):  # the workspace's other requests are slow
                raise self.deadline_error() if deadline is not None else DbtCloudError(
                    f"dbt Cloud didn't answer within {int(timeout)} s.", "network")
            try:
                status, headers, content = self._exchange(url, document, timeout, deadline)
            except httpx.TimeoutException:
                if deadline is not None and deadline - self._clock() <= 0:
                    raise self.deadline_error() from None
                if not retry_network or attempt >= RETRIES:
                    raise DbtCloudError(f"dbt Cloud didn't answer within {int(timeout)} s.", "network") from None
            except httpx.HTTPError as error:
                if not retry_network or attempt >= RETRIES:
                    reason = type(error).__name__.replace("Error", " error").strip().lower()
                    raise DbtCloudError(f"dbt Cloud couldn't be reached ({reason}). Check the host, "
                                        f"{host}, and your connection.", "network") from None
            else:
                if 300 <= status < 400:
                    raise DbtCloudError("dbt Cloud answered with a redirect, which ml doesn't follow. Check the host: "
                                        "copy it from dbt Cloud › Account settings › Access URLs.", "redirect", status)
                if status in (401, 403):
                    raise DbtCloudError(self.token_refused(), "token", status)
                if status == 429 or status >= 500:
                    if attempt >= RETRIES or (mutation and status not in (429, 503)):
                        if status == 429:
                            raise DbtCloudError(LIMITED, "limited", status)
                        raise DbtCloudError(f"dbt Cloud had a problem ({status}). Try again in a minute.", "server",
                                            status)
                    wait = _retry_after(headers.get("Retry-After"))
                elif status == 404:
                    raise DbtCloudError(f"dbt Cloud has no API at {host}. Check the host: copy it from "
                                        "dbt Cloud › Account settings › Access URLs.", "refused", status)
                else:
                    return self._data(status, content)
            finally:
                self._semaphore.release()
            delay = BACKOFF[min(attempt, len(BACKOFF) - 1)]
            if wait is not None:  # as dbt Cloud says, within the deadline
                delay = max(wait, 0.0) if deadline is not None else min(max(wait, 0.0), MAX_RETRY_AFTER)
            if deadline is not None and self._clock() + delay >= deadline:
                if status == 429:
                    raise DbtCloudError(LIMITED, "limited", status)
                raise self.deadline_error()
            self._sleep(delay)
            attempt += 1

    def _exchange(self, url: str, document: str, timeout: float, deadline: float | None) -> tuple[int, Any, bytes]:
        """One POST: (status, headers, body). The body is read in chunks, so a slow
        answer stops at the deadline and a large one at MAX_RESPONSE."""
        with self._http.stream("POST", url, json={"query": document}, timeout=timeout,
                               headers={"Authorization": f"Bearer {self.settings.token}"}) as response:
            chunks, size = [], 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > MAX_RESPONSE:
                    raise DbtCloudError(f"dbt Cloud's answer was over {MAX_RESPONSE // 1024 // 1024} MB.", "refused")
                if deadline is not None and self._clock() > deadline:
                    raise self.deadline_error()
                chunks.append(chunk)
            return response.status_code, response.headers, b"".join(chunks)

    def _data(self, status: int, content: bytes) -> dict:
        try:
            body = json.loads(content.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise DbtCloudError(f"dbt Cloud's answer couldn't be read ({status}).", "server", status) from None
        if not isinstance(body, dict):
            raise DbtCloudError("dbt Cloud's answer couldn't be read.", "server", status)
        errors = body.get("errors")
        if errors:
            message = _message(errors)
            if _token_problem(message):
                raise DbtCloudError(self.token_refused(), "token", status)
            if _unknown_environment(message):
                raise self.environment_error()
            raise DbtCloudError(f"dbt Cloud refused the request: {message}", "refused", status)
        if status >= 400:
            raise DbtCloudError(f"dbt Cloud refused the request ({status}).", "refused", status)
        data = body.get("data")
        return data if isinstance(data, dict) else {}

    def environment_error(self) -> DbtCloudError:
        return DbtCloudError(f"dbt Cloud has no environment {self.settings.environment_id} for this token, or its "
                             "Semantic Layer isn't set up.", "environment")

    def deadline_error(self, seconds: float | None = None) -> DbtCloudError:
        seconds = seconds if seconds is not None else self.settings.timeout_seconds
        return DbtCloudError(f"dbt Cloud took longer than {_seconds(seconds)}, so the query was stopped. "
                             "Narrow the dates or the split.", "deadline")

    def deadline(self, seconds: float | None = None) -> float:
        return self._clock() + float(seconds if seconds is not None else self.settings.timeout_seconds)

    # ---- metadata (not billed) -------------------------------------------------------

    def introspect(self) -> Api:
        """The names this account's schema uses; the documented ones where it
        doesn't say (V-CS1)."""
        document = ('query { query: __type(name: "Query") { fields { name } } '
                    'metric: __type(name: "Metric") { fields { name } } '
                    'dimension: __type(name: "Dimension") { fields { name } } '
                    'mutation: __type(name: "Mutation") { fields { name args { name } } } '
                    'queryResult: __type(name: "QueryResult") { fields { name args { name } } } '
                    'groupBy: __type(name: "GroupByInput") { inputFields { name type { kind name ofType { kind name } } } } }')
        try:
            found = self.request(document)
        except DbtCloudError as error:
            if error.kind in ("token", "environment", "network", "host", "redirect", "deadline", "limited"):
                raise
            return Api()  # no introspection here: the documented names
        base = Api()

        def names(entry: object, key: str = "fields") -> set[str]:
            items = entry.get(key) if isinstance(entry, dict) else None
            return {f.get("name") for f in items or [] if isinstance(f, dict) and isinstance(f.get("name"), str)}

        metric_fields = names(found.get("metric"))
        dimension_fields = names(found.get("dimension"))
        mutation = {f.get("name"): {a.get("name") for a in f.get("args") or [] if isinstance(a, dict)}
                    for f in (found.get("mutation") or {}).get("fields") or [] if isinstance(f, dict)}
        args = mutation.get("createQuery") or set()
        order = "order" if "order" in args and "orderBy" not in args else "orderBy"
        grain = "enum"
        for item in (found.get("groupBy") or {}).get("inputFields") or []:
            if isinstance(item, dict) and item.get("name") == "grain":
                kind = item.get("type") or {}
                inner = kind.get("ofType") or kind if isinstance(kind, dict) else {}
                if (inner.get("kind") or kind.get("kind")) == "SCALAR":
                    grain = "string"
        results = {f.get("name"): {a.get("name") for a in f.get("args") or [] if isinstance(a, dict)}
                   for f in (found.get("queryResult") or {}).get("fields") or [] if isinstance(f, dict)}
        encoded = "encoded" in (results.get("jsonResult") or {"encoded"})
        wanted_metric = list(base.metric_fields)
        if metric_fields:
            if "queryableGranularities" not in metric_fields and "queryableTimeGranularities" in metric_fields:
                wanted_metric[wanted_metric.index("queryableGranularities")] = "queryableTimeGranularities"
            wanted_metric = [f for f in wanted_metric if f in metric_fields or f == "name"]
        wanted_dimension = list(base.dimension_fields)
        if dimension_fields:
            if "queryableGranularities" not in dimension_fields and "queryableTimeGranularities" in dimension_fields:
                wanted_dimension[wanted_dimension.index("queryableGranularities")] = "queryableTimeGranularities"
            wanted_dimension = [f for f in wanted_dimension if f in dimension_fields or f == "name"]
        query_fields = names(found.get("query"))
        return Api(order=order, grain=grain, encoded=encoded, metric_fields=tuple(wanted_metric),
                   dimension_fields=tuple(wanted_dimension),
                   environment_info=not query_fields or "environmentInfo" in query_fields)

    def environment_info(self) -> dict:
        """{"dialect": "SNOWFLAKE"} (the warehouse behind dbt Cloud), or {} where
        this account's schema has no environmentInfo."""
        if not self.api.environment_info:
            return {}
        data = self.request(f"query {{ environmentInfo({_arguments({'environmentId': self._environment()})}) "
                            "{ dialect } }")
        info = data.get("environmentInfo")
        if info is None:
            raise self.environment_error()
        return info if isinstance(info, dict) else {}

    def _environment(self) -> int:
        return int(self.settings.environment_id)

    def metrics_page(self, page: int, size: int = 200) -> dict:
        """One page of metricsPaginated: {"items", "totalPages", "totalItems"}."""
        dimension = " ".join(self.api.dimension_fields)
        fields = []
        for name in self.api.metric_fields:
            if name == "dimensions":
                fields.append(f"dimensions {{ {dimension} }}")
            elif name == "entities":
                fields.append("entities { name type description }")
            elif name == "measures":
                fields.append("measures { name agg expr }")
            elif name == "filter":
                fields.append("filter { whereFilters { whereSqlTemplate } }")
            elif name == "typeParams":
                ref = "name alias filter { whereFilters { whereSqlTemplate } }"
                fields.append("typeParams { expr grainToDate window { count granularity } "
                              f"measure {{ {ref} }} numerator {{ {ref} }} denominator {{ {ref} }} "
                              f"metrics {{ {ref} offsetWindow {{ count granularity }} offsetToGrain }} }}")
            elif name == "config":
                fields.append("config { meta }")
            else:
                fields.append(name)
        arguments = _arguments({"environmentId": self._environment(), "pageNum": int(page), "pageSize": int(size)})
        data = self.request(f"query {{ metricsPaginated({arguments}) {{ items {{ {' '.join(fields)} }} "
                            "pageNum pageSize totalItems totalPages } }")
        found = data.get("metricsPaginated")
        if found is None:
            raise self.environment_error()
        return found if isinstance(found, dict) else {}

    def saved_queries_page(self, page: int, size: int = 200) -> dict:
        arguments = _arguments({"environmentId": self._environment(), "pageNum": int(page), "pageSize": int(size)})
        data = self.request(
            f"query {{ savedQueriesPaginated({arguments}) {{ items {{ name label description "
            "queryParams { metrics { name } groupBy { name grain } where { whereFilters { whereSqlTemplate } } "
            "limit } } pageNum pageSize totalItems totalPages } }")
        found = data.get("savedQueriesPaginated")
        return found if isinstance(found, dict) else {}

    def discovery_page(self, kind: str, after: str | None = None, first: int = 500) -> dict:
        """One page of the Discovery API's semantic models (kind "semantic_models")
        or applied models (kind "models"): {"edges": [{"node"}], "pageInfo"}."""
        arguments = _arguments({"first": int(first), "after": after})
        parents = "parents { uniqueId name resourceType }"
        if kind == "semantic_models":
            selection = (f"definition {{ semanticModels({arguments}) {{ pageInfo {{ hasNextPage endCursor }} "
                         "edges { node { name uniqueId description entities { name type } "
                         f"measures {{ name agg expr }} dimensions {{ name type }} {parents} }} }} }} }}")
            path = ("definition", "semanticModels")
        else:
            selection = (f"applied {{ models({arguments}) {{ pageInfo {{ hasNextPage endCursor }} "
                         f"edges {{ node {{ name uniqueId materializedType filePath {parents} }} }} }} }}")
            path = ("applied", "models")
        data = self.request(f"query {{ environment({_arguments({'id': self._environment()})}) {{ {selection} }} }}",
                            discovery=True)
        found: Any = data.get("environment")
        if found is None:
            raise self.environment_error()
        for key in path:
            found = found.get(key) if isinstance(found, dict) else None
        return found if isinstance(found, dict) else {}

    # ---- queries (billed: before_request and on_request) ------------------------------

    def _before(self, kind: str) -> None:
        before = getattr(self.settings, "before_request", None)
        if before is not None:
            before(kind)  # may raise the cloud's monthly cap sentence

    def _after(self, kind: str, metrics: int, succeeded: bool) -> None:
        after = getattr(self.settings, "on_request", None)
        if after is not None:
            try:
                after(kind, metrics, succeeded)
            except Exception:  # noqa: BLE001 - counting never fails the query it counts
                pass

    def run(self, spec: QuerySpec, deadline: float | None = None) -> Result:
        """createQuery, then query(queryId) polled at 0.25, 0.5, 1, 1, 1… seconds
        until SUCCESSFUL or FAILED or the deadline; then every page of rows."""
        deadline = deadline if deadline is not None else self.deadline()
        self._before("query")
        arguments = _arguments(spec.arguments(self._environment(), self.api))
        try:
            data = self.request(f"mutation {{ createQuery({arguments}) {{ queryId }} }}", deadline=deadline,
                                retry_network=False, mutation=True)
        except DbtCloudError:
            self._after("query", len(spec.metrics), False)
            raise
        created = data.get("createQuery") or {}
        query_id = created.get("queryId") if isinstance(created, dict) else None
        if not isinstance(query_id, (str, int)) or not str(query_id):
            self._after("query", len(spec.metrics), False)
            raise DbtCloudError("dbt Cloud didn't start the query.", "server")
        try:
            result = self._poll(str(query_id), deadline)
        except DbtCloudError as error:
            # Accepted and not FAILED: dbt Cloud may still run it, and bill it, after ml stops waiting.
            self._after("query", len(spec.metrics), error.kind != "failed")
            raise
        self._after("query", len(spec.metrics), True)
        return result

    def _result_fields(self) -> str:
        json_args = "orient: TABLE, encoded: false" if self.api.encoded else "orient: TABLE"
        return f"queryId status error sql totalPages jsonResult({json_args})"

    def _poll(self, query_id: str, deadline: float) -> Result:
        polls = 0
        while True:
            page = self._page(query_id, 1, deadline)
            status = str(page.get("status") or "").upper()
            if status == "FAILED":
                message = " ".join(str(page.get("error") or "no reason given").split())[:MAX_MESSAGE]
                raise DbtCloudError(f"dbt Cloud couldn't run this query: {message}", "failed")
            if status == "SUCCESSFUL":
                return self._rows(query_id, page, deadline)
            delay = POLL_DELAYS[polls] if polls < len(POLL_DELAYS) else 1.0
            polls += 1
            if self._clock() + delay >= deadline:
                raise self.deadline_error()
            self._sleep(delay)

    def _page(self, query_id: str, number: int, deadline: float) -> dict:
        arguments = _arguments({"environmentId": self._environment(), "queryId": query_id, "pageNum": int(number)})
        data = self.request(f"query {{ query({arguments}) {{ {self._result_fields()} }} }}", deadline=deadline)
        found = data.get("query")
        if not isinstance(found, dict):
            raise DbtCloudError("dbt Cloud lost the query.", "server")
        return found

    def _rows(self, query_id: str, first: dict, deadline: float) -> Result:
        result = _table(first.get("jsonResult"))
        result.sql = first.get("sql") if isinstance(first.get("sql"), str) else None
        pages = first.get("totalPages")
        pages = pages if isinstance(pages, int) and not isinstance(pages, bool) else 1
        if pages > MAX_PAGES:
            raise DbtCloudError(f"dbt Cloud answered with {pages:,} pages of rows; ml reads at most {MAX_PAGES}.",
                                "refused")
        for number in range(2, pages + 1):
            more = _table(self._page(query_id, number, deadline).get("jsonResult"))
            if more.columns and more.columns != result.columns:
                raise DbtCloudError("dbt Cloud's pages of rows don't agree on their columns.", "server")
            result.rows.extend(more.rows)
        return result

    def compile(self, spec: QuerySpec, deadline: float | None = None) -> str:
        """compileSql: the SQL dbt Cloud would run (Show SQL; billed like a query)."""
        deadline = deadline if deadline is not None else self.deadline()
        self._before("compile")
        arguments = _arguments(spec.arguments(self._environment(), self.api))
        try:
            data = self.request(f"mutation {{ compileSql({arguments}) {{ sql }} }}", deadline=deadline,
                                retry_network=False, mutation=True)
            found = data.get("compileSql") or {}
            sql = found.get("sql") if isinstance(found, dict) else None
            if not isinstance(sql, str):
                raise DbtCloudError("dbt Cloud didn't give the query's SQL.", "server")
        except DbtCloudError:
            self._after("compile", len(spec.metrics), False)
            raise
        self._after("compile", len(spec.metrics), True)
        return sql


def _seconds(value: float) -> str:
    return f"{int(value)} s" if float(value).is_integer() else f"{value:.1f} s"


def _retry_after(value: str | None) -> float | None:
    """Retry-After in seconds: a number, or an HTTP date."""
    if not value:
        return None
    text = value.strip()
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def _message(errors: object) -> str:
    """GraphQL errors' messages, as one line of at most 500 characters."""
    texts = []
    for error in errors if isinstance(errors, list) else [errors]:
        text = error.get("message") if isinstance(error, dict) else error
        if isinstance(text, str) and text.strip():
            texts.append(" ".join(text.split()))
    return ("; ".join(texts) or "no reason given")[:MAX_MESSAGE]


def _token_problem(message: str) -> bool:
    lower = message.lower()
    return any(word in lower for word in ("unauthorized", "unauthenticated", "invalid token", "token is invalid",
                                          "authentication failed", "not authorized", "forbidden"))


def _unknown_environment(message: str) -> bool:
    lower = message.lower()
    return "environment" in lower and any(word in lower for word in (
        "not found", "does not exist", "doesn't exist", "no environment", "not configured", "isn't set up",
        "is not set up", "invalid environment", "unknown environment", "semantic layer is not"))


def _table(value: object) -> Result:
    """jsonResult(orient: TABLE): {"schema": {"fields": [{"name", "type"}]}, "data": [{…}]},
    as JSON, a JSON string or base64 of one."""
    if value is None:
        return Result([], [])
    if isinstance(value, str):
        text = value
        try:
            value = json.loads(text)
        except ValueError:
            try:
                value = json.loads(base64.b64decode(text, validate=True).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise DbtCloudError("dbt Cloud's rows couldn't be read.", "server") from None
    if not isinstance(value, dict):
        raise DbtCloudError("dbt Cloud's rows couldn't be read.", "server")
    fields = ((value.get("schema") or {}).get("fields") or []) if isinstance(value.get("schema"), dict) else []
    keys = (value.get("schema") or {}).get("primaryKey") if isinstance(value.get("schema"), dict) else None
    hidden = set(keys or []) | {"index"}
    columns, types, zones = [], {}, {}
    for item in fields:
        if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"] not in hidden:
            columns.append(item["name"])
            types[item["name"]] = str(item.get("type") or "string")
            if isinstance(item.get("tz"), str) and item["tz"]:
                zones[item["name"]] = item["tz"]
    data = value.get("data")
    rows = []
    for record in data if isinstance(data, list) else []:
        if isinstance(record, dict):
            if not columns:
                columns = [k for k in record if k not in hidden]
            rows.append([record.get(column) for column in columns])
    return Result(columns, rows, types, zones=zones)


def lower_columns(frame, wanted: Sequence[str]):
    """dbt's column names as asked for: METRIC_TIME__WEEK -> metric_time__week; a
    time dimension asked for without a grain takes dbt's name with one."""
    renames = {}
    lowered = {str(c).lower(): c for c in frame.columns}
    for name in wanted:
        if name in frame.columns:
            continue
        column = lowered.get(name.lower())
        if column is None:
            matches = [c for low, c in lowered.items() if low.startswith(name.lower() + "__")]
            column = matches[0] if len(matches) == 1 else None
        if column is not None:
            renames[column] = name
    frame = frame.rename(columns=renames)
    return frame.rename(columns={c: str(c).lower() for c in frame.columns if c not in wanted})


def pages(fetch: Callable[[int], dict], on_page: Callable[[int, int, int], None] | None = None) -> Iterable[dict]:
    """Every item of a paginated list (pageNum from 1), calling on_page(page,
    total pages, items so far) after each page."""
    page, seen = 1, 0
    while True:
        found = fetch(page)
        items = [i for i in found.get("items") or [] if isinstance(i, dict)]
        total = found.get("totalPages")
        total = total if isinstance(total, int) and not isinstance(total, bool) and total > 0 else page
        seen += len(items)
        if on_page is not None:
            on_page(page, total, seen)
        yield from items
        if page >= total or not items or page >= MAX_PAGES:
            return
        page += 1
