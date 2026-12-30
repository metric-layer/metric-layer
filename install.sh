#!/bin/sh
# Installs ml, the metric-layer command, with uv. Safe to run again to upgrade.
# Optional variables: ML_VERSION (a tag, branch or commit), ML_FROM (git or pypi), ML_EXTRAS
# (snowflake, lake), ML_PYTHON (the Python uv uses), ML_SOURCE (a local folder, for CI and testing a
# branch), ML_NO_MODIFY_PATH (leave the shell's PATH alone when installing uv).
set -eu
ML_VERSION="${ML_VERSION:-v0.6.1}"
# GitHub, until metric-layer is ours on PyPI: before that, anyone could publish under the name there.
ML_FROM="${ML_FROM:-git}"
ML_PYTHON="${ML_PYTHON:-3.12}"
REPO="https://github.com/metric-layer/metric-layer"

say() { printf '  %s\n' "$*"; }
fail() { printf '\n  %s\n\n' "$*" >&2; exit 1; }

case "$(uname -s)" in
  Darwin|Linux) ;;
  MINGW*|MSYS*|CYGWIN*)
    fail "This is a Windows shell. Install ml with PowerShell instead:
    powershell -ExecutionPolicy ByPass -c \"irm https://metric-layer.github.io/install.ps1 | iex\"" ;;
  *) fail "ml runs on macOS, Linux and Windows. This is $(uname -s)." ;;
esac
case "$ML_FROM" in
  pypi|git) ;;
  *) fail "ML_FROM is pypi or git, not $ML_FROM." ;;
esac

if command -v uv >/dev/null 2>&1; then
  UV="$(command -v uv)"
else
  say "Installing uv, the Python package manager ml uses (astral.sh/uv)..."
  if [ -n "${ML_NO_MODIFY_PATH:-}" ]; then export UV_NO_MODIFY_PATH=1; fi
  curl -LsSf https://astral.sh/uv/install.sh | sh
  # Where uv's installer puts uv, in its own order (as install.ps1 looks).
  UV=""
  for dir in "${UV_INSTALL_DIR:-}" "${XDG_BIN_HOME:-}" "${XDG_DATA_HOME:+$XDG_DATA_HOME/../bin}" "$HOME/.local/bin"; do
    if [ -n "$dir" ] && [ -x "$dir/uv" ]; then UV="$dir/uv"; break; fi
  done
  [ -n "$UV" ] || fail "uv didn't install. See https://docs.astral.sh/uv/ and run this again."
fi

NAME="metric-layer"
if [ -n "${ML_EXTRAS:-}" ]; then
  NAME="metric-layer[$ML_EXTRAS]"
fi
if [ -n "${ML_SOURCE:-}" ]; then
  SPEC="$NAME @ file://$(cd "$ML_SOURCE" && pwd)"
elif [ "$ML_FROM" = git ]; then
  SPEC="$NAME @ git+$REPO@$ML_VERSION"
else
  # Between a tag and its PyPI release (and for branches and commits), PyPI doesn't have it: ask
  # first, and install from GitHub then. Any other answer goes to uv, which says what's wrong.
  RELEASE="${ML_VERSION#v}"
  SPEC="$NAME==$RELEASE"
  STATUS="$(curl -s -o /dev/null -w '%{http_code}' --max-time 30 "https://pypi.org/pypi/metric-layer/$RELEASE/json" || true)"
  if [ "$STATUS" = 404 ]; then
    say "$ML_VERSION isn't on PyPI yet; installing from GitHub instead."
    SPEC="$NAME @ git+$REPO@$ML_VERSION"
  fi
fi

say "Installing ml ($ML_VERSION) with Python $ML_PYTHON..."
"$UV" tool install --force --python "$ML_PYTHON" "$SPEC"

BIN="$("$UV" tool dir --bin)"
case ":$PATH:" in
  *":$BIN:"*) ML="ml" ;;
  *) ML="$BIN/ml"; say "Add $BIN to your PATH (run: $UV tool update-shell), then open a new terminal." ;;
esac

"$ML" --version
cat <<EOF

  Next:
    $ML demo --open         see it with sample data, in your browser
    $ML init my-company     or start your own project

EOF
