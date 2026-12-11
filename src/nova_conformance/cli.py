"""``nova-conformance`` CLI: init / verify / sign / run / gate / list.

Exit codes (CR-CI): 0 pass, 1 candidate-or-gate failure,
2 corpus/manifest invalid, 3 signing failure, 4 usage/IO.
Precedence for mixed failures: 2 > 3 > 1 > 0.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .ed25519 import parse_private_seed, parse_public_key
from .manifest import (build_manifest, load_manifest, manifest_bytes,
                       sign_manifest, sign_manifest_ed25519,
                       verify_manifest)
from .normalize import normalize_text
from .runner import CommandExecutor, evaluate_gates, run_manifest

EXIT_OK, EXIT_FAIL, EXIT_CORPUS, EXIT_SIGN, EXIT_USAGE = 0, 1, 2, 3, 4


def _key(args) -> bytes | None:
    if getattr(args, "key_file", None):
        data = Path(args.key_file).read_bytes().strip()
        return data or None
    if getattr(args, "key_env", None):
        value = os.environ.get(args.key_env)
        return value.encode() if value else None
    return None


def _pubkey(args) -> bytes | None:
    """Trusted Ed25519 public key for verify/gate: --pubkey-file, else
    the file named by $NOVA_SIGN_PUBKEY_FILE, else derived from the
    private key named by $NOVA_SIGN_KEY_FILE (local signing host)."""
    if getattr(args, "pubkey_file", None):
        return parse_public_key(Path(args.pubkey_file).read_bytes())
    env_pub = os.environ.get("NOVA_SIGN_PUBKEY_FILE")
    if env_pub:
        return parse_public_key(Path(env_pub).read_bytes())
    env_priv = os.environ.get("NOVA_SIGN_KEY_FILE")
    if env_priv:
        from .ed25519 import public_key as _ed_pub
        return _ed_pub(parse_private_seed(Path(env_priv).read_bytes()))
    return None


def _fallback_pubkey_from_keyfile(key: bytes | None, manifest: dict) -> bytes | None:
    """A PEM private key passed via --key-file yields its public half
    (unambiguous, unlike raw/hex which may be either half)."""
    sig = manifest.get("signature") or {}
    if key and sig.get("alg") == "ed25519" and key.startswith(b"-----BEGIN"):
        try:
            return parse_public_key(key)
        except ValueError:
            return None
    return None


def _ed25519_seed(args) -> bytes | None:
    if getattr(args, "key_file", None):
        return parse_private_seed(Path(args.key_file).read_bytes())
    env_priv = os.environ.get("NOVA_SIGN_KEY_FILE")
    if env_priv:
        return parse_private_seed(Path(env_priv).read_bytes())
    if getattr(args, "key_env", None):
        value = os.environ.get(args.key_env)
        if value:
            return parse_private_seed(value.encode())
    return None


def _manifest_path(root: Path, args) -> Path:
    return Path(args.manifest) if getattr(args, "manifest", None) \
        else root / "conformance" / "manifest.json"


def _load_or_report(path: Path):
    try:
        return load_manifest(path), None
    except (ValueError, OSError) as e:
        print(f"CORPUS-ERROR {e}", file=sys.stderr)
        return None, EXIT_CORPUS


def _signature_state(manifest: dict, key: bytes | None,
                     errors: list[str], pubkey: bytes | None = None) -> str:
    sig = manifest.get("signature")
    if sig is None:
        return "unsigned"
    have_key = pubkey is not None if sig.get("alg") == "ed25519" \
        else key is not None
    if any("signature" in e or "signed" in e for e in errors):
        return "unverifiable" if not have_key else "invalid"
    return "valid" if have_key else "unverifiable"


def _worst(codes: list[int]) -> int:
    for wanted in (EXIT_CORPUS, EXIT_SIGN, EXIT_FAIL):
        if wanted in codes:
            return wanted
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nova-conformance",
                                 description="Nova conformance runner")
    ap.add_argument("--root", default=".",
                    help="repo root containing conformance/ (default .)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="build manifest.json + goldens from corpus")
    p.add_argument("--force", action="store_true",
                   help="overwrite an existing manifest/goldens")

    p = sub.add_parser("verify", help="validate manifest, chain, hashes, goldens")
    p.add_argument("--manifest")
    p.add_argument("--key-file")
    p.add_argument("--key-env", default="NOVA_CONFORMANCE_KEY")
    p.add_argument("--pubkey-file",
                   help="trusted Ed25519 public key (else "
                        "$NOVA_SIGN_PUBKEY_FILE / $NOVA_SIGN_KEY_FILE)")
    p.add_argument("--require-signature", action="store_true")

    p = sub.add_parser("sign", help="attach HMAC (default) or Ed25519 "
                                    "signature to the manifest")
    p.add_argument("--manifest")
    p.add_argument("--key-file")
    p.add_argument("--key-env", default="NOVA_CONFORMANCE_KEY")
    p.add_argument("--key-id", default="ci")
    p.add_argument("--ed25519", action="store_true",
                   help="sign with Ed25519; key from --key-file or "
                        "$NOVA_SIGN_KEY_FILE (never commit it)")

    p = sub.add_parser("run", help="run a candidate over the manifest")
    p.add_argument("--manifest")
    p.add_argument("--candidate", required=True,
                   help="command template with {src} {out} {level} {variant}")
    p.add_argument("--timeout", type=float, default=60.0)
    p.add_argument("--level", action="append",
                   help="restrict to a level (repeatable), e.g. CL-1")
    p.add_argument("--id", action="append", help="restrict to an entry id")
    p.add_argument("--no-disguise", action="store_true")
    p.add_argument("--json-report")

    p = sub.add_parser("gate", help="evaluate CI gates")
    p.add_argument("--manifest")
    p.add_argument("--candidate", help="optional candidate template")
    p.add_argument("--timeout", type=float, default=60.0)
    p.add_argument("--key-file")
    p.add_argument("--key-env", default="NOVA_CONFORMANCE_KEY")
    p.add_argument("--pubkey-file",
                   help="trusted Ed25519 public key (else "
                        "$NOVA_SIGN_PUBKEY_FILE / $NOVA_SIGN_KEY_FILE)")
    p.add_argument("--require-signature", action="store_true")
    p.add_argument("--gate", action="append", dest="gates",
                   help="gate to require (repeatable); default: all applicable")

    sub.add_parser("list", help="list manifest entries")

    p = sub.add_parser("normalize", help="print normalized text of a file")
    p.add_argument("file")

    args = ap.parse_args(argv)
    root = Path(args.root).resolve()

    try:
        if args.cmd == "init":
            mpath = root / "conformance" / "manifest.json"
            if mpath.exists() and not args.force:
                print(f"manifest exists: {mpath} (use --force to regenerate)",
                      file=sys.stderr)
                return EXIT_USAGE
            manifest, goldens = build_manifest(root)
            for rel, data in sorted(goldens.items()):
                gpath = root / rel
                if gpath.exists() and not args.force and gpath.read_bytes() != data:
                    print(f"golden exists and differs: {rel} (use --force)",
                          file=sys.stderr)
                    return EXIT_USAGE
                gpath.parent.mkdir(parents=True, exist_ok=True)
                gpath.write_bytes(data)
            mpath.write_bytes(manifest_bytes(manifest))
            print(f"wrote {mpath} entries={len(manifest['entries'])} "
                  f"head={manifest['chain']['head'][:12]}...")
            return EXIT_OK

        if args.cmd == "normalize":
            data = Path(args.file).read_text(encoding="utf-8")
            sys.stdout.write(normalize_text(data, roots=[root, Path.cwd()]))
            return EXIT_OK

        if args.cmd == "list":
            manifest, err = _load_or_report(_manifest_path(root, args))
            if err is not None:
                return err
            for e in manifest["entries"]:
                print(f"{e['id']} {e['kind']} {e['level']} "
                      f"expect={e['expect']['verdict']} "
                      f"primary={e['expect'].get('primary_code') or '-'} {e['path']}")
            return EXIT_OK

        if args.cmd == "sign":
            mpath = _manifest_path(root, args)
            manifest, err = _load_or_report(mpath)
            if err is not None:
                return err
            errors = verify_manifest(root, manifest)
            chain_errors = [e for e in errors
                            if "signature" not in e and "signed" not in e]
            if chain_errors:
                for e in chain_errors:
                    print(f"CORPUS-ERROR {e}", file=sys.stderr)
                return EXIT_CORPUS
            if getattr(args, "ed25519", False):
                seed = _ed25519_seed(args)
                if not seed:
                    print("sign: no Ed25519 key (--key-file or "
                          "$NOVA_SIGN_KEY_FILE)", file=sys.stderr)
                    return EXIT_SIGN
                signed = sign_manifest_ed25519(manifest, seed, args.key_id)
            else:
                key = _key(args)
                if not key:
                    print("sign: no key (--key-file or env key is empty)",
                          file=sys.stderr)
                    return EXIT_SIGN
                signed = sign_manifest(manifest, key, args.key_id)
            mpath.write_bytes(manifest_bytes(signed))
            print(f"signed head={signed['chain']['head'][:12]}... "
                  f"alg={signed['signature']['alg']} key_id={args.key_id}")
            return EXIT_OK

        if args.cmd in ("verify", "gate"):
            mpath = _manifest_path(root, args)
            manifest, err = _load_or_report(mpath)
            if err is not None:
                return err
            key = _key(args)
            pubkey = _pubkey(args) or _fallback_pubkey_from_keyfile(
                key, manifest)
            require_sig = getattr(args, "require_signature", False)
            if args.cmd == "gate":
                require_sig = require_sig or ("signed" in (args.gates or [])
                                              or "gate0" in (args.gates or []))
            errors = verify_manifest(root, manifest, key=key, pubkey=pubkey,
                                     require_signature=require_sig)
            corpus_errors = [e for e in errors
                             if "signature" not in e and "signed" not in e]
            sig_errors = [e for e in errors if e not in corpus_errors]
            if args.cmd == "verify":
                for e in errors:
                    print(f"ERROR {e}", file=sys.stderr)
                if errors:
                    return _worst([EXIT_CORPUS if corpus_errors else EXIT_SIGN])
                print(f"manifest OK entries={len(manifest['entries'])} "
                      f"head={manifest['chain']['head']}")
                return EXIT_OK
            # gate
            report = None
            if args.candidate:
                report = run_manifest(root, manifest,
                                      CommandExecutor(args.candidate,
                                                      args.timeout))
                sys.stdout.write(report.to_text())
            gates = evaluate_gates(manifest, corpus_errors,
                                   _signature_state(manifest, key, errors,
                                                    pubkey),
                                   report)
            wanted = args.gates or ["corpus", "count", "signed", "disguise"] + \
                (["candidate-cl01", "candidate-cl2"] if report else [])
            codes: list[int] = []
            for name in wanted:
                g = gates.get(name)
                if g is None:
                    print(f"GATE {name} FAIL unknown gate", file=sys.stderr)
                    codes.append(EXIT_USAGE)
                    continue
                print(g.text())
                if not g.passed:
                    if name == "signed":
                        codes.append(EXIT_SIGN)
                    elif name == "corpus":
                        codes.append(EXIT_CORPUS)
                    else:
                        codes.append(EXIT_FAIL)
            if corpus_errors:
                codes.append(EXIT_CORPUS)
            return _worst(codes) if codes else EXIT_OK

        if args.cmd == "run":
            mpath = _manifest_path(root, args)
            manifest, err = _load_or_report(mpath)
            if err is not None:
                return err
            errors = verify_manifest(root, manifest)
            if errors:
                for e in errors:
                    print(f"CORPUS-ERROR {e}", file=sys.stderr)
                return EXIT_CORPUS
            report = run_manifest(
                root, manifest,
                CommandExecutor(args.candidate, args.timeout),
                disguises=not args.no_disguise,
                levels=set(args.level) if args.level else None,
                ids=set(args.id) if args.id else None)
            sys.stdout.write(report.to_text())
            if args.json_report:
                payload = {"entries": [
                    {"id": e.entry_id, "path": e.path, "level": e.level,
                     "passed": e.passed, "verdict": e.verdict,
                     "primary_code": e.primary_code,
                     "variants_run": e.variants_run,
                     "reasons": e.reasons} for e in report.entries],
                    "pass": report.passed, "fail": report.failed}
                Path(args.json_report).write_text(
                    json.dumps(payload, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
            return EXIT_OK if report.failed == 0 else EXIT_FAIL

    except ValueError as e:
        print(f"ERROR {e}", file=sys.stderr)
        return EXIT_USAGE
    except OSError as e:
        print(f"ERROR {e}", file=sys.stderr)
        return EXIT_USAGE
    return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
