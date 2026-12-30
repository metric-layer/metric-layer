# Contributing to ml

You need [uv](https://docs.astral.sh/uv/) and `make`. Work happens on `dev`, so branch from there:

```bash
git clone https://github.com/metric-layer/metric-layer
cd metric-layer
git switch dev
make dev
```

`make dev` runs the code in your checkout on My Business, the sample project, at http://127.0.0.1:4031. The first
run also installs what ml needs and makes the sample.

## See a change

| You changed | To see it |
|---|---|
| The pages, `src/metric_layer/web/` | Nothing: the browser reloads by itself |
| Python, `src/metric_layer/` | Nothing: the server restarts, then the browser reloads |
| The sample, `src/metric_layer/template/` | Stop `make dev` with Ctrl+C, then `make demo`, which deletes `scratch/demo` and makes it again |

For another port: `make dev PORT=4032`.

An `ml` you installed runs the released version, not your checkout. To run your checkout on a project of your own, in
that project's folder:

```bash
uv run --project path/to/metric-layer ml dev
```

## Send it

Run the tests, then open a pull request into `dev`, not `main`:

```bash
uv run pytest -n auto
```

"Working on ml" in the [README](README.md#working-on-ml) says what each module does. For something large,
[open an issue](https://github.com/metric-layer/metric-layer/issues) first.
