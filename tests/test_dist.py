"""The wheel and sdist PyPI gets (contract Part 11, D20.4). Marker dist, deselected by default:

    uv run pytest -m dist tests/test_dist.py

release.yml's dist-test job sets ML_DIST to the folder its build job made, so these tests check the
very files that go to PyPI; without ML_DIST they are built here with `uv build`.
"""

from __future__ import annotations

import email.parser
import getpass
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from metric_layer import __version__

pytestmark = pytest.mark.dist

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = sys.platform == "win32"


def run(*args: str, cwd: Path | None = None, env: dict | None = None, timeout: float = 900) -> subprocess.CompletedProcess:
    return subprocess.run(list(args), cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


@pytest.fixture(scope="module")
def dist(tmp_path_factory) -> Path:
    given = os.environ.get("ML_DIST")
    if given:
        return Path(given)
    uv = shutil.which("uv") or pytest.skip("uv isn't installed")
    out = tmp_path_factory.mktemp("dist")
    done = run(uv, "build", "--out-dir", str(out), str(ROOT))
    assert done.returncode == 0, done.stdout + done.stderr
    return out


@pytest.fixture(scope="module")
def wheel(dist) -> Path:
    found = sorted(dist.glob("*.whl"))
    assert [path.name for path in found] == [f"metric_layer-{__version__}-py3-none-any.whl"]
    return found[0]


@pytest.fixture(scope="module")
def sdist(dist) -> Path:
    found = sorted(dist.glob("*.tar.gz"))
    assert [path.name for path in found] == [f"metric_layer-{__version__}.tar.gz"]
    return found[0]


def names_in(wheel: Path) -> list[str]:
    with zipfile.ZipFile(wheel) as archive:
        return archive.namelist()


def metadata(wheel: Path):
    with zipfile.ZipFile(wheel) as archive:
        text = archive.read(f"metric_layer-{__version__}.dist-info/METADATA").decode("utf-8")
    return email.parser.Parser().parsestr(text)


def test_the_wheel_is_pure_python_and_named_for_the_version(wheel, sdist):
    with zipfile.ZipFile(wheel) as archive:
        info = archive.read(f"metric_layer-{__version__}.dist-info/WHEEL").decode("utf-8")
    assert "Root-Is-Purelib: true" in info and "Tag: py3-none-any" in info


def test_the_wheel_holds_exactly_the_packages_files(wheel):
    """Every file git tracks under src/metric_layer, the template and the page's vendored ECharts
    included, and nothing else: a stray file in a working tree would ship to PyPI."""
    if not (ROOT / ".git").exists() or shutil.which("git") is None:
        pytest.skip("needs the git checkout the wheel was built from")
    tracked = run("git", "-C", str(ROOT), "ls-files", "src/metric_layer").stdout.split()
    expected = {name.removeprefix("src/") for name in tracked}
    shipped = {name for name in names_in(wheel) if ".dist-info/" not in name}
    assert shipped == expected
    for needed in ("metric_layer/template/ml.yml", "metric_layer/template/dashboards/overview.yml",
                   "metric_layer/template_new/README.md", "metric_layer/template_new/dashboards/.gitkeep",
                   "metric_layer/web/ml.js", "metric_layer/web/vendor/echarts.esm.min.js", "metric_layer/web/vendor/NOTICE"):
        assert needed in shipped, needed


def test_the_wheel_carries_nothing_it_shouldnt(wheel):
    banned = ("tests/", "__pycache__/", "/data/", ".DS_Store", ".pyc", ".duckdb")
    assert [name for name in names_in(wheel) if any(part in name for part in banned)] == []


def test_the_wheel_carries_the_licenses(wheel):
    licenses = sorted(name.split(".dist-info/licenses/", 1)[1] for name in names_in(wheel) if ".dist-info/licenses/" in name)
    assert licenses == ["LICENSE", "src/metric_layer/web/vendor/LICENSE", "src/metric_layer/web/vendor/LICENSE-d3",
                        "src/metric_layer/web/vendor/LICENSE-zrender", "src/metric_layer/web/vendor/NOTICE"]


def test_the_metadata_pypi_shows(wheel):
    meta = metadata(wheel)
    assert meta["Name"] == "metric-layer" and meta["Version"] == __version__
    assert tuple(int(part) for part in meta["Metadata-Version"].split(".")) >= (2, 4)  # License-Expression needs 2.4
    assert meta["License-Expression"] == "Apache-2.0 AND BSD-3-Clause"  # ECharts bundles zrender and parts of d3
    assert sorted(meta["Requires-Python"].split(",")) == ["<3.15", ">=3.11"]
    assert {"snowflake", "lake"} <= set(meta.get_all("Provides-Extra"))
    assert meta["Description-Content-Type"] == "text/markdown" and meta.get_payload().strip()  # the README
    urls = dict(line.split(", ", 1) for line in meta.get_all("Project-URL"))
    assert set(urls) == {"Homepage", "Source", "Documentation", "Changelog", "Issues"}
    assert all(url.startswith("https://") for url in urls.values())
    classifiers = meta.get_all("Classifier")
    for system in ("MacOS", "POSIX :: Linux", "Microsoft :: Windows"):
        assert f"Operating System :: {system}" in classifiers
    for minor in (11, 12, 13, 14):
        assert f"Programming Language :: Python :: 3.{minor}" in classifiers


def test_no_dependency_points_at_a_url(wheel):
    """PyPI refuses a package whose dependencies name a URL (a git source, say)."""
    requires = metadata(wheel).get_all("Requires-Dist")
    assert requires and not [line for line in requires if " @ " in line or "://" in line]


def test_both_command_names_run_the_cli(wheel):
    with zipfile.ZipFile(wheel) as archive:
        entry_points = archive.read(f"metric_layer-{__version__}.dist-info/entry_points.txt").decode("utf-8")
    scripts = [line.strip() for line in entry_points.split("[console_scripts]", 1)[1].splitlines() if "=" in line]
    assert sorted(scripts) == ["metric-layer = metric_layer.cli:main", "ml = metric_layer.cli:main"]


def test_the_sdist_carries_the_source_and_builds_the_same_wheel(sdist, wheel, tmp_path):
    with tarfile.open(sdist) as archive:
        names = archive.getnames()
    top = f"metric_layer-{__version__}/"
    tops = {name[len(top):].split("/", 1)[0] for name in names if name.startswith(top) and name != top.rstrip("/")}
    assert {"pyproject.toml", "PKG-INFO", "README.md", "LICENSE", "src", "tests", "docs"} <= tops
    assert not tops & {".github", "install.sh", "install.ps1", "uv.lock", ".venv", "dist"}
    assert not [name for name in names if "__pycache__" in name or name.endswith((".pyc", ".duckdb", ".DS_Store"))]
    uv = shutil.which("uv") or pytest.skip("uv isn't installed")
    done = run(uv, "build", "--wheel", "--out-dir", str(tmp_path), str(sdist))
    assert done.returncode == 0, done.stdout + done.stderr
    [rebuilt] = tmp_path.glob("*.whl")
    assert sorted(names_in(rebuilt)) == sorted(names_in(wheel))


def test_the_wheel_installs_and_builds_a_project_offline(wheel, tmp_path):
    """Installed into a fresh environment, ml makes and builds a project with no network: the
    template, the sample data and the page all ship in the wheel."""
    uv = shutil.which("uv") or pytest.skip("uv isn't installed")
    venv = tmp_path / "venv"
    assert run(uv, "venv", "--python", sys.executable, str(venv)).returncode == 0
    python = venv / ("Scripts/python.exe" if WINDOWS else "bin/python")
    done = run(uv, "pip", "install", "--python", str(python), str(wheel))
    assert done.returncode == 0, done.stdout + done.stderr
    scripts = python.parent
    ml, long_name = (scripts / f"{name}{'.exe' if WINDOWS else ''}" for name in ("ml", "metric-layer"))
    keep = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "LANG")
    env = {name: os.environ[name] for name in keep if name in os.environ}
    env |= {"ML_TODAY": "2026-12-18", "UV_OFFLINE": "1", "DO_NOT_TRACK": "1",
            "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9", "NO_PROXY": ""}
    prefix, with_env = no_network(env)
    assert run(*prefix, str(ml), "--version", env=with_env).stdout.strip() == f"ml {__version__}"
    assert run(*prefix, str(long_name), "--version", env=with_env).stdout.strip() == f"ml {__version__}"
    done = run(*prefix, str(ml), "demo", cwd=tmp_path, env=with_env)
    assert done.returncode == 0, done.stdout + done.stderr
    done = run(*prefix, str(ml), "build", cwd=tmp_path / "demo", env=with_env)
    assert done.returncode == 0 and "Ready." in done.stdout, done.stdout + done.stderr
    done = run(*prefix, str(ml), "query", "revenue", "--last", "30", cwd=tmp_path / "demo", env=with_env)
    assert done.returncode == 0 and "revenue" in done.stdout, done.stdout + done.stderr


def no_network(env: dict) -> tuple[list[str], dict | None]:
    """How to run a command with `env` and no network: a command-line prefix and the environment to
    pass. On Linux with passwordless sudo (release.yml's runner): a network namespace with no network
    at all, as this user. Elsewhere: `env` itself, whose proxies go nowhere, so HTTP clients fail."""
    if sys.platform.startswith("linux") and shutil.which("unshare") and shutil.which("sudo") \
            and run("sudo", "-n", "true").returncode == 0:
        return ["sudo", "-n", "unshare", "--net", "--", "sudo", "-n", "-u", getpass.getuser(),
                "env", "-i", *(f"{name}={value}" for name, value in env.items())], None
    return [], env
