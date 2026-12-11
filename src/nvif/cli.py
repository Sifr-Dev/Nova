"""``nvif`` command line: digest / verify / derive."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .binary import encode_binary
from .bundle import LEVEL_NAMES, atomic_write, parse_level, verify_path
from .errors import NvifError
from .text import check_chain, parse_text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nvif", description="NVIF/1 trace tool")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("digest", help="print the canonical text digest of a .nvif file")
    p.add_argument("file")

    p = sub.add_parser("verify", help="verify a .nvif file or a bundle directory")
    p.add_argument("path")
    p.add_argument("--level", default="1",
                   help="0/structure, 1/chain (default), 2/deep")

    p = sub.add_parser("derive", help="write the derived binary form of a .nvif file")
    p.add_argument("file")
    p.add_argument("out")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "digest":
            parsed = parse_text(Path(args.file).read_bytes())
            print(parsed.digest)
        elif args.cmd == "verify":
            print(verify_path(args.path, parse_level(args.level)))
        elif args.cmd == "derive":
            parsed = parse_text(Path(args.file).read_bytes())
            check_chain(parsed)
            blob = encode_binary(parsed)
            atomic_write(Path(args.out), blob)
            print(f"wrote {args.out} ({len(blob)} bytes, "
                  f"regenerable from {parsed.digest})")
    except NvifError as e:
        print(str(e), file=sys.stderr)
        return 1
    except OSError as e:
        print(f"E100: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
