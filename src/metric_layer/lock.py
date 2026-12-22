"""The project lock: one command at a time changes a project's data.

`ml build`, `ml ingest` and `ml run` hold data/.lock (an OS file lock through
oscompat, released when the process ends, however it ends). It is re-entrant in
the thread that holds it, so `ml run` can hold it and call both. Another thread
or process fails fast and says who holds it:

    ml build is running in this project (since 11:42:07, pid 4123). Try again when it finishes.
"""

from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Iterator

from . import oscompat
from .files import ProjectError

if TYPE_CHECKING:
    from .project import Project

_held: dict[Path, list] = {}  # lock file -> [depth, open handle, owning thread]
_guard = threading.Lock()


def lock_path(project: Project) -> Path:
    return project.data / ".lock"


def holder(path: Path) -> dict | None:
    """Who holds the lock, as its holder wrote it, if it says."""
    try:
        info = json.loads(path.read_text(encoding="utf-8") or "null")
    except (OSError, ValueError):
        return None
    return info if isinstance(info, dict) else None


def busy_message(path: Path) -> str:
    info = holder(path)
    if not info:
        return "Another ml command is running in this project. Try again when it finishes."
    since = info.get("since", "")
    try:
        since = datetime.fromisoformat(since).astimezone().strftime("%H:%M:%S")
    except (TypeError, ValueError):
        pass
    return f"{info.get('command', 'Another ml command')} is running in this project (since {since}, pid {info.get('pid')}). Try again when it finishes."


@contextmanager
def project_lock(project: Project, command: str) -> Iterator[None]:
    """Holds the project lock for `command` ("ml build"), or fails fast."""
    path = lock_path(project)  # project.root is absolute, so one project has one key
    with _guard:
        held = _held.get(path)
        if held is not None and held[2] != threading.get_ident():
            raise ProjectError(busy_message(path))
        if held is not None:
            held[0] += 1
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(path, "a+", encoding="utf-8", newline="\n")
            if not oscompat.lock_exclusive(handle.fileno()):
                handle.close()
                raise ProjectError(busy_message(path))
            handle.seek(0)
            handle.truncate()
            handle.write(json.dumps({"command": command, "pid": os.getpid(),
                                     "since": datetime.now().astimezone().isoformat(timespec="seconds")}))
            handle.flush()
            _held[path] = held = [1, handle, threading.get_ident()]
    try:
        yield
    finally:
        with _guard:
            held[0] -= 1
            if held[0] == 0:
                handle = held[1]
                del _held[path]
                try:
                    handle.seek(0)
                    handle.truncate()
                    handle.flush()
                finally:
                    oscompat.unlock(handle.fileno())
                    handle.close()
