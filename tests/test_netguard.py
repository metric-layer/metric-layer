"""The network guard (tests/netguard, started by conftest): tests stay on this machine.

Every check of a refusal uses addresses and names that lead nowhere even if the guard
failed: 192.0.2.1 is documentation-only (RFC 5737) and .invalid never resolves; the
real Snowflake connector's check also gets a dead proxy.
"""

from __future__ import annotations

import importlib
import os
import socket
import subprocess
import sys
import textwrap
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import NetworkRefused, netguard, refusals

NOWHERE = "192.0.2.1"
SUFFIX = ". Mark the test network (@pytest.mark.network), or run pytest with --allow-network, to let it through."


def _refused() -> list[str]:
    return [line.split(" (process ")[0] for line in refusals()]


def _run(code: str, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8",
                          timeout=120, **kwargs)


def test_a_socket_to_another_host_is_refused():
    with pytest.raises(NetworkRefused) as refused:
        socket.create_connection((NOWHERE, 443), timeout=1)
    assert str(refused.value) == f"Tests stay on this machine: a connection to {NOWHERE} was refused{SUFFIX}"
    with pytest.raises(NetworkRefused, match=r"^Tests stay on this machine: a lookup of ml-guard\.invalid was refused"):
        socket.getaddrinfo("ml-guard.invalid", 443)
    with pytest.raises(NetworkRefused, match="a lookup of ml-guard.invalid"):
        socket.gethostbyname("ml-guard.invalid")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tcp:
        with pytest.raises(NetworkRefused, match=f"a connection to {NOWHERE}"):
            tcp.connect_ex((NOWHERE, 80))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        with pytest.raises(NetworkRefused, match=f"a datagram to {NOWHERE}"):
            udp.sendto(b"x", (NOWHERE, 53))
    assert _refused() == [f"a connection to {NOWHERE}", "a lookup of ml-guard.invalid", "a lookup of ml-guard.invalid",
                          f"a connection to {NOWHERE}", f"a datagram to {NOWHERE}"]


def test_this_machine_stays_open(free_port):
    with socket.create_server(("127.0.0.1", free_port)):
        for host in ("127.0.0.1", "localhost"):
            with socket.create_connection((host, free_port), timeout=5):
                pass
    assert socket.getaddrinfo("localhost", free_port)
    assert socket.getaddrinfo(NOWHERE, 443)  # an address needs no lookup: connecting to it is what's refused
    assert _refused() == []


@pytest.mark.parametrize("host, local", [
    ("127.0.0.1", True), ("127.8.9.1", True), ("::1", True), ("[::1]", True), ("::ffff:127.0.0.1", True),
    ("localhost", True), ("LOCALHOST.", True), ("app.localhost", True), ("0.0.0.0", True), ("::", True),
    ("", True), (None, True), (b"localhost", True),
    (NOWHERE, False), ("10.0.0.1", False), ("169.254.169.254", False), ("::ffff:10.0.0.1", False),
    ("fe80::1%lo0", False), ("example.com", False), ("localhost.example.com", False),
    ("xy12345.snowflakecomputing.com", False),
])
def test_what_counts_as_this_machine(host, local):
    assert netguard.is_local(host) is local


@pytest.mark.network
def test_a_test_marked_network_is_let_through():
    assert netguard.allowed() and os.environ[netguard.ALLOW] == "allow"  # its children see it too


def test_a_child_process_is_guarded_too():
    code = f"import socket; socket.create_connection(({NOWHERE!r}, 443), timeout=1)"
    done = _run(code)
    assert done.returncode != 0
    assert f"NetworkRefused: Tests stay on this machine: a connection to {NOWHERE} was refused" in done.stderr
    # an environment of the test's own, without PYTHONPATH, keeps the guard
    bare = {name: os.environ[name] for name in ("PATH", "SYSTEMROOT", "HOME") if name in os.environ}
    done = _run(code, env=bare)
    assert "NetworkRefused" in done.stderr
    assert _refused() == [f"a connection to {NOWHERE}"] * 2


def test_a_tests_own_sitecustomize_still_runs_after_the_guard(tmp_path, monkeypatch):
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text("import builtins\nbuiltins.OWN_SITE = True\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(site), os.environ["PYTHONPATH"]]))
    done = _run("import builtins, ml_netguard; print(getattr(builtins, 'OWN_SITE', False), ml_netguard.started())")
    assert done.stdout.split() == ["True", "True"], done.stderr


FAKE_CONNECTOR = {  # what a Snowflake connector looks like to the guard: it would sign in on construction
    "snowflake/__init__.py": "",
    "snowflake/connector/__init__.py": """\
        opened = []

        class Connection:
            def __init__(self, **kwargs):
                opened.append(kwargs)

        SnowflakeConnection = Connection

        def connect(**kwargs):
            return Connection(**kwargs)
        """,
    "snowflake/connector/aio/__init__.py": """\
        from .. import opened

        class SnowflakeConnection:
            def __init__(self, **kwargs):
                opened.append(kwargs)
        """,
}


def test_a_snowflake_connector_that_arrives_later_never_connects(tmp_path):
    """pd6's run: the connector was installed while the suite ran, and ml ingest's child
    signed in. Here a connector first on the child's path is imported after the guard."""
    for name, text in FAKE_CONNECTOR.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    code = textwrap.dedent("""\
        import snowflake.connector as connector, snowflake.connector.aio as aio
        for start in (connector.connect, connector.SnowflakeConnection, aio.SnowflakeConnection):
            try:
                start(account="xy12345", user="ML_BUILDER", password="placeholder")
            except Exception as error:
                print(type(error).__name__, error)
        print("opened:", connector.opened)
        """)
    done = _run(code, env={**os.environ, "PYTHONPATH": os.pathsep.join([str(tmp_path), os.environ["PYTHONPATH"]])})
    refused = f"NetworkRefused Tests stay on this machine: a Snowflake connection to xy12345 was refused{SUFFIX}"
    assert done.stdout.splitlines() == [refused] * 3 + ["opened: []"], done.stderr
    assert _refused() == ["a Snowflake connection to xy12345"] * 3


@pytest.mark.snowflake
def test_the_real_snowflake_connector_never_connects(monkeypatch):
    connector = pytest.importorskip("snowflake.connector")
    # a dead proxy too, so that a broken guard fails here rather than signing in
    for name, value in {"HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9", "NO_PROXY": ""}.items():
        monkeypatch.setenv(name, value)
    aio = importlib.import_module("snowflake.connector.aio")
    for start in (connector.connect, connector.SnowflakeConnection, aio.SnowflakeConnection):
        with pytest.raises(NetworkRefused, match="a Snowflake connection to xy12345 was refused"):
            start(account="xy12345", user="ML_BUILDER", password="placeholder", login_timeout=5)
    assert _refused() == ["a Snowflake connection to xy12345"] * 3


def test_tests_and_mls_own_dbt_runs_send_no_usage_statistics():
    """conftest turns dbt's and dlt's tracking off for the whole run; ml's own dbt
    runs turn dbt's off whatever the environment says (dlt's: test_ingest)."""
    from types import SimpleNamespace

    from metric_layer import dbt

    assert os.environ["DO_NOT_TRACK"] == "1" and os.environ["DBT_SEND_ANONYMOUS_USAGE_STATS"] == "false"
    assert os.environ["RUNTIME__DLTHUB_TELEMETRY"] == "false"
    context = SimpleNamespace(timezone="UTC", warehouse_path=None, raw_path=None)
    env = dbt.dbt_env(context, {"PATH": "/bin", "DO_NOT_TRACK": "0", "DBT_SEND_ANONYMOUS_USAGE_STATS": "true"})
    assert env["DO_NOT_TRACK"] == "1" and env["DBT_SEND_ANONYMOUS_USAGE_STATS"] == "false"


INNER = """\
import os, socket, pytest
import conftest, ml_netguard

def test_swallowed():
    try:
        socket.create_connection(("192.0.2.1", 443), timeout=1)
    except Exception:
        pass

@pytest.mark.network
def test_marked():
    assert ml_netguard.allowed()

def test_after_the_marked_one():
    assert ml_netguard.started() and not ml_netguard.allowed()
    assert conftest.BROWSER_ARGS == [conftest.BROWSER_RULES]
"""

INNER_ALLOWED = """\
import conftest, ml_netguard

def test_let_through():
    assert ml_netguard.allowed() and conftest.BROWSER_ARGS == []
"""


def _inner_pytest(tmp_path: Path, code: str, *options: str) -> subprocess.CompletedProcess:
    """A pytest run of its own, with this conftest as a plugin."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_inner.py").write_text(code, encoding="utf-8")
    paths = [str(Path(__file__).parent), os.environ.get("PYTHONPATH", "")]
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "conftest", "-p", "no:cacheprovider", "-q", "-c", str(tmp_path / "pytest.ini"),
         "--rootdir", str(tmp_path), "--basetemp", str(tmp_path / "basetemp"), *options, str(tmp_path / "test_inner.py")],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, paths))},
        capture_output=True, text=True, encoding="utf-8", timeout=300,
    )


def test_a_swallowed_refusal_still_fails_the_test(tmp_path):
    done = _inner_pytest(tmp_path / "guarded", INNER)
    out = done.stdout
    assert done.returncode == 1 and "3 passed, 1 error" in out, out + done.stderr
    assert "ERROR at teardown of test_swallowed" in out
    assert (f"Tests stay on this machine, but this test reached for a connection to {NOWHERE} (process "
            in out.replace("\n", " "))
    assert _refused() == []  # the run inside wrote to a log of its own


def test_allow_network_turns_the_guard_off_for_a_run(tmp_path):
    done = _inner_pytest(tmp_path / "allowed", INNER_ALLOWED, "--allow-network")
    assert done.returncode == 0 and "1 passed" in done.stdout, done.stdout + done.stderr


class _Hello(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"hello"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.mark.browser
def test_the_shared_browser_looks_up_only_this_machine(browser, free_port):
    server = ThreadingHTTPServer(("127.0.0.1", free_port), _Hello)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    page = browser.new_page()
    try:
        for host in ("127.0.0.1", "localhost"):
            page.goto(f"http://{host}:{free_port}/")
            assert page.text_content("body") == "hello"
        # Chromium would send ml-guard.localhost to this machine too; the guard's rule refuses every other name
        with pytest.raises(Exception, match="ERR_NAME_NOT_RESOLVED"):
            page.goto(f"http://ml-guard.localhost:{free_port}/")
    finally:
        page.close()
        server.shutdown()
        server.server_close()
