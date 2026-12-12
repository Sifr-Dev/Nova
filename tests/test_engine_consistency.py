"""Checker <-> oracle consistency over the conformance corpus.

Run (either runner works; plain unittest is the repo convention):
    PYTHONPATH=src python3 -m unittest tests.test_engine_consistency -v
    PYTHONPATH=src python3 -m pytest tests/test_engine_consistency.py -q -s

What is asserted
----------------
Legal fixtures (manifest entries with a ``.nova`` path, verdict ``legal``
or ``panic`` -- panic fixtures are legal programs that trap at *run* time,
so nothing here ever runs a fixture):

* "in supported subset" -- the intersection both engines claim, i.e.
  constructs documented in ``src/oracle/README.md`` / the oracle
  interpreter docstring (``fn``/``if``/``while``/``return``, ``let``,
  ints/bool/str, calls, ``print``, structs/enums/``match``, ``?``/``fail``,
  scope/spawn/join) *and* in ``src/checker/README.md`` (types/effects/
  borrows kept, ``Result``/``Option``, ``match``, traits/impls):
  assert ``checker_accepts == oracle_parses`` and that both hold
  (a legal fixture in the supported subset must be accepted by the
  checker and parse in the oracle).
* ``checker_accepts`` := ``checker.check_source(src) == []``.
  A checker ``ParseError`` or a non-empty diagnostic list is rejection;
  any other exception is a *crash*, recorded separately (never counted
  as acceptance or as a diagnostic rejection).
* ``oracle_parses`` := ``oracle.parser.parse(src)`` succeeds.
  The oracle is never *run* here (``run_source`` is not called):
  parsing is the only oracle question this consistency check asks.

Known mismatches are pinned as strict xfails (``unittest.expectedFailure``)
in the two registries below, grouped by the construct that blocks an
engine.  Anything not pinned that mismatches -- or a pinned fixture that
stops mismatching / changes direction -- fails.  The grouped report test
(``test_00_mismatch_report_grouped``) recomputes every probe, prints the
mismatches grouped by direction + category, and asserts the registries
still describe reality exactly, so a fixed engine produces an
"unexpected success" / registry failure instead of silently rotting.

Illegal fixtures (manifest ``.nova`` entries): the checker/parser must
reject each one -- a ``ParseError`` *or* at least one diagnostic of any
code ("primary-or-any": the manifest ``primary_code`` is intentionally
not required to match, checker codes are skeleton aliases).  Acceptance
fails; a checker crash also fails (a traceback is not a diagnostic).
Illegal fixtures are never run through the oracle.

Registry maintenance: when an engine grows to cover a pinned construct,
move the fixture(s) from the gap registry to ``LEGAL_SUPPORTED`` (or drop
a crash pin) in the same change that fixes the engine.  New corpus
fixtures must be classified into exactly one registry -- the partition
guard test fails otherwise.
"""
from __future__ import annotations

import json
import re
import sys
import unittest
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
_SRC = str(REPO / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from checker import check_source  # noqa: E402
from checker.lexer import ParseError as CheckerParseError  # noqa: E402
from oracle.lexer import ParseError as OracleParseError  # noqa: E402
from oracle.parser import parse as oracle_parse  # noqa: E402

# --------------------------------------------------------------------------
# Corpus discovery (manifest is canonical; fall back to the directory scan)
# --------------------------------------------------------------------------


def _manifest_entries(kind: str) -> list[dict]:
    mpath = REPO / "conformance" / "manifest.json"
    if mpath.is_file():
        entries = json.loads(mpath.read_text(encoding="utf-8"))["entries"]
        picked = [
            e for e in entries
            if e.get("kind") == kind and str(e.get("path", "")).endswith(".nova")
        ]
        if picked:
            return picked
    return [
        {"id": p.stem, "path": str(p.relative_to(REPO))}
        for p in sorted((REPO / "conformance" / kind).glob("*.nova"))
    ]


LEGAL_ENTRIES = _manifest_entries("legal")
ILLEGAL_ENTRIES = _manifest_entries("illegal")

# --------------------------------------------------------------------------
# Probes (never execute a fixture: checker parse+check, oracle parse only)
# --------------------------------------------------------------------------


def _read(entry: dict) -> str:
    # utf-8-sig: the spec strips a BOM, and disguise variants carry one.
    return (REPO / entry["path"]).read_text(encoding="utf-8-sig")


def probe_checker(src: str) -> dict:
    """{accepted, crashed, kind, codes, detail} for checker.check_source."""
    try:
        diags = check_source(src)
    except CheckerParseError as e:
        code = getattr(e, "code", None) or "SV205"
        return {"accepted": False, "crashed": False, "kind": "parse",
                "codes": [code], "detail": str(e)}
    except Exception as e:  # a crash is neither acceptance nor a diagnostic
        return {"accepted": False, "crashed": True, "kind": "crash",
                "codes": [type(e).__name__], "detail": str(e)}
    if diags:
        return {"accepted": False, "crashed": False, "kind": "diagnostics",
                "codes": [d.code for d in diags], "detail": str(diags[0])}
    return {"accepted": True, "crashed": False, "kind": "ok",
            "codes": [], "detail": "ok"}


def probe_oracle(src: str) -> dict:
    """{parses, crashed, detail} for oracle.parser.parse (parse only)."""
    try:
        oracle_parse(src)
    except OracleParseError as e:
        return {"parses": False, "crashed": False, "detail": str(e)}
    except Exception as e:
        return {"parses": False, "crashed": True,
                "detail": f"{type(e).__name__}: {e}"}
    return {"parses": True, "crashed": False, "detail": "parses"}


# --------------------------------------------------------------------------
# Pinned registries (legal).  Every manifest legal .nova id must appear in
# exactly one of LEGAL_SUPPORTED / LEGAL_KNOWN_MISMATCHES /
# LEGAL_ORACLE_GAPS -- enforced by the partition guard below.
# --------------------------------------------------------------------------

# In the supported subset: checker accepts iff oracle parses, both hold.
# Probed both-accept on the current engines: `alloc[Domain] T(...)`
# heap-domain syntax, labelled call args (`capacity:`/`on:`/`budget:`/
# `init:`), square-bracket indexed types/indexing and generic fn params
# (`fn flatten_row<T, N: Nat>(...)`, `reshape[Array[T, N]](t)`), Option
# refinement methods (.isSome/.isNone/.unwrap...), char literals (checker
# lexer CHAR token -> `char` type) with the `String` type alias, and
# `Result<Unit, E>` mains that fall off the end (implicit `Ok(())`).
# Re-probed after the checker gained slices `x[a..b]` (Str slice -> str,
# Bytes slice -> Bytes, const-boundary check), text builtins
# (`from_utf8`/`chars`/`to_owned`/`push_str`), and `Head::assoc(..)`
# path calls (impl associated fns -- `opaque_brand` now both-accepts).
LEGAL_SUPPORTED: frozenset[str] = frozenset({
    "ALLOC-legal-03-explicit-heap",
    "ALLOC-legal-05-shared-handles",
    "ALLOC-legal-06-runtime-sites",
    "ALLOC-legal-07-quiescent-prereserve",
    "flow_option_refinement",
    "indexed_array_literal",
    "indexed_bytes_fixed",
    "indexed_generic_shape",
    "indexed_oob_panics",
    "indexed_reshape",
    "indexed_reshape_checked",
    "indexed_tensor_shape",
    "par-map-budget-order",
    "par-map-lowest-index-error",
    "par-reduce-canonical-tree",
    "par-reduce-init-empty",
    "par-reduce-lowest-index-error",
    "text_interpolation_display",
    "opaque_brand",
    "text_bytes",
    "text_len_slice",
    "text_owned_borrowed",
    "text_slice_mid_scalar_panics",
})

# Checker rejects, oracle parses (checker-subset gaps), grouped by the
# actual diagnostic/parse error that blocks the checker (probed; where
# removing the cited construct makes check_source return [], it is the
# sole blocker). Re-probed after the checker grew actor stdlib
# (spawn_actor/post/send/ask/stop), `::` path calls (Duration/Timer/
# RetryBudget associations, impl associated fns, qualified enum
# ctors), trailing-block timeout/retry/every calls, slices `x[a..b]`,
# and the text builtins: the constructs below now typecheck in the
# checker, and the fixtures that fully accept moved to
# LEGAL_SUPPORTED (text_*, opaque_brand). What remains is the
# schematic effect sets of the CL-2/CL-3 fixtures (checker:
# MISSING_EFFECT for print/scope/join/Cell charges the fixture
# signatures do not declare), plus TIMER-legal-03's `&Cell` passed
# where `&mut Cell` is declared.
LEGAL_KNOWN_MISMATCHES: dict[str, str] = {
    # actor stdlib resolves; sole blocker is scope{} -> Suspend, which
    # the actor mains' !{ThreadSpawn, sync, alloc} sets do not declare
    "actors-ask-failure-pending": "checker-actor-scope-effect",
    "actors-ask-no-reply": "checker-actor-scope-effect",
    "actors-handler-uses-par-map": "checker-actor-scope-effect",
    "actors-mailbox-full-post": "checker-actor-scope-effect",
    "actors-post-send-ask-order": "checker-actor-scope-effect",
    "actors-send-blocks-backpressure": "checker-actor-scope-effect",
    "actors-stop-semantics": "checker-actor-scope-effect",
    # `::` paths / trailing timeout-retry / Timer / watchdog resolve;
    # sole blockers are the fixtures' schematic effect sets
    # (print -> IoWrite, sleep/wait -> Suspend, join -> sync,
    # Cell(..) -> alloc; TIMER-03 also passes &Cell for &mut Cell)
    "TIMER-legal-01-min-inheritance": "checker-timer-schematic-effects",
    "TIMER-legal-02-scoped-timer-generation": "checker-timer-schematic-effects",
    "TIMER-legal-03-timeout-retry-budget": "checker-timer-schematic-effects",
    "TIMER-legal-06-watchdog-single-owner": "checker-timer-schematic-effects",
    "TIMER-legal-08-watchdog-stale-feed": "checker-timer-schematic-effects",
    # impl associated call `CommitToken::begin(..)` resolves; sole
    # blockers are main's schematic effect set (print -> IoWrite,
    # join -> sync)
    "linear_token_commit": "checker-qualified-call-effects",
}

# Both engines reject (checker also rejects, so this is not a
# checker-vs-oracle *mismatch*, but the fixture is legal and outside the
# oracle's claimed subset -- an oracle gap).  Grouped by the construct
# the oracle parser does not claim to support:
LEGAL_ORACLE_GAPS: dict[str, str] = {
    # `as` casts (oracle parser has no cast form)
    "ALLOC-legal-01-scope-arena": "oracle-cast-as",
    "ALLOC-legal-02-task-promote-join": "oracle-cast-as",
    # plain `as` cast at `sealed.len() as i64` (8:26): oracle "expected
    # expression, got 'as'", checker SV201 at the same site
    "ALLOC-legal-04-sealed-publish": "oracle-cast-as",
    # `every(...) { |tick| ... }` trailing closures (the checker now
    # parses the pipe form but still rejects on the fixtures' schematic
    # effect sets; the oracle parser rejects the pipe itself.
    # 01/02/03/06/08 pin in LEGAL_KNOWN_MISMATCHES: oracle parses,
    # checker rejects on schematic effects)
    "TIMER-legal-04-periodic-skip-and-coalesce": "oracle-closure-pipe",
    "TIMER-legal-05-periodic-catchup-and-fail": "oracle-closure-pipe",
    # `wcet[...]` tier attribute on fn declarations
    "TIMER-legal-07-wcet-tiers": "oracle-wcet-attribute",
    # actor ops, slices, and `::` paths are now supported by both
    # engines (text_*/opaque_brand in LEGAL_SUPPORTED; the rest pin in
    # LEGAL_KNOWN_MISMATCHES on schematic effect sets)
    # comptime fn / `type` decl / `trait` decl (oracle program = fn/struct/enum)
    "dynamic_comptime_reflect": "oracle-comptime-type-trait-decl",
    "dynamic_typeid": "oracle-comptime-type-trait-decl",
    "dynamic_dyn_trait": "oracle-comptime-type-trait-decl",
    # dynamic cast/test surface (`is`, `as?`, `as!`, `.erased()`):
    # `e as! Rect` (7:15) -- oracle "expected expression, got 'as'",
    # checker SV201 at the same site; neither engine handles `as!`
    "dynamic_as_bang_panics": "oracle-is-as-cast-dynamic",
    "dynamic_erased_roundtrip": "oracle-is-as-cast-dynamic",
    # square-bracket generic parameter lists on fn declarations
    # (indexed_generic_shape now both-accepts -- see LEGAL_SUPPORTED)
    "indexed_successor": "oracle-square-generic-fn-params",
    # `impl` associated calls `Ns::m(..)` are now supported by both
    # engines (opaque_brand in LEGAL_SUPPORTED; linear_token_commit
    # pins in LEGAL_KNOWN_MISMATCHES on schematic effects)
    # closures `|x| ...`
    "par-nested-helping-progress": "oracle-closure-pipe",
    "par-trailing-closure-form": "oracle-closure-pipe",
    # slices `x[a..b]` are now supported by both engines (text_*
    # fixtures in LEGAL_SUPPORTED)
}

# Illegal fixtures that currently are NOT cleanly rejected (accepted, or
# checker crash instead of a diagnostic/parse error).  Empty today: every
# illegal .nova fixture is rejected by parse error or >=1 diagnostic.
# Verified by probe: the former pins landed -- dynamic_redeclare_erased
# is rejected E-DYN002 and text_bytes_not_display is rejected TX-DISP
# (`print("b={b}")` interpolating Bytes, which has no Display).
ILLEGAL_KNOWN_FAILURES: dict[str, str] = {}

# Synthetic supported-subset probes: small programs using only constructs
# in the documented intersection (both READMEs/docstrings claim them).
# These keep `checker accepts iff oracle parses` exercised with real
# passes alongside the corpus LEGAL_SUPPORTED set above; each must be
# accepted by the checker and parse in the oracle.
SUPPORTED_PROBES: dict[str, str] = {
    "arith-fn": "fn add(a: i64, b: i64) -> i64 !{} { return a + b; }\n"
                "fn main() -> i64 !{} { return add(1, 2); }\n",
    "if-while-print": "fn main() -> i64 !{IoWrite} { let mut x: i64 = 0; "
                      "while x < 3 { x = x + 1; } "
                      "if x == 3 { print(x); } return x; }\n",
    "print-effect": "fn main() !{IoWrite} { print(42); }\n",
    "result-try": "fn inner() -> Result<i64, str> !{} { return Ok(1); }\n"
                  "fn main() -> Result<i64, str> !{} "
                  "{ let v = inner()?; return Ok(v + 1); }\n",
    "fail-stmt": "fn main() -> Result<i64, str> !{} { fail \"x\"; }\n",
    "struct-field": "struct P { x: i64, }\n"
                    "fn main() -> i64 !{} { let p: P = P { x: 3 }; "
                    "return p.x; }\n",
    "enum-match": "enum E { .A(i64), .B, }\n"
                  "fn f(e: E) -> i64 !{} { match e { .A(v) => v, .B => 0, } }\n"
                  "fn main() -> i64 !{} { return f(.A(5)); }\n",
    "string-let": "fn main() !{IoWrite} { let s: str = \"hi\"; print(s); }\n",
    "option-ctor": "fn main() -> i64 !{} { let x: Option<i64> = .Some(7); "
                   "return 7; }\n",
}


def _slug(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z]+", "_", text).strip("_").lower()


def _legal_direction(entry: dict) -> tuple[dict, dict]:
    src = _read(entry)
    return probe_checker(src), probe_oracle(src)


def _grouped_report() -> tuple[str, dict]:
    """Recompute every probe; return (printable report, grouped ids)."""
    groups: dict[str, list[str]] = defaultdict(list)

    def bucket(key: str, fid: str) -> None:
        groups[key].append(fid)

    for e in LEGAL_ENTRIES:
        c, o = _legal_direction(e)
        # Direction is (accepted, parses); a crash reads as not-accepted
        # and is annotated on the bucket so pinned crash fixtures still
        # group under their feature category (and still xfail above).
        crash = ""
        if c["crashed"]:
            crash += f" +checker-crash:{c['codes'][0] if c['codes'] else '?'}"
        if o["crashed"]:
            crash += " +oracle-crash"
        if c["accepted"] and o["parses"]:
            bucket(f"legal/supported both-accept{crash}", e["id"])
        elif not c["accepted"] and o["parses"]:
            bucket(f"legal/checker-rejects-oracle-parses "
                   f"{LEGAL_KNOWN_MISMATCHES.get(e['id'], 'UNPINNED')}{crash}",
                   e["id"])
        elif c["accepted"] and not o["parses"]:
            bucket(f"legal/checker-accepts-oracle-rejects "
                   f"{LEGAL_ORACLE_GAPS.get(e['id'], 'UNPINNED')}{crash}",
                   e["id"])
        else:
            bucket(f"legal/both-reject "
                   f"{LEGAL_ORACLE_GAPS.get(e['id'], 'UNPINNED')}{crash}",
                   e["id"])
    for e in ILLEGAL_ENTRIES:
        c = probe_checker(_read(e))
        if c["crashed"]:
            bucket(f"illegal/crash {c['codes']}", e["id"])
        elif c["accepted"]:
            bucket(f"illegal/ACCEPTED (must reject) "
                   f"{ILLEGAL_KNOWN_FAILURES.get(e['id'], 'UNPINNED')}",
                   e["id"])
        elif c["kind"] == "parse":
            bucket(f"illegal/rejected-parse {c['codes'][0]}", e["id"])
        else:
            bucket(f"illegal/rejected-diagnostics {','.join(c['codes'])}",
                   e["id"])

    lines = ["== engine consistency: grouped mismatches =="]
    for key in sorted(groups):
        ids = sorted(groups[key])
        lines.append(f"{key}: n={len(ids)}")
        for fid in ids:
            lines.append(f"  {fid}")
    return "\n".join(lines), dict(groups)


# --------------------------------------------------------------------------
# Legal fixtures: one generated test per fixture (xfail iff pinned)
# --------------------------------------------------------------------------


def _assert_both_accept(tc: unittest.TestCase, fid: str, src: str) -> None:
    c, o = probe_checker(src), probe_oracle(src)
    ctx = (f"{fid}: checker={c['kind']}:{c['codes']} ({c['detail']}) | "
           f"oracle parses={o['parses']} ({o['detail']})")
    tc.assertFalse(c["crashed"], f"checker crashed, not rejected: {ctx}")
    tc.assertFalse(o["crashed"], f"oracle parser crashed: {ctx}")
    tc.assertEqual(c["accepted"], o["parses"],
                   f"checker iff oracle-parses violated: {ctx}")
    tc.assertTrue(c["accepted"],
                  f"legal supported fixture must be accepted: {ctx}")
    tc.assertTrue(o["parses"],
                  f"oracle claims support, must parse: {ctx}")


class LegalConsistencyTests(unittest.TestCase):
    def _assert_supported(self, fid: str, src: str) -> None:
        _assert_both_accept(self, fid, src)

    def test_supported_probes_nonvacuous(self):
        self.assertGreaterEqual(
            len(SUPPORTED_PROBES), 3,
            "supported-subset probes must stay non-empty (anti-vacuity)")

    def test_registry_partition_covers_corpus_exactly(self):
        legal_ids = {e["id"] for e in LEGAL_ENTRIES}
        registered = (set(LEGAL_SUPPORTED) | set(LEGAL_KNOWN_MISMATCHES)
                      | set(LEGAL_ORACLE_GAPS))
        self.assertEqual(
            legal_ids, registered,
            "every legal .nova fixture must be classified exactly once "
            f"(unclassified={sorted(legal_ids - registered)}, "
            f"stale={sorted(registered - legal_ids)}); overlaps="
            f"{sorted(set(LEGAL_KNOWN_MISMATCHES) & set(LEGAL_ORACLE_GAPS))}"
            f" / {sorted(set(LEGAL_SUPPORTED) & set(LEGAL_KNOWN_MISMATCHES))}")
        self.assertGreaterEqual(len(legal_ids), 50,
                                "legal corpus shrank unexpectedly")

    def test_registry_directions_still_match(self):
        """Anti-rot guard: pinned direction/category must still hold."""
        problems = []
        for e in LEGAL_ENTRIES:
            c, o = _legal_direction(e)
            fid = e["id"]
            if fid in LEGAL_SUPPORTED:
                if not (c["accepted"] and o["parses"] and not c["crashed"]):
                    problems.append(f"{fid}: supported but checker="
                                    f"{c['kind']}:{c['codes']} oracle="
                                    f"parses={o['parses']}")
            elif fid in LEGAL_KNOWN_MISMATCHES:
                # A checker crash still reads as not-accepted here; the
                # per-fixture xfail keeps crashing visible in the output.
                if c["accepted"] or not o["parses"]:
                    problems.append(
                        f"{fid}: pinned mismatch "
                        f"({LEGAL_KNOWN_MISMATCHES[fid]}) changed: checker="
                        f"{c['kind']}:{c['codes']} oracle parses={o['parses']}")
            elif fid in LEGAL_ORACLE_GAPS:
                if c["accepted"] or o["parses"]:
                    problems.append(
                        f"{fid}: pinned oracle gap "
                        f"({LEGAL_ORACLE_GAPS[fid]}) changed: checker="
                        f"{c['kind']}:{c['codes']} oracle parses={o['parses']}")
        self.assertEqual([], problems,
                         "registry stale -- reclassify:\n"
                         + "\n".join(problems))

    def test_00_mismatch_report_grouped(self):
        report, groups = _grouped_report()
        print(report)  # visible with unittest -v / pytest -s; see also below
        accepted_illegal = sorted(
            fid for key, ids in groups.items()
            if key.startswith("illegal/ACCEPTED") for fid in ids)
        # An accepted illegal fixture must be pinned (strict xfail on
        # its per-fixture must-reject test); unpinned acceptances fail.
        self.assertEqual(
            [], [f for f in accepted_illegal
                 if f not in ILLEGAL_KNOWN_FAILURES],
            f"unpinned illegal fixtures accepted by checker: "
            f"{accepted_illegal}\n{report}")
        # Illegal crashes must be pinned; legal crashes are annotated on
        # their pinned buckets above (and xfail per-fixture), so they are
        # reported here rather than failing this guard.
        illegal_crash_ids = sorted(
            fid for key, ids in groups.items()
            if key.startswith("illegal/crash") for fid in ids)
        self.assertEqual(
            [], [f for f in illegal_crash_ids
                 if f not in ILLEGAL_KNOWN_FAILURES],
            f"unpinned illegal checker crashes:\n{report}")
        unpinned = [fid for key, ids in groups.items()
                    for fid in ids if "UNPINNED" in key]
        supported = groups.get("legal/supported both-accept", [])
        self.assertEqual(
            sorted(supported), sorted(set(LEGAL_SUPPORTED) & set(supported)),
            f"corpus supported set drifted:\n{report}")
        self.assertEqual([], unpinned,
                         f"unpinned legal mismatches (new -- pin or fix): "
                         f"{unpinned}\n{report}")


def _make_legal_test(entry: dict, pinned: str | None):
    fid = entry["id"]

    def _test(self: LegalConsistencyTests) -> None:
        self._assert_supported(fid, _read(entry))

    _test.__name__ = f"test_legal_{_slug(fid)}"
    _test.__doc__ = (f"legal {fid} ({entry['path']})"
                     + (f" -- xfail pinned: {pinned}" if pinned else ""))
    return _test


for _entry in LEGAL_ENTRIES:
    _pinned = (LEGAL_KNOWN_MISMATCHES.get(_entry["id"])
               or LEGAL_ORACLE_GAPS.get(_entry["id"]))
    _fn = _make_legal_test(_entry, _pinned)
    if _entry["id"] in LEGAL_SUPPORTED:
        setattr(LegalConsistencyTests, _fn.__name__, _fn)
    elif _pinned:
        setattr(LegalConsistencyTests, _fn.__name__,
                unittest.expectedFailure(_fn))
    else:  # unclassified: plain test, fails until classified (partition guard too)
        setattr(LegalConsistencyTests, _fn.__name__, _fn)
del _entry, _pinned, _fn


# --------------------------------------------------------------------------
# Synthetic supported-subset probes (real passes for the iff assertion)
# --------------------------------------------------------------------------

class SupportedSubsetProbeTests(unittest.TestCase):
    def _check_probe(self, name: str) -> None:
        _assert_both_accept(self, f"probe:{name}", SUPPORTED_PROBES[name])


for _name in SUPPORTED_PROBES:
    def _make_probe_test(probe_name: str):
        def _test(self: SupportedSubsetProbeTests) -> None:
            self._check_probe(probe_name)
        _test.__name__ = f"test_probe_{_slug(probe_name)}"
        _test.__doc__ = f"supported-subset probe {probe_name}: both accept"
        return _test

    setattr(SupportedSubsetProbeTests, f"test_probe_{_slug(_name)}",
            _make_probe_test(_name))
del _name


# --------------------------------------------------------------------------
# Illegal fixtures: checker/parser must reject (parse error or any
# diagnostic).  Never run through the oracle.
# --------------------------------------------------------------------------

class IllegalRejectionTests(unittest.TestCase):
    def test_illegal_registry_covers_corpus(self):
        illegal_ids = {e["id"] for e in ILLEGAL_ENTRIES}
        self.assertTrue(
            set(ILLEGAL_KNOWN_FAILURES) <= illegal_ids,
            f"stale illegal pins: "
            f"{sorted(set(ILLEGAL_KNOWN_FAILURES) - illegal_ids)}")
        self.assertGreaterEqual(len(illegal_ids), 50,
                                "illegal corpus shrank unexpectedly")


def _make_illegal_test(entry: dict, pinned: str | None):
    fid = entry["id"]

    def _test(self: IllegalRejectionTests) -> None:
        c = probe_checker(_read(entry))
        ctx = (f"{fid}: checker kind={c['kind']} codes={c['codes']} "
               f"({c['detail']})")
        self.assertFalse(c["crashed"],
                         f"checker crashed instead of diagnosing: {ctx}")
        self.assertFalse(
            c["accepted"],
            f"illegal fixture accepted (need ParseError or >=1 diagnostic): "
            f"{ctx}")

    _test.__name__ = f"test_illegal_{_slug(fid)}"
    _test.__doc__ = (f"illegal {fid} ({entry['path']}) must be rejected"
                     + (f" -- xfail pinned: {pinned}" if pinned else ""))
    return _test


for _entry in ILLEGAL_ENTRIES:
    _fn = _make_illegal_test(_entry, ILLEGAL_KNOWN_FAILURES.get(_entry["id"]))
    if _entry["id"] in ILLEGAL_KNOWN_FAILURES:
        _fn = unittest.expectedFailure(_fn)
    setattr(IllegalRejectionTests, _fn.__name__, _fn)
del _entry, _fn

if __name__ == "__main__":
    unittest.main()
