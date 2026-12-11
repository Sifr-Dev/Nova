"""debugger <-> oracle integration tests.

Lowers src/oracle/examples/fib.nova (parsed by the oracle parser into
oracle AST) through tools/debugger_oracle.py into debugger MIR-ish
nodes, then drives a scripted stepping session (break/run/eval/stack/
step-out/continue) over the resulting graph, and checks span-token
breakpoint rebinding across a simulated rebuild (node renumbering +
line moves).

Run:  python3 -m unittest tests.test_debugger_oracle
  or: python3 -m pytest tests/test_debugger_oracle.py
"""
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
sys.path.insert(0, str(SRC_DIR))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses need the registered module
    spec.loader.exec_module(mod)
    return mod


# Load debugger first so the bridge reuses this exact module instance.
dbg = _load("debugger", ROOT / "tools" / "debugger.py")
bridge = _load("debugger_oracle", ROOT / "tools" / "debugger_oracle.py")

from oracle import ast_nodes as A  # noqa: E402
from oracle.parser import parse as oracle_parse  # noqa: E402
from oracle import Trap, run_source  # noqa: E402

Session = dbg.Session


def fib_source(n=6):
    src = bridge.example_source("fib.nova")
    if n != 10:
        src = src.replace("fib(10)", f"fib({n})")
        assert f"fib({n})" in src
    return src


def fib_graph(n=6, **kw):
    return bridge.lower_source(fib_source(n), filename="fib.nova", **kw)


def base_return_token(graph):
    return bridge.find_token(graph, fn="fib", opcode="return",
                             contains="return n")


def expected_base_order(n):
    """Base-case arguments (n<2) in left-to-right evaluation order."""
    out = []

    def fib(k):
        if k < 2:
            out.append(k)
            return k
        return fib(k - 1) + fib(k - 2)

    fib(n)
    return out


class TestOracleAstLowering(unittest.TestCase):
    def test_fib_graph_shape_and_lines(self):
        g = fib_graph(10)
        self.assertEqual(g.validate(), [])
        self.assertEqual(sorted(g.functions), ["fib", "main"])
        self.assertEqual(g.entry_fn, "main")
        self.assertEqual(g.functions["fib"].params, ("n",))
        self.assertEqual(g.functions["main"].params, ())
        # Every node has a distinct, stable span token.
        tokens = [n.token for n in g.nodes.values()]
        self.assertEqual(len(tokens), len(set(tokens)))
        branch = bridge.find_tokens(g, fn="fib", opcode="branch")
        self.assertEqual(len(branch), 1)
        self.assertEqual(branch[0].span.line, 2)  # if n < 2
        base = bridge.node_by_token(g, base_return_token(g))
        self.assertEqual(base.span.line, 3)       # return n;
        self.assertEqual(g.edge_target(branch[0].id, "branch_true"), base.id)
        rec_fallthrough = g.edge_target(branch[0].id, "branch_false")
        self.assertEqual(g.nodes[rec_fallthrough].comment, "n - 1")
        calls_fib = bridge.find_tokens(g, fn="fib", opcode="call")
        self.assertEqual([c.call_target for c in calls_fib], ["fib", "fib"])
        main_call = bridge.find_tokens(g, fn="main", opcode="call")
        self.assertEqual(len(main_call), 1)
        self.assertEqual(main_call[0].span.line, 9)  # print(fib(10));
        effects = bridge.find_tokens(g, fn="main", opcode="effect")
        self.assertEqual([(e.op, e.operands) for e in effects],
                         [("print", (main_call[0].dest,))])

    def test_lower_from_oracle_ast_directly(self):
        decls = oracle_parse(fib_source(6))
        self.assertEqual([d.name for d in decls], ["fib", "main"])
        self.assertEqual(decls[0].params, ["n"])
        self.assertIsInstance(decls[0].body.stmts[0], A.If)
        self.assertIsInstance(decls[0].body.stmts[1], A.Return)
        via_ast = bridge.lower_program(decls, source=fib_source(6),
                                       filename="fib.nova")
        via_source = fib_graph(6)
        self.assertEqual({n.token for n in via_ast.nodes.values()},
                         {n.token for n in via_source.nodes.values()})
        self.assertEqual(len(via_ast.nodes), len(via_source.nodes))

    def test_lowered_fib_matches_oracle(self):
        for n, want in [(0, "0"), (1, "1"), (6, "8"), (10, "55")]:
            with self.subTest(n=n):
                oracle_lines = run_source(fib_source(n)).world.lines
                self.assertEqual(oracle_lines, [want])
                s = Session(fib_graph(n))
                info = s.continue_run()
                self.assertEqual(info.reason, "finished")
                self.assertEqual(s.outputs, oracle_lines)

    def test_parity_on_while_andor_string_implicit(self):
        programs = {
            "while": ("fn main() { let mut i: i64 = 0; let mut total: i64 = 0;"
                      " while i < 5 { total = total + i; i = i + 1; }"
                      " if total == 10 { print(total); } else { print(0); }"
                      " print(true); }"),
            "andor": ('fn main() { if false && (1 / 0 == 0) { print(1); }'
                      ' else { print(2); }'
                      ' if true || (1 / 0 == 0) { print(3); } }'),
            "string": ('fn main() { print("ab" + "c");'
                       ' if "ab" < "ac" { print(9); } }'),
            "implicit": "fn seven() -> i64 { 7 } fn main() { print(seven()); }",
            "letmut": ("fn main() { let mut x: i64 = 1; x = x + 2;"
                       " let y: i64 = x * 3; print(y); }"),
        }
        for name, src in programs.items():
            with self.subTest(program=name):
                oracle_lines = run_source(src).world.lines
                g = bridge.lower_source(src, filename=f"{name}.nova")
                s = Session(g)
                self.assertEqual(s.continue_run().reason, "finished")
                self.assertEqual(s.outputs, oracle_lines)

    def test_div0_traps_like_oracle_and_keeps_prior_output(self):
        src = "fn main() { print(1); print(5 / 0); print(2); }"
        world_lines = None
        try:
            run_source(src)
        except Trap as t:
            self.assertEqual(t.kind, "div0")
            world_lines = t  # oracle raised; world checked via dbg parity below
        self.assertIsNotNone(world_lines)
        s = Session(bridge.lower_source(src, filename="div0.nova"))
        info = s.continue_run()
        self.assertEqual(s.status, "trapped")
        self.assertEqual(info.reason, "trapped")
        self.assertIn("by zero", info.message)
        self.assertEqual(s.outputs, ["1"])  # print after the trap never runs

    def test_lowering_rejects_out_of_subset_calls(self):
        with self.assertRaises(bridge.LowerError):
            bridge.lower_source("fn main() { print(nosuch(1)); }")
        with self.assertRaises(bridge.LowerError):
            bridge.lower_source(
                "fn f(x: i64) -> i64 { return x; }"
                " fn main() { print(f()); }")  # arity
        with self.assertRaises(bridge.LowerError):
            bridge.lower_source(
                "fn f() -> i64 { return 1; }"
                " fn main() { print(f()()); }")  # non-named callee


class TestScriptedFibSession(unittest.TestCase):
    def test_scripted_break_stepout_eval_reject(self):
        g = fib_graph(6)
        tok = base_return_token(g)
        base_id = bridge.node_by_token(g, tok).id
        stepout_node = [n for n in bridge.find_tokens(
            g, fn="fib", opcode="binop") if n.comment == "n - 2"][0]
        stepout_id = stepout_node.token
        s = Session(g)
        lines = s.run_script([
            f"break {tok}",
            "run",
            "eval n",
            "stack",
            "step-out",
            "eval n",
            "eval fib(n)",   # read-only eval: calls are rejected statically
            "locals",
            "continue",
        ])
        text = "\n".join(lines)
        self.assertIn(f"BREAKPOINT #1 token={tok} status=bound nodes={base_id}",
                      text)
        self.assertIn(f"STOP reason=breakpoint node={base_id} fn=fib "
                      f"token={tok} depth=7", text)
        self.assertIn("= 1", text)  # first base case reached is fib(1)
        self.assertIn(f"#6 fib node={base_id} token={tok}", text)
        self.assertIn(f"STOP reason=step-out node={stepout_node.id} fn=fib "
                      f"token={stepout_id} depth=6", text)
        self.assertIn("eval n\n= 2", text)  # back in fib(2), before fib(0)
        self.assertIn("EVAL-REJECTED", text)
        self.assertIn("n=2", text)          # locals after step-out
        # continue stops at the next base case (fib(0) inside fib(2))
        self.assertEqual(s.last_stop.reason, "breakpoint")
        self.assertEqual(s.eval("n"), 0)

    def test_breakpoint_hits_every_base_case_in_order(self):
        s = Session(fib_graph(6))
        s.set_breakpoint(base_return_token(s.graph))
        hits = []
        while True:
            info = s.continue_run()
            if info.reason == "breakpoint":
                hits.append(s.eval("n"))
            else:
                break
        self.assertEqual(info.reason, "finished")
        self.assertEqual(hits, expected_base_order(6))
        self.assertEqual(len(hits), 13)
        self.assertEqual(s.outputs, ["8"])

    def test_step_into_and_step_over_recursion(self):
        g = fib_graph(6)
        s = Session(g)
        self.assertEqual(s.current_node().fn, "main")
        info = s.step_into()  # main call -> fib entry (cond binop)
        self.assertEqual((info.fn, s.eval("n"), s.depth), ("fib", 6, 2))
        s.step_into()         # cond result -> branch
        s.step_into()         # branch (false) -> n - 1 binop
        info = s.step_into()  # -> call fib(n - 1)
        self.assertEqual(s.current_node().opcode, "call")
        self.assertEqual(s.current_node().comment, "fib(n - 1)")
        call_id = s.pc
        info = s.step_over()  # whole fib(5) subtree, no breakpoint set
        self.assertEqual(info.reason, "step-over")
        self.assertEqual(s.depth, 2)
        self.assertEqual(s.current_node().comment, "n - 2")
        self.assertEqual(s.eval("n"), 6)
        self.assertIn(call_id, s.trace)
        base_id = bridge.node_by_token(g, base_return_token(g)).id
        self.assertIn(base_id, s.trace)  # subtree really executed
        info = s.step_out()   # finish fib(6), land on main's print effect
        self.assertEqual(info.reason, "step-out")
        self.assertEqual(s.depth, 1)
        self.assertEqual(s.current_node().opcode, "effect")
        self.assertEqual(s.continue_run().reason, "finished")
        self.assertEqual(s.outputs, ["8"])

    def test_bridge_cli_demo(self):
        r = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "debugger_oracle.py"),
             "--fib", "6"],
            capture_output=True, text=True, cwd=ROOT, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("STOP reason=breakpoint", r.stdout)
        self.assertIn("EVAL-REJECTED", r.stdout)
        self.assertIn("output=['8']", r.stdout)


class TestBreakpointRebindOracle(unittest.TestCase):
    def test_rebind_after_renumber_and_line_move(self):
        g = fib_graph(6)
        tok = base_return_token(g)
        orig = bridge.node_by_token(g, tok)
        s = Session(g)
        bp = s.set_breakpoint(tok)
        self.assertEqual(bp.bound_nodes, [orig.id])

        rebuilt = fib_graph(6, id_offset=1000, line_offset=100)
        # Same tokens, new ids/lines: token set is rebuild-stable.
        self.assertEqual({n.token for n in rebuilt.nodes.values()},
                         {n.token for n in g.nodes.values()})
        moved = bridge.node_by_token(rebuilt, tok)
        self.assertEqual(moved.id, orig.id + 1000)
        self.assertEqual(moved.span.line, orig.span.line + 100)

        report = s.set_graph(rebuilt)
        self.assertEqual(report[tok]["status"], "bound")
        self.assertEqual(report[tok]["nodes"], [orig.id + 1000])
        info = s.continue_run()
        self.assertEqual(info.reason, "breakpoint")
        self.assertEqual((info.node_id, info.token), (orig.id + 1000, tok))
        self.assertEqual(s.current_node().span.line, orig.span.line + 100)
        self.assertEqual([f.fn for f in s.logical_frames()],
                         ["main"] + ["fib"] * 6)
        self.assertEqual(s.eval("n"), 1)
        # And it keeps firing on the rebuilt graph until completion.
        hits = 1
        while s.continue_run().reason == "breakpoint":
            hits += 1
        self.assertEqual(hits, 13)
        self.assertEqual(s.outputs, ["8"])

    def test_rebind_via_script_on_rebuilt_graph(self):
        tok = base_return_token(fib_graph(6))
        rebuilt = fib_graph(6, id_offset=500, line_offset=50)
        s = Session(rebuilt)
        text = "\n".join(s.run_script([
            f"break {tok}", "run", "eval n", "breakpoints",
        ]))
        self.assertIn("status=bound", text)
        self.assertIn(f"nodes=[{bridge.node_by_token(rebuilt, tok).id}]", text)
        self.assertIn("STOP reason=breakpoint", text)
        self.assertIn("= 1", text)

    def test_pending_token_never_fires(self):
        s = Session(fib_graph(6))
        tok = dbg.token_for("fib.nova", "fib:return 999")
        bp = s.set_breakpoint(tok)
        self.assertEqual(bp.status, "unbound")
        info = s.continue_run()
        self.assertEqual(info.reason, "finished")
        self.assertEqual(s.outputs, ["8"])

    def test_base_token_stable_across_call_arg_change(self):
        # Changing main's fib(6) -> fib(7) re-tokens main's call node but
        # the fib body's tokens (hence its breakpoint) are unchanged.
        tok6 = base_return_token(fib_graph(6))
        tok7 = base_return_token(fib_graph(7))
        self.assertEqual(tok6, tok7)
        call6 = bridge.find_token(fib_graph(6), fn="main", opcode="call")
        call7 = bridge.find_token(fib_graph(7), fn="main", opcode="call")
        self.assertNotEqual(call6, call7)


if __name__ == "__main__":
    unittest.main()
