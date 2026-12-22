"""ml schedule --once from Task Scheduler, registered the way docs/windows.md says (D24.2, D19).

On a Windows runner, from the repository, after `uv sync --locked`, in an elevated session (the
runners' sessions are):

    uv run python tests/fixtures/windows/schedule_check.py WORK

It makes a demo project in WORK with one job due, runs docs/windows.md's PowerShell block with the
task pointed at that project, and checks that:

- the task runs as the user whether they are signed in or not (S4U), every 15 minutes with no end;
- a run started now exits 0 and runs the due job;
- no console window opens while it runs. A task that runs only while you're signed in opens one
  (Windows Terminal or conhost) for the whole run, every time: what docs/windows.md now avoids.

Exits 1 with a ::error line for the first check that fails.
"""

from __future__ import annotations

import csv
import ctypes
import ctypes.wintypes as wt
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

if sys.platform != "win32":
    sys.exit("schedule_check.py runs on Windows only.")

DOC = Path(__file__).resolve().parents[3] / "docs" / "windows.md"
EXAMPLE_PROJECT = r"C:\dev\my-project"
TASK = "ml schedule"
SCHTASKS = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "schtasks.exe")
NOT_YET_RUN, RUNNING = 0x41303, 0x41301  # SCHED_S_TASK_HAS_NOT_RUN, SCHED_S_TASK_RUNNING
SECONDS = 300
# What a console looks like on screen: conhost's window, and Windows Terminal's (with its pseudo console).
CONSOLE_CLASSES = ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS", "PseudoConsoleWindow")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
# GitHub's runner agent, which runs `wsl.exe --update` early in a job: on the Arm image its console shows.
RUNNER_AGENT = ("hosted-compute-agent", "provjobd")


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
                ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD),
                ("szExeFile", ctypes.c_wchar * 260)]


kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]


def fail(message: str) -> int:
    print(f"::error title=windows-schedule::{message}")
    return 1


def run(argv: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", **kwargs)


def image_of(pid: int) -> str:
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return "?"
    try:
        size, buffer = wt.DWORD(1024), ctypes.create_unicode_buffer(1024)
        return Path(buffer.value).name if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)) else "?"
    finally:
        kernel32.CloseHandle(handle)


def ancestry(pid: int) -> list[str]:
    """The process's name and its parents' (a Toolhelp snapshot), nearest first."""
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    entry, table = PROCESSENTRY32W(), {}
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
    while more:
        table[entry.th32ProcessID] = (entry.szExeFile, entry.th32ParentProcessID)
        more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    kernel32.CloseHandle(snapshot)
    names = []
    while pid in table and len(names) < 12:
        name, parent = table[pid]
        names.append(name)
        pid = parent if parent != pid else -1
    return names


def command_line(pid: int) -> str:
    shell = shutil.which("pwsh") or "powershell.exe"
    return run([shell, "-NoProfile", "-NonInteractive", "-Command",
                f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"]).stdout.strip()


def runner_agents(chain: list[str], pid: int) -> bool:
    """Whether a process is the runner agent's: one of its children, or its `wsl.exe --update` (whose
    parent may be gone by the time the window shows)."""
    if any(name.lower().startswith(RUNNER_AGENT) for name in chain):
        return True
    return chain[:1] == ["wsl.exe"] and "--update" in command_line(pid)


def visible_windows() -> dict[int, tuple[str, int]]:
    found: dict[int, tuple[str, int]] = {}

    def each(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            kind, pid = ctypes.create_unicode_buffer(256), wt.DWORD()
            user32.GetClassNameW(hwnd, kind, 256)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            found[int(hwnd or 0)] = (kind.value, pid.value)
        return True

    user32.EnumWindows(WNDENUMPROC(each), 0)
    return found


class Watcher:
    """Each top-level window that becomes visible in this session while the task runs (every 50 ms)."""

    def __init__(self) -> None:
        self.before, self.seen = visible_windows(), {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            for hwnd, (kind, pid) in visible_windows().items():
                if hwnd not in self.before and hwnd not in self.seen:
                    agent = runner_agents(ancestry(pid), pid)
                    self.seen[hwnd] = f"{kind} of {image_of(pid)}" + (" (the runner's agent)" if agent else "")
            time.sleep(0.05)

    def stop(self) -> list[str]:
        self._stop.set()
        self._thread.join(timeout=5)
        return list(self.seen.values())


def task_state() -> dict:
    rows = list(csv.DictReader(io.StringIO(run([SCHTASKS, "/Query", "/TN", TASK, "/V", "/FO", "CSV"]).stdout)))
    return rows[0] if rows else {}


def wait_for_run() -> int | None:
    """The task's exit code once this run has ended; None after SECONDS."""
    began = time.monotonic()
    while time.monotonic() - began < SECONDS:
        state = task_state()
        try:
            result = int(state.get("Last Result", ""), 0)
        except ValueError:
            result = None
        if result is not None and result not in (NOT_YET_RUN, RUNNING) and state.get("Status") != "Running":
            return result
        time.sleep(0.5)
    return None


def powershell(script: str, env: dict) -> subprocess.CompletedProcess:
    shell = shutil.which("pwsh") or "powershell.exe"
    return run([shell, "-NoProfile", "-NonInteractive", "-Command", "$ErrorActionPreference = 'Stop'\n" + script],
               env=env)


def documented_block() -> str:
    """docs/windows.md's PowerShell block that registers the task."""
    blocks = re.findall(r"```powershell\n(.*?)```", DOC.read_text(encoding="utf-8"), re.DOTALL)
    found = [block for block in blocks if "Register-ScheduledTask" in block]
    if len(found) != 1 or EXAMPLE_PROJECT not in found[0]:
        raise SystemExit(fail(f"docs/windows.md should have one PowerShell block with Register-ScheduledTask and "
                              f"{EXAMPLE_PROJECT}; it has {len(found)}."))
    return found[0]


def main() -> int:
    work = Path(sys.argv[1]).resolve()
    work.mkdir(parents=True, exist_ok=True)
    scripts = Path(sys.executable).parent
    project = work / "demo"
    if project.exists():
        shutil.rmtree(project)
    made = run([str(scripts / "ml.exe"), "setup", "demo"], cwd=work)
    if made.returncode:
        print(made.stdout, made.stderr)
        return fail("ml setup demo failed.")
    (project / "jobs.yml").write_text('version: 1\njobs:\n  probe:\n    steps:\n      - ml build\n'
                                      '    schedule: "*/15 * * * *"\n', encoding="utf-8")
    # A fire of */15 is always inside the last 20 minutes, so this --once runs the job.
    tick = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat(timespec="seconds")
    (project / "data").mkdir(exist_ok=True)
    (project / "data" / "schedule.json").write_text(json.dumps({"version": 1, "last_tick": tick}), encoding="utf-8")

    env = {**os.environ, "PATH": f"{scripts}{os.pathsep}{os.environ.get('PATH', '')}"}  # Get-Command ml finds this ml
    run([SCHTASKS, "/Delete", "/TN", TASK, "/F"])
    try:
        made = powershell(documented_block().replace(EXAMPLE_PROJECT, str(project)), env)
        print(made.stdout.strip())
        if made.returncode:
            print(made.stderr)
            return fail("docs/windows.md's PowerShell block didn't register the task.")
        shape = powershell(f"$t = Get-ScheduledTask -TaskName '{TASK}'\n"
                           "[pscustomobject]@{logon = $t.Principal.LogonType.ToString(); "
                           "interval = $t.Triggers[0].Repetition.Interval; duration = $t.Triggers[0].Repetition.Duration; "
                           "execute = $t.Actions[0].Execute; arguments = $t.Actions[0].Arguments} | ConvertTo-Json", env)
        task = json.loads(shape.stdout)
        print(f"registered: {task}")
        if task["logon"] != "S4U":
            return fail(f"The task logs on as {task['logon']}, not S4U: it would open a window, or need a password.")
        if task["interval"] != "PT15M" or task["duration"] not in (None, ""):
            return fail(f"The task repeats every {task['interval']} for {task['duration']!r}, not every 15 minutes "
                        "with no end.")
        if Path(task["execute"]).resolve() != (scripts / "ml.exe").resolve():
            return fail(f"The task runs {task['execute']}, not this ml.")

        before = set((project / "data" / "logs" / "runs").glob("*.json"))
        watcher = Watcher()
        began = time.monotonic()
        started = powershell(f"Start-ScheduledTask -TaskName '{TASK}'", env)
        result = wait_for_run() if started.returncode == 0 else None
        time.sleep(1)  # a window that closes with the process gets one more look
        windows = watcher.stop()
        print(f"the run: exit code {result} after {time.monotonic() - began:.1f} s; windows that opened: "
              f"{', '.join(windows) or 'none'}")
        if result is None:
            return fail(f"The task didn't finish within {SECONDS} s: {started.stderr.strip()}")
        if result != 0:
            return fail(f"ml schedule --once exited {result} from Task Scheduler.")
        runs = [json.loads(path.read_text(encoding="utf-8"))
                for path in set((project / "data" / "logs" / "runs").glob("*.json")) - before]
        if [entry.get("status") for entry in runs] != ["succeeded"]:
            return fail(f"The due job should have run once and succeeded; the runs: {runs}")
        consoles = [window for window in windows
                    if window.split(" of ")[0] in CONSOLE_CLASSES and not window.endswith("(the runner's agent)")]
        if consoles:
            return fail(f"A console window opened while the task ran: {', '.join(consoles)}.")
        print("docs/windows.md's task ran the due job, with no window.")
        return 0
    finally:
        run([SCHTASKS, "/Delete", "/TN", TASK, "/F"])


if __name__ == "__main__":
    sys.exit(main())
