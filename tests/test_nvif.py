"""Concise NVIF/1 tests: stdlib unittest, no third-party deps.

Run:  python3 -m unittest discover -s tests   (or: pytest tests/test_nvif.py)
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nvif import (BLOB_LIMIT, Builder, NvifError, decode_binary,  # noqa: E402
                  encode_binary, encode_trace, parse_text, verify_path,
                  verify_text, write_bundle)


def fork_trace(value=b"payload"):
    """Genesis -> open app -> fork(a1,b1) -> merge -> close."""
    b = Builder("demo")
    b.data(events=[(100, "start", "boot ok")], seg_id="g")
    o = b.open("app", seg_id="o1")
    a1 = b.data("app", events=[(110, "work", "left"), (120, "blob", value)], seg_id="a1")
    b1 = b.data("app", parents=(o,), events=[(115, "work", "right")], seg_id="b1")
    m = b.data("app", parents=(a1, b1), events=[(130, "join", "done")], seg_id="m1")
    b.close("app", parents=(m,), seg_id="c1")
    return b.build()


def code_of(fn):
    try:
        fn()
    except NvifError as e:
        return e.code
    raise AssertionError("expected NvifError, none raised")


class TestTextAndChain(unittest.TestCase):
    def test_roundtrip_manual_digests(self):
        enc = encode_trace(fork_trace())
        parsed = parse_text(enc.text)
        self.assertEqual(parsed.digest, hashlib.sha256(enc.text).hexdigest())
        # Independent recomputation: header refs + hashlib over raw slices.
        by_id = {}
        for seg in parsed.segments:
            block = enc.text[seg.offset:seg.offset + seg.length]
            expect = hashlib.sha256(
                b"".join(bytes.fromhex(seg.parent_refs[p]) for p in seg.parents)
                + block).hexdigest()
            by_id[seg.id] = expect
            self.assertEqual(expect, seg.digest)
        self.assertEqual(verify_text(enc.text, 1).segments, 6)

    def test_canonical_order_ignores_insertion(self):
        b = Builder("ord")
        b.data(events=[(1, "e", "b")], seg_id="b", parents=())
        b.data(events=[(2, "e", "a")], seg_id="a", parents=())
        text = encode_trace(b.build()).text.decode()
        self.assertLess(text.index("seg a "), text.index("seg b "))

    def test_escaping_roundtrip(self):
        tricky = "sp ace % ✓ / ~ -".encode("utf-8")
        b = Builder("esc")
        b.data(events=[(1, "k", tricky), (2, "k", b""), (3, "k", b"blob:x")])
        enc = encode_trace(b.build())
        self.assertNotIn(tricky, enc.text)  # raw bytes never appear inline
        vals = [e.value for e in parse_text(enc.text).segments[0].events]
        self.assertEqual(vals, [tricky, b"", b"blob:x"])

    def test_tamper_passes_structure_fails_chain(self):
        enc = encode_trace(fork_trace(b"small"))
        tampered = enc.text.replace(b"left", b"lift")  # canonical, but wrong digest
        verify_text(tampered, 0)  # level 0: structure only
        self.assertEqual(code_of(lambda: verify_text(tampered, 1)), "E105")

    def test_inline_over_limit_rejected(self):
        b = Builder("big")
        b.data(events=[(1, "k", "x")])
        text = encode_trace(b.build()).text.replace(b" k x", b" k " + b"a" * (BLOB_LIMIT + 1))
        self.assertEqual(code_of(lambda: parse_text(text)), "E114")

    def test_scope_merge_mismatch(self):
        b = Builder("sm")
        o = b.open("app", seg_id="o")
        x = b.open("app/db", seg_id="x")          # branch 1 pushes deeper
        y = b.data("app", parents=(o,), seg_id="y")  # branch 2 stays at app
        b.data("app", parents=(x, y), seg_id="m")    # stacks differ -> illegal
        self.assertEqual(code_of(lambda: encode_trace(b.build())), "E107")


class TestSpillBinaryBundle(unittest.TestCase):
    def test_spill_boundary(self):
        for size, spills in ((BLOB_LIMIT, False), (BLOB_LIMIT + 1, True)):
            enc = encode_trace(fork_trace(b"x" * size))
            self.assertEqual(b"blob:" in enc.text, spills)
            self.assertEqual(bool(enc.blobs), spills)
        with tempfile.TemporaryDirectory() as d:
            write_bundle(d, fork_trace(b"x" * (BLOB_LIMIT + 1)))
            self.assertEqual(verify_path(d, 2).blobs, 1)

    def test_binary_is_derived_and_deterministic(self):
        enc = encode_trace(fork_trace(b"small"))
        one = encode_binary(parse_text(enc.text))
        self.assertEqual(one, encode_binary(parse_text(enc.text)))
        info = decode_binary(one)
        self.assertEqual(info["text_digest"], enc.digest)
        with tempfile.TemporaryDirectory() as d:
            write_bundle(d, fork_trace(b"small"))
            binp = Path(d) / "trace.nvif.bin"
            raw = bytearray(binp.read_bytes()); raw[20] ^= 0xFF; binp.write_bytes(raw)
            self.assertEqual(code_of(lambda: verify_path(d, 2)), "E112")

    def test_missing_blob_deep_only(self):
        with tempfile.TemporaryDirectory() as d:
            write_bundle(d, fork_trace(b"x" * (BLOB_LIMIT + 1)))
            verify_path(d, 1)
            for p in (Path(d) / "blobs").iterdir():
                p.unlink()
            self.assertEqual(code_of(lambda: verify_path(d, 2)), "E111")

    def test_manifest_is_the_commit_point(self):
        with tempfile.TemporaryDirectory() as d:
            t1 = fork_trace(b"small")
            m1 = write_bundle(d, t1)
            (Path(d) / ".tmp-junk-9").write_bytes(b"crash leftover")
            self.assertEqual(verify_path(d, 2).trace_digest,
                             hashlib.sha256((Path(d) / "trace.nvif").read_bytes()).hexdigest())
            # Replacement bundle commits cleanly over the old one.
            b = Builder("demo"); b.data(events=[(1, "k", "v2")], seg_id="only")
            write_bundle(d, b.build())
            self.assertEqual(verify_path(d, 2).segments, 1)
            # Simulate a crash mid-publish: new text, old manifest.
            (Path(d) / "trace.nvif").write_bytes(encode_trace(t1).text)
            self.assertEqual(code_of(lambda: verify_path(d, 2)), "E113")
            self.assertNotEqual(m1["events"], 999)  # manifest is plain JSON data
            self.assertTrue(json.loads((Path(d) / "manifest.json").read_text()))


class TestConformanceAndCli(unittest.TestCase):
    def test_conformance_fixtures(self):
        legal = sorted((ROOT / "conformance/legal").glob("*.nvif"))
        self.assertTrue(legal)
        for p in legal:
            verify_text(p.read_bytes(), 1)
        illegal = sorted((ROOT / "conformance/illegal").glob("*.nvif"))
        self.assertGreaterEqual(len(illegal), 5)
        for p in illegal:
            want = re.search(r"\.(E\d+)\.nvif$", p.name).group(1)
            got = code_of(lambda p=p: verify_text(p.read_bytes(), 1))
            self.assertEqual(got, want, p.name)

    def test_cli_digest_verify_derive(self):
        legal = ROOT / "conformance/legal/basic.nvif"
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        r = subprocess.run([sys.executable, "-m", "nvif", "digest", str(legal)],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(),
                         hashlib.sha256(legal.read_bytes()).hexdigest())
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "basic.nvif.bin"
            r = subprocess.run([sys.executable, "-m", "nvif", "derive", str(legal), str(out)],
                               capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(out.read_bytes(),
                             encode_binary(parse_text(legal.read_bytes())))
            bad = Path(d) / "bad.nvif"
            bad.write_bytes(legal.read_bytes().replace(b"work", b"wrok"))
            r = subprocess.run([sys.executable, "-m", "nvif", "verify", str(bad)],
                               capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 1)
            self.assertIn("E105", r.stderr)


if __name__ == "__main__":
    unittest.main()
