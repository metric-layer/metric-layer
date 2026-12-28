# Releasing ml

## A release: merge a pull request

Every change reaches `main` through a pull request. One that also sets a new version is a release:

1. On a branch, set the version in `src/metric_layer/__init__.py`, `install.sh`, `install.ps1`,
   `docs/windows.md`, `docs/jobs.md` and `tests/test_install.py`, and give it a section in
   `CHANGELOG.md`, like `## 0.5.0`. Its text becomes the release's text.
2. Open the pull request. Because the version changed, it runs the full checks: the whole suite on
   Linux, Windows and the oldest Python, and the tests of what a system can change on macOS. Any other pull request runs the short ones, about ten
   minutes.
3. When every check is green, merge it. The `Publish` workflow then makes the tag and the GitHub
   release, in under a minute.
4. The install site copies the new installers by itself, which can take GitHub several hours. To have it
   at once: `gh workflow run sync.yml --repo metric-layer/metric-layer.github.io`.

`Publish` refuses a version that came without a pull request, or whose checks didn't all pass, and says
which. Run those checks again on the pull request, then run `Publish` again. Merging a pull request that
leaves the version alone publishes nothing, so changes can wait under `## Unreleased` in the changelog.

To run the full checks by hand: `gh workflow run ci.yml` and `gh workflow run portability.yml`, with
`--ref` and the branch.

Until ml is set up on PyPI, the installers get ml from GitHub: their `ML_FROM` stays `git` until the first
PyPI publish makes the name `metric-layer` ours. Before that, anyone could publish a package under that
name, and an installer that asked PyPI first would install it. After the first publish, set the default to
`pypi` in `install.sh` and `install.ps1`. The `Release` workflow is for PyPI and stays off until then.
The first version on PyPI is one that has no tag yet.

## Releases on PyPI

Not set up yet. When it is, `Publish` has to start this workflow: a tag that a workflow makes doesn't start
another one by itself.

A release puts ml on PyPI, so anyone can run `uv tool install metric-layer` (or `pipx install
metric-layer`, or `pip install metric-layer`). Pushing a tag starts it, and nothing reaches PyPI until
you click **Approve**.

```
push tag v0.2.0
  └─ check ─► build ─► dist-test ─► smoke (Linux, macOS, Windows) ─► testpypi ─► testpypi-verify
                                                                            └─► pypi (waits for your Approve) ─► github-release
```

`.github/workflows/release.yml` does every step:

| Job | What it does |
|---|---|
| `check` | The tag is `v` plus the version in `src/metric_layer/__init__.py`; the version isn't a `.dev` one; `CHANGELOG.md` has a section for it with something in it (that becomes the GitHub release's text); and the README has no relative links, which PyPI's page can't open. For a final release it also makes sure the `pypi` environment has a required reviewer and deploys only `v*` tags, so the run can't publish without you. |
| `build` | Builds the wheel and the source archive with a pinned build backend, checks that PyPI will render them (`twine check --strict`), and keeps them for the next jobs. |
| `dist-test` | `tests/test_dist.py` on those very files: what the wheel holds and leaves out, its metadata, both command names, and an install that builds a project with no network. |
| `smoke` | On Linux, macOS and Windows: installs the wheel as a person would, then `ml demo`, `ml build`, `ml query` and `ml dev`. |
| `testpypi` | Publishes to TestPyPI, the practice index. |
| `testpypi-verify` | On all three systems, installs `metric-layer` from TestPyPI (and only it: everything else comes from PyPI), checks it is this run's very wheel, and runs the same steps. |
| `pypi` | Waits for your Approve, makes sure the tag still names the commit it built, then publishes to PyPI. Each file gets an attestation that ties it to this workflow, which PyPI shows as provenance. |
| `github-release` | Makes the GitHub release, with the changelog's section and the two files. The website's install scripts follow the newest GitHub release. |

There is no PyPI token anywhere. PyPI trusts this workflow directly (trusted publishing): only the
`testpypi` and `pypi` jobs get a short-lived token, and only while they run.

## Once, before the first release (about 15 minutes)

1. **Accounts.** Make an account on [PyPI](https://pypi.org/account/register/) and one on
   [TestPyPI](https://test.pypi.org/account/register/) (they're separate), and turn on two-factor
   sign-in on both. PyPI requires it to publish.
2. **Publishers.** On each site, go to your account's **Publishing** page
   ([PyPI](https://pypi.org/manage/account/publishing/), [TestPyPI](https://test.pypi.org/manage/account/publishing/)),
   choose **GitHub**, and add a pending publisher:

   | Field | Value |
   |---|---|
   | PyPI Project Name | `metric-layer` |
   | Owner | `metric-layer` |
   | Repository name | `metric-layer` |
   | Workflow name | `release.yml` |
   | Environment name | `pypi` on PyPI, `testpypi` on TestPyPI |

   A pending publisher doesn't reserve the name: the first publish creates the project and makes
   you its owner.
3. **Environments.** In GitHub, open `metric-layer/metric-layer` › **Settings** › **Environments**:
   - **New environment** `testpypi`. Under **Deployment branches and tags**, choose **Selected branches
     and tags**, then **Add deployment branch or tag rule**, **Ref type: Tag**, pattern `v*`. No reviewer.
   - **New environment** `pypi`. Under **Deployment protection rules**, tick **Required reviewers**, add
     yourself, leave **Prevent self-review** off (you approve your own releases), and click **Save
     protection rules**. Under **Deployment branches and tags**, add the same tag rule, `v*`, and nothing
     else. The release checks both before it reaches PyPI, and stops if either is missing.
4. **Tags.** In **Settings** › **Rules** › **Rulesets**, **New ruleset** › **New tag ruleset**: name it
   `release tags`, set **Enforcement status** to Active, add the target **Include by pattern** `v*`,
   and tick **Restrict creations**, **Restrict updates** and **Restrict deletions**. Under **Bypass list**,
   add the **Repository admin** role. Now only admins can start a release.

## Each release

1. Set the version in `src/metric_layer/__init__.py`, and add its section to `CHANGELOG.md`, starting
   with a line like `## 0.2.0` (`## [0.2.0] - 2027-01-05` works too). Merge that to `main`.
2. **Try it first** with a pre-release: set the version to `0.2.0rc1` (with a `## 0.2.0rc1` section),
   then push its tag:

   ```sh
   git tag v0.2.0rc1 && git push origin v0.2.0rc1
   ```

   The run goes up to `testpypi-verify` and stops: a pre-release never reaches PyPI. The same happens
   when you start the workflow by hand (**Actions** › **Release** › **Run workflow**, choosing a tag):
   a run started by hand is always a dry run.
3. **Release:** set the version to `0.2.0`, merge, and push `v0.2.0`. When the run reaches `pypi`, GitHub
   emails you. Open the run, click **Review deployments**, tick **pypi** and click **Approve and
   deploy**. A few minutes later the version is on [PyPI](https://pypi.org/project/metric-layer/) and the
   GitHub release exists.
4. **Check** on each system: `uv tool install metric-layer==0.2.0`, then `ml --version`. The PyPI page
   should show the README and, beside the files, their provenance.

## When a step fails

- `check` says what is wrong in one sentence: a `.dev` version, a tag that doesn't match the version,
  a missing or empty changelog section, a relative link in the README, or a `pypi` environment without
  a reviewer or its `v*` rule. A settings problem is fixed in the settings, then **Re-run failed jobs**.
  A problem in the code needs a fixed commit: while the run stopped before `testpypi`, delete the tag
  (`git push origin :refs/tags/v0.2.0`) and tag the fixed commit.
- Once a run has put a version on TestPyPI, that version's files are fixed there: a changed commit
  needs a new version (`0.2.0rc2`, or `0.2.1`), never the same tag moved.
- A failed `smoke` or `testpypi-verify` job stops the release before PyPI. Fix the problem in a new
  version.
- **Re-run failed jobs** is safe for every job: the same files upload again without harm.
- Before you delete or move a tag, cancel any run of it that is waiting for your Approve. If the tag
  moves anyway, the waiting run refuses to publish.
- PyPI never takes the same version twice, even after a yank, so a release that reached PyPI is never
  replaced. Fix it with the next patch version (`0.2.1`).

## Withdrawing a release (yanking)

If a release is broken, yank it rather than delete it. On PyPI open
[the project](https://pypi.org/manage/project/metric-layer/releases/) › the version › **Options** ›
**Yank**, and give the reason. New installs then skip it unless they ask for that exact version, while
existing installs keep working. Then release the fix as the next patch version.
