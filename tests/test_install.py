"""install.sh's choices (D20.5), run under sh with stand-ins for uv, curl, uname and ml.

Nothing is installed or fetched: the stand-in uv writes down what it was asked to install, and the
stand-in curl answers PyPI's question with the status a test gives it. CI's smoke job runs the real
install (ML_SOURCE into a fresh HOME).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from packaging.version import Version

from metric_layer import __version__

ROOT = Path(__file__).resolve().parent.parent
GIT = "metric-layer @ git+https://github.com/metric-layer/metric-layer@v0.3.0"
# The installers are in the repository, not in the source release.
INSTALLERS = pytest.mark.skipif(not (ROOT / "install.sh").is_file(), reason="the installers aren't in the sdist")
RUNS = pytest.mark.skipif(sys.platform == "win32" or shutil.which("sh") is None,
                          reason="install.sh is for POSIX sh; install.ps1 is Windows'")
pytestmark = INSTALLERS

FAKES = {
    "uv": """#!/bin/sh
case "$1 $2" in
  "tool dir") echo "$FAKE_BIN" ;;
  *) printf '%s\\n' "$*" "ran $0" >> "$FAKE_LOG" ;;
esac
""",
    "curl": """#!/bin/sh
case "$*" in
  *pypi.org/pypi/metric-layer/*)
    printf 'pypi %s\\n' "$*" >> "$FAKE_LOG"
    if [ "$FAKE_PYPI" = down ]; then printf '000'; exit 7; fi
    printf '%s' "$FAKE_PYPI" ;;
  *astral.sh/uv/install.sh*)
    # uv's installer, standing in: it puts uv where the real one does, in the same order.
    printf 'uv-installer\\n' >> "$FAKE_LOG"
    [ "${FAKE_UV_INSTALLS:-yes}" = yes ] || exit 0
    dir="${UV_INSTALL_DIR:-}"
    [ -n "$dir" ] || dir="${XDG_BIN_HOME:-}"
    if [ -z "$dir" ] && [ -n "${XDG_DATA_HOME:-}" ]; then dir="$XDG_DATA_HOME/../bin"; fi
    [ -n "$dir" ] || dir="$HOME/.local/bin"
    printf 'mkdir -p "%s" && cp "%s" "%s/uv" && chmod 755 "%s/uv"\\n' "$dir" "$FAKE_UV" "$dir" "$dir" ;;
  *) echo "unexpected curl $*" >&2; exit 99 ;;
esac
""",
    "uname": """#!/bin/sh
echo "${FAKE_UNAME:-Linux}"
""",
    "ml": """#!/bin/sh
echo "ml 0.3.0"
""",
}


def _install(tmp_path: Path, pypi: str = "200", with_uv: bool = True,
             **env: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    fakes, dist = tmp_path / "bin", tmp_path / "dist"
    fakes.mkdir(exist_ok=True)
    dist.mkdir(exist_ok=True)
    for name, text in FAKES.items():
        script = (fakes if with_uv or name != "uv" else dist) / name  # without uv, only its installer has it
        script.write_text(text, encoding="utf-8")
        script.chmod(0o755)
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    clean = {key: value for key, value in os.environ.items() if not key.startswith(("ML_", "UV_", "XDG_"))}
    clean.update(PATH=f"{fakes}{os.pathsep}/usr/bin{os.pathsep}/bin", HOME=str(home), FAKE_BIN=str(fakes),
                 FAKE_LOG=str(log), FAKE_PYPI=pypi, FAKE_UV=str(dist / "uv"), **env)
    done = subprocess.run(["sh", str(ROOT / "install.sh")], env=clean, capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    return done, log.read_text(encoding="utf-8").splitlines()


def _installed(calls: list[str]) -> str:
    [line] = [call for call in calls if call.startswith("tool install")]
    return line.split(" ", 5)[5]  # after: tool install --force --python 3.12


@RUNS
def test_it_installs_the_release_from_github_by_default_and_never_asks_pypi(tmp_path):
    # Until metric-layer is ours on PyPI, whatever PyPI has under that name is someone else's.
    done, calls = _install(tmp_path, pypi="200")
    assert done.returncode == 0, done.stderr
    assert _installed(calls) == GIT
    assert not any(call.startswith("pypi ") for call in calls)
    assert "ml 0.3.0" in done.stdout


@RUNS
def test_ml_from_pypi_installs_the_release_from_pypi(tmp_path):
    done, calls = _install(tmp_path, ML_FROM="pypi")
    assert done.returncode == 0, done.stderr
    assert _installed(calls) == "metric-layer==0.3.0"
    assert any("https://pypi.org/pypi/metric-layer/0.3.0/json" in call for call in calls)
    assert "GitHub" not in done.stdout
    assert "ml 0.3.0" in done.stdout


@RUNS
def test_a_version_pypi_doesnt_have_yet_comes_from_github_with_one_line(tmp_path):
    done, calls = _install(tmp_path, pypi="404", ML_FROM="pypi")
    assert done.returncode == 0, done.stderr
    assert "  v0.3.0 isn't on PyPI yet; installing from GitHub instead.\n" in done.stdout
    assert _installed(calls) == GIT


@RUNS
def test_any_other_pypi_answer_leaves_it_to_uv(tmp_path):
    # PyPI down or the network gone: uv tries PyPI itself and says what's wrong, in its own words.
    for answer in ("down", "503"):
        done, calls = _install(tmp_path, pypi=answer, ML_FROM="pypi")
        assert done.returncode == 0, done.stderr
        assert _installed(calls) == "metric-layer==0.3.0"
        assert "GitHub" not in done.stdout


@RUNS
def test_ml_from_git_installs_from_github_without_asking_pypi(tmp_path):
    done, calls = _install(tmp_path, ML_FROM="git", ML_VERSION="main")
    assert done.returncode == 0, done.stderr
    assert _installed(calls) == "metric-layer @ git+https://github.com/metric-layer/metric-layer@main"
    assert not any(call.startswith("pypi ") for call in calls)


@RUNS
def test_extras_and_a_branch_or_commit(tmp_path):
    done, calls = _install(tmp_path, ML_FROM="pypi", ML_EXTRAS="snowflake")
    assert _installed(calls) == "metric-layer[snowflake]==0.3.0"
    # A branch or a commit is never on PyPI: PyPI says 404, and it comes from GitHub.
    done, calls = _install(tmp_path, pypi="404", ML_FROM="pypi", ML_EXTRAS="snowflake", ML_VERSION="0ee1fbc")
    assert done.returncode == 0, done.stderr
    assert _installed(calls) == "metric-layer[snowflake] @ git+https://github.com/metric-layer/metric-layer@0ee1fbc"


@RUNS
def test_ml_source_installs_that_folder(tmp_path):
    done, calls = _install(tmp_path, ML_SOURCE=str(ROOT))
    assert done.returncode == 0, done.stderr
    assert _installed(calls) == f"metric-layer @ file://{ROOT}"
    assert not any(call.startswith("pypi ") for call in calls)


@RUNS
def test_ml_from_takes_pypi_or_git(tmp_path):
    done, calls = _install(tmp_path, ML_FROM="npm")
    assert done.returncode == 1
    assert done.stderr == "\n  ML_FROM is pypi or git, not npm.\n\n"
    assert calls == []


@RUNS
@pytest.mark.parametrize("where", ["UV_INSTALL_DIR", "XDG_BIN_HOME", "XDG_DATA_HOME", "HOME"])
def test_without_uv_it_runs_uvs_installer_and_finds_uv_where_that_put_it(tmp_path, where):
    places = {"UV_INSTALL_DIR": tmp_path / "uv-here", "XDG_BIN_HOME": tmp_path / "bin-home",
              "XDG_DATA_HOME": tmp_path / "data" / "share", "HOME": tmp_path / "home"}
    expected = {"XDG_DATA_HOME": tmp_path / "data" / "bin" / "uv", "HOME": tmp_path / "home" / ".local" / "bin" / "uv"} \
        .get(where, places[where] / "uv")
    env = {where: str(places[where])} if where != "HOME" else {}
    done, calls = _install(tmp_path, with_uv=False, **env)
    assert done.returncode == 0, done.stderr
    assert "Installing uv, the Python package manager ml uses (astral.sh/uv)..." in done.stdout
    assert calls[0] == "uv-installer" and _installed(calls) == GIT
    [ran] = [call[len("ran "):] for call in calls if call.startswith("ran ")]
    assert Path(ran).resolve() == expected.resolve()


@RUNS
def test_when_uvs_installer_puts_nothing_anywhere_it_says_so(tmp_path):
    done, calls = _install(tmp_path, with_uv=False, FAKE_UV_INSTALLS="no")
    assert done.returncode == 1
    assert done.stderr == "\n  uv didn't install. See https://docs.astral.sh/uv/ and run this again.\n\n"
    assert calls == ["uv-installer"]


@RUNS
@pytest.mark.parametrize("shell", ["MINGW64_NT-10.0-26100", "MSYS_NT-10.0-26100", "CYGWIN_NT-10.0-26100"])
def test_a_windows_shell_gets_the_powershell_line(tmp_path, shell):
    done, calls = _install(tmp_path, FAKE_UNAME=shell)
    assert done.returncode == 1
    assert done.stderr == (
        "\n  This is a Windows shell. Install ml with PowerShell instead:\n"
        '    powershell -ExecutionPolicy ByPass -c "irm https://metric-layer.github.io/install.ps1 | iex"\n\n'
    )
    assert calls == []


def test_the_installers_install_this_release_by_default():
    # The release this checkout becomes: 0.3.0 for 0.3.0.dev0 and 0.3.0rc1. The install site serves a
    # release's installers only if they install it (pages/sync.sh), so the version and these move together.
    release = f"v{Version(__version__).base_version}"
    sh = (ROOT / "install.sh").read_text(encoding="utf-8")
    ps1 = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert f'\nML_VERSION="${{ML_VERSION:-{release}}}"\n' in sh
    assert f"else {{ '{release}' }}" in ps1


def test_the_installers_are_plain_ascii():
    # Invoke-RestMethod decodes a download without a charset by its own default, which isn't the same in
    # Windows PowerShell and PowerShell 7, and the site may send none. ASCII reads the same in all of them.
    for name in ("install.sh", "install.ps1"):
        data = (ROOT / name).read_bytes()
        assert data.isascii() and not data.startswith(b"\xef\xbb\xbf"), name
