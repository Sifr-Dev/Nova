"""Conformance runner: candidate protocol, verdict comparison,
disguise invariance, execution goldens, and CI gate evaluation.

Candidate protocol (CR-CAND): an executor is a callable
``(src_path, entry, variant) -> CandidateResult``.  The command-line
executor runs a template containing ``{src}``, ``{out}``, ``{level}``
and ``{variant}``; the candidate MUST write a JSON result object to
the ``{out}`` file (last-resort: as its stdout) with fields
``verdict``, ``primary_code``, ``diagnostics[]`` (``code``,
``severity``, ``path``, ``line``, ``column``, ``message``),
``exit_code``, ``stdout``, ``stderr``.  The candidate process exit
code is ignored when a valid result object exists.
"""
from __future__ import annotations

import json
import shlex
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .normalize import disguise_bytes, normalize_path_str, normalize_text


@dataclass
class Diagnostic:
    code: str | None = None
    severity: str = "error"
    path: str = ""
    line: int | None = None
    column: int | None = None
    message: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "Diagnostic":
        return cls(code=d.get("code"), severity=d.get("severity", "error"),
                   path=d.get("path", ""), line=d.get("line"),
                   column=d.get("column"), message=d.get("message", ""))

    def normalized(self, roots=()) -> tuple:
        return (self.code, self.severity,
                normalize_path_str(self.path, roots) if self.path else "",
                self.line, self.column,
                normalize_text(self.message, roots).strip())


@dataclass
class CandidateResult:
    verdict: str  # legal | illegal | panic | error
    primary_code: str | None = None
    diagnostics: list[Diagnostic] = field(default_factory=list)
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    observations: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict) -> "CandidateResult":
        diags = [Diagnostic.from_dict(x) for x in d.get("diagnostics", [])]
        primary = d.get("primary_code")
        if primary is None and diags:
            primary = diags[0].code
        return cls(verdict=d.get("verdict", "error"),
                   primary_code=primary, diagnostics=diags,
                   exit_code=d.get("exit_code"),
                   stdout=d.get("stdout", ""), stderr=d.get("stderr", ""),
                   observations=d.get("observations") or {})


def _result_from_out_file(out: Path, proc_stdout: str, proc_stderr: str,
                          timeout: bool = False) -> CandidateResult:
    if timeout:
        return CandidateResult("error", stderr="candidate timed out")
    data = None
    if out.is_file():
        try:
            data = json.loads(out.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = None
    if data is None and proc_stdout.strip():
        try:
            data = json.loads(proc_stdout.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            data = None
    if not isinstance(data, dict) or "verdict" not in data:
        return CandidateResult(
            "error",
            stderr=f"candidate produced no result JSON; "
                   f"exit={proc_stderr.strip()[:200]!r} "
                   f"stdout={proc_stdout.strip()[:200]!r}")
    result = CandidateResult.from_dict(data)
    if not result.stderr and proc_stderr and result.verdict == "error":
        result.stderr = proc_stderr
    return result


class CommandExecutor:
    """Run a candidate command template (trusted CI configuration)."""

    def __init__(self, template: str, timeout: float = 60.0):
        self.template = template
        self.timeout = timeout

    def __call__(self, src: Path, entry: dict, variant: str) -> CandidateResult:
        src = Path(src)
        out = src.parent / (src.stem + ".result.json")
        cmd = (self.template
               .replace("{src}", shlex.quote(str(src)))
               .replace("{out}", shlex.quote(str(out)))
               .replace("{level}", shlex.quote(str(entry.get("level", ""))))
               .replace("{variant}", shlex.quote(str(variant))))
        try:
            proc = subprocess.run(cmd, shell=True, capture_output=True,
                                  text=True, timeout=self.timeout)
            return _result_from_out_file(out, proc.stdout, proc.stderr)
        except subprocess.TimeoutExpired:
            return _result_from_out_file(out, "", "", timeout=True)
        except OSError as e:
            return CandidateResult("error", stderr=f"candidate spawn failed: {e}")
        finally:
            out.unlink(missing_ok=True)


@dataclass
class EntryResult:
    entry_id: str
    path: str
    level: str
    kind: str
    passed: bool
    reasons: list[str] = field(default_factory=list)
    verdict: str = ""
    primary_code: str | None = None
    variants_run: int = 0

    def text_line(self) -> str:
        status = "PASS" if self.passed else "FAIL"
        primary = self.primary_code or "-"
        line = (f"{status} {self.entry_id} path={self.path} "
                f"level={self.level} verdict={self.verdict or '-'} "
                f"primary={primary} variants={self.variants_run}")
        if self.reasons:
            line += " reason=" + "; ".join(self.reasons)
        return line


@dataclass
class Report:
    entries: list[EntryResult] = field(default_factory=list)

    @property
    def passed(self) -> int:
        return sum(1 for e in self.entries if e.passed)

    @property
    def failed(self) -> int:
        return len(self.entries) - self.passed

    def to_text(self) -> str:
        lines = [e.text_line() for e in self.entries]
        lines.append(f"entries={len(self.entries)} pass={self.passed} "
                     f"fail={self.failed}")
        return "\n".join(lines) + "\n"


def _check_against_expect(entry: dict, result: CandidateResult,
                          root: Path, roots) -> list[str]:
    reasons: list[str] = []
    expect = entry["expect"]
    exe = entry["execution"]
    if result.verdict == "error":
        reasons.append(f"candidate-error: {result.stderr.strip()[:160] or 'no detail'}")
        return reasons
    if result.verdict != expect["verdict"]:
        reasons.append(f"verdict: expected {expect['verdict']}, "
                       f"got {result.verdict}")
    if expect.get("primary_code") is not None:
        if result.primary_code != expect["primary_code"]:
            reasons.append(f"primary: expected {expect['primary_code']}, "
                           f"got {result.primary_code or '-'}")
    if entry["diagnostics"].get("require_at_least_one") and not result.diagnostics:
        reasons.append("diagnostics: illegal verdict requires >=1 diagnostic")
    if exe.get("exit_code") is not None and result.exit_code is not None:
        if result.exit_code != exe["exit_code"]:
            reasons.append(f"exit_code: expected {exe['exit_code']}, "
                           f"got {result.exit_code}")
    expected_obs = exe.get("observations")
    if isinstance(expected_obs, dict) and expected_obs:
        for key, want in expected_obs.items():
            got = result.observations.get(key)
            if isinstance(want, str) and isinstance(got, str):
                if normalize_text(got, roots) != normalize_text(want, roots):
                    reasons.append(f"observations.{key}: differs from manifest")
            elif got != want:
                reasons.append(f"observations.{key}: differs from manifest")
    if exe.get("stage") == "run" and exe.get("stdout_golden"):
        golden_path = root / exe["stdout_golden"]
        if golden_path.is_file():
            golden = golden_path.read_text(encoding="utf-8")
            got = normalize_text(result.stdout, roots)
            if got != normalize_text(golden, roots):
                reasons.append("stdout: normalized output differs from golden")
    return reasons


def run_manifest(root: Path, manifest: dict, executor, *, disguises: bool = True,
                 levels: set[str] | None = None,
                 ids: set[str] | None = None) -> Report:
    """Run a candidate executor over the manifest.  Executor receives
    (src_path, entry, variant_name); variant_name is 'base' for the
    real fixture path, else the disguise variant name with src_path
    inside a per-entry temporary directory."""
    root = Path(root).resolve()
    roots = [root, Path.cwd()]
    report = Report()
    for entry in manifest["entries"]:
        if levels and entry["level"] not in levels:
            continue
        if ids and entry["id"] not in ids:
            continue
        reasons: list[str] = []
        base_src = root / entry["path"]
        base = executor(base_src, entry, "base")
        reasons += _check_against_expect(entry, base, root, roots)
        variants_run = 0
        variant_names = (entry.get("disguise", {}).get("variants", [])
                         if disguises else [])
        if variant_names and "error" not in [r.split(":")[0] for r in reasons]:
            raw = base_src.read_bytes()
            with tempfile.TemporaryDirectory(prefix="nova-disguise-") as td:
                for name in variant_names:
                    variants_run += 1
                    data = disguise_bytes(name, raw)
                    fname = (f"disguise-{base_src.name}" if name == "rename-file"
                             else f"{base_src.stem}-{name}.nova")
                    vpath = Path(td) / fname
                    vpath.write_bytes(data)
                    got = executor(vpath, entry, name)
                    vreasons = _check_against_expect(entry, got, root, roots)
                    if vreasons:
                        reasons.append(f"variant {name}: " + "; ".join(vreasons))
                    if (got.verdict, got.primary_code) != (base.verdict, base.primary_code):
                        reasons.append(
                            f"variant {name}: disguise invariant violated "
                            f"(base {(base.verdict, base.primary_code)}, "
                            f"variant {(got.verdict, got.primary_code)})")
        report.entries.append(EntryResult(
            entry_id=entry["id"], path=entry["path"], level=entry["level"],
            kind=entry["kind"], passed=not reasons, reasons=reasons,
            verdict=base.verdict, primary_code=base.primary_code,
            variants_run=variants_run))
    return report


# ---------------------------------------------------------------- gates

GATE0_LEGAL_MIN = 50
GATE0_ILLEGAL_MIN = 50


@dataclass
class GateLine:
    name: str
    passed: bool
    detail: str

    def text(self) -> str:
        return f"GATE {self.name} {'PASS' if self.passed else 'FAIL'} {self.detail}"


def evaluate_gates(manifest: dict, corpus_errors: list[str],
                   signature_state: str, report: Report | None) -> dict[str, GateLine]:
    """signature_state: 'valid' | 'unsigned' | 'invalid' | 'unverifiable'.
    report None means no candidate was run (coverage-only gates)."""
    entries = manifest.get("entries", [])
    legal = sum(1 for e in entries if e.get("kind") == "legal")
    illegal = sum(1 for e in entries if e.get("kind") == "illegal")
    gates: dict[str, GateLine] = {}
    gates["corpus"] = GateLine(
        "corpus", not corpus_errors,
        f"errors={len(corpus_errors)}" + (f" first={corpus_errors[0]}" if corpus_errors else ""))
    gates["count"] = GateLine(
        "count", legal >= GATE0_LEGAL_MIN and illegal >= GATE0_ILLEGAL_MIN,
        f"legal={legal}/{GATE0_LEGAL_MIN} illegal={illegal}/{GATE0_ILLEGAL_MIN}")
    gates["signed"] = GateLine(
        "signed", signature_state == "valid",
        f"signature={signature_state}")
    uncovered = [e["id"] for e in entries
                 if not e.get("disguise", {}).get("variants")]
    if report is not None:
        broken = [e.entry_id for e in report.entries if e.reasons and
                  any("disguise invariant" in r or r.startswith("variant ")
                      for r in e.reasons)]
        gates["disguise"] = GateLine(
            "disguise", not uncovered and not broken,
            f"coverage=all uncovered={len(uncovered)} broken={len(broken)}")
        for name, lvls in (("candidate-cl01", {"CL-0", "CL-1"}),
                           ("candidate-cl2", {"CL-2"}),
                           ("candidate-cl3", {"CL-3"})):
            sel = [e for e in report.entries if e.level in lvls]
            gates[name] = GateLine(
                name, bool(sel) and all(e.passed for e in sel),
                f"entries={len(sel)} pass={sum(e.passed for e in sel)}")
    else:
        gates["disguise"] = GateLine(
            "disguise", not uncovered,
            f"coverage-only (no candidate) uncovered={len(uncovered)}")
        for name in ("candidate-cl01", "candidate-cl2", "candidate-cl3"):
            gates[name] = GateLine(name, False, "no candidate run")
    gates["gate0"] = GateLine(
        "gate0",
        gates["corpus"].passed and gates["count"].passed
        and gates["signed"].passed and gates["disguise"].passed,
        "corpus+count+signed+disguise")
    return gates
