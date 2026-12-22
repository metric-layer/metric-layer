# metric-layer.github.io

ml's short install address: `https://metric-layer.github.io/install.sh` for macOS and Linux,
`https://metric-layer.github.io/install.ps1` for Windows, and a one-page `index.html` with both lines.

## How the installers get here

`.github/workflows/sync.yml` runs every hour, and by hand. Its `sync.sh` asks GitHub for the newest
release of metric-layer/metric-layer (`gh api repos/metric-layer/metric-layer/releases/latest`: never
a draft or a pre-release, and never a tag without a release). It downloads `install.sh` and
`install.ps1` from that release's tag and commits them when they changed, using only this
repository's own token. The package's release workflow creates the GitHub release only after the
version is on PyPI, so this address never serves an installer whose version PyPI doesn't have. An
installer that doesn't install its own release by default isn't served: the run fails and says so.

- After a release, the address follows within the hour. To serve it at once: **Actions** › **Sync
  the installers** › **Run workflow**. Tick **Say what would change** for a dry run.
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

3. **Settings** › **Pages**: **Deploy from a branch**, `main`, `/ (root)`.
4. After the first release, run the workflow by hand, then check:
   `curl -LsSf https://metric-layer.github.io/install.sh | head -n 8`.
