#!/bin/sh
# Serves the newest ml release's installers from this site (contracts.md 2.10.3; Part 11, D20.5).
#
# It asks GitHub for metric-layer/metric-layer's newest release (releases/latest: never a draft or a
# pre-release, and never a tag without a release, which exists only after its PyPI publish), and
# downloads install.sh and install.ps1 from that release's tag. Each must install that very release by
# default, or nothing is served. It never steps back: a release older than the version served here
# (an older line's fix, published later and marked latest) changes nothing, and the run fails saying
# so. Only final versions are served (v0.2.0, v1.0); the release flow fixes a bad release with the
# next patch version, never a post-release. Files that changed are replaced; sync.yml commits them.
#
#   sh sync.sh            replace what changed
#   sh sync.sh --dry-run  say what would change, and change nothing
set -eu
REPO="metric-layer/metric-layer"
FILES="install.sh install.ps1"

case "${1:-}" in
  "") DRY="" ;;
  --dry-run) DRY=1 ;;
  *) printf 'Usage: sh sync.sh [--dry-run]\n' >&2; exit 2 ;;
esac

fail() { printf '%s\n' "$*" >&2; exit 1; }

# Whether version $1 is older than version $2 (digits and dots, compared part by part).
older() {
  awk -v a="$1" -v b="$2" 'BEGIN {
    n = split(a, x, "."); m = split(b, y, "."); k = n > m ? n : m
    for (i = 1; i <= k; i++) {
      p = (i <= n) ? x[i] + 0 : 0; q = (i <= m) ? y[i] + 0 : 0
      if (p != q) exit !(p < q)
    }
    exit 1
  }'
}

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

if tag="$(gh api "repos/$REPO/releases/latest" --jq .tag_name 2>"$work/gh.err")"; then
  :
elif grep -q 'HTTP 404' "$work/gh.err"; then
  printf '%s has no release yet, so there is nothing to serve.\n' "$REPO"
  exit 0
else
  cat "$work/gh.err" >&2
  fail "Couldn't ask GitHub for $REPO's newest release."
fi

version="${tag#v}"
case "$tag" in v*) ;; *) version="" ;; esac
case "$version" in
  "" | .* | *. | *..* | *[!0-9.]*) fail "The newest release is \"$tag\", which isn't a version tag like v0.2.0." ;;
  *.*) ;;
  *) fail "The newest release is \"$tag\", which isn't a version tag like v0.2.0." ;;
esac

# What this site serves now, from its install.sh's ML_VERSION line (a literal ${ in the pattern).
# shellcheck disable=SC2016
served="$(sed -n 's/^ML_VERSION="\${ML_VERSION:-v\([0-9.]*\)}"$/\1/p' install.sh 2>/dev/null || true)"
if [ -n "$served" ] && older "$version" "$served"; then
  fail "The newest release is $tag, older than v$served, which this site serves, so nothing was changed. Mark the newest version as the latest release on GitHub."
fi

# Everything is downloaded and checked before anything here changes.
for file in $FILES; do
  url="https://raw.githubusercontent.com/$REPO/$tag/$file"
  curl -fsSL --retry 3 --max-time 60 -o "$work/$file" "$url" || fail "Couldn't download $file from $tag: $url"
done
grep -q -F -x "ML_VERSION=\"\${ML_VERSION:-$tag}\"" "$work/install.sh" \
  || fail "$tag's install.sh doesn't install $tag by default (its ML_VERSION line), so nothing was changed."
grep -q -F "else { '$tag' }" "$work/install.ps1" \
  || fail "$tag's install.ps1 doesn't install $tag by default (its ML_VERSION line), so nothing was changed."

changed=""
for file in $FILES; do
  if [ -f "$file" ] && cmp -s "$work/$file" "$file"; then
    printf "%s: already %s's\n" "$file" "$tag"
  elif [ -n "$DRY" ]; then
    printf "%s: would become %s's\n" "$file" "$tag"
    changed="$changed $file"
  else
    cp "$work/$file" "$file"
    printf "%s: now %s's\n" "$file" "$tag"
    changed="$changed $file"
  fi
done

if [ -n "${GITHUB_OUTPUT:-}" ]; then
  printf 'tag=%s\nchanged=%s\n' "$tag" "${changed# }" >> "$GITHUB_OUTPUT"
fi
