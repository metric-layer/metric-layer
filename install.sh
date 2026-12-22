#!/bin/sh
# Installs ml, the metric-layer command, with uv. Safe to run again to upgrade.
set -eu
ML_VERSION="${ML_VERSION:-v0.2.0}"
ML_PYTHON="${ML_PYTHON:-3.12}"
REPO="https://github.com/metric-layer/metric-layer"

say() { printf '  %s\n' "$*"; }
fail() { printf '\n  %s\n\n' "$*" >&2; exit 1; }

case "$(uname -s)" in
  Darwin|Linux) ;;
  *) fail "ml runs on macOS and Linux. On Windows, use WSL." ;;
esac

if command -v uv >/dev/null 2>&1; then
  UV="$(command -v uv)"
else
  say "Installing uv, the Python package manager ml uses (astral.sh/uv)..."
  if [ -n "${ML_NO_MODIFY_PATH:-}" ]; then export UV_NO_MODIFY_PATH=1; fi
  curl -LsSf https://astral.sh/uv/install.sh | sh
  UV="$HOME/.local/bin/uv"
  [ -x "$UV" ] || fail "uv didn't install. See https://docs.astral.sh/uv/ and run this again."
fi

if [ -n "${ML_SOURCE:-}" ]; then
  URL="file://$(cd "$ML_SOURCE" && pwd)"
else
  URL="git+$REPO@$ML_VERSION"
fi
if [ -n "${ML_EXTRAS:-}" ]; then
  SPEC="metric-layer[$ML_EXTRAS] @ $URL"
else
  SPEC="metric-layer @ $URL"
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
    ml setup my-project
    cd my-project
    ml build
    ml dev        # http://localhost:4000

EOF
