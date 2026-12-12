"""Shim: canonical MIR tests live in src/mir/tests/.

This re-export lets `python3 -m unittest discover -s tests` find them too.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mir.tests.test_mir import TestLowering, TestVerifier  # noqa: E402,F401
from mir.tests.test_mir_opt import (  # noqa: E402,F401
    TestConstantFolding, TestCopyPropPhi, TestCSE, TestDCE,
    TestEquivalence, TestInlining, TestInterpreter, TestLICM,
    TestO1Pipeline, TestPipeline,
)
