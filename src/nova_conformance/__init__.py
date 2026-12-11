"""Nova conformance runner (text corpora, manifest chain, gates)."""
from .manifest import (FORMAT, build_manifest, canonical_bytes,
                       compute_chain, load_manifest, manifest_bytes,
                       parse_expectation, sign_manifest,
                       sign_manifest_ed25519, signing_message,
                       verify_manifest)
from .normalize import (KNOWN_VARIANTS, disguise_bytes, normalize_path_str,
                        normalize_text)
from .runner import (CandidateResult, CommandExecutor, Diagnostic,
                     evaluate_gates, run_manifest)

__version__ = "1.0.0"

__all__ = [
    "FORMAT", "KNOWN_VARIANTS", "CandidateResult", "CommandExecutor",
    "Diagnostic", "build_manifest", "canonical_bytes", "compute_chain",
    "disguise_bytes", "evaluate_gates", "load_manifest", "manifest_bytes",
    "normalize_path_str", "normalize_text", "parse_expectation",
    "run_manifest", "sign_manifest", "sign_manifest_ed25519",
    "signing_message", "verify_manifest",
]
