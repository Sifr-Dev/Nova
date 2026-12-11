"""Shim: canonical race-check snippet tests live in tools/race_check.py
(as ``RaceCheckSnippetTests``, runnable standalone via
``python3 tools/race_check.py --self-test``).

This re-export lets ``python3 -m unittest discover -s tests`` find them too.
"""
import importlib.util
import sys
from pathlib import Path

_TOOL = Path(__file__).resolve().parents[1] / "tools" / "race_check.py"
_spec = importlib.util.spec_from_file_location("nova_race_check", _TOOL)
_mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _mod
_spec.loader.exec_module(_mod)

RaceCheckSnippetTests = _mod.RaceCheckSnippetTests  # noqa: F401
