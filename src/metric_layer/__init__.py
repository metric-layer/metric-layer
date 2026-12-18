"""ml: one local data project with a dbt pipeline, metrics, predictions made from
those metrics, and dashboards as files.

Model code imports from here:

    from metric_layer import model, query
"""

from .models import model, query

__version__ = "0.1.0.dev0"
__all__ = ["model", "query", "__version__"]
