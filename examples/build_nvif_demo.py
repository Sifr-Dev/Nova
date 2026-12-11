#!/usr/bin/env python3
"""Build the spec's fork/merge demo bundle, with one spilled blob.

Usage: PYTHONPATH=src python3 examples/build_nvif_demo.py [bundle-dir]
Default bundle dir: ./nvif-demo-bundle
Then:  PYTHONPATH=src python3 -m nvif verify --level deep <bundle-dir>
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nvif import Builder, verify_path, write_bundle  # noqa: E402


def demo_trace():
    b = Builder("demo")
    b.data(events=[(100, "start", "boot ok")], seg_id="g")
    o = b.open("app", seg_id="o1")
    a = b.data("app", seg_id="a1", events=[
        (110, "work", "left"), (120, "blob", b"x" * 20_000)])  # >16KiB: spills
    c = b.data("app", parents=(o,), seg_id="b1",
               events=[(115, "work", "right")])
    m = b.data("app", parents=(a, c), seg_id="m1",
               events=[(130, "join", "done")])
    b.close("app", parents=(m,), seg_id="c1")
    return b.build()


if __name__ == "__main__":
    dest = Path(sys.argv[1] if len(sys.argv) > 1 else "nvif-demo-bundle")
    write_bundle(dest, demo_trace())
    print(f"bundle written to {dest}")
    print(verify_path(dest, 2))
    print((dest / "trace.nvif").read_text())
