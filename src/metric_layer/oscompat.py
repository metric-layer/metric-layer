"""What differs between operating systems, in one place (contract Part 11, D19.3).

Rule 18: replacing a file, the project lock, this computer's time zone, the
console, process groups and stopping them, and finding dbt next to Python go
through this module and nowhere else; a test greps the package for the calls
that differ and fails on any outside this file.

F0-seams-11 wrote the POSIX half (macOS and Linux); PP-win wrote the Windows half
and owns the file. tests/test_oscompat.py runs on every OS, tests/test_windows.py
on Windows only, and .github/workflows/portability.yml runs both on Windows.
"""

from __future__ import annotations

import errno
import functools
import ntpath
import os
import shutil
import signal
import stat
import subprocess
import sys
import sysconfig
import threading
import time
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from typing import Callable, Iterator, Mapping

from .files import ProjectError

WINDOWS: bool = sys.platform == "win32"

# Where POSIX keeps this computer's zone. Module constants, so tests can point
# them at their own files.
LOCALTIME = Path("/etc/localtime")
TIMEZONE_FILE = Path("/etc/timezone")


# ---- replacing a file ------------------------------------------------------------------------

# Windows' error codes that replace() acts on.
_ACCESS_DENIED, _SHARING_VIOLATION = 5, 32  # antivirus, OneDrive or another program has the file open
_NO_POSIX_RENAME = (1, 50, 87)  # INVALID_FUNCTION, NOT_SUPPORTED, INVALID_PARAMETER: FAT, exFAT, some network drives
_RETRY_DELAYS = (0.1, 0.2, 0.4, 0.8, 1.5)  # 5 retries over 3 s: such programs hold a new file briefly


class FileInUseError(ProjectError, PermissionError):
    """Windows wouldn't replace a file another program kept open. A ProjectError,
    printed as is; and an OSError, so code that undoes a swap on OSError still
    puts every file back. str() is the whole sentence; strerror and filename are
    its parts, for messages that add their own."""

    def __init__(self, shown: str):
        super().__init__(errno.EACCES, "another program has it open (often antivirus or a sync tool like OneDrive)", shown)

    def __str__(self) -> str:
        return (f"Windows wouldn't replace {self.filename}: {self.strerror}. "
                "Close it, or keep the project outside OneDrive, and run the command again.")


def replace(src: Path | str, dst: Path | str) -> None:
    """Moves src over dst in one step: a reader sees the old file or the new one.

    POSIX: os.replace. Windows: a rename with POSIX semantics (SetFileInformationByHandle,
    FileRenameInfoEx, REPLACE_IF_EXISTS | POSIX_SEMANTICS), which replaces dst even
    while another process has it open with delete sharing, as DuckDB opens every
    file: that process keeps reading the old file, and its next open gets the new
    one, as on Linux. Python's os.replace can't (bpo-46003). Where the volume can't
    rename that way (FAT, exFAT, some network drives) it is os.replace. Sharing
    violations and access denials are tried again 5 times over about 3 s, then
    raise FileInUseError naming the file."""
    if not WINDOWS:
        os.replace(src, dst)
        return
    _replace_on_windows(os.fspath(src), os.fspath(dst), _rename_posix_semantics, time.sleep)


def _replace_on_windows(src: str, dst: str, rename: Callable[[str, str], int], sleep: Callable[[float], None]) -> None:
    """replace() on Windows. `rename` returns 0 or Windows' error code; tests pass
    their own, so every branch runs on every OS."""
    if os.path.isdir(dst):
        os.replace(src, dst)  # Windows replaces no folder: say what os.replace says, at once
        return
    posix = True
    for delay in (*_RETRY_DELAYS, None):
        code = rename(src, dst) if posix else None
        if code == 0:
            return
        if code in _NO_POSIX_RENAME:
            posix = False
        if not posix:
            try:
                os.replace(src, dst)
                return
            except OSError as error:
                if getattr(error, "winerror", None) not in (_ACCESS_DENIED, _SHARING_VIOLATION):
                    raise
        elif code not in (_ACCESS_DENIED, _SHARING_VIOLATION):
            os.replace(src, dst)  # raises what it raises on POSIX too: a missing file, another disk
            return
        if delay is None:
            break
        sleep(delay)
    raise FileInUseError(_shown(dst))


def _shown(path: str) -> str:
    """A path as messages show it (rule 17): from the folder ml runs in when it is
    inside it (also when one of the two was reached through a link), else in full, with /."""
    full = Path(os.path.abspath(path))
    for here, there in ((Path.cwd(), full), (Path.cwd().resolve(), full.resolve())):
        try:
            return there.relative_to(here).as_posix()
        except (ValueError, OSError):
            continue
    return full.as_posix()


# The calls _rename_posix_semantics makes (winbase.h, winnt.h).
_DELETE, _SYNCHRONIZE = 0x00010000, 0x00100000
_SHARE_ALL = 0x1 | 0x2 | 0x4  # FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE
_OPEN_EXISTING = 3
_BACKUP_SEMANTICS, _OPEN_REPARSE_POINT = 0x02000000, 0x00200000  # folders too; a link itself, not its target
_FILE_RENAME_INFO_EX = 22  # FILE_INFO_BY_HANDLE_CLASS
# FILE_RENAME_FLAG_*: replace, POSIX semantics, and a read-only destination is replaced as on POSIX
# (Windows 10 1809 and later; where a volume refuses the flags, os.replace takes over).
_REPLACE_IF_EXISTS, _POSIX_SEMANTICS, _IGNORE_READONLY = 0x1, 0x2, 0x40


def _long_path(path: str) -> str:
    """An absolute Windows path, with the \\\\?\\ prefix once it is long enough to need it."""
    full = ntpath.abspath(path)
    if len(full) < 248 or full.startswith("\\\\?\\"):
        return full
    if full.startswith("\\\\"):
        return "\\\\?\\UNC\\" + full[2:]
    return "\\\\?\\" + full


def _rename_info(target: str):
    """FILE_RENAME_INFO for FileRenameInfoEx: the flags, no root folder, and the
    new name in UTF-16, FileNameLength in bytes without the closing NUL. Fixed-size
    fields, so the layout is the same wherever the tests build it."""
    import ctypes

    name = target.encode("utf-16-le")

    class RenameInfo(ctypes.Structure):
        _fields_ = (("Flags", ctypes.c_uint32), ("RootDirectory", ctypes.c_void_p),
                    ("FileNameLength", ctypes.c_uint32), ("FileName", ctypes.c_uint16 * (len(name) // 2 + 1)))

    info = RenameInfo()
    info.Flags = _REPLACE_IF_EXISTS | _POSIX_SEMANTICS | _IGNORE_READONLY
    info.RootDirectory = None
    info.FileNameLength = len(name)
    ctypes.memmove(ctypes.addressof(info) + RenameInfo.FileName.offset, name, len(name))
    return info


@functools.lru_cache(maxsize=None)
def _kernel32():
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    set_info = kernel32.SetFileInformationByHandle
    set_info.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    set_info.restype = wintypes.BOOL
    close = kernel32.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    return create, set_info, close, wintypes.HANDLE(-1).value


def _rename_posix_semantics(src: str, dst: str) -> int:
    """Renames src over dst with POSIX semantics: 0 when it worked, else Windows'
    error code (CreateFileW's or SetFileInformationByHandle's)."""
    import ctypes

    create, set_info, close, invalid = _kernel32()
    handle = create(_long_path(src), _DELETE | _SYNCHRONIZE, _SHARE_ALL, None, _OPEN_EXISTING,
                    _BACKUP_SEMANTICS | _OPEN_REPARSE_POINT, None)
    if handle is None or handle == invalid:
        return ctypes.get_last_error()
    try:
        info = _rename_info(_long_path(dst))
        if set_info(handle, _FILE_RENAME_INFO_EX, ctypes.byref(info), ctypes.sizeof(info)):
            return 0
        return ctypes.get_last_error()
    finally:
        close(handle)


def long_paths_enabled() -> bool:
    """Whether Windows lets this process use paths longer than 260 characters:
    LongPathsEnabled in the registry, since Python's manifest asks for them. True
    on POSIX."""
    if not WINDOWS:
        return True
    import ctypes

    try:
        check = ctypes.WinDLL("ntdll").RtlAreLongPathsEnabled
    except (AttributeError, OSError):
        return False
    check.argtypes, check.restype = (), ctypes.c_ubyte  # BOOLEAN
    return bool(check())


_TOO_LONG = 206  # ERROR_FILENAME_EXCED_RANGE
_PATH_NOT_FOUND = 3  # what a long path gives when long paths are off


def path_too_long(error: BaseException) -> str | None:
    """What to say when Windows refused a path for being longer than 260
    characters, else None. docs/windows.md ("Long paths") quotes the sentence."""
    if not WINDOWS or not isinstance(error, OSError):
        return None
    name = os.fsdecode(error.filename) if isinstance(error.filename, (str, bytes)) else ""
    code = getattr(error, "winerror", None)
    if code == _TOO_LONG or (code == _PATH_NOT_FOUND and len(name) >= 248 and not long_paths_enabled()):
        return (f"Windows refused a path longer than 260 characters: {PureWindowsPath(name).as_posix()}. Turn on long paths "
                "(docs/windows.md shows how) or keep the project in a short folder such as C:\\dev\\, "
                "and run the command again.")
    return None


def open_no_follow(path: Path | str) -> int:
    """A file descriptor for reading `path`, never through a link: OSError ELOOP for
    one, as O_NOFOLLOW gives on POSIX. Windows has no such flag, so a link or a
    junction is refused by lstat, and the file opened must be the one lstat saw (a
    link put in its place meanwhile is refused too); a folder raises IsADirectoryError
    there, as on POSIX. Binary on Windows."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    if not WINDOWS:
        return os.open(path, flags)
    before = os.lstat(path)
    if stat.S_ISLNK(before.st_mode) or getattr(before, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError(errno.ELOOP, "This is a link", os.fspath(path))
    if stat.S_ISDIR(before.st_mode):
        raise IsADirectoryError(errno.EISDIR, "Is a directory", os.fspath(path))
    handle = os.open(path, flags)
    after = os.fstat(handle)
    if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
        os.close(handle)
        raise OSError(errno.ELOOP, "This is a link", os.fspath(path))
    return handle


_WAIT_TIMEOUT, _SYNCHRONIZE_QUERY = 0x102, 0x00100000 | 0x1000  # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION


def running(pid: int) -> bool:
    """Whether a process with this pid is running. POSIX: os.kill(pid, 0). Windows:
    OpenProcess and a wait of zero; never os.kill(pid, 0), which there is Ctrl+C sent
    to every process in the console, the caller's included."""
    if WINDOWS:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel32.OpenProcess(_SYNCHRONIZE_QUERY, False, pid)
        if not handle:
            return ctypes.get_last_error() == _ACCESS_DENIED  # there, but not ours to open
        try:
            return kernel32.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


_umask_lock = threading.Lock()


def new_file_mode() -> int:
    """0666 less this process's umask: the mode open() gives a new file."""
    with _umask_lock:
        mask = os.umask(0o022)
        os.umask(mask)
    return 0o666 & ~mask


# ---- the project lock ------------------------------------------------------------------------

# Windows: one byte at 2,147,483,646, past any content. Windows' locks are mandatory, and a lock
# past the end of a file is allowed (LockFileEx), so the holder's line at the start of the file
# stays readable for "ml build is running ... pid 4123". msvcrt.locking locks from the C
# runtime's 32-bit position, which this offset fits.
_WINDOWS_LOCKED_BYTE = 2_147_483_646


def lock_exclusive(fd: int) -> bool:
    """Takes an exclusive lock on an open file without waiting. True when this
    process now holds it; False when someone else does. POSIX: flock. Windows:
    msvcrt.locking of one byte far past the holder's line."""
    if WINDOWS:
        import msvcrt

        position = os.lseek(fd, 0, os.SEEK_CUR)
        try:
            os.lseek(fd, _WINDOWS_LOCKED_BYTE, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EDEADLOCK):  # held by someone else
                return False
            raise  # a volume without byte-range locks: never "busy" for ever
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
    """Lets go of lock_exclusive's lock; callers do it before they close the file."""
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


@contextmanager
def lock(path: Path, timeout: float = 10.0) -> Iterator[None]:
    """Holds an exclusive lock on the file `path` (made if missing) for a short
    critical section, such as rewriting data/explores.json (Part 12, 12.2.3),
    waiting up to `timeout` seconds for another process or thread to let go."""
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


# ---- this computer's time zone ---------------------------------------------------------------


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
    container has). Windows: TZ when it is an IANA name, else the registry's zone
    through tzlocal (which maps Windows' zone names to IANA ones with CLDR's
    table), else UTC."""
    env = os.environ if env is None else env
    zone = (env.get("TZ") or "").lstrip(":")
    if _is_zone(zone):
        return zone
    if WINDOWS:
        try:
            import tzlocal  # a dependency on Windows only: tzlocal>=5.2; sys_platform == "win32"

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


# ---- the console and child processes ---------------------------------------------------------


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
    can be stopped together (terminate_tree). Windows: a new process group, which
    Ctrl+Break reaches and a Ctrl+C in ml's console doesn't."""
    if WINDOWS:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def terminate_tree(proc: subprocess.Popen, grace: float = 10) -> None:
    """Stops a child started with popen_kwargs() and everything it started.
    POSIX: SIGTERM to its group, SIGKILL after `grace` seconds. Windows:
    CTRL_BREAK_EVENT to its group, then taskkill /T /F after `grace` seconds, or
    at once when there is no console to send Ctrl+Break through."""
    if proc.poll() is not None:
        return
    if WINDOWS:
        try:
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        except OSError:
            pass  # no console in common (a service, pythonw): straight to taskkill
        else:
            try:
                proc.wait(timeout=max(grace, 0))
                return
            except subprocess.TimeoutExpired:
                pass
        _taskkill(proc.pid)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()  # TerminateProcess: the child itself, if taskkill couldn't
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


def _taskkill(pid: int) -> None:
    """taskkill /T /F: the process and every process it started, by force."""
    system = os.environ.get("SystemRoot") or "C:\\Windows"
    try:
        subprocess.run([ntpath.join(system, "System32", "taskkill.exe"), "/T", "/F", "/PID", str(pid)],
                       capture_output=True, check=False, timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        pass


# ---- finding dbt, and file addresses ---------------------------------------------------------


def executable(name: str) -> Path:
    """The console script `name` installed next to this Python (dbt, or dbt.exe
    on Windows), never another one on PATH. The path may not exist; callers say so.

    Windows: Scripts\\dbt.exe beside python.exe in a virtual environment (uv's
    tools are), else the installation's Scripts folder. Not shutil.which: on
    Windows it looks in the current folder first, which is the project's."""
    folder = Path(sys.executable).parent
    if WINDOWS:
        scripts = Path(sysconfig.get_path("scripts"))
        for candidate in (folder / f"{name}.exe", scripts / f"{name}.exe"):
            if candidate.is_file():
                return candidate
        return folder / f"{name}.exe"
    found = shutil.which(name, path=str(folder))
    return Path(found) if found else folder / name


def file_url(path: Path) -> str:
    """file:///home/ada/x on POSIX, file:///C:/Users/ada/x on Windows."""
    return Path(path).resolve().as_uri()
