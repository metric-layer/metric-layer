"""`make dev`: ml dev on this checkout's own code, live.

Runs `ml dev` with the options given and starts it again when a file in
src/metric_layer changes. A page (src/metric_layer/web) needs no restart: ml dev
tells the browser itself, because ML_LIVE_CODE is set (devserver/events.py).
When a change stops ml dev from starting, this waits for the next one.

Not watched: the templates, which only `ml demo` reads (`make demo`).
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

CODE = Path(__file__).resolve().parents[1] / "src" / "metric_layer"
NOT_WATCHED = {"web", "__pycache__", "template", "template_new", "template_dbt_cloud"}
EVERY = 0.5  # seconds between looks
TO_STOP = 6  # seconds ml dev gets to stop (it takes 4 at most)


def look() -> dict[str, tuple[int, int]]:
    """Each watched file's modification time and size."""
    found = {}
    for current, folders, files in os.walk(CODE):
        folders[:] = [name for name in folders if name not in NOT_WATCHED]
        for name in files:
            path = Path(current) / name
            try:
                info = path.stat()
            except OSError:  # gone since the walk
                continue
            if not name.startswith("."):
                found[path.relative_to(CODE.parents[1]).as_posix()] = (info.st_mtime_ns, info.st_size)
    return found


def settled(before: dict) -> tuple[dict, list[str]]:
    """What is there once two looks agree (a branch switch writes many files), and what changed."""
    now = look()
    while now != before:
        time.sleep(0.2)
        again = look()
        if again == now:
            break
        now = again
    return now, sorted(path for path in {*before, *now} if before.get(path) != now.get(path))


def start(options: list[str]) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-m", "metric_layer", "dev", *options],
                            env={**os.environ, "ML_LIVE_CODE": "1"})


def stop(server: subprocess.Popen) -> None:
    if server.poll() is None:
        server.terminate()
        try:
            server.wait(TO_STOP)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


def main(options: list[str]) -> int:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so the server is stopped too
    seen, server, restarted = look(), start(options), False
    try:
        while True:
            time.sleep(EVERY)
            seen, changed = settled(seen)
            if changed:
                more = f" and {len(changed) - 1} more" if len(changed) > 1 else ""
                print(f"{time.strftime('%H:%M:%S')}  {changed[0]}{more} changed   restarting", flush=True)
                stop(server)
                server, restarted = start(options), True
            elif server.poll() is not None:
                if not restarted:  # it never started, a busy port say: ml dev has said why
                    return server.returncode
                print("ml dev stopped. It starts again at the next change; Ctrl+C ends this.", flush=True)
                while look() == seen:
                    time.sleep(EVERY)
    except KeyboardInterrupt:  # the terminal gave the server its Ctrl+C too
        try:
            server.wait(TO_STOP)
        except (KeyboardInterrupt, subprocess.TimeoutExpired):
            pass
        return 130
    finally:
        stop(server)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
