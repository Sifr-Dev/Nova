"""CLI: python3 -m codegen INPUT.nova [-o OUTPUT] [-O {0,1,2}]
(PYTHONPATH=<Nova>/src)

INPUT `-` (or omitted) reads stdin; then -o is required. Without -o the
output defaults to the input name minus its `.nova` suffix. `-O1`
enables constant folding + binary-op peepholes; `-O2` adds conservative
loop-local register allocation (default `-O0`).

Exit codes: 0 compiled (prints `ok: <output>`); 2 parse error,
undecodable input, unsupported subset construct, or I/O error
(message on stderr).
Mirrors the oracle/checker CLI conventions.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .compiler import (
    CodegenError,
    ParseError,
    _write_executable,
    compile_file,
    compile_source,
    default_output_path,
)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="codegen",
        description="Compile Nova (literal-print subset or the "
                    "general i64 function/call subset, see "
                    "compiler.py docstring) to a direct x86-64 ELF "
                    "executable.")
    ap.add_argument("input", nargs="?", default="-",
                    help="input .nova file, or - for stdin (default: -)")
    ap.add_argument("-o", "--output", metavar="FILE",
                    help="output executable (default: input name with "
                         "the .nova suffix removed)")
    ap.add_argument("-O", "--opt-level", type=int, choices=[0, 1, 2],
                    default=0, metavar="LEVEL",
                    help="optimisation level: 0 = naive codegen "
                         "(default), 1 = constant folding + binary-op "
                         "peepholes, 2 = -O1 + conservative loop-local "
                         "register allocation (see compiler.py docstring)")
    args = ap.parse_args(argv)

    try:
        if args.input == "-":
            if not args.output:
                ap.error("-o/--output is required when reading from stdin")
            data = compile_source(sys.stdin.read(),
                                  opt_level=args.opt_level)
            out = Path(args.output)
            _write_executable(out, data)
        else:
            out = compile_file(args.input, args.output,
                               opt_level=args.opt_level)
    except ParseError as e:
        print(f"parse error: {e}", file=sys.stderr)
        return 2
    except CodegenError as e:
        print(f"codegen error: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"codegen: {e}", file=sys.stderr)
        return 2
    except UnicodeDecodeError as e:
        # Input file/stdin is not UTF-8 text (read_text/sys.stdin):
        # a user input error, not an internal failure -- exit 2.
        print(f"parse error: input is not valid UTF-8 ({e})",
              file=sys.stderr)
        return 2
    print(f"ok: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
