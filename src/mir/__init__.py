"""Nova MIR: SSA intermediate representation, lowering, and verifier.

    from mir import lower_source, verify_module
    mod = lower_source('fn main() !{IoWrite} { print("hi"); }')
    verify_module(mod)  # raises MirError (NOVA-O006) on violation

Lowering is the faithful -O0 shape (spec/optimizer.md OP-M1/M2).
Actual rewriting passes (constant folding with checked semantics,
copy propagation, dominator-scoped CSE/GVN, pure-only DCE, LICM for
pure non-trapping ops, and bounded inlining at the 25/75 thresholds)
live in ``mir.transforms`` and are opt-in: ``optimize_module``
mutates in place, ``optimize_copy`` keeps the -O0 module, and
``optimize_o1`` / ``optimize_module(..., pipeline=True)`` is the
-O1 pipeline entry wiring them together. ``mir.interp`` is a
small interpreter used to differential-test O0 vs optimized
semantics. See README.md for the subset.
"""
from .ir import (  # noqa: F401
    BinOp, Block, Br, Call, CondBr, Const, Copy, Effect, Fail, Function,
    IsErr, Phi, Return, Terminator, Trap, Unary, UnwrapErr, UnwrapOk,
    format_function, format_module, instr_uses, predecessor_edges,
    terminator_successors, terminator_uses,
)
from .lower import LowerError, lower_function, lower_program, lower_source  # noqa: F401
from .verify import MirError, VerificationError, verify_function, verify_module  # noqa: F401
from .transforms import (  # noqa: F401
    INT64_MAX, INT64_MIN, EvalTrap, OptimizeStats, constant_fold, copy_propagate,
    cse, dead_code_eliminate, eval_binop, eval_unary, inline_functions,
    inline_module, is_dce_removable, is_licm_hoistable, licm,
    optimize_copy, optimize_function, optimize_module, optimize_o1,
    optimize_pipeline, run_o1_pipeline, simplify_phis,
    ssa_cleanup, values_equal, wrap_i64,
)
from .interp import ExecResult, MirResult, display_value, run_function, run_module  # noqa: F401

# The ir module itself is the data model; `Module` is exported under its
# own name from .ir without clashing with the package attribute.
from .ir import Module  # noqa: F401,E402

__version__ = "0.1.0"

__all__ = [
    "BinOp", "Block", "Br", "Call", "CondBr", "Const", "Copy", "Effect",
    "ExecResult", "EvalTrap", "Fail", "Function", "INT64_MAX", "INT64_MIN",
    "IsErr", "LowerError", "MirError", "MirResult", "Module",
    "OptimizeStats", "Phi", "Return", "Terminator", "Trap", "Unary",
    "UnwrapErr", "UnwrapOk", "VerificationError", "constant_fold",
    "copy_propagate", "cse", "dead_code_eliminate", "display_value",
    "eval_binop", "eval_unary", "format_function", "format_module",
    "inline_functions", "inline_module", "instr_uses",
    "is_dce_removable", "is_licm_hoistable", "licm", "lower_function",
    "lower_program", "lower_source", "optimize_copy", "optimize_function",
    "optimize_module", "optimize_o1", "optimize_pipeline",
    "predecessor_edges", "run_function", "run_module",
    "run_o1_pipeline",
    "simplify_phis", "ssa_cleanup", "terminator_successors",
    "terminator_uses", "values_equal", "verify_function",
    "verify_module", "wrap_i64",
]
