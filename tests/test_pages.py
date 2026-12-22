"""pages/sync.sh, the install site's sync (contracts.md 2.10.3; Part 11, D20.5), run under sh with
stand-ins for gh and curl: GitHub's answer and the tag's files come from a folder here, and the
site is a temporary folder."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SYNC = ROOT / "pages" / "sync.sh"
REPO = "metric-layer/metric-layer"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("sh") is None or not SYNC.is_file(),
    reason="pages/sync.sh runs under POSIX sh, in the package's checkout",
)

FAKES = {
    "gh": """#!/bin/sh
[ "$*" = "api repos/metric-layer/metric-layer/releases/latest --jq .tag_name" ] || { echo "unexpected gh $*" >&2; exit 99; }
case "$FAKE_RELEASE" in
  "") echo 'gh: Not Found (HTTP 404)' >&2; exit 1 ;;
  down) echo 'error connecting to api.github.com' >&2; exit 1 ;;
  *) echo "$FAKE_RELEASE" ;;
esac
""",
    "curl": """#!/bin/sh
out=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    --retry|--max-time) shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
case "$url" in
  https://raw.githubusercontent.com/metric-layer/metric-layer/*) path="${url#https://raw.githubusercontent.com/metric-layer/metric-layer/}" ;;
  *) echo "unexpected curl $url" >&2; exit 99 ;;
esac
[ -f "$FAKE_RAW/$path" ] || { echo "curl: (22) The requested URL returned error: 404" >&2; exit 22; }
cp "$FAKE_RAW/$path" "$out"
""",
}


def _tag_files(raw: Path, tag: str, default: str | None = None, files=("install.sh", "install.ps1"),
               ps1: str | None = None) -> None:
    """The tag's installers: this checkout's, installing `default` (the tag itself unless said;
    `ps1` for install.ps1 alone)."""
    default = default or tag
    folder = raw / tag
    folder.mkdir(parents=True, exist_ok=True)
    for name in files:
        text = (ROOT / name).read_text(encoding="utf-8")
        if name == "install.sh":
            text, found = re.subn(r'^ML_VERSION="\$\{ML_VERSION:-[^}]*\}"$', f'ML_VERSION="${{ML_VERSION:-{default}}}"',
                                  text, flags=re.M)
        else:
            text, found = re.subn(r"else \{ 'v[^']*' \}", f"else {{ '{ps1 or default}' }}", text)
        assert found == 1, f"{name} has no ML_VERSION default to set"
        (folder / name).write_text(text, encoding="utf-8", newline="")


@pytest.fixture
def site(tmp_path):
    fakes = tmp_path / "bin"
    fakes.mkdir()
    for name, text in FAKES.items():
        (fakes / name).write_text(text, encoding="utf-8")
        (fakes / name).chmod(0o755)
    folder = tmp_path / "site"
    folder.mkdir()
    (folder / "index.html").write_text("<!doctype html>\n", encoding="utf-8")
    raw = tmp_path / "raw"
    raw.mkdir()

    def sync(release: str, *args: str) -> tuple[subprocess.CompletedProcess, dict[str, str]]:
        output = tmp_path / "github_output"
        output.write_text("", encoding="utf-8")
        env = {key: value for key, value in os.environ.items() if not key.startswith(("GH_", "GITHUB_"))}
        env.update(PATH=f"{fakes}{os.pathsep}/usr/bin{os.pathsep}/bin", FAKE_RELEASE=release, FAKE_RAW=str(raw),
                   GITHUB_OUTPUT=str(output))
        done = subprocess.run(["sh", str(SYNC), *args], cwd=folder, env=env, capture_output=True, text=True,
                              encoding="utf-8", timeout=60)
        said = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
        return done, said

    sync.folder = folder
    sync.raw = raw
    return sync


def _served(folder: Path) -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in sorted(folder.iterdir())}


def test_no_release_yet_serves_nothing(site):
    done, said = site("")
    assert done.returncode == 0, done.stderr
    assert done.stdout == f"{REPO} has no release yet, so there is nothing to serve.\n"
    assert list(_served(site.folder)) == ["index.html"]


def test_a_dry_run_says_what_would_change_and_changes_nothing(site):
    _tag_files(site.raw, "v0.2.0")
    done, said = site("v0.2.0", "--dry-run")
    assert done.returncode == 0, done.stderr
    assert done.stdout == "install.sh: would become v0.2.0's\ninstall.ps1: would become v0.2.0's\n"
    assert list(_served(site.folder)) == ["index.html"]
    assert said == {"tag": "v0.2.0", "changed": "install.sh install.ps1"}


def test_it_serves_the_newest_releases_installers_and_then_nothing_changes(site):
    _tag_files(site.raw, "v0.2.0")
    done, said = site("v0.2.0")
    assert done.returncode == 0, done.stderr
    assert done.stdout == "install.sh: now v0.2.0's\ninstall.ps1: now v0.2.0's\n"
    assert said == {"tag": "v0.2.0", "changed": "install.sh install.ps1"}
    served = _served(site.folder)
    assert served["install.sh"] == (site.raw / "v0.2.0" / "install.sh").read_text(encoding="utf-8")
    assert served["install.ps1"] == (site.raw / "v0.2.0" / "install.ps1").read_text(encoding="utf-8")

    done, said = site("v0.2.0")
    assert done.stdout == "install.sh: already v0.2.0's\ninstall.ps1: already v0.2.0's\n"
    assert said == {"tag": "v0.2.0", "changed": ""}

    # The next release replaces both; a newer tag without a release (v0.3.0 here) is never asked for.
    _tag_files(site.raw, "v0.2.1")
    _tag_files(site.raw, "v0.3.0")
    done, said = site("v0.2.1")
    assert done.returncode == 0, done.stderr
    assert said == {"tag": "v0.2.1", "changed": "install.sh install.ps1"}
    assert 'ML_VERSION="${ML_VERSION:-v0.2.1}"' in _served(site.folder)["install.sh"]


def test_an_installer_that_doesnt_install_its_own_release_isnt_served(site):
    _tag_files(site.raw, "v0.2.0")
    site("v0.2.0")
    before = _served(site.folder)
    _tag_files(site.raw, "v0.2.1", default="v0.2.0")  # the release forgot to set the installers' version
    done, said = site("v0.2.1")
    assert done.returncode == 1
    assert done.stderr == (
        "v0.2.1's install.sh doesn't install v0.2.1 by default (its ML_VERSION line), so nothing was changed.\n"
    )
    assert _served(site.folder) == before and said == {}
    _tag_files(site.raw, "v0.2.2", ps1="v0.2.1")  # install.sh set, install.ps1 forgotten
    done, said = site("v0.2.2")
    assert done.returncode == 1
    assert done.stderr == (
        "v0.2.2's install.ps1 doesn't install v0.2.2 by default (its ML_VERSION line), so nothing was changed.\n"
    )
    assert _served(site.folder) == before and said == {}


def test_it_never_steps_back_to_an_older_release(site):
    # GitHub marks a newly published release latest by default, even an older line's fix.
    _tag_files(site.raw, "v0.10.0")
    _tag_files(site.raw, "v0.9.3")
    assert site("v0.10.0")[0].returncode == 0
    before = _served(site.folder)
    done, said = site("v0.9.3")  # older, part by part (0.9 < 0.10), though later
    assert done.returncode == 1
    assert done.stderr == ("The newest release is v0.9.3, older than v0.10.0, which this site serves, so nothing was "
                           "changed. Mark the newest version as the latest release on GitHub.\n")
    assert _served(site.folder) == before and said == {}
    _tag_files(site.raw, "v1.0")  # a two-part version is a version too
    done, said = site("v1.0")
    assert done.returncode == 0, done.stderr
    assert said == {"tag": "v1.0", "changed": "install.sh install.ps1"}


@pytest.mark.parametrize("tag", ["latest", "v1", "v0.2.0-beta", "v0.2.0rc1", "v0.2.0.post1", "v0..2", "v0.2.", "0.2.0"])
def test_a_release_that_isnt_a_version_tag_isnt_served(site, tag):
    done, said = site(tag)
    assert done.returncode == 1
    assert done.stderr == f'The newest release is "{tag}", which isn\'t a version tag like v0.2.0.\n'
    assert list(_served(site.folder)) == ["index.html"]


def test_a_tag_without_both_installers_changes_nothing(site):
    _tag_files(site.raw, "v0.2.0", files=("install.sh",))
    done, said = site("v0.2.0")
    assert done.returncode == 1
    assert done.stderr.endswith(
        f"Couldn't download install.ps1 from v0.2.0: https://raw.githubusercontent.com/{REPO}/v0.2.0/install.ps1\n"
    )
    assert list(_served(site.folder)) == ["index.html"]


def test_when_github_doesnt_answer_it_says_so(site):
    done, said = site("down")
    assert done.returncode == 1
    assert done.stderr == f"error connecting to api.github.com\nCouldn't ask GitHub for {REPO}'s newest release.\n"


def test_the_site_page_shows_both_install_lines():
    page = (ROOT / "pages" / "index.html").read_text(encoding="utf-8")
    assert "curl -LsSf https://metric-layer.github.io/install.sh | sh" in page
    assert 'powershell -ExecutionPolicy ByPass -c "irm https://metric-layer.github.io/install.ps1 | iex"' in page
    assert "PyPI" not in page  # ml isn't there yet
