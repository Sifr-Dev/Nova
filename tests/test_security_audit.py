"""security_audit tests: lexical snippet tests live in
tools/security_audit.py (as ``SecurityAuditSnippetTests``, runnable
standalone via ``python3 tools/security_audit.py --self-test``).

This shim re-exports them for ``python3 -m unittest discover -s tests``
and adds CLI / tree-scan tests (exit codes, JSON shape, stdlib scoping,
illegal-fixture handling) against temporary directories.

Deliberate fake credentials below are built by concatenation or carry
the ``security-audit:allow-secret`` marker so this file stays clean
under a repo scan by the tool itself.
"""
import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

_TOOL = Path(__file__).resolve().parents[1] / "tools" / "security_audit.py"
_spec = importlib.util.spec_from_file_location("nova_security_audit", _TOOL)
_mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _mod
_spec.loader.exec_module(_mod)

security_audit = _mod
SecurityAuditSnippetTests = _mod.SecurityAuditSnippetTests  # noqa: F401


def _run_main(argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = _mod.main(argv)
    return rc, buf.getvalue()


class SecurityAuditCliTests(unittest.TestCase):
    def test_clean_tree_passes_text_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "ok.nova").write_text(
                "pub fn f() -> i64 !{} {\n    1\n}\n", encoding="utf-8"
            )
            rc, out = _run_main([str(root)])
            self.assertEqual(rc, 0, out)
            self.assertIn("stdlib FFI", out)
            self.assertIn("PASS", out)
            rc, out = _run_main(["--json", str(root)])
            self.assertEqual(rc, 0, out)
            report = json.loads(out)
            self.assertTrue(report["ok"])
            self.assertEqual(report["findings"], [])
            self.assertEqual(report["summary"]["stdlib_ffi_findings"], 0)

    def test_secret_tree_fails_and_never_echoes_value(self) -> None:
        fake = "correcthorsebatterystaple"  # security-audit:allow-secret
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "cfg.py").write_text(
                f'api_key = "{fake}"\n', encoding="utf-8"  # security-audit:allow-secret
            )
            rc, out = _run_main([str(root)])
            self.assertEqual(rc, 1, out)
            self.assertIn("SEC-SECRET002", out)
            self.assertNotIn(fake, out)
            rc, out = _run_main(["--json", str(root)])
            self.assertEqual(rc, 1, out)
            report = json.loads(out)
            self.assertFalse(report["ok"])
            self.assertNotIn(fake, out)
            self.assertEqual(report["summary"]["by_category"], {"secrets": 1})

    def test_stdlib_ffi_scoped_to_stdlib_dir(self) -> None:
        body = "pub fn f(p: *const u8) -> i64 !{} {\n    0\n}\n"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "stdlib").mkdir()
            (root / "stdlib" / "bad.nova").write_text(body, encoding="utf-8")
            (root / "user.nova").write_text(body, encoding="utf-8")
            (root / "stdlib" / "note.md").write_text(
                "# note\nNo `extern` or raw pointers in v1 prose.\n"
                "```nova\npub fn g() -> i64 !{};\n```\n",
                encoding="utf-8",
            )
            rc, out = _run_main(["--root", str(root), "--json", str(root)])
            self.assertEqual(rc, 1, out)
            report = json.loads(out)
            paths = {f["path"] for f in report["findings"]}
            self.assertEqual(paths, {"stdlib/bad.nova"})
            self.assertEqual(report["summary"]["stdlib_ffi_findings"], 1)

    def test_illegal_fixture_findings_expected_unless_strict(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            illegal = root / "conformance" / "illegal"
            illegal.mkdir(parents=True)
            (illegal / "TIMER-illegal-08.nova").write_text(
                "fn run() -> i64 !{} {\n"
                "    return sleep(Duration::millis_const(10));\n"
                "}\n",
                encoding="utf-8",
            )
            rc, out = _run_main([str(root)])
            self.assertEqual(rc, 0, out)
            self.assertIn("expected", out)
            rc, out = _run_main(["--strict", "--json", str(root)])
            self.assertEqual(rc, 1, out)
            report = json.loads(out)
            self.assertEqual(report["summary"]["expected_illegal"], 1)
            self.assertEqual(report["summary"]["failing"], 1)
            self.assertTrue(report["findings"][0]["expected_illegal"])

    def test_missing_path_is_usage_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = str(Path(td) / "nope")
            rc, _out = _run_main([missing])
            self.assertEqual(rc, 2)

    def test_warning_only_tree_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.py").write_text(
                'token = "tok_live_9f8e7d6c5b4a"\n',  # security-audit:allow-secret
                encoding="utf-8",
            )
            rc, out = _run_main([str(root)])
            self.assertEqual(rc, 0, out)
            self.assertIn("SEC-SECRET002", out)


if __name__ == "__main__":
    unittest.main()
