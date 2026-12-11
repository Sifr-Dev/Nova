#!/usr/bin/env python3
"""Nova CI gate runner (stdlib only).

Runs the ten local gates, echoes each gate's output as it finishes,
prints a summary table, and exits 1 if any gate failed (0 otherwise;
skipped gates, see below, do not fail the run).

Gates:

  1. ``unittest_discover`` -- ``python3 -m unittest discover -s tests``
     from the repo root, with ``src/`` prepended to ``PYTHONPATH``
     (matching ``.github/workflows/conformance.yml``; the tests also
     insert ``src/`` themselves).
  2. ``run_conformance`` -- ``python3 tools/run_conformance.py --root ROOT``
     Passes iff the tool exits 0.  The tool reports the Gate0 50+50
     minimum informationally only, so that does not fail this gate.
  3. ``elf_check_bin_true_negative`` -- ``python3 tools/elf_check.py
     /bin/true`` with an *inverted* expectation: ``/bin/true`` is a
     dynamically linked ET_DYN binary, so the Nova direct-ELF profile
     checker must reject it.  The gate passes iff elf_check exits 1
     (profile violation).  Exit 0 (unexpectedly accepted) or exit 2
     (I/O error, e.g. /bin/true missing) fails the gate.
  4. ``fmt_examples`` -- ``python3 tools/nova_fmt.py --check examples``
     (check only; nothing is rewritten).
  5. ``migrate_lint_conformance`` -- ``python3 tools/migrate_lint.py
     conformance``.  Passes iff it exits 0 (no diagnostics).
  6. ``cargo_test_lexer`` -- ``cargo test --manifest-path
     src/lexer/Cargo.toml``.
  7. ``cargo_test_parser`` -- ``cargo test --manifest-path
     src/parser/Cargo.toml``.
  8. ``cargo_test_s0seed`` -- ``cargo test --manifest-path
     src/s0seed/Cargo.toml``.
  9. ``conformance_verify`` -- ``python3 -m nova_conformance --root
     ROOT verify`` (with ``src/`` on ``PYTHONPATH``, as above).
     Passes iff it exits 0.  Note the signed-manifest case: if the
     corpus manifest is Ed25519-signed, ``verify`` exits 3 unless a
     trusted public key is supplied out-of-band (``--pubkey-file``,
     or the ``NOVA_SIGN_PUBKEY_FILE`` / ``NOVA_SIGN_KEY_FILE`` env
     vars that this runner inherits); that exit 3 fails this gate
     truthfully -- the embedded manifest public key is never trusted.
 10. ``disguise_verify`` -- ``python3 tools/disguise_gen.py --verify
     --root ROOT``.  Passes iff it exits 0.

Cargo gates (6-8) are conditional on the crate being present: if the
crate directory (``src/<crate>/``) does not exist at all, the gate is
SKIP (reported SKIP, does not fail the run, needs no ``cargo``).  If
the directory exists but its ``Cargo.toml`` manifest is missing, the
gate FAILs with a clear "missing manifest" detail instead of running
cargo against a broken tree; a present-but-invalid manifest fails
naturally via cargo's nonzero exit.

Each gate's exit code is taken at face value: a failing tool fails the
gate and the overall run.  Nothing is retried, suppressed, or
reclassified to force a pass.

Usage:
    python3 tools/ci_gates.py [--root DIR] [--timeout SECONDS]
                              [--only NAME[,NAME...]]

Exit status: 0 = every selected gate passed, 1 = at least one failed.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

BIN_TRUE = "/bin/true"
DEFAULT_TIMEOUT = 600  # seconds per gate

# (gate name, crate directory under src/) for the conditional cargo gates.
CARGO_CRATES = (
    ("cargo_test_lexer", "lexer"),
    ("cargo_test_parser", "parser"),
    ("cargo_test_s0seed", "s0seed"),
)


@dataclass(frozen=True)
class Gate:
    name: str
    cmd: tuple[str, ...]
    expect_fail: bool = False  # True: gate passes iff the tool rejects (exit 1)
    # Cargo gates only: path to the crate's Cargo.toml.  run_gate uses
    # it for the present/absent/broken conditional (see module docstring);
    # None for unconditional gates.
    manifest: Path | None = None


@dataclass
class GateResult:
    name: str
    passed: bool
    returncode: int | None
    output: str
    duration: float
    detail: str
    expect_fail: bool = False
    skipped: bool = False  # True: gate not run (crate absent); never fails the run


def _default_root() -> Path:
    here = Path(__file__).resolve().parent.parent
    if (here / "conformance").is_dir():
        return here
    cwd = Path.cwd().resolve()
    if (cwd / "conformance").is_dir():
        return cwd
    return here


def build_gates(root: Path) -> list[Gate]:
    """The gate list, in run order. Commands use absolute paths so the
    runner works from any cwd; they are executed with cwd=root."""
    py = sys.executable
    tools = root / "tools"
    return [
        Gate(
            name="unittest_discover",
            cmd=(py, "-m", "unittest", "discover", "-s", "tests"),
        ),
        Gate(
            name="run_conformance",
            cmd=(py, str(tools / "run_conformance.py"), "--root", str(root)),
        ),
        Gate(
            name="elf_check_bin_true_negative",
            cmd=(py, str(tools / "elf_check.py"), BIN_TRUE),
            expect_fail=True,
        ),
        Gate(
            name="fmt_examples",
            cmd=(py, str(tools / "nova_fmt.py"), "--check", str(root / "examples")),
        ),
        Gate(
            name="migrate_lint_conformance",
            cmd=(py, str(tools / "migrate_lint.py"), str(root / "conformance")),
        ),
        *[
            Gate(
                name=name,
                cmd=("cargo", "test", "--manifest-path",
                     str(root / "src" / crate / "Cargo.toml")),
                manifest=root / "src" / crate / "Cargo.toml",
            )
            for name, crate in CARGO_CRATES
        ],
        Gate(
            name="conformance_verify",
            cmd=(py, "-m", "nova_conformance", "--root", str(root), "verify"),
        ),
        Gate(
            name="disguise_verify",
            cmd=(py, str(tools / "disguise_gen.py"), "--verify",
                 "--root", str(root)),
        ),
    ]


def _display_cmd(cmd: tuple[str, ...], root: Path) -> str:
    parts = []
    for part in cmd:
        if part == sys.executable:
            parts.append("python3")
        else:
            try:
                parts.append(Path(part).relative_to(root).as_posix())
            except ValueError:
                parts.append(part)
    return " ".join(parts)


def _rel_to_root(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _cargo_precheck(gate: Gate, root: Path) -> GateResult | None:
    """Conditional-cargo result, or None to run the gate normally.

    Crate directory absent entirely -> SKIP (not a failure: the crate
    simply is not part of this tree).  Directory present but the
    Cargo.toml manifest missing -> FAIL with a clear missing-manifest
    detail (a broken tree must not masquerade as a skip).
    """
    assert gate.manifest is not None
    crate_dir = gate.manifest.parent
    if not crate_dir.is_dir():
        detail = f"skipped: {_rel_to_root(crate_dir, root)} not present"
        return GateResult(
            name=gate.name, passed=False, returncode=None,
            output=f"ci_gates: {gate.name}: SKIP: {detail}\n",
            duration=0.0, detail=detail, expect_fail=gate.expect_fail,
            skipped=True,
        )
    if not gate.manifest.is_file():
        detail = (f"missing manifest: {_rel_to_root(gate.manifest, root)} "
                  f"(crate directory {_rel_to_root(crate_dir, root)} exists)")
        return GateResult(
            name=gate.name, passed=False, returncode=None,
            output=f"ci_gates: {gate.name}: FAIL: {detail}\n",
            duration=0.0, detail=detail, expect_fail=gate.expect_fail,
        )
    return None


def run_gate(gate: Gate, root: Path, timeout: float | None) -> GateResult:
    if gate.manifest is not None:
        precheck = _cargo_precheck(gate, root)
        if precheck is not None:
            return precheck
    env = dict(os.environ)
    src = str(root / "src")
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"]
                                if env.get("PYTHONPATH") else "")
    start = time.monotonic()
    try:
        proc = subprocess.run(
            list(gate.cmd),
            cwd=str(root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
        output, rc = proc.stdout or "", proc.returncode
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return GateResult(
            name=gate.name, passed=False, returncode=None, output=out,
            duration=time.monotonic() - start, expect_fail=gate.expect_fail,
            detail=f"timeout after {timeout}s",
        )
    except OSError as exc:
        return GateResult(
            name=gate.name, passed=False, returncode=None,
            output=f"ci_gates: failed to run {_display_cmd(gate.cmd, root)}: {exc}\n",
            duration=time.monotonic() - start, expect_fail=gate.expect_fail,
            detail=f"could not run: {exc}",
        )
    duration = time.monotonic() - start
    if gate.expect_fail:
        passed = rc == 1
        detail = (f"expected exit 1 (rejected {BIN_TRUE}), got {rc}"
                  if not passed else
                  f"exit 1 as expected (rejected {BIN_TRUE})")
    else:
        passed = rc == 0
        detail = f"exit {rc}"
    return GateResult(
        name=gate.name, passed=passed, returncode=rc, output=output,
        duration=duration, detail=detail, expect_fail=gate.expect_fail,
    )


def print_table(results: list[GateResult], root: Path) -> bool:
    """Print the gate table; return True iff no gate failed.

    Skipped gates (absent cargo crates) are reported SKIP and do not
    fail the run; every other selected gate must have passed.
    """
    print()
    print(f"CI gates -- root={root}")
    print(f"{'gate':<32} {'result':<6} {'exit':>4}  detail")
    print(f"{'-' * 32} {'-' * 6} {'-' * 4}  {'-' * 40}")
    for r in results:
        rc = "-" if r.returncode is None else str(r.returncode)
        status = "SKIP" if r.skipped else ("PASS" if r.passed else "FAIL")
        print(f"{r.name:<32} {status:<6} {rc:>4}  {r.detail}")
    passed = sum(1 for r in results if r.passed and not r.skipped)
    skipped = sum(1 for r in results if r.skipped)
    failed = [r.name for r in results if not r.passed and not r.skipped]
    overall = not failed
    print(f"{'-' * 32} {'-' * 6} {'-' * 4}  {'-' * 40}")
    skip_note = f", {skipped} skipped" if skipped else ""
    if overall:
        print(f"OVERALL: PASS ({passed}/{len(results)} gates passed{skip_note})")
    else:
        print(f"OVERALL: FAIL ({passed}/{len(results)} gates passed; "
              f"failed: {', '.join(failed)}{skip_note})")
    return overall


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ci_gates",
        description="Run the Nova CI gates (unittest discover, "
                    "run_conformance, elf_check on /bin/true expecting "
                    "rejection, nova_fmt --check on examples, "
                    "migrate_lint on conformance), print a gate "
                    "table, and exit nonzero if any gate fails.")
    parser.add_argument("--root", type=Path, default=None,
                        help="repo root (default: parent of tools/)")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help=f"per-gate timeout in seconds (default {DEFAULT_TIMEOUT})")
    parser.add_argument("--only", default=None,
                        help="comma-separated gate names to run (default: all)")
    args = parser.parse_args(argv)

    root = (args.root.resolve() if args.root else _default_root())
    gates = build_gates(root)
    if args.only:
        wanted = [n.strip() for n in args.only.split(",") if n.strip()]
        by_name = {g.name: g for g in gates}
        unknown = [n for n in wanted if n not in by_name]
        if unknown:
            parser.error(f"unknown gate(s): {', '.join(unknown)} "
                         f"(known: {', '.join(by_name)})")
        gates = [by_name[n] for n in wanted]

    results: list[GateResult] = []
    for gate in gates:
        print(f"=== gate: {gate.name} ===")
        print(f"$ {_display_cmd(gate.cmd, root)}  (cwd={root})", flush=True)
        result = run_gate(gate, root, args.timeout)
        sys.stdout.write(result.output)
        if result.output and not result.output.endswith("\n"):
            sys.stdout.write("\n")
        status = "PASS" if result.passed else "FAIL"
        print(f"--- {gate.name}: {status} ({result.detail}, "
              f"{result.duration:.1f}s) ---", flush=True)
        results.append(result)

    return 0 if print_table(results, root) else 1


if __name__ == "__main__":
    raise SystemExit(main())
