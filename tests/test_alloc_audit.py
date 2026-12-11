"""alloc_audit tests: lexical snippet tests live in
tools/alloc_audit.py (as ``AllocAuditSnippetTests``, runnable standalone
via ``python3 tools/alloc_audit.py --self-test``).

This shim re-exports them for ``python3 -m unittest discover -s tests``
and adds the ALLOC fixture-corpus expectations (spec/SPEC-ALLOCATORS.md,
conformance/ALLOC-MANIFEST.md) plus CLI/tree-scan tests against
temporary directories and the real fixture files.

Scope honesty: alloc_audit is a lexical heap-domain classifier, not the
future checker. For legal ALLOC fixtures it must classify every site
with ``UnknownHeap sites=0`` and no diagnostics. For illegal ALLOC
fixtures it pins the *domain classification* expectations (and the two
lexically decidable diagnostics: NOVA-A001 UnknownHeap in
ALLOC-illegal-01, NOVA-A009 user-named RuntimeHeap in
ALLOC-illegal-10). The remaining illegal fixtures are rejected for
semantic reasons (A004 escape, A003 domain x mode matrix, A005
quiescence, A008 shared-mut, A010 alias, A011 destroy-before-join,
A002 legacy modes, A006 illicit free, A007 sealed mutation) that this
scanner deliberately does not implement; their expected domain counts
below document exactly what the scanner does and does not claim.
"""
import contextlib
import importlib.util
import io
import json
import sys
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

_TOOL = Path(__file__).resolve().parents[1] / "tools" / "alloc_audit.py"
_ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("nova_alloc_audit", _TOOL)
_mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _mod
_spec.loader.exec_module(_mod)

alloc_audit = _mod
AllocAuditSnippetTests = _mod.AllocAuditSnippetTests  # noqa: F401


def _run_main(argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = _mod.main(argv)
    return rc, buf.getvalue()


def _audit_fixture(relpath: str) -> list:
    path = _ROOT / relpath
    return _mod.audit_source(path.read_text(encoding="utf-8"), path=relpath)


def _domains(sites) -> Counter:
    return Counter(s.domain for s in sites)


def _codes(sites) -> list:
    return sorted(s.code for s in sites if s.code)


# Domain-count expectations per canonical (non-disguised) ALLOC fixture.
# RuntimeHeap entries are the synthesized compiler sites (chan/spawn).
LEGAL_EXPECTED = {
    "ALLOC-legal-01-scope-arena.nova": {"ScopeArena": 1},
    "ALLOC-legal-02-task-promote-join.nova": {
        "TaskScope": 1,
        "Shared": 1,
        "RuntimeHeap": 1,
    },
    "ALLOC-legal-03-explicit-heap.nova": {"ExplicitHeap": 3},
    "ALLOC-legal-04-sealed-publish.nova": {"Shared": 1, "RuntimeHeap": 1},
    "ALLOC-legal-05-shared-handles.nova": {"Shared": 1, "RuntimeHeap": 1},
    "ALLOC-legal-06-runtime-sites.nova": {"RuntimeHeap": 2},
    "ALLOC-legal-07-quiescent-prereserve.nova": {"Shared": 1},
}

# Illegal fixtures: (expected domain counts, expected diagnostic codes).
# Only illegal-01 (A001) and illegal-10 (A009) carry scanner diagnostics;
# see module docstring for the semantic codes not claimed here.
ILLEGAL_EXPECTED = {
    "ALLOC-illegal-01-unknown-site.nova": ({"Unknown": 1}, ["NOVA-A001"]),
    "ALLOC-illegal-02-legacy-transfer.nova": ({}, []),
    "ALLOC-illegal-03-legacy-share.nova": ({}, []),
    "ALLOC-illegal-04-arena-escape.nova": ({"ScopeArena": 1}, []),
    "ALLOC-illegal-05-taskscope-shared.nova": (
        {"TaskScope": 1, "RuntimeHeap": 1},
        [],
    ),
    "ALLOC-illegal-06-mutate-sealed.nova": ({}, []),
    "ALLOC-illegal-07-grow-not-quiescent.nova": ({"RuntimeHeap": 1}, []),
    "ALLOC-illegal-08-free-arena.nova": ({"ScopeArena": 1}, []),
    "ALLOC-illegal-09-sendowner-alias.nova": (
        {"ScopeArena": 1, "RuntimeHeap": 1},
        [],
    ),
    "ALLOC-illegal-10-user-runtimeheap.nova": (
        {"RuntimeHeap": 1},
        ["NOVA-A009"],
    ),
    "ALLOC-illegal-11-heap-destroyed-before-join.nova": (
        {"ExplicitHeap": 2, "RuntimeHeap": 1},
        [],
    ),
    "ALLOC-illegal-12-shared-mut-escape.nova": ({"RuntimeHeap": 1}, []),
}


class AllocFixtureTests(unittest.TestCase):
    def test_legal_fixtures_fully_classified_no_unknown(self) -> None:
        for name, expected in LEGAL_EXPECTED.items():
            with self.subTest(fixture=name):
                sites = _audit_fixture(f"conformance/legal/{name}")
                self.assertEqual(dict(_domains(sites)), expected)
                self.assertEqual(_codes(sites), [])
                summary = _mod.summarize(sites)
                self.assertEqual(
                    summary["unknown_heap_line"], "UnknownHeap sites=0 bytes=0"
                )

    def test_legal_fixture_bytes_spot_checks(self) -> None:
        # capacity literal x element size (i64 = 8 bytes).
        sites = _audit_fixture(
            "conformance/legal/ALLOC-legal-01-scope-arena.nova"
        )
        self.assertEqual([s.bytes for s in sites], [64])
        # ExplicitHeap(capacity: 4096) counts capacity bytes; Vec<u8> x16.
        sites = _audit_fixture(
            "conformance/legal/ALLOC-legal-03-explicit-heap.nova"
        )
        self.assertEqual([s.bytes for s in sites], [4096, 16, 16])
        # alloc[Shared] str("payload") -> 7 literal bytes.
        sites = _audit_fixture(
            "conformance/legal/ALLOC-legal-04-sealed-publish.nova"
        )
        alloc_site = [s for s in sites if s.construct == "alloc"]
        self.assertEqual([s.bytes for s in alloc_site], [7])
        # chan<i64>(capacity: 1) -> 8 bytes (RuntimeHeap compiler site).
        sites = _audit_fixture(
            "conformance/legal/ALLOC-legal-06-runtime-sites.nova"
        )
        chan_site = [s for s in sites if s.construct == "chan"]
        self.assertEqual([s.bytes for s in chan_site], [8])

    def test_illegal_fixtures_domain_expectations(self) -> None:
        for name, (expected, expected_codes) in ILLEGAL_EXPECTED.items():
            with self.subTest(fixture=name):
                sites = _audit_fixture(f"conformance/illegal/{name}")
                self.assertEqual(dict(_domains(sites)), expected)
                self.assertEqual(_codes(sites), expected_codes)
                self.assertTrue(all(s.expected_illegal for s in sites))

    def test_illegal_01_unknown_bytes_are_known_estimate(self) -> None:
        sites = _audit_fixture(
            "conformance/illegal/ALLOC-illegal-01-unknown-site.nova"
        )
        self.assertEqual(len(sites), 1)
        self.assertEqual(sites[0].basis, "erased-binding")
        self.assertEqual(sites[0].bytes, 16)  # Vec[i64] capacity 2 x 8
        summary = _mod.summarize(sites)
        self.assertEqual(
            summary["unknown_heap_line"], "UnknownHeap sites=1 bytes=16"
        )

    def test_scanner_claims_no_semantic_codes_beyond_a001_a009(self) -> None:
        # Pins the honest limit: escape/matrix/quiescence/mutation/
        # alias/destroy/legacy/free codes are checker semantics and are
        # never emitted, so a clean classification is not a legal verdict.
        for name in ILLEGAL_EXPECTED:
            with self.subTest(fixture=name):
                sites = _audit_fixture(f"conformance/illegal/{name}")
                self.assertLessEqual(
                    {s.code for s in sites if s.code},
                    {"NOVA-A001", "NOVA-A009"},
                )

    def test_disguised_legal01_variants_classify_identically(self) -> None:
        variants = sorted(
            (_ROOT / "conformance" / "disguised" / "legal").glob(
                "ALLOC-legal-01-scope-arena--*.nova"
            )
        )
        self.assertTrue(variants, "expected disguised ALLOC-legal-01 variants")
        for path in variants:
            with self.subTest(fixture=path.name):
                rel = path.relative_to(_ROOT).as_posix()
                sites = _audit_fixture(rel)
                self.assertEqual(dict(_domains(sites)), {"ScopeArena": 1})
                self.assertEqual(_codes(sites), [])

    def test_stdlib_nova_stubs_have_no_construction_sites(self) -> None:
        # stdlib/*.nova are `fail .Todo` skeletons: signatures mention
        # Vec<String> types but contain no allocation constructions.
        for path in sorted((_ROOT / "stdlib").glob("*.nova")):
            with self.subTest(fixture=path.name):
                rel = path.relative_to(_ROOT).as_posix()
                self.assertEqual(_audit_fixture(rel), [])

    def test_canonical_scope_unknown_only_erased_illegal01(self) -> None:
        # Canonical scope (legal + illegal + stdlib, no disguised copies):
        # bare constructions directly in fn/main bodies classify as the
        # fn-activation ScopeArena (AL-D1), so the only remaining
        # UnknownHeap site is the erased ALLOC-illegal-01 site.
        sites, _files, errors = _mod.scan_paths(
            [
                _ROOT / "conformance" / "legal",
                _ROOT / "conformance" / "illegal",
                _ROOT / "stdlib",
            ],
            _ROOT,
        )
        self.assertEqual(errors, [])
        unknown = [s for s in sites if s.domain == "Unknown"]
        self.assertEqual(
            [(s.path, s.basis, s.code) for s in unknown],
            [
                (
                    "conformance/illegal/ALLOC-illegal-01-unknown-site.nova",
                    "erased-binding",
                    "NOVA-A001",
                )
            ],
        )
        self.assertTrue(all(s.expected_illegal for s in unknown))
        # indexed_nonconst_index's Vec sits directly in fn main, so it
        # is fn-activation ScopeArena; the fixture stays illegal for
        # NOVA-I005 (non-constant index), which this scanner does not
        # claim to detect.
        idx = [
            s
            for s in sites
            if s.path == "conformance/illegal/indexed_nonconst_index.nova"
        ]
        self.assertEqual(
            [(s.domain, s.basis, s.code) for s in idx],
            [("ScopeArena", "inferred-fn-activation", None)],
        )


class AllocAuditCliTests(unittest.TestCase):
    def test_clean_tree_passes_text_and_json(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "ok.nova").write_text(
                "fn f() -> i64 !{alloc} {\n"
                "    scope {\n"
                "        let b = alloc[ScopeArena] Vec<u8>(capacity: 4)?;\n"
                "        0\n    }\n}\n",
                encoding="utf-8",
            )
            rc, out = _run_main([str(root)])
            self.assertEqual(rc, 0, out)
            self.assertIn("UnknownHeap sites=0 bytes=0", out)
            self.assertIn("OVERALL: PASS", out)
            rc, out = _run_main(["--json", str(root)])
            self.assertEqual(rc, 0, out)
            report = json.loads(out)
            self.assertTrue(report["ok"])
            self.assertEqual(len(report["sites"]), 1)
            self.assertEqual(report["sites"][0]["domain"], "ScopeArena")
            self.assertEqual(report["summary"]["unknown_heap"]["sites"], 0)

    def test_unknown_tree_fails(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "bad.nova").write_text(
                # Erased binding stays UnknownHeap even in a fn body:
                # fn-activation inference must not paper over erased.
                "fn main() -> i64 !{alloc} {\n"
                "    let e: Erased = Vec<i64>(capacity: 3);\n    0\n}\n",
                encoding="utf-8",
            )
            rc, out = _run_main([str(root)])
            self.assertEqual(rc, 1, out)
            self.assertIn("NOVA-A001", out)
            self.assertIn("UnknownHeap sites=1 bytes=24", out)
            rc, out = _run_main(["--json", str(root)])
            self.assertEqual(rc, 1, out)
            report = json.loads(out)
            self.assertFalse(report["ok"])
            self.assertEqual(
                report["summary"]["diagnostics"], {"NOVA-A001": 1}
            )
            self.assertEqual(report["summary"]["failing"], 1)

    def test_illegal_fixture_expected_unless_strict(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            illegal = root / "conformance" / "illegal"
            illegal.mkdir(parents=True)
            (illegal / "ALLOC-illegal-01-unknown-site.nova").write_text(
                "fn f() -> i64 !{alloc} {\n"
                "    let e: Erased = alloc Vec[i64](capacity: 2)?;\n"
                "    0\n}\n",
                encoding="utf-8",
            )
            rc, out = _run_main([str(root)])
            self.assertEqual(rc, 0, out)
            self.assertIn("expected", out)
            rc, out = _run_main(["--strict", "--json", str(root)])
            self.assertEqual(rc, 1, out)
            report = json.loads(out)
            self.assertEqual(report["summary"]["unknown_heap"]["sites"], 1)
            self.assertEqual(
                report["summary"]["expected_illegal_diagnostics"], 1
            )
            self.assertTrue(report["sites"][0]["expected_illegal"])

    def test_real_legal_and_illegal_fixture_files_via_cli(self) -> None:
        legal = _ROOT / "conformance" / "legal" / "ALLOC-legal-01-scope-arena.nova"
        rc, out = _run_main(["--root", str(_ROOT), "--json", str(legal)])
        self.assertEqual(rc, 0, out)
        report = json.loads(out)
        self.assertEqual(report["summary"]["unknown_heap_line"], "UnknownHeap sites=0 bytes=0")

        illegal = (
            _ROOT / "conformance" / "illegal" / "ALLOC-illegal-01-unknown-site.nova"
        )
        rc, out = _run_main(["--root", str(_ROOT), str(illegal)])
        self.assertEqual(rc, 0, out)  # expected-illegal by default
        rc, out = _run_main(["--root", str(_ROOT), "--strict", str(illegal)])
        self.assertEqual(rc, 1, out)
        self.assertIn("UnknownHeap sites=1 bytes=16", out)

    def test_missing_path_is_usage_error(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            missing = str(Path(td) / "nope")
            rc, _out = _run_main([missing])
            self.assertEqual(rc, 2)

    def test_stdin_scan(self) -> None:
        src = (
            "fn f() -> i64 !{alloc} {\n"
            "    let b = alloc[Shared] Vec<u8>(capacity: 2)?;\n    0\n}\n"
        )
        with mock.patch.object(sys, "stdin", io.StringIO(src)):
            rc, out = _run_main(["--json", "-"])
        self.assertEqual(rc, 0, out)
        report = json.loads(out)
        self.assertEqual(report["sites"][0]["domain"], "Shared")


if __name__ == "__main__":
    unittest.main()
