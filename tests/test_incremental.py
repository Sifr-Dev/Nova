"""Shim: canonical incremental-cache tests live in
src/incremental/tests/test_incremental.py.  This re-export lets
`python3 -m unittest discover -s tests` find them too.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from incremental.tests.test_incremental import (  # noqa: E402,F401
    TestCanonicalAndCas, TestEngine, TestIncrementalChecker,
    TestRoundMemoization)
