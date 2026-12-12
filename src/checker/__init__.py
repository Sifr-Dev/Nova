"""Nova checker skeleton: minimal type/effect/borrow checking (Python).

Subset: ints, Bool/str/Unit/tuples, Result<T,E> with Ok/Err/`?`/`fail`,
trailing `!{...}` effects incl. Suspend, `let`/`let mut`, `&T`/`&mut T`
with a simple lexical borrow model, structs/enums with `.Ctor`
construction and field access, `match` with exhaustiveness witnesses,
and basic trait/impl coherence (associated types, orphan rule).
Missing `;` is a parse error
(SV201/SV203), never a checker diagnostic -- see README.md.
Parse with `parse()`, then `check_program()`; or one-shot `check_source()`.
Alternatively `check_source_json()` checks Rust CST JSON
(`nova-parser --json`) via `cst_json.py`; the direct parser above is kept.
"""
from .checker import Checker, Diagnostic, check_program
from .cst_json import UnsupportedCstNodeError, check_source_json, cst_json_to_ast
from .lexer import ParseError
from .parser import parse


def check_source(source: str) -> list[Diagnostic]:
    """Parse + check `source`. Returns [] iff valid.

    Raises ParseError for lexical/parse failures (including SV201 missing
    ';' and SV203 forbidden ';') before any checking happens.
    """
    return check_program(parse(source))


__all__ = [
    "Checker",
    "Diagnostic",
    "ParseError",
    "UnsupportedCstNodeError",
    "check_program",
    "check_source",
    "check_source_json",
    "cst_json_to_ast",
    "parse",
]
