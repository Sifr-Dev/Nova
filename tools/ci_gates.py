#!/usr/bin/env python3
"""Nova CI gate runner (stdlib only).

Runs the five local gates, echoes each gate's output as it finishes,
prints a summary table, and exits 1 if any gate failed (0 otherwise).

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


@dataclass(frozen=True)
class Gate:
    name: str
    cmd: tuple[str, ...]
    expect_fail: bool = False  # True: gate passes iff the tool rejects (exit 1)


@dataclass
class GateResult:
    name: str
    passed: bool
    returncode: int | None
    output: str
    duration: float
    detail: str
    expect_fail: bool = False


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


def run_gate(gate: Gate, root: Path, timeout: float | None) -> GateResult:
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
    """Print the gate table; return True iff every gate passed."""
    print()
    print(f"CI gates -- root={root}")
    print(f"{'gate':<32} {'result':<6} {'exit':>4}  detail")
    print(f"{'-' * 32} {'-' * 6} {'-' * 4}  {'-' * 40}")
    for r in results:
        rc = "-" if r.returncode is None else str(r.returncode)
        print(f"{r.name:<32} {'PASS' if r.passed else 'FAIL':<6} {rc:>4}  {r.detail}")
    passed = sum(1 for r in results if r.passed)
    overall = passed == len(results)
    failed = [r.name for r in results if not r.passed]
    print(f"{'-' * 32} {'-' * 6} {'-' * 4}  {'-' * 40}")
    if overall:
        print(f"OVERALL: PASS ({passed}/{len(results)} gates passed)")
    else:
        print(f"OVERALL: FAIL ({passed}/{len(results)} gates passed; "
              f"failed: {', '.join(failed)})")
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
