"""Nova checker skeleton: minimal type/effect/borrow checking (Python).

Subset: ints, Bool/str/Unit/tuples, Result<T,E> with Ok/Err/`?`/`fail`,
trailing `!{...}` effects incl. Suspend, `let`/`let mut`, `&T`/`&mut T`
with a simple lexical borrow model, structs/enums with `.Ctor`
construction and field access, `match` with exhaustiveness witnesses,
and basic trait/impl coherence (associated types, orphan rule).
Missing `;` is a parse error
(SV201/SV203), never a checker diagnostic -- see README.md.
Parse with `parse()`, then `check_program()`; or one-shot `check_source()`.
"""
from .checker import Checker, Diagnostic, check_program
from .lexer import ParseError
from .parser import parse


def check_source(source: str) -> list[Diagnostic]:
    """Parse + check `source`. Returns [] iff valid.

    Raises ParseError for lexical/parse failures (including SV201 missing
    ';' and SV203 forbidden ';') before any checking happens.
    """
    return check_program(parse(source))


__all__ = ["Checker", "Diagnostic", "ParseError", "parse",
           "check_program", "check_source"]
