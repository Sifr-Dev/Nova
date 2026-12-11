"""Seeded differential test: oracle vs codegen+ELF stdout/exit codes.

For each seed, a random well-typed Nova program from the shared subset
below is run two ways and must agree exactly:

* via ``src/oracle`` -- the CLI (``python3 -m oracle``), whose exit
  codes are 0 (ok), 101 (trap) or 2 (parse error); and
* via ``src/codegen`` -- compiled to a direct ELF, made executable,
  and run as a subprocess.

Stdout (bytes) and the exit code must be identical. In particular a
trapping program (checked-i64 overflow, division/modulo by zero,
``INT64_MIN / -1``) must print the same prefix and exit 101 from
*both* sides -- never wrap, never die by signal.

Generated subset (the intersection both implementations document):

* ``i64`` helper functions (0-3 params, calls to earlier helpers only,
  each ending in ``return <expr>;``) plus an occasional bounded
  recursive helper (``countdown``/``sumdown``/``product`` shape,
  called from ``main`` only with a small literal argument);
* ``fn main()`` with no return type (falls off the end -> exit 0);
* statements: ``let``/``let mut`` (``i64`` and ``Bool``), assignment
  to ``let mut`` variables only (never to params or loop counters),
  ``print(...)`` of an ``i64``/``Bool``/string-literal expression,
  discarded helper-call statements, ``if``/``else if``/``else``, and
  counter ``while`` loops (``while i < B`` with a literal bound; the
  body never assigns the counter and never ``continue``\\ s, so every
  generated loop terminates);
* expressions: int/bool literals, variables, helper calls, ``+ - * /
  %``, comparisons, short-circuit ``&&``/``||``, unary ``-``/``!`` --
  fully parenthesised, strictly typed (bool only where bool fits).

Deliberately excluded (documented subset seams, not disagreements):
``main`` returning a value (oracle CLI exits 0; codegen uses it as the
exit status), ``if`` used as a value expression (oracle parses ``if``
as a statement only), string variables/concatenation, shifts, and
ill-typed programs (the oracle traps dynamically where the naive
codegen would happily compute with 0/1 payloads).

Run from <Nova>/:
    PYTHONPATH=src python3 -m unittest tests.test_differential_codegen -v
Binary-execution tests are skipped off Linux/x86-64.
"""
import os
import platform
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent            # tests/
ROOT = TESTS_DIR.parent                                # <Nova>/
SRC_DIR = ROOT / "src"                                 # src/
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from codegen import CodegenError, ParseError, compile_source  # noqa: E402

RUN_OK = sys.platform.startswith("linux") \
    and platform.machine() in ("x86_64", "AMD64")
SEEDS = range(120)
ORACLE_TIMEOUT = 10
ELF_TIMEOUT = 5
ENV = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
__all__ = ["TestDifferentialCodegen", "generate_program"]


# ---------------------------------------------------------------- generator
# A scope is a list of dicts {name: (kind, mutable)} with kind in
# {"int", "bool"}; the last dict is the innermost block.

_INT_EDGES = (9223372036854775807, -9223372036854775807)
_STRINGS = ("nova", "diff", "x", "seed", "ok", "")


class _Generator:
    def __init__(self, seed):
        self.rng = random.Random(seed)
        self._var_no = 0
        self.helpers = []      # [(name, arity)] generic, earlier-only calls
        self.recursive = []    # [name] bounded recursive helpers
        self.fn_texts = []

    # -- scope helpers --
    def _fresh(self, prefix="v"):
        name = f"{prefix}{self._var_no}"
        self._var_no += 1
        return name

    def _vars(self, scope, kind, mutable=None):
        out = []
        for frame in scope:
            for name, (k, m) in frame.items():
                if k == kind and (mutable is None or m == mutable):
                    out.append(name)
        return out

    # -- literals / leaves --
    def _literal(self):
        r = self.rng.random()
        if r < 0.78:
            return str(self.rng.randint(-9, 9))
        if r < 0.95:
            return str(self.rng.randint(-100, 100))
        if r < 0.99:
            return str(self.rng.choice(
                (1000000, -1000000, 123456789, -987654321, 65536)))
        return str(self.rng.choice(_INT_EDGES))

    def _int_leaf(self, scope):
        vars_ = self._vars(scope, "int")
        if vars_ and self.rng.random() < 0.6:
            return self.rng.choice(vars_)
        return self._literal()

    def _bool_leaf(self, scope):
        vars_ = self._vars(scope, "bool")
        if vars_ and self.rng.random() < 0.5:
            return self.rng.choice(vars_)
        return self.rng.choice(("true", "false"))

    # -- expressions --
    def int_expr(self, depth, scope):
        if depth <= 0:
            return self._int_leaf(scope)
        r = self.rng.random()
        if r < 0.30:
            return self._int_leaf(scope)
        if r < 0.38:
            return f"(-{self.int_expr(depth - 1, scope)})"
        if r < 0.52 and self.helpers:
            name, arity = self.rng.choice(self.helpers)
            args = ", ".join(self.int_expr(depth - 1, scope)
                             for _ in range(arity))
            return f"{name}({args})"
        op = self.rng.choices(("+", "-", "*", "/", "%"),
                              weights=(30, 30, 20, 10, 10))[0]
        left = self.int_expr(depth - 1, scope)
        right = self._divisor(depth - 1, scope) if op in ("/", "%") \
            else self.int_expr(depth - 1, scope)
        return f"({left} {op} {right})"

    def _divisor(self, depth, scope):
        r = self.rng.random()
        if r < 0.50:  # safely nonzero literal
            return str(self.rng.choice(
                (1, 2, 3, 4, 5, 7, 9, -1, -2, -3, -7)))
        if r < 0.55:  # deliberate trap (both sides must exit 101)
            return "0"
        # Nonzero by construction: ((e % 9) + 9) % 9 + 1 is in 1..9
        # for every i64 e (Nova % truncates toward zero), so this
        # branch exercises / and % without forcing a trap.
        e = self.int_expr(depth, scope)
        return f"((({e} % 9) + 9) % 9 + 1)"

    def bool_expr(self, depth, scope):
        if depth <= 0:
            if self.rng.random() < 0.5:
                return self._bool_leaf(scope)
            op = self.rng.choice(("<", "<=", ">", ">=", "==", "!="))
            return f"({self._int_leaf(scope)} {op} {self._int_leaf(scope)})"
        r = self.rng.random()
        if r < 0.12:  # guarded-division template (short-circuit trap path)
            guard = self.int_expr(0, scope)  # leaf: re-evaluating is safe
            num = self.rng.randint(-20, 20)
            cmp_ = self.rng.choice(("<", "<=", ">", ">=", "=="))
            bound = self.rng.randint(-5, 5)
            return f"({guard} != 0 && ({num} / {guard} {cmp_} {bound}))"
        if r < 0.52:
            op = self.rng.choice(("<", "<=", ">", ">=", "==", "!="))
            return (f"({self.int_expr(depth - 1, scope)} {op} "
                    f"{self.int_expr(depth - 1, scope)})")
        if r < 0.72:
            return (f"({self.bool_expr(depth - 1, scope)} && "
                    f"{self.bool_expr(depth - 1, scope)})")
        if r < 0.87:
            return (f"({self.bool_expr(depth - 1, scope)} || "
                    f"{self.bool_expr(depth - 1, scope)})")
        if r < 0.95:
            return f"(!{self.bool_expr(depth - 1, scope)})"
        return self._bool_leaf(scope)

    # -- statements --
    def _print_stmt(self, scope):
        r = self.rng.random()
        if r < 0.62:
            return [f"print({self.int_expr(2, scope)});"]
        if r < 0.82:
            return [f"print({self.bool_expr(2, scope)});"]
        return [f'print("{self.rng.choice(_STRINGS)}");']

    def _let_stmt(self, scope):
        is_bool = self.rng.random() < 0.18
        mutable = self.rng.random() < 0.6
        name = self._fresh()
        if is_bool:
            value = self.bool_expr(1, scope)
            scope[-1][name] = ("bool", mutable)
            ty = "Bool"
        else:
            value = self.int_expr(2, scope)
            scope[-1][name] = ("int", mutable)
            ty = "i64"
        mut = "mut " if mutable else ""
        return [f"let {mut}{name}: {ty} = {value};"]

    def _assignable(self, scope, forbidden):
        return [(n, "int") for n in self._vars(scope, "int", mutable=True)
                if n not in forbidden] + \
               [(n, "bool") for n in self._vars(scope, "bool", mutable=True)
                if n not in forbidden]

    def _assign_stmt(self, scope, forbidden):
        name, kind = self.rng.choice(self._assignable(scope, forbidden))
        value = self.bool_expr(1, scope) if kind == "bool" \
            else self.int_expr(2, scope)
        return [f"{name} = {value};"]

    def _call_stmt(self, scope):
        if self.recursive and self.rng.random() < 0.3:
            name = self.rng.choice(self.recursive)
            return [f"{name}({self.rng.randint(0, 7)});"]  # bounded arg
        name, arity = self.rng.choice(self.helpers)
        args = ", ".join(self.int_expr(1, scope) for _ in range(arity))
        return [f"{name}({args});"]

    def _if_stmt(self, scope, depth, forbidden):
        lines = [f"if {self.bool_expr(1, scope)} {{"]
        lines += self._block_stmts(self.rng.randint(1, 3),
                                   scope + [{}], depth + 1, forbidden)
        r = self.rng.random()
        if r < 0.30:  # else-if chain
            lines.append(f"}} else if {self.bool_expr(1, scope)} {{")
            lines += self._block_stmts(self.rng.randint(1, 3),
                                       scope + [{}], depth + 1, forbidden)
            if self.rng.random() < 0.7:
                lines.append("} else {")
                lines += self._block_stmts(self.rng.randint(1, 3),
                                           scope + [{}], depth + 1, forbidden)
        elif r < 0.80:  # plain else
            lines.append("} else {")
            lines += self._block_stmts(self.rng.randint(1, 3),
                                       scope + [{}], depth + 1, forbidden)
        lines.append("}")
        return lines

    def _while_stmt(self, scope, depth, forbidden):
        counter = self._fresh("i")
        scope[-1][counter] = ("int", True)
        bound = self.rng.randint(1, 6)
        lines = [f"let mut {counter}: i64 = 0;",
                 f"while {counter} < {bound} {{"]
        # The body may use/assign everything except the counter, and
        # the increment is unconditional: the loop always terminates.
        lines += self._block_stmts(self.rng.randint(1, 3),
                                   scope + [{}], depth + 1,
                                   forbidden | {counter})
        lines.append(f"{counter} = {counter} + 1;")
        lines.append("}")
        return lines

    def _stmt(self, scope, depth, forbidden):
        choices = [("print", 35), ("let", 25), ("if", 15)]
        if self._assignable(scope, forbidden):
            choices.append(("assign", 15))
        if depth < 2:
            choices.append(("while", 10))
        if self.helpers:
            choices.append(("call", 5))
        kind = self.rng.choices([c for c, _w in choices],
                                weights=[w for _c, w in choices])[0]
        if kind == "print":
            return self._print_stmt(scope)
        if kind == "let":
            return self._let_stmt(scope)
        if kind == "assign":
            return self._assign_stmt(scope, forbidden)
        if kind == "if":
            return self._if_stmt(scope, depth, forbidden)
        if kind == "while":
            return self._while_stmt(scope, depth, forbidden)
        return self._call_stmt(scope)

    def _block_stmts(self, count, scope, depth, forbidden):
        lines = []
        for _ in range(count):
            lines += self._stmt(scope, depth, forbidden)
        return lines

    # -- functions / program --
    def _make_recursive(self, idx):
        name = f"rec{idx}"
        self.recursive.append(name)
        shape = self.rng.choice(("countdown", "sumdown", "product"))
        if shape == "countdown":
            body = f"if n <= 0 {{ return 0; }} return 1 + {name}(n - 1);"
        elif shape == "sumdown":
            body = f"if n <= 0 {{ return 0; }} return n + {name}(n - 1);"
        else:
            body = f"if n <= 0 {{ return 1; }} return n * {name}(n - 1);"
        return f"fn {name}(n: i64) -> i64 {{ {body} }}"

    def _make_helper(self, idx):
        if self.rng.random() < 0.30:
            return self._make_recursive(idx)
        name = f"h{idx}"
        arity = self.rng.randint(0, 3)
        params = ["a", "b", "c"][:arity]
        scope = [{p: ("int", False) for p in params}]
        lines = self._block_stmts(self.rng.randint(1, 4), scope,
                                  depth=1, forbidden=frozenset())
        lines.append(f"return {self.int_expr(2, scope)};")
        self.helpers.append((name, arity))  # earlier helpers only, above
        sig = ", ".join(f"{p}: i64" for p in params)
        body = "\n".join("    " + ln for ln in lines)
        return f"fn {name}({sig}) -> i64 {{\n{body}\n}}"

    def program(self):
        for idx in range(self.rng.randint(1, 3)):
            self.fn_texts.append(self._make_helper(idx))
        scope = [{}]
        lines = []
        for _ in range(self.rng.randint(2, 3)):  # seed some variables
            lines += self._let_stmt(scope)
        lines += self._block_stmts(self.rng.randint(4, 7), scope,
                                   depth=0, forbidden=frozenset())
        if self.recursive and self.rng.random() < 0.8:
            name = self.rng.choice(self.recursive)
            pos = self.rng.randint(0, len(lines))
            lines.insert(pos, f"print({name}({self.rng.randint(0, 8)}));")
        body = "\n".join("    " + ln for ln in lines)
        self.fn_texts.append(f"fn main() {{\n{body}\n}}")
        return "\n".join(self.fn_texts) + "\n"


def generate_program(seed) -> str:
    """Deterministic Nova source for `seed` (see module docstring)."""
    return _Generator(seed).program()


# ------------------------------------------------------------------- runners
def _run_oracle(src_path: Path):
    """(exit_code, stdout) from the oracle CLI, with a timeout."""
    r = subprocess.run([sys.executable, "-m", "oracle", str(src_path)],
                       capture_output=True, timeout=ORACLE_TIMEOUT,
                       env=ENV, cwd=ROOT)
    return r.returncode, r.stdout, r.stderr


def _run_elf(data: bytes, exe_path: Path):
    """(exit_code, stdout) from an emitted ELF binary, with a timeout."""
    exe_path.write_bytes(data)
    exe_path.chmod(0o755)
    r = subprocess.run([str(exe_path)], capture_output=True,
                       timeout=ELF_TIMEOUT)
    return r.returncode, r.stdout, r.stderr


def _run_both(test, source, workdir: Path, tag: str):
    """Run `source` via oracle CLI and via codegen ELF; return the two
    (exit_code, stdout) pairs, failing `test` with full context on any
    timeout / compile error / oracle-side parse error."""
    src_path = workdir / f"{tag}.nova"
    src_path.write_text(source, encoding="utf-8")
    try:
        o_code, o_out, o_err = _run_oracle(src_path)
    except subprocess.TimeoutExpired:
        test.fail(f"{tag}: oracle timed out after {ORACLE_TIMEOUT}s\n"
                  f"source:\n{source}")
    if o_code not in (0, 101):
        test.fail(f"{tag}: oracle exited {o_code} (expected 0/101): "
                  f"{o_err.decode('utf-8', 'replace')}\nsource:\n{source}")
    try:
        data = compile_source(source)
    except (CodegenError, ParseError) as e:
        test.fail(f"{tag}: codegen rejected a generated program: {e}\n"
                  f"source:\n{source}")
    try:
        e_code, e_out, e_err = _run_elf(data, workdir / f"{tag}.elf")
    except subprocess.TimeoutExpired:
        test.fail(f"{tag}: ELF timed out after {ELF_TIMEOUT}s "
                  f"(oracle: exit {o_code}, stdout {o_out!r})\n"
                  f"source:\n{source}")
    if e_code < 0:
        # Died by signal (e.g. SIGFPE on div0) instead of exiting 101.
        test.fail(f"{tag}: ELF killed by signal {-e_code} "
                  f"(oracle: exit {o_code}, stdout {o_out!r})\n"
                  f"source:\n{source}")
    return (o_code, o_out), (e_code, e_out)


# --------------------------------------------------------------------- tests
@unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
class TestDifferentialCodegen(unittest.TestCase):

    def test_seeded_random_programs_match(self):
        traps = oks = 0
        with tempfile.TemporaryDirectory() as d:
            workdir = Path(d)
            for seed in SEEDS:
                source = generate_program(seed)
                with self.subTest(seed=seed):
                    (o_code, o_out), (e_code, e_out) = _run_both(
                        self, source, workdir, f"seed{seed}")
                    self.assertEqual(
                        e_out, o_out,
                        f"seed {seed}: stdout differs\nsource:\n{source}")
                    self.assertEqual(
                        e_code, o_code,
                        f"seed {seed}: exit differs (oracle {o_code}, "
                        f"elf {e_code})\nsource:\n{source}")
                    if o_code == 101:
                        traps += 1
                    else:
                        oks += 1
        # The seeded corpus must actually exercise both paths. The
        # deterministic cases below pin the trap behaviour regardless.
        self.assertGreaterEqual(traps, 10, f"only {traps} trapping seeds")
        self.assertGreaterEqual(oks, 40, f"only {oks} successful seeds")

    def test_deterministic_traps_and_bool_prints_match(self):
        cases = {
            "div0": 'fn main() { print("before"); print(1 / 0); }',
            "mod0": 'fn main() { print(5 % 0); }',
            "overflow_add":
                'fn main() { print(9223372036854775807 + 1); }',
            "overflow_mul":
                'fn main() { print(9223372036854775807 * 2); }',
            "overflow_sub":
                'fn main() { print(-9223372036854775807 - 2); }',
            "neg_int64_min":
                'fn main() { print(-(-9223372036854775807 - 1)); }',
            "int64_min_div_neg1":
                'fn main() { print((-9223372036854775807 - 1) / -1); }',
            "int64_min_mod_neg1":
                'fn main() { print((-9223372036854775807 - 1) % -1); }',
            "trap_in_helper":
                'fn f(a: i64) -> i64 { return a + 1; } '
                'fn main() { print("x"); print(f(9223372036854775807)); }',
            "bool_prints":
                'fn main() { print(1 < 2); print(true && false); '
                'print(!true); let b: Bool = 2 >= 3; print(b); }',
            "short_circuit_skips_trap":
                'fn main() { if false && (1 / 0 == 0) { print(1); } '
                'else { print(2); } print(true || (1 / 0 == 0)); }',
            "truncating_div_mod":
                'fn main() { print(-7 / 2); print(-7 % 2); print(7 % -2); }',
        }
        with tempfile.TemporaryDirectory() as d:
            workdir = Path(d)
            for tag, source in cases.items():
                with self.subTest(case=tag):
                    (o_code, o_out), (e_code, e_out) = _run_both(
                        self, source, workdir, tag)
                    self.assertEqual(e_out, o_out, f"{tag}\n{source}")
                    self.assertEqual(e_code, o_code, f"{tag}\n{source}")


if __name__ == "__main__":
    unittest.main()
