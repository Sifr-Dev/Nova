"""CLI: python3 -m oracle [FILE|-]   (PYTHONPATH=<Nova>/src)

Exit codes: 0 ok; 101 trap (overflow/div0/...); 2 parse error.
World output is streamed to stdout as prints happen, so lines printed
before a trap are preserved.
"""
from __future__ import annotations
import sys
from .interpreter import FakeWorld, ParseError, Trap, run_source


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) > 1 or (argv and argv[0] in ("-h", "--help")):
        print(__doc__.strip(), file=sys.stderr); return 2
    try:
        source = sys.stdin.read() if not argv or argv[0] == "-" else open(argv[0], encoding="utf-8").read()
    except OSError as e:
        print(f"oracle: {e}", file=sys.stderr); return 2
    world = FakeWorld(sink=lambda line: print(line, flush=True))
    try:
        run_source(source, world=world)
    except Trap as t:
        print(f"trap: {t.kind}: {t.message}", file=sys.stderr); return Trap.exit_code
    except ParseError as e:
        print(f"parse error: {e}", file=sys.stderr); return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
