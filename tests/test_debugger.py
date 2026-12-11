"""debugger (tools/debugger.py) tests: MIR step-graph model, span-token
breakpoint rebinding, logical inline frames, read-only eval rejection,
and scripted step-into/over/out sessions.

Run:  python3 -m unittest tests.test_debugger
  or: python3 -m unittest discover -s tests
"""
import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "debugger.py"

_spec = importlib.util.spec_from_file_location("debugger", TOOL)
dbg = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = dbg  # dataclasses need the registered module
_spec.loader.exec_module(dbg)

MirGraph = dbg.MirGraph
Session = dbg.Session


def fresh_session(**kw):
    return Session(dbg.build_demo_graph(**kw))


def step_n(session, n):
    info = None
    for _ in range(n):
        info = session.step_into()
    return info


def build_loop_graph():
    """i=0; loop { i=i+1; if i<3 goto loop }; return i  (value 3)."""
    g = MirGraph(entry_fn="main")
    g.add(0, "main", "bb0", "const", "tok.loop.init", 1, dest="i", value=0)
    g.add(1, "main", "bb0", "binop", "tok.loop.body", 2,
          op="+", dest="i", operands=("i", "1"))
    g.add(2, "main", "bb0", "binop", "tok.loop.cond", 3,
          op="<", dest="c", operands=("i", "3"))
    g.add(3, "main", "bb0", "branch", "tok.loop.branch", 4, operands=("c",))
    g.add(4, "main", "bb0", "return", "tok.loop.return", 5, operands=("i",))
    g.link([(0, 1), (1, 2), (2, 3), (3, 1, "branch_true"), (3, 4, "branch_false")])
    g.add_function("main", 0)
    return g


class TestGraphModel(unittest.TestCase):
    def test_demo_graph_validates_and_links(self):
        g = dbg.build_demo_graph()
        self.assertEqual(g.validate(), [])
        self.assertEqual(g.entry_node(), 0)
        self.assertEqual(g.edge_target(2, "call"), 10)
        self.assertEqual(g.edge_target(2, "return"), 3)
        self.assertEqual(g.edge_target(3, "inline_enter"), 20)
        self.assertEqual(g.edge_target(3, "inline_return"), 4)
        self.assertEqual(sorted(g.successors(3)), [4, 20])
        self.assertEqual(g.nodes_with_token("tok.add.body"), [10])
        self.assertEqual(g.nodes_with_token("tok.nope"), [])

    def test_logical_path_expands_inline_chain(self):
        g = dbg.build_demo_graph()
        self.assertEqual(g.logical_path(0), ["main"])
        self.assertEqual(g.logical_path(10), ["add"])
        self.assertEqual(g.logical_path(20), ["main", "inc"])
        self.assertEqual(g.logical_path(21), ["main", "inc"])

    def test_nested_inline_logical_path(self):
        g = MirGraph()
        ctx1 = dbg.InlineContext(0, "main", "mid", "tok.a")
        ctx2 = dbg.InlineContext(1, "mid", "leaf", "tok.b")
        g.add(5, "main", "bb0", "nop", "tok.leaf", 1, inline_chain=(ctx1, ctx2))
        self.assertEqual(g.logical_path(5), ["main", "mid", "leaf"])

    def test_span_token_ignores_line(self):
        a = dbg.Span(file="m.nova", line=10, text="x = add(a, b)")
        b = dbg.Span(file="m.nova", line=99, text="x = add(a, b)")
        self.assertEqual(a.token, b.token)
        self.assertTrue(a.token.startswith("spn:"))
        c = dbg.Span(file="m.nova", line=10, text="y = 3")
        self.assertNotEqual(a.token, c.token)
        self.assertEqual(dbg.token_for("m.nova", "x = add(a, b)"), a.token)
        # Explicit tokens (as in the demo graph) are kept verbatim.
        self.assertEqual(dbg.Span(file="m.nova", line=1, token="tok.x").token, "tok.x")

    def test_graph_json_roundtrip_preserves_model(self):
        g = dbg.build_demo_graph()
        g2 = MirGraph.from_dict(json.loads(json.dumps(g.to_dict())))
        self.assertEqual(g2.validate(), [])
        self.assertEqual(g2.to_dict(), g.to_dict())
        self.assertEqual(g2.logical_path(20), ["main", "inc"])
        s = Session(g2)
        self.assertEqual(s.continue_run().reason, "finished")
        self.assertEqual(s.result, 6)
        self.assertEqual(s.outputs, ["6"])

    def test_validate_reports_corruption(self):
        g = dbg.build_demo_graph()
        g.add_edge(5, 999, "next")            # dst missing
        g.add_edge(0, 1, "next")              # duplicate (src, kind)
        issues = "\n".join(g.validate())
        self.assertIn("999", issues)
        self.assertIn("duplicate", issues)
        with self.assertRaises(dbg.GraphError):
            g.check()

    def test_duplicate_node_id_rejected(self):
        g = dbg.build_demo_graph()
        with self.assertRaises(dbg.GraphError):
            g.add(0, "main", "bb0", "nop", "tok.dup", 1)


class TestBreakpointRebind(unittest.TestCase):
    def test_bind_by_token(self):
        m = dbg.BreakpointManager()
        bp = m.add(token="tok.add.body")
        self.assertEqual(bp.id, 1)
        report = m.bind(dbg.build_demo_graph())
        self.assertEqual(report["tok.add.body"]["status"], "bound")
        self.assertEqual(report["tok.add.body"]["nodes"], [10])
        self.assertEqual(bp.status, "bound")

    def test_rebind_after_renumber_and_line_move(self):
        s = fresh_session()
        s.set_breakpoint("tok.add.body")
        # Simulate recompile/optimize: every node id +100, every line +10,
        # span tokens unchanged.
        report = s.set_graph(dbg.build_demo_graph(id_offset=100, line_offset=10))
        self.assertEqual(report["tok.add.body"]["nodes"], [110])
        self.assertEqual(report["tok.add.body"]["status"], "bound")
        info = s.continue_run()
        self.assertEqual(info.reason, "breakpoint")
        self.assertEqual(info.node_id, 110)
        self.assertEqual(info.token, "tok.add.body")
        self.assertEqual(s.current_node().span.line, 30)  # moved, token followed
        self.assertEqual([f.fn for f in s.logical_frames()], ["main", "add"])
        self.assertEqual(s.eval("a + b"), 5)

    def test_unbound_token_stays_pending_and_never_fires(self):
        s = fresh_session()
        bp = s.set_breakpoint("tok.does.not.exist")
        self.assertEqual(bp.status, "unbound")  # Session binds on construction
        info = s.continue_run()
        self.assertEqual(info.reason, "finished")
        self.assertEqual(info.value, 6)

    def test_ambiguous_token_binds_all_inlining_sites(self):
        g = MirGraph(entry_fn="main")
        g.add(0, "main", "bb0", "nop", "tok.dup", 1)
        g.add(1, "main", "bb0", "nop", "tok.dup", 2)
        g.link([(0, 1)])
        g.add_function("main", 0)
        m = dbg.BreakpointManager()
        bp = m.add(token="tok.dup")
        m.bind(g)
        self.assertEqual(bp.status, "ambiguous")
        self.assertEqual(bp.bound_nodes, [0, 1])

    def test_disabled_breakpoint_does_not_fire(self):
        s = fresh_session()
        s.set_breakpoint("tok.add.body")
        s.breakpoints.set_enabled("tok.add.body", False)
        self.assertEqual(s.continue_run().reason, "finished")
        # Re-enabled it fires again on a fresh session over the same graph.
        s2 = fresh_session()
        s2.set_breakpoint("tok.add.body")
        self.assertEqual(s2.continue_run().reason, "breakpoint")

    def test_remove_breakpoint(self):
        s = fresh_session()
        s.set_breakpoint("tok.add.body")
        self.assertTrue(s.clear_breakpoint("tok.add.body"))
        self.assertFalse(s.clear_breakpoint("tok.add.body"))
        self.assertEqual(s.continue_run().reason, "finished")

    def test_loop_breakpoint_refires_each_iteration(self):
        s = Session(build_loop_graph())
        s.set_breakpoint("tok.loop.body")
        hits = []
        for _ in range(10):
            info = s.continue_run()
            if info.reason == "breakpoint":
                hits.append(s.eval("i"))
            else:
                break
        self.assertEqual(info.reason, "finished")
        self.assertEqual(info.value, 3)
        self.assertEqual(hits, [0, 1, 2])  # parked nodes, before i incremented


class TestReadonlyEval(unittest.TestCase):
    ENV = {"x": 2, "y": 3, "s": "ab", "flag": True, "off": False}

    def test_pure_expressions(self):
        cases = {
            "x + y * 2": 8,
            "(x + y) * 2": 10,
            "-x + 1": -1,
            "x <= y && flag": True,
            "x > y || flag": True,
            "!off": True,
            "x == 2": True,
            "x != y": True,
            '"a" + "b"': "ab",
            's < "ac"': True,
            "x / y": 0,
            "-7 / 2": -3,
            "-7 % 2": -1,
            "9223372036854775807": 9223372036854775807,
        }
        for expr, want in cases.items():
            with self.subTest(expr=expr):
                self.assertEqual(dbg.eval_readonly(expr, self.ENV), want)

    def test_short_circuit_skips_pure_right_side(self):
        self.assertIs(dbg.eval_readonly("false && (1 / 0 == 0)", self.ENV), False)
        self.assertIs(dbg.eval_readonly("true || (1 / 0 == 0)", self.ENV), True)

    def test_rejects_calls_mutation_and_declarations(self):
        rejected = [
            "f(x)",                 # plain call
            "print(x)",             # effectful builtin call
            "x + f(y)",             # nested call
            "false && f(x)",        # call on short-circuited side: still rejected
            "(f)(x)",               # indirect call form
            "x = 99",               # assignment
            "x += 1",
            "x -= 1",
            "x++",
            "++x",
            "let x = 1",
            "a[0]",
            "obj.field",
            "x[0] = 1",
        ]
        for expr in rejected:
            with self.subTest(expr=expr):
                before = dict(self.ENV)
                with self.assertRaises(dbg.EvalRejected):
                    dbg.eval_readonly(expr, self.ENV)
                self.assertEqual(self.ENV, before)  # env never mutated

    def test_call_rejection_is_static_even_when_unbound(self):
        # The callee name need not exist: rejection precedes evaluation.
        with self.assertRaises(dbg.EvalRejected):
            dbg.eval_readonly("nosuchfn(1)", {})

    def test_plain_eval_errors(self):
        for expr in ["nope", "1 / 0", "1 % 0", "9223372036854775807 + 1",
                     "x && flag", "x + s", '"unterminated', "x +", ""]:
            with self.subTest(expr=expr):
                with self.assertRaises(dbg.EvalError):
                    dbg.eval_readonly(expr, self.ENV)

    def test_env_is_copied_not_aliased(self):
        env = {"x": 1}
        self.assertEqual(dbg.eval_readonly("x + 1", env), 2)
        self.assertEqual(env, {"x": 1})

    def test_session_eval_rejects_mutation_of_locals(self):
        s = fresh_session()
        step_n(s, 1)  # x = 2 now bound
        self.assertEqual(s.eval("x + 1"), 3)
        with self.assertRaises(dbg.EvalRejected):
            s.eval("x = 99")
        with self.assertRaises(dbg.EvalRejected):
            s.eval("print(x)")
        self.assertEqual(s.visible_env()["x"], 2)  # unchanged


class TestStepping(unittest.TestCase):
    def test_starts_paused_at_entry(self):
        s = fresh_session()
        self.assertEqual(s.pc, 0)
        self.assertEqual(s.last_stop.reason, "entry")
        self.assertEqual(s.depth, 1)

    def test_step_into_noninlined_call(self):
        s = fresh_session()
        step_n(s, 2)  # executes const x, const y; parked on call node 2
        self.assertEqual(s.pc, 2)
        info = s.step_into()
        self.assertEqual(info.reason, "step-into")
        self.assertEqual(info.node_id, 10)
        self.assertEqual(info.fn, "add")
        self.assertEqual([f.fn for f in s.logical_frames()], ["main", "add"])
        self.assertEqual(s.eval("a + b"), 5)
        info = s.step_into()
        self.assertEqual(info.node_id, 11)
        self.assertEqual(s.eval("s"), 5)

    def test_step_over_noninlined_call(self):
        s = fresh_session()
        step_n(s, 2)
        info = s.step_over()
        self.assertEqual(info.reason, "step-over")
        self.assertEqual(info.node_id, 3)  # resume node, not inside add
        self.assertEqual(s.depth, 1)
        self.assertEqual(s.eval("r"), 5)
        self.assertIn(10, s.trace)  # callee body did execute
        self.assertIn(11, s.trace)

    def test_step_over_stops_on_breakpoint_inside_callee(self):
        s = fresh_session()
        s.set_breakpoint("tok.add.body")
        step_n(s, 2)
        info = s.step_over()
        self.assertEqual(info.reason, "breakpoint")
        self.assertEqual(info.node_id, 10)
        self.assertEqual(s.depth, 2)

    def test_step_over_and_into_inlined_call(self):
        # step-over the inlined call: lands on print node, t bound.
        s = fresh_session()
        step_n(s, 2)
        s.step_over()   # over add -> node 3 (inlined callsite)
        self.assertEqual(s.pc, 3)
        info = s.step_over()
        self.assertEqual(info.reason, "step-over")
        self.assertEqual(info.node_id, 4)
        self.assertEqual(s.depth, 1)
        self.assertEqual(s.eval("t"), 6)

    def test_step_into_inlined_call_shows_logical_frames(self):
        s = fresh_session()
        step_n(s, 2)
        s.step_over()  # node 3
        info = s.step_into()
        self.assertEqual(info.node_id, 20)
        frames = s.logical_frames()
        self.assertEqual(
            [(f.fn, f.node_id, f.inlined, f.callsite) for f in frames],
            [("main", 3, False, None), ("inc", 20, True, 3)])
        self.assertEqual(s.format_stack(), [
            "#0 main node=3 token=tok.main.call_inc",
            "#1 inc node=20 token=tok.inc.body [inlined @ node 3]",
        ])
        self.assertEqual(s.eval("v + 1"), 6)

    def test_step_out_from_callee(self):
        s = fresh_session()
        step_n(s, 2)
        s.step_into()  # inside add at node 10
        info = s.step_out()
        self.assertEqual(info.reason, "step-out")
        self.assertEqual(info.node_id, 3)
        self.assertEqual(s.depth, 1)
        self.assertEqual(s.eval("r"), 5)

    def test_step_out_from_inlined_frame(self):
        s = fresh_session()
        step_n(s, 2)
        s.step_over()
        s.step_into()  # inside inlined inc at node 20
        self.assertEqual(s.depth, 2)
        info = s.step_out()
        self.assertEqual(info.reason, "step-out")
        self.assertEqual(info.node_id, 4)  # first node after the inline region
        self.assertEqual([f.fn for f in s.logical_frames()], ["main"])
        self.assertEqual(s.eval("t"), 6)

    def test_step_out_at_top_level_finishes(self):
        s = fresh_session()
        info = s.step_out()
        self.assertEqual(info.reason, "finished")
        self.assertEqual(info.value, 6)
        self.assertEqual(s.outputs, ["6"])
        self.assertEqual(s.status, "finished")

    def test_continue_after_finished_is_sticky(self):
        s = fresh_session()
        s.continue_run()
        again = s.continue_run()
        self.assertEqual(again.reason, "finished")
        self.assertEqual(again.value, 6)

    def test_branch_loop_executes(self):
        s = Session(build_loop_graph())
        info = s.continue_run()
        self.assertEqual(info.reason, "finished")
        self.assertEqual(info.value, 3)

    def test_trap_on_div0_node(self):
        g = MirGraph(entry_fn="main")
        g.add(0, "main", "bb0", "binop", "tok.div", 1,
              op="/", dest="q", operands=("1", "0"))
        g.add(1, "main", "bb0", "return", "tok.ret", 2, operands=("q",))
        g.link([(0, 1)])
        g.add_function("main", 0)
        s = Session(g)
        info = s.continue_run()
        self.assertEqual(s.status, "trapped")
        self.assertEqual(info.reason, "trapped")
        self.assertIn("by zero", info.message)

    def test_max_steps_bounds_infinite_loop(self):
        g = build_loop_graph()
        # Force an infinite loop: branch_true unconditional via const true.
        g.nodes[2] = dbg.MirNode(id=2, fn="main", block="bb0", opcode="const",
                                 span=dbg.Span(file="main.nova", line=3,
                                               token="tok.loop.cond"),
                                 dest="c", value=True)
        s = Session(g, max_steps=50)
        info = s.continue_run()
        self.assertEqual(info.reason, "max-steps")


class TestScriptedSession(unittest.TestCase):
    def test_demo_script_transcript(self):
        s = fresh_session()
        lines = s.run_script(dbg.DEMO_SCRIPT)
        text = "\n".join(lines)
        self.assertIn("BREAKPOINT #1 token=tok.add.body status=bound nodes=10", text)
        self.assertIn("STOP reason=breakpoint node=10 fn=add token=tok.add.body depth=2", text)
        self.assertIn("= 5", text)                       # eval a + b inside add
        self.assertIn("STOP reason=step-out node=3", text)
        self.assertIn("#1 inc node=20 token=tok.inc.body [inlined @ node 3]", text)
        self.assertIn("= 6", text)                       # eval v + 1
        self.assertIn("= 12", text)                      # eval t * 2
        self.assertIn("STOP reason=finished depth=0 value=6 output=['6']", text)
        self.assertEqual(s.status, "finished")
        self.assertEqual(s.result, 6)

    def test_script_comments_blanks_and_unknown_commands(self):
        s = fresh_session()
        lines = s.run_script([
            "# a comment",
            "",
            "frobnicate",
            "eval nosuchfn(1)",
            "eval 1 + 2",
            "pc",
            "quit",
            "eval 999",  # after quit: not executed
        ])
        joined = "\n".join(lines)
        self.assertIn("ERROR unknown command 'frobnicate'", joined)
        self.assertIn("EVAL-REJECTED", joined)
        self.assertIn("= 3", joined)
        self.assertIn("pc node=0", joined)
        self.assertNotIn("999", joined)
        self.assertEqual(s.trace, [])  # nothing executed

    def test_script_breakpoint_listing(self):
        s = fresh_session()
        lines = s.run_script(["break tok.main.x", "breakpoints",
                              "disable tok.main.x", "eval x"])
        joined = "\n".join(lines)
        self.assertIn("#1 token=tok.main.x status=bound enabled=True nodes=[0]", joined)
        self.assertIn("enabled=False", joined)
        self.assertIn("EVAL-ERROR unbound name 'x'", joined)  # x not bound yet


class TestCli(unittest.TestCase):
    def _run_cli(self, *args, stdin=None):
        return subprocess.run(
            [sys.executable, str(TOOL), *args],
            capture_output=True, text=True, cwd=ROOT, input=stdin, timeout=30)

    def test_demo_exit0(self):
        r = self._run_cli("--demo")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("STOP reason=breakpoint node=10", r.stdout)
        self.assertIn("value=6", r.stdout)

    def test_dump_graph_json(self):
        r = self._run_cli("--dump-graph")
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = json.loads(r.stdout)
        tokens = {n["span"]["token"] for n in doc["nodes"]}
        self.assertIn("tok.inc.body", tokens)
        self.assertIn("tok.add.body", tokens)
        self.assertEqual({f["name"] for f in doc["functions"]},
                         {"add", "inc", "main"})

    def test_script_file(self):
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "sess.txt"
            script.write_text(
                "break tok.add.body\nrun\neval a + b\nstep-out\ncontinue\n",
                encoding="utf-8")
            r = self._run_cli("--script", str(script))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("= 5", r.stdout)
        self.assertIn("value=6", r.stdout)

    def test_script_missing_file_exit2(self):
        r = self._run_cli("--script", str(ROOT / "tools" / "no-such-script.txt"))
        self.assertEqual(r.returncode, 2)

    def test_hash_chain_of_tool_import_is_stable(self):
        # Guard: the loaded module is exactly the file on disk.
        expect = hashlib.sha256(TOOL.read_bytes()).hexdigest()
        got = hashlib.sha256(Path(dbg.__file__).read_bytes()).hexdigest()
        self.assertEqual(got, expect)


if __name__ == "__main__":
    unittest.main()
