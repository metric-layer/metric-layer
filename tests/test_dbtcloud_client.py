"""dbt Cloud's GraphQL client, metric_layer/dbtcloud/client.py (contract Part 12:
NEW-1.5's sentences, NEW-1.8's hosts and token, NEW-1.10's Client tests): hosts,
pagination, retries, the error sentences, polling, the deadline, results, writing
operations, introspection and the billing callbacks.

All offline: httpx.MockTransport plays dbt Cloud, and the client's sleep and clock
are injected (sleeping moves the fake clock), so nothing waits and no request
leaves this computer. Every request is checked for the token (in the
Authorization header and nowhere else), and every error for the token in its text.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import logging
import re
import traceback
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pandas as pd
import pytest

from metric_layer.dbtcloud import client
from metric_layer.dbtcloud.client import Api, Client, DbtCloudError, Enum, GroupBy, OrderBy, QuerySpec
from metric_layer.files import ProjectError
from metric_layer.targets import DbtCloudSettings

TOKEN = "tok-SECRET-123"
HOST = "semantic-layer.cloud.getdbt.com"
SETTINGS = DbtCloudSettings(host=HOST, environment_id=123456, token=TOKEN)
DISCOVERY = dataclasses.replace(SETTINGS, discovery_host="metadata.cloud.getdbt.com")
HOSTS = {"DBT_CLOUD_HOSTS": " ".join(client.DEFAULT_HOSTS)}  # as the cloud's runner sets it

NOT_A_HOST = "{} isn't a dbt Cloud Semantic Layer host. Copy it from dbt Cloud › Account settings › Access URLs."
TOKEN_HERE = "dbt Cloud refused the token. Check DBT_CLOUD_TOKEN."
TOKEN_CLOUD = "dbt Cloud refused the token. An admin can replace it in the environment's settings."
LIMITED = "dbt Cloud is limiting requests. Try again in a minute."
NO_ENVIRONMENT = "dbt Cloud has no environment 123456 for this token, or its Semantic Layer isn't set up."
TOOK_LONGER = "dbt Cloud took longer than {} s, so the query was stopped. Narrow the dates or the split."
REDIRECT = ("dbt Cloud answered with a redirect, which ml doesn't follow. Check the host: copy it from "
            "dbt Cloud › Account settings › Access URLs.")
NO_API = ("dbt Cloud has no API at semantic-layer.cloud.getdbt.com. Check the host: copy it from "
          "dbt Cloud › Account settings › Access URLs.")
UNREACHABLE = ("dbt Cloud couldn't be reached (connect error). Check the host, semantic-layer.cloud.getdbt.com, "
               "and your connection.")
CAP = ("This environment reached this month's limit of 2,500 queried metrics on dbt Cloud. It resets on the 1st "
       "at 00:00 UTC; an admin can raise it.")

SPEC = QuerySpec(metrics=("orders", "revenue"), group_by=(GroupBy("metric_time", "week"), GroupBy("brand__name")))
FIELDS = [{"name": "METRIC_TIME__WEEK", "type": "datetime"}, {"name": "BRAND__NAME", "type": "string"},
          {"name": "ORDERS", "type": "integer"}, {"name": "REVENUE", "type": "number"}]
ROWS = [{"METRIC_TIME__WEEK": "2026-12-07T00:00:00.000", "BRAND__NAME": "Aurora", "ORDERS": 3, "REVENUE": 10.5},
        {"METRIC_TIME__WEEK": "2026-12-14T00:00:00.000", "BRAND__NAME": "Bolt", "ORDERS": 4, "REVENUE": 7}]
COLUMNS = ["METRIC_TIME__WEEK", "BRAND__NAME", "ORDERS", "REVENUE"]
VALUES = [["2026-12-07T00:00:00.000", "Aurora", 3, 10.5], ["2026-12-14T00:00:00.000", "Bolt", 4, 7]]
POLL = ('query { query(environmentId: 123456, queryId: "q-1", pageNum: {}) { queryId status error sql totalPages '
        'jsonResult(orient: TABLE, encoded: false) } }')


# ---- a mock dbt Cloud ---------------------------------------------------------------------------------


class Time:
    """The client's clock and sleep: sleeping moves the clock; nothing waits."""

    def __init__(self, now: float = 1000.0):
        self.now = now
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class DbtCloud:
    """httpx.MockTransport's handler. `answers` is a list taken in order, or a
    function of the GraphQL document; an answer is an httpx.Response, or an httpx
    transport error class to raise. Every request is recorded, and must carry the
    token in its Authorization header and nowhere else."""

    def __init__(self, answers):
        self.answers = answers
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = request.content.decode("utf-8")
        assert request.method == "POST"
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert TOKEN not in body and TOKEN not in str(request.url)
        assert not [key for key, value in request.headers.items() if TOKEN in value and key.lower() != "authorization"]
        document = json.loads(body)["query"]
        if callable(self.answers):
            answer = self.answers(document)
        else:
            assert self.answers, f"a request nobody expected: {document[:120]}"
            answer = self.answers.pop(0)
        if isinstance(answer, type) and issubclass(answer, httpx.TransportError):
            raise answer("no route to dbt Cloud", request=request)
        return answer

    @property
    def documents(self) -> list[str]:
        return [json.loads(request.content)["query"] for request in self.requests]


@dataclasses.dataclass
class Connected:
    client: Client
    server: DbtCloud
    time: Time


@pytest.fixture
def connect():
    """connect(answers, settings=…, local=…, env=…, api=…, time=…): a Client on a
    mock dbt Cloud. `env` is DBT_CLOUD_HOSTS as the cloud's runner sets it unless
    given, so the developer's environment never matters. Closed after the test."""
    made: list[Client] = []

    def connect_(answers=(), *, settings=SETTINGS, local=True, env=None, api=None, time=None) -> Connected:
        server = DbtCloud(answers if callable(answers) else list(answers))
        time = time or Time()
        made.append(Client(settings, local=local, api=api, transport=httpx.MockTransport(server),
                           env=dict(HOSTS) if env is None else env, sleep=time.sleep, clock=time.clock))
        return Connected(made[-1], server, time)

    yield connect_
    for each in made:
        each.close()


def refused(call, sentence: str, kind: str | None = None) -> ProjectError:
    """`call()` must raise `sentence` (a DbtCloudError of `kind` when given), with
    the token nowhere in the error, its traceback or what it was raised from."""
    with pytest.raises(ProjectError) as caught:
        call()
    error = caught.value
    assert str(error) == sentence
    if kind is not None:
        assert isinstance(error, DbtCloudError) and error.kind == kind
    assert TOKEN not in "".join(traceback.format_exception(error))
    seen, depth = error, 0
    while seen is not None and depth < 10:
        assert TOKEN not in str(seen) and TOKEN not in repr(seen) and TOKEN not in repr(seen.args)
        seen, depth = seen.__cause__ or seen.__context__, depth + 1
    return error


def refused_client(settings: DbtCloudSettings, env: dict, sentence: str) -> None:
    """A Client the host check refuses: its sentence, and no request sent."""
    server, time = DbtCloud([]), Time()
    refused(lambda: Client(settings, transport=httpx.MockTransport(server), env=env, sleep=time.sleep,
                           clock=time.clock), sentence, "host")
    assert server.requests == [] and time.sleeps == []


def data(value, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"data": value})


def errors(*messages: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"data": None, "errors": [{"message": message} for message in messages]})


def plain(status: int, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, headers=headers or {}, text="")


def info(dialect: str = "SNOWFLAKE") -> httpx.Response:
    return data({"environmentInfo": {"dialect": dialect}})


def created(query_id: str = "q-1") -> httpx.Response:
    return data({"createQuery": {"queryId": query_id}})


def polled(status: str, **fields) -> httpx.Response:
    found = {"queryId": "q-1", "status": status, "error": None, "sql": None, "totalPages": None, "jsonResult": None}
    return data({"query": {**found, **fields}})


def done(result, pages: int = 1, sql: str = "select 1") -> httpx.Response:
    return polled("SUCCESSFUL", sql=sql, totalPages=pages, jsonResult=result)


def table(rows: list[dict], fields: list[dict] = FIELDS, primary_key: list[str] | None = None) -> dict:
    """jsonResult(orient: TABLE), as pandas writes it."""
    schema: dict = {"fields": fields, "pandas_version": "1.4.0"}
    if primary_key is not None:
        schema["primaryKey"] = primary_key
    return {"schema": schema, "data": rows}


# ---- hosts (NEW-1.8) ----------------------------------------------------------------------------------

DOCUMENTED = ("semantic-layer.cloud.getdbt.com", "semantic-layer.emea.dbt.com", "semantic-layer.au.dbt.com",
              "ab123.semantic-layer.us1.dbt.com", "metadata.cloud.getdbt.com", "ab123.metadata.us1.dbt.com")
REFUSED = (("localhost", "https"), ("169.254.169.254", "https"), ("metadata.google.internal", "https"),
           ("semantic-layer.cloud.getdbt.com.evil.com", "https"), ("evil.com/semantic-layer.cloud.getdbt.com", "https"),
           ("me@semantic-layer.cloud.getdbt.com", "https"), ("semantic-layer.cloud.getdbt.com@evil.com", "https"),
           ("semantic-layer.cloud.getdbt.com:8443", "https"), ("semantic-layer.cloud.getdbt.com", "http"))


@pytest.mark.parametrize("host", DOCUMENTED)
def test_the_hosts_dbt_documents_are_accepted(host):
    assert client.check_host(host, "https", HOSTS) is None
    assert client.check_host(host, env=HOSTS) is None  # HTTPS by default


def test_a_client_on_a_cell_reaches_both_apis(connect):
    settings = dataclasses.replace(SETTINGS, host="ab123.semantic-layer.us1.dbt.com",
                                   discovery_host="ab123.metadata.us1.dbt.com")
    dbt = connect([info(), data({"environment": {"applied": {"models": {"edges": [], "pageInfo": {}}}}})],
                  settings=settings)
    assert dbt.client.environment_info() == {"dialect": "SNOWFLAKE"}
    assert dbt.client.discovery_page("models") == {"edges": [], "pageInfo": {}}
    assert [str(request.url) for request in dbt.server.requests] == [
        "https://ab123.semantic-layer.us1.dbt.com/api/graphql", "https://ab123.metadata.us1.dbt.com/graphql"]


@pytest.mark.parametrize(("host", "scheme"), REFUSED)
def test_other_hosts_are_refused_before_any_request(host, scheme):
    sentence = NOT_A_HOST.format(host)
    refused(lambda: client.check_host(host, scheme, HOSTS), sentence, "host")
    refused_client(dataclasses.replace(SETTINGS, host=host, scheme=scheme), HOSTS, sentence)
    if scheme == "https":  # as the Discovery API's host
        refused_client(dataclasses.replace(SETTINGS, discovery_host=host), HOSTS, sentence)


@pytest.mark.parametrize("host", ("localhost", "LOCALHOST", "169.254.169.254", "10.0.0.5", "127.1", "::1", "[::1]",
                                  "metadata.google.internal", "db.corp.internal", "printer.local", "app.localhost"))
def test_without_the_list_ip_addresses_and_internal_names_are_still_refused(host):
    sentence = NOT_A_HOST.format(host)
    refused(lambda: client.check_host(host, "https", {}), sentence, "host")
    refused_client(dataclasses.replace(SETTINGS, host=host), {}, sentence)


@pytest.mark.parametrize("host", ("acme.getdbt.com", "dbt.acme-corp.example"))
def test_without_the_list_a_vanity_host_is_accepted(connect, host):
    assert client.check_host(host, "https", {}) is None
    dbt = connect([info()], settings=dataclasses.replace(SETTINGS, host=host), env={})
    assert dbt.client.environment_info() == {"dialect": "SNOWFLAKE"}
    assert str(dbt.server.requests[0].url) == f"https://{host}/api/graphql"
    # the cloud's list has no pattern for it: a platform admin approves such a host first
    refused(lambda: client.check_host(host, "https", HOSTS), NOT_A_HOST.format(host), "host")
    refused_client(dataclasses.replace(SETTINGS, host=host), HOSTS, NOT_A_HOST.format(host))


@pytest.mark.parametrize("host", ("0x7f.0.0.1", "0xa9.0xfe.0xa9.0xfe", "0177.0.0.1", "2130706433"))
def test_the_list_refuses_an_address_however_it_is_spelled(host):
    refused(lambda: client.check_host(host, "https", HOSTS), NOT_A_HOST.format(host), "host")


def test_the_fake_servers_address(connect):
    local = dataclasses.replace(SETTINGS, host="127.0.0.1:8765", scheme="http")
    sentence = NOT_A_HOST.format("127.0.0.1:8765")
    # on this computer, without DBT_CLOUD_HOSTS
    assert client.check_host("127.0.0.1:8765", "http", {}) is None
    dbt = connect([info("DUCKDB")], settings=local, env={})
    assert dbt.client.environment_info() == {"dialect": "DUCKDB"}
    assert str(dbt.server.requests[0].url) == "http://127.0.0.1:8765/api/graphql"
    # where DBT_CLOUD_HOSTS is set (the cloud's runner): refused...
    refused(lambda: client.check_host("127.0.0.1:8765", "http", HOSTS), sentence, "host")
    refused_client(local, HOSTS, sentence)
    refused_client(local, {**HOSTS, "DBT_CLOUD_ALLOW_LOCAL": "yes"}, sentence)
    # ...unless DBT_CLOUD_ALLOW_LOCAL=true (dev only)
    allowed = {**HOSTS, "DBT_CLOUD_ALLOW_LOCAL": "true"}
    assert client.check_host("127.0.0.1:8765", "http", allowed) is None
    dbt = connect([info("DUCKDB")], settings=local, env=allowed)
    assert dbt.client.environment_info() == {"dialect": "DUCKDB"}
    # this computer is 127.0.0.1, localhost or [::1] (as targets.py says), and only over http
    for host in ("localhost:8765", "[::1]:8765"):
        assert client.check_host(host, "http", {}) is None and client.check_host(host, "http", allowed) is None
        refused(lambda: client.check_host(host, "https", {}), NOT_A_HOST.format(host), "host")
    for host in ("127.0.0.2:8765", "0.0.0.0:8765", "localhost.evil.com:8765"):
        refused(lambda: client.check_host(host, "http", {}), NOT_A_HOST.format(host), "host")
        refused(lambda: client.check_host(host, "http", allowed), NOT_A_HOST.format(host), "host")
    refused(lambda: client.check_host("127.0.0.1:8765", "https", {}), sentence, "host")


def test_requests_are_graphql_posts_to_each_api(connect):
    dbt = connect([info(), data({"environment": {"applied": {"models": {"edges": [{"node": {"name": "fct_orders"}}],
                                                                         "pageInfo": {"hasNextPage": False}}}}})],
                  settings=DISCOVERY)
    assert dbt.client.environment_info() == {"dialect": "SNOWFLAKE"}
    assert dbt.client.discovery_page("models")["edges"] == [{"node": {"name": "fct_orders"}}]
    first, second = dbt.server.requests
    assert str(first.url) == "https://semantic-layer.cloud.getdbt.com/api/graphql"
    assert str(second.url) == "https://metadata.cloud.getdbt.com/graphql"
    assert first.headers["Content-Type"] == "application/json"
    assert json.loads(first.content) == {"query": "query { environmentInfo(environmentId: 123456) { dialect } }"}
    assert dbt.server.documents[1].startswith("query { environment(id: 123456) { applied { models(first: 500) { ")


def test_lineage_needs_the_discovery_host(connect):
    dbt = connect([])
    refused(lambda: dbt.client.discovery_page("semantic_models"),
            "Set discovery_host (dbt Cloud › Account settings › Access URLs) to see lineage.", "refused")
    assert dbt.server.requests == []


# ---- pagination -----------------------------------------------------------------------------------------


def test_pages_reads_every_page_in_order(connect):
    names = {1: ["active_users", "churn"], 2: ["orders", "revenue"], 3: ["visits"]}

    def answer(document: str) -> httpx.Response:
        page = int(re.search(r"pageNum: (\d+)", document).group(1))
        return data({"metricsPaginated": {"items": [{"name": name} for name in names[page]], "pageNum": page,
                                          "pageSize": 2, "totalItems": 5, "totalPages": 3}})

    dbt = connect(answer)
    seen = []
    items = list(client.pages(lambda page: dbt.client.metrics_page(page, 2), lambda *args: seen.append(args)))
    assert [item["name"] for item in items] == ["active_users", "churn", "orders", "revenue", "visits"]
    assert seen == [(1, 3, 2), (2, 3, 4), (3, 3, 5)]  # on_page(page, total pages, items so far)
    assert len(dbt.server.requests) == 3  # stops at totalPages
    for number, document in enumerate(dbt.server.documents, 1):
        assert f"metricsPaginated(environmentId: 123456, pageNum: {number}, pageSize: 2)" in document


def test_pages_stops_at_an_empty_page_without_a_total_or_at_the_cap():
    asked = []

    def emptied(page: int) -> dict:
        asked.append(page)
        return {"items": [{"name": "a"}] if page == 1 else [], "totalPages": 5}

    assert [item["name"] for item in client.pages(emptied)] == ["a"]
    assert asked == [1, 2]
    asked.clear()

    def untold(page: int) -> dict:
        asked.append(page)
        return {"items": [{"name": "b"}, "not an item"]}

    assert list(client.pages(untold)) == [{"name": "b"}]
    assert asked == [1]
    asked.clear()

    def endless(page: int) -> dict:
        asked.append(page)
        return {"items": [{"page": page}], "totalPages": 10**6}

    assert len(list(client.pages(endless))) == client.MAX_PAGES == 100
    assert asked == list(range(1, 101))


# ---- retries --------------------------------------------------------------------------------------------


def test_a_429_waits_as_retry_after_says(connect):
    dbt = connect([plain(429, {"Retry-After": "2"}), info()])
    assert dbt.client.environment_info() == {"dialect": "SNOWFLAKE"}
    assert dbt.time.sleeps == [2.0]
    assert len(dbt.server.requests) == 2
    dbt = connect([plain(429, {"Retry-After": "soon"}), info()])  # unreadable: the backoff's 1 s
    assert dbt.client.environment_info() == {"dialect": "SNOWFLAKE"}
    assert dbt.time.sleeps == [1.0]


def test_retry_after_as_an_http_date(connect):
    now = datetime.now(timezone.utc)
    soon = format_datetime(now + timedelta(seconds=10), usegmt=True)
    past = format_datetime(now - timedelta(hours=1), usegmt=True)
    later = format_datetime(now + timedelta(hours=1), usegmt=True)
    dbt = connect([plain(429, {"Retry-After": soon}), plain(503, {"Retry-After": past}),
                   plain(429, {"Retry-After": later}), info()])
    assert dbt.client.environment_info() == {"dialect": "SNOWFLAKE"}
    first, second, third = dbt.time.sleeps
    assert 8.0 < first <= 10.0  # the date's whole seconds, from now
    assert second == 0.0  # a date already past: at once
    assert third == 30.0  # never more than 30 s
    assert len(dbt.server.requests) == 4


def test_four_429s_in_a_row_give_the_limited_sentence(connect):
    dbt = connect([plain(429) for _ in range(4)])
    error = refused(dbt.client.environment_info, LIMITED, "limited")
    assert error.status == 429
    assert len(dbt.server.requests) == 4
    assert dbt.time.sleeps == [1.0, 2.0, 4.0]


@pytest.mark.parametrize("status", (500, 503))
def test_server_errors_are_retried_with_backoff(connect, status):
    dbt = connect([plain(status) for _ in range(4)])
    error = refused(dbt.client.environment_info, f"dbt Cloud had a problem ({status}). Try again in a minute.",
                    "server")
    assert error.status == status
    assert len(dbt.server.requests) == 4
    assert dbt.time.sleeps == [1.0, 2.0, 4.0]
    dbt = connect([plain(status), plain(status), info()])
    assert dbt.client.environment_info() == {"dialect": "SNOWFLAKE"}
    assert dbt.time.sleeps == [1.0, 2.0]


def test_retries_never_wait_past_the_deadline(connect):
    dbt = connect([plain(429, {"Retry-After": "30"})])
    dbt.client.default_deadline = dbt.time.now + 10
    refused(dbt.client.environment_info, LIMITED, "limited")
    assert dbt.time.sleeps == [] and len(dbt.server.requests) == 1
    dbt = connect([plain(503), plain(503)])
    dbt.client.default_deadline = dbt.time.now + 2.5
    refused(dbt.client.environment_info, TOOK_LONGER.format(60), "deadline")
    assert dbt.time.sleeps == [1.0] and len(dbt.server.requests) == 2


# ---- the token, the environment, FAILED -----------------------------------------------------------------


@pytest.mark.parametrize("status", (401, 403))
@pytest.mark.parametrize(("local", "sentence"), ((True, TOKEN_HERE), (False, TOKEN_CLOUD)))
@pytest.mark.parametrize("body", ({"json": {"errors": [{"message": "Invalid token"}]}}, {"text": ""}),
                         ids=("graphql-body", "empty-body"))
def test_a_refused_token(connect, status, local, sentence, body):
    dbt = connect([httpx.Response(status, **body)], local=local)
    error = refused(dbt.client.environment_info, sentence, "token")
    assert error.status == status
    assert len(dbt.server.requests) == 1 and dbt.time.sleeps == []  # not retried


@pytest.mark.parametrize(("local", "sentence"), ((True, TOKEN_HERE), (False, TOKEN_CLOUD)))
def test_a_token_refused_in_graphql_errors(connect, local, sentence):
    dbt = connect([errors("Unauthorized: the token is invalid or has expired.")], local=local)
    refused(dbt.client.environment_info, sentence, "token")


@pytest.mark.parametrize("answer", (
    lambda: errors("No environment found with id 654321: the environment doesn't exist or its Semantic Layer "
                   "isn't set up."),
    lambda: data({"environmentInfo": None}),
), ids=("graphql-error", "null"))
def test_an_unknown_environment(connect, answer):
    dbt = connect([answer()])
    refused(dbt.client.environment_info, NO_ENVIRONMENT, "environment")


def test_an_unknown_environment_in_the_lists(connect):
    dbt = connect([data({"metricsPaginated": None}), data({"environment": None})], settings=DISCOVERY)
    refused(lambda: dbt.client.metrics_page(1), NO_ENVIRONMENT, "environment")
    refused(lambda: dbt.client.discovery_page("semantic_models"), NO_ENVIRONMENT, "environment")


def test_other_graphql_errors_are_dbts_words(connect):
    dbt = connect([errors("Metric 'revnue' not found.", "Did you\n mean revenue?")])
    refused(dbt.client.environment_info, "dbt Cloud refused the request: Metric 'revnue' not found.; "
            "Did you mean revenue?", "refused")


def test_a_failed_query_gives_dbts_message(connect):
    error = ("Compilation Error in metric revenue\n\n   Dimension 'brand__nme' not found.\r\n"
             "\tDid you mean brand__name?\n" + "more " * 200)
    message = ("Compilation Error in metric revenue Dimension 'brand__nme' not found. Did you mean brand__name? "
               + " ".join(["more"] * 200))[:500]
    dbt = connect([created(), polled("FAILED", error=error)])
    refused(lambda: dbt.client.run(SPEC), "dbt Cloud couldn't run this query: " + message, "failed")
    assert len(message) == 500
    dbt = connect([created(), polled("FAILED")])
    refused(lambda: dbt.client.run(SPEC), "dbt Cloud couldn't run this query: no reason given", "failed")


# ---- polling and the deadline ---------------------------------------------------------------------------


def test_polling_until_the_query_succeeds(connect):
    dbt = connect([created(), polled("COMPILED"), polled("PENDING"), polled("RUNNING"), polled("QUEUED"),
                   done(table(ROWS))])
    result = dbt.client.run(SPEC)
    assert (result.columns, result.rows, result.sql) == (COLUMNS, VALUES, "select 1")
    assert dbt.time.sleeps == [0.25, 0.5, 1.0, 1.0]
    create, *polls = dbt.server.documents
    assert create == ('mutation { createQuery(environmentId: 123456, metrics: [{name: "orders"}, {name: "revenue"}], '
                      'groupBy: [{name: "metric_time", grain: WEEK}, {name: "brand__name"}]) { queryId } }')
    assert polls == [POLL.replace("{}", "1")] * 5


def test_the_deadline_stops_polling(connect):
    def answer(document: str) -> httpx.Response:
        return created() if "createQuery" in document else polled("RUNNING")

    dbt = connect(answer)
    started = dbt.time.now
    refused(lambda: dbt.client.run(SPEC), TOOK_LONGER.format(60), "deadline")
    assert dbt.time.sleeps == [0.25, 0.5] + [1.0] * 59
    assert dbt.time.now - started < 60  # never slept past it
    assert len(dbt.server.requests) == 1 + len(dbt.time.sleeps) + 1

    dbt = connect(answer, settings=dataclasses.replace(SETTINGS, timeout_seconds=5))
    refused(lambda: dbt.client.run(SPEC), TOOK_LONGER.format(5), "deadline")
    assert dbt.time.sleeps == [0.25, 0.5, 1.0, 1.0, 1.0, 1.0]


def test_a_slow_answer_counts_against_the_deadline(connect):
    time = Time()

    def answer(document: str) -> httpx.Response:
        time.now += 61  # dbt Cloud took 61 s to start the query
        return created()

    dbt = connect(answer, time=time)
    refused(lambda: dbt.client.run(SPEC), TOOK_LONGER.format(60), "deadline")
    assert len(dbt.server.requests) == 1  # no poll went out


# ---- results --------------------------------------------------------------------------------------------


def _encoded(how: str):
    found = table(ROWS)
    text = json.dumps(found)
    return {"object": found, "string": text, "base64": base64.b64encode(text.encode("utf-8")).decode("ascii")}[how]


@pytest.mark.parametrize("how", ("object", "string", "base64"))
def test_json_result_reads_alike_however_it_is_encoded(connect, how):
    dbt = connect([created(), done(_encoded(how))])
    result = dbt.client.run(SPEC)
    assert result.columns == COLUMNS and result.rows == VALUES
    assert result.types == {"METRIC_TIME__WEEK": "datetime", "BRAND__NAME": "string", "ORDERS": "integer",
                            "REVENUE": "number"}


def test_the_index_and_primary_key_columns_are_left_out(connect):
    fields = [{"name": "index", "type": "integer"}, {"name": "row_key", "type": "integer"}, *FIELDS]
    rows = [{"index": number, "row_key": 100 + number, **row} for number, row in enumerate(ROWS)]
    dbt = connect([created(), done(table(rows, fields, primary_key=["row_key"]))])
    result = dbt.client.run(SPEC)
    assert result.columns == COLUMNS and result.rows == VALUES
    assert "index" not in result.types and "row_key" not in result.types
    # without a schema, the columns come from the first row
    assert client._table({"data": [{"index": 0, "REVENUE": 1.5}]}).columns == ["REVENUE"]


def test_a_second_page_of_rows(connect):
    dbt = connect([created(), done(table(ROWS[:1]), pages=2, sql="select orders"),
                   polled("SUCCESSFUL", totalPages=2, jsonResult=table(ROWS[1:]))])
    result = dbt.client.run(SPEC)
    assert result.rows == VALUES and result.sql == "select orders"
    assert dbt.server.documents[1:] == [POLL.replace("{}", "1"), POLL.replace("{}", "2")]
    assert dbt.time.sleeps == []


def test_pages_of_rows_that_dont_fit(connect):
    dbt = connect([created(), done(table(ROWS), pages=101)])
    refused(lambda: dbt.client.run(SPEC), "dbt Cloud answered with 101 pages of rows; ml reads at most 100.",
            "refused")
    other = [{"name": "OTHER", "type": "integer"}]
    dbt = connect([created(), done(table(ROWS), pages=2),
                   polled("SUCCESSFUL", jsonResult=table([{"OTHER": 1}], other))])
    refused(lambda: dbt.client.run(SPEC), "dbt Cloud's pages of rows don't agree on their columns.", "server")


def test_result_frame_types(connect):
    rows = [ROWS[0], {**ROWS[1], "ORDERS": 4.0}]  # an integer written with a point: the schema's type wins
    dbt = connect([created(), done(table(rows))])
    frame = dbt.client.run(SPEC).frame()
    assert pd.api.types.is_datetime64_dtype(frame["METRIC_TIME__WEEK"])  # without a time zone
    assert list(frame["METRIC_TIME__WEEK"]) == [pd.Timestamp("2026-12-07"), pd.Timestamp("2026-12-14")]
    assert str(frame["ORDERS"].dtype) == "int64" and list(frame["ORDERS"]) == [3, 4]
    assert str(frame["REVENUE"].dtype) == "float64" and list(frame["REVENUE"]) == [10.5, 7.0]
    assert list(frame["BRAND__NAME"]) == ["Aurora", "Bolt"]
    # an integer column with a null keeps its null
    frame = client.Result(["ORDERS"], [[3], [None]], {"ORDERS": "integer"}).frame()
    assert frame["ORDERS"].isna().tolist() == [False, True]


def test_column_names_as_asked(connect):
    fields = [{"name": "METRIC_TIME__WEEK", "type": "datetime"}, {"name": "BRAND__NAME", "type": "string"},
              {"name": "FACT__DATE__DAY", "type": "datetime"}, {"name": "REVENUE", "type": "number"}]
    rows = [{"METRIC_TIME__WEEK": "2026-12-14T00:00:00.000", "BRAND__NAME": "Aurora",
             "FACT__DATE__DAY": "2026-12-18T00:00:00.000", "REVENUE": 1.5}]
    dbt = connect([created(), done(table(rows, fields))])
    frame = client.lower_columns(dbt.client.run(SPEC).frame(), ["metric_time__week", "brand__name", "fact__date",
                                                                 "revenue"])
    assert list(frame.columns) == ["metric_time__week", "brand__name", "fact__date", "revenue"]
    assert frame["fact__date"].iloc[0] == pd.Timestamp("2026-12-18")
    # two grains of one time dimension: neither is taken; every column is lower-cased
    frame = pd.DataFrame([[1, 2, 3]], columns=["FACT__DATE__DAY", "FACT__DATE__WEEK", "EXTRA"])
    assert list(client.lower_columns(frame, ["fact__date"]).columns) == ["fact__date__day", "fact__date__week", "extra"]


# ---- answers ml doesn't follow or can't read --------------------------------------------------------------


@pytest.mark.parametrize("status", (301, 302, 307, 308))
def test_a_redirect_is_not_followed(connect, status):
    dbt = connect([httpx.Response(status, headers={"Location": "https://evil.example.com/api/graphql"})])
    error = refused(dbt.client.environment_info, REDIRECT, "redirect")
    assert error.status == status
    assert [request.url.host for request in dbt.server.requests] == [HOST]


def test_a_404_names_the_host(connect):
    dbt = connect([httpx.Response(404, text="Not Found")])
    error = refused(dbt.client.environment_info, NO_API, "refused")
    assert error.status == 404 and len(dbt.server.requests) == 1


def test_answers_that_cant_be_read(connect):
    dbt = connect([httpx.Response(200, text="<html>maintenance</html>"), data(None, status=400),
                   created(), done("neither JSON nor base64!"), data({"createQuery": {}}), created(),
                   data({"query": None})])
    refused(dbt.client.environment_info, "dbt Cloud's answer couldn't be read (200).", "server")
    refused(dbt.client.environment_info, "dbt Cloud refused the request (400).", "refused")
    refused(lambda: dbt.client.run(SPEC), "dbt Cloud's rows couldn't be read.", "server")
    refused(lambda: dbt.client.run(SPEC), "dbt Cloud didn't start the query.", "server")
    refused(lambda: dbt.client.run(SPEC), "dbt Cloud lost the query.", "server")


# ---- the token (NEW-1.8) ---------------------------------------------------------------------------------


def test_the_token_is_only_in_the_authorization_header(connect, caplog):
    caplog.set_level(logging.DEBUG)
    dbt = connect([data(SCHEMA), info(), data({"metricsPaginated": {"items": [{"name": "revenue"}], "totalPages": 1}}),
                   created(), done(table(ROWS)), data({"compileSql": {"sql": "select 1"}}),
                   data({"environment": {"applied": {"models": {"edges": [], "pageInfo": {}}}}}), plain(401)],
                  settings=DISCOVERY)
    dbt.client.api = dbt.client.introspect()
    assert dbt.client.environment_info() == {"dialect": "SNOWFLAKE"}
    assert [item["name"] for item in client.pages(dbt.client.metrics_page)] == ["revenue"]
    assert dbt.client.run(SPEC).rows == VALUES
    assert dbt.client.compile(SPEC) == "select 1"
    assert dbt.client.discovery_page("models") == {"edges": [], "pageInfo": {}}
    refused(dbt.client.environment_info, TOKEN_HERE, "token")
    assert len(dbt.server.requests) == 8
    for request in dbt.server.requests:
        assert request.headers["Authorization"] == "Bearer tok-SECRET-123"
        assert TOKEN not in request.content.decode("utf-8")
    assert TOKEN not in caplog.text
    assert TOKEN not in repr(DISCOVERY) and TOKEN not in str(DISCOVERY.redacted())


# ---- billing (NEW-1.13): before_request and on_request ------------------------------------------------------


def test_the_monthly_cap_stops_a_query_before_it_is_sent(connect):
    asked, counted = [], []

    def before(kind: str) -> None:
        asked.append(kind)
        raise ProjectError(CAP)

    settings = dataclasses.replace(SETTINGS, before_request=before, on_request=lambda *args: counted.append(args))
    dbt = connect([info()], settings=settings)
    refused(lambda: dbt.client.run(SPEC), CAP)
    refused(lambda: dbt.client.compile(SPEC), CAP)
    assert asked == ["query", "compile"]
    assert dbt.server.requests == [] and counted == []
    # metadata isn't billed: no cap, no count
    assert dbt.client.environment_info() == {"dialect": "SNOWFLAKE"}
    assert asked == ["query", "compile"] and counted == []


def test_on_request_counts_the_queried_metrics(connect):
    counted = []
    settings = dataclasses.replace(SETTINGS, on_request=lambda *args: counted.append(args))
    dbt = connect([created(), done(table(ROWS)), created(), polled("FAILED", error="Database Error"),
                   data({"compileSql": {"sql": "select 1"}}), errors("Metric 'nope' not found."), plain(401)],
                  settings=settings)
    assert dbt.client.run(SPEC).rows == VALUES
    assert counted == [("query", 2, True)]
    refused(lambda: dbt.client.run(SPEC), "dbt Cloud couldn't run this query: Database Error", "failed")
    assert counted[-1] == ("query", 2, False)
    assert dbt.client.compile(SPEC) == "select 1"
    assert counted[-1] == ("compile", 2, True)
    refused(lambda: dbt.client.compile(SPEC), "dbt Cloud refused the request: Metric 'nope' not found.", "refused")
    assert counted[-1] == ("compile", 2, False)
    refused(lambda: dbt.client.run(SPEC), TOKEN_HERE, "token")
    assert counted[-1] == ("query", 2, False)
    assert len(counted) == 5


def test_counting_never_fails_the_query_it_counts(connect):
    def broken(*args) -> None:
        raise RuntimeError("the counter is down")

    dbt = connect([created(), done(table(ROWS))], settings=dataclasses.replace(SETTINGS, on_request=broken))
    assert dbt.client.run(SPEC).rows == VALUES


# ---- writing operations -----------------------------------------------------------------------------------


def test_strings_are_written_as_json_strings():
    assert client._value('say "hi"') == '"say \\"hi\\""'
    assert client._value("back\\slash") == '"back\\\\slash"'
    assert client._value("one\ntwo\r\tthree") == '"one\\ntwo\\r\\tthree"'
    assert client._value("Café ✓") == '"Caf\\u00e9 \\u2713"'
    assert client._value("{{ Dimension('brand__name') }} in ('O''Brien')") == (
        "\"{{ Dimension('brand__name') }} in ('O''Brien')\"")
    for text in ('say "hi"', "back\\slash", "one\ntwo\r\tthree", "Café ✓", "x\u2028y\x00z"):
        written = client._value(text)
        assert written.isascii() and "\n" not in written and json.loads(written) == text


def test_other_values():
    assert client._value(None) == "null"
    assert (client._value(True), client._value(False), client._value(1001)) == ("true", "false", "1001")
    assert client._value({"name": "revenue", "grain": Enum("DAY")}) == '{name: "revenue", grain: DAY}'
    assert client._arguments({"first": 500, "after": None}) == "first: 500"
    for value in (Enum("DAY } evil"), {"bad key": 1}, 1.5):
        with pytest.raises(ValueError):
            client._value(value)


def test_a_grain_is_an_enum_or_a_string():
    spec = QuerySpec(metrics=("revenue",), group_by=(GroupBy("metric_time", "day"), GroupBy("brand__name")))
    assert client._arguments(spec.arguments(123456, Api())) == (
        'environmentId: 123456, metrics: [{name: "revenue"}], '
        'groupBy: [{name: "metric_time", grain: DAY}, {name: "brand__name"}]')
    assert client._arguments(spec.arguments(123456, Api(grain="string"))) == (
        'environmentId: 123456, metrics: [{name: "revenue"}], '
        'groupBy: [{name: "metric_time", grain: "DAY"}, {name: "brand__name"}]')


def test_the_order_argument_takes_this_accounts_name(connect):
    spec = QuerySpec(metrics=("revenue",), group_by=(GroupBy("metric_time", "week"),),
                     order_by=(OrderBy("revenue", descending=True, metric=True), OrderBy("metric_time", grain="week")),
                     limit=1001)
    order = ('[{metric: {name: "revenue"}, descending: true}, '
             '{groupBy: {name: "metric_time", grain: WEEK}, descending: false}]')
    arguments = ('environmentId: 123456, metrics: [{name: "revenue"}], groupBy: [{name: "metric_time", grain: WEEK}], '
                 '{}: ' + order + ', limit: 1001')
    assert client._arguments(spec.arguments(123456, Api())) == arguments.replace("{}", "orderBy")
    dbt = connect([created(), done(table(ROWS)), data({"compileSql": {"sql": "select 1"}})],
                  api={"order": "order"})  # as the snapshot keeps it
    dbt.client.run(spec)
    dbt.client.compile(spec)
    assert dbt.server.documents[0] == "mutation { createQuery(" + arguments.replace("{}", "order") + ") { queryId } }"
    assert dbt.server.documents[2] == "mutation { compileSql(" + arguments.replace("{}", "order") + ") { sql } }"


def test_where_templates_and_saved_queries_are_strings():
    spec = QuerySpec(saved_query="weekly_revenue", where=("{{ Dimension('brand__name') }} in ('O''Brien', 'Bolt')",))
    assert client._arguments(spec.arguments(123456, Api())) == (
        'environmentId: 123456, savedQuery: "weekly_revenue", '
        "where: [{sql: \"{{ Dimension('brand__name') }} in ('O''Brien', 'Bolt')\"}]")


@pytest.mark.parametrize(("spec", "sentence"), (
    (QuerySpec(metrics=("a b",)), "'a b' isn't a metric name."),
    (QuerySpec(metrics=("x') or 1=1",)), "\"x') or 1=1\" isn't a metric name."),
    (QuerySpec(metrics=("Revenue",)), "'Revenue' isn't a metric name."),
    (QuerySpec(metrics=("revenue",), group_by=(GroupBy("a b"),)), "'a b' isn't a dimension name."),
    (QuerySpec(metrics=("revenue",), group_by=(GroupBy("x') or 1=1", "day"),)),
     "\"x') or 1=1\" isn't a dimension name."),
    (QuerySpec(metrics=("revenue",), order_by=(OrderBy("brand__name } evil"),)),
     "'brand__name } evil' isn't a dimension name."),
), ids=("metric-space", "metric-injection", "metric-upper", "dimension-space", "dimension-injection", "order"))
def test_names_that_arent_names_are_refused_before_any_request(connect, spec, sentence):
    refused(lambda: spec.arguments(123456, Api()), sentence)
    dbt = connect([])
    refused(lambda: dbt.client.run(spec), sentence)
    refused(lambda: dbt.client.compile(spec), sentence)
    assert dbt.server.requests == []


def test_a_cursor_from_dbt_cloud_is_written_as_a_string(connect):
    dbt = connect([data({"environment": {"definition": {"semanticModels": {"edges": [], "pageInfo": {}}}}})],
                  settings=DISCOVERY)
    assert dbt.client.discovery_page("semantic_models", after='abc") { evil } #') == {"edges": [], "pageInfo": {}}
    assert 'semanticModels(first: 500, after: "abc\\") { evil } #")' in dbt.server.documents[0]


# ---- introspection (V-CS1) ----------------------------------------------------------------------------------

ARGS = [{"name": name} for name in ("environmentId", "metrics", "groupBy", "where", "order", "limit", "savedQuery")]
SCHEMA = {
    "query": {"fields": [{"name": "environmentInfo"}, {"name": "metricsPaginated"}, {"name": "query"}]},
    "metric": {"fields": [{"name": name} for name in (
        "name", "label", "description", "type", "queryableTimeGranularities", "requiresMetricTime", "dimensions",
        "entities", "measures", "filter", "typeParams")]},
    "dimension": {"fields": [{"name": name} for name in (
        "name", "qualifiedName", "type", "label", "description", "queryableGranularities")]},
    "mutation": {"fields": [{"name": "createQuery", "args": ARGS}, {"name": "compileSql", "args": ARGS}]},
    "queryResult": {"fields": [{"name": "jsonResult", "args": [{"name": "orient"}, {"name": "encoded"}]}]},
    "groupBy": {"inputFields": [
        {"name": "name", "type": {"kind": "NON_NULL", "name": None, "ofType": {"kind": "SCALAR", "name": "String"}}},
        {"name": "grain", "type": {"kind": "SCALAR", "name": "String", "ofType": None}}]},
}


def test_introspect_reads_this_accounts_names(connect):
    dbt = connect([data(SCHEMA)])
    api = dbt.client.introspect()
    assert api == Api(order="order", grain="string", metric_fields=(
        "name", "label", "description", "type", "queryableTimeGranularities", "requiresMetricTime", "dimensions",
        "entities", "measures", "filter", "typeParams"))
    assert "config" not in api.metric_fields and api.dimension_fields == Api().dimension_fields
    assert dbt.server.documents[0].startswith('query { query: __type(name: "Query") { fields { name } } ')
    # what it found is what the next operations write
    dbt.client.api = api
    dbt.server.answers.extend([data({"metricsPaginated": {"items": [], "totalPages": 1}}), created(),
                               done(table(ROWS))])
    dbt.client.metrics_page(1)
    assert "queryableTimeGranularities" in dbt.server.documents[1] and "config" not in dbt.server.documents[1]
    dbt.client.run(QuerySpec(metrics=("revenue",), group_by=(GroupBy("metric_time", "day"),),
                             order_by=(OrderBy("revenue", descending=True, metric=True),)))
    assert ('groupBy: [{name: "metric_time", grain: "DAY"}], order: [{metric: {name: "revenue"}, descending: true}]'
            in dbt.server.documents[2])


def test_introspect_reads_an_unencoded_result_and_a_missing_environment_info(connect):
    schema = {**SCHEMA, "query": {"fields": [{"name": "metricsPaginated"}]},
              "queryResult": {"fields": [{"name": "jsonResult", "args": [{"name": "orient"}]}]}}
    dbt = connect([data(schema), created(), done(table(ROWS))])
    dbt.client.api = dbt.client.introspect()
    assert dbt.client.api.encoded is False and dbt.client.api.environment_info is False
    assert dbt.client.environment_info() == {}  # nothing asked
    assert dbt.client.run(SPEC).rows == VALUES
    assert "jsonResult(orient: TABLE) }" in dbt.server.documents[-1]


def test_introspect_falls_back_to_the_documented_names(connect):
    dbt = connect([errors("GraphQL introspection is not allowed here."), httpx.Response(200, json={"data": None})])
    assert dbt.client.introspect() == Api()
    assert dbt.client.introspect() == Api()


def test_introspect_raises_a_refused_token_or_environment(connect):
    dbt = connect([plain(401), errors("Environment 123456 not found."), *[plain(429) for _ in range(4)]])
    refused(dbt.client.introspect, TOKEN_HERE, "token")
    refused(dbt.client.introspect, NO_ENVIRONMENT, "environment")
    refused(dbt.client.introspect, LIMITED, "limited")  # not hidden behind the documented names


def test_api_as_the_snapshot_keeps_it():
    assert Api.from_dict(None) == Api()
    assert Api.from_dict(Api(order="order", grain="string").as_dict()) == Api(order="order", grain="string")
    assert Api.from_dict({"order": "sortBy", "grain": "integer", "encoded": False}) == Api(encoded=False)


# ---- transport errors -----------------------------------------------------------------------------------------


def test_a_lost_connection_is_retried_for_metadata(connect):
    dbt = connect([httpx.ConnectError] * 4)
    refused(dbt.client.environment_info, UNREACHABLE, "network")
    assert len(dbt.server.requests) == 4
    assert dbt.time.sleeps == [1.0, 2.0, 4.0]
    dbt = connect([httpx.ConnectError, info()])
    assert dbt.client.environment_info() == {"dialect": "SNOWFLAKE"}
    assert dbt.time.sleeps == [1.0]


def test_a_lost_connection_is_not_retried_for_a_billed_request(connect):
    counted = []
    settings = dataclasses.replace(SETTINGS, on_request=lambda *args: counted.append(args))
    dbt = connect([httpx.ConnectError], settings=settings)
    refused(lambda: dbt.client.run(SPEC), UNREACHABLE, "network")
    assert len(dbt.server.requests) == 1 and dbt.time.sleeps == []
    assert dbt.server.documents[0].startswith("mutation { createQuery(")
    assert counted == [("query", 2, False)]
    dbt = connect([httpx.ConnectError], settings=settings)
    refused(lambda: dbt.client.compile(SPEC), UNREACHABLE, "network")
    assert len(dbt.server.requests) == 1 and dbt.time.sleeps == []
    assert counted[-1] == ("compile", 2, False)


def test_a_timeout(connect):
    dbt = connect([httpx.ReadTimeout])
    refused(lambda: dbt.client.run(SPEC), "dbt Cloud didn't answer within 60 s.", "network")
    assert len(dbt.server.requests) == 1
    dbt = connect([httpx.ReadTimeout] * 4)
    refused(dbt.client.environment_info, "dbt Cloud didn't answer within 60 s.", "network")
    assert dbt.time.sleeps == [1.0, 2.0, 4.0]
    # past the deadline, a timeout is the deadline's sentence
    time = Time()

    def slow(document: str):
        time.now += 61
        return httpx.ReadTimeout

    dbt = connect(slow, time=time)
    refused(lambda: dbt.client.run(SPEC), TOOK_LONGER.format(60), "deadline")
    assert len(dbt.server.requests) == 1


# ---- what the first review found ---------------------------------------------------------------------------------


@pytest.mark.parametrize("host", ("0x7f.0.0.1", "0xa9.0xfe.0xa9.0xfe", "0177.0.0.1", "2130706433", "127.1",
                                  "semantic-layer.cloud.getdbt.123", "evil.0x7f"))
def test_without_the_list_an_address_is_refused_however_it_is_spelled(host):
    sentence = NOT_A_HOST.format(host)
    refused(lambda: client.check_host(host, "https", {}), sentence, "host")
    refused_client(dataclasses.replace(SETTINGS, host=host), {}, sentence)


def test_discovery_errors_name_the_discovery_host(connect):
    dbt = connect([plain(404)], settings=DISCOVERY)
    refused(lambda: dbt.client.discovery_page("models"), "dbt Cloud has no API at metadata.cloud.getdbt.com. Check "
            "the host: copy it from dbt Cloud › Account settings › Access URLs.", "refused")

    def unreachable(request):
        raise httpx.ConnectError("no route", request=request)

    dbt = connect(unreachable, settings=DISCOVERY)
    refused(lambda: dbt.client.discovery_page("models"), "dbt Cloud couldn't be reached (connect error). Check the "
            "host, metadata.cloud.getdbt.com, and your connection.", "network")


def test_a_metric_order_with_a_bad_name_says_metric():
    spec = QuerySpec(metrics=("orders",), order_by=(client.OrderBy("x') or 1=1", True, metric=True),))
    with pytest.raises(ProjectError, match=r"^'x\\'\) or 1=1' isn't a metric name\.$|isn't a metric name\.$"):
        spec.arguments(123456, client.Api())


def test_a_warehouse_permission_error_isnt_a_refused_token(connect):
    dbt = connect([errors("permission denied for relation fct_orders")])
    refused(dbt.client.environment_info, "dbt Cloud refused the request: permission denied for relation fct_orders",
            "refused")


@pytest.mark.parametrize("status", (500, 502, 504))
def test_a_mutation_is_never_sent_twice_after_a_server_error(connect, status):
    """dbt Cloud may have taken a createQuery or compileSql that answered 5xx:
    sending it again could run, and bill, it twice."""
    counted = []
    settings = dataclasses.replace(SETTINGS, on_request=lambda *args: counted.append(args))
    dbt = connect([plain(status)], settings=settings)
    refused(lambda: dbt.client.run(SPEC), f"dbt Cloud had a problem ({status}). Try again in a minute.", "server")
    assert len(dbt.server.requests) == 1 and dbt.time.sleeps == [] and counted == [("query", 2, False)]
    dbt = connect([plain(status)], settings=settings)
    refused(lambda: dbt.client.compile(SPEC), f"dbt Cloud had a problem ({status}). Try again in a minute.", "server")
    assert len(dbt.server.requests) == 1


@pytest.mark.parametrize("status", (429, 503))
def test_a_mutation_dbt_cloud_didnt_take_is_sent_again(connect, status):
    dbt = connect([plain(status), created(), done(table(ROWS))])
    assert dbt.client.run(SPEC).rows
    assert [d.split("(")[0] for d in dbt.server.documents] == ["mutation { createQuery", "mutation { createQuery",
                                                               "query { query"]


def test_a_query_stopped_at_the_deadline_still_counts(connect):
    """ml has no cancel: dbt Cloud may finish, and bill, a query ml stopped waiting for."""
    counted = []
    settings = dataclasses.replace(SETTINGS, on_request=lambda *args: counted.append(args), timeout_seconds=2)

    def answer(document: str) -> httpx.Response:
        return created() if "createQuery" in document else polled("RUNNING")

    dbt = connect(answer, settings=settings)
    refused(lambda: dbt.client.run(SPEC), TOOK_LONGER.format(2), "deadline")
    assert counted == [("query", 2, True)]
    dbt = connect([created(), polled("FAILED", error="no")], settings=settings)
    refused(lambda: dbt.client.run(SPEC), "dbt Cloud couldn't run this query: no", "failed")
    assert counted[-1] == ("query", 2, False)  # a failed query isn't billed


def test_an_answer_that_trickles_stops_at_the_deadline(connect):
    time = Time()

    def drip():
        for _ in range(40):
            time.now += 0.5  # half a second a byte
            yield b" "

    dbt = connect([httpx.Response(200, content=drip())], time=time,
                  settings=dataclasses.replace(SETTINGS, timeout_seconds=2))
    started = time.now
    refused(lambda: dbt.client.run(SPEC), TOOK_LONGER.format(2), "deadline")
    assert time.now - started <= 3


def test_an_answer_over_the_cap_is_never_read_whole(connect, monkeypatch):
    monkeypatch.setattr(client, "MAX_RESPONSE", 1000)
    read = []

    def big():
        for _ in range(100):
            read.append(1)
            yield b"x" * 100

    dbt = connect([httpx.Response(200, content=big())])
    refused(dbt.client.environment_info, "dbt Cloud's answer was over 0 MB.", "refused")
    assert len(read) <= 11


def test_a_blank_hosts_list_allows_no_host():
    blank = {"DBT_CLOUD_HOSTS": "  "}
    refused(lambda: client.check_host(HOST, "https", blank), NOT_A_HOST.format(HOST), "host")
    refused_client(SETTINGS, blank, NOT_A_HOST.format(HOST))


def test_times_in_a_zone_are_read_as_that_zones_wall_time(connect):
    fields = [{"name": "METRIC_TIME__DAY", "type": "datetime", "tz": "Asia/Kolkata"}, {"name": "N", "type": "integer"}]
    rows = [{"METRIC_TIME__DAY": "2026-11-30T18:30:00.000Z", "N": 1}]
    dbt = connect([created(), done(table(rows, fields))])
    frame = dbt.client.run(SPEC).frame()
    assert str(frame["METRIC_TIME__DAY"][0]) == "2026-12-01 00:00:00"
