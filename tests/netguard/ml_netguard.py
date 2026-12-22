"""Tests stay on this machine: the test run's network guard (tests/conftest.py starts it).

While it is on, in the test process and in every Python child the tests start (this
folder comes first on their PYTHONPATH, and its sitecustomize.py starts the guard there):

- a socket connects or sends only to loopback (127.0.0.0/8, ::1, localhost) or over a
  Unix socket, and only loopback names are looked up;
- Snowflake's connector never connects, whatever the host or proxy. Version 5 opens its
  sockets in a native core that Python's socket module never sees, so its Connection
  classes refuse before they start, in a connector imported later too.

Each refusal raises NetworkRefused and is added to the file PYTEST_ML_NETWORK_LOG names,
so conftest fails the test even when the code under test swallowed the error, or a child
process did the reaching. PYTEST_ML_NETWORK=allow lets everything through: conftest sets
it for a test marked network, and for a run with --allow-network.

Not covered: sockets opened outside Python's socket module (DuckDB's httpfs, another
native library), a child started with python -I or -E (they skip PYTHONPATH), and a
proxy on loopback that HTTP_PROXY or the system settings point at.
"""

from __future__ import annotations

import functools
import ipaddress
import os
import socket
import sys

LOG = "PYTEST_ML_NETWORK_LOG"
ALLOW = "PYTEST_ML_NETWORK"
SNOWFLAKE_MODULES = ("snowflake.connector", "snowflake.connector.aio")

_REAL: dict = {}


class NetworkRefused(Exception):
    """A test reached for a host other than this machine. Not an OSError, so code that
    retries network errors (dlt, Snowflake's connector) stops at once."""


def allowed() -> bool:
    return os.environ.get(ALLOW) == "allow"


def _name(host) -> str:
    if isinstance(host, (bytes, bytearray)):
        host = bytes(host).decode("ascii", "replace")
    return str(host).strip().strip("[]").rstrip(".").lower()


def _address(name: str):
    try:
        return ipaddress.ip_address(name.split("%", 1)[0])
    except ValueError:
        return None


def is_local(host) -> bool:
    """Whether a host (a name, an address, None) is this machine."""
    if host is None:
        return True
    name = _name(host)
    if name in ("", "localhost") or name.endswith(".localhost"):
        return True
    address = _address(name)
    if address is None:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return address.is_loopback or address.is_unspecified or bool(mapped and mapped.is_loopback)


def refuse(what: str, host) -> None:
    """Writes `what` ("a connection to", "a lookup of") `host` to the log, then raises."""
    text = f"{what} {host}"
    path = os.environ.get(LOG)
    if path:
        try:
            with open(path, "a", encoding="utf-8") as log:
                log.write(f"{text} (process {os.getpid()})\n")
        except OSError:
            pass
    raise NetworkRefused(
        f"Tests stay on this machine: {text} was refused. Mark the test network "
        "(@pytest.mark.network), or run pytest with --allow-network, to let it through."
    )


# ---- sockets ---------------------------------------------------------------------------


def _check(sock, address, what: str) -> None:
    if allowed() or sock.family not in (socket.AF_INET, socket.AF_INET6):
        return  # a Unix socket, or another local family
    host = address[0] if isinstance(address, tuple) and address else address
    if not is_local(host):
        refuse(what, host)


def _connect(self, address):
    _check(self, address, "a connection to")
    return _REAL["connect"](self, address)


def _connect_ex(self, address):
    _check(self, address, "a connection to")
    return _REAL["connect_ex"](self, address)


def _sendto(self, data, *args):
    if args:
        _check(self, args[-1], "a datagram to")
    return _REAL["sendto"](self, data, *args)


def _sendmsg(self, buffers, *args):
    if len(args) >= 3 and args[2] is not None:
        _check(self, args[2], "a datagram to")
    return _REAL["sendmsg"](self, buffers, *args)


def _lookup(name: str):
    """A name lookup that refuses names other than this machine's. An address needs no
    lookup: connecting to it is what the socket checks."""
    real = _REAL[name]

    @functools.wraps(real)
    def lookup(*args, **kwargs):
        host = args[0] if args else kwargs.get("host", kwargs.get("hostname"))
        if not allowed() and not is_local(host) and _address(_name(host)) is None:
            refuse("a lookup of", host)
        return real(*args, **kwargs)

    return lookup


# ---- Snowflake ---------------------------------------------------------------------------


def refuse_snowflake(module) -> None:
    """Makes the Connection classes of a Snowflake connector module refuse to start."""
    for name in ("Connection", "SnowflakeConnection"):
        cls = getattr(module, name, None)
        if not isinstance(cls, type) or "_ml_netguard" in vars(cls):
            continue
        cls.__init__ = _refusing(cls.__init__)
        cls._ml_netguard = True


def _refusing(init):
    @functools.wraps(init)
    def __init__(self, *args, **kwargs):
        if not allowed():
            where = kwargs.get("account") or kwargs.get("host") or kwargs.get("connection_name") or "Snowflake"
            refuse("a Snowflake connection to", where)
        init(self, *args, **kwargs)

    return __init__


class _SnowflakeHook:
    """A finder first on sys.meta_path: a Snowflake connector module that loads later
    has its Connection classes refused as soon as it has run."""

    def find_spec(self, name, path=None, target=None):
        if name not in SNOWFLAKE_MODULES:
            return None
        for finder in sys.meta_path:
            if finder is self or not hasattr(finder, "find_spec"):
                continue
            spec = finder.find_spec(name, path, target)
            if spec is None:
                continue
            if spec.loader is not None and hasattr(spec.loader, "exec_module"):
                spec.loader = _RefusingLoader(spec.loader)
            return spec
        return None

    def invalidate_caches(self) -> None:
        pass


class _RefusingLoader:
    """Runs another loader, then refuse_snowflake on the module it made."""

    def __init__(self, inner):
        self._inner = inner

    def create_module(self, spec):
        return self._inner.create_module(spec)

    def exec_module(self, module) -> None:
        self._inner.exec_module(module)
        refuse_snowflake(module)

    def __getattr__(self, name):
        return getattr(self._inner, name)


# ---- starting ----------------------------------------------------------------------------


def start() -> None:
    """Starts the guard in this process (once)."""
    if _REAL:
        return
    for name in ("connect", "connect_ex", "sendto", "sendmsg"):
        if hasattr(socket.socket, name):
            _REAL[name] = getattr(socket.socket, name)
    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        _REAL[name] = getattr(socket, name)
    socket.socket.connect = _connect
    socket.socket.connect_ex = _connect_ex
    socket.socket.sendto = _sendto
    if "sendmsg" in _REAL:
        socket.socket.sendmsg = _sendmsg
    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        setattr(socket, name, _lookup(name))
    sys.meta_path.insert(0, _SnowflakeHook())
    for name in SNOWFLAKE_MODULES:
        if name in sys.modules:
            refuse_snowflake(sys.modules[name])


def started() -> bool:
    return bool(_REAL)
