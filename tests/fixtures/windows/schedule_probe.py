"""ml schedule --once from Windows Task Scheduler: does the job run, and does a window show?

PP-sched's question for PP-win (docs/schedules.md, docs/windows.md). On a Windows runner, from the
repository, after `uv sync --locked`:

    uv run python tests/fixtures/windows/schedule_probe.py WORK

It makes a demo project in WORK with one job due every 15 minutes, then for each way of registering
the task: backdates data/schedule.json so the job is due, registers the task with schtasks, starts it
with schtasks /Run, and, while it runs, records every top-level window that becomes visible in this
session (a console window popping up is what people call a flash). Two more ways check whether a
standard (non-admin) user can register a task that runs whether they are signed in or not.

It prints one line per way and writes WORK/schedule-probe.json. It exits 1 only when the documented
way doesn't run the job: windows are reported, not judged.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import csv
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

if sys.platform != "win32":
    sys.exit("schedule_probe.py runs on Windows only.")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.ProcessIdToSessionId.argtypes = [wt.DWORD, ctypes.POINTER(wt.DWORD)]
kernel32.GetConsoleWindow.restype = wt.HWND

SCHTASKS = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "schtasks.exe")
NOT_YET_RUN, RUNNING = 0x41303, 0x41301  # SCHED_S_TASK_HAS_NOT_RUN, SCHED_S_TASK_RUNNING
TASK_SECONDS = 240


def image_of(pid: int) -> str:
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return "?"
    try:
        size = wt.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return Path(buffer.value).name
        return "?"
    finally:
        kernel32.CloseHandle(handle)


def session_of(pid: int) -> int:
    session = wt.DWORD(0xFFFFFFFF)
    kernel32.ProcessIdToSessionId(pid, ctypes.byref(session))
    return session.value


def visible_windows() -> dict[int, dict]:
    found: dict[int, dict] = {}

    def each(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            kind = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, kind, 256)
            title = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, title, 256)
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            rect = wt.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            found[int(hwnd or 0)] = {"class": kind.value, "title": title.value[:80], "pid": pid.value,
                                    "size": [rect.right - rect.left, rect.bottom - rect.top]}
        return True

    user32.EnumWindows(WNDENUMPROC(each), 0)
    return found


class Watcher:
    """Every top-level window that becomes visible while a task runs, polled every 50 ms."""

    def __init__(self) -> None:
        self.before = visible_windows()
        self.seen: dict[int, dict] = {}
        self.began = time.monotonic()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            now = round((time.monotonic() - self.began) * 1000)
            for hwnd, info in visible_windows().items():
                if hwnd in self.before:
                    continue
                entry = self.seen.get(hwnd)
                if entry is None:
                    entry = self.seen[hwnd] = {**info, "image": image_of(info["pid"]),
                                               "session": session_of(info["pid"]), "first_ms": now}
                entry["last_ms"] = now
            time.sleep(0.05)

    def stop(self) -> list[dict]:
        self._stop.set()
        self._thread.join(timeout=5)
        return sorted(self.seen.values(), key=lambda window: window["first_ms"])


def run(argv: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", **kwargs)


def task_state(name: str) -> dict:
    out = run([SCHTASKS, "/Query", "/TN", name, "/V", "/FO", "CSV"]).stdout
    rows = list(csv.DictReader(io.StringIO(out)))
    return rows[0] if rows else {}


def wait_for(name: str) -> tuple[int | None, float]:
    """The task's last result once it has run, and how long that took; None after TASK_SECONDS."""
    began = time.monotonic()
    while time.monotonic() - began < TASK_SECONDS:
        state = task_state(name)
        try:
            result = int(state.get("Last Result", ""), 0)
        except ValueError:
            result = None
        if result is not None and result not in (NOT_YET_RUN, RUNNING) and state.get("Status") != "Running":
            return result, time.monotonic() - began
        time.sleep(0.5)
    return None, time.monotonic() - began


def backdate(project: Path) -> None:
    """One fire of */15 is always inside the last 20 minutes, so --once runs the job."""
    tick = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat(timespec="seconds")
    (project / "data").mkdir(exist_ok=True)
    (project / "data" / "schedule.json").write_text(json.dumps({"version": 1, "last_tick": tick, "paused": False,
                                                                "jobs": {}}), encoding="utf-8")


def runs_of(project: Path) -> dict[str, dict]:
    folder = project / "data" / "logs" / "runs"
    found = {}
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            found[path.stem] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return found


PWSH = shutil.which("pwsh") or "powershell.exe"
S4U = r'''$ErrorActionPreference = 'Stop'
$action = New-ScheduledTaskAction -Execute $env:MLPROBE_EXE -Argument $env:MLPROBE_ARGS
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(15) -RepetitionInterval (New-TimeSpan -Minutes 15)
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType S4U
Register-ScheduledTask -TaskName $env:MLPROBE_TASK -Action $action -Trigger $trigger -Principal $principal -Force | Out-Null
'''


def powershell(script: str, env: dict | None = None) -> subprocess.CompletedProcess:
    """pwsh, or Windows PowerShell without pwsh's module path (it can't load its own modules with it)."""
    env = dict(os.environ if env is None else env)
    if not PWSH.lower().endswith("pwsh.exe"):
        env.pop("PSModulePath", None)
    return run([PWSH, "-NoProfile", "-NonInteractive", "-Command", script], env=env)


def try_way(name: str, command: str, project: Path, extra: list[str]) -> dict:
    backdate(project)
    before = runs_of(project)
    task = f"ml probe {name}"
    if extra == ["S4U"]:  # Register-ScheduledTask: run whether the user is signed in or not, no password stored
        exe, _, arguments = command.partition(" ")
        made = powershell(S4U, {**os.environ, "MLPROBE_EXE": exe, "MLPROBE_ARGS": arguments, "MLPROBE_TASK": task})
    else:
        made = run([SCHTASKS, "/Create", "/SC", "MINUTE", "/MO", "15", "/TN", task, "/TR", command, "/F", *extra])
    result: dict = {"way": name, "command": command, "options": " ".join(extra), "created": made.returncode == 0,
                    "create_output": (made.stdout + made.stderr).strip()[:400]}
    if made.returncode != 0:
        return result
    watcher = Watcher()
    started = run([SCHTASKS, "/Run", "/TN", task])
    last, seconds = wait_for(task) if started.returncode == 0 else (None, 0.0)
    time.sleep(1)  # a window that closes with the process: give the poll a last look
    windows = watcher.stop()
    new = {key: value for key, value in runs_of(project).items() if key not in before}
    result.update({"run_output": (started.stdout + started.stderr).strip()[:400], "last_result": last,
                   "seconds": round(seconds, 1), "logon": task_state(task).get("Logon Mode", "?"),
                   "job_runs": [{"id": key, "status": value.get("status"), "summary": value.get("summary")}
                                for key, value in new.items()],
                   "windows": windows})
    run([SCHTASKS, "/Delete", "/TN", task, "/F"])
    return result


STANDARD = r'''param([string]$Kind, [string]$Secret)
$ErrorActionPreference = 'Stop'
try {
  $action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument "/c echo ran as %USERNAME% > ""$PSScriptRoot\$Kind.txt"""
  $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(15)
  if ($Kind -eq 'interactive') {
    Register-ScheduledTask -TaskName "ml probe std $Kind" -Action $action -Trigger $trigger -User "$env:COMPUTERNAME\$env:USERNAME" -Force | Out-Null
  } elseif ($Kind -eq 's4u') {
    $principal = New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\$env:USERNAME" -LogonType S4U
    Register-ScheduledTask -TaskName "ml probe std $Kind" -Action $action -Trigger $trigger -Principal $principal -Force | Out-Null
  } else {
    Register-ScheduledTask -TaskName "ml probe std $Kind" -Action $action -Trigger $trigger -User "$env:COMPUTERNAME\$env:USERNAME" -Password $Secret -Force | Out-Null
  }
  'registered' | Set-Content "$PSScriptRoot\$Kind.result"
} catch {
  "failed: $($_.Exception.Message)" | Set-Content "$PSScriptRoot\$Kind.result"
  exit 1
}
'''
AS_USER = r'''$ErrorActionPreference = 'Stop'
$cred = [pscredential]::new("$env:COMPUTERNAME\mlprobe", (ConvertTo-SecureString $env:MLPROBE_PASSWORD -AsPlainText -Force))
$arguments = "-NoProfile -NonInteractive -File ""$env:MLPROBE_FOLDER\standard.ps1"" -Kind $env:MLPROBE_KIND -Secret $env:MLPROBE_PASSWORD"
$p = Start-Process -FilePath $env:MLPROBE_SHELL -ArgumentList $arguments -Credential $cred -Wait -PassThru -WorkingDirectory $env:MLPROBE_FOLDER -LoadUserProfile -WindowStyle Hidden
exit $p.ExitCode
'''


def standard_user_ways(work: Path) -> list[dict]:
    """Can a standard (non-admin) user register, for themselves, a task that runs whether they are
    signed in or not? With S4U (no password stored) and with the password stored; each task writes a file."""
    user, password = "mlprobe", "Mp9-" + secrets.token_hex(5)  # 14 characters: net user asks a question past 14
    folder = work / "standard-user"
    folder.mkdir(parents=True, exist_ok=True)
    made = run(["net", "user", user, password, "/add"])
    if made.returncode != 0:
        return [{"way": "standard user", "created": False,
                 "create_output": (made.stdout + made.stderr).replace(password, "***")[:400]}]
    run(["icacls", str(folder), "/grant", f"{user}:(OI)(CI)F"])
    (folder / "standard.ps1").write_text(STANDARD, encoding="utf-8")
    results = []
    for kind, way in (("interactive", "standard user, only while signed in (the control)"),
                      ("s4u", "standard user, S4U, no password stored"), ("password", "standard user, password stored")):
        task = f"ml probe std {kind}"
        made = powershell(AS_USER, {**os.environ, "MLPROBE_PASSWORD": password, "MLPROBE_FOLDER": str(folder),
                                    "MLPROBE_KIND": kind, "MLPROBE_SHELL": PWSH})
        said = (folder / f"{kind}.result").read_text(encoding="utf-8", errors="replace").strip() \
            if (folder / f"{kind}.result").exists() else (made.stdout + made.stderr)
        entry: dict = {"way": way, "created": made.returncode == 0 and said.startswith("registered"),
                       "create_output": said.replace(password, "***").strip()[:400]}
        if entry["created"] and kind == "interactive":  # it would wait for mlprobe to sign in: registered is the answer
            run([SCHTASKS, "/Delete", "/TN", task, "/F"])
        elif entry["created"]:
            run([SCHTASKS, "/Run", "/TN", task])
            last, seconds = wait_for(task)
            marker = folder / f"{kind}.txt"
            entry.update({"last_result": last, "seconds": round(seconds, 1),
                          "logon": task_state(task).get("Logon Mode", "?"),
                          "wrote": marker.read_text(encoding="utf-8", errors="replace").strip()
                          if marker.exists() else None})
            run([SCHTASKS, "/Delete", "/TN", task, "/F"])
        results.append(entry)
    (folder / "standard.ps1").unlink(missing_ok=True)
    run(["net", "user", user, "/delete"])
    return results


def s4u_internet(work: Path) -> dict:
    """Does a task without a stored password (S4U) reach the internet? It fetches pypi.org/simple/ with curl."""
    out = work / "s4u-internet.txt"
    out.unlink(missing_ok=True)
    task = "ml probe s4u internet"
    curl = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"
    command = f"cmd.exe /c {curl} -sS -o NUL -w %{{http_code}} https://pypi.org/simple/ > {out} 2>&1"
    exe, _, arguments = command.partition(" ")
    made = powershell(S4U, {**os.environ, "MLPROBE_EXE": exe, "MLPROBE_ARGS": arguments, "MLPROBE_TASK": task})
    entry: dict = {"way": "S4U reaches the internet (curl https://pypi.org/simple/)", "created": made.returncode == 0,
                   "create_output": (made.stdout + made.stderr).strip()[:400]}
    if made.returncode == 0:
        run([SCHTASKS, "/Run", "/TN", task])
        last, seconds = wait_for(task)
        entry.update({"last_result": last, "seconds": round(seconds, 1), "logon": task_state(task).get("Logon Mode", "?"),
                      "wrote": out.read_text(encoding="utf-8", errors="replace").strip() if out.exists() else None})
        run([SCHTASKS, "/Delete", "/TN", task, "/F"])
    return entry


def console_of_this_process() -> dict:
    hwnd = kernel32.GetConsoleWindow()
    info: dict = {"session": session_of(os.getpid()), "console_window": int(hwnd or 0)}
    if hwnd:
        kind = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, kind, 256)
        info.update({"visible": bool(user32.IsWindowVisible(hwnd)), "class": kind.value})
    return info


def inside(out: Path) -> int:
    """Run by a task: this process's console window, and whether a child started the way ml's
    scheduler starts one (oscompat.popen_kwargs: a new process group) shares it."""
    info = console_of_this_process()
    child = run([sys.executable, __file__, "--child"], creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    try:
        info["child"] = json.loads(child.stdout)
    except ValueError:
        info["child"] = {"error": (child.stdout + child.stderr)[:200]}
    time.sleep(2)  # long enough for the outer watcher to see the window, if it is in this session
    out.write_text(json.dumps(info), encoding="utf-8")
    return 0


def main() -> int:
    if sys.argv[1:2] == ["--child"]:
        print(json.dumps(console_of_this_process()))
        return 0
    if sys.argv[1:2] == ["--inside"]:
        return inside(Path(sys.argv[2]))
    work = Path(sys.argv[1]).resolve()
    work.mkdir(parents=True, exist_ok=True)
    scripts = Path(sys.executable).parent
    ml, pythonw = scripts / "ml.exe", scripts / "pythonw.exe"
    for path in (ml, work):
        if " " in str(path):
            sys.exit(f"{path} has a space; the probe's schtasks /TR lines don't quote paths.")
    project = work / "demo"
    if project.exists():
        shutil.rmtree(project)
    made = run([str(ml), "setup", "demo"], cwd=work)
    if made.returncode != 0:
        print(made.stdout, made.stderr)
        return 1
    (project / "jobs.yml").write_text('version: 1\njobs:\n  probe:\n    steps:\n      - ml build\n'
                                      '    schedule: "*/15 * * * *"\n', encoding="utf-8")
    me = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}"
    once = f"schedule --once --project {project}"
    view = work / "inside.json"
    ways = [
        ("a console program, seen from inside", f"{sys.executable} {Path(__file__).resolve()} --inside {view}", []),
        ("documented", f"{ml} {once}", []),  # docs/schedules.md and docs/windows.md, with ml's full path
        ("S4U, no password stored (admin)", f"{ml} {once}", ["S4U"]),
    ]
    report = {"probe_session": session_of(os.getpid()), "user": me,
              "windows_before": len(visible_windows()), "ways": []}
    for name, command, extra in ways:
        report["ways"].append(try_way(name, command, project, extra))
    report["ways"][0]["inside"] = json.loads(view.read_text(encoding="utf-8")) if view.exists() else None
    report["ways"].append(s4u_internet(work))
    (work / "schedule-probe.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(f"probe in session {report['probe_session']} as {me}; {report['windows_before']} visible windows before")
    for way in report["ways"]:
        if not way.get("created"):
            print(f"- {way['way']}: not registered: {way.get('create_output')}")
            continue
        runs = ", ".join(f"{r['status']}" for r in way.get("job_runs", [])) or "no job run"
        windows = "; ".join(f"{w['class']} of {w['image']} (session {w['session']}, {w['size'][0]}x{w['size'][1]}, "
                            f"{w['first_ms']}-{w['last_ms']} ms, {w['title']!r})" for w in way.get("windows", []))
        extra = f", wrote {way['wrote']!r}" if "wrote" in way else ""
        extra += f", inside: {way['inside']}" if "inside" in way else ""
        print(f"- {way['way']}: logon {way.get('logon')}, result {way.get('last_result')} in {way.get('seconds')} s, "
              f"{runs}{extra}; windows: {windows or 'none'}")
    documented = next(way for way in report["ways"] if way["way"] == "documented")
    ok = documented.get("created") and documented.get("last_result") == 0 and \
        any(r["status"] in ("succeeded", "passed") for r in documented.get("job_runs", []))
    if not ok:
        print("::error title=windows-schedule::ml schedule --once didn't run the job from Task Scheduler "
              "the documented way.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
