#!/usr/bin/env python3
"""Universal (SMT) proof of Nova signed-integer trap conditions, all widths.

What this proves
----------------
For every signed width ``w`` in {8, 16, 32, 64, 128} and *all* operands of
that width (universally quantified by Z3, never sampled), with
``MIN = -2**(w-1)``, ``MAX = 2**(w-1)-1``, ``S_m(x)`` the signed ``Int``
conversion of an ``m``-bit vector (SMT-LIB ``bv2nat`` case split) and
``A = S_w(a)``, ``B = S_w(b)``:

* signed ``+``, ``-``, ``*`` overflow (the ``w``-bit result does not
  represent the exact value -- it wrapped) iff the exact result
  ``A+B`` / ``A-B`` / ``A*B`` lies outside ``[MIN, MAX]``;
* unary ``-`` overflows iff ``A = MIN``;
* for ``/`` and ``%`` (truncating division): a representable exact
  quotient/remainder pair exists iff ``B != 0`` and not
  (``A = MIN`` and ``B = -1``) -- i.e. division by zero and ``MIN/-1``
  are the only trap cases, in the exact-math (``Int`` conversion) model.
  Off those inputs the ``Int`` truncating quotient ``Q`` (defined below
  from ``Int`` ``div``/``mod`` on ``|A|``, ``|B|``) satisfies
  ``A = Q*B + R`` with ``R = A - Q*B``, ``|R| < |B|``, ``R`` zero or of
  ``A``'s sign, and ``Q`` in range; on trap inputs no in-range pair
  satisfies that spec (at ``MIN/-1`` the true quotient ``2**(w-1)`` is
  unrepresentable).  Identifying SMT-LIB ``bvsdiv``/``bvsrem`` with this
  truncating spec off trap inputs is the *definition* of those operators
  in SMT-LIB; divider-circuit equivalence queries to Z3 timed out at
  widths >= 16 in our testing, so -- unlike ``+ - *``/neg below, where
  bit-vector agreement with exact math *is* proved -- no circuit-level
  row is claimed for ``/``/``%``.  See the report's *Limits*.

How it verifies (proof architecture)
------------------------------------
Direct mixed bit-vector/``Int`` queries of the form
``S_wide(wide_op) = Int_op(S(a), S(b))`` time out in Z3 at widths >= 32
(bit-blasting an adder/multiplier/divider into ``bv2nat`` weighted sums
is hard for its SMT kernel), while three families of queries are fast at
every width including 128/256/512 bits:

1. *Generic conversion lemmas* over free bit-vectors (range of
   ``S_m``/``bv2nat``, sign-extension conversions, representability:
   ``y != sext(extract(y))`` iff ``S(y)`` out of the narrower range,
   ``bv2nat`` of ``concat`` decomposition, ``bv2nat`` of zero-extended
   add/mul) -- Z3's simplifier/axiomatization discharges these directly.
2. *Pure bit-vector identities* (low-bits of wide ops, ring identities,
   embeddings into doubled widths) -- ordinary SAT on adder/multiplier
   circuits, no ``Int`` conversion of computed terms.
3. *Pure ``Int`` queries* for the div/mod classification (no circuits).

Headline equalities (``S_wide(wide_op) = Int_op(A, B)``) are then derived
by explicit, elementary algebra stated in the generated report:
embed the width-``m`` operation into width ``2m`` via zero-extension
(family 2 low-bits + family 1 ``bv2nat`` homomorphism for zero-extended
add/mul), decompose ``bv2nat`` at ``2m`` via ``concat`` (family 1) to get
a congruence modulo ``2^m``, and conclude by congruence + range
(two integers in ``[MIN_m, MAX_m]`` congruent modulo ``2^m`` are equal).
Overflow-iff-out-of-range then follows from representability
(family 1) composed with the low-bits identities (family 2).  Every
Z3-checked link is a row in the report table; every human step is
spelled out in the report's *Derivation* section.  Nothing is hidden in
the solver: if a row below were ``unknown``/``sat``, the corresponding
derivation step would be unproved and the verdict would say so.

Backend: the Z3 *binary* (SMT-LIB2 over stdin) when present; otherwise
the Python ``z3`` module via ``parse_smt2_string``.  If neither is
available the script reports Z3 unavailable and exits 2; it never
installs anything (no ``pip install``).  On the generation host the
Python module was absent and the system binary (Z3 4.16.0) was present;
the report records the environment actually used.

Soundness, honestly: every ``unsat`` is conditional on (i) Z3's
soundness -- no independently kernel-checked certificate is produced --
and (ii) the SMT encodings faithfully stating the rows named in the
report (auditable in the builders below).  This proves trap
*conditions* modulo Z3; it does not prove that any Nova implementation
realizes them (see ``proofs/numeric_traps.py`` for the i64 oracle
corpus), and it excludes shifts, unsigned widths, floats, conversions
and named ``wrapping_*`` forms (report *Limits*).

Usage (from the Nova repository root)::

    python3 proofs/z3_numeric.py            # run all proofs + regenerate proofs/Z3-NUMERIC.md
    python3 proofs/z3_numeric.py --check    # run + fail if Z3-NUMERIC.md is stale
    python3 proofs/z3_numeric.py --widths 8,16 --timeout-ms 60000

Exit status: 0 iff every row is ``unsat`` (and, with ``--check``, iff
the document matches); 1 if any row is ``sat``/``unknown``/error;
2 if Z3 is unavailable or the backend sanity check fails.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

PROOFS_DIR = Path(__file__).resolve().parent
WIDTHS_DEFAULT = [8, 16, 32, 64, 128]


# ---------------------------------------------------------------------------
# Z3 discovery (binary preferred, Python module as fallback; never install)
# ---------------------------------------------------------------------------
@dataclass
class Backend:
    kind: str                      # "binary" | "python-module"
    version: str                   # solver version string, best effort
    detail: str                    # discovery record for the report
    binary: str | None = None
    timeout_ms: int = 15_000

    def run(self, smt: str) -> tuple[str, float]:
        """Run one SMT-LIB2 query; return (status, elapsed_seconds)."""
        t0 = time.time()
        if self.kind == "binary":
            query = f"(set-option :timeout {self.timeout_ms})\n{smt}"
            try:
                proc = subprocess.run(
                    [self.binary, "-smt2", "-in"],
                    input=query, text=True, capture_output=True,
                    timeout=self.timeout_ms // 1000 + 60,
                )
            except subprocess.TimeoutExpired:
                return "unknown", time.time() - t0
            out = proc.stdout.strip()
            if "(error" in out or "error" in proc.stderr:
                return "error", time.time() - t0
            first = out.splitlines()[0].strip() if out else ""
            status = first if first in ("unsat", "sat", "unknown") else "error"
            return status, time.time() - t0
        # Python-module fallback (binary path is the exercised one).
        import z3  # noqa: PLC0415 - optional dependency, probed at discovery

        formulas = z3.parse_smt2_string(smt)
        solver = z3.Solver()
        solver.set(timeout=self.timeout_ms)
        solver.add(formulas)
        result = solver.check()
        status = {"unsat": "unsat", "sat": "sat"}.get(str(result), "unknown")
        return status, time.time() - t0


def _binary_version(binary: str) -> str:
    try:
        out = subprocess.run([binary, "--version"], text=True,
                             capture_output=True, timeout=30).stdout.strip()
        return out.splitlines()[0] if out else "unknown version"
    except Exception:  # pragma: no cover - best-effort discovery
        return "unknown version"


def discover_backend(timeout_ms: int) -> Backend | None:
    """Return a usable Z3 backend, or None if Z3 is unavailable (report)."""
    binary = os.environ.get("Z3_BIN") or shutil.which("z3") or "/usr/bin/z3"
    module_status = "absent"
    module_version = ""
    try:
        import z3  # noqa: PLC0415

        module_version = z3.get_version_string()
        module_status = "present"
    except Exception as exc:  # ModuleNotFoundError on the generation host
        module_status = f"absent ({type(exc).__name__})"

    if binary and Path(binary).exists():
        version = _binary_version(binary)
        return Backend(
            kind="binary",
            version=version,
            detail=(
                f"Z3 binary backend: `{binary}` ({version}); "
                f"Python `z3` module: {module_status}"
                + (f", version {module_version}" if module_version else "")
                + ". No packages were installed by this script."
            ),
            binary=binary,
            timeout_ms=timeout_ms,
        )
    if module_status == "present":
        return Backend(
            kind="python-module",
            version=f"Python z3 {module_version}",
            detail=(
                f"Z3 Python-module backend (version {module_version}); "
                "no `z3` binary found on PATH. No packages were installed."
            ),
            timeout_ms=timeout_ms,
        )
    print(
        "ERROR: Z3 unavailable: no `z3` binary found (PATH or $Z3_BIN) and "
        "the Python `z3` module cannot be imported. Per instructions this "
        "script does not pip-install anything; install Z3 (system package "
        "or binary) and re-run.",
        file=sys.stderr,
    )
    return None


def backend_sanity(backend: Backend) -> bool:
    """Guard against a backend that answers everything the same way."""
    sat_status, _ = backend.run("(assert true)\n(check-sat)\n")
    unsat_status, _ = backend.run("(assert false)\n(check-sat)\n")
    ok = (sat_status, unsat_status) == ("sat", "unsat")
    if not ok:
        print(
            f"ERROR: backend sanity check failed: 'true' -> {sat_status!r}, "
            f"'false' -> {unsat_status!r} (expected 'sat'/'unsat'); "
            "refusing to trust further results.",
            file=sys.stderr,
        )
    return ok


# ---------------------------------------------------------------------------
# SMT-LIB construction helpers
# ---------------------------------------------------------------------------
def sdef(name: str, w: int) -> str:
    """Signed conversion S_w: BV_w -> Int (bv2nat case split at 2^(w-1))."""
    half = 1 << (w - 1)
    mod = 1 << w
    return (
        f"(define-fun {name} ((x (_ BitVec {w}))) Int "
        f"(let ((u (bv2nat x))) (ite (< u {half}) u (- u {mod}))))"
    )


def sext(expr: str, by: int) -> str:
    return f"((_ sign_extend {by}) {expr})"


def zext(expr: str, by: int) -> str:
    return f"((_ zero_extend {by}) {expr})"


def bvconst(v: int, m: int) -> str:
    return f"(_ bv{v % (1 << m)} {m})"


def msb_is(v: str, m: int, bit: int) -> str:
    return f"(= ((_ extract {m - 1} {m - 1}) {v}) #b{bit})"


def abs_int(expr: str) -> str:
    return f"(ite (< {expr} 0) (- {expr}) {expr})"


def signcond(remainder: str, dividend: str) -> str:
    """remainder is 0, or has the dividend's (strict) sign."""
    return (
        f"(or (= {remainder} 0) "
        f"(and (> {remainder} 0) (> {dividend} 0)) "
        f"(and (< {remainder} 0) (< {dividend} 0)))"
    )


def assert_not(expr: str) -> str:
    return f"(assert (not {expr}))\n(check-sat)\n"


def assert_and(*parts: str) -> str:
    return "(assert (and " + " ".join(parts) + "))\n(check-sat)\n"


@dataclass
class Theorem:
    tid: str
    title: str
    width: int                     # proof width w (generic rows may use m != w)
    smt: str
    expected: str = "unsat"
    status: str = "not-run"
    elapsed_s: float = 0.0


def width_theorems(w: int) -> list[Theorem]:
    """All Z3 rows for proof width w.  Each asserts a negation (or a direct
    contradiction for trap rows) expected to be `unsat`."""
    lo, hi = -(1 << (w - 1)), (1 << (w - 1)) - 1
    wp1, w2 = w + 1, 2 * w
    out: list[Theorem] = []

    def add(tid: str, title: str, smt: str) -> None:
        out.append(Theorem(tid=tid, title=title, width=w, smt=smt))

    # ---- generic conversion lemmas (free bit-vectors) ----------------------
    for m in (w, wp1, w2):
        add(
            f"conversion_range_{m}",
            f"for all `x : BV{m}`, `{-1 << (m - 1)} <= S{m}(x) <= {(1 << (m - 1)) - 1}`",
            sdef("s", m) + "\n"
            f"(declare-const x (_ BitVec {m}))\n"
            + assert_not(f"(and (<= {-(1 << (m - 1))} (s x)) (<= (s x) {(1 << (m - 1)) - 1}))"),
        )
    for m in (w, wp1):
        add(
            f"bv2nat_range_{m}",
            f"for all `x : BV{m}`, `bv2nat(x) < 2^{m}`",
            f"(declare-const x (_ BitVec {m}))\n"
            + assert_not(f"(< (bv2nat x) {1 << m})"),
        )
    add(
        f"bv2nat_eq_zero_{wp1}",
        f"for all `x : BV{wp1}`, `bv2nat(x) = 0` iff `x = 0`",
        f"(declare-const x (_ BitVec {wp1}))\n"
        f"(assert (xor (= (bv2nat x) 0) (= x {bvconst(0, wp1)})))\n(check-sat)\n",
    )
    add(
        "sext_unsigned_1",
        f"for all `x : BV{w}`, `U{wp1}(sext1(x)) = U(x) + (msb ? 2^{w} : 0)`",
        f"(declare-const x (_ BitVec {w}))\n"
        + assert_not(f"(= (bv2nat {sext('x', 1)}) (+ (bv2nat x) (ite {msb_is('x', w, 1)} {1 << w} 0)))"),
    )
    add(
        "sext_unsigned_w",
        f"for all `x : BV{w}`, `U{2 * w}(sext(x)) = U(x) + (msb ? 2^{2*w} - 2^{w} : 0)`",
        f"(declare-const x (_ BitVec {w}))\n"
        + assert_not(f"(= (bv2nat {sext('x', w)}) (+ (bv2nat x) (ite {msb_is('x', w, 1)} {(1 << (2 * w)) - (1 << w)} 0)))"),
    )
    definit = f"s{wp1}"
    add(
        f"repr_{wp1}",
        f"for all `y : BV{wp1}`, `y != sext1(extract y)` iff `S{wp1}(y)` outside `[{lo}, {hi}]`",
        sdef(definit, wp1) + "\n"
        f"(declare-const y (_ BitVec {wp1}))\n"
        f"(assert (xor (not (= y {sext(f'((_ extract {w - 1} 0) y)', 1)})) "
        f"(or (< ({definit} y) {lo}) (> ({definit} y) {hi}))))\n(check-sat)\n",
    )
    add(
        f"repr_{w2}",
        f"for all `y : BV{w2}`, `y != sext(extract y)` iff `S{w2}(y)` outside `[{lo}, {hi}]`",
        sdef("s", w2) + "\n"
        f"(declare-const y (_ BitVec {w2}))\n"
        f"(assert (xor (not (= y {sext(f'((_ extract {w - 1} 0) y)', w)})) "
        f"(or (< (s y) {lo}) (> (s y) {hi}))))\n(check-sat)\n",
    )
    for m in (wp1, w2):
        add(
            f"concat_decompose_{m}",
            f"for all `L H : BV{m}`, `U(concat H L) = U(H) * 2^{m} + U(L)`",
            f"(declare-const L (_ BitVec {m}))(declare-const H (_ BitVec {m}))\n"
            + assert_not(f"(= (bv2nat (concat H L)) (+ (* (bv2nat H) {1 << m}) (bv2nat L)))"),
        )
        add(
            f"eq_concat_extract_{m}",
            f"for all `Z : BV{2 * m}`, `Z = concat(high, low)`",
            f"(declare-const Z (_ BitVec {2 * m}))\n"
            + assert_not(f"(= Z (concat ((_ extract {2 * m - 1} {m}) Z) ((_ extract {m - 1} 0) Z)))"),
        )
    add(
        f"uadd_zext_{wp1}",
        f"for all `X Y : BV{wp1}`, `U(bvadd(zext X, zext Y)) = U(X) + U(Y)` (at width {2 * wp1})",
        f"(declare-const X (_ BitVec {wp1}))(declare-const Y (_ BitVec {wp1}))\n"
        + assert_not(f"(= (bv2nat (bvadd {zext('X', wp1)} {zext('Y', wp1)})) (+ (bv2nat X) (bv2nat Y)))"),
    )
    add(
        f"umul_zext_{w2}",
        f"for all `X Y : BV{w2}`, `U(bvmul(zext X, zext Y)) = U(X) * U(Y)` (at width {4 * w})",
        f"(declare-const X (_ BitVec {w2}))(declare-const Y (_ BitVec {w2}))\n"
        + assert_not(f"(= (bv2nat (bvmul {zext('X', w2)} {zext('Y', w2)})) (* (bv2nat X) (bv2nat Y)))"),
    )
    add(
        f"neg_self_{wp1}",
        f"for all `y : BV{wp1}`, `bvadd(bvneg(y), y) = 0`",
        f"(declare-const y (_ BitVec {wp1}))\n"
        + assert_not(f"(= (bvadd (bvneg y) y) {bvconst(0, wp1)})"),
    )
    add(
        f"bvsub_def_{wp1}",
        f"for all `X Y : BV{wp1}`, `bvsub(X, Y) = bvadd(X, bvneg(Y))`",
        f"(declare-const X (_ BitVec {wp1}))(declare-const Y (_ BitVec {wp1}))\n"
        + assert_not(f"(= (bvsub X Y) (bvadd X (bvneg Y)))"),
    )
    add(
        "int2bv_conv",
        f"for all `Int A` in `[{lo}, {hi}]`, `S(int2bv(A)) = A`",
        sdef("s", w) + "\n(declare-const A Int)\n"
        + assert_and(f"(<= {lo} A)", f"(<= A {hi})",
                     f"(not (= (s ((_ int2bv {w}) A)) A))"),
    )

    # ---- pure bit-vector identities (no Int conversion of computed terms) --
    decls_ab = (f"(declare-const a (_ BitVec {w}))\n"
                f"(declare-const b (_ BitVec {w}))\n")
    add(
        "lowbits_add",
        f"`extract(bvadd{wp1}(sext a, sext b)) = bvadd(a, b)`",
        decls_ab + assert_not(
            f"(= ((_ extract {w - 1} 0) (bvadd {sext('a', 1)} {sext('b', 1)})) (bvadd a b))"),
    )
    add(
        "lowbits_sub",
        f"`extract(bvsub{wp1}(sext a, sext b)) = bvsub(a, b)`",
        decls_ab + assert_not(
            f"(= ((_ extract {w - 1} 0) (bvsub {sext('a', 1)} {sext('b', 1)})) (bvsub a b))"),
    )
    add(
        "lowbits_mul",
        f"`extract(bvmul{w2}(sext a, sext b)) = bvmul(a, b)`",
        decls_ab + assert_not(
            f"(= ((_ extract {w - 1} 0) (bvmul {sext('a', w)} {sext('b', w)})) (bvmul a b))"),
    )
    add(
        "lowbits_neg",
        f"`extract(bvneg{wp1}(sext a)) = bvneg(a)`",
        f"(declare-const a (_ BitVec {w}))\n" + assert_not(
            f"(= ((_ extract {w - 1} 0) (bvneg {sext('a', 1)})) (bvneg a))"),
    )
    add(
        f"embed_lowbits_add_{wp1}",
        f"for all `X Y : BV{wp1}`, `extract(bvadd(zext X, zext Y)) = bvadd(X, Y)` (width {2 * wp1} -> {wp1})",
        f"(declare-const X (_ BitVec {wp1}))(declare-const Y (_ BitVec {wp1}))\n"
        + assert_not(
            f"(= ((_ extract {wp1 - 1} 0) (bvadd {zext('X', wp1)} {zext('Y', wp1)})) (bvadd X Y))"),
    )
    add(
        "embed_lowbits_mul",
        f"`extract(bvmul(zext(sext a), zext(sext b))) = bvmul{2 * w}(sext a, sext b)` (width {4 * w} -> {2 * w})",
        decls_ab + assert_not(
            f"(= ((_ extract {w2 - 1} 0) (bvmul {zext(sext('a', w), w2)} {zext(sext('b', w), w2)})) "
            f"(bvmul {sext('a', w)} {sext('b', w)}))"),
    )

    # ---- div/mod classification in the exact Int model (no BV circuits) ----
    A, B, Q, R = "A", "B", "Q", "R"
    qabs = f"(div {abs_int(A)} {abs_int(B)})"
    qtrunc = f"(ite (= (< {A} 0) (< {B} 0)) {qabs} (- {qabs}))"
    rtrunc = f"(- {A} (* {qtrunc} {B}))"
    trap = f"(or (= {B} 0) (and (= {A} {lo}) (= {B} -1)))"
    rng = (f"(and (<= {lo} {A}) (<= {A} {hi}) "
           f"(<= {lo} {B}) (<= {B} {hi}))")
    spec_q = (f"(and (<= {lo} {qtrunc}) (<= {qtrunc} {hi}) "
              f"(< {abs_int(rtrunc)} {abs_int(B)}) {signcond(rtrunc, A)})")
    add(
        "divmod_representable",
        "for all `Int A B` in range, if not trap (`B=0` or `MIN/-1`) then the "
        "truncating quotient from `Int` div is in range and satisfies the trunc spec",
        "(declare-const A Int)(declare-const B Int)\n"
        + assert_and(rng, f"(not {trap})", f"(not {spec_q})"),
    )
    pair = (f"(and (= {A} (+ (* {Q} {B}) {R})) "
            f"(< {abs_int(R)} {abs_int(B)}) {signcond(R, A)} "
            f"(<= {lo} {Q}) (<= {Q} {hi}) {rng})")
    add(
        "divmod_trap_div0",
        "`B = 0`: no in-range `(Q, R)` satisfies the truncating spec",
        "(declare-const A Int)(declare-const B Int)(declare-const Q Int)(declare-const R Int)\n"
        + assert_and(f"(= {B} 0)", pair),
    )
    add(
        "divmod_trap_minneg1",
        "`A = MIN, B = -1`: no in-range `(Q, R)` satisfies the truncating spec "
        "(true quotient `2^(w-1)` is unrepresentable, for this width w)",
        "(declare-const A Int)(declare-const B Int)(declare-const Q Int)(declare-const R Int)\n"
        + assert_and(f"(= {A} {lo})", f"(= {B} -1)", pair),
    )
    return out


# ---------------------------------------------------------------------------
# Report generation (deterministic: no timestamps, no elapsed times)
# ---------------------------------------------------------------------------
def render_markdown(theorems: list[Theorem], backend: Backend,
                    widths: list[int]) -> str:
    total = len(theorems)
    passed = [t for t in theorems if t.status == "unsat"]
    failed = [t for t in theorems if t.status != "unsat"]
    lines: list[str] = []
    w = lines.append
    w("# Signed numerics — universal Z3 proof of trap conditions (i8…i128)")
    w("")
    w("Status: **universal SMT proof, modulo Z3 soundness and the spelled-out "
      "elementary algebra in *Derivation*** — generated by "
      "`proofs/z3_numeric.py`. Every row below is quantified over *all* "
      "operands of its width (Z3 `unsat` on the negated row); the headline "
      "theorems are then derived from the rows by the explicit steps in "
      "*Derivation*, each step citing the rows it uses. This complements "
      "the executable i64 boundary corpus in `proofs/numeric_traps.py` / "
      "`proofs/NUMERIC-TRAPS.md` (implementation-side evidence). See "
      "*Soundness* and *Limits* before quoting.")
    w("")
    w("| Artifact | Role |")
    w("|---|---|")
    w("| `proofs/z3_numeric.py` | Row encodings (SMT-LIB2 builders) and runner; regenerates this file. The *Derivation* below is the human-checked composition; its steps cite row `tid`s from the table. |")
    w("| `spec/SEMANTICS.md` §4 | Normative trap table: `δ+ δ- δ*` defined iff exact result in range else overflow-trap; unary `δ-` iff `a != MIN`; `δ/ δ%` defined iff `b != 0` and quotient representable (truncating; `%` follows quotient, `MIN/-1` traps on both) else trap. |")
    w("| `proofs/SOUNDNESS.md` SN-4 | Numerics-totality theorem this mechanizes for signed trap *conditions* at widths 8/16/32/64/128 (its prior evidence was i64 oracle-corpus only). |")
    w("| `proofs/NUMERIC-TRAPS.md` | Executable oracle corpus (i64, boundary pairs): implementation-side evidence; this file is the universal all-widths condition-side evidence. |")
    w("")
    w("Reproduce (from the repository root):")
    w("")
    w("```sh")
    w("python3 proofs/z3_numeric.py            # run all proofs + regenerate this file")
    w("python3 proofs/z3_numeric.py --check    # run + fail if this file is stale")
    w("```")
    w("")
    w("## Solver environment")
    w("")
    w(f"- {backend.detail}")
    w("- Method per row: a self-contained SMT-LIB2 query asserting the "
      "negation of the row statement (for trap rows, the allegedly "
      "satisfying assignment itself); the row holds universally iff Z3 "
      "answers `unsat`. `sat`, `unknown` (incl. timeout) and any "
      "solver/parse error are failures, in the table and the exit code.")
    w("")
    w("## Definitions")
    w("")
    w("- `U_m(x) = bv2nat(x)`; `S_m(x)` is `U_m(x)` if `U_m(x) < 2^(m-1)` "
      "else `U_m(x) - 2^m` (the `sdef` in the script) — the exact signed "
      "integer the bits denote. `MIN_m = -2^(m-1)`, `MAX_m = 2^(m-1)-1`; "
      "for proof width `w`, `A = S_w(a)`, `B = S_w(b)`, `MIN = MIN_w`, "
      "`MAX = MAX_w`. From the definition (human, no solver): "
      "`S_m(x) ≡ U_m(x) (mod 2^m)`; `msb(x)=1` iff `U_m(x) >= 2^(m-1)` iff "
      "`S_m(x) = U_m(x) - 2^m`.")
    w("- *Exact result* of `+ - *` / unary `-`: computed in a wider "
      "bit-vector (`w+1` bits for `+ -` and negation, `2w` for `*`, "
      "operands sign-extended — wide enough that it cannot wrap), then "
      "converted by `S` at the wider width. *Overflow*: the wide exact "
      "result differs from the sign-extension of the `w`-bit truncated "
      "result (representability failure), **not** defined as \"exact "
      "result out of range\" — the iff is the theorem.")
    w("- *Truncating spec* for `(Q, R)` given `(A, B)`, `B != 0`: "
      "`A = Q*B + R`, `|R| < |B|`, `R = 0` or `sign(R) = sign(A)`. "
      "The `divmod_representable` row uses `Q` built from `Int` `div` on "
      "`|A|, |B|` with `A`'s/`B`'s signs, `R = A - Q*B`.")
    w("- *Congruence+range* (human lemma used repeatedly): if "
      "`u, v ∈ [MIN_m, MAX_m]` and `u ≡ v (mod 2^m)` then `u = v` "
      "(difference is a multiple of `2^m` of absolute value `< 2^m`).")
    w("")
    w("## Derivation of the headline theorems")
    w("")
    w("Rows are cited as `tid` at the relevant width; `m` below is `w+1` "
      "unless stated. All steps not citing a row are elementary integer/"
      "bit-vector algebra from the definitions above.")
    w("")
    w("**D1 (unsigned negation, width `m`).** For `Z : BV_m`, `Z != 0`: "
      "`U_m(bvneg Z) = 2^m - U_m(Z)`.")
    w("- Let `W = bvadd_{2m}(zext(bvneg Z), zext Z)`. Then "
      "`U_{2m}(W) = U_m(bvneg Z) + U_m(Z)` (`uadd_zext_m`).")
    w("- `extract_m(W) = bvadd_m(bvneg Z, Z) = 0` (`embed_lowbits_add_m`, "
      "`neg_self_m`). By `eq_concat_extract_m` + `concat_decompose_m`, "
      "`U_{2m}(W) = U_m(high(W)) * 2^m + U_m(extract_m(W))`, so the sum "
      "above is a multiple of `2^m`; by `bv2nat_range_m` it is `< 2^(m+1)`, "
      "hence in `{0, 2^m}`.")
    w("- `Z != 0` gives `bvneg Z != 0` (else `neg_self_m` yields `Z = 0`), "
      "so `U_m(bvneg Z) > 0` (`bv2nat_eq_zero_m`); the sum is `2^m`. ∎")
    w("")
    w("**D2 (`S` of exact sum).** `S_{w+1}(wide_add) = A + B` for all `a, b`.")
    w("- Congruence mod `2^(w+1)`: `S_{w+1}(wide_add) ≡ U_{w+1}(wide_add)` "
      "(definition); embedding `wide_add` as `extract` of "
      "`bvadd_{2w+2}(zext(sext a), zext(sext b))` (`embed_lowbits_add`) "
      "with `uadd_zext_{w+1}` and the `concat` decomposition gives "
      "`U_{w+1}(wide_add) ≡ U_{w+1}(sext a) + U_{w+1}(sext b)`; by "
      "`sext_unsigned_1`, `U_{w+1}(sext a) = U_w(a) + msb(a)*2^w ≡ "
      "U_w(a) - msb(a)*2^w = A` (difference `msb(a)*2^(w+1)`), similarly "
      "for `b`, so `S_{w+1}(wide_add) ≡ A + B`.")
    w("- Range: `S_{w+1}(wide_add) ∈ [MIN_{w+1}, MAX_{w+1}]` "
      "(`conversion_range_{w+1}`); `A + B ∈ [2*MIN, 2*MAX] = "
      "[-2^w, 2^w - 2] ⊆ [MIN_{w+1}, MAX_{w+1}]` (`conversion_range_w`). "
      "Congruence+range ⇒ equality. ∎")
    w("")
    w("**D3 (`S` of exact difference).** `S_{w+1}(wide_sub) = A - B`.")
    w("- `wide_sub = bvadd_{w+1}(sext a, bvneg(sext b))` (`bvsub_def_{w+1}`). "
      "Congruence as in D2, with `U_{w+1}(bvneg(sext b)) ≡ -U_{w+1}(sext b) "
      "≡ -B` by D1 at `m = w+1` applied to `Z = sext b` (subcase `b = 0`: "
      "`sext b = 0`, both sides `0`, definitional). Range: "
      "`A - B ∈ [-(2^w - 1), 2^w - 1] ⊆ [MIN_{w+1}, MAX_{w+1}]`. ∎")
    w("")
    w("**D4 (`S` of exact product).** `S_{2w}(wide_mul) = A * B`.")
    w("- Congruence mod `2^(2w)`: embed at width `4w` "
      "(`embed_lowbits_mul`, `umul_zext_{2w}`, `concat` decomposition at "
      "`2w`) to get `U_{2w}(wide_mul) ≡ U_{2w}(sext a) * U_{2w}(sext b)`; "
      "by `sext_unsigned_w`, `U_{2w}(sext a) ≡ A` (difference "
      "`msb(a)*2^(2w)`), products congrue, and `S_{2w}(wide_mul) ≡ "
      "U_{2w}(wide_mul)` (definition).")
    w("- Range: `|A|, |B| <= 2^(w-1)` (`conversion_range_w`) gives "
      "`A*B ∈ [-2^(2w-2), 2^(2w-2)] ⊆ [MIN_{2w}, MAX_{2w}]`; and "
      "`S_{2w}(wide_mul)` in range (`conversion_range_{2w}`). "
      "Congruence+range ⇒ equality. ∎")
    w("")
    w("**D5 (`S` of exact negation).** `S_{w+1}(wide_neg) = -A`.")
    w("- Congruence: `U_{w+1}(bvneg(sext a)) ≡ -U_{w+1}(sext a) ≡ -A` "
      "(D1 at `w+1`; `a = 0` subcase definitional), as in D2/D3. Range: "
      "`-A ∈ [-(2^(w-1)-1), 2^(w-1)] ⊆ [MIN_{w+1}, MAX_{w+1}]`. ∎")
    w("")
    w("**D6 (overflow iff exact out of range, `+ - *`).** For each op, "
      "`overflow ↔ wide != sext(extract_w(wide))` by `lowbits_*` "
      "(the truncated result is the low `w` bits of the wide result); "
      "`↔ S_wide(wide) ∉ [MIN, MAX]` by `repr_{w+1}` / `repr_{2w}`; "
      "`↔ Int_op(A, B) ∉ [MIN, MAX]` by D2/D3/D4. ∎")
    w("")
    w("**D7 (negation).** `overflow_neg ↔ S_{w+1}(wide_neg) ∉ [MIN, MAX]` "
      "(`repr_{w+1}` + `lowbits_neg`) `↔ -A ∉ [MIN, MAX]` (D5) "
      "`↔ A = MIN`: indeed `-A < MIN` would need `A > MAX` (impossible, "
      "`conversion_range_w`), and `-A > MAX` iff `A < MIN + 1` iff "
      "`A = MIN` (integrality + `A >= MIN`). ∎")
    w("")
    w("**D8 (div/mod classification, exact-`Int` model).** For "
      "`A, B ∈ [MIN, MAX]` (every bit-vector operand arises this way by "
      "`conversion_range_w` + `int2bv_conv`): if not trap "
      "(`B != 0` and not `A = MIN, B = -1`) then `divmod_representable` "
      "gives an in-range truncating pair; if trap then "
      "`divmod_trap_div0` / `divmod_trap_minneg1` show no in-range pair "
      "exists. Hence: representable exact truncating result iff not "
      "trap — `B = 0` and `MIN/-1` are the only trap cases. That `%` "
      "traps at `MIN/-1` follows the spec's quotient rule "
      "(`SEMANTICS.md` §4: `%` follows the quotient), since the lemma "
      "shows the *quotient* is unrepresentable (the remainder `0` alone "
      "would be representable). ∎")
    w("")
    w("## Results per row")
    w("")
    w(f"**{len(passed)}/{total} rows `unsat`**"
      + ("" if not failed else f" — {len(failed)} not proved; the "
         "derivation steps citing them are NOT established"))
    w("")
    w("| Width | Row | Statement | Expected | Z3 |")
    w("|---|---|---|---|---|")
    for t in theorems:
        w(f"| i{t.width} | `{t.tid}` | {t.title} | `{t.expected}` | "
          f"**{t.status}** |")
    w("")
    if failed:
        w("### Not proved")
        w("")
        for t in failed:
            w(f"- `i{t.width}` `{t.tid}`: {t.status} (expected `{t.expected}`)")
        w("")
    w("## Soundness — what \"proved\" means here")
    w("")
    w("- **Modulo Z3 soundness.** Each `unsat` is trusted on Z3's word "
      "(bit-blasting, simplifier distributivity lemmas for zero-extended "
      "`bv2nat`, arithmetic procedures). No proof certificate is emitted "
      "or kernel-re-checked by an independent checker. A Z3 bug "
      "spuriously answering `unsat` would silently invalidate the "
      "affected rows and every derivation step citing them; the backend "
      "sanity check only catches gross backend failure.")
    w("- **Modulo encoding fidelity.** The SMT-LIB is hand-generated by "
      "the builders in `z3_numeric.py`; a transcription error would "
      "prove a different statement than the row names. Builders are "
      "deliberately direct (one assertion per row) for eyeball audit "
      "against `spec/SEMANTICS.md` §4 and the *Derivation* citations.")
    w("- **Modulo the spelled-out algebra.** The *Derivation* "
      "congruence/range/embedding steps are human mathematics, given in "
      "full so each can be checked without trusting code beyond the "
      "cited rows. They are elementary (interval arithmetic, congruence "
      "`mod 2^m`, definitional `extract`/`sext` facts) but they are "
      "*not* machine-checked — that is the honest boundary of this "
      "artifact, stated here rather than hidden.")
    w("- Determinism: no timestamps/timings in this file, so `--check` "
      "is stable for a fixed solver version.")
    w("")
    w("## Limits — what this proof does NOT cover")
    w("")
    w(f"- **Signed widths {', '.join('i' + str(x) for x in widths)} only**, "
      "as tasked. Unsigned widths are analogous but not proved here.")
    w("- **Trap conditions, not an implementation.** This proves *when* "
      "bare signed `+ - * / %` and unary `-` trap vs. produce the exact "
      "result, modulo Z3 + the derivation algebra. That a Nova "
      "implementation *realizes* these conditions remains oracle-corpus / "
      "conformance / future-compiler evidence (`NUMERIC-TRAPS.md`, "
      "SOUNDNESS G4/G5) — not this file.")
    w("- **Div/mod circuit agreement is definitional here, not a Z3 "
      "row.** D8 proves the trap *classification* in the exact-`Int` "
      "model. That SMT-LIB `bvsdiv`/`bvsrem` compute the truncating "
      "quotient/remainder off trap inputs is SMT-LIB's definition of "
      "those operators; Z3 divider-equivalence queries timed out at "
      "widths >= 16 in our testing (60–600 s budgets, several tactics), "
      "so — unlike `+ - *`/neg, where wide-bit-vector agreement with "
      "exact math *is* proved by D2–D6 — no circuit row for `/`/`%` is "
      "claimed. Quote D8 as an `Int`-model classification, which is "
      "what the task's \"model exact math in Z3 `Int` conversion\" "
      "asks for.")
    w("- **Out of scope:** shifts (bad-shift traps), compound "
      "assignment, literals/const-folds (`NOVA-NUM001`/`NOVA-NUM007` "
      "are compile-time), conversions (semantics unsettled, SN-4), "
      "floats/`f16`, named `wrapping_*`/`checked_*`/`saturating_*` "
      "forms (outside the bare-op claim by design).")
    w("- **One solver, one encoding author.** Independent replication "
      "means: different Z3 version/backend, or a proof-assistant "
      "formalization of the same rows + derivation. Until then each "
      "row reads \"this Z3 says `unsat` for this encoding\".")
    w("")
    w("## Verdict")
    w("")
    if not failed:
        w(f"**PASS (modulo Z3 soundness + derivation algebra, above)** — "
          f"{len(passed)}/{total} rows `unsat` at widths "
          f"{', '.join(str(x) for x in widths)}. By D6: signed `+ - *` "
          "overflow iff the exact result is outside `[MIN, MAX]`; by "
          "D7: negation overflows iff the operand is `MIN`; by D8: for "
          "`/` and `%` the only trap cases are `B = 0` and `MIN/-1` "
          "(exact truncating quotient unrepresentable/undefined), with "
          "a representable exact result on every other input.")
    else:
        w(f"**INCOMPLETE/FAIL** — {len(passed)}/{total} rows `unsat`; "
          f"{len(failed)} row(s) not proved (see *Results per row*). "
          "Headline claims citing those rows (see *Derivation*) must "
          "not be quoted as proved.")
    w("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true",
                        help="do not write; fail if Z3-NUMERIC.md is stale")
    parser.add_argument("--output", type=Path,
                        default=PROOFS_DIR / "Z3-NUMERIC.md",
                        help="document path (default: proofs/Z3-NUMERIC.md)")
    parser.add_argument("--widths", type=str, default=",".join(
        str(x) for x in WIDTHS_DEFAULT),
        help="comma-separated signed widths (default: 8,16,32,64,128)")
    parser.add_argument("--timeout-ms", type=int, default=15_000,
                        help="per-query Z3 timeout in ms (default: 15000); "
                             "every row here is observed to finish in <5s, "
                             "a timeout is reported as UNKNOWN, never a proof")
    args = parser.parse_args(argv)

    try:
        widths = [int(x) for x in args.widths.split(",") if x.strip()]
    except ValueError:
        print(f"ERROR: --widths must be comma-separated integers, got "
              f"{args.widths!r}", file=sys.stderr)
        return 2
    if not widths or any(w < 2 for w in widths):
        print("ERROR: widths must be >= 2", file=sys.stderr)
        return 2

    backend = discover_backend(args.timeout_ms)
    if backend is None:
        return 2
    if not backend_sanity(backend):
        return 2
    print(f"backend: {backend.detail}")

    theorems: list[Theorem] = []
    for w in widths:
        theorems.extend(width_theorems(w))

    for t in theorems:
        t.status, t.elapsed_s = backend.run(t.smt)
        mark = "OK " if t.status == t.expected else "FAIL"
        print(f"[{mark}] i{t.width:<3} {t.tid:<28} -> {t.status} "
              f"({t.elapsed_s:.2f}s)", flush=True)

    document = render_markdown(theorems, backend, widths)
    passed = sum(1 for t in theorems if t.status == t.expected)
    total = len(theorems)
    ok = passed == total

    if args.check:
        existing = (args.output.read_text(encoding="utf-8")
                    if args.output.exists() else None)
        if existing != document:
            print(f"STALE: {args.output} does not match regenerated "
                  "document; run: python3 proofs/z3_numeric.py",
                  file=sys.stderr)
            ok = False
        else:
            print(f"check: {args.output} is up to date")
    else:
        args.output.write_text(document, encoding="utf-8")
        print(f"wrote {args.output}")

    print(f"total: {passed}/{total} unsat "
          f"({(100.0 * passed / total) if total else 0:.1f}%)")
    if ok:
        print("RESULT: PASS (modulo Z3 soundness; see Z3-NUMERIC.md)")
    else:
        print(f"RESULT: FAIL/INCOMPLETE ({total - passed} row(s) not "
              "proved; see Z3-NUMERIC.md)", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
