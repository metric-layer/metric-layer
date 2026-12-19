"""ml: one data project with a dbt pipeline, metrics, predictions made from those
metrics, and dashboards as files.

Model code imports from here:

    from metric_layer import model, query

Importing the package is cheap: it loads no MetricFlow, DuckDB or pandas, starts
no thread and reads no file. `model` and `query` load the engine only when model
code asks for them, so the cloud can import metric_layer.jobs (and others) on its
request paths.
"""

__version__ = "0.2.0.dev0"
__all__ = ["model", "query", "__version__"]


def __getattr__(name: str):
    if name in ("model", "query"):
        from . import models

        return getattr(models, name)
    raise AttributeError(f"module 'metric_layer' has no attribute {name!r}")
