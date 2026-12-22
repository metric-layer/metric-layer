"""The smoke's ml dev check (portability.yml; contract Part 11, D19.5).

    python dev_smoke.py ML PROJECT

Starts `ML dev --port <free>` in PROJECT the way ml starts its own children
(oscompat.popen_kwargs), checks /api/health, that /assets/ml.js is served as
text/javascript, and an MCP initialize; then stops it the way
oscompat.terminate_tree does: Ctrl+Break and then taskkill /T /F on Windows,
SIGTERM and then SIGKILL elsewhere. Run it with the Python ml is installed in.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from metric_layer import oscompat


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def get(url: str, data: bytes | None = None, headers: dict | None = None):
    request = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data else "GET")
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.headers, response.read()


def main(ml: str, project: str) -> int:
    port = free_port()
    log = Path(project).parent / "dev.log"
    base = f"http://127.0.0.1:{port}"
    with open(log, "wb") as out:
        process = subprocess.Popen([ml, "dev", "--port", str(port)], cwd=project, stdout=out, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, **oscompat.popen_kwargs())
    try:
        deadline = time.monotonic() + 120
        while True:
            if process.poll() is not None:
                raise SystemExit(f"ml dev stopped with {process.returncode} before it served")
            try:
                headers, body = get(f"{base}/api/health")
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise SystemExit("ml dev didn't answer /api/health within 120 s") from None
                time.sleep(0.2)
        assert json.loads(body)["ok"] is True, body
        print(f"/api/health: {body.decode('utf-8')}")

        headers, _ = get(f"{base}/assets/ml.js")
        assert headers["content-type"].startswith("text/javascript"), headers["content-type"]
        print(f"/assets/ml.js: {headers['content-type']}")

        initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                      "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "ml-ci-smoke", "version": "1"}}}
        headers, body = get(f"{base}/mcp", json.dumps(initialize).encode("utf-8"),
                            {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
        result = json.loads(body)["result"]
        assert result["serverInfo"]["name"] and result["protocolVersion"], result
        print(f"MCP initialize: {result['serverInfo']}, protocol {result['protocolVersion']}")

        # What the MCP page tells Claude Desktop to run (D19.4): this OS, and this ml, by its full path.
        headers, body = get(f"{base}/api/mcp/tools")
        connect = json.loads(body)["connect"]
        expected = "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux"
        assert connect["platform"] == expected, connect
        assert Path(connect["mlPath"]).name.lower() == ("ml.exe" if sys.platform == "win32" else "ml"), connect
        print(f"MCP page: platform {connect['platform']}, ml at {connect['mlPath']}")
    finally:
        began = time.monotonic()
        oscompat.terminate_tree(process, grace=10)
        took = time.monotonic() - began
        print(f"stopped with exit code {process.returncode} after {took:.1f} s")
        print(log.read_text(encoding="utf-8", errors="replace"))
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            raise SystemExit(f"port {port} still answers after ml dev stopped")
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
