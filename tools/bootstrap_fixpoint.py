#!/usr/bin/env python3
"""Bootstrap fixpoint driver: O0 -> S0 -> S1 -> S2 -> S3 (stdlib only).

Orchestrates the stage chain from ``spec/BOOTSTRAP.md`` and checks the
SHA-256 fixpoint ``SHA256(S1) == SHA256(S2) == SHA256(S3)`` (BS-P4/BS-G4
hash conjunct):

    S1_bin := S0(src(S1))      # BS-G3 build
    S2_bin := S1_bin(src(S1))  # S1 compiles its own source
    S3_bin := S2_bin(src(S1))  # confirmation generation

O0 is the oracle/reference stage (BS-O1): it is inventoried and required
to be present, but it is *not* a compiler and is excluded from the
fixpoint hash (BS-O2).  When any required input is absent the driver
prints a ``NOT-READY`` report naming every missing stage/input instead
of a misleading PASS/FAIL (BS-P5 fail-closed discipline: an absent
artifact is never a default PASS).

Compiler invocation contract (provisional driver spelling, BOOTSTRAP
header note): each compiler binary is executed directly as

    <compiler> -o <out> <src1> [src2 ...]

with the explicit source list sorted by path before use (BS-4.3), an
exec bit added to each generated artifact (file mode is not part of the
hashed bytes), and ``LC_ALL=C``/``TZ=UTC`` in the child environment.
The compiler must write the artifact to ``<out>``; a nonzero exit, a
timeout, or a missing output file is a build ``FAIL`` naming the
generation that failed.

Modes
-----

- Orchestrate (default): requires O0, the S0 binary and at least one
  ``--source`` file (src(S1), BS-5.1); builds S1/S2/S3 into
  ``--workdir`` (default ``<root>/build/bootstrap/fixpoint``) and
  compares their SHA-256 hashes.  Default S0 path is
  ``<root>/build/bootstrap/s0``; default O0 path is ``<root>/src/oracle``.
- Prebuilt verify (any of ``--s1``/``--s2``/``--s3`` given): hashes the
  three supplied binaries without executing them.  This checks hash
  equality only; it does *not* prove the S0 -> S1 -> S2 -> S3 chain of
  custody, and the report says so.

Scope honesty: this driver checks only the SHA-256 conjunct of BS-G4.
A full BS-G4 PASS additionally requires the strict ELF profile (BS-E),
the syscall audit (BS section 8) and corpus-verdict equality, none of
which are checked here.  Reports contain no timestamps or measured
durations (BS section 6).

Usage:
    python3 tools/bootstrap_fixpoint.py [--root DIR] [--json]
        [--o0 PATH] [--s0 PATH] --source FILE [--source FILE ...]
        [--workdir DIR] [--timeout SECONDS]
    python3 tools/bootstrap_fixpoint.py --s1 BIN --s2 BIN --s3 BIN [--json]

Exit status: 0 = FIXPOINT (all three hashes equal), 1 = NO-FIXPOINT
(hash divergence) or FAIL (a build step failed), 2 = NOT-READY (a
required stage/input is missing), 4 = usage/IO error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

EXIT_FIXPOINT = 0
EXIT_FAIL = 1
EXIT_NOT_READY = 2
EXIT_USAGE = 4

VERDICT_FIXPOINT = "FIXPOINT"
VERDICT_NO_FIXPOINT = "NO-FIXPOINT"
VERDICT_FAIL = "FAIL"
VERDICT_NOT_READY = "NOT-READY"

STAGE_ORDER = ("O0", "S0", "S1", "S2", "S3")
FIXPOINT_STAGES = ("S1", "S2", "S3")
PRODUCER = {"S1": "S0", "S2": "S1", "S3": "S2"}

DEFAULT_S0 = Path("build") / "bootstrap" / "s0"
DEFAULT_WORKDIR = Path("build") / "bootstrap" / "fixpoint"
DEFAULT_TIMEOUT = 120  # seconds per generation (PERF-BS-S0COLD/S1COLD class)

NOTE_FIXPOINT_SCOPE = (
    "scope: SHA-256(S1)==SHA-256(S2)==SHA-256(S3) only; full BS-G4 also "
    "requires the strict ELF profile (BS-E), the syscall audit and "
    "corpus equality, which this driver does not check"
)
NOTE_O0 = "oracle/reference stage (BS-O1); excluded from the fixpoint hash (BS-O2)"
NOTE_PREBUILT = (
    "prebuilt mode: hashes only; the S0->S1->S2->S3 chain of custody "
    "was not re-executed and is not proven by this report"
)


# --------------------------------------------------------------------------
# Hashing / path helpers.


def sha256_file(path: Path) -> str:
    """SHA-256 hex digest of a file's full bytes, read in chunks."""
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _display(path: Path | None, root: Path) -> str | None:
    if path is None:
        return None
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _is_executable_file(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _file_digest(path: Path) -> tuple[str, int]:
    return sha256_file(path), path.stat().st_size


# --------------------------------------------------------------------------
# Report model.


@dataclass
class StageInfo:
    stage: str
    path: Path | None
    status: str  # present | missing | not-ready | not-built
    root: Path
    sha256: str | None = None
    size: int | None = None
    executable: bool = False
    detail: str = ""

    def to_dict(self) -> dict:
        return {
            "stage": self.stage,
            "status": self.status,
            "path": _display(self.path, self.root),
            "sha256": self.sha256,
            "size": self.size,
            "executable": self.executable,
            "detail": self.detail,
        }


@dataclass
class SourceInfo:
    path: Path
    root: Path
    sha256: str | None = None
    size: int | None = None

    def to_dict(self) -> dict:
        return {
            "path": _display(self.path, self.root),
            "sha256": self.sha256,
            "size": self.size,
        }


@dataclass
class StepInfo:
    generation: str
    producer: str
    producer_path: Path
    output: Path
    root: Path
    returncode: int | None = None
    sha256: str | None = None
    detail: str = ""

    def to_dict(self) -> dict:
        return {
            "generation": self.generation,
            "producer": self.producer,
            "producer_path": _display(self.producer_path, self.root),
            "output": _display(self.output, self.root),
            "returncode": self.returncode,
            "sha256": self.sha256,
            "detail": self.detail,
        }


@dataclass
class Missing:
    stage: str
    path: Path | None
    root: Path
    reason: str

    def to_dict(self) -> dict:
        return {
            "stage": self.stage,
            "path": _display(self.path, self.root),
            "reason": self.reason,
        }


@dataclass
class Report:
    verdict: str
    exit_code: int
    mode: str  # orchestrate | prebuilt
    root: Path
    stages: list[StageInfo] = field(default_factory=list)
    sources: list[SourceInfo] = field(default_factory=list)
    steps: list[StepInfo] = field(default_factory=list)
    hashes: dict[str, str] = field(default_factory=dict)
    missing: list[Missing] = field(default_factory=list)
    first_divergence: str | None = None
    failure: str | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "tool": "bootstrap_fixpoint",
            "format": 1,
            "verdict": self.verdict,
            "exit_code": self.exit_code,
            "mode": self.mode,
            "stages": [s.to_dict() for s in self.stages],
            "sources": [s.to_dict() for s in self.sources],
            "steps": [s.to_dict() for s in self.steps],
            "hashes": dict(self.hashes),
            "first_divergence": self.first_divergence,
            "missing": [m.to_dict() for m in self.missing],
            "failure": self.failure,
            "notes": list(self.notes),
        }


def _first_divergence(hashes: dict[str, str]) -> str | None:
    """Earliest generation (S2 before S3) whose hash differs from S1."""
    if len(hashes) != len(FIXPOINT_STAGES):
        return None
    for gen in ("S2", "S3"):
        if hashes[gen] != hashes["S1"]:
            return gen
    return None


def _compare(report: Report) -> Report:
    div = _first_divergence(report.hashes)
    report.first_divergence = div
    if div is None:
        report.verdict = VERDICT_FIXPOINT
        report.exit_code = EXIT_FIXPOINT
    else:
        report.verdict = VERDICT_NO_FIXPOINT
        report.exit_code = EXIT_FAIL
    return report


# --------------------------------------------------------------------------
# Stage inventory.


def _o0_stage(root: Path, o0_arg: Path | None) -> tuple[StageInfo, Missing | None]:
    path = (o0_arg or (root / "src" / "oracle")).resolve()
    if path.exists():
        return StageInfo("O0", path, "present", root, executable=path.is_file()
                         and os.access(path, os.X_OK), detail=NOTE_O0), None
    return (
        StageInfo("O0", path, "missing", root, detail=NOTE_O0),
        Missing("O0", path, root,
                "oracle stage not found (expected the O0 oracle/checker "
                "tree, BS-O1; override with --o0)"),
    )


def _s0_stage(root: Path, s0_arg: Path | None) -> tuple[StageInfo, Missing | None]:
    path = (s0_arg or (root / DEFAULT_S0)).resolve()
    if not path.is_file():
        return (
            StageInfo("S0", path, "missing", root,
                      detail="seed compiler binary (BS-S0); none exists yet"),
            Missing("S0", path, root,
                    "S0 seed-compiler binary not found (override with --s0)"),
        )
    if not _is_executable_file(path):
        return (
            StageInfo("S0", path, "not-ready", root,
                      detail="S0 binary exists but is not executable"),
            Missing("S0", path, root, "S0 binary exists but is not executable"),
        )
    digest, size = _file_digest(path)
    return StageInfo("S0", path, "present", root, sha256=digest, size=size,
                     executable=True,
                     detail="seed compiler binary (BS-S0)"), None


def _blocked_stage(name: str, root: Path, workdir: Path, missing: list[Missing]) -> StageInfo:
    why = ", ".join(m.stage for m in missing) or "inputs"
    return StageInfo(name, workdir / name.lower(), "not-built", root,
                     detail=f"not built (blocked by missing: {why})")


# --------------------------------------------------------------------------
# Orchestration.


def _run_generation(
    *,
    generation: str,
    producer_stage: str,
    producer: Path,
    output: Path,
    sources: list[Path],
    root: Path,
    timeout: int,
) -> StepInfo:
    step = StepInfo(generation, producer_stage, producer, output, root)
    if output.exists():
        output.unlink()
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    env["TZ"] = "UTC"
    cmd = [str(producer), "-o", str(output), *[str(s) for s in sources]]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            cwd=str(root) if root.is_dir() else None, env=env, check=False,
        )
    except subprocess.TimeoutExpired:
        step.detail = (f"{producer_stage} timed out after {timeout}s "
                       f"building {generation}")
        return step
    except OSError as e:
        step.detail = f"{producer_stage} could not be executed: {e}"
        return step
    step.returncode = proc.returncode
    tail = (proc.stderr or "").strip()[-500:]
    if proc.returncode != 0:
        step.detail = (f"{producer_stage} exited {proc.returncode} building "
                       f"{generation}" + (f": {tail}" if tail else ""))
        return step
    if not output.is_file():
        step.detail = (f"{producer_stage} exited 0 but produced no output "
                       f"file for {generation}")
        return step
    # File mode is not hashed; make the artifact runnable as the next
    # generation's compiler regardless of the emitter's mode choice.
    output.chmod(output.stat().st_mode | 0o111)
    step.sha256 = sha256_file(output)
    step.detail = f"{producer_stage} built {generation}"
    return step


def orchestrate(
    *,
    root: Path,
    o0_arg: Path | None,
    s0_arg: Path | None,
    source_args: list[Path],
    workdir_arg: Path | None,
    timeout: int,
) -> Report:
    root = root.resolve()
    workdir = (workdir_arg or (root / DEFAULT_WORKDIR)).resolve()
    report = Report(VERDICT_NOT_READY, EXIT_NOT_READY, "orchestrate", root,
                    notes=[NOTE_FIXPOINT_SCOPE])

    o0, o0_missing = _o0_stage(root, o0_arg)
    s0, s0_missing = _s0_stage(root, s0_arg)
    report.stages.extend([o0, s0])
    for m in (o0_missing, s0_missing):
        if m is not None:
            report.missing.append(m)

    # src(S1): explicit file list, sorted before use (BS-4.3/BS-5.1).
    seen: set[Path] = set()
    sources: list[Path] = []
    for src in sorted({p.resolve() for p in source_args}, key=str):
        if src in seen:
            continue
        seen.add(src)
        sources.append(src)
    if not sources:
        report.missing.append(Missing(
            "S1-source", None, root,
            "no S1 source supplied (pass --source FILE for src(S1), BS-5.1)"))
    for src in sources:
        if src.is_file():
            digest, size = _file_digest(src)
            report.sources.append(SourceInfo(src, root, sha256=digest, size=size))
        else:
            report.sources.append(SourceInfo(src, root))
            report.missing.append(Missing(
                "S1-source", src, root, "S1 source file not found"))

    if report.missing:
        for gen in FIXPOINT_STAGES:
            report.stages.append(_blocked_stage(gen, root, workdir, report.missing))
        return report

    # Ready: S1 := S0(src); S2 := S1(src); S3 := S2(src).
    workdir.mkdir(parents=True, exist_ok=True)
    producers = {"S1": ("S0", s0.path), "S2": ("S1", workdir / "s1"),
                 "S3": ("S2", workdir / "s2")}
    failed: str | None = None
    for gen in FIXPOINT_STAGES:
        out = workdir / gen.lower()
        if failed is not None:
            report.stages.append(StageInfo(
                gen, out, "not-built", root,
                detail=f"not built (blocked by failed generation {failed})"))
            continue
        producer_stage, producer_path = producers[gen]
        step = _run_generation(
            generation=gen, producer_stage=producer_stage,
            producer=producer_path, output=out, sources=sources,
            root=root, timeout=timeout)
        report.steps.append(step)
        if step.sha256 is None:
            failed = gen
            report.failure = step.detail
            report.stages.append(StageInfo(
                gen, out, "not-ready", root, detail=step.detail))
            continue
        report.hashes[gen] = step.sha256
        report.stages.append(StageInfo(
            gen, out, "present", root, sha256=step.sha256,
            size=out.stat().st_size, executable=True,
            detail=f"built by {producer_stage} from src(S1)"))

    if failed is not None:
        report.verdict = VERDICT_FAIL
        report.exit_code = EXIT_FAIL
        return report
    return _compare(report)


# --------------------------------------------------------------------------
# Prebuilt verification.


def verify_prebuilt(
    *,
    root: Path,
    o0_arg: Path | None,
    s0_arg: Path | None,
    paths: dict[str, Path | None],
) -> Report:
    root = root.resolve()
    report = Report(VERDICT_NOT_READY, EXIT_NOT_READY, "prebuilt", root,
                    notes=[NOTE_FIXPOINT_SCOPE, NOTE_PREBUILT])
    # O0/S0 are informational in this mode: the verdict judges S1-S3 only.
    o0, _ = _o0_stage(root, o0_arg)
    s0, _ = _s0_stage(root, s0_arg)
    report.stages.extend([o0, s0])

    for gen in FIXPOINT_STAGES:
        flag = f"--{gen.lower()}"
        given = paths.get(gen)
        if given is None:
            report.stages.append(StageInfo(
                gen, None, "missing", root,
                detail=f"no prebuilt {gen} binary supplied ({flag})"))
            report.missing.append(Missing(
                gen, None, root, f"no prebuilt {gen} binary supplied ({flag})"))
            continue
        path = given.resolve()
        if not path.is_file():
            report.stages.append(StageInfo(
                gen, path, "missing", root,
                detail="prebuilt binary not found (not a regular file)"))
            report.missing.append(Missing(
                gen, path, root, "prebuilt binary not found (not a regular file)"))
            continue
        digest, size = _file_digest(path)
        report.hashes[gen] = digest
        report.stages.append(StageInfo(
            gen, path, "present", root, sha256=digest, size=size,
            executable=_is_executable_file(path),
            detail=f"prebuilt {gen} binary (hash only; provenance not proven)"))

    if report.missing:
        return report
    return _compare(report)


# --------------------------------------------------------------------------
# Rendering (deterministic: no timestamps, no measured durations).


def render_text(report: Report) -> str:
    lines = [f"bootstrap-fixpoint: {report.verdict} (mode={report.mode})"]
    for st in report.stages:
        parts = [f"stage {st.stage}: {st.status.upper()}"]
        if st.path is not None:
            parts.append(f"path={_display(st.path, report.root)}")
        if st.sha256 is not None:
            parts.append(f"sha256={st.sha256}")
        if st.size is not None:
            parts.append(f"size={st.size}")
        if st.detail:
            parts.append(st.detail)
        lines.append("  ".join(parts))
    for src in report.sources:
        line = f"source {_display(src.path, report.root)}"
        if src.sha256 is not None:
            line += f" sha256={src.sha256} size={src.size}"
        else:
            line += " MISSING"
        lines.append(line)
    for step in report.steps:
        line = (f"build {step.generation}: producer={step.producer} "
                f"output={_display(step.output, report.root)}")
        if step.returncode is not None:
            line += f" exit={step.returncode}"
        if step.sha256 is not None:
            line += f" sha256={step.sha256}"
        if step.detail:
            line += f" ({step.detail})"
        lines.append(line)
    if report.hashes:
        joined = " ".join(f"{g}={report.hashes[g]}"
                            for g in FIXPOINT_STAGES if g in report.hashes)
        lines.append(f"sha256 {joined}")
    if report.first_divergence:
        lines.append(
            f"first-divergence: {report.first_divergence} "
            f"(sha256({report.first_divergence}) != sha256(S1))")
    if report.missing:
        lines.append("missing:")
        for m in report.missing:
            where = _display(m.path, report.root) or "(no path supplied)"
            lines.append(f"  - {m.stage}: {where} ({m.reason})")
    if report.failure:
        lines.append(f"failure: {report.failure}")
    for note in report.notes:
        lines.append(f"note: {note}")
    if report.verdict == VERDICT_NOT_READY:
        lines.append(
            "next: provide the missing stage(s) above (S0 binary and "
            "src(S1) via --source, or prebuilt --s1/--s2/--s3), then re-run")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# CLI.


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse exits 2 by default; keep 2 = NOT-READY
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE)


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    ap = _Parser(
        prog="bootstrap_fixpoint",
        description="O0->S0->S1->S2->S3 SHA-256 fixpoint check "
                    "(NOT-READY report when stage binaries are missing)")
    ap.add_argument("--root", type=Path, default=None,
                    help="repo root (default: parent of tools/)")
    ap.add_argument("--o0", type=Path, default=None,
                    help="O0 oracle path (default: <root>/src/oracle)")
    ap.add_argument("--s0", type=Path, default=None,
                    help=f"S0 seed binary (default: <root>/{DEFAULT_S0.as_posix()})")
    ap.add_argument("--source", type=Path, action="append", default=[],
                    metavar="FILE",
                    help="src(S1) source file; repeatable (orchestrate mode)")
    ap.add_argument("--workdir", type=Path, default=None,
                    help=f"generation output dir "
                         f"(default: <root>/{DEFAULT_WORKDIR.as_posix()})")
    ap.add_argument("--s1", type=Path, default=None,
                    help="prebuilt S1 binary (with --s2/--s3: verify mode)")
    ap.add_argument("--s2", type=Path, default=None,
                    help="prebuilt S2 binary (with --s1/--s3: verify mode)")
    ap.add_argument("--s3", type=Path, default=None,
                    help="prebuilt S3 binary (with --s1/--s2: verify mode)")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT,
                    metavar="SECONDS",
                    help="per-generation compiler timeout "
                         f"(default: {DEFAULT_TIMEOUT})")
    ap.add_argument("--json", action="store_true",
                    help="emit the report as JSON")
    args = ap.parse_args(argv)

    if args.timeout <= 0:
        print("bootstrap_fixpoint: error: --timeout must be positive",
              file=sys.stderr)
        return EXIT_USAGE

    root = (args.root or _repo_root()).resolve()
    prebuilt_requested = any(
        getattr(args, name) is not None for name in ("s1", "s2", "s3"))

    try:
        if prebuilt_requested:
            if args.source or args.workdir is not None:
                print("bootstrap_fixpoint: error: prebuilt --s1/--s2/--s3 "
                      "cannot be combined with --source/--workdir",
                      file=sys.stderr)
                return EXIT_USAGE
            report = verify_prebuilt(
                root=root, o0_arg=args.o0, s0_arg=args.s0,
                paths={"S1": args.s1, "S2": args.s2, "S3": args.s3})
        else:
            report = orchestrate(
                root=root, o0_arg=args.o0, s0_arg=args.s0,
                source_args=args.source, workdir_arg=args.workdir,
                timeout=args.timeout)
    except OSError as e:
        print(f"ERROR {e}", file=sys.stderr)
        return EXIT_USAGE

    if args.json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(render_text(report), end="")
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
