# Vendored files

The page has no build step and no Node, so the one library it uses is kept here
as a single file and ships inside the wheel.

## Apache ECharts

| | |
|---|---|
| File | `echarts.esm.min.js` (the package's `dist/echarts.esm.min.js`, unchanged) |
| Version | 6.1.0 |
| Source | `https://registry.npmjs.org/echarts/-/echarts-6.1.0.tgz` (registry.npmjs.org) |
| Tarball integrity | `sha512-q0yaFPggC9FUdsWH4blavRWFmxdrIodbkoKNAjJudAI6CA9gNPxHtV2RcZNEepZVlk4yvBYkOkbk6HIVpIyHZA==` |
| File sha256 | `28515f26aa57f87eb1e4ed4eb446927eaf329b5f5e02b4bfd4b0264fea40d1da` |
| Licence | Apache-2.0: `LICENSE` and `NOTICE` here are the package's own. It bundles zrender 6.1.0 (BSD 3-Clause, `LICENSE-zrender`: zrender's own, from `https://registry.npmjs.org/zrender/-/zrender-6.1.0.tgz`) and embeds parts of d3 (BSD 3-Clause, `LICENSE-d3`). So ml's wheel is `Apache-2.0 AND BSD-3-Clause`, and all four files ship in it. |

Only `web/charts.js` imports it. Charts never turn data into HTML: every tooltip
is a DOM node built with `textContent`, and legends are the page's own buttons
(contracts.md 2.5.9).

## Updating

In a new, empty folder outside the repo:

```
npm view echarts version
npm pack echarts@<version> --ignore-scripts
tar xzf echarts-<version>.tgz
shasum -a 256 package/dist/echarts.esm.min.js
```

Copy `package/dist/echarts.esm.min.js`, `package/LICENSE`, `package/NOTICE` and
`package/licenses/LICENSE-d3` here. The bundle includes the zrender version in the
package's `dependencies`: `npm pack zrender@<that version> --ignore-scripts` too, and
copy its `package/LICENSE` here as `LICENSE-zrender`. Update the table above, and run
the browser tests (`uv run --with playwright pytest -m browser`) and the wheel's tests
(`uv run pytest -m dist tests/test_dist.py`).
