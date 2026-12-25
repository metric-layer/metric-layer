# metric-layer.github.io

ml's short install address: `https://metric-layer.github.io/install.sh` for macOS and Linux,
`https://metric-layer.github.io/install.ps1` for Windows, and a one-page `index.html` with both lines.

## How the installers get here

`.github/workflows/sync.yml` runs every hour, and by hand. Its `sync.sh` asks GitHub for the newest
release of metric-layer/metric-layer (`gh api repos/metric-layer/metric-layer/releases/latest`: never
a draft or a pre-release, and never a tag without a release). It downloads `install.sh` and
`install.ps1` from that release's tag; when they changed, the workflow commits them and deploys the
site (`index.html` and the two installers), using only this repository's own token. The installers
get ml from its GitHub repository at that release's tag. Once ml is on PyPI, the package's release
workflow makes the GitHub release only after the PyPI publish.

The run fails, says why, and changes nothing when:

- an installer doesn't install its own release by default (its `ML_VERSION` line);
- the newest release is older than the version served here: GitHub marks a newly published release
  latest by default, even a fix for an older line. Mark the newest version as the latest release;
- the release isn't a final version like `v0.2.0` or `v1.0`. A bad release is fixed with the next
  patch version, never a post-release.

### Running it

- After a release, the address follows by itself, some hours later. To serve it at once: **Actions** › **Sync
  the installers** › **Run workflow**, which also deploys the site again. Tick **Say what would
  change** for a dry run.
- GitHub pauses a public repository's schedules after 60 days without a commit. If a release doesn't
  show up, the workflow's page in **Actions** has a button to turn it back on.
- `sh sync.sh --dry-run` does the same on your computer, with `gh` signed in.

## Where these files come from

The package repository keeps them in its `pages/` folder, where CI tests `sync.sh`
(`tests/test_pages.py`). Change them there, then copy them here. The installers themselves aren't
kept there: the sync brings them.

## Creating this repository (once)

1. Create the public repository `metric-layer/metric-layer.github.io`, with nothing in it.
2. From a checkout of the package, push this folder as its first commit:

   ```sh
   cp -R pages "$TMPDIR/site" && cd "$TMPDIR/site"
   git init -b main && git add -A && git commit -m "The install site"
   git remote add origin https://github.com/metric-layer/metric-layer.github.io
   git push -u origin main
   ```

3. **Settings** › **Pages** › **Source**: **GitHub Actions**. A push made with the workflow's token
   starts no Pages build, so the workflow deploys the site itself, through the `github-pages`
   environment GitHub creates for it.
4. Run the workflow by hand once: it deploys `index.html` (and, after the first release, the
   installers). Then check: `curl -LsSf https://metric-layer.github.io/install.sh | head -n 8`.
