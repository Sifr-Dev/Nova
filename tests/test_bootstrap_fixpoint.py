"""bootstrap_fixpoint tests: fake deterministic compiler in a tmp tree.

Run:  python3 -m unittest tests.test_bootstrap_fixpoint
  or: python3 -m unittest discover -s tests
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "bootstrap_fixpoint.py"

_spec = importlib.util.spec_from_file_location("bootstrap_fixpoint", TOOL)
bf = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = bf  # dataclasses need the registered module
_spec.loader.exec_module(bf)

# Fake compiler contract: `<compiler> -o <out> <src...>`, and the
# output must itself be an executable compiler (like a real S1).  The
# deterministic fake emits its own script text plus a marker line
# carrying sha256(concatenated sources), truncating any marker from a
# previous generation first -- so S1, S2 and S3 are byte-identical
# (the fixpoint the driver must PASS) while still depending on src(S1).
FAKE_MARKER = b"\n# bootstrap-fixpoint-fake-src:"
DETERMINISTIC_COMPILER = """#!/usr/bin/env python3
import hashlib
import sys
from pathlib import Path

args = sys.argv[1:]
out = Path(args[args.index("-o") + 1])
srcs = [a for i, a in enumerate(args) if a != "-o" and i != args.index("-o") + 1]
h = hashlib.sha256(b"".join(Path(s).read_bytes() for s in srcs))
base = Path(__file__).read_bytes().split(b"\\n# bootstrap-fixpoint-fake-src:")[0]
out.write_bytes(base + b"\\n# bootstrap-fixpoint-fake-src:" + h.hexdigest().encode() + b"\\n")
out.chmod(0o755)
"""

# Self-referential fake: appends a source-tag comment to its own bytes
# WITHOUT truncating the previous tag, so every generation grows and
# differs from the previous one (S1 != S2 != S3), yet stays executable.
DIVERGENT_COMPILER = """#!/usr/bin/env python3
import hashlib
import sys
from pathlib import Path

args = sys.argv[1:]
out = Path(args[args.index("-o") + 1])
srcs = [a for i, a in enumerate(args) if a != "-o" and i != args.index("-o") + 1]
h = hashlib.sha256(b"".join(Path(s).read_bytes() for s in srcs))
data = Path(__file__).read_bytes() + b"\\n# gen-src:" + h.hexdigest().encode() + b"\\n"
out.write_bytes(data)
out.chmod(0o755)
"""

FAILING_COMPILER = """#!/usr/bin/env python3
import sys

print("boom: fake compiler refusing", file=sys.stderr)
raise SystemExit(3)
"""

SILENT_COMPILER = """#!/usr/bin/env python3
import sys

raise SystemExit(0)  # exits 0 but writes no -o output at all
"""


def _run_main(argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = bf.main(argv)
    return rc, buf.getvalue()


def _write_executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


class BootstrapFixpointTests(unittest.TestCase):
    def _tree(self, td: str, compiler_body: str = DETERMINISTIC_COMPILER):
        """Tmp repo: src/oracle (O0) + fake S0 + two src(S1) files."""
        root = Path(td)
        (root / "src" / "oracle").mkdir(parents=True)
        s0 = _write_executable(root / "fake_s0", compiler_body)
        src_a = root / "prog_a.nova"
        src_b = root / "prog_b.nova"
        src_a.write_bytes(b"pub fn main() !{} { 1 }\n")
        src_b.write_bytes(b"// second S1 source file\n")
        return root, s0, src_a, src_b

    # ---- NOT-READY reports -------------------------------------------

    def test_empty_tree_is_not_ready_listing_all_stages(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rc, out = _run_main(["--root", td])
            self.assertEqual(rc, bf.EXIT_NOT_READY, out)
            self.assertIn("NOT-READY", out)
            for stage in ("O0", "S0", "S1", "S2", "S3"):
                self.assertIn(f"stage {stage}:", out)
            self.assertIn("missing:", out)
            self.assertIn("S0", out)
            self.assertIn("S1-source", out)

    def test_empty_tree_json_shape(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rc, out = _run_main(["--root", td, "--json"])
            self.assertEqual(rc, bf.EXIT_NOT_READY, out)
            report = json.loads(out)
            self.assertEqual(report["verdict"], "NOT-READY")
            self.assertEqual(report["mode"], "orchestrate")
            self.assertEqual(report["hashes"], {})
            self.assertEqual([s["stage"] for s in report["stages"]],
                             ["O0", "S0", "S1", "S2", "S3"])
            missing = {m["stage"] for m in report["missing"]}
            self.assertEqual(missing, {"O0", "S0", "S1-source"})

    def test_missing_source_only_is_not_ready(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, s0, _, _ = self._tree(td)
            rc, out = _run_main(["--root", str(root), "--s0", str(s0)])
            self.assertEqual(rc, bf.EXIT_NOT_READY, out)
            self.assertIn("NOT-READY", out)
            self.assertIn("stage S0: PRESENT", out)
            self.assertIn("stage S1: NOT-BUILT", out)
            self.assertIn("S1-source", out)

    def test_missing_source_file_is_not_ready(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, s0, _, _ = self._tree(td)
            ghost = root / "nope.nova"
            rc, out = _run_main(["--root", str(root), "--s0", str(s0),
                                 "--source", str(ghost)])
            self.assertEqual(rc, bf.EXIT_NOT_READY, out)
            self.assertIn("S1-source", out)
            self.assertIn("MISSING", out)

    def test_non_executable_s0_is_not_ready(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, s0, src_a, _ = self._tree(td)
            s0.chmod(0o644)
            self.assertFalse(stat.S_IXUSR & s0.stat().st_mode)
            rc, out = _run_main(["--root", str(root), "--s0", str(s0),
                                 "--source", str(src_a)])
            self.assertEqual(rc, bf.EXIT_NOT_READY, out)
            self.assertIn("stage S0: NOT-READY", out)
            self.assertIn("not executable", out)

    # ---- Orchestrated fixpoint ---------------------------------------

    def test_deterministic_fake_compiler_reaches_fixpoint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, s0, src_a, src_b = self._tree(td)
            work = root / "fixpoint-out"
            # Sources passed in reverse order: the driver sorts the list.
            rc, out = _run_main([
                "--root", str(root), "--s0", str(s0),
                "--source", str(src_b), "--source", str(src_a),
                "--workdir", str(work), "--json",
            ])
            self.assertEqual(rc, bf.EXIT_FIXPOINT, out)
            report = json.loads(out)
            self.assertEqual(report["verdict"], "FIXPOINT")
            self.assertIsNone(report["first_divergence"])
            hashes = report["hashes"]
            self.assertEqual(len(set(hashes.values())), 1, hashes)
            src_digest = hashlib.sha256(
                src_a.read_bytes() + src_b.read_bytes()).hexdigest()
            expected = hashlib.sha256(
                s0.read_bytes() + FAKE_MARKER + src_digest.encode() + b"\n"
            ).hexdigest()
            self.assertEqual(hashes["S1"], expected)
            self.assertEqual([s["generation"] for s in report["steps"]],
                             ["S1", "S2", "S3"])
            self.assertEqual([s["producer"] for s in report["steps"]],
                             ["S0", "S1", "S2"])
            self.assertEqual([s["returncode"] for s in report["steps"]], [0, 0, 0])
            # Source list sorted before use, per-file hashes recorded.
            self.assertEqual(report["sources"][0]["path"], "prog_a.nova")
            self.assertEqual(report["sources"][0]["sha256"],
                             hashlib.sha256(src_a.read_bytes()).hexdigest())
            self.assertEqual(report["missing"], [])
            for gen in ("s1", "s2", "s3"):
                self.assertTrue((work / gen).is_file())

    def test_orchestration_text_report(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, s0, src_a, _ = self._tree(td)
            rc, out = _run_main([
                "--root", str(root), "--s0", str(s0),
                "--source", str(src_a), "--workdir", str(root / "out"),
            ])
            self.assertEqual(rc, bf.EXIT_FIXPOINT, out)
            self.assertIn("bootstrap-fixpoint: FIXPOINT", out)
            self.assertIn("build S1: producer=S0", out)
            self.assertIn("build S2: producer=S1", out)
            self.assertIn("build S3: producer=S2", out)
            self.assertIn("sha256 S1=", out)
            # O0 is inventoried but explicitly not a fixpoint member.
            self.assertIn("stage O0: PRESENT", out)
            self.assertIn("excluded from the fixpoint", out)
            self.assertIn("does not check", out)  # BS-G4 scope honesty note

    def test_self_referential_compiler_diverges_at_s2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, s0, src_a, _ = self._tree(td, DIVERGENT_COMPILER)
            rc, out = _run_main([
                "--root", str(root), "--s0", str(s0),
                "--source", str(src_a), "--workdir", str(root / "out"),
                "--json",
            ])
            self.assertEqual(rc, bf.EXIT_FAIL, out)
            report = json.loads(out)
            self.assertEqual(report["verdict"], "NO-FIXPOINT")
            self.assertEqual(report["first_divergence"], "S2")
            self.assertNotEqual(report["hashes"]["S1"], report["hashes"]["S2"])

    def test_failing_compiler_is_fail_not_not_ready(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, s0, src_a, _ = self._tree(td, FAILING_COMPILER)
            rc, out = _run_main([
                "--root", str(root), "--s0", str(s0),
                "--source", str(src_a), "--workdir", str(root / "out"),
            ])
            self.assertEqual(rc, bf.EXIT_FAIL, out)
            self.assertIn("FAIL", out)
            self.assertIn("build S1: producer=S0", out)
            self.assertIn("boom: fake compiler refusing", out)
            self.assertIn("stage S2: NOT-BUILT", out)

    def test_silent_compiler_no_output_is_fail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, s0, src_a, _ = self._tree(td, SILENT_COMPILER)
            rc, out = _run_main([
                "--root", str(root), "--s0", str(s0),
                "--source", str(src_a), "--workdir", str(root / "out"),
            ])
            self.assertEqual(rc, bf.EXIT_FAIL, out)
            self.assertIn("FAIL", out)
            self.assertIn("produced no output", out)

    # ---- Prebuilt verify mode ----------------------------------------

    def test_prebuilt_identical_binaries_are_fixpoint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            blob = b"fake-compiler-bytes\n"
            paths = {}
            for name in ("s1", "s2", "s3"):
                p = root / name
                p.write_bytes(blob)
                paths[name] = p
            rc, out = _run_main([
                "--root", td, "--json",
                "--s1", str(paths["s1"]), "--s2", str(paths["s2"]),
                "--s3", str(paths["s3"]),
            ])
            self.assertEqual(rc, bf.EXIT_FIXPOINT, out)
            report = json.loads(out)
            self.assertEqual(report["mode"], "prebuilt")
            self.assertEqual(report["verdict"], "FIXPOINT")
            self.assertEqual(report["hashes"]["S1"],
                             hashlib.sha256(blob).hexdigest())
            self.assertTrue(any("proven" in n for n in report["notes"]))

    def test_prebuilt_partial_flags_are_not_ready(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "s1").write_bytes(b"x")
            (root / "s2").write_bytes(b"x")
            rc, out = _run_main([
                "--root", td, "--s1", str(root / "s1"),
                "--s2", str(root / "s2"),
            ])
            self.assertEqual(rc, bf.EXIT_NOT_READY, out)
            self.assertIn("NOT-READY", out)
            self.assertIn("stage S3: MISSING", out)

    def test_prebuilt_third_generation_divergence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "s1").write_bytes(b"same\n")
            (root / "s2").write_bytes(b"same\n")
            (root / "s3").write_bytes(b"different\n")
            rc, out = _run_main([
                "--root", td, "--json",
                "--s1", str(root / "s1"), "--s2", str(root / "s2"),
                "--s3", str(root / "s3"),
            ])
            self.assertEqual(rc, bf.EXIT_FAIL, out)
            report = json.loads(out)
            self.assertEqual(report["verdict"], "NO-FIXPOINT")
            self.assertEqual(report["first_divergence"], "S3")

    def test_prebuilt_cannot_mix_with_source(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rc, out = _run_main(["--root", td, "--s1", td + "/s1",
                                 "--source", td + "/x.nova"])
            self.assertEqual(rc, bf.EXIT_USAGE, out)

    # ---- CLI / primitives --------------------------------------------

    def test_sha256_file_known_vector(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "abc"
            p.write_bytes(b"abc")
            self.assertEqual(
                bf.sha256_file(p),
                "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")

    def test_cli_subprocess_not_ready(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proc = subprocess.run(
                [sys.executable, str(TOOL), "--root", td],
                capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(proc.returncode, bf.EXIT_NOT_READY, proc.stdout)
            self.assertIn("NOT-READY", proc.stdout)


if __name__ == "__main__":
    unittest.main()
