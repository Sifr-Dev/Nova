#!/usr/bin/env python3
"""Bridge: oracle AST (src/oracle) -> debugger MIR-ish step graph.

Lowers the oracle subset (parser/ast_nodes) into ``tools/debugger.py``
``MirGraph`` nodes the debugger ``Session`` can step: const/copy/binop/
unary/call/branch/jump/return/effect(print) nodes linked by
next/call/branch_true/branch_false/jump edges. Every node gets a
line-independent span token (``debugger.token_for`` over file +
normalized source snippet + per-snippet ordinal), so breakpoints bound
by token survive a rebuild that renumbers node ids / moves lines
(``id_offset``/``line_offset`` here simulate that rebuild).

Deviations from the oracle interpreter, by design of the skeleton:
locals are a flat per-frame dict keyed by source names (plus ``%tN``
temps), so shadowing/immutability are not modelled; all calls are
real (non-inlined) calls; unknown callees and arity mismatches are
``LowerError`` at lowering time instead of runtime traps.

Usage:
    python3 tools/debugger_oracle.py [--fib N]   # scripted fib session
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _load_debugger():
    """Reuse an already-loaded ``debugger`` module instance if present,
    so classes are shared with callers (tests load it the same way)."""
    if "debugger" in sys.modules:
        return sys.modules["debugger"]
    tool = ROOT / "tools" / "debugger.py"
    spec = importlib.util.spec_from_file_location("debugger", tool)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["debugger"] = mod
    spec.loader.exec_module(mod)
    return mod


dbg = _load_debugger()

from oracle import ast_nodes as A  # noqa: E402
from oracle.parser import parse as _parse_oracle  # noqa: E402

__all__ = ["LowerError", "dbg", "lower_program", "lower_source",
           "render_expr", "find_tokens", "find_token", "node_by_token",
           "example_source", "demo_transcript", "main"]

_BINOPS = {"+", "-", "*", "/", "%", "==", "!=", "<", "<=", ">", ">=", "&&", "||"}
_TERMINATORS = ("branch", "jump", "return")


class LowerError(Exception):
    """Oracle AST outside the debugger lowering subset."""


# ---------------------------------------------------------------------------
# snippet rendering (span text / comments / line lookup)
# ---------------------------------------------------------------------------

def render_expr(expr) -> str:
    if isinstance(expr, A.IntLit):
        return str(expr.value)
    if isinstance(expr, A.StrLit):
        return f'"{expr.value}"'
    if isinstance(expr, A.BoolLit):
        return "true" if expr.value else "false"
    if isinstance(expr, A.Var):
        return expr.name
    if isinstance(expr, A.Unary):
        return f"{expr.op}{render_expr(expr.operand)}"
    if isinstance(expr, A.Binary):
        return f"{render_expr(expr.left)} {expr.op} {render_expr(expr.right)}"
    if isinstance(expr, A.Call):
        callee = expr.callee.name if isinstance(expr.callee, A.Var) \
            else render_expr(expr.callee)
        return f"{callee}({', '.join(render_expr(a) for a in expr.args)})"
    raise LowerError(f"cannot render expression {type(expr).__name__}")


def _render_stmt_return(value) -> str:
    return "return" if value is None else f"return {render_expr(value)}"


# ---------------------------------------------------------------------------
# lowering
# ---------------------------------------------------------------------------

class _Lowerer:
    def __init__(self, decls, source="", filename="main.nova",
                 id_offset=0, line_offset=0, entry_fn="main"):
        self.decls = decls
        self.filename = filename
        self.id_offset = int(id_offset)
        self.line_offset = int(line_offset)
        self.entry_fn = entry_fn
        self.fn_decls: dict[str, A.FnDecl] = {}
        for d in decls:
            if d.name in self.fn_decls:
                raise LowerError(f"duplicate fn {d.name!r}")
            self.fn_decls[d.name] = d
        if entry_fn not in self.fn_decls:
            raise LowerError(f"no entry fn {entry_fn!r} (oracle requires fn main)")
        self._lines = [" ".join(ln.split()) for ln in source.splitlines()]
        self._token_ordinals: dict[str, int] = {}
        self._fallback_line = len(self._lines)
        self._functions = []          # [{name, params, blocks:[{name,instrs}]}]
        self._term_targets: dict[int, tuple] = {}  # id(node) -> block indices
        self._call_nodes: list = []
        # per-function builder state
        self._fn = ""
        self._blocks: list[dict] = []
        self._cur = 0
        self._temps = 0
        self._loops: list[tuple[int, int]] = []
        self._last_expr_op = None

    # -- spans -------------------------------------------------------------
    def _find_line(self, snippet: str) -> int:
        norm = " ".join(snippet.split())
        for i, ln in enumerate(self._lines, 1):
            if norm and norm in ln:
                return i
        self._fallback_line += 1
        return self._fallback_line

    def _span(self, fn: str, snippet: str):
        key = f"{fn}:{snippet}"
        ordinal = self._token_ordinals.get(key, 0)
        self._token_ordinals[key] = ordinal + 1
        return dbg.Span(file=self.filename,
                        line=self._find_line(snippet) + self.line_offset,
                        col=1,
                        token=dbg.token_for(self.filename, key, ordinal),
                        text=snippet)

    # -- block / node emission ----------------------------------------------
    def _new_block(self) -> int:
        self._blocks.append({"name": f"bb{len(self._blocks)}", "instrs": []})
        return len(self._blocks) - 1

    def _terminated(self) -> bool:
        instrs = self._blocks[self._cur]["instrs"]
        return bool(instrs) and instrs[-1].opcode in _TERMINATORS

    def _emit(self, opcode: str, snippet: str, block_idx=None, **kw):
        idx = self._cur if block_idx is None else block_idx
        node = dbg.MirNode(id=-1, fn=self._fn,
                           block=self._blocks[idx]["name"], opcode=opcode,
                           span=self._span(self._fn, snippet),
                           comment=snippet, **kw)
        self._blocks[idx]["instrs"].append(node)
        return node

    def _fresh(self) -> str:
        s = f"%t{self._temps}"
        self._temps += 1
        return s

    def _jump_to(self, target: int, snippet: str):
        node = self._emit("jump", snippet)
        self._term_targets[id(node)] = (target,)
        return node

    # -- functions / blocks / statements --------------------------------------
    def lower(self) -> "dbg.MirGraph":
        for decl in self.decls:
            self._lower_function(decl)
        return self._flatten()

    def _lower_function(self, decl: A.FnDecl) -> None:
        self._fn = decl.name
        self._blocks = []
        self._loops = []
        self._temps = 0
        self._last_expr_op = None
        self._cur = self._new_block()
        self._lower_block(decl.body)
        if not self._terminated():
            if self._last_expr_op is not None:
                self._emit("return", f"return {self._last_expr_op}",
                           operands=(self._last_expr_op,))
            else:
                self._emit("return", f"implicit return {decl.name}",
                           operands=())
        self._functions.append({"name": decl.name,
                                "params": tuple(decl.params),
                                "blocks": self._blocks})

    def _lower_block(self, block) -> None:
        if block is None:
            return
        for stmt in block.stmts:
            if self._terminated():
                break  # unreachable remainder (mirrors mir/lower)
            self._lower_stmt(stmt)

    def _lower_stmt(self, stmt) -> None:
        self._last_expr_op = None
        if isinstance(stmt, A.Let):
            self._lower_expr(stmt.value, dest_hint=stmt.name)
        elif isinstance(stmt, A.Assign):
            self._lower_expr(stmt.value, dest_hint=stmt.name)
        elif isinstance(stmt, A.ExprStmt):
            self._last_expr_op = self._lower_expr(stmt.expr)
        elif isinstance(stmt, A.Return):
            snippet = _render_stmt_return(stmt.value)
            if stmt.value is None:
                self._emit("return", snippet, operands=())
            else:
                op = self._lower_expr(stmt.value)
                if op is None:  # return print(...); -> unit value
                    self._emit("return", snippet, operands=())
                else:
                    self._emit("return", snippet, operands=(op,))
        elif isinstance(stmt, A.If):
            self._lower_if(stmt)
        elif isinstance(stmt, A.While):
            self._lower_while(stmt)
        elif isinstance(stmt, A.Break):
            if not self._loops:
                raise LowerError("`break` outside a loop")
            self._jump_to(self._loops[-1][1], "break")
        elif isinstance(stmt, A.Continue):
            if not self._loops:
                raise LowerError("`continue` outside a loop")
            self._jump_to(self._loops[-1][0], "continue")
        elif isinstance(stmt, A.BlockStmt):
            self._lower_block(stmt)
        else:
            raise LowerError(f"unsupported statement {type(stmt).__name__}")

    def _lower_if(self, stmt: A.If) -> None:
        cond_op = self._lower_expr(stmt.cond)
        then_bb = self._new_block()
        else_bb = self._new_block() if stmt.else_body is not None else None
        merge = self._new_block()
        branch = self._emit("branch", render_expr(stmt.cond),
                            operands=(cond_op,))
        self._term_targets[id(branch)] = (
            then_bb, else_bb if else_bb is not None else merge)
        self._cur = then_bb
        self._lower_block(stmt.then_body)
        if not self._terminated():
            self._jump_to(merge, "jump merge")
        if else_bb is not None:
            self._cur = else_bb
            if isinstance(stmt.else_body, A.If):
                self._lower_stmt(stmt.else_body)
            else:
                self._lower_block(stmt.else_body)
            if not self._terminated():
                self._jump_to(merge, "jump merge")
        self._cur = merge
        self._last_expr_op = None

    def _lower_while(self, stmt: A.While) -> None:
        header = self._new_block()
        body_bb = self._new_block()
        exit_bb = self._new_block()
        self._jump_to(header, "while header")
        self._cur = header
        cond_op = self._lower_expr(stmt.cond)
        branch = self._emit("branch", render_expr(stmt.cond),
                            operands=(cond_op,))
        self._term_targets[id(branch)] = (body_bb, exit_bb)
        self._cur = body_bb
        self._loops.append((header, exit_bb))
        try:
            self._lower_block(stmt.body)
        finally:
            self._loops.pop()
        if not self._terminated():
            self._jump_to(header, "jump header")
        self._cur = exit_bb
        self._last_expr_op = None

    # -- expressions ---------------------------------------------------------
    def _lower_expr(self, expr, dest_hint=None):
        """Return an operand string (var / literal / temp), or None for a
        hint-less print(...) call (unit result, no operand)."""
        if isinstance(expr, A.IntLit):
            if dest_hint is not None:
                self._emit("const", str(expr.value), dest=dest_hint,
                           value=expr.value)
                return dest_hint
            return str(expr.value)
        if isinstance(expr, A.StrLit):
            if '"' in expr.value or "\\" in expr.value:
                raise LowerError(
                    "string literals with quotes/backslashes are not "
                    "supported by the debugger operand quoting")
            if dest_hint is not None:
                self._emit("const", render_expr(expr), dest=dest_hint,
                           value=expr.value)
                return dest_hint
            return render_expr(expr)
        if isinstance(expr, A.BoolLit):
            if dest_hint is not None:
                self._emit("const", render_expr(expr), dest=dest_hint,
                           value=expr.value)
                return dest_hint
            return render_expr(expr)
        if isinstance(expr, A.Var):
            if dest_hint is None or dest_hint == expr.name:
                return expr.name
            self._emit("copy", render_expr(expr), dest=dest_hint,
                       operands=(expr.name,))
            return dest_hint
        if isinstance(expr, A.Unary):
            operand = self._lower_expr(expr.operand)
            if operand is None:
                raise LowerError("print(...) cannot be used as an operand")
            dest = dest_hint or self._fresh()
            self._emit("unary", render_expr(expr), op=expr.op, dest=dest,
                       operands=(operand,))
            return dest
        if isinstance(expr, A.Binary):
            return self._lower_binary(expr, dest_hint)
        if isinstance(expr, A.Call):
            return self._lower_call(expr, dest_hint)
        raise LowerError(f"unsupported expression {type(expr).__name__}")

    def _lower_binary(self, expr: A.Binary, dest_hint):
        if expr.op in ("&&", "||"):
            return self._lower_andor(expr, dest_hint)
        if expr.op not in _BINOPS:
            raise LowerError(f"unsupported binary op {expr.op!r}")
        left = self._lower_expr(expr.left)
        right = self._lower_expr(expr.right)
        if left is None or right is None:
            raise LowerError("print(...) cannot be used as an operand")
        dest = dest_hint or self._fresh()
        self._emit("binop", render_expr(expr), op=expr.op, dest=dest,
                   operands=(left, right))
        return dest

    def _lower_andor(self, expr: A.Binary, dest_hint):
        # Mutable-result short-circuit (no phi): preset the result, run
        # the RHS only on the non-shortcut branch, then merge.
        left = self._lower_expr(expr.left)
        if left is None:
            raise LowerError("print(...) cannot be a short-circuit operand")
        dest = dest_hint or self._fresh()
        shortcut = False if expr.op == "&&" else True
        self._emit("const", render_expr(expr), dest=dest, value=shortcut)
        rhs_bb = self._new_block()
        merge = self._new_block()
        branch = self._emit("branch", render_expr(expr), operands=(left,))
        self._term_targets[id(branch)] = (
            (rhs_bb, merge) if expr.op == "&&" else (merge, rhs_bb))
        self._cur = rhs_bb
        self._lower_expr(expr.right, dest_hint=dest)
        if not self._terminated():
            self._jump_to(merge, "jump merge")
        self._cur = merge
        return dest

    def _lower_call(self, expr: A.Call, dest_hint):
        if not isinstance(expr.callee, A.Var):
            raise LowerError("only named functions can be called in this subset")
        name = expr.callee.name
        if name == "print" and name not in self.fn_decls:
            if len(expr.args) != 1:
                raise LowerError(f"print takes 1 argument, got {len(expr.args)}")
            arg = self._lower_expr(expr.args[0])
            if arg is None:
                raise LowerError("print(...) cannot be used as an operand")
            self._emit("effect", render_expr(expr), op="print",
                       operands=(arg,))
            if dest_hint is not None:
                self._emit("const", "print result", dest=dest_hint, value=None)
                return dest_hint
            return None
        if name not in self.fn_decls:
            raise LowerError(f"call to unknown function {name!r}")
        params = self.fn_decls[name].params
        if len(expr.args) != len(params):
            raise LowerError(
                f"{name} takes {len(params)} argument(s), got {len(expr.args)}")
        arg_ops = [self._lower_expr(a) for a in expr.args]
        if any(op is None for op in arg_ops):
            raise LowerError("print(...) cannot be used as an operand")
        dest = dest_hint or self._fresh()
        node = self._emit("call", render_expr(expr), dest=dest,
                          operands=tuple(arg_ops), call_target=name)
        self._call_nodes.append(node)
        return dest

    # -- flatten templates to a validated MirGraph -----------------------------
    def _flatten(self) -> "dbg.MirGraph":
        # Normalize: every block ends with a terminator node.
        for fn_tpl in self._functions:
            fn_name = fn_tpl["name"]
            saved_fn, saved_blocks = self._fn, self._blocks
            self._fn, self._blocks = fn_name, fn_tpl["blocks"]
            for idx, block in enumerate(fn_tpl["blocks"]):
                if not block["instrs"]:
                    self._emit("nop", "nop", block_idx=idx)
                    self._emit("return", f"implicit return {fn_name}",
                               block_idx=idx, operands=())
                elif block["instrs"][-1].opcode not in _TERMINATORS:
                    self._emit("return", f"implicit return {fn_name}",
                               block_idx=idx, operands=())
            self._fn, self._blocks = saved_fn, saved_blocks

        graph = dbg.MirGraph(entry_fn=self.entry_fn)
        block_first: dict[tuple[str, int], int] = {}
        fn_entry: dict[str, int] = {}
        next_id = self.id_offset
        for fn_tpl in self._functions:
            for bidx, block in enumerate(fn_tpl["blocks"]):
                for node in block["instrs"]:
                    node.id = next_id
                    next_id += 1
                    graph.add_node(node)
                    block_first.setdefault((fn_tpl["name"], bidx), node.id)
                    fn_entry.setdefault(fn_tpl["name"], node.id)
        for fn_tpl in self._functions:
            for bidx, block in enumerate(fn_tpl["blocks"]):
                instrs = block["instrs"]
                for a, b in zip(instrs, instrs[1:]):
                    graph.add_edge(a.id, b.id, "next")
                last = instrs[-1]
                if last.opcode == "branch":
                    t_bb, f_bb = self._term_targets[id(last)]
                    graph.add_edge(last.id, block_first[(fn_tpl["name"], t_bb)],
                                   "branch_true")
                    graph.add_edge(last.id, block_first[(fn_tpl["name"], f_bb)],
                                   "branch_false")
                elif last.opcode == "jump":
                    (target,) = self._term_targets[id(last)]
                    graph.add_edge(last.id, block_first[(fn_tpl["name"], target)],
                                   "jump")
        for node in self._call_nodes:
            graph.add_edge(node.id, fn_entry[node.call_target], "call")
        for fn_tpl in self._functions:
            graph.add_function(fn_tpl["name"], fn_entry[fn_tpl["name"]],
                               params=fn_tpl["params"])
        graph.check()
        return graph


def lower_program(decls, source: str = "", filename: str = "main.nova",
                  id_offset: int = 0, line_offset: int = 0,
                  entry_fn: str = "main") -> "dbg.MirGraph":
    """Lower oracle ``FnDecl``s to a validated debugger ``MirGraph``."""
    decls = list(decls)
    return _Lowerer(decls, source=source, filename=filename,
                    id_offset=id_offset, line_offset=line_offset,
                    entry_fn=entry_fn).lower()


def lower_source(source: str, filename: str = "main.nova",
                 id_offset: int = 0, line_offset: int = 0,
                 entry_fn: str = "main") -> "dbg.MirGraph":
    """Parse oracle source and lower it to a debugger ``MirGraph``."""
    return lower_program(_parse_oracle(source), source=source,
                         filename=filename, id_offset=id_offset,
                         line_offset=line_offset, entry_fn=entry_fn)


# ---------------------------------------------------------------------------
# node lookup helpers (for breakpoints / scripts)
# ---------------------------------------------------------------------------

def find_tokens(graph, fn=None, opcode=None, contains=None) -> list:
    out = []
    for node in sorted(graph.nodes.values(), key=lambda n: n.id):
        if fn is not None and node.fn != fn:
            continue
        if opcode is not None and node.opcode != opcode:
            continue
        if contains is not None and contains not in node.comment:
            continue
        out.append(node)
    return out


def find_token(graph, fn=None, opcode=None, contains=None) -> str:
    hits = find_tokens(graph, fn=fn, opcode=opcode, contains=contains)
    if len(hits) != 1:
        raise LowerError(
            f"expected exactly one node fn={fn!r} opcode={opcode!r} "
            f"contains={contains!r}, found {len(hits)}")
    return hits[0].token


def node_by_token(graph, token: str):
    ids = graph.nodes_with_token(token)
    if len(ids) != 1:
        raise LowerError(f"token {token!r} binds {len(ids)} nodes, expected 1")
    return graph.node(ids[0])


def example_source(name: str = "fib.nova") -> str:
    return (SRC_DIR / "oracle" / "examples" / name).read_text(encoding="utf-8")


def demo_transcript(fib_n: int = 6) -> list[str]:
    """Scripted debugger session over the oracle fib example (fib(n))."""
    source = example_source("fib.nova").replace("fib(10)", f"fib({fib_n})")
    graph = lower_source(source, filename="fib.nova")
    base_tok = find_token(graph, fn="fib", opcode="return", contains="return n")
    session = dbg.Session(graph)
    lines = session.run_script([
        f"break {base_tok}",
        "run",
        "eval n",
        "stack",
        "step-out",
        "eval n",
        "eval fib(n)",   # read-only eval rejects calls
        "continue",
    ])
    hits = 2  # the two breakpoint stops already in the script transcript
    while session.status == "paused" and hits < 1000:
        info = session.continue_run()
        if info.reason == "breakpoint":
            hits += 1
            lines.append(f"STOP reason=breakpoint node={info.node_id} "
                         f"fn={info.fn} token={info.token} n={session.eval('n')}")
        elif info.reason == "finished":
            lines.append(f"STOP reason=finished output={session.outputs!r}")
            break
        else:
            lines.append(f"STOP reason={info.reason} {info.message}".rstrip())
            break
    return lines


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="debugger_oracle",
        description="Oracle AST -> debugger MIR-ish graph; scripted fib session.")
    p.add_argument("--fib", type=int, default=6,
                   help="argument for the fib example (default: 6)")
    args = p.parse_args(argv)
    for line in demo_transcript(args.fib):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
