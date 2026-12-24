"""portability.yml's bundle-crosscheck (contract Part 11, D19.5 and D19.6).

    python crosscheck.py REFERENCE BUNDLE [BUNDLE ...]

Each bundle is read with read_bundle(verify=True), served with
`ml dev --bundle` on a free port, and asked for the first block of the sample's
sales_by_channel dashboard over all dates. Every bundle's answer must equal the reference's (a bundle
built on Linux with the same ML_TODAY): a bundle built on Windows means the
same thing as one built on Linux (rule 17).
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from metric_layer import oscompat
from metric_layer.bundle import read_bundle


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def first_block(folder: Path) -> dict:
    info = read_bundle(folder, verify=True)
    names = list(info["files"])
    assert names and not any("\\" in name for name in names), names
    port = free_port()
    log = tempfile.TemporaryFile()
    process = subprocess.Popen([sys.executable, "-m", "metric_layer", "dev", "--bundle", str(folder), "--port", str(port)],
                               stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **oscompat.popen_kwargs())
    try:
        deadline = time.monotonic() + 120
        while True:
            if process.poll() is not None:
                log.seek(0)
                raise AssertionError(f"ml dev --bundle {folder} stopped: {log.read().decode('utf-8', 'replace')}")
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2).close()
                break
            except OSError:
                assert time.monotonic() < deadline, "ml dev --bundle didn't start"
                time.sleep(0.2)
        request = urllib.request.Request(f"http://127.0.0.1:{port}/api/dashboards/sales_by_channel/blocks/0",
                                         data=json.dumps({"dates": "all"}).encode("utf-8"),
                                         headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)
    finally:
        oscompat.terminate_tree(process, grace=10)
        log.close()


def meaning(block):
    """The block without its timings ("ms", anywhere in it): what a bundle means, not how fast it ran."""
    if isinstance(block, dict):
        return {key: meaning(value) for key, value in block.items() if key != "ms"}
    if isinstance(block, list):
        return [meaning(value) for value in block]
    return block


def main(reference: str, *bundles: str) -> int:
    expected = meaning(first_block(Path(reference)))
    assert expected and expected.get("rows"), expected
    print(f"{reference}: {json.dumps(expected)[:240]}")
    for bundle in bundles:
        got = meaning(first_block(Path(bundle)))
        print(f"{bundle}: {json.dumps(got)[:120]}")
        assert got == expected, f"{bundle} differs from {reference}:\n{json.dumps(got)[:2000]}"
    print(f"{len(bundles)} bundle(s) mean the same as {reference}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
