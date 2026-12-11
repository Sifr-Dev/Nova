"""Shim: canonical migrate-lint snippet tests live in tools/migrate_lint.py
(as ``MigrateLintSnippetTests``, runnable standalone via
``python3 tools/migrate_lint.py --self-test``).

This re-export lets ``python3 -m unittest discover -s tests`` find them too.
"""
import importlib.util
import sys
from pathlib import Path

_TOOL = Path(__file__).resolve().parents[1] / "tools" / "migrate_lint.py"
_spec = importlib.util.spec_from_file_location("nova_migrate_lint", _TOOL)
_mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _mod
_spec.loader.exec_module(_mod)

MigrateLintSnippetTests = _mod.MigrateLintSnippetTests  # noqa: F401
