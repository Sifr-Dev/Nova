#!/usr/bin/env python3
"""Unified ``nova`` CLI: one dispatch front-end over the Nova toolchain.

Usage (run from anywhere; ``--root`` defaults to the parent of ``tools/``,
i.e. the repository root this file lives in, or ``$NOVA_ROOT``):

    nova [--root DIR] check FILE[-]        # src/checker  (python -m checker)
    nova [--root DIR] run   FILE[-]        # src/oracle   (python -m oracle)
    nova [--root DIR] build INPUT[-] [-o OUT] [-O {0,1}]
                                         # src/codegen -> direct x86-64 ELF
    nova [--root DIR] fmt [--check|--write|--format] [--strict|--json|-q]
                              [FILE...]    # tools/nova_fmt.py
    nova [--root DIR] lint [--json] [--strict] [PATH...]
                                         # tools/migrate_lint.py +
                                         # tools/race_check.py +
                                         # tools/security_audit.py
    nova [--root DIR] test [-s DIR] [-t DIR] [-p PATTERN] [TARGET...]
                                         # python -m unittest (discover)
    nova [--root DIR] conformance [--list|--json] [--manifest-out PATH]
                                         # tools/run_conformance.py
    nova [--root DIR] gate [--gate NAME]... [--pubkey-file PATH]
                              [--key-file PATH] [--key-env NAME]
                              [--require-signature] [--manifest PATH]
                              [--candidate CMD] [--timeout SEC]
                                         # python -m nova_conformance gate

Dispatch is by subprocess (``sys.executable``) so exit codes, streaming
output and stdin handling are exactly those of the underlying tools.
``PYTHONPATH`` is prepended with ``<root>/src`` and ``<root>`` for every
child; the child inherits the caller's cwd, so relative ``FILE``/``PATH``
arguments resolve against the invocation directory.  Signing-related
environment variables (``NOVA_SIGN_PUBKEY_FILE``, ``NOVA_SIGN_KEY_FILE``,
``NOVA_CONFORMANCE_KEY``) are inherited by ``gate`` unchanged.

Subcommand notes:

* ``check`` forwards ``src/checker`` verbatim.  It is a subset skeleton:
  e.g. a ``main`` that prints without declaring ``IoWrite`` reports
  ``MISSING_EFFECT`` (exit 1); annotating ``main`` with ``!{IoWrite}``
  makes a checker-valid ``hello`` pass.
* ``run`` forwards ``src/oracle``; print output streams to stdout and a
  runtime trap (overflow/div0/...) still exits 101 after any output
  already printed.
* ``build`` forwards ``src/codegen``; without ``-o`` the output name is
  the input minus ``.nova`` (codegen's rule), and ``-o`` is required
  when the input is stdin.
* ``fmt``: default (and ``--check``) mode rewrites nothing.  With no
  files, ``nova_fmt.py`` scans every ``*.nova`` under its repo root.
* ``lint`` always runs all three linters (even if an earlier one
  fails) over the same paths and aggregates (see below).  With no
  paths each tool keeps its own default (migrate: repo root, race:
  ``conformance/``, security: repo root).  ``--strict`` is forwarded
  to ``security_audit`` only.  ``-`` (stdin) can only be consumed by
  the first linter, so linting stdin is not supported in practice --
  pass a file instead.
* ``test`` targets: no target discovers ``<root>/tests``; a bare stem
  (``test_nova_fmt``) runs ``tests.<stem>``; a dotted name is run as
  given; a glob runs discover with that pattern over ``<root>/tests``;
  an existing directory/file is discovered directly; ``-s/-t/-p``
  select the discover start/top-level dirs and pattern (``-p`` is for
  discover targets only).  Multiple module targets run in one
  ``unittest`` invocation; discover targets run sequentially.
* ``conformance`` forwards ``tools/run_conformance.py`` (read-only
  corpus scan; ``--root`` is the resolved nova root).
* ``gate`` forwards ``python -m nova_conformance --root ROOT gate``;
  ``--pubkey-file`` (else ``$NOVA_SIGN_PUBKEY_FILE`` /
  ``$NOVA_SIGN_KEY_FILE``) supplies the trusted Ed25519 key.

Exit codes (``nova`` propagates the underlying tool's code verbatim
except where aggregation is noted; argparse usage errors exit 2):

    ============  =====================================================
    command       meaning
    ============  =====================================================
    (nova)        0 ok | 2 usage error (argparse)
    check         0 valid | 1 checker diagnostics | 2 parse/IO error
    run           0 ok | 101 trap | 2 parse/IO error
    build         0 compiled | 2 parse/unsupported/IO error
    fmt           0 clean | 1 violations | 2 IO error
    lint          0 clean | 1 diagnostics in any linter |
                  2 usage/IO error in any linter (2 wins over 1)
    test          0 pass | 1 test failures/errors |
                  2 usage error in nova's own target resolution
    conformance   0 pass | 1 corpus scan errors / no conformance dir
    gate          0 pass | 1 gate FAIL | 2 corpus invalid |
                  3 signing failure (e.g. unsigned manifest) |
                  4 usage/IO (e.g. missing --pubkey-file)
    ============  =====================================================
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2

__all__ = ["main"]


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _default_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _resolve_root(value: str | None) -> Path:
    if value:
        return Path(value).expanduser().resolve()
    env = os.environ.get("NOVA_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    return _default_root()


def _child_env(root: Path) -> dict[str, str]:
    env = dict(os.environ)
    parts = [str(root / "src"), str(root)]
    if env.get("PYTHONPATH"):
        parts.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def _run(cmd: list[str], root: Path) -> int:
    """Run one child process (output inherited); return its exit code."""
    try:
        proc = subprocess.run(cmd, env=_child_env(root), check=False)
    except OSError as exc:
        print(f"nova: cannot run {cmd[0]}: {exc}", file=sys.stderr)
        return EXIT_USAGE
    return proc.returncode if proc.returncode >= 0 else EXIT_USAGE


def _py(*args: str) -> list[str]:
    return [sys.executable, *args]


def _worst(codes: list[int]) -> int:
    """Aggregate lint/test codes: usage (2) beats failure (1) beats ok."""
    if EXIT_USAGE in codes:
        return EXIT_USAGE
    if EXIT_FAIL in codes:
        return EXIT_FAIL
    return EXIT_OK


def _tool(root: Path, name: str) -> str:
    return str(root / "tools" / name)


# --------------------------------------------------------------------------
# test-target resolution
# --------------------------------------------------------------------------

def _existing(root: Path, target: str) -> Path | None:
    """``target`` as an existing path (cwd-relative first, then root)."""
    p = Path(target)
    if p.exists():
        return p
    q = root / target
    if q.exists():
        return q
    return None


def _test_plan(root: Path, targets: list[str], *, pattern: str | None,
               start_dir: str | None, top_dir: str | None) -> list[list[str]] | int:
    """Turn ``nova test`` arguments into unittest argv lists (or exit 2)."""
    def discover(start: str, pat: str | None) -> list[str]:
        cmd = _py("-m", "unittest", "discover", "-s", start)
        if top_dir:
            cmd += ["-t", top_dir]
        if pat:
            cmd += ["-p", pat]
        return cmd

    if start_dir is not None:
        if targets:
            print("nova test: TARGET arguments cannot be combined with "
                  "--start-dir", file=sys.stderr)
            return EXIT_USAGE
        return [discover(start_dir, pattern)]

    if not targets:
        return [discover(str(root / "tests"), pattern)]

    modules: list[str] = []
    cmds: list[list[str]] = []
    for target in targets:
        existing = _existing(root, target)
        if existing is not None and existing.is_dir():
            cmds.append(discover(str(existing), pattern))
        elif existing is not None and existing.is_file():
            cmds.append(discover(str(existing.parent), existing.name))
        elif "*" in target or "?" in target:
            if pattern:
                print("nova test: pattern target cannot be combined "
                      "with --pattern", file=sys.stderr)
                return EXIT_USAGE
            cmds.append(discover(str(root / "tests"), target))
        elif "." in target:
            if pattern:
                print("nova test: --pattern applies to discover targets "
                      "only", file=sys.stderr)
                return EXIT_USAGE
            modules.append(target)
        else:  # bare stem -> tests.<stem>
            if pattern:
                print("nova test: --pattern applies to discover targets "
                      "only", file=sys.stderr)
                return EXIT_USAGE
            modules.append(f"tests.{target}")
    if modules:
        cmds.insert(0, _py("-m", "unittest", *modules))
    return cmds


# --------------------------------------------------------------------------
# sub-launchers (each returns an exit code)
# --------------------------------------------------------------------------

def _cmd_check(root: Path, args: argparse.Namespace) -> int:
    return _run(_py("-m", "checker", args.file), root)


def _cmd_run(root: Path, args: argparse.Namespace) -> int:
    return _run(_py("-m", "oracle", args.file), root)


def _cmd_build(root: Path, args: argparse.Namespace) -> int:
    cmd = _py("-m", "codegen", args.input)
    if args.output:
        cmd += ["-o", args.output]
    if args.opt_level is not None:
        cmd += ["-O", str(args.opt_level)]
    return _run(cmd, root)


def _cmd_fmt(root: Path, args: argparse.Namespace) -> int:
    cmd = _py(_tool(root, "nova_fmt.py"))
    if args.write:
        cmd.append("--write")
    elif args.format:
        cmd.append("--format")
    else:
        cmd.append("--check")
    if args.strict:
        cmd.append("--strict")
    if args.json:
        cmd.append("--json")
    if args.quiet:
        cmd.append("-q")
    cmd += list(args.files)
    return _run(cmd, root)


def _cmd_lint(root: Path, args: argparse.Namespace) -> int:
    paths = [str(p) for p in args.paths]
    root_arg = ["--root", str(root)]
    onwards = ["--json"] if args.json else []
    jobs: list[tuple[str, list[str]]] = [
        ("migrate_lint",
         _py(_tool(root, "migrate_lint.py"), *root_arg, *onwards, *paths)),
        ("race_check",
         _py(_tool(root, "race_check.py"), *root_arg, *onwards, *paths)),
        ("security_audit",
         _py(_tool(root, "security_audit.py"), *root_arg, *onwards,
             *(["--strict"] if args.strict else []), *paths)),
    ]
    codes: list[int] = []
    for name, cmd in jobs:
        print(f"==> nova lint: {name}", file=sys.stderr, flush=True)
        codes.append(_run(cmd, root))
    return _worst(codes)


def _cmd_test(root: Path, args: argparse.Namespace) -> int:
    plan = _test_plan(root, list(args.targets), pattern=args.pattern,
                      start_dir=args.start_dir, top_dir=args.top_level_dir)
    if isinstance(plan, int):
        return plan
    return _worst([_run(cmd, root) for cmd in plan])


def _cmd_conformance(root: Path, args: argparse.Namespace) -> int:
    cmd = _py(_tool(root, "run_conformance.py"), "--root", str(root))
    if args.list:
        cmd.append("--list")
    if args.json:
        cmd.append("--json")
    if args.manifest_out:
        cmd += ["--manifest-out", args.manifest_out]
    return _run(cmd, root)


def _cmd_gate(root: Path, args: argparse.Namespace) -> int:
    cmd = _py("-m", "nova_conformance", "--root", str(root), "gate")
    if args.manifest:
        cmd += ["--manifest", args.manifest]
    if args.candidate:
        cmd += ["--candidate", args.candidate]
    if args.timeout is not None:
        cmd += ["--timeout", str(args.timeout)]
    if args.key_file:
        cmd += ["--key-file", args.key_file]
    if args.key_env:
        cmd += ["--key-env", args.key_env]
    if args.pubkey_file:
        cmd += ["--pubkey-file", args.pubkey_file]
    if args.require_signature:
        cmd.append("--require-signature")
    for gate in args.gates or []:
        cmd += ["--gate", gate]
    return _run(cmd, root)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _add_file_arg(parser: argparse.ArgumentParser, metavar: str = "FILE") -> None:
    parser.add_argument("file", nargs="?", default="-", metavar=metavar,
                        help="input .nova file, or - for stdin (default: -)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="nova",
        description="Unified Nova CLI dispatch over src/checker, "
                    "src/oracle, src/codegen and tools/. Exit codes are "
                    "documented in the module docstring (try --help on "
                    "a subcommand).",
        epilog="check: 0 ok/1 diagnostics/2 parse-IO | run: 0 ok/101 trap/2 "
               "parse-IO | build: 0 ok/2 error | fmt: 0 clean/1 violations/2 "
               "IO | lint: 0 clean/1 findings/2 error (2 wins) | test: 0 pass/"
               "1 fail/2 usage | conformance: 0 pass/1 errors | gate: 0 pass/"
               "1 fail/2 corpus/3 signing/4 usage",
    )
    ap.add_argument("--root", default=None,
                    help="repo root containing src/ and tools/ "
                         "(default: parent of tools/, else $NOVA_ROOT)")
    ap.add_argument("--version", action="version", version="nova 0.1")

    sub = ap.add_subparsers(dest="command", metavar="COMMAND", required=True)

    p = sub.add_parser("check", help="type/effect check (src/checker)")
    _add_file_arg(p)

    p = sub.add_parser("run", help="interpret with the oracle (src/oracle)")
    _add_file_arg(p)

    p = sub.add_parser("build", help="compile to a direct ELF (src/codegen)")
    p.add_argument("input", nargs="?", default="-", metavar="INPUT",
                   help="input .nova file, or - for stdin (default: -)")
    p.add_argument("-o", "--output", metavar="FILE",
                   help="output executable (default: input minus .nova)")
    p.add_argument("-O", "--opt-level", type=int, choices=[0, 1], default=None,
                   metavar="LEVEL", help="optimisation level (default: 0)")

    p = sub.add_parser("fmt", help="check formatting (tools/nova_fmt.py)")
    p.add_argument("files", metavar="FILE", nargs="*",
                   help="Nova file(s)/dir(s); default: all under repo root")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true",
                      help="check only, rewrite nothing (default)")
    mode.add_argument("--write", action="store_true",
                      help="rewrite files in place")
    mode.add_argument("--format", action="store_true",
                      help="print formatted text of a single FILE")
    p.add_argument("--strict", action="store_true",
                   help="promote warnings to errors")
    p.add_argument("--json", action="store_true",
                   help="emit a JSON report")
    p.add_argument("-q", "--quiet", action="store_true",
                   help="suppress OK lines")

    p = sub.add_parser("lint", help="migrate + race + security linters")
    p.add_argument("paths", metavar="PATH", nargs="*", type=Path,
                   help=".nova files/dirs (default: each tool's default)")
    p.add_argument("--json", action="store_true", dest="json",
                   help="forward --json to each linter (three reports)")
    p.add_argument("--strict", action="store_true",
                   help="fail security_audit on conformance/illegal "
                        "findings too")

    p = sub.add_parser("test", help="run unittest subsets")
    p.add_argument("targets", metavar="TARGET", nargs="*",
                   help="bare test stem, dotted module, glob pattern, or "
                        "existing test dir/file (default: discover tests/)")
    p.add_argument("-s", "--start-dir", default=None,
                   help="unittest discover start directory")
    p.add_argument("-t", "--top-level-dir", default=None,
                   help="unittest discover top-level directory")
    p.add_argument("-p", "--pattern", default=None,
                   help="unittest discover pattern (discover targets only)")

    p = sub.add_parser("conformance", help="corpus scan (tools/run_conformance.py)")
    p.add_argument("--list", action="store_true", help="list every fixture")
    p.add_argument("--json", action="store_true", help="emit JSON report")
    p.add_argument("--manifest-out", metavar="PATH", default=None,
                   help="also write the manifest JSON to PATH")

    p = sub.add_parser("gate", help="conformance gates (nova_conformance gate)")
    p.add_argument("--manifest", metavar="PATH", default=None)
    p.add_argument("--candidate", metavar="CMD", default=None,
                   help="optional candidate command template")
    p.add_argument("--timeout", type=float, default=None, metavar="SEC")
    p.add_argument("--key-file", metavar="PATH", default=None)
    p.add_argument("--key-env", default=None,
                   help="env var holding the HMAC key "
                        "(default handled by nova_conformance)")
    p.add_argument("--pubkey-file", metavar="PATH", default=None,
                   help="trusted Ed25519 public key file")
    p.add_argument("--require-signature", action="store_true")
    p.add_argument("--gate", action="append", dest="gates", metavar="NAME",
                   help="gate to require (repeatable); default: all")

    args = ap.parse_args(argv)
    root = _resolve_root(args.root)
    if args.root or os.environ.get("NOVA_ROOT"):
        if not (root / "tools").is_dir():
            print(f"nova: --root {root}: no tools/ directory "
                  "(not a Nova repo root)", file=sys.stderr)
            return EXIT_USAGE

    handler = {
        "check": _cmd_check,
        "run": _cmd_run,
        "build": _cmd_build,
        "fmt": _cmd_fmt,
        "lint": _cmd_lint,
        "test": _cmd_test,
        "conformance": _cmd_conformance,
        "gate": _cmd_gate,
    }[args.command]
    return handler(root, args)


if __name__ == "__main__":
    raise SystemExit(main())
