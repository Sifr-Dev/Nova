#!/usr/bin/env python3
"""Run every conformance fixture through every available engine and
write an honest per-engine status report (``conformance/STATUS.md``).

Engines (all in-repo, no network):
  * ``rust-lexer``  -- ``nova-lexer`` crate (``src/lexer``).  The crate
    has no binary, so this script builds a throwaway harness crate in a
    temp dir with a path dependency on ``src/lexer``; the harness calls
    ``lex_bytes`` and checks ``verify_lossless()``.
  * ``rust-parser`` -- ``nova-parser`` binary (``src/parser``), built
    with ``cargo build --offline`` if needed.  Its own internal lexer
    (``src/parser/src/lexer.rs``) is what runs here, exactly as the
    binary ships.
  * ``python-checker`` -- ``src/checker`` skeleton (``check_source``).
  * ``python-oracle`` -- ``src/oracle`` tree-walk interpreter
    (``run_source`` with a recording ``FakeWorld``).
  * ``python-codegen`` -- ``src/codegen`` subset compiler
    (``compile_source`` to a temp ELF, then execute it).

Corpus: the 113 entries of ``conformance/manifest.json``
(50 legal-dir = 47 ``legal`` + 3 ``panic`` verdicts, 63 ``illegal``).
Fixture sha256s are re-checked against the manifest.

Pass / fail / unsupported (per engine; see STATUS.md for prose):

  * rust-lexer:  ``pass`` = lexed losslessly (any verdict -- illegal
    fixtures are CL-1..3 violations and are *expected* to lex fine);
    ``fail`` = lexed but not lossless, or engine crash;
    ``unsupported`` = LEX diagnostic.
  * rust-parser: ``pass`` = parsed (CST emitted; again any verdict --
    the parser does not enforce CL-1+ semantics, so "parsed illegal"
    fixtures are listed separately and are NOT a verdict pass);
    ``fail`` = engine crash/panic (exit other than 0/2);
    ``unsupported`` = parse error (exit 2, SV/E-DYN code).
  * python-checker: ``pass`` = verdict reached by the checker itself
    (legal/panic with no diagnostics, illegal with diagnostics);
    ``fail`` = checker verdict contradicts the manifest (legal with
    diagnostics, illegal with none) or engine exception;
    ``unsupported`` = ParseError from the checker's subset parser
    (a coincidental parse rejection of an illegal fixture is NOT
    credited as a checker pass).
  * python-oracle: ``pass`` = execution matches the manifest
    (legal runs ok and stdout == golden when one is pinned; panic
    traps at 101 with stdout == golden);
    ``fail`` = executed but contradicts the manifest (illegal runs
    ok, legal traps semantically, output mismatch, panic fixture
    completes);
    ``unsupported`` = subset ParseError, ``no-main``/``unbound``/
    ``step-limit`` traps, or any runtime trap on an illegal fixture
    (the oracle is not a checker; a runtime trap is not a credited
    static rejection).
  * python-codegen: ``pass`` = compiles AND the emitted ELF runs as
    the manifest expects (exit code and stdout/golden);
    ``fail`` = compiles but runs contrary to the manifest (including
    compiling an illegal fixture) or engine exception/timeout;
    ``unsupported`` = ParseError (largely inherited from the checker
    subset parser codegen reuses) or CodegenError (outside the
    codegen subset).

Usage:
    python3 tools/conformance_status.py [--root DIR] [--out PATH]
        [--json-out PATH] [--no-write] [--engines a,b,c]

Default writes ``<root>/conformance/STATUS.md`` and prints a summary.
Exit 0 when the report was produced (engine failures are data, not a
script failure); exit 2 on corpus/manifest problems.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

ENGINES = ("rust-lexer", "rust-parser", "python-checker",
           "python-oracle", "python-codegen")
PASS, FAIL, UNSUPPORTED = "pass", "fail", "unsupported"

ENGINE_SOURCE_FILES = {
    "rust-lexer": ("src/lexer/lib.rs", "src/lexer/Cargo.toml"),
    "rust-parser": ("src/parser/src/main.rs", "src/parser/src/lib.rs",
                    "src/parser/src/lexer.rs", "src/parser/src/parser.rs",
                    "src/parser/src/cst.rs", "src/parser/src/error.rs",
                    "src/parser/Cargo.toml"),
    "python-checker": ("src/checker/lexer.py", "src/checker/parser.py",
                       "src/checker/checker.py", "src/checker/ast_nodes.py"),
    "python-oracle": ("src/oracle/lexer.py", "src/oracle/parser.py",
                      "src/oracle/interpreter.py", "src/oracle/ast_nodes.py",
                      "src/runtime/scheduler.py"),
    "python-codegen": ("src/codegen/compiler.py", "src/codegen/frontend.py",
                       "src/codegen/folding.py", "src/checker/parser.py",
                       "src/checker/lexer.py", "src/checker/ast_nodes.py",
                       "tools/elf_emitter.py"),
}


def engine_fingerprints(root: Path) -> dict[str, dict[str, str]]:
    """sha256[:12] of each engine's source files at run time.

    The report is a snapshot: if an engine source is edited later the
    fingerprint in an older STATUS.md will no longer match the tree,
    which is exactly how a reader knows to regenerate it.
    """
    out: dict[str, dict[str, str]] = {}
    for engine, files in ENGINE_SOURCE_FILES.items():
        entry: dict[str, str] = {}
        for rel in files:
            p = root / rel
            entry[rel] = (hashlib.sha256(p.read_bytes()).hexdigest()[:12]
                          if p.is_file() else "MISSING")
        out[engine] = entry
    return out


ENGINE_BLURB = {
    "rust-lexer": (
        "nova-lexer crate (`lex_bytes` + `verify_lossless`, via a temp "
        "harness crate the script builds with a path dep on "
        "`src/lexer`). Stage = lexing only: lexing an illegal fixture "
        "successfully is expected, not a verdict pass."),
    "rust-parser": (
        "`nova-parser` binary (recursive-descent CST subset, its own "
        "lexer in `src/parser/src/lexer.rs`). Stage = syntax only: it "
        "does not reject CL-1+ semantic illegality and does not emit "
        "NOVA-* primary codes. A Rust panic is a `fail` (engine bug)."),
    "python-checker": (
        "`src/checker` skeleton: own subset lexer/parser + "
        "type/effect/borrow checker (current subset: "
        "`src/checker/README.md`). Only checker-issued diagnostics "
        "count as a rejection; subset ParseErrors are `unsupported`, "
        "never pass."),
    "python-oracle": (
        "`src/oracle` tree-walk interpreter (own subset parser; "
        "current subset: `src/oracle/README.md`). It is not a "
        "checker: illegal fixtures it cannot parse/run are "
        "`unsupported`, not pass; illegal fixtures it runs to "
        "completion are `fail`."),
    "python-codegen": (
        "`src/codegen` subset compiler to direct ELF (current subset: "
        "`src/codegen/compiler.py` docstring), reusing the checker "
        "subset parser; compiled ELFs are executed in a temp dir and "
        "stdout/exit are compared with the manifest golden. Compiling "
        "an illegal fixture is `fail`; subset Parse/CodegenErrors are "
        "`unsupported`, not pass."),
}


# --------------------------------------------------------------------------
# corpus

@dataclass
class Fixture:
    id: str
    rel_path: str
    verdict: str          # legal | illegal | panic
    kind_dir: str         # legal | illegal (directory)
    level: str
    primary: str | None
    stage: str            # accept | run | check
    golden: bytes | None  # pinned stdout, if any
    text: str
    path: Path


@dataclass
class Result:
    category: str         # pass | fail | unsupported
    group: str            # short normalised reason group
    detail: str = ""      # truncated engine message / evidence


def load_corpus(root: Path) -> tuple[list[Fixture], dict, list[str]]:
    manifest_path = root / "conformance" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    fixtures: list[Fixture] = []
    problems: list[str] = []
    for e in manifest["entries"]:
        p = root / e["path"]
        raw = p.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        if sha != e["sha256"]:
            problems.append(f"{e['id']}: sha256 mismatch vs manifest")
        golden_rel = (e.get("execution") or {}).get("stdout_golden")
        golden = (root / golden_rel).read_bytes() if golden_rel else None
        fixtures.append(Fixture(
            id=e["id"], rel_path=e["path"], verdict=e["expect"]["verdict"],
            kind_dir=e["kind"], level=e["level"],
            primary=e["expect"].get("primary_code"),
            stage=e["execution"]["stage"], golden=golden,
            text=raw.decode("utf-8-sig"), path=p))
    return fixtures, manifest, problems


# --------------------------------------------------------------------------
# reason grouping

def _source_line(text: str, line_no: int | None) -> str:
    if not line_no:
        return ""
    lines = text.splitlines()
    return lines[line_no - 1] if 1 <= line_no <= len(lines) else ""


def group_parse_message(code: str | None, message: str,
                        source_text: str, line_no: int | None) -> str:
    """Normalise a subset-parser error into a reason group."""
    msg = message or ""
    line = _source_line(source_text, line_no)
    if code == "SV201" or "missing ';'" in msg or "missing `;`" in msg:
        if "alloc[" in line:
            return "SV201 missing ';' — `alloc[...]` slice form"
        if "{" in line:
            return ("SV201 missing ';' — trailing-block/closure call "
                    "form `f(...) { ... }`")
        return "SV201 missing ';' after simple statement"
    m = (re.search(r"expected (?:'fn'|`fn`), got '?IDENT'? "
                   r"\('([^']+)'\)", msg)
         or re.search(r"expected (?:'fn'|`fn`), got '([^']+)' \('", msg))
    if m:
        return (f"top-level `{m.group(1)}` declaration — subset parser "
                "accepts `fn` items only")
    if "'wcet'" in msg or '"wcet"' in msg:
        return "`wcet[...]` annotation syntax — outside subset parsers"
    if "unexpected character '|'" in msg or 'unexpected character "|" ' in msg \
            or "unexpected character '|'" in msg:
        return "closure `|x| ...` — '|' unexpected in subset parsers"
    if "unexpected character" in msg and ("'\"'" in msg or "\"'\"" in msg
                                          or '"\'"' in msg):
        return "char literal `'…'` — not in subset lexers"
    if "got '['" in msg or "got LBracket" in msg or 'got "["' in msg \
            or "got '[' (" in msg:
        return ("square-bracket slice syntax `[` (indexed types, "
                "`alloc[...]`, generic `f[...](...)`)")
    if "expected '>'" in msg and "'>>'" in msg:
        return "nested-generic close `>>` — subset parser splits it wrongly"
    if "got '::'" in msg or "DoubleColon" in msg:
        return "path syntax `::` (e.g. `Duration::millis_const(...)`)"
    if "got ':'" in msg or "got Colon" in msg:
        return "labelled argument `name:` (e.g. `capacity:`/`on:`)"
    if "got '.'" in msg or "got Dot" in msg:
        return "leading-dot pattern `.Variant` in match patterns"
    if "expected expression" in msg and "'['" in msg:
        return ("square-bracket slice syntax `[` (indexed types, "
                "`alloc[...]`, generic `f[...](...)`)")
    if "expected expression" in msg and "'?'" in msg:
        return ("postfix `?` on slice call — outside subset expression "
                "parser")
    if "expected expression" in msg and "'&'" in msg:
        return "borrow/reference expression — outside subset parser here"
    if "expected expression" in msg and "'{'" in msg:
        return "trailing-closure/block expression — outside subset parser"
    m = re.search(r"expected expression, got '([^']+)'", msg)
    if m:
        return (f"expected expression, got '{m.group(1)}' — construct "
                "outside subset parser")
    if "expected a type" in msg:
        return "expected a type — indexed/nested type syntax"
    if "expected '{'" in msg or "expected `{`" in msg:
        return "expected '{' — block/annotation form outside subset"
    if "expected '(' after function name" in msg or \
            "expected `(` after function name" in msg:
        return ("square-bracket slice syntax `[` after fn name "
                "(generic fn `f[T](...)`)")
    if "expected '=' in let" in msg or "expected '=', got" in msg:
        return ("square-bracket slice syntax `[` in let type "
                "(`Array[...]`/`Bytes[...]`)")
    if code:
        head = re.split(r"[;:]", msg)[0].strip()
        return f"{code} {head[:70]}"
    head = re.split(r"[;:]", msg)[0].strip()
    return head[:80] or "parse error"


def group_trap(kind: str, message: str) -> str:
    if kind == "no-main":
        return ("no `fn main()` — slice fragment (oracle requires main)")
    if kind == "unbound":
        m = re.search(r"unbound name '([^']+)'", message)
        name = m.group(1) if m else "?"
        return f"unbound name '{name}' — slice builtin not in oracle subset"
    if kind == "step-limit":
        return "step-limit (oracle fuel exhausted)"
    return f"trap:{kind}"


def truncate(s: str, n: int = 160) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


# --------------------------------------------------------------------------
# rust engines

_LEX_HARNESS_MAIN = r"""
use std::io::Read;
fn main() {
    let path = std::env::args().nth(1).unwrap_or_else(|| "-".into());
    let bytes: Vec<u8> = if path == "-" {
        let mut b = Vec::new();
        std::io::stdin().read_to_end(&mut b).unwrap();
        b
    } else {
        std::fs::read(&path).expect("read fixture")
    };
    match nova_lexer::lex_bytes(&bytes) {
        Ok(f) => {
            if f.verify_lossless() {
                println!("OK tokens={}", f.significant().len());
            } else {
                println!("NOTLOSSLESS");
                std::process::exit(3);
            }
        }
        Err(e) => {
            eprintln!("{}", e);
            std::process::exit(2);
        }
    }
}
"""


def _cargo_env() -> dict:
    env = dict(os.environ)
    env["CARGO_NET_OFFLINE"] = "true"
    return env


def version_of(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return truncate((r.stdout or r.stderr).strip(), 80) or "unknown"
    except Exception:
        return "unavailable"


def build_lexer_harness(root: Path, tmp: Path) -> tuple[Path | None, str]:
    # Cache the throwaway harness under the system temp dir keyed by the
    # lexer sources, so repeat runs do not pay a cold cargo build.
    digest = hashlib.sha256()
    for name in ("lib.rs", "Cargo.toml"):
        digest.update((root / "src" / "lexer" / name).read_bytes())
    cache = Path(tempfile.gettempdir()) / f"nova-lex-harness-{digest.hexdigest()[:16]}"
    cached = cache / "target" / "debug" / "nova-lex-probe"
    if cached.is_file():
        return cached, f"temp harness crate at {cache} against src/lexer"
    crate = cache
    (crate / "src").mkdir(parents=True, exist_ok=True)
    lexer_dir = (root / "src" / "lexer").resolve()
    (crate / "Cargo.toml").write_text(textwrap.dedent(f"""\
        [package]
        name = "nova-lex-probe"
        version = "0.1.0"
        edition = "2021"
        [dependencies]
        nova-lexer = {{ path = "{lexer_dir}" }}
        """), encoding="utf-8")
    (crate / "src" / "main.rs").write_text(_LEX_HARNESS_MAIN,
                                           encoding="utf-8")
    r = subprocess.run(
        ["cargo", "build", "--quiet", "--manifest-path",
         str(crate / "Cargo.toml")],
        capture_output=True, text=True, timeout=600, env=_cargo_env())
    binary = crate / "target" / "debug" / "nova-lex-probe"
    if r.returncode != 0 or not binary.is_file():
        detail = truncate((r.stderr or r.stdout), 300)
        return None, f"lexer harness build failed (cargo rc={r.returncode}): {detail}"
    return binary, f"temp harness crate at {cache} against src/lexer"


def run_rust_lexer(fixtures, root, tmp) -> tuple[dict[str, Result], str]:
    binary, note = build_lexer_harness(root, tmp)
    results: dict[str, Result] = {}
    if binary is None:
        for f in fixtures:
            results[f.id] = Result(UNSUPPORTED, "lexer harness unavailable", note)
        return results, note
    for f in fixtures:
        try:
            r = subprocess.run([str(binary), str(f.path)], capture_output=True,
                               text=True, timeout=30)
        except subprocess.TimeoutExpired:
            results[f.id] = Result(FAIL, "lexer timeout (>30s)", "")
            continue
        if r.returncode == 0 and r.stdout.startswith("OK"):
            results[f.id] = Result(PASS, "lexed losslessly",
                                   truncate(r.stdout.strip()))
        elif r.returncode == 3:
            results[f.id] = Result(FAIL, "lexed but NOT lossless", "")
        elif r.returncode == 2:
            err = r.stderr.strip()
            code = err.split()[0] if err.split() else "LEX?"
            results[f.id] = Result(UNSUPPORTED, f"lex error {code}",
                                   truncate(err))
        else:
            results[f.id] = Result(
                FAIL, f"lexer crash (exit {r.returncode})",
                truncate(r.stderr.strip()))
    return results, note


def run_rust_parser(fixtures, root) -> tuple[dict[str, Result], str]:
    manifest = root / "src" / "parser" / "Cargo.toml"
    r = subprocess.run(["cargo", "build", "--quiet",
                        "--manifest-path", str(manifest)],
                       capture_output=True, text=True, timeout=600,
                       env=_cargo_env())
    binary = root / "src" / "parser" / "target" / "debug" / "nova-parser"
    results: dict[str, Result] = {}
    if r.returncode != 0 or not binary.is_file():
        note = (f"nova-parser build failed (cargo rc={r.returncode}): "
                + truncate(r.stderr or r.stdout, 300))
        for f in fixtures:
            results[f.id] = Result(UNSUPPORTED, "parser binary unavailable", note)
        return results, note
    note = "cargo build --offline (--quiet) ok; binary src/parser/target/debug/nova-parser"
    for f in fixtures:
        try:
            r = subprocess.run([str(binary), str(f.path)], capture_output=True,
                               text=True, timeout=30)
        except subprocess.TimeoutExpired:
            results[f.id] = Result(FAIL, "parser timeout (>30s)", "")
            continue
        if r.returncode == 0:
            results[f.id] = Result(PASS, "parsed (CST emitted, lossless assert ok)", "")
        elif r.returncode == 2:
            err = r.stderr.strip()
            m = re.match(r"(\S+) (\d+):(\d+): (.*)", err, re.S)
            if m:
                code, line_no, msg = m.group(1), int(m.group(2)), m.group(4)
            else:
                code, line_no, msg = None, None, err
            group = group_parse_message(code, msg, f.text, line_no)
            results[f.id] = Result(UNSUPPORTED, group, truncate(err))
        else:
            err = r.stderr.strip()
            pm = re.search(r"panicked at (src/lexer\.rs:\d+)", err)
            where = pm.group(1) if pm else err.splitlines()[0] if err else ""
            results[f.id] = Result(
                FAIL,
                f"parser crash/panic (exit {r.returncode}) at {where}",
                truncate(err))
    return results, note


# --------------------------------------------------------------------------
# python engines

def run_checker(fixtures, root) -> tuple[dict[str, Result], str]:
    src = str(root / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    results: dict[str, Result] = {}
    try:
        from checker import check_source
        from checker.lexer import ParseError as CParseError
    except Exception as e:  # pragma: no cover - import failure path
        note = f"checker import failed: {type(e).__name__}: {e}"
        for f in fixtures:
            results[f.id] = Result(UNSUPPORTED, "checker unavailable", note)
        return results, note
    for f in fixtures:
        try:
            diags = check_source(f.text)
        except CParseError as e:
            group = group_parse_message(getattr(e, "code", None),
                                        getattr(e, "message", str(e)),
                                        f.text, getattr(e, "line", None))
            results[f.id] = Result(UNSUPPORTED, group, truncate(str(e)))
            continue
        except Exception as e:
            results[f.id] = Result(
                FAIL, f"checker exception {type(e).__name__}", truncate(str(e)))
            continue
        if diags:
            codes = "+".join(sorted({d.code for d in diags}))
            group = f"checker diagnostics: {codes}"
            cat = PASS if f.verdict == "illegal" else FAIL
            results[f.id] = Result(cat, group, truncate(str(diags[0])))
        else:
            if f.verdict == "illegal":
                results[f.id] = Result(
                    FAIL, "checker accepted illegal fixture (no diagnostics)", "")
            else:
                results[f.id] = Result(PASS, "checker accepted (no diagnostics)", "")
    return results, "PYTHONPATH=src, checker.check_source in-process"


def run_oracle(fixtures, root) -> tuple[dict[str, Result], str]:
    src = str(root / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    results: dict[str, Result] = {}
    try:
        from oracle import FakeWorld, Trap, run_source
        from oracle.lexer import ParseError as OParseError
    except Exception as e:  # pragma: no cover
        note = f"oracle import failed: {type(e).__name__}: {e}"
        for f in fixtures:
            results[f.id] = Result(UNSUPPORTED, "oracle unavailable", note)
        return results, note
    for f in fixtures:
        world = FakeWorld()
        try:
            run_source(f.text, world=world)
        except OParseError as e:
            group = group_parse_message(None, getattr(e, "message", str(e)),
                                        f.text, getattr(e, "line", None))
            results[f.id] = Result(UNSUPPORTED, group, truncate(str(e)))
            continue
        except Trap as t:
            if t.kind in ("no-main", "unbound", "step-limit"):
                results[f.id] = Result(
                    UNSUPPORTED, group_trap(t.kind, t.message),
                    truncate(f"{t.kind}: {t.message}"))
            elif f.verdict == "panic":
                got = world.output.encode("utf-8")
                if f.golden is not None and got == f.golden:
                    results[f.id] = Result(
                        PASS, f"trapped as expected ({t.kind}, exit 101)",
                        truncate(f"{t.kind}: {t.message}"))
                else:
                    results[f.id] = Result(
                        FAIL, f"panic trap stdout mismatch ({t.kind})",
                        f"got {world.output!r} want {(f.golden or b'')!r}")
            elif f.verdict == "legal":
                results[f.id] = Result(
                    FAIL, f"legal fixture trapped ({t.kind})",
                    truncate(f"{t.kind}: {t.message}"))
            else:  # illegal + runtime trap: not a credited rejection
                results[f.id] = Result(
                    UNSUPPORTED,
                    f"illegal fixture trapped at runtime ({t.kind}) — "
                    "oracle is not a checker",
                    truncate(f"{t.kind}: {t.message}"))
            continue
        except Exception as e:
            results[f.id] = Result(
                FAIL, f"oracle exception {type(e).__name__}", truncate(str(e)))
            continue
        # ran to completion
        got = world.output.encode("utf-8")
        if f.verdict == "illegal":
            results[f.id] = Result(
                FAIL, "oracle ran illegal fixture to completion",
                f"stdout={world.output!r}")
        elif f.verdict == "panic":
            results[f.id] = Result(
                FAIL, "panic fixture completed instead of trapping",
                f"stdout={world.output!r}")
        elif f.golden is not None:
            if got == f.golden:
                results[f.id] = Result(PASS, "ran ok, stdout == golden", "")
            else:
                results[f.id] = Result(
                    FAIL, "ran ok but stdout != golden",
                    f"got {world.output!r} want {f.golden.decode('utf-8', 'replace')!r}")
        else:
            results[f.id] = Result(
                PASS, "ran to completion (no pinned stdout to compare)", "")
    return results, "PYTHONPATH=src, oracle.run_source in-process (FakeWorld)"


def run_codegen(fixtures, root, tmp) -> tuple[dict[str, Result], str]:
    src = str(root / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    results: dict[str, Result] = {}
    try:
        from codegen import CodegenError, compile_source
        from codegen.compiler import ParseError as GParseError
    except Exception as e:  # pragma: no cover
        note = f"codegen import failed: {type(e).__name__}: {e}"
        for f in fixtures:
            results[f.id] = Result(UNSUPPORTED, "codegen unavailable", note)
        return results, note
    outdir = tmp / "codegen-out"
    outdir.mkdir(parents=True, exist_ok=True)
    for f in fixtures:
        try:
            data = compile_source(f.text)
        except GParseError as e:
            group = group_parse_message(getattr(e, "code", None),
                                        getattr(e, "message", str(e)),
                                        f.text, getattr(e, "line", None))
            results[f.id] = Result(
                UNSUPPORTED, group + " [via checker subset parser]",
                truncate(str(e)))
            continue
        except CodegenError as e:
            results[f.id] = Result(
                UNSUPPORTED, "outside codegen subset: " + truncate(str(e), 90),
                truncate(str(e)))
            continue
        except Exception as e:
            results[f.id] = Result(
                FAIL, f"codegen exception {type(e).__name__}", truncate(str(e)))
            continue
        # compiled: execute the ELF and compare with the manifest
        exe = outdir / f.id
        exe.write_bytes(data)
        exe.chmod(0o755)
        try:
            r = subprocess.run([str(exe)], capture_output=True, timeout=5)
            rc, stdout, note = r.returncode, r.stdout, ""
        except subprocess.TimeoutExpired:
            rc, stdout, note = None, b"", "timeout after 5s running ELF"
        if f.verdict == "illegal":
            results[f.id] = Result(
                FAIL, "compiled illegal fixture to ELF",
                f"ELF {len(data)} bytes, run exit={rc} stdout={stdout!r} {note}".strip())
        elif rc is None:
            results[f.id] = Result(FAIL, "compiled ELF timed out", note)
        elif f.verdict == "panic":
            if rc == 101 and (f.golden is None or stdout == f.golden):
                results[f.id] = Result(PASS, "compiled; ELF trapped (101) as expected", "")
            else:
                results[f.id] = Result(
                    FAIL, "compiled panic fixture but ELF did not trap 101",
                    f"exit={rc} stdout={stdout!r}")
        else:  # legal
            if rc == 0 and (f.golden is None or stdout == f.golden):
                group = ("compiled; ELF ran ok, stdout == golden"
                         if f.golden is not None else
                         "compiled; ELF ran ok (no pinned stdout)")
                results[f.id] = Result(PASS, group, "")
            else:
                results[f.id] = Result(
                    FAIL, "compiled but ELF run contradicts manifest",
                    f"exit={rc} stdout={stdout!r} want={f.golden!r}")
    return results, ("compile_source in-process; ELFs executed in temp dir "
                     "(5s timeout); parser inherited from src/checker")


# --------------------------------------------------------------------------
# aggregation + rendering

def md_cell(s) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


@dataclass
class EngineReport:
    name: str
    note: str
    results: dict[str, Result] = field(default_factory=dict)

    def counts(self) -> Counter:
        return collections.Counter(r.category for r in self.results.values())

    def crosstab(self, fixtures) -> dict[str, Counter]:
        by = {f.id: f for f in fixtures}
        tab: dict[str, Counter] = {}
        for fid, r in self.results.items():
            tab.setdefault(by[fid].verdict, collections.Counter())[r.category] += 1
        return tab

    def groups(self, fixtures):
        by = {f.id: f for f in fixtures}
        groups: dict[tuple[str, str], dict] = {}
        for fid, r in self.results.items():
            key = (r.category, r.group)
            g = groups.setdefault(key, {"ids": [], "verdicts": collections.Counter()})
            g["ids"].append(fid)
            g["verdicts"][by[fid].verdict] += 1
        return groups


def render_markdown(root, fixtures, manifest, problems, reports,
                    versions, fingerprints=None) -> str:
    byv = collections.Counter(f.verdict for f in fixtures)
    bys = collections.Counter(f.stage for f in fixtures)
    byl = collections.Counter(f.level for f in fixtures)
    chain = manifest.get("chain", {})
    out: list[str] = []
    out.append("# Nova conformance — engine status (113 fixtures)")
    out.append("")
    out.append(f"Generated by `tools/conformance_status.py` "
               f"(regenerate: `python3 tools/conformance_status.py`). "
               f"Corpus: `conformance/manifest.json` entries={len(fixtures)} "
               f"chain_count={chain.get('count')} "
               f"chain_head=`{chain.get('head')}`.")
    out.append("")
    out.append(f"Verdicts: legal={byv.get('legal', 0)} "
               f"panic={byv.get('panic', 0)} illegal={byv.get('illegal', 0)}. "
               f"Stages: accept={bys.get('accept', 0)} run={bys.get('run', 0)} "
               f"check={bys.get('check', 0)}. Levels: " +
               " ".join(f"{k}={byl.get(k, 0)}" for k in sorted(byl)) + ".")
    if problems:
        out.append("")
        out.append("**Corpus problems:** " + "; ".join(problems))
    else:
        out.append("All fixture sha256s match the manifest.")
    out.append("")
    out.append("> **Honest headline:** no engine passes the corpus as a "
               "checker/compiler. The Rust lexer passes at the lexing "
               "stage only; every other engine is a documented subset "
               "and leaves most fixtures `unsupported` (or `fail`). "
               "Coincidental subset-parse rejections of illegal "
               "fixtures are **not** credited as passes anywhere below.")
    out.append("")
    out.append("## Summary (pass / fail / unsupported per engine)")
    out.append("")
    out.append("| engine | pass | fail | unsupported | total |")
    out.append("|---|---:|---:|---:|---:|")
    for rep in reports:
        c = rep.counts()
        out.append(f"| {rep.name} | {c.get(PASS, 0)} | {c.get(FAIL, 0)} | "
                   f"{c.get(UNSUPPORTED, 0)} | {sum(c.values())} |")
    out.append("")
    out.append("Definitions (see script docstring for the full contract):")
    out.append("")
    for rep in reports:
        out.append(f"- **{rep.name}** — {ENGINE_BLURB[rep.name]}")
        out.append(f"  - Run note: {rep.note}.")
    out.append("")
    out.append("Versions: " + "; ".join(f"{k}={v}" for k, v in versions.items()) + ".")
    out.append("")
    if fingerprints:
        out.append("Engine sources at run time (sha256[:12]; a mismatch "
                   "against the tree means this report is stale — regenerate):")
        out.append("")
        for rep in reports:
            fp = fingerprints.get(rep.name, {})
            out.append(f"- **{rep.name}**: " +
                       ", ".join(f"`{rel}`={h}" for rel, h in fp.items()))
        out.append("")
    n_pinned = sum(1 for f in fixtures if f.primary)
    out.append(f"Pinned primary codes: {n_pinned} fixtures carry a "
               "`NOVA-*` primary in the manifest. No engine below emits "
               "NOVA-* primaries (Rust parser: SV/E-DYN; Python checker: "
               "its skeleton codes such as `MISSING_EFFECT`), so primary-"
               "code agreement is 0 for every engine — verdict counts "
               "above do not claim primary-code matches.")
    out.append("")

    for rep in reports:
        c = rep.counts()
        out.append(f"## {rep.name}: pass={c.get(PASS, 0)} "
                   f"fail={c.get(FAIL, 0)} unsupported={c.get(UNSUPPORTED, 0)}")
        out.append("")
        tab = rep.crosstab(fixtures)
        out.append("| verdict | pass | fail | unsupported |")
        out.append("|---|---:|---:|---:|")
        for verdict in ("legal", "panic", "illegal"):
            row = tab.get(verdict, collections.Counter())
            out.append(f"| {verdict} | {row.get(PASS, 0)} | {row.get(FAIL, 0)} "
                       f"| {row.get(UNSUPPORTED, 0)} |")
        out.append("")
        if rep.name in ("rust-lexer", "rust-parser"):
            stage_word = "lexed" if rep.name == "rust-lexer" else "parsed"
            ill_pass = tab.get("illegal", {}).get(PASS, 0)
            out.append(f"Stage note: of the {c.get(PASS, 0)} passes, "
                       f"{ill_pass} are illegal-verdict fixtures this "
                       f"stage {stage_word} successfully. That is "
                       "stage-correct (their illegality is CL-1..3, a "
                       "checker job), not a verdict pass.")
            out.append("")
        fails = sorted(fid for fid, r in rep.results.items()
                       if r.category == FAIL)
        passes = sorted(fid for fid, r in rep.results.items()
                        if r.category == PASS)
        if len(passes) > 20:
            out.append(f"- pass ids ({len(passes)}): all listed in the "
                       "per-fixture matrix below")
        else:
            out.append(f"- pass ids ({len(passes)}): " +
                       (", ".join(f"`{i}`" for i in passes) if passes else "—"))
        out.append(f"- fail ids ({len(fails)}): " +
                   (", ".join(f"`{i}`" for i in fails) if fails else "—"))
        out.append("")
        out.append("Reason groups:")
        out.append("")
        out.append("| category | reason group | n | legal/panic/illegal | examples |")
        out.append("|---|---|---:|---|---|")
        groups = rep.groups(fixtures)
        for (cat, group), g in sorted(groups.items(),
                                      key=lambda kv: (kv[0][0], -len(kv[1]["ids"]), kv[0][1])):
            v = g["verdicts"]
            examples = ", ".join(f"`{i}`" for i in sorted(g["ids"])[:4])
            if len(g["ids"]) > 4:
                examples += f" (+{len(g['ids']) - 4} more, see matrix)"
            out.append(f"| {cat} | {md_cell(group)} | {len(g['ids'])} | "
                       f"{v.get('legal', 0)}/{v.get('panic', 0)}/{v.get('illegal', 0)} "
                       f"| {examples} |")
        out.append("")

    out.append("## Per-fixture matrix")
    out.append("")
    out.append("`pass`/`fail`/`unsupported` per engine, in manifest order. "
               "See reason groups above for why.")
    out.append("")
    header = "| id | verdict | level | primary | " + " | ".join(r.name for r in reports) + " |"
    out.append(header)
    out.append("|---|---|---|---|" + "---|" * len(reports))
    for f in fixtures:
        cells = []
        for rep in reports:
            r = rep.results.get(f.id)
            cells.append(r.category if r else "?")
        out.append(f"| `{f.id}` | {f.verdict} | {f.level} | "
                   f"{f.primary or '—'} | " + " | ".join(cells) + " |")
    out.append("")
    out.append("## Method & limitations")
    out.append("")
    out.append("- Fixtures and goldens come from "
               "`conformance/manifest.json` only (113 entries); "
               "`conformance/disguised/` generated variants are not "
               "source fixtures and are not run here.")
    out.append("- Python engines run in-process with `PYTHONPATH=<root>/src` "
               "added by the script; oracle output is the recording "
               "FakeWorld's printed lines, codegen ELFs are executed "
               "with a 5s timeout in a temp dir.")
    out.append("- Rust lexer: temp harness crate (path dep on "
               "`src/lexer`, zero-dependency, `--offline`); "
               "`lex_bytes` + `verify_lossless()`. Rust parser: "
               "`cargo build --offline` of `src/parser`, then the "
               "`nova-parser` binary per fixture (CST stdout discarded).")
    out.append("- codegen reuses the checker subset parser, so its "
               "parse-unsupported groups overlap the checker's by "
               "construction; oracle has its own subset parser.")
    out.append("- Several slice fixtures use provisional pre-grammar "
               "surface syntax (square-bracket indexed types "
               "`Array[i64, 3]`, `alloc[ScopeArena]`, trailing-block "
               "`timeout(...) { ... }`/`par_map(...) { |x| ... }`, "
               "`wcet[...]`). Where those disagree with GRAMMAR.md the "
               "grammar wins for the language, but these fixtures are "
               "what the engines above actually receive — hence the "
               "large `unsupported` counts. That is a corpus/engine "
               "subset mismatch, reported as-is.")
    out.append("- Timeout: 30s per Rust subprocess, 5s per codegen ELF; "
               "oracle fuel is its built-in 1,000,000-step limit.")
    out.append("- Machine-readable details (per-fixture group + engine "
               "message): rerun with `--json-out PATH`.")
    out.append("")
    return "\n".join(out)


def to_jsonable(root, fixtures, manifest, problems, reports, versions,
                fingerprints=None):
    engines = {}
    for rep in reports:
        groups = {}
        for (cat, group), g in rep.groups(fixtures).items():
            groups.setdefault(group, {"category": cat, "ids": sorted(g["ids"]),
                                      "verdicts": dict(g["verdicts"])})
        engines[rep.name] = {
            "note": rep.note,
            "counts": dict(rep.counts()),
            "groups": groups,
            "results": {
                fid: {"category": r.category, "group": r.group,
                      "detail": r.detail}
                for fid, r in sorted(rep.results.items())
            },
        }
    return {
        "root": str(root),
        "generated_by": "tools/conformance_status.py",
        "versions": versions,
        "engine_sources": fingerprints or {},
        "manifest_chain": manifest.get("chain", {}),
        "problems": problems,
        "fixtures": [
            {"id": f.id, "path": f.rel_path, "verdict": f.verdict,
             "level": f.level, "primary": f.primary, "stage": f.stage}
            for f in fixtures
        ],
        "engines": engines,
    }


# --------------------------------------------------------------------------

def default_root() -> Path:
    here = Path(__file__).resolve().parent.parent
    if (here / "conformance").is_dir():
        return here
    cwd = Path.cwd().resolve()
    if (cwd / "conformance").is_dir():
        return cwd
    return here


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=None,
                    help="repo root (default: parent of tools/)")
    ap.add_argument("--out", type=Path, default=None,
                    help="STATUS.md output path "
                         "(default: <root>/conformance/STATUS.md)")
    ap.add_argument("--json-out", type=Path, default=None,
                    help="also write the full machine-readable report here")
    ap.add_argument("--no-write", action="store_true",
                    help="print the markdown to stdout instead of writing it")
    ap.add_argument("--engines", default=",".join(ENGINES),
                    help="comma list subset of: " + ",".join(ENGINES))
    args = ap.parse_args(argv)

    root = (args.root.resolve() if args.root else default_root())
    if not (root / "conformance" / "manifest.json").is_file():
        print(f"error: no conformance/manifest.json under {root}",
              file=sys.stderr)
        return 2
    selected = [e.strip() for e in args.engines.split(",") if e.strip()]
    unknown = [e for e in selected if e not in ENGINES]
    if unknown:
        print(f"error: unknown engines {unknown} (known: {list(ENGINES)})",
              file=sys.stderr)
        return 2

    fixtures, manifest, problems = load_corpus(root)
    if len(fixtures) != manifest.get("chain", {}).get("count"):
        problems.append("manifest chain count != parsed entries")

    versions = {
        "python": sys.version.split()[0],
        "cargo": version_of(["cargo", "--version"]),
        "rustc": version_of(["rustc", "--version"]),
    }

    reports: list[EngineReport] = []
    with tempfile.TemporaryDirectory(prefix="nova-conformance-status-") as td:
        tmp = Path(td)
        for name in selected:
            if name == "rust-lexer":
                results, note = run_rust_lexer(fixtures, root, tmp)
            elif name == "rust-parser":
                results, note = run_rust_parser(fixtures, root)
            elif name == "python-checker":
                results, note = run_checker(fixtures, root)
            elif name == "python-oracle":
                results, note = run_oracle(fixtures, root)
            else:
                results, note = run_codegen(fixtures, root, tmp)
            reports.append(EngineReport(name, note, results))

    fingerprints = engine_fingerprints(root)
    markdown = render_markdown(root, fixtures, manifest, problems,
                               reports, versions, fingerprints)
    if args.json_out is not None:
        payload = to_jsonable(root, fixtures, manifest, problems,
                              reports, versions, fingerprints)
        jp = args.json_out if args.json_out.is_absolute() else root / args.json_out
        jp.parent.mkdir(parents=True, exist_ok=True)
        jp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                      encoding="utf-8")

    if args.no_write:
        sys.stdout.write(markdown)
    else:
        out = args.out or (root / "conformance" / "STATUS.md")
        if not out.is_absolute():
            out = root / out
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(markdown, encoding="utf-8")
        print(f"wrote {out} ({len(fixtures)} fixtures)")
    for rep in reports:
        c = rep.counts()
        print(f"{rep.name}: pass={c.get(PASS, 0)} fail={c.get(FAIL, 0)} "
              f"unsupported={c.get(UNSUPPORTED, 0)}")
    if problems:
        print("corpus problems: " + "; ".join(problems), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
