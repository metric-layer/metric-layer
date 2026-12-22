"""EXPERIMENT (never merged): who starts wsl.exe on the Arm runner? Watches processes for a minute
idle, then while `ml build` runs in a demo project, and prints each wsl/bash process with its parent
chain and command line, and each window that opens."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from schedule_probe import Watcher, run  # noqa: E402

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
                ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD),
                ("szExeFile", ctypes.c_wchar * 260)]


kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.CloseHandle.argtypes = [wt.HANDLE]
WATCHED = {"wsl.exe", "bash.exe", "wslhost.exe", "wslservice.exe", "sh.exe", "wslrelay.exe"}


def processes() -> dict[int, tuple[str, int]]:
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    found = {}
    ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
    while ok:
        found[entry.th32ProcessID] = (entry.szExeFile, entry.th32ParentProcessID)
        ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    kernel32.CloseHandle(snap)
    return found


def command_line(pid: int) -> str:
    out = run(["powershell.exe", "-NoProfile", "-Command",
               f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"]).stdout.strip()
    return out[:300]


def watch(seconds: float, label: str) -> None:
    before = set(processes())
    windows = Watcher()
    seen: dict[int, dict] = {}
    began = time.monotonic()
    while time.monotonic() - began < seconds:
        now = processes()
        for pid, (name, parent) in now.items():
            if pid in before or pid in seen or name.lower() not in WATCHED:
                continue
            chain, cursor = [], parent
            for _ in range(8):
                if cursor not in now:
                    chain.append(f"{cursor}(gone)")
                    break
                chain.append(f"{now[cursor][0]}({cursor})")
                cursor = now[cursor][1]
            seen[pid] = {"name": name, "at_s": round(time.monotonic() - began, 1), "parents": " <- ".join(chain),
                         "command": command_line(pid), "parent_command": command_line(parent)}
        time.sleep(0.1)
    print(f"== {label}: windows {[f'{w['class']} of {w['image']} at {w['first_ms']} ms' for w in windows.stop()]}")
    for pid, info in seen.items():
        print(f"   {info['name']} ({pid}) at {info['at_s']} s, parents {info['parents']}")
        print(f"      command: {info['command']}")
        print(f"      parent's command: {info['parent_command']}")


def main() -> int:
    work = Path(sys.argv[1]).resolve()
    work.mkdir(parents=True, exist_ok=True)
    ml = Path(sys.executable).parent / "ml.exe"
    print("System32 bash.exe:", (Path("C:/Windows/System32/bash.exe")).exists(), " wsl.exe:",
          Path("C:/Windows/System32/wsl.exe").exists())
    print(run(["where.exe", "bash", "sh", "git"]).stdout)
    watch(60, "idle for 60 s")
    if not (work / "demo").exists():
        run([str(ml), "setup", "demo"], cwd=work)
    result = {}

    def build():
        result["build"] = run([str(ml), "build"], cwd=work / "demo")

    thread = threading.Thread(target=build)
    thread.start()
    watch(70, "while ml build runs (in this console)")
    thread.join()
    print("ml build exit:", result["build"].returncode)
    return 0


if __name__ == "__main__":
    sys.exit(main())
