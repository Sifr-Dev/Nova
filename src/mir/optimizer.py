"""Optimizer analysis model over MIR (spec/optimizer.md OP-I/OP-E/OP-S/OP-V).

Pure analysis/checkers only -- this module rewrites no MIR (no pass is
applied by importing it; cf. ``mir/__init__``: lowering is the faithful
-O0 shape).  The actual rewriting passes (constant folding, copy
propagation, CSE/GVN, pure DCE) live in ``mir/transforms.py``.  It
provides:

* the inline cost model (OP-I2 weights, §3.2) with the per-callsite
  thresholds pinned for this module at **25 (-O1) / 75 (-O2)**
  (boundary inclusive: ``cost == threshold`` inlines, spec §3.3 rule 2);
* escape classes ``Local``/``Returned``/``Global``/``Unknown`` (OP-E1
  lattice, renamed here: Local ~= non-escaping/borrowed-proven-local,
  Returned/Global are the two ways of escaping, Unknown is the
  unproven/pessimistic case -- anything a pass cannot prove shows up
  as Unknown and is refused downstream);
* SRA eligibility (OP-S1, all-or-nothing, first-failed reason per OP-S3);
* vectorization legality predicates ``V1``..``V9`` and profitability
  predicates ``S1``..``S5`` (spec §6.2/§6.3) as checker functions over
  a candidate descriptor.

Two honest scope notes.  (1) The implemented MIR subset in ``ir.py``
has no ``load``/``store``/``alloc``/aggregate instructions yet (OP-M1
lists them schematically), so escape analysis runs on the instructions
that exist, and SRA/vector predicates operate on explicit candidate
descriptors that a future loop/SLP extractor will fill in.  (2) The
per-callsite thresholds here (25/75) are the values mandated for this
module and differ from the §2.5 table in spec/optimizer.md (40/120);
caller/unit budgets and depth caps below follow §2.5.  If the spec
values win, change ``INLINE_THRESHOLDS`` only -- the boundary rule
(``<=``) is normative either way.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from . import ir as M

__all__ = [
    "BACKEDGE_COST", "COST_WEIGHTS", "INLINE_THRESHOLDS",
    "INLINE_THRESHOLD_O0", "INLINE_THRESHOLD_O1", "INLINE_THRESHOLD_O2",
    "LEVEL_BUDGETS", "VF_TABLE",
    "EscapeClass", "InlineDecision", "LevelBudget", "SraCandidate",
    "SraVerdict", "VectorCandidate", "VectorVerdict",
    "instruction_cost", "terminator_cost", "function_cost", "callee_cost",
    "cost_breakdown", "effective_threshold", "should_inline",
    "inline_decision", "inline_decisions_for_module",
    "escape_analysis", "analyze_escape", "escape_class", "classify_escape",
    "sra_eligible", "is_sra_eligible", "sra_rejection_reason", "check_sra",
    "sra_eligible_for_value",
    "vector_factor", "vf_for_element_type",
    "check_v1", "check_v2", "check_v3", "check_v4", "check_v5",
    "check_v6", "check_v7", "check_v8", "check_v9",
    "check_s1", "check_s2", "check_s3", "check_s4", "check_s5",
    "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9",
    "VECTOR_PREDICATES", "PROFITABILITY_PREDICATES",
    "vector_predicate_results", "first_failed_vector_predicate",
    "is_vector_legal", "is_vectorizable", "vectorization_verdict",
    "summarize_module",
]


# ---------------------------------------------------------------------------
# Inline cost model (OP-I2)
# ---------------------------------------------------------------------------

#: Per-instruction-class weights (spec §3.2), keyed by instruction name.
#: The implemented IR subset covers const/copy/phi/binop/unary/call/
#: effect; the remaining names are the schematic OP-M1 ops so future
#: instructions price correctly without touching this table.
COST_WEIGHTS = {
    "const": 0, "copy": 0, "phi": 0,
    "binop": 1, "fbinop": 1, "unary": 1, "cast": 1,
    "load": 1, "store": 1, "check": 1,
    "call": 10,
    "alloc": 8, "free": 8, "grow": 8, "promote": 8,
    "effect": 15,
    "br": 1, "condbr": 1, "branch": 1, "return": 1, "fail": 1, "trap": 1,
    "spawn": 40, "scope_enter": 40, "scope_exit": 40, "join": 40,
    "select": 40, "chan": 40,
    "drop": 2, "defer": 2,
}

#: Extra cost per loop backedge header (spec §3.2, last row).
BACKEDGE_COST = 2

#: Per-callsite inline thresholds by level (boundary inclusive, §3.3).
INLINE_THRESHOLD_O0 = 0
INLINE_THRESHOLD_O1 = 25
INLINE_THRESHOLD_O2 = 75
INLINE_THRESHOLDS = {0: INLINE_THRESHOLD_O0, 1: INLINE_THRESHOLD_O1,
                     2: INLINE_THRESHOLD_O2}


@dataclass(frozen=True)
class LevelBudget:
    per_callsite_max: int
    per_caller_budget: int
    per_unit_budget: int
    depth_cap: int


#: Caller/unit budgets and depth caps from spec §2.5; per-callsite from
#: INLINE_THRESHOLDS above.
LEVEL_BUDGETS = {
    0: LevelBudget(0, 0, 0, 0),
    1: LevelBudget(INLINE_THRESHOLD_O1, 400, 4_000, 3),
    2: LevelBudget(INLINE_THRESHOLD_O2, 2_000, 20_000, 6),
}


def _level_budget(level: int) -> LevelBudget:
    if level not in LEVEL_BUDGETS:
        raise ValueError(f"unknown opt level {level!r} (want 0, 1 or 2)")
    return LEVEL_BUDGETS[level]


def instruction_cost(instr) -> int:
    """Cost of one non-terminator instruction (spec §3.2 weights)."""
    if isinstance(instr, (M.Const, M.Copy, M.Phi)):
        return 0
    if isinstance(instr, (M.BinOp, M.Unary)):
        return 1
    if isinstance(instr, M.Call):
        return COST_WEIGHTS["call"]
    if isinstance(instr, M.Effect):
        return COST_WEIGHTS["effect"]
    # Schematic/future ops (Load, Store, Alloc, ...) absent from ir.py.
    return COST_WEIGHTS.get(type(instr).__name__.lower(), 1)


def terminator_cost(term) -> int:
    """Cost of one terminator: branch/condbr/return/fail/trap = 1."""
    if term is None:
        return 0
    if isinstance(term, (M.Br, M.CondBr, M.Return, M.Fail, M.Trap)):
        return 1
    return COST_WEIGHTS.get(type(term).__name__.lower(), 1)


def _reachable(fn) -> set:
    by_id = {b.id: b for b in fn.blocks}
    seen: set[int] = set()
    stack = [fn.entry]
    while stack:
        bid = stack.pop()
        if bid in seen or bid not in by_id:
            continue
        seen.add(bid)
        stack.extend(M.terminator_successors(by_id[bid].terminator))
    return seen


def _dominators(fn, reachable: set) -> dict:
    preds = M.predecessor_edges(fn)
    dom = {bid: set(reachable) for bid in reachable}
    if fn.entry in dom:
        dom[fn.entry] = {fn.entry}
    changed = True
    while changed:
        changed = False
        for bid in sorted(reachable):
            if bid == fn.entry:
                continue
            rp = [p for p in set(preds.get(bid, [])) if p in reachable]
            new = (set.intersection(*(dom[p] for p in rp)) | {bid}) if rp else {bid}
            if new != dom[bid]:
                dom[bid] = new
                changed = True
    return dom


def _backedges(fn) -> list:
    """(src, dst) edges whose dst dominates src (dst is a loop header)."""
    reachable = _reachable(fn)
    dom = _dominators(fn, reachable)
    by_id = {b.id: b for b in fn.blocks}
    edges = []
    for bid in sorted(reachable):
        for succ in M.terminator_successors(by_id[bid].terminator):
            if succ in dom.get(bid, set()):
                edges.append((bid, succ))
    return edges


def cost_breakdown(fn) -> dict:
    """Deterministic {class-name: cost, ..., 'backedge': n, 'total': n}."""
    out: dict[str, int] = {}
    for b in sorted(fn.blocks, key=lambda b: b.id):
        for instr in b.instrs:
            name = type(instr).__name__.lower()
            out[name] = out.get(name, 0) + instruction_cost(instr)
        name = type(b.terminator).__name__.lower() if b.terminator else "none"
        out[name] = out.get(name, 0) + terminator_cost(b.terminator)
    headers = {dst for _, dst in _backedges(fn)}
    if headers:
        out["backedge"] = BACKEDGE_COST * len(headers)
    out["total"] = sum(out.values())
    return {k: out[k] for k in sorted(out) if k != "total"} | {"total": out["total"]}


def function_cost(fn) -> int:
    """Total inline cost of a callee body (spec §3.2)."""
    return cost_breakdown(fn)["total"]


#: Alias matching the spec's "callee cost" wording.
callee_cost = function_cost


def effective_threshold(level: int, loop_depth: int = 0) -> int:
    """Per-callsite max scaled by the loop factor (§3.2: x2 in a loop)."""
    budget = _level_budget(level)
    return budget.per_callsite_max * (2 if loop_depth >= 1 else 1)


@dataclass(frozen=True)
class InlineDecision:
    callee: str = ""
    cost: int = 0
    level: int = 1
    threshold: int = 0
    loop_factor: int = 1
    effective_threshold: int = 0
    should_inline: bool = False
    reason: str = "cost"  # within-threshold|always|cost|never|barrier|budget-caller|budget-unit
    caller: str = ""
    site: str = ""

    @property
    def inlined(self) -> bool:
        return self.should_inline

    def to_dict(self) -> dict:
        return {"callee": self.callee, "caller": self.caller,
                "cost": self.cost, "effective_threshold": self.effective_threshold,
                "level": self.level, "loop_factor": self.loop_factor,
                "reason": self.reason, "should_inline": self.should_inline,
                "site": self.site, "threshold": self.threshold}


def should_inline(cost: int, level: int = 1, *, callee: str = "",
                  loop_depth: int = 0, hint: str | None = None,
                  hard_barrier: bool = False, caller_growth: int = 0,
                  unit_growth: int = 0, depth: int = 0,
                  per_caller_budget: int | None = None,
                  per_unit_budget: int | None = None,
                  caller: str = "", site: str = "") -> InlineDecision:
    """The §3.3 decision rule for one callsite price.

    Boundary: ``cost == effective_threshold`` inlines (rule 2 is
    ``<=``).  ``hint="never"`` (B3) and ``hard_barrier`` (B1/B2/B4/B5)
    refuse unconditionally; ``hint="always"`` waives the soft budgets
    (rules 2-5) but never a hard barrier.
    """
    budget = _level_budget(level)
    loop_factor = 2 if loop_depth >= 1 else 1
    eff = budget.per_callsite_max * loop_factor
    base = dict(callee=callee, cost=cost, level=level,
                threshold=budget.per_callsite_max, loop_factor=loop_factor,
                effective_threshold=eff, caller=caller, site=site)
    if hard_barrier:
        return InlineDecision(should_inline=False, reason="barrier", **base)
    if hint == "never":
        return InlineDecision(should_inline=False, reason="never", **base)
    if hint == "always":
        return InlineDecision(should_inline=True, reason="always", **base)
    if cost > eff:
        return InlineDecision(should_inline=False, reason="cost", **base)
    caller_cap = budget.per_caller_budget if per_caller_budget is None else per_caller_budget
    if caller_growth + cost > caller_cap:
        return InlineDecision(should_inline=False, reason="budget-caller", **base)
    unit_cap = budget.per_unit_budget if per_unit_budget is None else per_unit_budget
    if unit_growth + cost > unit_cap:
        return InlineDecision(should_inline=False, reason="budget-unit", **base)
    if depth + 1 > budget.depth_cap:
        return InlineDecision(should_inline=False, reason="barrier", **base)
    return InlineDecision(should_inline=True, reason="within-threshold", **base)


def inline_decision(callee_fn_or_cost, level: int = 1, **kw) -> InlineDecision:
    """``should_inline`` over a MIR function (its cost) or a raw cost."""
    if isinstance(callee_fn_or_cost, int):
        cost, name = callee_fn_or_cost, kw.pop("callee", "")
    else:
        cost = function_cost(callee_fn_or_cost)
        name = kw.pop("callee", callee_fn_or_cost.name)
    return should_inline(cost, level, callee=name, **kw)


def _natural_loops(fn) -> list:
    """One natural-loop block set per backedge (header in every set)."""
    by_id = {b.id: b for b in fn.blocks}
    preds = M.predecessor_edges(fn)
    loops = []
    for src, dst in _backedges(fn):
        blocks = {dst}
        stack = [src]
        while stack:
            cur = stack.pop()
            if cur in blocks or cur not in by_id:
                continue
            blocks.add(cur)
            stack.extend(preds.get(cur, []))
        loops.append(blocks)
    return loops


def inline_decisions_for_module(mod, level: int = 1) -> list:
    """One decision per direct callsite, in OP-M2 order (caller, block, idx).

    Cumulative caller/unit growth is charged in that order; logical
    depth is 1 for every direct callsite (no nested expansion here).
    """
    _level_budget(level)  # validate early
    fns = mod.function_map()
    decisions: list[InlineDecision] = []
    caller_growth: dict[str, int] = {}
    unit_growth = 0
    for fn in sorted(mod.functions, key=lambda f: f.name):
        loops = _natural_loops(fn)
        for b in sorted(fn.blocks, key=lambda b: b.id):
            depth = sum(1 for lp in loops if b.id in lp)
            for idx, instr in enumerate(b.instrs):
                if not isinstance(instr, M.Call):
                    continue
                callee = fns.get(instr.callee)
                if callee is None:
                    continue  # Ok/Err/unknown: no body to price
                d = should_inline(
                    function_cost(callee), level, callee=callee.name,
                    loop_depth=depth, caller=fn.name,
                    site=f"{fn.name}#bb{b.id}.i{idx}",
                    caller_growth=caller_growth.get(fn.name, 0),
                    unit_growth=unit_growth)
                decisions.append(d)
                if d.should_inline:
                    caller_growth[fn.name] = caller_growth.get(fn.name, 0) + d.cost
                    unit_growth += d.cost
    return decisions


# ---------------------------------------------------------------------------
# Escape analysis (OP-E)
# ---------------------------------------------------------------------------

class EscapeClass(str, Enum):
    """Where an SSA value can end up (OP-E1 lattice, task naming)."""

    LOCAL = "local"        # never leaves the activation (incl. borrowed)
    RETURNED = "returned"  # leaves via return/fail (or a returned alias)
    GLOBAL = "global"      # retained/written by a callee or effect op
    UNKNOWN = "unknown"    # unproven: undefined value or opaque use

    def __str__(self) -> str:  # stable in reports on every Python
        return self.value


_RANK = {EscapeClass.LOCAL: 0, EscapeClass.UNKNOWN: 1,
         EscapeClass.RETURNED: 2, EscapeClass.GLOBAL: 3}


def _join(a: EscapeClass, b: EscapeClass) -> EscapeClass:
    return a if _RANK[a] >= _RANK[b] else b


def _defined_values(fn) -> list:
    """Params then instruction results, in OP-M2 (block, instr) order."""
    out = list(fn.params)
    for b in sorted(fn.blocks, key=lambda b: b.id):
        for instr in b.instrs:
            if instr.result is not None and instr.result not in out:
                out.append(instr.result)
    return out


def _escape_analysis(fn, module=None, seen: frozenset = frozenset()) -> dict:
    defs = _defined_values(fn)
    classes = {v: EscapeClass.LOCAL for v in defs}

    def add(value, cand: EscapeClass) -> bool:
        if value is None or cand is None or value not in classes:
            return False
        new = _join(classes[value], cand)
        if new is classes[value]:
            return False
        classes[value] = new
        return True

    # Monotone fixpoint: ranks only rise, <=3 rises per value.
    for _ in range(3 * len(defs) + 5):
        changed = False
        for b in sorted(fn.blocks, key=lambda b: b.id):
            for instr in b.instrs:
                result_cls = (classes.get(instr.result, EscapeClass.LOCAL)
                              if instr.result is not None else None)
                if isinstance(instr, M.Copy):
                    changed |= add(instr.src, result_cls)
                elif isinstance(instr, M.Phi):
                    for _, val in instr.inputs:
                        changed |= add(val, result_cls)
                elif isinstance(instr, M.Call):
                    if instr.callee in ("Ok", "Err"):
                        for arg in instr.args:  # transparent constructor
                            changed |= add(arg, result_cls)
                    else:
                        for i, arg in enumerate(instr.args):
                            changed |= add(arg, _arg_escape(
                                module, instr, i, result_cls, classes, seen))
                elif isinstance(instr, M.Effect):
                    for arg in instr.args:
                        changed |= add(arg, EscapeClass.GLOBAL)
                elif isinstance(instr, (M.BinOp, M.Unary, M.IsErr,
                                        M.UnwrapOk, M.UnwrapErr)):
                    for u in M.instr_uses(instr):  # local consumption
                        changed |= add(u, EscapeClass.LOCAL)
                elif isinstance(instr, M.Const):
                    pass
                else:  # unknown instruction kind: opaque use
                    for u in M.instr_uses(instr):
                        changed |= add(u, EscapeClass.UNKNOWN)
            term = b.terminator
            if isinstance(term, (M.Return, M.Fail)):
                if term.value is not None:
                    changed |= add(term.value, EscapeClass.RETURNED)
            elif isinstance(term, M.CondBr):
                changed |= add(term.cond, EscapeClass.LOCAL)
        if not changed:
            break
    return classes


def _arg_escape(module, call: M.Call, index: int, result_cls,
                classes: dict, seen: frozenset) -> EscapeClass:
    """Escape seen by one argument of a non-constructor call."""
    if module is None:
        return EscapeClass.GLOBAL
    callee = module.function_map().get(call.callee)
    if callee is None or index >= len(callee.params):
        return EscapeClass.GLOBAL
    if callee.name in seen:
        return EscapeClass.GLOBAL  # recursive SCC: pessimistic (OP-E2)
    sub = _escape_analysis(callee, module, seen | {callee.name})
    pc = sub.get(callee.params[index], EscapeClass.UNKNOWN)
    if pc is EscapeClass.LOCAL:
        return EscapeClass.LOCAL       # borrowed, not retained
    if pc is EscapeClass.RETURNED:
        return result_cls or EscapeClass.RETURNED  # aliases the result
    return pc  # GLOBAL or UNKNOWN, as proven


def escape_analysis(fn, module=None) -> dict:
    """{SSA value: EscapeClass} for every param/result of ``fn``.

    Intraprocedural fixpoint; with ``module``, call arguments are
    judged by the callee summary (its parameter's class), recursively
    and pessimistically (GLOBAL) on recursive edges.  Dead values are
    LOCAL.  Order is definition order (params, then blocks/instrs).
    """
    return _escape_analysis(fn, module, frozenset({fn.name}))


#: Aliases.
analyze_escape = escape_analysis


def escape_class(fn, value: str, module=None) -> EscapeClass:
    """Class of one SSA value; UNKNOWN if it is not defined in ``fn``."""
    if value not in _defined_values(fn):
        return EscapeClass.UNKNOWN
    return escape_analysis(fn, module).get(value, EscapeClass.UNKNOWN)


classify_escape = escape_class


# ---------------------------------------------------------------------------
# SRA eligibility (OP-S1/S3)
# ---------------------------------------------------------------------------

SRA_MAX_SLOTS = 16
SRA_MAX_SLOT_BYTES = 16
SRA_MAX_BYTES = 64


@dataclass(kw_only=True)
class SraCandidate:
    """Descriptor for one aggregate an SRA pass would scalarize.

    Defaults describe a minimal eligible aggregate; flip one field to
    exercise exactly one OP-S1 predicate.  ``slot_sizes`` empty means
    "sizes not modelled" (only the slot count is then checked).
    """

    name: str = ""
    escape: EscapeClass = EscapeClass.LOCAL
    slot_sizes: tuple = ()
    slot_count: int | None = None
    fields_non_escaping: bool = True
    has_runtime_index: bool = False
    address_taken: bool = False
    passed_to_callee: bool = False
    identity_compared: bool = False
    definite_assignment: bool = True  # every slot written before read


@dataclass(frozen=True)
class SraVerdict:
    eligible: bool
    reason: str | None = None  # first OP-S3 reason when rejected
    escape: EscapeClass | None = None


def _sra_slot_count(c: SraCandidate) -> int:
    if c.slot_sizes:
        return len(c.slot_sizes)
    return c.slot_count or 0


def _sra_total_bytes(c: SraCandidate) -> int:
    return sum(c.slot_sizes) if c.slot_sizes else 0


def sra_rejection_reason(candidate) -> str | None:
    """First failed OP-S1 predicate, named per OP-S3; None if eligible."""
    if isinstance(candidate, EscapeClass):
        return None if candidate is EscapeClass.LOCAL else "escaping"
    c = candidate
    if c.escape is not EscapeClass.LOCAL or not c.fields_non_escaping:
        return "escaping"  # OP-S1a (Unknown is not proven: refused)
    if c.has_runtime_index:
        return "runtime-index"  # OP-S1b (all-or-nothing in v1)
    if c.address_taken or c.passed_to_callee or c.identity_compared:
        return "address-taken"  # OP-S1c
    if (_sra_slot_count(c) > SRA_MAX_SLOTS
            or any(s > SRA_MAX_SLOT_BYTES for s in c.slot_sizes)
            or _sra_total_bytes(c) > SRA_MAX_BYTES):
        return "slot-budget"  # OP-S1e
    if not c.definite_assignment:
        return "uninitialised-field"  # OP-S1d
    return None


def sra_eligible(candidate) -> bool:
    """True iff every OP-S1 predicate holds for ``candidate``."""
    return sra_rejection_reason(candidate) is None


is_sra_eligible = sra_eligible


def check_sra(candidate) -> SraVerdict:
    reason = sra_rejection_reason(candidate)
    esc = candidate if isinstance(candidate, EscapeClass) else candidate.escape
    return SraVerdict(eligible=reason is None, reason=reason, escape=esc)


def sra_eligible_for_value(fn, value: str, module=None, **kw) -> bool:
    """SRA check for one MIR SSA value, driven by escape analysis."""
    cand = SraCandidate(escape=escape_class(fn, value, module), **kw)
    return sra_eligible(cand)


# ---------------------------------------------------------------------------
# Vectorization predicates (OP-V / OP-R / §6.3)
# ---------------------------------------------------------------------------

#: Vector factor by element type on REF-1 (128-bit baseline, spec §6).
VF_TABLE = {"u8": 16, "i8": 16, "bool": 16,
            "u16": 8, "i16": 8,
            "u32": 4, "i32": 4, "f32": 4,
            "u64": 2, "i64": 2, "f64": 2}


def vector_factor(element_type) -> int | None:
    """VF for an element type spelling, or None if scalar-only (V1)."""
    if not isinstance(element_type, str):
        return None
    return VF_TABLE.get(element_type.strip().lower())


vf_for_element_type = vector_factor


@dataclass(kw_only=True)
class VectorCandidate:
    """Descriptor for one loop/SLP candidate (see module docstring).

    Defaults describe a canonical eligible counted ``i32`` loop; flip
    one field to fail exactly one predicate.  ``None`` costs/trip
    counts mean "not modelled here" and pass their predicate.
    """

    element_type: str = "i32"
    kind: str = "loop"  # "loop" | "slp"
    # V1
    packed_semantics_identical: bool = True
    has_i128_or_f16_arith: bool = False
    # V2
    alias_proven_disjoint: bool = True
    alias_runtime_checkable: bool = False
    # V3
    has_trapping_ops: bool = False
    checks_before_stores: bool = True
    bounds_proven: bool = True
    bounds_versionable: bool = False
    # V4
    has_call: bool = False
    has_effect: bool = False
    has_alloc: bool = False
    has_checkpoint: bool = False
    has_spawn_select_scope: bool = False
    has_result_edge: bool = False
    # V5
    canonical_counted_loop: bool = True
    const_stride: bool = True
    isomorphic: bool = True
    identical_operand_order: bool = True
    # V6
    has_loop_carried_reduction: bool = False
    elementwise_only: bool = True
    # V7
    index_overflow_proven: bool = True
    index_overflow_versionable: bool = False
    # V8
    unit_stride: bool = True
    has_gather_scatter: bool = False
    # V9
    store_load_alias_same_chunk: bool = False
    dependence_distance: int | None = None  # None: no loop-carried dep
    # S1-S5
    trip_count: int | None = None
    slp_lanes: int | None = None
    packed_cost: int | None = None
    scalar_cost: int | None = None
    versioning_required: bool = False
    guard_comparisons: int = 0
    guard_cost: int = 0
    body_scalar_ops: int | None = None
    fits_unit_budget: bool = True
    wcet_verified: bool = False


def _get(candidate, name: str, default=None):
    """Attribute/key lookup accepting a few spec-synonym spellings."""
    if isinstance(candidate, dict):
        if name in candidate:
            return candidate[name]
    else:
        v = getattr(candidate, name, default)
        if v is not default or hasattr(candidate, name):
            return v
    for alias in _ALIASES.get(name, ()):  # dict descriptors may synonymize
        if isinstance(candidate, dict) and alias in candidate:
            return candidate[alias]
        if not isinstance(candidate, dict) and hasattr(candidate, alias):
            return getattr(candidate, alias)
    return default


_ALIASES = {
    "element_type": ("elem_type", "element_kind"),
    "alias_proven_disjoint": ("proven_disjoint", "alias_proven"),
    "canonical_counted_loop": ("canonical_loop",),
}


def _is_slp(c) -> bool:
    return str(_get(c, "kind", "loop")).lower() == "slp"


def check_v1(c) -> bool:
    """V1: element type in the VF table; packed forms bit-identical."""
    return (vector_factor(_get(c, "element_type", "")) is not None
            and bool(_get(c, "packed_semantics_identical", True))
            and not _get(c, "has_i128_or_f16_arith", False))


def check_v2(c) -> bool:
    """V2: loads/stores proven disjoint, or versionable (loop only)."""
    if _get(c, "alias_proven_disjoint", True):
        return True
    return not _is_slp(c) and bool(_get(c, "alias_runtime_checkable", False))


def check_v3(c) -> bool:
    """V3: all chunk checks before any chunk store; bounds proven/guarded."""
    if not _get(c, "has_trapping_ops", False):
        return True
    return (bool(_get(c, "checks_before_stores", True))
            and bool(_get(c, "bounds_proven", True)
                     or _get(c, "bounds_versionable", False)))


def check_v4(c) -> bool:
    """V4: no call/effect/alloc/checkpoint/spawn/select/scope/Result edge."""
    return not any(_get(c, f, False) for f in (
        "has_call", "has_effect", "has_alloc", "has_checkpoint",
        "has_spawn_select_scope", "has_result_edge"))


def check_v5(c) -> bool:
    """V5: canonical counted const-stride loop, or isomorphic SLP tree."""
    if _is_slp(c):
        return (bool(_get(c, "isomorphic", True))
                and bool(_get(c, "identical_operand_order", True)))
    return (bool(_get(c, "canonical_counted_loop", True))
            and bool(_get(c, "const_stride", True)))


def check_v6(c) -> bool:
    """V6: strict FP -- elementwise only, never a loop-carried reduction."""
    return (not _get(c, "has_loop_carried_reduction", False)
            and bool(_get(c, "elementwise_only", True)))


def check_v7(c) -> bool:
    """V7: index arithmetic overflow-identical (proven or guarded)."""
    return bool(_get(c, "index_overflow_proven", True)
                or _get(c, "index_overflow_versionable", False))


def check_v8(c) -> bool:
    """V8: unit-stride memory ops only; no gathers/scatters in v1."""
    return (bool(_get(c, "unit_stride", True))
            and not _get(c, "has_gather_scatter", False))


def check_v9(c) -> bool:
    """V9: no same-chunk store/load alias; store dependence distance >= VF."""
    if _get(c, "store_load_alias_same_chunk", False):
        return False
    dist = _get(c, "dependence_distance", None)
    if dist is None:
        return True
    vf = vector_factor(_get(c, "element_type", ""))
    return vf is not None and dist >= vf


def check_s1(c) -> bool:
    """S1: trip >= VF (loop) or >= 2 lanes (SLP); None = not modelled."""
    vf = vector_factor(_get(c, "element_type", ""))
    if _is_slp(c):
        lanes = _get(c, "slp_lanes", None)
        return lanes is None or lanes >= 2
    trip = _get(c, "trip_count", None)
    return trip is None or (vf is not None and trip >= vf)


def check_s2(c) -> bool:
    """S2: packed cost < scalar cost (ties go scalar)."""
    packed, scalar = _get(c, "packed_cost"), _get(c, "scalar_cost")
    if packed is None or scalar is None:
        return True
    return packed < scalar


def check_s3(c) -> bool:
    """S3: versioning guard <= 8 comparisons and cheaper than savings."""
    if not _get(c, "versioning_required", False):
        return True
    if _get(c, "guard_comparisons", 0) > 8:
        return False
    body = _get(c, "body_scalar_ops", None)
    vf = vector_factor(_get(c, "element_type", ""))
    if body is None or vf is None:
        return True  # comparison-count half already checked
    return _get(c, "guard_cost", 0) < (vf - 1) * body


def check_s4(c) -> bool:
    """S4: vector body (+clone/remainder) fits the unit growth budget."""
    return bool(_get(c, "fits_unit_budget", True))


def check_s5(c) -> bool:
    """S5: no wcet[Verified] function contains the candidate."""
    return not _get(c, "wcet_verified", False)


#: Lowercase predicate-function aliases (v1..v9 == check_v1..check_v9).
v1, v2, v3, v4, v5, v6, v7, v8, v9 = (
    check_v1, check_v2, check_v3, check_v4, check_v5,
    check_v6, check_v7, check_v8, check_v9)

VECTOR_PREDICATES = {f"V{i}": f for i, f in enumerate(
    (check_v1, check_v2, check_v3, check_v4, check_v5,
     check_v6, check_v7, check_v8, check_v9), start=1)}
PROFITABILITY_PREDICATES = {f"S{i}": f for i, f in enumerate(
    (check_s1, check_s2, check_s3, check_s4, check_s5), start=1)}


def vector_predicate_results(c, include_profitability: bool = False) -> dict:
    """{'V1': bool, ..., 'V9': bool} (+ 'S1'..'S5' if asked), in order."""
    out = {name: pred(c) for name, pred in VECTOR_PREDICATES.items()}
    if include_profitability:
        out.update({n: p(c) for n, p in PROFITABILITY_PREDICATES.items()})
    return out


def first_failed_vector_predicate(c) -> str | None:
    """First failed V, else first failed S (spec §6.3 evaluation order)."""
    for name, pred in list(VECTOR_PREDICATES.items()) + \
            list(PROFITABILITY_PREDICATES.items()):
        if not pred(c):
            return name
    return None


def is_vector_legal(c) -> bool:
    """True iff all legality predicates V1..V9 hold."""
    return all(p(c) for p in VECTOR_PREDICATES.values())


def is_vectorizable(c) -> bool:
    """True iff legal (V1..V9) and profitable (S1..S5)."""
    return first_failed_vector_predicate(c) is None


@dataclass(frozen=True)
class VectorVerdict:
    vectorizable: bool
    legal: bool
    first_failed: str | None = None
    vf: int | None = None
    results: dict = None

    def to_dict(self) -> dict:
        return {"first_failed": self.first_failed, "legal": self.legal,
                "results": dict(self.results or {}),
                "vectorizable": self.vectorizable, "vf": self.vf}


def vectorization_verdict(c) -> VectorVerdict:
    failed = first_failed_vector_predicate(c)
    return VectorVerdict(
        vectorizable=failed is None,
        legal=all(p(c) for p in VECTOR_PREDICATES.values()),
        first_failed=failed,
        vf=vector_factor(_get(c, "element_type", "")),
        results=vector_predicate_results(c, include_profitability=True))


# ---------------------------------------------------------------------------
# Module summary (deterministic, JSON-serializable)
# ---------------------------------------------------------------------------

def summarize_module(mod, level: int = 1) -> dict:
    """Costs, inline decisions and escape classes for a whole module."""
    budget = _level_budget(level)
    functions = {}
    for fn in sorted(mod.functions, key=lambda f: f.name):
        functions[fn.name] = {"cost": function_cost(fn)}
    return {
        "level": level,
        "threshold": budget.per_callsite_max,
        "functions": functions,
        "decisions": [d.to_dict()
                      for d in inline_decisions_for_module(mod, level)],
        "escape": {fn.name: {v: c.value for v, c in
                             escape_analysis(fn, mod).items()}
                   for fn in sorted(mod.functions, key=lambda f: f.name)},
    }
