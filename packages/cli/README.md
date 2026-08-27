# create-metric-layer

The front door. One package with two binaries.

> **Status: scaffold.** No code yet — this is Phase 2, after the other two packages are published. Not published.

## Commands

| Command | Does |
| --- | --- |
| `npx create-metric-layer my-project` | clones `metric-layer/template`, asks which layers you want, writes a first source |
| `metric-layer build` | runs dbt per source and snapshots the artifacts the server reads |
| `metric-layer dev` | query server and app together |
| `metric-layer link` | connects the project to a hosted tenant — later |

`build` and `dev` are thin: they drive the Python entry points (`metric-layer-build`, `metric-layer-server`) and Vite. No query logic lives here, which is why this package sits beside them in one repo — a `dev` that starts the server has to know which server version it is starting.

## What `init` has to get right

- **It clones the template, not our lab.** The lab is one company's configuration and must never be what a user starts from.
- **The layer checkboxes have to be honest.** Only offer what exists. A checkbox that scaffolds nothing is worse than no checkbox.
- **It must reach a chart, not a config file.** An `init` that ends with "now edit these seven files" has not solved the problem it exists to solve.
- **Preflight diagnostics over stack traces.** The quickstart dies on infrastructure, not concepts: no semantic models configured, a dbt without the right warehouse adapter, SSO-only credentials, no `profiles.yml`. Each needs a specific, actionable message.
