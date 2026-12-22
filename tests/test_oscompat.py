"""oscompat on every OS (contract Part 11, D19.3 and D19.7).

The first tests run what each OS really does: a swap under a DuckDB reader in
another process, the project lock across processes, the zone, dbt's place, and
stopping a process tree. The rest run oscompat's Windows branches on any OS,
with fakes where Windows' own calls would be; tests/test_windows.py and
portability.yml run them for real on Windows.
"""

from __future__ import annotations

import ctypes
import errno
import json
import ntpath
import os
import signal
import stat
import subprocess
import sys
import textwrap
import time
import types
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import pytest

from metric_layer import oscompat
from metric_layer.files import ProjectError
from metric_layer.lock import project_lock

READER = textwrap.dedent("""
    import sys, duckdb
    path = sys.argv[1]
    con = duckdb.connect(path, read_only=True)
    print(con.execute("select v from t").fetchone()[0], flush=True)
    sys.stdin.readline()  # the file was replaced meanwhile
    print(con.execute("select v from t").fetchone()[0], flush=True)
    con.close()
    con = duckdb.connect(path, read_only=True)
    print(con.execute("select v from t").fetchone()[0], flush=True)
    con.close()
""")


def warehouse(path: Path, value: int) -> Path:
    con = duckdb.connect(str(path))
    con.execute(f"create table t as select {value} as v from range(100000)")
    con.close()
    return path


def reader(path: Path) -> subprocess.Popen:
    process = subprocess.Popen([sys.executable, "-c", READER, str(path)], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
    assert process.stdout.readline().strip() == "1", process.stderr.read()
    return process


def finish(process: subprocess.Popen) -> list[str]:
    out, err = process.communicate("go\n", timeout=60)
    assert process.returncode == 0, err
    return out.split()


def test_replace_swaps_a_warehouse_another_process_reads(tmp_path):
    """V29: the reader keeps its old data until it reopens, then sees the new file."""
    live = warehouse(tmp_path / "warehouse.duckdb", 1)
    new = warehouse(tmp_path / "new.duckdb", 2)
    process = reader(live)
    try:
        oscompat.replace(new, live)
    finally:
        lines = finish(process)
    assert lines == ["1", "2"]
    assert not new.exists()


def test_the_builds_swap_works_under_a_reader(tmp_path):
    """The swap ml build makes (a hard link keeps the old file, then replace) while
    ml dev holds the warehouse open."""
    from metric_layer.warehouse import swap

    (tmp_path / "data").mkdir()
    live = warehouse(tmp_path / "data" / "warehouse.duckdb", 1)
    new = warehouse(tmp_path / "data" / ".building.duckdb", 2)
    process = reader(live)
    try:
        swap([(new, live)])
    finally:
        lines = finish(process)
    assert lines == ["1", "2"]
    assert sorted(p.name for p in live.parent.iterdir()) == ["warehouse.duckdb"]


HOLDER = textwrap.dedent("""
    import sys, types
    from pathlib import Path
    from metric_layer.lock import project_lock
    with project_lock(types.SimpleNamespace(data=Path(sys.argv[1])), "ml build"):
        print("held", flush=True)
        sys.stdin.readline()
    print("released", flush=True)
""")


def test_the_project_lock_is_exclusive_across_processes_and_says_who(tmp_path):
    """Windows' locks are mandatory: the locked byte is far past the holder's line,
    so another process still reads who holds it."""
    process = subprocess.Popen([sys.executable, "-c", HOLDER, str(tmp_path)], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        assert process.stdout.readline().strip() == "held", process.stderr.read()
        holder = json.loads((tmp_path / ".lock").read_text(encoding="utf-8"))
        # pid is the interpreter's: on Windows a virtual environment's python.exe starts it as a child
        assert holder["command"] == "ml build" and isinstance(holder["pid"], int)
        with pytest.raises(ProjectError, match=rf"ml build is running in this project \(since .*, pid {holder['pid']}\)"):
            with project_lock(types.SimpleNamespace(data=tmp_path), "ml ingest"):
                pass
        process.stdin.write("go\n")
        process.stdin.flush()
        assert process.stdout.readline().strip() == "released"
    finally:
        process.communicate(timeout=30)
    with project_lock(types.SimpleNamespace(data=tmp_path), "ml ingest"):
        assert json.loads((tmp_path / ".lock").read_text(encoding="utf-8"))["command"] == "ml ingest"
    assert (tmp_path / ".lock").read_text(encoding="utf-8") == ""


def test_the_short_lock_waits_for_another_process(tmp_path):
    path = tmp_path / "explores.json.lock"
    code = textwrap.dedent("""
        import sys, time
        from metric_layer import oscompat
        with oscompat.lock(sys.argv[1]):
            print("held", flush=True)
            time.sleep(0.5)
    """)
    process = subprocess.Popen([sys.executable, "-c", code, str(path)], stdout=subprocess.PIPE, text=True, encoding="utf-8")
    assert process.stdout.readline().strip() == "held"
    with pytest.raises(ProjectError, match="explores.json.lock stayed locked by another ml for 0.1 s"):
        with oscompat.lock(path, timeout=0.1):
            pass
    with oscompat.lock(path, timeout=10):
        pass
    process.wait(timeout=30)


def test_local_zone_is_an_iana_name(monkeypatch):
    zone = oscompat.local_zone()
    assert ZoneInfo(zone).key == zone
    assert oscompat.local_zone({"TZ": "Europe/London"}) == "Europe/London"
    assert oscompat.local_zone({"TZ": ":Asia/Tokyo"}) == "Asia/Tokyo"
    assert ZoneInfo(oscompat.local_zone({"TZ": "EST5EDT,M3.2.0,M11.1.0"}))  # a POSIX rule isn't a name


@pytest.mark.parametrize("registry, expected", [("Asia/Kolkata", "Asia/Kolkata"), ("Not/AZone", "UTC"), (None, "UTC")])
def test_windows_reads_the_registrys_zone_through_tzlocal(monkeypatch, registry, expected):
    def get_localzone_name():
        if registry is None:
            raise LookupError("Can not find Windows timezone configuration")
        return registry

    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setitem(sys.modules, "tzlocal", types.SimpleNamespace(get_localzone_name=get_localzone_name))
    assert oscompat.local_zone({}) == expected
    assert oscompat.local_zone({"TZ": "PST8PDT,M3.2.0,M11.1.0"}) == expected
    assert oscompat.local_zone({"TZ": "Europe/Paris"}) == "Europe/Paris"


def test_children_get_utf8_and_no_iana_zone_on_windows(monkeypatch):
    env = {"TZ": "Europe/London", "PATH": "x"}
    monkeypatch.setattr(oscompat, "WINDOWS", False)
    assert oscompat.child_env(env) == env | {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    assert "TZ" not in oscompat.child_env(env)
    assert oscompat.child_env({"TZ": "PST8PDT,M3.2.0,M11.1.0"})["TZ"] == "PST8PDT,M3.2.0,M11.1.0"  # Windows' own format
    assert env["TZ"] == "Europe/London"  # the caller's mapping is left alone


def test_dbt_is_found_next_to_python():
    dbt = oscompat.executable("dbt")
    assert dbt.is_file()
    assert dbt.name == ("dbt.exe" if os.name == "nt" else "dbt")
    assert dbt.parent in (Path(sys.executable).parent, Path(__import__("sysconfig").get_path("scripts")))


def test_on_windows_dbt_is_never_taken_from_the_project_folder(tmp_path, monkeypatch):
    """shutil.which looks in the current folder first on Windows; executable() doesn't."""
    scripts = tmp_path / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    (project / "dbt.exe").write_bytes(b"planted")
    monkeypatch.chdir(project)
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setattr(sys, "executable", str(scripts / "python.exe"))
    monkeypatch.setattr(oscompat.sysconfig, "get_path", lambda name: str(tmp_path / "base" / "Scripts"))
    assert oscompat.executable("dbt") == scripts / "dbt.exe"  # not there yet: where it would be
    (tmp_path / "base" / "Scripts").mkdir(parents=True)
    (tmp_path / "base" / "Scripts" / "dbt.exe").write_bytes(b"base")
    assert oscompat.executable("dbt") == tmp_path / "base" / "Scripts" / "dbt.exe"  # an installation's Scripts
    (scripts / "dbt.exe").write_bytes(b"venv")
    assert oscompat.executable("dbt") == scripts / "dbt.exe"


TREE = textwrap.dedent("""
    import subprocess, sys, time
    from pathlib import Path
    beat = Path(sys.argv[1])
    if sys.argv[2:]:
        subprocess.Popen([sys.executable, __file__, sys.argv[2]])
    while True:
        beat.write_text(repr(time.monotonic()), encoding="utf-8")
        time.sleep(0.05)
""")


def test_terminate_tree_stops_a_child_and_its_grandchild(tmp_path):
    script = tmp_path / "tree.py"
    script.write_text(TREE, encoding="utf-8")
    beats = [tmp_path / "child.beat", tmp_path / "grandchild.beat"]
    process = subprocess.Popen([sys.executable, str(script), *map(str, beats)], **oscompat.popen_kwargs())
    try:
        deadline = time.monotonic() + 60
        while not all(beat.exists() for beat in beats):
            assert time.monotonic() < deadline and process.poll() is None, "the tree didn't start"
            time.sleep(0.05)
    finally:
        oscompat.terminate_tree(process, grace=5)
    assert process.poll() is not None
    time.sleep(0.3)
    before = [beat.read_text(encoding="utf-8") for beat in beats]
    time.sleep(0.5)
    assert [beat.read_text(encoding="utf-8") for beat in beats] == before


class FakeProcess:
    """What terminate_tree uses of a Popen: poll, send_signal, wait, kill and pid."""

    def __init__(self, signal_error: bool = False, stops_on_break: bool = True):
        self.pid, self.calls, self.signal_error, self.stops_on_break, self.code = 4123, [], signal_error, stops_on_break, None

    def poll(self):
        return self.code

    def send_signal(self, sig):
        self.calls.append(("signal", sig))
        if self.signal_error:
            raise OSError(6, "The handle is invalid")
        if self.stops_on_break:
            self.code = 0xC000013A

    def wait(self, timeout=None):
        self.calls.append(("wait", timeout))
        if self.code is None:
            raise subprocess.TimeoutExpired("ml", timeout)
        return self.code

    def kill(self):
        self.calls.append(("kill",))
        self.code = 1


@pytest.fixture
def on_windows(monkeypatch):
    """oscompat's Windows branches on this OS: taskkill is recorded, and it kills."""
    killed = []
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setattr(signal, "CTRL_BREAK_EVENT", 1, raising=False)
    monkeypatch.setattr(oscompat, "_taskkill", killed.append)
    return killed


def test_windows_stops_a_tree_with_ctrl_break_first(on_windows):
    process = FakeProcess()
    oscompat.terminate_tree(process, grace=7)
    assert process.calls == [("signal", 1), ("wait", 7)] and on_windows == []


def test_windows_uses_taskkill_after_the_grace(on_windows):
    process = FakeProcess(stops_on_break=False)
    original_wait = process.wait
    process.wait = lambda timeout=None: original_wait(timeout) if on_windows == [] else 1
    oscompat.terminate_tree(process, grace=2)
    assert process.calls == [("signal", 1), ("wait", 2)] and on_windows == [4123]


def test_windows_uses_taskkill_at_once_without_a_console(on_windows):
    process = FakeProcess(signal_error=True)
    process.wait = lambda timeout=None: 1
    oscompat.terminate_tree(process, grace=10)
    assert process.calls == [("signal", 1)] and on_windows == [4123]


def test_windows_kills_the_child_when_taskkill_cant(on_windows):
    process = FakeProcess(stops_on_break=False)
    oscompat.terminate_tree(process, grace=0)
    assert process.calls == [("signal", 1), ("wait", 0), ("wait", 10), ("kill",), ("wait", None)]
    assert on_windows == [4123]


def test_windows_puts_children_in_their_own_process_group(monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    assert oscompat.popen_kwargs() == {"creationflags": 0x200}


# ---- replace() on Windows, with Windows' rename faked ----------------------------------------


class Renames:
    """A fake _rename_posix_semantics: answers each call with the next code, and
    really renames on 0."""

    def __init__(self, *codes: int):
        self.codes, self.calls = list(codes), 0

    def __call__(self, src: str, dst: str) -> int:
        self.calls += 1
        code = self.codes.pop(0) if self.codes else self.codes_left_over()
        if code == 0:
            os.replace(src, dst)
        return code

    def codes_left_over(self) -> int:
        raise AssertionError("renamed more often than expected")


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    src, dst = tmp_path / "data" / ".new", tmp_path / "data" / "warehouse.duckdb"
    src.write_text("new", encoding="utf-8")
    dst.write_text("old", encoding="utf-8")
    return str(src), str(dst)


def test_windows_replace_renames_with_posix_semantics(files):
    sleeps = []
    oscompat._replace_on_windows(*files, Renames(0), sleeps.append)
    assert Path(files[1]).read_text(encoding="utf-8") == "new" and sleeps == []


def test_windows_replace_waits_out_a_sharing_violation(files):
    sleeps, rename = [], Renames(32, 5, 0)
    oscompat._replace_on_windows(*files, rename, sleeps.append)
    assert Path(files[1]).read_text(encoding="utf-8") == "new"
    assert rename.calls == 3 and sleeps == [0.1, 0.2]


@pytest.mark.parametrize("code", [1, 50, 87])
def test_windows_replace_falls_back_where_the_volume_cant(files, code):
    """FAT, exFAT and some network drives: the plain replace, as before."""
    sleeps = []
    oscompat._replace_on_windows(*files, Renames(code), sleeps.append)
    assert Path(files[1]).read_text(encoding="utf-8") == "new" and sleeps == []


def test_windows_replace_names_the_file_after_about_3_seconds(files):
    sleeps, rename = [], Renames(*[32] * 6)
    with pytest.raises(ProjectError) as raised:
        oscompat._replace_on_windows(*files, rename, sleeps.append)
    assert rename.calls == 6 and sleeps == list(oscompat._RETRY_DELAYS) and sum(sleeps) == pytest.approx(3.0)
    assert str(raised.value) == (
        "Windows wouldn't replace data/warehouse.duckdb: another program has it open (often antivirus or a sync tool "
        "like OneDrive). Close it, or keep the project outside OneDrive, and run the command again.")
    assert isinstance(raised.value, OSError)  # so a swap that fails this way still puts every file back
    assert raised.value.filename == "data/warehouse.duckdb" and raised.value.errno == 13
    assert Path(files[1]).read_text(encoding="utf-8") == "old"


def test_the_file_is_named_from_the_working_folder_even_through_a_link(tmp_path, monkeypatch):
    (tmp_path / "real" / "data").mkdir(parents=True)
    try:
        os.symlink(tmp_path / "real", tmp_path / "link", target_is_directory=True)
    except OSError:
        pytest.skip("this account can't make links")
    monkeypatch.chdir(tmp_path / "link")
    assert oscompat._shown(str(tmp_path / "real" / "data" / "warehouse.duckdb")) == "data/warehouse.duckdb"
    assert oscompat._shown(str(tmp_path / "link" / "data" / "warehouse.duckdb")) == "data/warehouse.duckdb"
    assert oscompat._shown(str(tmp_path / "elsewhere.db")) == (tmp_path / "elsewhere.db").as_posix()


def test_windows_replace_retries_the_fallback_too(files, monkeypatch):
    sleeps, replaced, real_replace = [], [], os.replace

    def busy_then_done(src, dst):
        if len(replaced) < 2:
            replaced.append(dst)
            error = PermissionError(13, "The process cannot access the file")
            error.winerror = 32  # what Windows' os.replace gives
            raise error
        real_replace(src, dst)

    monkeypatch.setattr(oscompat.os, "replace", busy_then_done)
    oscompat._replace_on_windows(*files, Renames(87), sleeps.append)
    assert sleeps == [0.1, 0.2] and Path(files[1]).read_text(encoding="utf-8") == "new"


def test_windows_replace_raises_what_os_replace_raises_otherwise(files):
    """A missing file or another disk is said as os.replace says it, at once."""
    os.remove(files[0])
    sleeps = []
    with pytest.raises(FileNotFoundError):
        oscompat._replace_on_windows(*files, Renames(2), sleeps.append)
    assert sleeps == []


def test_windows_replace_says_at_once_when_a_folder_is_in_the_way(files):
    os.remove(files[1])
    os.mkdir(files[1])
    (Path(files[1]) / "x").write_text("x", encoding="utf-8")
    sleeps = []
    with pytest.raises(OSError) as raised:
        oscompat._replace_on_windows(*files, Renames(), sleeps.append)
    assert not isinstance(raised.value, oscompat.FileInUseError) and sleeps == []


def test_a_failed_swap_on_windows_puts_everything_back(tmp_path, monkeypatch):
    """warehouse.swap undoes on OSError: FileInUseError is one."""
    from metric_layer.warehouse import swap

    pairs = []
    for name in ("warehouse.duckdb", "build.json"):
        (tmp_path / f".new.{name}").write_text("new", encoding="utf-8")
        (tmp_path / name).write_text("old", encoding="utf-8")
        pairs.append((tmp_path / f".new.{name}", tmp_path / name))
    real = oscompat.replace

    def refuse_build_json(src, dst):
        if Path(dst).name == "build.json":
            raise oscompat.FileInUseError("build.json")
        real(src, dst)

    monkeypatch.setattr(oscompat, "replace", refuse_build_json)
    with pytest.raises(ProjectError) as raised:
        swap(pairs)
    assert "another program has it open" in str(raised.value) and "build.json" in str(raised.value)
    assert "Everything was put back" in str(raised.value)
    assert [(tmp_path / name).read_text(encoding="utf-8") for name in ("warehouse.duckdb", "build.json")] == ["old", "old"]
    assert all(source.read_text(encoding="utf-8") == "new" for source, _ in pairs)


def test_the_rename_record_has_windows_layout():
    """FILE_RENAME_INFO on 64-bit Windows: Flags at 0, RootDirectory at 8,
    FileNameLength at 16 (bytes, no NUL), the UTF-16 name at 20, then a NUL."""
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        pytest.skip("ml runs on 64-bit Windows only")
    name = "C:\\dev\\caf\u00e9 \U0001F4CA\\data\\warehouse.duckdb"
    info = oscompat._rename_info(name)
    raw = bytes(info)
    units = name.encode("utf-16-le")
    assert int.from_bytes(raw[0:4], "little") == 0x43  # REPLACE_IF_EXISTS | POSIX_SEMANTICS | IGNORE_READONLY
    assert raw[8:16] == bytes(8)
    assert int.from_bytes(raw[16:20], "little") == len(units) == 2 * (len(name) + 1)  # the emoji is two units
    assert raw[20:20 + len(units)] == units and raw[20 + len(units):22 + len(units)] == b"\0\0"
    assert ctypes.sizeof(info) >= 22 + len(units)


def test_long_windows_paths_get_the_extended_prefix():
    short = "C:\\dev\\demo\\data\\warehouse.duckdb"
    assert oscompat._long_path(short) == short
    assert oscompat._long_path("C:/dev/demo/data/../data/warehouse.duckdb") == short
    deep = "C:\\" + "\\".join(["folder" * 5] * 9) + "\\warehouse.duckdb"
    assert len(deep) > 260 and oscompat._long_path(deep) == "\\\\?\\" + deep
    unc = "\\\\server\\share\\" + "\\".join(["folder" * 5] * 9)
    assert oscompat._long_path(unc) == "\\\\?\\UNC\\server\\share\\" + "\\".join(["folder" * 5] * 9)
    assert oscompat._long_path("\\\\?\\" + deep) == "\\\\?\\" + deep
    assert ntpath.isabs(oscompat._long_path(deep))


def test_a_path_windows_finds_too_long_gets_the_docs_sentence(monkeypatch):
    long = "C:\\" + "\\".join(["folder" * 5] * 9)
    too_long = OSError(0, "The filename or extension is too long")
    too_long.winerror, too_long.filename = 206, long
    monkeypatch.setattr(oscompat, "WINDOWS", False)
    assert oscompat.path_too_long(too_long) is None  # only Windows says it
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    sentence = oscompat.path_too_long(too_long)
    assert sentence.startswith(f"Windows refused a path longer than 260 characters: {long.replace(chr(92), '/')}. ")
    assert sentence.split(": ")[0] in (Path(__file__).parents[1] / "docs" / "windows.md").read_text(encoding="utf-8")
    not_found = OSError(0, "The system cannot find the path specified")
    not_found.winerror, not_found.filename = 3, long
    monkeypatch.setattr(oscompat, "long_paths_enabled", lambda: False)
    assert oscompat.path_too_long(not_found) == sentence
    monkeypatch.setattr(oscompat, "long_paths_enabled", lambda: True)
    assert oscompat.path_too_long(not_found) is None  # a path that really isn't there
    not_found.filename = "C:\\dev\\demo\\missing.yml"
    assert oscompat.path_too_long(not_found) is None
    assert oscompat.path_too_long(ValueError("x")) is None


def test_ml_says_the_long_path_sentence_instead_of_a_traceback(monkeypatch, capsys):
    """D19.4. cli.main prints path_too_long's sentence: request R1 to cli.py's owner. Until it lands,
    this test skips."""
    import inspect

    from metric_layer import cli

    if "path_too_long" not in inspect.getsource(cli.main):
        pytest.skip("cli.main prints path_too_long's sentence once request R1 lands")
    error = OSError(0, "The filename or extension is too long")
    error.winerror, error.filename = 206, "C:\\" + "\\".join(["folder" * 5] * 9)

    def too_long(args):
        raise error

    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setattr("metric_layer.scaffold.run", too_long)
    assert cli.main(["setup", "demo"]) == 1
    assert "Windows refused a path longer than 260 characters: C:/folder" in capsys.readouterr().err


@pytest.mark.parametrize("windows", [False, True])
def test_no_follow_refuses_links_and_reads_files(tmp_path, monkeypatch, windows):
    """Windows has no O_NOFOLLOW: lstat refuses the link there (and here, with its branch on)."""
    if not windows and not hasattr(os, "O_NOFOLLOW"):
        pytest.skip("POSIX's branch refuses links with O_NOFOLLOW, which this OS hasn't")
    monkeypatch.setattr(oscompat, "WINDOWS", windows)
    secret, plain = tmp_path / "secret.txt", tmp_path / "growth.yml"
    secret.write_text("not yours", encoding="utf-8")
    plain.write_text("title: Growth", encoding="utf-8")
    try:
        os.symlink(secret, tmp_path / "notes.yml")
    except OSError:
        pytest.skip("this account can't make links")
    with pytest.raises(OSError) as raised:
        oscompat.open_no_follow(tmp_path / "notes.yml")
    assert raised.value.errno == errno.ELOOP
    handle = oscompat.open_no_follow(plain)
    with os.fdopen(handle, "rb") as file:
        assert file.read() == b"title: Growth"
    if windows:  # a folder: IsADirectoryError, which read_dashboard_file says as "This is a folder"
        with pytest.raises(IsADirectoryError):
            oscompat.open_no_follow(tmp_path)
    else:  # POSIX opens a folder; read_dashboard_file's fstat says it is one
        handle = oscompat.open_no_follow(tmp_path)
        assert stat.S_ISDIR(os.fstat(handle).st_mode)
        os.close(handle)


def test_a_file_swapped_for_a_link_after_lstat_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    one, two = tmp_path / "one.yml", tmp_path / "two.yml"
    one.write_text("one", encoding="utf-8")
    two.write_text("two", encoding="utf-8")
    real_open = os.open
    monkeypatch.setattr(oscompat.os, "open", lambda path, flags: real_open(two, flags))  # another file by then
    with pytest.raises(OSError) as raised:
        oscompat.open_no_follow(one)
    assert raised.value.errno == errno.ELOOP


def test_running_says_whether_a_process_is_there():
    """Never os.kill(pid, 0) on Windows: that is Ctrl+C to the whole console."""
    assert oscompat.running(os.getpid())
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    assert not oscompat.running(process.pid)


def test_windows_file_addresses_use_slashes(tmp_path):
    url = oscompat.file_url(tmp_path / "a b")
    assert url.startswith("file:///") and url.endswith("/a%20b") and "\\" not in url
