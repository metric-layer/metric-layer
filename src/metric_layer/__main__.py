"""`python -m metric_layer <command>`: the same as `ml <command>`, for the cloud's runner."""

import sys

from .cli import main

sys.exit(main())
