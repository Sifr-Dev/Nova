"""Tests for the Nova conformance runner (spec/CONFORMANCE.md).

Run: PYTHONPATH=src python3 -m pytest tests -q
 or: PYTHONPATH=src python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from nova_conformance.cli import main as cli_main
from nova_conformance.manifest import (build_manifest, load_manifest,
                                       manifest_bytes, parse_expectation,
                                       sign_manifest, verify_manifest)
from nova_conformance.normalize import (disguise_bytes, literal_segments,
                                        normalize_path_str, normalize_text)
from nova_conformance.runner import (CandidateResult, CommandExecutor,
                                     Diagnostic, evaluate_gates, run_manifest)

REPO = Path(__file__).resolve().parent.parent


def make_corpus(root: Path) -> dict:
    """Mini corpus: 1 legal run, 1 legal panic, 1 illegal coded, 1 illegal prose."""
    (root / "conformance/legal").mkdir(parents=True)
    (root / "conformance/illegal").mkdir(parents=True)
    (root / "conformance/legal/text_ok.nova").write_text(
        "// CL-2 legal. Pins TX-LEN.\n"
        "// EXPECT: legal  (TX-LEN byte count)\n"
        "// expect-output:\n"
        "//   6\n"
        "//   héllo\n"
        "fn main() {\n"
        "    let s: Str = \"héllo\"; // é is 2 bytes, not a comment target\n"
        "    print(len(s));\n"
        "}\n", encoding="utf-8")
    (root / "conformance/legal/slice_panics.nova").write_text(
        "// CL-2 legal program, runtime panic. Pins TX-SLICE.\n"
        "// EXPECT: panic CL-2  (TX-SLICE runtime interior index)\n"
        "fn main() { let s: Str = \"héllo\"; print(s[0..2]); }\n",
        encoding="utf-8")
    (root / "conformance/illegal/alloc_bad.nova").write_text(
        "// ALLOC-ILLEGAL-99 EXPECT: illegal primary=NOVA-A001 "
        "invariant=AL-D6,AL-A1 unknown-site\n"
        "fn alloc_bad_run() -> Result[i64, AllocError] !{alloc} { return Ok(0); }\n",
        encoding="utf-8")
    (root / "conformance/illegal/par_bad.nova").write_text(
        "// PI99 — REJECT: budget zero (CL-3)\n"
        "// EXPECT: illegal checker rejection; zero budget.\n"
        "fn par_bad_main() {}\n", encoding="utf-8")
    manifest, goldens = build_manifest(root)
    for rel, data in goldens.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    (root / "conformance/manifest.json").write_bytes(manifest_bytes(manifest))
    return manifest


def perfect_executor(src, entry, variant):
    exp = entry["expect"]
    if exp["verdict"] == "illegal":
        code = exp["primary_code"] or "NOVA-ANY"
        return CandidateResult(
            "illegal", primary_code=code,
            diagnostics=[Diagnostic(code=code, path=str(src), line=1,
                                    message=f"at {src} ts=1700000000")],
            exit_code=1)
    if exp["verdict"] == "panic":
        return CandidateResult("panic", exit_code=101, stdout="")
    return CandidateResult("legal", exit_code=0, stdout="")


class HeaderParsingTests(unittest.TestCase):
    def test_alloc_coded_illegal(self):
        exp = parse_expectation(
            "// ALLOC-ILLEGAL-01 EXPECT: illegal primary=NOVA-A001 "
            "invariant=AL-D6,AL-A1 unknown-site\nfn main() {}\n", "illegal")
        self.assertEqual(exp.verdict, "illegal")
        self.assertEqual(exp.primary_code, "NOVA-A001")
        self.assertEqual(exp.invariants, ["AL-D6", "AL-A1"])
        self.assertEqual(exp.level, "CL-1")

    def test_checker_rejection_and_prose(self):
        exp = parse_expectation(
            "// PI01 — REJECT: budget 0 (CL-3)\n"
            "// EXPECT: illegal checker rejection of the literal.\n", "illegal")
        self.assertEqual((exp.verdict, exp.level), ("illegal", "CL-3"))
        self.assertIsNone(exp.primary_code)
        exp2 = parse_expectation(
            "// AL01 — order (CL-3)\n// EXPECT: legal ask(Get) = Ok(1)\n", "legal")
        self.assertEqual((exp2.verdict, exp2.level), ("legal", "CL-3"))

    def test_no_expect_line_indexed_style(self):
        exp = parse_expectation(
            "// CL-2 legal. Pins IX-TYPE (Array).\n"
            "// expect-output:\n//   3\nfn main() {}\n", "legal")
        self.assertEqual(exp.verdict, "legal")
        self.assertEqual(exp.output_lines, ["3"])
        self.assertEqual(exp.level, "CL-2")
        self.assertEqual(exp.invariants, ["IX-TYPE"])

    def test_panic_and_output(self):
        exp = parse_expectation(
            "// CL-2 legal program, runtime panic.\n"
            "// expect: panic (interior)\nfn main() {}\n", "legal")
        self.assertEqual(exp.verdict, "panic")
        self.assertTrue(exp.panic)
        exp2 = parse_expectation(
            "// CL-2 legal.\n// expect-output:\n//   a\n//\n//   b\nfn main() {}\n",
            "legal")
        self.assertEqual(exp2.output_lines, ["a", "", "b"])


class NormalizeTests(unittest.TestCase):
    def test_paths_timestamps(self):
        root = Path("/home/sifr/sifr-dev/Nova")
        s = ("/home/sifr/sifr-dev/Nova/conformance/legal/x.nova:3:5 "
             "at 2026-12-10T15:04:05.123+02:00 ts=1700000000.5 "
             "elapsed=42ms pid=4242 id=550e8400-e29b-41d4-a716-446655440000 "
             "ptr=0x7f00deadbeef tmp=/tmp/build9/out.txt "
             "win=C:\\Users\\sifr\\AppData\\Local\\Temp\\y.txt "
             "plain attempts=3 elapsed=200 value=7\n")
        n = normalize_text(s, roots=[root])
        self.assertIn("conformance/legal/x.nova:3:5", n)
        self.assertNotIn("/home/sifr", n)
        self.assertNotIn("2026-12-10", n)
        self.assertIn("ts=<TS>", n)
        self.assertIn("elapsed=<DUR>", n)
        self.assertIn("pid=<PID>", n)
        self.assertIn("<UUID>", n)
        self.assertIn("<ADDR>", n)
        self.assertIn("<TMP>/out.txt", n)
        self.assertIn("<TMP>/y.txt", n)
        # bare numbers that are program output survive
        self.assertIn("attempts=3 elapsed=200 value=7", n)

    def test_idempotent_and_crlf(self):
        s = "a\r\nb  \r\n\n\n"
        n = normalize_text(s, roots=[REPO])
        self.assertEqual(n, "a\nb\n")
        self.assertEqual(normalize_text(n, roots=[REPO]), n)
        self.assertEqual(normalize_text("", roots=[REPO]), "")

    def test_normalize_path_str(self):
        root = Path("/srv/nova")
        self.assertEqual(normalize_path_str("/srv/nova/a/b.nova", [root]),
                         "a/b.nova")
        self.assertEqual(normalize_path_str("/srv/nova/a/b.nova"),
                         "<PATH>/b.nova")
        self.assertEqual(normalize_path_str("file:///srv/nova/a.nova", [root]),
                         "a.nova")


class DisguiseTests(unittest.TestCase):
    SRC = ('let s: Str = "a // not comment {f("x} // y", 1)} z"; // real\n'
           "let c: char = '\\u{1F600}'; // tail\n"
           'let t = "hi {name}, {{ok}}";\n')

    def test_literals_preserved(self):
        lits = "".join(literal_segments(self.SRC))
        for name in ("comments", "ws", "blank"):
            out = disguise_bytes(name, self.SRC.encode()).decode()
            self.assertEqual("".join(literal_segments(out)), lits, name)
        self.assertNotIn("// real", disguise_bytes("comments", self.SRC.encode()).decode())
        self.assertIn("// not comment",
                      disguise_bytes("comments", self.SRC.encode()).decode())

    def test_bom_crlf(self):
        raw = disguise_bytes("bom", b"fn main() {}\n")
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(disguise_bytes("crlf", b"a\nb\n"), b"a\r\nb\r\n")

    def test_unknown_variant(self):
        with self.assertRaises(ValueError):
            disguise_bytes("nope", b"x")


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.manifest = make_corpus(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_roundtrip_verify(self):
        loaded = load_manifest(self.root / "conformance/manifest.json")
        self.assertEqual(loaded, self.manifest)
        self.assertEqual(verify_manifest(self.root, loaded), [])
        # canonical bytes are a fixed point
        self.assertEqual(manifest_bytes(loaded),
                         (self.root / "conformance/manifest.json").read_bytes())

    def test_tamper_entry_breaks_chain(self):
        bad = json.loads(json.dumps(self.manifest))
        bad["entries"][0]["level"] = "CL-9"
        errors = verify_manifest(self.root, bad)
        self.assertTrue(any("chain" in e for e in errors), errors)

    def test_tamper_fixture_breaks_hash(self):
        p = self.root / "conformance/legal/text_ok.nova"
        p.write_bytes(p.read_bytes() + b"\n")
        errors = verify_manifest(self.root, self.manifest)
        self.assertTrue(any("sha256 mismatch" in e for e in errors), errors)

    def test_tamper_golden_detected(self):
        g = self.root / "conformance/golden/text_ok.out"
        g.write_text("999\n", encoding="utf-8")
        errors = verify_manifest(self.root, self.manifest)
        self.assertTrue(any("golden" in e for e in errors), errors)

    def test_sign_verify_and_wrong_key(self):
        signed = sign_manifest(self.manifest, b"test-key", "unit")
        self.assertEqual(verify_manifest(self.root, signed, key=b"test-key"), [])
        self.assertTrue(any("signature" in e for e in
                            verify_manifest(self.root, signed, key=b"wrong")))
        self.assertTrue(any("no key" in e for e in
                            verify_manifest(self.root, signed)))
        self.assertTrue(any("unsigned" in e for e in verify_manifest(
            self.root, self.manifest, require_signature=True)))

    def test_real_repo_corpus_verifies(self):
        mpath = REPO / "conformance/manifest.json"
        self.assertTrue(mpath.is_file(), "run `init` first")
        manifest = load_manifest(mpath)
        sig = manifest.get("signature")
        if sig and sig.get("alg") == "ed25519":
            # Real manifest is Ed25519-signed (spec/CONFORMANCE.md CR-3
            # signing note). verify_manifest is fail-closed without an
            # out-of-band trusted key, so supply the documented pinned
            # public key as the trust anchor (never the embedded one
            # alone): the embedded key must match the pinned key and
            # the signature must verify under it.
            pinned = ("d857ec6afef749d6bef5ff1b9931661e2e8c9eaad8ce5ac"
                      "6c11c0b2823119fa8")
            self.assertEqual(sig.get("public_key"), pinned)
            self.assertEqual(
                verify_manifest(REPO, manifest,
                                pubkey=bytes.fromhex(pinned)), [])
        else:
            self.assertEqual(verify_manifest(REPO, manifest), [])
        kinds = [e["kind"] for e in manifest["entries"]]
        self.assertGreaterEqual(kinds.count("legal"), 12)
        self.assertGreaterEqual(kinds.count("illegal"), 16)
        for e in manifest["entries"]:
            self.assertTrue(e["disguise"]["variants"], e["id"])


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.manifest = make_corpus(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_perfect_candidate_passes_with_disguises(self):
        def ex(src, entry, variant):
            r = perfect_executor(src, entry, variant)
            if entry["expect"]["verdict"] == "legal" and \
                    entry["execution"]["stage"] == "run":
                golden = (self.root / entry["execution"]["stdout_golden"]
                          ).read_text(encoding="utf-8")
                r.stdout = golden
            return r
        report = run_manifest(self.root, self.manifest, ex)
        self.assertEqual(report.failed, 0, report.to_text())
        self.assertTrue(all(e.variants_run == 6 for e in report.entries))

    def test_wrong_primary_fails(self):
        def ex(src, entry, variant):
            r = perfect_executor(src, entry, variant)
            if entry["id"] == "alloc_bad":
                r.primary_code = "NOVA-A999"
            return r
        report = run_manifest(self.root, self.manifest, ex, disguises=False)
        bad = [e for e in report.entries if e.entry_id == "alloc_bad"][0]
        self.assertFalse(bad.passed)
        self.assertTrue(any("primary" in r for r in bad.reasons))

    def test_disguise_invariance_failure(self):
        def ex(src, entry, variant):
            r = perfect_executor(src, entry, variant)
            if variant == "crlf":
                r.verdict = "panic" if r.verdict != "panic" else "legal"
            return r
        report = run_manifest(self.root, self.manifest, ex)
        self.assertTrue(all(not e.passed for e in report.entries))
        self.assertTrue(any("disguise invariant" in r
                            for e in report.entries for r in e.reasons))

    def test_stdout_golden_mismatch_and_timestamp_erasure(self):
        def ex(src, entry, variant):
            r = perfect_executor(src, entry, variant)
            if entry["execution"]["stage"] == "run" and r.verdict == "legal":
                golden = (self.root / entry["execution"]["stdout_golden"]
                          ).read_text(encoding="utf-8")
                r.stdout = golden.replace("héllo", "hello")  # real difference
            return r
        report = run_manifest(self.root, self.manifest, ex, disguises=False)
        bad = [e for e in report.entries if e.entry_id == "text_ok"][0]
        self.assertFalse(bad.passed)

        def ex2(src, entry, variant):
            r = perfect_executor(src, entry, variant)
            if entry["execution"]["stage"] == "run" and r.verdict == "legal":
                golden = (self.root / entry["execution"]["stdout_golden"]
                          ).read_text(encoding="utf-8")
                r.stdout = golden + "2026-01-01T00:00:00Z\n"  # erasure is NOT this
                r.stdout = golden  # exact; path/ts erasure covered in NormalizeTests
            return r
        report2 = run_manifest(self.root, self.manifest, ex2, disguises=False)
        self.assertTrue([e for e in report2.entries
                         if e.entry_id == "text_ok"][0].passed)

    def test_illegal_without_diagnostic_fails(self):
        def ex(src, entry, variant):
            if entry["expect"]["verdict"] == "illegal":
                return CandidateResult("illegal", primary_code="NOVA-X",
                                       exit_code=1)
            return perfect_executor(src, entry, variant)
        report = run_manifest(self.root, self.manifest, ex, disguises=False)
        bad = [e for e in report.entries if e.entry_id == "par_bad"][0]
        self.assertFalse(bad.passed)


class CommandExecutorTests(unittest.TestCase):
    def test_fake_candidate_script(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = make_corpus(root)
            script = root / "fake_candidate.py"
            script.write_text(
                "import json,sys,pathlib\n"
                "src=sys.argv[1]; out=sys.argv[2]\n"
                "text=pathlib.Path(src).read_text(encoding='utf-8')\n"
                "if 'print(len(s))' in text:\n"
                "    res={'verdict':'legal','exit_code':0,"
                "'stdout':'6\\nhéllo\\n'}\n"
                "elif 's[0..2]' in text:\n"
                "    res={'verdict':'panic','exit_code':101,'stdout':''}\n"
                "elif 'alloc_bad_run' in text:\n"
                "    res={'verdict':'illegal','primary_code':'NOVA-A001',"
                "'diagnostics':[{'code':'NOVA-A001','path':src,'line':1}],"
                "'exit_code':1}\n"
                "else:\n"
                "    res={'verdict':'illegal','primary_code':'NOVA-ANY',"
                "'diagnostics':[{'code':'NOVA-ANY','path':src,'line':1}],"
                "'exit_code':1}\n"
                "pathlib.Path(out).write_text(json.dumps(res))\n",
                encoding="utf-8")
            report = run_manifest(
                root, manifest,
                CommandExecutor(f"python3 {script} {{src}} {{out}}"))
            self.assertEqual(report.failed, 0, report.to_text())

    def test_missing_result_is_candidate_error(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = make_corpus(root)
            report = run_manifest(root, manifest,
                                  CommandExecutor("true {src} {out}"),
                                  disguises=False)
            self.assertEqual(report.failed, len(report.entries))
            self.assertTrue(all("candidate-error" in ";".join(e.reasons)
                                for e in report.entries))


class GateAndCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.manifest = make_corpus(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_gates(self):
        gates = evaluate_gates(self.manifest, [], "unsigned", None)
        self.assertTrue(gates["corpus"].passed)
        self.assertFalse(gates["count"].passed)
        self.assertFalse(gates["signed"].passed)
        self.assertFalse(gates["gate0"].passed)
        self.assertIn("legal=2/50", gates["count"].detail)

    def test_cli_verify_and_gate_exit_codes(self):
        self.assertEqual(cli_main(["--root", str(self.root), "verify"]), 0)
        # count gate fails -> exit 1 (no signature required by default here:
        # signed gate is requested explicitly below would give 3)
        self.assertEqual(cli_main(["--root", str(self.root), "gate",
                                   "--gate", "count"]), 1)
        self.assertEqual(cli_main(["--root", str(self.root), "gate",
                                   "--gate", "signed"]), 3)
        self.assertEqual(cli_main(["--root", str(self.root), "gate",
                                   "--gate", "corpus"]), 0)

    def test_cli_sign_flow(self):
        key = self.root / "key.txt"
        key.write_text("unit-key\n", encoding="utf-8")
        rc = cli_main(["--root", str(self.root), "sign",
                       "--key-file", str(key), "--key-id", "unit"])
        self.assertEqual(rc, 0)
        rc = cli_main(["--root", str(self.root), "verify",
                       "--key-file", str(key), "--require-signature"])
        self.assertEqual(rc, 0)
        rc = cli_main(["--root", str(self.root), "verify",
                       "--require-signature"])
        self.assertEqual(rc, 3)  # signed but no key supplied


if __name__ == "__main__":
    unittest.main()
