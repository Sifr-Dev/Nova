"""Nova NVIF/1: canonical-text trace format with derived binary form."""
from .binary import decode_binary, encode_binary
from .bundle import (BLOB_LIMIT, Report, canonical_manifest_bytes,
                     parse_level, verify_path, verify_text, write_bundle)
from .errors import NvifError
from .model import Builder, Event, Segment, Trace
from .text import EncodedTrace, check_chain, encode_trace, parse_text

__version__ = "1.0.0"

__all__ = [
    "BLOB_LIMIT", "Builder", "EncodedTrace", "Event", "NvifError", "Report",
    "Segment", "Trace", "canonical_manifest_bytes", "check_chain",
    "decode_binary", "encode_binary", "encode_trace", "parse_level",
    "parse_text", "verify_path", "verify_text", "write_bundle",
]
