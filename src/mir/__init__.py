"""Nova MIR: SSA intermediate representation, lowering, and verifier.

    from mir import lower_source, verify_module
    mod = lower_source('fn main() !{IoWrite} { print("hi"); }')
    verify_module(mod)  # raises MirError (NOVA-O006) on violation

Lowering is the faithful -O0 shape (spec/optimizer.md OP-M1/M2): no
optimisation passes live here yet. See README.md for the subset.
"""
from .ir import (  # noqa: F401
    BinOp, Block, Br, Call, CondBr, Const, Copy, Effect, Fail, Function,
    IsErr, Phi, Return, Terminator, Trap, Unary, UnwrapErr, UnwrapOk,
    format_function, format_module, instr_uses, predecessor_edges,
    terminator_successors, terminator_uses,
)
from .lower import LowerError, lower_function, lower_program, lower_source  # noqa: F401
from .verify import MirError, VerificationError, verify_function, verify_module  # noqa: F401

# The ir module itself is the data model; `Module` is exported under its
# own name from .ir without clashing with the package attribute.
from .ir import Module  # noqa: F401,E402

__version__ = "0.1.0"

__all__ = [
    "BinOp", "Block", "Br", "Call", "CondBr", "Const", "Copy", "Effect",
    "Fail", "Function", "IsErr", "LowerError", "MirError", "Module",
    "Phi", "Return", "Terminator", "Trap", "Unary", "UnwrapErr",
    "UnwrapOk", "VerificationError", "format_function", "format_module",
    "instr_uses", "lower_function", "lower_program", "lower_source",
    "predecessor_edges", "terminator_successors", "terminator_uses",
    "verify_function", "verify_module",
]
