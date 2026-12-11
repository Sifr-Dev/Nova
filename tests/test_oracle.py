"""Shim: canonical oracle tests live in src/oracle/tests/.

This re-export lets `python3 -m unittest discover -s tests` find them too.

The re-export is dynamic (every ``Test*`` TestCase class in each canonical
oracle test module), not a hand-maintained name list: a stale list silently
drops whole test modules from the full suite while standalone discovery
still runs them (standalone ran 100 tests vs 38 via this shim when
test_stdlib.py and test_stdlib_collections.py were added under
src/oracle/tests/ -- the same failure mode fixed for the codegen shim).
Canonical modules are imported once, under their package names, so the
classes bound here are the same objects standalone discovery executes.
"""
import sys
import unittest
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from oracle.tests import test_modelb as _modelb  # noqa: E402
from oracle.tests import test_oracle as _oracle  # noqa: E402
from oracle.tests import test_stdlib as _stdlib  # noqa: E402
from oracle.tests import test_stdlib_collections as _collections  # noqa: E402

for _canonical in (_oracle, _modelb, _stdlib, _collections):
    for _name in dir(_canonical):
        if not _name.startswith("Test"):
            continue
        _obj = getattr(_canonical, _name)
        if (isinstance(_obj, type) and issubclass(_obj, unittest.TestCase)
                and _obj is not unittest.TestCase):
            globals()[_name] = _obj
del _canonical, _name, _obj
