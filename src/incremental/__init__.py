"""Incremental CAS query-graph cache for Nova (skeleton).

Content-addressed query results (SHA-256 of canonical inputs), early
cutoff when a dependency's output fingerprint is unchanged, and
poison caching for failing queries.  The Nova-specific layer
(`IncrementalChecker`) runs the `src/checker` skeleton over a
synthetic multi-file corpus.  See README.md in this directory.
"""
from .cas import (ContentAddressedStore, canonical_bytes, canonical_value,
                  fingerprint, sha256_hex)
from .checker_queries import (CHECKER_VERSION, FileResult,
                              IncrementalChecker, clean_check, make_corpus,
                              random_corpus_edit)
from .engine import (DependencyPoisoned, PoisonedResult, QueryCycleError,
                     QueryEngine, QueryKey, QueryResult, Stats)

__all__ = [
    "ContentAddressedStore", "canonical_bytes", "canonical_value",
    "fingerprint", "sha256_hex",
    "CHECKER_VERSION", "FileResult", "IncrementalChecker", "clean_check",
    "make_corpus", "random_corpus_edit",
    "DependencyPoisoned", "PoisonedResult", "QueryCycleError",
    "QueryEngine", "QueryKey", "QueryResult", "Stats",
]
