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
     (profile violation) *and* its output carries the checker's
     ``FAIL /bin/true`` verdict line with no traceback: exit 1 alone
     is not evidence of rejection (a crashing checker also exits 1).
     Exit 0 (unexpectedly accepted), exit 2 (I/O error, e.g.
     /bin/true missing), and exit 1 without a FAIL verdict all fail
     the gate.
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
     Convenience fallback (this gate only): if neither env var is
     set but the documented trusted key file
     ``~/.config/nova/signing.key.pub`` exists (spec/CONFORMANCE.md
     CR-3 signing note), the runner sets ``NOVA_SIGN_PUBKEY_FILE``
     to it in this gate's subprocess env only -- and only after
     verifying that file's SHA-256 fingerprint (over the raw
     32-byte key) matches the pinned fingerprint, and that the
     manifest's embedded Ed25519 ``public_key`` (when present)
     matches the same pin.  A mismatch fails the gate without
     running the subprocess.  If neither an env var nor the
     default file is present, the env is left unchanged and the
     subprocess's exit 3 fails the gate (fail-closed).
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

Exit status: 0 = every selected gate passed or was skipped,
1 = at least one failed, 2 = usage error (e.g. an empty ``--only``
selection, which must never masquerade as a vacuous pass, or a
non-positive / non-finite ``--timeout``).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

BIN_TRUE = "/bin/true"
DEFAULT_TIMEOUT = 600  # seconds per gate

# --- conformance_verify signing-key fallback (gate 9 only) -------------
# Documented trusted Ed25519 public key for the signed corpus manifest
# (spec/CONFORMANCE.md CR-3 signing note; docs/CONFORMANCE.md):
#   public key (32-byte hex): d857ec6a...119fa8
#   fingerprint (SHA-256 of the raw 32-byte public key, hex): 65d3f9c1...
# Rotating the signing key requires re-signing the manifest, updating
# the spec/docs notes AND the two pins below.
PINNED_SIGN_PUBKEY_HEX = (
    "d857ec6afef749d6bef5ff1b9931661e2e8c9eaad8ce5ac6c11c0b2823119fa8"
)
PINNED_SIGN_PUBKEY_FINGERPRINT = (
    "65d3f9c1f3fe442c868f3bb948e0a592c86bd92a52f2f4962a1b3c53a3d03b85"
)
SIGN_PUBKEY_ENV = "NOVA_SIGN_PUBKEY_FILE"
SIGN_KEY_ENV = "NOVA_SIGN_KEY_FILE"
# Default trusted-key location relative to $HOME.  The module-level
# override is None by default, meaning "resolve Path.home() at call
# time" (so a $HOME override is honoured); tests may pin it to a path.
DEFAULT_SIGN_PUBKEY_FILE: Path | None = None
DEFAULT_SIGN_PUBKEY_RELPATH = Path(".config") / "nova" / "signing.key.pub"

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
    if not crate_dir.is_dir() and os.path.lexists(crate_dir):
        # Something is there (a regular file, a dangling symlink, ...)
        # but it is not a crate directory: a broken tree, not an
        # absent crate, so it must FAIL rather than masquerade as SKIP.
        detail = (f"crate path {_rel_to_root(crate_dir, root)} exists "
                  f"but is not a directory")
        return GateResult(
            name=gate.name, passed=False, returncode=None,
            output=f"ci_gates: {gate.name}: FAIL: {detail}\n",
            duration=0.0, detail=detail, expect_fail=gate.expect_fail,
        )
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


def _pubkey_fingerprint(raw: bytes) -> str:
    """Spec fingerprint: SHA-256 of the raw 32-byte public key, hex."""
    return hashlib.sha256(raw).hexdigest()


def _parse_raw_pubkey(data: bytes) -> bytes | None:
    """32-byte raw Ed25519 public key from genkey-style file bytes.

    Accepted forms match the documented ``.pub`` file produced by
    ``tools/sign_manifest.py genkey``: 64-char hex text (optional
    surrounding whitespace) or exactly 32 raw bytes.  Anything else
    (e.g. PEM, which needs the ``cryptography`` package) returns None
    so callers fail closed instead of trusting unverifiable bytes.
    """
    if len(data) == 32:
        return bytes(data)
    stripped = data.strip()
    if len(stripped) != 64:
        return None
    try:
        return bytes.fromhex(stripped.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        return None


def _default_sign_pubkey_file() -> Path:
    """``~/.config/nova/signing.key.pub`` (resolved at call time)."""
    if DEFAULT_SIGN_PUBKEY_FILE is not None:
        return Path(DEFAULT_SIGN_PUBKEY_FILE)
    try:
        return Path.home() / DEFAULT_SIGN_PUBKEY_RELPATH
    except RuntimeError:
        return Path("~") / DEFAULT_SIGN_PUBKEY_RELPATH


def _manifest_signature(root: Path) -> dict | None:
    """The manifest's ``signature`` object, or None if unavailable.

    Best effort only (for the embedded-key pin check): a missing or
    unparsable manifest yields None and the subprocess remains the
    authority that reports the corpus error.
    """
    try:
        obj = json.loads(
            (root / "conformance" / "manifest.json").read_text(
                encoding="utf-8"))
    except (OSError, ValueError):
        return None
    sig = obj.get("signature") if isinstance(obj, dict) else None
    return sig if isinstance(sig, dict) else None


def _prepare_conformance_verify_env(
    env: dict[str, str],
    root: Path,
    default_pubkey: Path | None = None,
) -> tuple[dict[str, str], str | None]:
    """Env for the conformance_verify subprocess, plus a fail detail.

    Returns ``(prepared_env, error)``; ``prepared_env`` is a copy --
    the caller's environment is never mutated.  ``error`` is None to
    proceed, else a detail string and the gate must FAIL without
    running the subprocess.

    Rules, in order:

    * Embedded-key pin: an Ed25519 manifest whose embedded
      ``public_key`` is present must fingerprint-match
      ``PINNED_SIGN_PUBKEY_FINGERPRINT`` -- regardless of how the
      trusted key was supplied -- else fail closed here.
    * Explicit trust anchor wins: if ``NOVA_SIGN_PUBKEY_FILE`` is
      set, it is left untouched; likewise ``NOVA_SIGN_KEY_FILE``
      (the CLI derives the public key from that private key).
    * Implicit fallback: if neither is set and the default
      ``~/.config/nova/signing.key.pub`` exists, it is trusted
      (``NOVA_SIGN_PUBKEY_FILE`` set in the copy) only if its
      fingerprint matches the pin; a present-but-unparseable or
      mismatching file fails closed with an error.
    * Neither env nor default file: env left unchanged, no error --
      the subprocess then fails truthfully (exit 3 for a signed
      manifest).  The embedded manifest key is never trusted.
    """
    prepared = dict(env)
    sig = _manifest_signature(root)
    if sig is not None and sig.get("alg") == "ed25519" \
            and sig.get("public_key"):
        try:
            embedded_bytes = str(sig["public_key"]).encode("ascii")
        except UnicodeEncodeError:
            embedded_bytes = b""
        embedded_raw = _parse_raw_pubkey(embedded_bytes)
        embedded_fp = (_pubkey_fingerprint(embedded_raw)
                       if embedded_raw is not None else None)
        if embedded_fp != PINNED_SIGN_PUBKEY_FINGERPRINT:
            got = embedded_fp if embedded_fp is not None else "unparseable"
            return prepared, (
                f"embedded manifest public key fingerprint mismatch "
                f"(got {got}, expected pinned "
                f"{PINNED_SIGN_PUBKEY_FINGERPRINT}); refusing to trust "
                f"the signed manifest"
            )
    if prepared.get(SIGN_PUBKEY_ENV) or prepared.get(SIGN_KEY_ENV):
        return prepared, None
    pubkey_path = (Path(default_pubkey) if default_pubkey is not None
                   else _default_sign_pubkey_file())
    if not pubkey_path.is_file():
        return prepared, None
    try:
        raw = _parse_raw_pubkey(pubkey_path.read_bytes())
    except OSError:
        raw = None
    fp = _pubkey_fingerprint(raw) if raw is not None else None
    if fp != PINNED_SIGN_PUBKEY_FINGERPRINT:
        got = fp if fp is not None else "unparseable"
        return prepared, (
            f"default signing public key {pubkey_path} fingerprint "
            f"mismatch (got {got}, expected pinned "
            f"{PINNED_SIGN_PUBKEY_FINGERPRINT}); refusing to trust it "
            f"(set {SIGN_PUBKEY_ENV} explicitly to override)"
        )
    prepared[SIGN_PUBKEY_ENV] = str(pubkey_path)
    return prepared, None


def run_gate(gate: Gate, root: Path, timeout: float | None) -> GateResult:
    if gate.manifest is not None:
        precheck = _cargo_precheck(gate, root)
        if precheck is not None:
            return precheck
    env = dict(os.environ)
    src = str(root / "src")
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"]
                                if env.get("PYTHONPATH") else "")
    if gate.name == "conformance_verify":
        env, pubkey_error = _prepare_conformance_verify_env(env, root)
        if pubkey_error is not None:
            return GateResult(
                name=gate.name, passed=False, returncode=None,
                output=f"ci_gates: {gate.name}: FAIL: {pubkey_error}\n",
                duration=0.0, detail=pubkey_error,
                expect_fail=gate.expect_fail,
            )
    start = time.monotonic()
    try:
        proc = subprocess.run(
            list(gate.cmd),
            cwd=str(root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        output, rc = proc.stdout or "", proc.returncode
    except subprocess.TimeoutExpired as exc:
        raw = exc.stdout
        if isinstance(raw, bytes):
            out = raw.decode("utf-8", errors="replace")
        elif isinstance(raw, str):
            out = raw
        elif raw is None:
            out = ""
        else:
            out = str(raw)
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
    except Exception as exc:
        # Any other runner-side failure (decode error, invalid timeout
        # value, embedded NUL in an argument, ...) fails this gate
        # loudly in the table instead of aborting the whole run; the
        # remaining gates still run and the run still exits nonzero.
        return GateResult(
            name=gate.name, passed=False, returncode=None,
            output=(f"ci_gates: failed to run "
                    f"{_display_cmd(gate.cmd, root)}: "
                    f"{type(exc).__name__}: {exc}\n"),
            duration=time.monotonic() - start, expect_fail=gate.expect_fail,
            detail=f"could not run: {type(exc).__name__}: {exc}",
        )
    duration = time.monotonic() - start
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    elif not isinstance(output, str):
        output = str(output)
    if gate.expect_fail:
        # Exit 1 alone does not prove the checker rejected the binary:
        # a crashing checker (traceback, exit 1) or a silent exit 1
        # would otherwise masquerade as a true negative.  Require the
        # checker's own FAIL verdict line for the target binary.
        if rc != 1:
            passed = False
            detail = f"expected exit 1 (rejected {BIN_TRUE}), got {rc}"
        elif f"FAIL {BIN_TRUE}" in output and "Traceback" not in output:
            passed = True
            detail = f"exit 1 as expected (rejected {BIN_TRUE})"
        else:
            passed = False
            detail = (f"exit 1 but no FAIL verdict for {BIN_TRUE} in "
                      f"output (checker crash or silent failure)")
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
                    "migrate_lint on conformance, cargo test for the "
                    "lexer/parser/s0seed crates when present (SKIP "
                    "when a crate directory is absent, FAIL when it "
                    "exists without its Cargo.toml), nova_conformance "
                    "verify, disguise_gen --verify), print a gate "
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
        status = "SKIP" if result.skipped else ("PASS" if result.passed else "FAIL")
        print(f"--- {gate.name}: {status} ({result.detail}, "
              f"{result.duration:.1f}s) ---", flush=True)
        results.append(result)

    return 0 if print_table(results, root) else 1


if __name__ == "__main__":
    raise SystemExit(main())
