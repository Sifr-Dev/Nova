# mir — Nova MIR (SSA IR, lowering, verifier)

Subset implementation of `spec/optimizer.md` §1 (`OP-M*`):

- `ir.py` — closed instruction set (`const`/`copy`/`phi`/`binop` with
  `checked` flag/`unary`/`call`/effect ops + `is_err`/`unwrap_ok`/
  `unwrap_err` probes; terminators `br`/`condbr`/`return`/`fail`/`trap`),
  blocks/functions/modules, predecessor edges, deterministic text
  rendering (`format_module`).
- `lower.py` — checker AST (`src/checker/ast_nodes.py`) → SSA MIR, the
  faithful `-O0` shape: `let` is a binding, `let mut` versions, joins
  and loop headers/exits materialise `phi`s, `?` lowers to
  `is_err`/`unwrap_*` + a `fail` edge, integer `+ - * / %` are
  `checked`, block ids are BFS-renumbered (`_renumber`, OP-M2). Tuples,
  borrows/deref, field/method calls and `spawn` raise `LowerError`.
- `verify.py` — OP-M3/M5 verifier: single definition, domination of
  uses (phi inputs at predecessor-edge ends), phi arity/order vs
  predecessor edges, effect atoms ⊆ declared set, callee existence/
  arity. Violations raise `MirError` (`NOVA-O006`) naming fn/block.
- `optimizer.py` — analysis-only cost/escape/SRA/vector predicates
  (OP-I/OP-E/OP-S/OP-V); rewrites no MIR.

```python
from mir import lower_source, verify_module
mod = lower_source('fn main() !{IoWrite} { print("hi"); }')
verify_module(mod)
```

Tests (lowering + hand-corrupted verifier cases, T8):

```
python3 -m unittest discover -s src/mir/tests -v
python3 -m unittest tests.test_mir tests.test_mir_optimizer -v
```
