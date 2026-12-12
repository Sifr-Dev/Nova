"""read_file cap parity: seed-emitted vs S1-emitted programs.

Run from <Nova>/:
    python3 -m pytest tests/test_s1_readfile_parity.py -v
    python3 -m unittest tests.test_s1_readfile_parity -v

The per-file ``read_file`` cap is 4,194,304 bytes (4 MiB), raised
in lockstep in ``src/s0seed/src/codegen.rs`` (READ_CAP) and
``src/s1/codegen.nova`` (``cg_readfile_sub`` immediates). For a
regular file, exactly the cap succeeds and cap+1 traps 101,
in programs emitted by the seed and by S1 alike. The
non-regular/zero-size fallback (buffer READ_CAP+9, limit
buf+8+READ_CAP) is exercised through a FIFO carrying exactly
the cap and cap+1 bytes, and through /proc/version.

S1 is built fresh from the current src/s1/*.nova with the
s0seed binary (freshness rule as in test_s0_differential.py:
S0SEED_BIN override, else a target/debug|release binary newer
than all seed sources, else `cargo build`). Execution tests
require Linux x86-64.
"""
import os
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
S0SEED_DIR = ROOT / "src" / "s0seed"
S1_DIR = ROOT / "src" / "s1"
CAP = 4_194_304

RUN_OK = sys.platform.startswith("linux") and platform.machine() in (
    "x86_64",
    "AMD64",
)
COMPILE_TIMEOUT = 120
RUN_TIMEOUT = 30

SNIPPET = 'fn main() { print(len(read_file("big.txt"))); }\n'
SNIPPET_ABS = 'fn main() { print(len(read_file("/proc/version"))); }\n'
SNIPPET_FIFO = 'fn main() { print(len(read_file("fifo.txt"))); }\n'


def _s0seed_binary() -> Path:
    """Prebuilt binary if S0SEED_BIN/fresh, else a fresh `cargo build`."""
    override = os.environ.get("S0SEED_BIN")
    if override:
        path = Path(override)
        if not path.is_file():
            raise AssertionError(f"S0SEED_BIN does not exist: {path}")
        return path
    candidates = [
        S0SEED_DIR / "target" / "debug" / "s0seed",
        S0SEED_DIR / "target" / "release" / "s0seed",
    ]
    sources = sorted(S0SEED_DIR.glob("src/*.rs")) + [
        S0SEED_DIR / "Cargo.toml",
        S0SEED_DIR / "Cargo.lock",
    ]
    newest_src = max(
        (p.stat().st_mtime for p in sources if p.exists()), default=0
    )
    for cand in candidates:
        if cand.is_file() and cand.stat().st_mtime >= newest_src:
            return cand
    cargo = shutil.which("cargo")
    if cargo is None:
        raise AssertionError(
            "cargo not found and no fresh s0seed binary under "
            f"{S0SEED_DIR / 'target'}; cannot run parity tests"
        )
    proc = subprocess.run(
        [cargo, "build"],
        cwd=S0SEED_DIR,
        capture_output=True,
        text=True,
        timeout=600,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"s0seed `cargo build` failed (exit {proc.returncode}); "
            f"refusing to test a stale binary:\n{proc.stdout}\n{proc.stderr}"
        )
    if not candidates[0].is_file():
        raise AssertionError(f"cargo build produced no {candidates[0]}")
    return candidates[0]


def _compile(compiler: Path, src: Path, out: Path) -> None:
    proc = subprocess.run(
        [str(compiler), "-o", str(out), str(src)],
        capture_output=True,
        text=True,
        timeout=COMPILE_TIMEOUT,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"{compiler} rejected {src} (exit {proc.returncode}): "
            f"{proc.stdout}\n{proc.stderr}"
        )
    if not out.is_file():
        raise AssertionError(f"{compiler} produced no output for {src}")
    out.chmod(out.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _run(exe: Path, cwd: Path) -> tuple[bytes, int]:
    proc = subprocess.run(
        [str(exe)],
        cwd=cwd,
        capture_output=True,
        timeout=RUN_TIMEOUT,
    )
    return proc.stdout, proc.returncode


class ReadFileCapParityTest(unittest.TestCase):
    """Seed-emitted and S1-emitted read_file programs agree at the cap."""

    @classmethod
    def setUpClass(cls) -> None:
        if not RUN_OK:
            raise unittest.SkipTest("requires Linux x86-64")
        cls.tmp = Path(tempfile.mkdtemp(prefix="nova-readfile-parity-"))
        cls.s0 = _s0seed_binary()
        # Build S1 from the current sources (canonical spelling).
        sources = sorted(S1_DIR.glob("*.nova"))
        if not sources:
            raise AssertionError(f"no S1 sources under {S1_DIR}")
        cls.s1 = cls.tmp / "s1"
        proc = subprocess.run(
            [str(cls.s0), "-o", str(cls.s1), *[str(s) for s in sources]],
            capture_output=True,
            text=True,
            timeout=COMPILE_TIMEOUT,
        )
        if proc.returncode != 0 or not cls.s1.is_file():
            raise AssertionError(
                f"S1 build failed (exit {proc.returncode}): "
                f"{proc.stdout}\n{proc.stderr}"
            )
        cls.s1.chmod(
            cls.s1.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
        cls.compilers = {"seed": cls.s0, "s1": cls.s1}

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(getattr(cls, "tmp", Path()), ignore_errors=True)

    def _program(self, label: str, snippet: str) -> dict[str, Path]:
        """Compile `snippet` with both compilers; return {label: exe}."""
        src_dir = self.tmp / label
        src_dir.mkdir(parents=True, exist_ok=True)
        src = src_dir / "prog.nova"
        src.write_text(snippet, encoding="utf-8")
        exes: dict[str, Path] = {}
        for name, compiler in self.compilers.items():
            exe = src_dir / f"prog-{name}"
            _compile(compiler, src, exe)
            exes[name] = exe
        return exes

    def test_regular_file_cap_boundary_parity(self) -> None:
        # Exactly CAP bytes succeeds; CAP+1 traps 101 with no stdout,
        # identically for seed- and S1-emitted programs.
        exes = self._program("regular", SNIPPET)
        for name, exe in exes.items():
            with self.subTest(compiler=name, case="exact-cap"):
                work = self.tmp / f"regular-exact-{name}"
                work.mkdir()
                (work / "big.txt").write_bytes(b"a" * CAP)
                self.assertEqual(_run(exe, work), (b"4194304\n", 0))
            with self.subTest(compiler=name, case="cap-plus-one"):
                work = self.tmp / f"regular-over-{name}"
                work.mkdir()
                (work / "big.txt").write_bytes(b"a" * (CAP + 1))
                self.assertEqual(_run(exe, work), (b"", 101))

    def test_nonregular_fifo_fallback_cap_parity(self) -> None:
        # A FIFO is non-regular, so reads take the READ_CAP+9
        # fallback buffer: exactly CAP bytes succeeds, CAP+1 traps.
        exes = self._program("fifo", SNIPPET_FIFO)
        for name, exe in exes.items():
            for case, size, expected in (
                ("exact-cap", CAP, (b"4194304\n", 0)),
                ("cap-plus-one", CAP + 1, (b"", 101)),
            ):
                with self.subTest(compiler=name, case=case):
                    work = self.tmp / f"fifo-{name}-{case}"
                    work.mkdir()
                    fifo = work / "fifo.txt"
                    os.mkfifo(fifo)

                    def writer(path: Path = fifo, n: int = size) -> None:
                        try:
                            with open(path, "wb") as fh:
                                chunk = b"b" * 65536
                                remaining = n
                                while remaining > 0:
                                    part = chunk[: min(remaining, len(chunk))]
                                    fh.write(part)
                                    remaining -= len(part)
                        except OSError:
                            pass  # reader trapped/exited first (cap+1)

                    thread = threading.Thread(target=writer, daemon=True)
                    thread.start()
                    try:
                        result = _run(exe, work)
                    finally:
                        thread.join(timeout=10)
                    self.assertFalse(
                        thread.is_alive(), f"fifo writer stuck ({name}/{case})"
                    )
                    self.assertEqual(result, expected)

    def test_proc_version_fallback_len_parity(self) -> None:
        # /proc/version reports size 0 (fallback path) with real
        # content: both emitters read the same length.
        if not Path("/proc/version").exists():
            raise unittest.SkipTest("/proc/version not available")
        exes = self._program("proc", SNIPPET_ABS)
        results = {}
        for name, exe in exes.items():
            with self.subTest(compiler=name):
                out, code = _run(exe, self.tmp)
                self.assertEqual(code, 0)
                length = int(out.decode("ascii").strip())
                self.assertGreater(length, 0)
                results[name] = length
        self.assertEqual(results["seed"], results["s1"])


if __name__ == "__main__":
    unittest.main()
