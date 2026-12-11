"""Tests for tools/disguise_gen.py (disguised-fixture generator).

Run:  python3 -m unittest discover -s tests   (or: pytest tests/test_disguise_gen.py)
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "disguise_gen.py"
sys.path.insert(0, str(ROOT / "src"))

_spec = importlib.util.spec_from_file_location("disguise_gen", TOOL)
dg = importlib.util.module_from_spec(_spec)
sys.modules["disguise_gen"] = dg  # dataclasses look the module up by name
_spec.loader.exec_module(dg)

from nova_conformance.manifest import (build_manifest, manifest_bytes,
                                       parse_expectation, verify_manifest)
from nova_conformance.normalize import literal_segments

SRC = (
    "// CL-2 legal. Pins TX-LEN.\n"
    "// EXPECT: legal  (TX-LEN byte count)\n"
    "// expect-output:\n"
    "//   6\n"
    "fn helper(n: i64) -> i64 { return n + 1; }\n"
    "fn main() {\n"
    "    let s: Str = \"a // not a comment {s}\";  // trailing comment\n"
    "    let mut total: i64 = helper(1);\n"
    "    total = total + len(s);\n"
    "    print(total);   // another body comment\n"
    "}\n"
)
PANIC_SRC = (
    "// CL-2 legal program, runtime panic. Pins TX-SLICE.\n"
    "// EXPECT: panic CL-2  (TX-SLICE runtime interior index)\n"
    "fn main() { let s: Str = \"héllo\"; print(s[0..2]); }\n"
)
ILLEGAL_SRC = (
    "// ALLOC-ILLEGAL-99 EXPECT: illegal primary=NOVA-A001 "
    "invariant=AL-D6,AL-A1 unknown-site\n"
    "fn alloc_bad_run() -> Result[i64, AllocError] !{alloc} { return Ok(0); }\n"
)


def make_root(td: str) -> Path:
    root = Path(td)
    (root / "conformance/legal").mkdir(parents=True)
    (root / "conformance/illegal").mkdir(parents=True)
    (root / "conformance/legal/text_ok.nova").write_text(SRC, encoding="utf-8")
    (root / "conformance/legal/slice_panics.nova").write_text(
        PANIC_SRC, encoding="utf-8")
    (root / "conformance/illegal/alloc_bad.nova").write_text(
        ILLEGAL_SRC, encoding="utf-8")
    return root


class TransformTests(unittest.TestCase):
    def setUp(self):
        dg._load_conformance(ROOT)
        self.exp = parse_expectation(SRC, "legal")

    def test_ws_preserves_header_and_literals(self):
        data, _ = dg.apply_variant("ws", SRC, SRC.encode())
        text = data.decode()
        header, _body = dg.split_header(SRC)
        self.assertTrue(text.startswith(header), text)
        self.assertEqual(literal_segments(text), literal_segments(SRC))
        self.assertNotIn("trailing comment", text)
        self.assertEqual(dg.verify_variant(SRC, self.exp, data, "legal"), [])

    def test_comments_keeps_header_strips_body(self):
        data, _ = dg.apply_variant("comments", SRC, SRC.encode())
        text = data.decode()
        self.assertIn("// EXPECT: legal", text)
        self.assertIn("// not a comment", text)  # inside the literal
        self.assertNotIn("trailing comment", text)
        self.assertNotIn("another body comment", text)
        self.assertEqual(dg.verify_variant(SRC, self.exp, data, "legal"), [])

    def test_blank_and_rename_file(self):
        data, _ = dg.apply_variant("blank", SRC, SRC.encode())
        self.assertTrue(data.startswith(b"\n\n"))
        # Exactly one trailing LF: a trailing blank line would be
        # stripped by nova_fmt, breaking formatter identity on the
        # materialised variant.
        self.assertTrue(data.endswith(b"\n"))
        self.assertFalse(data.endswith(b"\n\n"))
        self.assertEqual(dg.verify_variant(SRC, self.exp, data, "legal"), [])
        raw = SRC.encode()
        data, renamed = dg.apply_variant("rename-file", SRC, raw)
        self.assertEqual(data, raw)
        self.assertEqual(renamed, {})

    def test_bom_crlf_variants(self):
        data, _ = dg.apply_variant("bom", SRC, SRC.encode())
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(dg.verify_variant(SRC, self.exp, data, "legal"), [])
        data, _ = dg.apply_variant("crlf", SRC, SRC.encode())
        self.assertIn(b"\r\n", data)
        self.assertEqual(dg.verify_variant(SRC, self.exp, data, "legal"), [])

    def test_rename_locals_and_helper_not_main(self):
        _header, body = dg.split_header(SRC)
        new_body, renamed = dg.rename_identifiers(body)
        # `s` occurs in an interpolation hole inside its own literal: disqualified.
        self.assertNotIn("s", renamed)
        self.assertEqual(renamed.get("total"), "total_disguised")
        self.assertEqual(renamed.get("helper"), "helper_disguised")
        self.assertNotIn("main", renamed)
        self.assertIn("fn helper_disguised(", new_body)
        self.assertIn("fn main(", new_body)
        self.assertIn("total_disguised = total_disguised + len(s);", new_body)
        self.assertEqual(literal_segments(new_body), literal_segments(body))

    def test_rename_skips_entry_fn_without_main(self):
        body = "fn run() -> i64 { let r = 1; return r; }\n"
        _new, renamed = dg.rename_identifiers(body)
        self.assertNotIn("run", renamed)
        self.assertEqual(renamed.get("r"), "r_disguised")

    def test_rename_skips_label_names(self):
        body = ("fn main() { let w = 1; let r = Rect { w: w }; print(r); }\n")
        _new, renamed = dg.rename_identifiers(body)
        self.assertNotIn("w", renamed)  # struct key + shorthand positions
        self.assertEqual(renamed.get("r"), "r_disguised")

    def test_unknown_variant(self):
        with self.assertRaises(ValueError):
            dg.apply_variant("nope", SRC, SRC.encode())


class GenerateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_root(self.tmp.name)
        self.out = self.root / "conformance/disguised"

    def tearDown(self):
        self.tmp.cleanup()

    def _gen(self, **kw):
        kw.setdefault("kinds", ["legal"])
        kw.setdefault("variants", list(dg.DEFAULT_VARIANTS))
        return dg.generate(self.root, self.out, **kw)

    def test_generate_and_verify_chain(self):
        report = self._gen()
        self.assertEqual(report["sources_scanned"], 2)
        self.assertEqual(report["emitted"], 2 * len(dg.DEFAULT_VARIANTS))
        self.assertEqual(report["failed_variants"], 0, report["failures"])
        manifest = json.loads((self.out / "manifest.json").read_bytes())
        self.assertEqual(manifest["format"], dg.FORMAT)
        self.assertIsNone(manifest["signature"])
        self.assertIn("UNSIGNED", manifest["signature_note"])
        self.assertEqual(manifest["chain"]["count"], report["emitted"])
        errors, vreport = dg.verify_generated(self.root, self.out)
        self.assertEqual(errors, [])
        self.assertEqual(vreport["sources"], 2)
        # panic verdict preserved on its variants
        panic_entries = [e for e in manifest["entries"]
                         if e["source_id"] == "slice_panics"]
        self.assertTrue(panic_entries)
        self.assertTrue(all(e["expect"]["verdict"] == "panic"
                            for e in panic_entries))
        # rename-file keeps the disguise- filename convention
        rf = [e for e in manifest["entries"] if e["variant"] == "rename-file"]
        self.assertTrue(all(Path(e["file"]).name.startswith("disguise-")
                            for e in rf))

    def test_generate_requires_force_then_force_cleans_stale(self):
        self._gen()
        with self.assertRaises(FileExistsError):
            self._gen()
        stale = self.out / "legal/slice_panics--ws.nova"
        self.assertTrue(stale.is_file())
        (self.root / "conformance/legal/slice_panics.nova").unlink()
        report = self._gen(force=True)
        self.assertEqual(report["sources_scanned"], 1)
        self.assertFalse(stale.exists())

    def test_tamper_detected(self):
        self._gen()
        victim = self.out / "legal/text_ok--ws.nova"
        victim.write_bytes(victim.read_bytes() + b"\n")
        errors, _ = dg.verify_generated(self.root, self.out)
        self.assertTrue(any("sha256" in e for e in errors), errors)

    def test_manifest_tamper_breaks_chain(self):
        self._gen()
        mpath = self.out / "manifest.json"
        manifest = json.loads(mpath.read_bytes())
        manifest["entries"][0]["expect"]["verdict"] = "illegal"
        mpath.write_bytes(dg.canonical_bytes(manifest))
        errors, _ = dg.verify_generated(self.root, self.out)
        self.assertTrue(any("chain" in e or "drift" in e for e in errors),
                        errors)

    def test_signed_with_key(self):
        self._gen(key=b"dev-test-key", key_id="unit")
        errors, report = dg.verify_generated(self.root, self.out,
                                             key=b"dev-test-key")
        self.assertEqual(errors, [])
        self.assertEqual(report["signature"], "signed")
        errors, _ = dg.verify_generated(self.root, self.out, key=b"wrong")
        self.assertTrue(any("signature" in e for e in errors), errors)
        errors, _ = dg.verify_generated(self.root, self.out)
        self.assertTrue(any("no key" in e for e in errors), errors)

    def test_require_signature_on_unsigned(self):
        self._gen()
        errors, _ = dg.verify_generated(self.root, self.out,
                                        require_signature=True)
        self.assertTrue(any("unsigned" in e for e in errors), errors)

    def test_illegal_kind_preserves_primary_code(self):
        report = dg.generate(self.root, self.out, kinds=["illegal"],
                             variants=["ws", "comments", "rename"])
        self.assertEqual(report["failed_variants"], 0, report["failures"])
        manifest = json.loads((self.out / "manifest.json").read_bytes())
        self.assertTrue(manifest["entries"])
        self.assertTrue(all(e["expect"]["verdict"] == "illegal"
                            and e["expect"]["primary_code"] == "NOVA-A001"
                            for e in manifest["entries"]))
        errors, _ = dg.verify_generated(self.root, self.out)
        self.assertEqual(errors, [])

    def test_disguised_tree_excluded_from_source_corpus(self):
        self._gen()
        self.assertTrue(list((self.out).rglob("*.nova")))
        manifest, goldens = build_manifest(self.root)
        ids = {e["id"] for e in manifest["entries"]}
        self.assertEqual(ids, {"text_ok", "slice_panics", "alloc_bad"})
        for rel, data in goldens.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        (self.root / "conformance/manifest.json").write_bytes(
            manifest_bytes(manifest))
        self.assertEqual(verify_manifest(self.root, manifest), [])


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_root(self.tmp.name)
        self.out = self.root / "conformance/disguised"

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = dg.main(argv)
        return rc, buf.getvalue()

    def test_cli_generate_json_and_verify(self):
        rc, out = self._run(["--root", str(self.root), "--out", str(self.out),
                             "--json"])
        self.assertEqual(rc, 0, out)
        payload = json.loads(out)
        self.assertEqual(payload["report"]["emitted"],
                         2 * len(dg.DEFAULT_VARIANTS))
        rc, out = self._run(["--root", str(self.root), "--out", str(self.out),
                             "--verify"])
        self.assertEqual(rc, 0, out)
        self.assertIn("signature=unsigned", out)

    def test_cli_verify_tamper_exit1(self):
        rc, _ = self._run(["--root", str(self.root), "--out", str(self.out)])
        self.assertEqual(rc, 0)
        victim = self.out / "legal/text_ok--comments.nova"
        victim.write_bytes(victim.read_bytes() + b"// tamper\n")
        rc, out = self._run(["--root", str(self.root), "--out", str(self.out),
                             "--verify"])
        self.assertEqual(rc, 1, out)

    def test_cli_dry_run_writes_nothing(self):
        rc, out = self._run(["--root", str(self.root), "--out", str(self.out),
                             "--dry-run"])
        self.assertEqual(rc, 0, out)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
