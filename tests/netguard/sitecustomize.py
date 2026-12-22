"""Starts the test run's network guard (ml_netguard.py) in a Python child of the tests.

conftest puts this folder first on every child's PYTHONPATH, so Python imports this
module at startup. Another sitecustomize later on the path (a test's own, the
environment's) still runs, after the guard.
"""

import importlib.machinery
import importlib.util
import os
import sys

import ml_netguard

ml_netguard.start()


def _run_the_next() -> None:
    here = os.path.dirname(os.path.realpath(__file__))
    rest = [entry for entry in sys.path if os.path.realpath(entry or os.curdir) != here]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec is None or spec.loader is None or not spec.origin:
        return
    if os.path.realpath(spec.origin) == os.path.realpath(__file__):
        return
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)


_run_the_next()
