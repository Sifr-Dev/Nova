"""Tests for tools/package_release.py: stdlib unittest, no third-party deps.

Run:  python3 -m unittest tests.test_package_release
      PYTHONPATH=src python3 -m unittest discover -s tests
"""
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "package_release.py"

_spec = importlib.util.spec_from_file_location("package_release", TOOL)
pr = importlib.util.module_from_spec(_spec)
sys.modules["package_release"] = pr  # dataclasses look the module up by name
_spec.loader.exec_module(pr)

# Files the fixture build must include (repo-relative posix paths).
INCLUDED_FILES = {
    "README.md",
    "bench/bench.py",
    "bench/core.py",            # not a core dump
    "conformance/fixture.nova",
    "docs/doc.md",
    "examples/ex.nova",
    "proofs/proof.txt",
    "spec/spec.md",
    "src/main.py",
    "stdlib/core.md",           # not a core dump (see is_excluded)
    "stdlib/core.nova",
    "tests/test_dummy.py",
    "tools/tool.py",
}

# Files the fixture build must exclude, with the reason.
EXCLUDED_FILES = {
    "spec/target/junk.txt",                     # target/
    "src/lexer/target/debug/out.bin",           # nested target/
    "tools/__pycache__/tool.cpython-311.pyc",   # __pycache__/
    "tests/__pycache__/test_dummy.pyc",         # __pycache__/
    "docs/.git/config",                         # .git/
    "src/dist/junk.txt",                        # nested dist/
    "spec/secret.key",                          # *.key
    "src/private.key",                          # *.key
    "bench/core.12345",                         # core.<pid>
    "bench/core",                               # core dump
    "examples/core.999",                        # core.<pid>
}


def make_root(base: Path) -> Path:
    files = {
        "README.md": "# Nova fixture\n",
        "spec/spec.md": "# Spec\n",
        "src/main.py": "print('main')\n",
        "tools/tool.py": "#!/usr/bin/env python3\nprint('tool')\n",
        "tests/test_dummy.py": "# dummy\n",
        "conformance/fixture.nova": "fn main() {}\n",
        "examples/ex.nova": "fn ex() {}\n",
        "docs/doc.md": "# Doc\n",
        "stdlib/core.md": "# Core signatures (not a core dump)\n",
        "stdlib/core.nova": "pub fn core() {}\n",
        "proofs/proof.txt": "proof\n",
        "bench/bench.py": "# bench\n",
        "bench/core.py": "# named core, but a .py source file\n",
    }
    for rel, text in files.items():
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for rel in EXCLUDED_FILES:
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("junk\n", encoding="utf-8")
    # An empty directory that must survive as a directory entry.
    (base / "examples" / "empty").mkdir()
    # One executable script (mode preserved as 0755) and one 0600 file
    # (mode normalised to 0644) to pin the mode rules.
    os.chmod(base / "tools" / "tool.py", 0o755)
    os.chmod(base / "README.md", 0o600)
    return base


def tar_names(out: Path) -> list[str]:
    with tarfile.open(out, "r:gz") as tf:
        return [m.name.rstrip("/") for m in tf.getmembers()]


def read_manifest(out: Path) -> dict:
    with tarfile.open(out, "r:gz") as tf:
        member = tf.getmember("manifest.json")
        return json.loads(tf.extractfile(member).read().decode("utf-8"))


class Fixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.root = make_root(self.base / "root")
        self.out = self.base / "out" / "nova-release.tar.gz"

    def tearDown(self):
        self._tmp.cleanup()

    def build(self, out=None, include=pr.DEFAULT_INCLUDE):
        return pr.build_package(self.root, out or self.out, include)


class TestIsExcluded(unittest.TestCase):
    def test_excluded_patterns(self):
        for rel in (
            "src/lexer/target/debug/out.bin",
            "tools/__pycache__/x.pyc",
            "tests/__pycache__/x.pyc",
            "spec/.git/config",
            "src/dist/junk.txt",
            "dist/nova-release.tar.gz",
            "spec/secret.key",
            "src/deep/nested.key",
            "bench/core.12345",
            "src/s0seed/core.774481",
            "bench/core",
        ):
            self.assertTrue(pr.is_excluded(rel), rel)

    def test_not_excluded(self):
        for rel in (
            "stdlib/core.md",       # legit source, not a core dump
            "stdlib/core.nova",
            "bench/core.py",
            "src/keynotes.md",
            "spec/targets.md",
            "docs/distro.md",
            "README.md",
            "conformance/legal/basic.nova",
        ):
            self.assertFalse(pr.is_excluded(rel), rel)


class TestCollect(Fixture):
    def test_included_and_excluded_sets(self):
        entries = {e.arcname: e for e in pr.collect_entries(self.root)}
        files = {name for name, e in entries.items() if e.kind == "file"}
        self.assertEqual(files, INCLUDED_FILES)
        for rel in EXCLUDED_FILES:
            self.assertNotIn(rel, entries)
        # Directory entries exist for every included directory,
        # including the empty one.
        for dirname in ("spec", "src", "src/lexer", "tools", "tests",
                        "conformance", "examples", "examples/empty",
                        "docs", "stdlib", "proofs", "bench"):
            self.assertEqual(entries[dirname].kind, "dir", dirname)
        # Excluded directories produce no entries at all.
        for dirname in ("spec/target", "src/dist", "docs/.git",
                        "tools/__pycache__"):
            self.assertNotIn(dirname, entries)

    def test_collect_is_sorted_and_hashes_match_source(self):
        entries = pr.collect_entries(self.root)
        names = [e.arcname for e in entries]
        self.assertEqual(names, sorted(names))
        for e in entries:
            if e.kind == "file":
                data = (self.root / e.arcname).read_bytes()
                self.assertEqual(e.size, len(data), e.arcname)
                self.assertEqual(
                    e.sha256, hashlib.sha256(data).hexdigest(), e.arcname)


class TestBuild(Fixture):
    def test_double_build_byte_identical(self):
        first = self.build()
        first_bytes = self.out.read_bytes()
        # Change only source mtimes: output must not notice.
        for path in self.root.rglob("*"):
            if path.is_file():
                os.utime(path, (123456789, 123456789))
        other = self.base / "elsewhere" / "second.tar.gz"
        second = self.build(out=other)
        self.assertEqual(first_bytes, other.read_bytes())
        self.assertEqual(first.sha256, second.sha256)
        self.assertEqual(first.size, second.size)
        # Rebuilding onto the same path is identical too.
        third = self.build()
        self.assertEqual(first_bytes, self.out.read_bytes())
        self.assertEqual(first.sha256, third.sha256)

    def test_sorted_entries_and_fixed_metadata(self):
        self.build()
        raw = self.out.read_bytes()
        # Gzip header: magic/method, MTIME field (bytes 4..8) is zero.
        self.assertEqual(raw[:3], b"\x1f\x8b\x08")
        self.assertEqual(raw[4:8], b"\x00\x00\x00\x00")
        with tarfile.open(self.out, "r:gz") as tf:
            members = tf.getmembers()
        names = [m.name.rstrip("/") for m in members]
        self.assertEqual(names, sorted(names))
        self.assertIn("manifest.json", names)
        for m in members:
            self.assertEqual(m.mtime, 0, m.name)
            self.assertEqual(m.uid, 0, m.name)
            self.assertEqual(m.gid, 0, m.name)
            self.assertEqual(m.uname, "", m.name)
            self.assertEqual(m.gname, "", m.name)
        by_name = {m.name.rstrip("/"): m for m in members}
        # Mode normalisation: dirs and executable scripts 0755, other
        # files 0644 (README.md was chmod 0600 in the fixture).
        self.assertEqual(by_name["tools"].mode, 0o755)
        self.assertEqual(by_name["tools/tool.py"].mode, 0o755)
        self.assertEqual(by_name["README.md"].mode, 0o644)
        self.assertEqual(by_name["spec/spec.md"].mode, 0o644)

    def test_manifest_inside_with_sha256_per_file(self):
        result = self.build()
        manifest = read_manifest(self.out)
        self.assertEqual(manifest["format"], pr.MANIFEST_FORMAT)
        listed = manifest["files"]
        paths = [f["path"] for f in listed]
        self.assertEqual(paths, sorted(paths))
        self.assertEqual(set(paths), INCLUDED_FILES)
        by_path = {f["path"]: f for f in listed}
        for rel in INCLUDED_FILES:
            data = (self.root / rel).read_bytes()
            self.assertEqual(by_path[rel]["sha256"],
                             hashlib.sha256(data).hexdigest(), rel)
            self.assertEqual(by_path[rel]["size"], len(data), rel)
        # Manifest lists itself nowhere and matches the result object.
        self.assertNotIn("manifest.json", by_path)
        self.assertEqual(result.file_count, len(INCLUDED_FILES))
        self.assertEqual(result.manifest, manifest)
        # Extracted bytes equal source bytes.
        with tarfile.open(self.out, "r:gz") as tf:
            for rel in INCLUDED_FILES:
                data = tf.extractfile(rel).read()
                self.assertEqual(data, (self.root / rel).read_bytes(), rel)

    def test_exclusions_and_includes_in_archive(self):
        self.build()
        names = tar_names(self.out)
        for rel in EXCLUDED_FILES:
            self.assertNotIn(rel, names)
        for name in names:
            parts = set(name.split("/"))
            self.assertFalse(
                parts & {"target", "__pycache__", ".git", "dist"}, name)
            self.assertFalse(name.endswith(".key"), name)
        for top in ("spec/", "src/", "tools/", "tests/", "conformance/",
                    "examples/", "docs/", "stdlib/", "proofs/", "bench/"):
            self.assertTrue(
                any(n.startswith(top) for n in names), top)
        self.assertIn("README.md", names)

    def test_output_inside_tree_is_not_packed(self):
        stale = self.root / "tools" / "stale.tar.gz"
        stale.write_bytes(b"previous build\n")
        result = pr.build_package(self.root, stale)
        self.assertNotIn("tools/stale.tar.gz", tar_names(stale))
        self.assertEqual(stale.read_bytes()[:3], b"\x1f\x8b\x08")
        self.assertGreater(result.size, 0)

    def test_custom_include_and_readme_alias(self):
        result = self.build(include=("docs", "README"))
        names = tar_names(self.out)
        self.assertEqual(
            sorted(n for n in names if not n.endswith(".json")
                   and n in INCLUDED_FILES),
            ["README.md", "docs/doc.md"])
        self.assertEqual(result.file_count, 2)

    def test_missing_include_raises(self):
        with self.assertRaises(FileNotFoundError):
            self.build(include=("no-such-dir",))

    def test_missing_root_raises(self):
        with self.assertRaises(FileNotFoundError):
            pr.build_package(self.base / "no-such-root", self.out)


class TestRepoBuild(unittest.TestCase):
    def test_real_repo_builds_deterministically(self):
        with tempfile.TemporaryDirectory() as tmp:
            out1 = Path(tmp) / "one.tar.gz"
            out2 = Path(tmp) / "two.tar.gz"
            r1 = pr.build_package(ROOT, out1)
            r2 = pr.build_package(ROOT, out2)
            self.assertEqual(r1.sha256, r2.sha256)
            self.assertEqual(out1.read_bytes(), out2.read_bytes())
            self.assertGreater(r1.file_count, 100)

            manifest = read_manifest(out1)
            by_path = {f["path"]: f for f in manifest["files"]}
            self.assertEqual(len(by_path), r1.file_count)
            # No excluded path is packed; every manifest hash matches
            # the source file on disk.
            for rel, info in by_path.items():
                self.assertFalse(pr.is_excluded(rel), rel)
                data = (ROOT / rel).read_bytes()
                self.assertEqual(
                    info["sha256"], hashlib.sha256(data).hexdigest(), rel)
                self.assertEqual(info["size"], len(data), rel)
            for present in ("README.md", "spec/SPEC-0001.md",
                            "spec/GRAMMAR.md", "tools/build_site.py",
                            "tools/package_release.py",
                            "tests/test_build_site.py",
                            "tests/test_package_release.py",
                            "conformance/manifest.json",
                            "examples/first10/01-result-propagation.nova",
                            "docs/NVIF.md", "stdlib/core.md",
                            "stdlib/core.nova",
                            "proofs/INDEX.md", "bench/README.md"):
                self.assertIn(present, by_path)
            with tarfile.open(out1, "r:gz") as tf:
                for m in tf.getmembers():
                    self.assertEqual((m.mtime, m.uid, m.gid), (0, 0, 0),
                                     m.name)


class TestCli(Fixture):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(TOOL), *args],
            capture_output=True, text=True, cwd=self.root, timeout=120)

    def test_cli_text_report(self):
        r = self.run_cli("--root", str(self.root), "--out", str(self.out))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"files={len(INCLUDED_FILES)}", r.stdout)
        self.assertIn("manifest=manifest.json", r.stdout)
        self.assertIn("ok=yes", r.stdout)
        digest = hashlib.sha256(self.out.read_bytes()).hexdigest()
        self.assertIn(f"sha256={digest}", r.stdout)
        self.assertIn(f"bytes={self.out.stat().st_size}", r.stdout)

    def test_cli_json_report(self):
        r = self.run_cli("--root", str(self.root), "--out", str(self.out),
                         "--json")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        payload = json.loads(r.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["file_count"], len(INCLUDED_FILES))
        self.assertEqual(payload["size"], self.out.stat().st_size)
        self.assertEqual(payload["sha256"],
                         hashlib.sha256(self.out.read_bytes()).hexdigest())
        self.assertEqual({f["path"] for f in payload["files"]},
                         INCLUDED_FILES)

    def test_cli_default_out_under_dist(self):
        r = self.run_cli("--root", str(self.root))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        default = self.root / "dist" / "nova-release.tar.gz"
        self.assertTrue(default.is_file())
        self.assertNotIn("dist", tar_names(default))

    def test_cli_missing_include_exit_4(self):
        r = self.run_cli("--root", str(self.root), "--out", str(self.out),
                         "--include", "no-such-dir")
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertIn("no-such-dir", r.stderr)

    def test_cli_double_build_byte_identical(self):
        out2 = self.base / "second.tar.gz"
        r1 = self.run_cli("--root", str(self.root), "--out", str(self.out))
        r2 = self.run_cli("--root", str(self.root), "--out", str(out2))
        self.assertEqual((r1.returncode, r2.returncode), (0, 0),
                         r1.stderr + r2.stderr)
        self.assertEqual(self.out.read_bytes(), out2.read_bytes())


if __name__ == "__main__":
    unittest.main()
