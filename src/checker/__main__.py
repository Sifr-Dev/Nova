"""CLI: python3 -m checker [FILE|-]   (PYTHONPATH=<Nova>/src)

Exit codes: 0 = valid (`ok: ...` printed); 1 = checker diagnostics;
2 = parse error (incl. SV201 missing ';', SV203 forbidden ';').
Mirrors the oracle CLI's file / `-` (stdin) convention.
"""
from __future__ import annotations
import sys
from . import check_source
from .lexer import ParseError


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) > 1 or (argv and argv[0] in ("-h", "--help")):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    label = argv[0] if argv else "-"
    try:
        source = sys.stdin.read() if not argv or argv[0] == "-" \
            else open(argv[0], encoding="utf-8").read()
    except OSError as e:
        print(f"checker: {e}", file=sys.stderr)
        return 2
    try:
        diags = check_source(source)
    except ParseError as e:
        print(f"parse error: {e}", file=sys.stderr)
        return 2
    for d in diags:
        print(f"error: {d}", file=sys.stderr)
    if diags:
        return 1
    print(f"ok: {label}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
