"""Shim: canonical codegen tests live in src/codegen/tests/test_codegen.py.

This re-export lets `python3 -m unittest discover -s tests` find them too.

The re-export is dynamic (every ``Test*`` class in the canonical module),
not a hand-maintained name list: a stale list silently drops whole test
classes from the full suite while standalone discovery still runs them
(standalone ran 41 tests vs 31 via this shim when TestFibEndToEnd and
TestGeneralSubset were added to the canonical module). The canonical
module is imported once, under its package name
(``codegen.tests.test_codegen``), so the classes bound here are the same
objects standalone discovery executes -- no second execution under a
different module name, hence no split CodegenError/ParseError identities.
"""
import sys
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from codegen.tests import test_codegen as _canonical  # noqa: E402

for _name in dir(_canonical):
    if _name.startswith("Test"):
        globals()[_name] = getattr(_canonical, _name)
