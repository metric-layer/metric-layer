"""What differs between operating systems, in one place (contract Part 11, D19.3).

Rule 18: replacing a file, the project lock, this computer's time zone, the
console, process groups and stopping them, and finding dbt next to Python go
through this module and nowhere else; a test greps the package for the calls
that differ and fails on any outside this file.

F0-seams-11 wrote the POSIX half (macOS and Linux). The Windows branches below
keep what ml did before this module existed, or follow D19.3 where that is a
line or two; PP-win fills the Windows half, proves it on Windows CI and owns this
file from then on.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Mapping

WINDOWS: bool = sys.platform == "win32"

# Where POSIX keeps this computer's zone. Module constants, so tests can point
# them at their own files.
LOCALTIME = Path("/etc/localtime")
TIMEZONE_FILE = Path("/etc/timezone")


def replace(src: Path | str, dst: Path | str) -> None:
    """Moves src over dst in one step: a reader sees the old file or the new one.

    POSIX: os.replace. Windows (PP-win): a rename with POSIX semantics, so dst is
    replaced even while DuckDB holds it open, with retries; until then os.replace."""
    os.replace(src, dst)


def open_no_follow(path: Path | str) -> int:
    """A file descriptor for reading `path`, never through a link where the OS can
    refuse one (O_NOFOLLOW: ELOOP); binary on Windows. Callers still check
    is_symlink() for systems without the flag."""
    return os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))


_umask_lock = threading.Lock()


def new_file_mode() -> int:
    """0666 less this process's umask: the mode open() gives a new file."""
    with _umask_lock:
        mask = os.umask(0o022)
        os.umask(mask)
    return 0o666 & ~mask


def lock_exclusive(fd: int) -> bool:
    """Takes an exclusive lock on an open file without waiting. True when this
    process now holds it; False when someone else does."""
    if WINDOWS:  # PP-win: one byte far past the holder's note, so others can still read it
        import msvcrt

        position = os.lseek(fd, 0, os.SEEK_CUR)
        try:
            os.lseek(fd, _WINDOWS_LOCKED_BYTE, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        finally:
            os.lseek(fd, position, os.SEEK_SET)
        return True
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def unlock(fd: int) -> None:
    if WINDOWS:
        import msvcrt

        position = os.lseek(fd, 0, os.SEEK_CUR)
        try:
            os.lseek(fd, _WINDOWS_LOCKED_BYTE, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.lseek(fd, position, os.SEEK_SET)
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)


_WINDOWS_LOCKED_BYTE = 2_147_483_646  # D19.3: past any content, so the holder's details stay readable


@contextmanager
def lock(path: Path, timeout: float = 10.0) -> Iterator[None]:
    """Holds an exclusive lock on the file `path` (made if missing) for a short
    critical section, such as rewriting data/explores.json (Part 12, 12.2.3),
    waiting up to `timeout` seconds for another process or thread to let go."""
    from .files import ProjectError

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+", encoding="utf-8")
    try:
        deadline = time.monotonic() + max(timeout, 0)
        while not lock_exclusive(handle.fileno()):
            if time.monotonic() >= deadline:
                raise ProjectError(f"{path.name} stayed locked by another ml for {timeout:g} s. Try again.")
            time.sleep(0.05)
        try:
            yield
        finally:
            unlock(handle.fileno())
    finally:
        handle.close()


def _is_zone(name: str) -> bool:
    if not name or name.startswith(("/", ".")) or ".." in name:
        return False
    from zoneinfo import ZoneInfo

    try:
        ZoneInfo(name)
    except Exception:
        return False
    return True


def local_zone(env: Mapping[str, str] | None = None) -> str:
    """This computer's IANA zone. POSIX: TZ when it names one, else the zone
    /etc/localtime links to, else /etc/timezone, else UTC (what a server or a
    container has). Windows (PP-win): TZ when it is an IANA name, else the
    registry's zone through tzlocal, else UTC."""
    env = os.environ if env is None else env
    zone = (env.get("TZ") or "").lstrip(":")
    if _is_zone(zone):
        return zone
    if WINDOWS:
        try:
            import tzlocal  # PP-win adds the dependency (tzlocal>=5.2; sys_platform == "win32")

            zone = tzlocal.get_localzone_name() or ""
        except Exception:
            zone = ""
        return zone if _is_zone(zone) else "UTC"
    try:
        link = os.readlink(LOCALTIME)
    except OSError:
        link = ""
    if "zoneinfo/" in link:
        zone = link.split("zoneinfo/", 1)[1]
        if _is_zone(zone):
            return zone
    try:
        zone = TIMEZONE_FILE.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        zone = ""
    return zone if _is_zone(zone) else "UTC"


def configure_console() -> None:
    """Makes stdout and stderr write UTF-8 when they aren't a console, so ✓, ✗ and
    · never raise UnicodeEncodeError in a pipe. cli.main calls it first. A console
    already writes Unicode, and a stream that is UTF-8 already is left alone."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            if stream.isatty():
                continue
        except (OSError, ValueError):
            continue
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("_", "-")
        if encoding in ("utf-8", "utf8"):
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def child_env(env: Mapping[str, str]) -> dict[str, str]:
    """The environment for a child process: text is UTF-8 (rule 16). On Windows an
    IANA TZ is dropped, because Windows' C runtime misreads it (rule 19)."""
    result = dict(env)
    result["PYTHONUTF8"] = "1"
    result["PYTHONIOENCODING"] = "utf-8"
    if WINDOWS and _is_zone((result.get("TZ") or "").lstrip(":")):
        del result["TZ"]
    return result


def popen_kwargs() -> dict:
    """Starts a child in its own process group, so it and everything it starts
    can be stopped together (terminate_tree)."""
    if WINDOWS:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def terminate_tree(proc: subprocess.Popen, grace: float = 10) -> None:
    """Stops a child started with popen_kwargs() and everything it started.
    POSIX: SIGTERM to its group, SIGKILL after `grace` seconds. Windows (PP-win):
    CTRL_BREAK_EVENT to the group, then taskkill /T /F."""
    if proc.poll() is not None:
        return
    if WINDOWS:
        try:
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        except OSError:
            pass
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)
            proc.wait()
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + max(grace, 0)
    while proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


def executable(name: str) -> Path:
    """The console script `name` installed next to this Python (dbt, or dbt.exe
    on Windows), never another one on PATH. The path may not exist; callers say so."""
    folder = Path(sys.executable).parent
    found = shutil.which(name, path=str(folder))
    return Path(found) if found else folder / name


def file_url(path: Path) -> str:
    """file:///home/ada/x on POSIX, file:///C:/Users/ada/x on Windows."""
    return Path(path).resolve().as_uri()
