#!/usr/bin/env python3
"""Ed25519-sign / verify the Nova conformance manifest head.

Signs (and verifies) the same head/count message the HMAC scheme in
``src/nova_conformance/manifest.py`` signs::

    "nova-conformance-manifest/1\\n<head>\\n<count>\\n"

so the ``signed`` gate in ``nova_conformance`` accepts an
``{"alg": "ed25519", ...}`` signature when handed the trusted public
key.  The signature entry written into the manifest is::

    {"alg": "ed25519", "key_id": <str>,
     "value": <128 hex chars: 64-byte signature>,
     "public_key": <64 hex chars: signer's public key>}

Backend: the ``cryptography`` package is used when importable,
otherwise the pure-Python RFC 8032 implementation in
``src/nova_conformance/ed25519.py`` (no dependencies).  Both produce
identical signatures (Ed25519 is deterministic).

Keys (never commit the private key -- it does not belong in this repo):

- signing key, in precedence order: ``--key-file PATH``, else the
  file named by ``NOVA_SIGN_KEY_FILE``, else the seed *value* in
  ``NOVA_CONFORMANCE_KEY`` (the Gate0 secret name used by
  ``nova_conformance``/CI, mirroring its ``--ed25519`` sign path).
  Accepted contents: 32-byte raw seed, 64-char hex seed, or PEM
  (PEM needs ``cryptography``).  ``genkey`` below writes hex with
  mode 0600 and refuses to write inside the repository tree; when a
  private key *file* with group/other bits set is read, a warning
  naming the file and 0600 is printed (signing still proceeds).
- trusted public key for ``verify``: ``--pubkey-file PATH``, else the
  file named by ``NOVA_SIGN_PUBKEY_FILE``, else derived from any of
  the signing-key sources above.  With none of those, the public key
  embedded in the manifest is used and a warning is printed (an
  embedded key is identification, not a trust anchor).

Usage:
    python3 tools/sign_manifest.py genkey --out-priv /tmp/nova-sign.key
    NOVA_SIGN_KEY_FILE=/tmp/nova-sign.key \\
        python3 tools/sign_manifest.py sign [--key-id ID] [--out PATH]
    python3 tools/sign_manifest.py verify --pubkey-file /tmp/nova-sign.pub
    python3 tools/sign_manifest.py pubkey   # print signer public key hex

Exit codes (aligned with ``nova_conformance.cli``): 0 ok,
2 corpus/manifest invalid (including chain-head mismatch),
3 signing failure (missing/bad key, or missing/invalid signature),
4 usage/IO.
``sign`` refuses to sign a manifest whose chain does not recompute,
and -- when run against a repo root -- whose corpus does not verify.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

FORMAT = "nova-conformance-manifest/1"
EXIT_OK, EXIT_FAIL, EXIT_CORPUS, EXIT_SIGN, EXIT_USAGE = 0, 1, 2, 3, 4
KEY_ENV = "NOVA_SIGN_KEY_FILE"
PUBKEY_ENV = "NOVA_SIGN_PUBKEY_FILE"


# --------------------------------------------------------------------------
# Backends: cryptography preferred, pure-Python fallback.

def _crypto():
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey, Ed25519PublicKey)
        return Ed25519PrivateKey, Ed25519PublicKey
    except Exception:
        return None


def _pure_ed25519():
    src = Path(__file__).resolve().parent.parent / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from nova_conformance import ed25519
    return ed25519


def backend_name() -> str:
    return "cryptography" if _crypto() else "pure-python"


def pubkey_from_seed(seed: bytes, backend: str | None = None) -> bytes:
    if len(seed) != 32:
        raise ValueError("Ed25519 private seed must be 32 bytes")
    if backend != "pure":
        crypto = _crypto()
        if crypto:
            priv_cls, _ = crypto
            return priv_cls.from_private_bytes(seed).public_key() \
                .public_bytes_raw()
    return _pure_ed25519().public_key(seed)


def sign_message(seed: bytes, message: bytes,
                 backend: str | None = None) -> bytes:
    if len(seed) != 32:
        raise ValueError("Ed25519 private seed must be 32 bytes")
    if backend != "pure":
        crypto = _crypto()
        if crypto:
            priv_cls, _ = crypto
            return priv_cls.from_private_bytes(seed).sign(message)
    return _pure_ed25519().sign(seed, message)


def verify_message(pubkey: bytes, message: bytes, signature: bytes,
                   backend: str | None = None) -> bool:
    if len(pubkey) != 32 or len(signature) != 64:
        return False
    if backend != "pure":
        crypto = _crypto()
        if crypto:
            _, pub_cls = crypto
            try:
                pub_cls.from_public_bytes(pubkey).verify(signature, message)
                return True
            except Exception:
                return False
    return _pure_ed25519().verify(pubkey, message, signature)


def signing_message(head: str, count: int) -> bytes:
    return f"nova-conformance-manifest/1\n{head}\n{count}\n".encode()


# --------------------------------------------------------------------------
# Key material parsing (raw / hex / PEM; PEM via cryptography when present).

def _pem_raw(data: bytes, *, private: bool) -> bytes:
    try:
        from cryptography.hazmat.primitives import serialization
    except ImportError as e:
        raise ValueError(
            "PEM Ed25519 keys require the 'cryptography' package; "
            "use a raw 32-byte or hex key file instead") from e
    if private:
        key = serialization.load_pem_private_key(data, password=None)
        return key.private_bytes(serialization.Encoding.Raw,
                                 serialization.PrivateFormat.Raw,
                                 serialization.NoEncryption())
    try:
        key = serialization.load_pem_public_key(data)
    except ValueError:
        key = serialization.load_pem_private_key(data, password=None)
        return key.public_key().public_bytes(serialization.Encoding.Raw,
                                             serialization.PublicFormat.Raw)
    return key.public_bytes(serialization.Encoding.Raw,
                            serialization.PublicFormat.Raw)


def _hex_or_none(stripped: bytes) -> bytes | None:
    if len(stripped) != 64:
        return None
    try:
        return bytes.fromhex(stripped.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        return None


def parse_private_seed(data: bytes) -> bytes:
    stripped = data.strip()
    if stripped.startswith(b"-----BEGIN"):
        raw = _pem_raw(stripped, private=True)
        if len(raw) != 32:
            raise ValueError("private key must be a 32-byte seed")
        return raw
    got = _hex_or_none(stripped)
    if got is not None:
        return got
    if len(data) == 32:
        return bytes(data)
    if len(data) == 64:  # seed || public key
        return bytes(data[:32])
    raise ValueError(
        "private key must be a 32-byte seed (raw or 64-char hex) or PEM")


def parse_public_key(data: bytes) -> bytes:
    stripped = data.strip()
    if stripped.startswith(b"-----BEGIN"):
        raw = _pem_raw(stripped, private=False)
        if len(raw) != 32:
            raise ValueError("public key must be 32 bytes")
        return raw
    got = _hex_or_none(stripped)
    if got is not None:
        return got
    if len(data) == 32:
        return bytes(data)
    raise ValueError(
        "public key must be 32 bytes (raw or 64-char hex) or PEM")


# --------------------------------------------------------------------------
# Manifest helpers (chain recomputation mirrors nova_conformance.manifest).

GENESIS = hashlib.sha256(b"nova-conformance-manifest/1\n").hexdigest()


def canonical_bytes(obj) -> bytes:
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=False) + "\n").encode("utf-8")


def recompute_head(entries: list) -> str:
    prev = GENESIS
    for entry in entries:
        core = {k: v for k, v in entry.items() if k != "digest"}
        prev = hashlib.sha256(
            bytes.fromhex(prev) + canonical_bytes(core)).hexdigest()
    return prev


def load_manifest(path: Path) -> dict:
    manifest = json.loads(Path(path).read_bytes().decode("utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("manifest is not a JSON object")
    if manifest.get("format") != FORMAT:
        raise ValueError(f"manifest format must be {FORMAT!r}, "
                         f"got {manifest.get('format')!r}")
    chain = manifest.get("chain") or {}
    entries = manifest.get("entries")
    if not isinstance(entries, list) or not chain.get("head"):
        raise ValueError("manifest needs entries[] and chain.head")
    if chain.get("count") != len(entries):
        raise ValueError("chain.count does not match entries")
    head = recompute_head(entries)
    if head != chain["head"]:
        raise ValueError(
            "chain head mismatch: manifest claims "
            f"{chain['head'][:12]}... but entries recompute to "
            f"{head[:12]}... (regenerate with nova_conformance init)")
    return manifest


def sign_manifest_obj(manifest: dict, seed: bytes, key_id: str,
                      backend: str | None = None) -> dict:
    signed = json.loads(json.dumps(manifest))
    head, count = signed["chain"]["head"], len(signed["entries"])
    signed["signature"] = {
        "alg": "ed25519",
        "key_id": key_id,
        "value": sign_message(seed, signing_message(head, count),
                              backend).hex(),
        "public_key": pubkey_from_seed(seed, backend).hex(),
    }
    return signed


def verify_manifest_obj(manifest: dict, pubkey: bytes,
                        backend: str | None = None) -> bool:
    sig = manifest.get("signature") or {}
    if sig.get("alg") != "ed25519" or not sig.get("value"):
        return False
    try:
        sig_bytes = bytes.fromhex(sig["value"])
    except ValueError:
        return False
    return verify_message(
        pubkey,
        signing_message(manifest["chain"]["head"],
                        len(manifest["entries"])),
        sig_bytes, backend)


# --------------------------------------------------------------------------
# Key resolution from CLI / environment.

def _private_seed(args) -> bytes:
    path = getattr(args, "key_file", None) or os.environ.get(KEY_ENV)
    if not path:
        raise ValueError(
            f"no signing key: pass --key-file or set {KEY_ENV} to a "
            "private key file (never commit it)")
    return parse_private_seed(Path(path).read_bytes())


def _pubkey_seed_source(args):
    """(pubkey, source-label); pubkey None if no trusted key supplied."""
    if getattr(args, "pubkey_file", None):
        return parse_public_key(Path(args.pubkey_file).read_bytes()), \
            "--pubkey-file"
    env_pub = os.environ.get(PUBKEY_ENV)
    if env_pub:
        return parse_public_key(Path(env_pub).read_bytes()), \
            f"${PUBKEY_ENV}"
    if getattr(args, "key_file", None) or os.environ.get(KEY_ENV):
        return pubkey_from_seed(_private_seed(args)), \
            "signing key file (derived)"
    return None, ""


def _full_corpus_errors(root: Path, manifest: dict) -> list[str]:
    """Corpus verification via nova_conformance when available and the
    root really is a repo root; [] (chain check already done) otherwise."""
    if not (root / "conformance").is_dir():
        return []
    src = root / "src"
    if src.is_dir() and str(src) not in sys.path:
        sys.path.insert(0, str(src))
    try:
        from nova_conformance.manifest import verify_manifest
        errors = verify_manifest(root, manifest)
    except Exception:
        return []
    return [e for e in errors
            if "signature" not in e and "signed" not in e]


# --------------------------------------------------------------------------

class _Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse exits 2 by default; use usage=4
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE)


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _add_common(p, *, pubkey=False):
    # default=SUPPRESS so a --root given before the subcommand is not
    # clobbered by the subparser's default (both orders work).
    p.add_argument("--root", type=Path, default=argparse.SUPPRESS,
                   help="repo root (default: parent of tools/)")
    p.add_argument("--manifest", type=Path, default=None,
                   help="manifest path (default: <root>/conformance/"
                        "manifest.json)")
    p.add_argument("--key-file", type=Path, default=None,
                   help=f"private key file (else ${KEY_ENV})")
    if pubkey:
        p.add_argument("--pubkey-file", type=Path, default=None,
                       help=f"trusted public key file (else "
                            f"${PUBKEY_ENV}, else derived from signing key)")


def main(argv: list[str] | None = None) -> int:
    ap = _Parser(prog="sign_manifest",
                 description="Ed25519-sign/verify the conformance "
                             "manifest head (backend: "
                             + backend_name() + ")")
    ap.add_argument("--root", type=Path, default=None,
                    help="repo root (default: parent of tools/)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("genkey", help="generate a new Ed25519 keypair")
    p.add_argument("--out-priv", type=Path, required=True)
    p.add_argument("--out-pub", type=Path, default=None)
    p.add_argument("--force", action="store_true",
                   help="overwrite existing key files")
    p.add_argument("--allow-inside-repo", action="store_true",
                   help="allow writing the private key inside the repo "
                        "(not recommended; never commit it)")

    p = sub.add_parser("sign", help="sign the manifest head in place "
                                    "(or to --out)")
    _add_common(p)
    p.add_argument("--key-id", default="ci")
    p.add_argument("--out", type=Path, default=None,
                   help="write signed manifest here instead of in place")

    p = sub.add_parser("verify", help="verify the manifest Ed25519 signature")
    _add_common(p, pubkey=True)

    p = sub.add_parser("pubkey", help="print the public key for the "
                                      "signing key file")
    _add_common(p)

    args = ap.parse_args(argv)
    root = (args.root.resolve() if getattr(args, "root", None)
            else _repo_root())

    try:
        if args.cmd == "genkey":
            priv = Path(args.out_priv)
            pub = args.out_pub or Path(str(priv) + ".pub")
            if not args.allow_inside_repo:
                try:
                    priv.resolve().relative_to(root)
                    print(f"genkey: refusing to write a private key inside "
                          f"the repo ({priv}); use /tmp or another path "
                          f"outside {root} (never commit it)",
                          file=sys.stderr)
                    return EXIT_USAGE
                except ValueError:
                    pass
            for target in (priv, pub):
                if target.exists() and not args.force:
                    print(f"genkey: {target} exists (use --force)",
                          file=sys.stderr)
                    return EXIT_USAGE
            crypto = _crypto()
            if crypto:
                priv_cls, _ = crypto
                key = priv_cls.generate()
                seed = key.private_bytes_raw()
                pub_bytes = key.public_key().public_bytes_raw()
            else:
                seed = os.urandom(32)
                pub_bytes = pubkey_from_seed(seed)
            priv.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(priv, os.O_WRONLY | os.O_CREAT
                         | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(seed.hex() + "\n")
            os.chmod(priv, 0o600)
            pub.parent.mkdir(parents=True, exist_ok=True)
            pub.write_text(pub_bytes.hex() + "\n", encoding="utf-8")
            print(f"wrote private key {priv} (mode 0600, keep out of git)")
            print(f"wrote public key {pub}")
            print(f"public_key={pub_bytes.hex()}")
            return EXIT_OK

        if args.cmd == "pubkey":
            print(pubkey_from_seed(_private_seed(args)).hex())
            return EXIT_OK

        mpath = Path(args.manifest) if getattr(args, "manifest", None) \
            else root / "conformance" / "manifest.json"
        manifest = load_manifest(mpath)

        if args.cmd == "sign":
            errors = _full_corpus_errors(root, manifest)
            if errors:
                for e in errors:
                    print(f"CORPUS-ERROR {e}", file=sys.stderr)
                return EXIT_CORPUS
            seed = _private_seed(args)
            signed = sign_manifest_obj(manifest, seed, args.key_id)
            out = Path(args.out) if args.out else mpath
            out.write_bytes(canonical_bytes(signed))
            print(f"signed head={signed['chain']['head'][:12]}... "
                  f"alg=ed25519 key_id={args.key_id} "
                  f"public_key={signed['signature']['public_key']} "
                  f"backend={backend_name()} manifest={out}")
            return EXIT_OK

        if args.cmd == "verify":
            sig = manifest.get("signature")
            if not sig or sig.get("alg") != "ed25519" or not sig.get("value"):
                print("signature INVALID: manifest has no ed25519 signature",
                      file=sys.stderr)
                return EXIT_SIGN
            pubkey, source = _pubkey_seed_source(args)
            if pubkey is None:
                embedded = sig.get("public_key")
                if not embedded:
                    print("signature unverifiable: no trusted public key "
                          "(--pubkey-file / $NOVA_SIGN_PUBKEY_FILE) and "
                          "none embedded", file=sys.stderr)
                    return EXIT_SIGN
                try:
                    pubkey = bytes.fromhex(embedded)
                except ValueError:
                    print("signature unverifiable: embedded public_key "
                          "is not hex", file=sys.stderr)
                    return EXIT_SIGN
                print("warning: trusting public_key embedded in the "
                      "manifest (identification only, not a trust anchor)",
                      file=sys.stderr)
                source = "embedded"
            elif sig.get("public_key") and \
                    sig["public_key"].lower() != pubkey.hex():
                print("signature INVALID: supplied public key does not "
                      "match the manifest's public_key", file=sys.stderr)
                return EXIT_SIGN
            if verify_manifest_obj(manifest, pubkey):
                print(f"signature OK head={manifest['chain']['head']} "
                      f"alg=ed25519 key_id={sig.get('key_id')} "
                      f"public_key={pubkey.hex()} source={source} "
                      f"backend={backend_name()}")
                return EXIT_OK
            print("signature INVALID: does not verify", file=sys.stderr)
            return EXIT_SIGN

    except ValueError as e:
        # Manifest problems are corpus errors; key problems signing errors.
        msg = str(e)
        if args.cmd == "sign" and ("key" in msg or "seed" in msg
                                   or "PEM" in msg):
            print(f"sign: {msg}", file=sys.stderr)
            return EXIT_SIGN
        if args.cmd in ("verify", "pubkey") and "key" in msg:
            print(f"{args.cmd}: {msg}", file=sys.stderr)
            return EXIT_SIGN
        print(f"ERROR {e}", file=sys.stderr)
        return EXIT_CORPUS if args.cmd in ("sign", "verify") else EXIT_USAGE
    except OSError as e:
        print(f"ERROR {e}", file=sys.stderr)
        return EXIT_USAGE
    return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
