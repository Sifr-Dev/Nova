#!/usr/bin/env python3
"""Nova MIR debugger skeleton: step-graph, span-token breakpoints,
logical inline frames, and read-only eval.

This is a *skeleton* model, deliberately self-contained (stdlib only,
no compiler/opt pipeline wired in yet). It defines the shapes a real
MIR debugger needs, plus a tiny executable semantics over them so the
stepping rules can be tested end to end:

  * ``MirGraph`` -- a step graph of MIR-ish nodes (``const``/``copy``/
    ``binop``/``call``/``branch``/``return``/... in the spirit of
    spec/optimizer.md OP-M1) connected by labelled edges
    (``next``, ``branch_true``, ``call``, ``return``,
    ``inline_enter``/``inline_return``, ...).
  * ``Span`` + span tokens -- every node carries a source span whose
    *token* is its stable identity. Breakpoints are stored by token,
    never by node id / address / line, so ``BreakpointManager.rebind``
    re-attaches them after a rebuild that renumbers nodes, moves
    lines, or re-emits MIR (optimizer.OP-M2 renumbering). A token
    with no node is *pending/unbound*; a token inlined at several
    callsites is *ambiguous* (bound to every matching node).
  * Logical inline frames -- an inlined callee is executed inside the
    caller's physical frame, but ``Session.logical_frames()`` reports
    a frame per inline context (with its callsite), and
    step-into/over/out operate on that logical stack.
  * Read-only eval -- ``eval_readonly`` parses a small pure expression
    grammar and evaluates it against a *copy* of the visible locals.
    The expression is statically rejected before evaluation if it
    contains any call, assignment/mutation form, or declaration, so
    even a short-circuited branch cannot smuggle an effect in. The
    caller's environment is never mutated.

Usage:
    python3 tools/debugger.py --demo            # canned scripted session
    python3 tools/debugger.py --script FILE     # one command per line (\"-\" = stdin)
    python3 tools/debugger.py --dump-graph      # demo MIR graph as JSON

Script commands: break <token>, unbreak <token>, enable/disable <token>,
run|continue, step-into, step-over, step-out, eval <expr>, stack,
locals, pc, breakpoints, graph, quit. Lines starting with # are comments.

Exit status: 0 = session ran, 1 = script/graph error, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

I64_MIN = -(2**63)
I64_MAX = 2**63 - 1

__all__ = [
    "DebuggerError", "GraphError", "EvalError", "EvalRejected",
    "Span", "token_for", "InlineContext", "MirNode", "MirEdge",
    "MirFunction", "MirGraph", "Breakpoint", "BreakpointManager",
    "Frame", "LogicalFrame", "StopInfo", "Session",
    "eval_readonly", "build_demo_graph", "run_script", "DEMO_SCRIPT",
    "display", "main",
]


# ---------------------------------------------------------------------------
# errors / display

class DebuggerError(Exception):
    """Base class for debugger-skeleton errors."""


class GraphError(DebuggerError):
    """Malformed MIR step graph."""


class EvalError(DebuggerError):
    """Read-only eval failed (syntax, type, div0, unbound name, ...)."""


class EvalRejected(EvalError):
    """Read-only eval statically rejected the expression.

    Raised for calls, assignments/mutation forms, and declarations --
    anything that could have an effect or write state -- before any
    evaluation happens.
    """


def display(value) -> str:
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    if type(value) is str:
        return value
    if value is None:
        return ""
    return str(value)


def _checked(v: int, what: str = "i64 result") -> int:
    if v < I64_MIN or v > I64_MAX:
        raise EvalError(f"i64 overflow in {what} ({v})")
    return v


# ---------------------------------------------------------------------------
# spans and span tokens

def token_for(file: str, snippet: str, ordinal: int = 0) -> str:
    """Stable span token for a source snippet.

    The token depends on (file, normalized snippet, ordinal) -- *not*
    on line/column or any emitted address -- so a span keeps its
    identity when lines move or MIR is renumbered, which is exactly
    what breakpoint rebinding needs. ``ordinal`` disambiguates
    identical snippets within one file.
    """
    norm = " ".join(snippet.split())
    h = hashlib.sha256(
        f"nova-span-token/v1\0{file}\0{norm}\0{ordinal}".encode()).hexdigest()
    return f"spn:{h[:16]}"


@dataclass(frozen=True)
class Span:
    file: str
    line: int
    col: int = 1
    end_line: int | None = None
    end_col: int | None = None
    token: str | None = None
    text: str = ""  # normalized source snippet the span covers

    def __post_init__(self):
        if self.line < 1 or self.col < 1:
            raise GraphError(f"span line/col must be >= 1, got {self.line}:{self.col}")
        if self.token is None:
            # Derive from file+snippet when available (line-independent);
            # a bare position token is the fallback for position-only spans.
            tok = token_for(self.file, self.text) if self.text \
                else f"pos:{self.file}:{self.line}:{self.col}"
            object.__setattr__(self, "token", tok)

    def to_dict(self) -> dict:
        return {"file": self.file, "line": self.line, "col": self.col,
                "end_line": self.end_line, "end_col": self.end_col,
                "token": self.token, "text": self.text}

    @classmethod
    def from_dict(cls, d: dict) -> "Span":
        return cls(file=d["file"], line=int(d["line"]), col=int(d.get("col", 1)),
                   end_line=d.get("end_line"), end_col=d.get("end_col"),
                   token=d.get("token"), text=d.get("text", ""))


# ---------------------------------------------------------------------------
# MIR step graph

@dataclass(frozen=True)
class InlineContext:
    """One inlining level: ``callee`` inlined at ``callsite_node``."""
    callsite_node: int
    caller: str
    callee: str
    callsite_token: str = ""

    def to_dict(self) -> dict:
        return {"callsite_node": self.callsite_node, "caller": self.caller,
                "callee": self.callee, "callsite_token": self.callsite_token}

    @classmethod
    def from_dict(cls, d: dict) -> "InlineContext":
        return cls(callsite_node=int(d["callsite_node"]), caller=d["caller"],
                   callee=d["callee"], callsite_token=d.get("callsite_token", ""))


@dataclass
class MirNode:
    id: int                      # graph-local id; NOT stable across rebuilds
    fn: str                      # physical function containing the node
    block: str
    opcode: str                  # const/copy/binop/unary/call/branch/jump/return/effect/phi/nop/...
    span: Span
    op: str | None = None        # binop/unary/effect operator, e.g. "+", "print"
    dest: str | None = None      # SSA/local name defined by this node
    operands: tuple = ()         # variable names or literals, per opcode
    value: object = None         # const payload
    call_target: str | None = None
    inlined_call: bool = False   # call node whose body was inlined here
    inline_chain: tuple = ()     # tuple[InlineContext], outermost first
    comment: str = ""

    @property
    def token(self) -> str:
        return self.span.token or ""

    def to_dict(self) -> dict:
        return {"id": self.id, "fn": self.fn, "block": self.block,
                "opcode": self.opcode, "span": self.span.to_dict(),
                "op": self.op, "dest": self.dest,
                "operands": list(self.operands), "value": self.value,
                "call_target": self.call_target,
                "inlined_call": self.inlined_call,
                "inline_chain": [c.to_dict() for c in self.inline_chain],
                "comment": self.comment}

    @classmethod
    def from_dict(cls, d: dict) -> "MirNode":
        return cls(id=int(d["id"]), fn=d["fn"], block=d["block"],
                   opcode=d["opcode"], span=Span.from_dict(d["span"]),
                   op=d.get("op"), dest=d.get("dest"),
                   operands=tuple(d.get("operands", ())),
                   value=d.get("value"), call_target=d.get("call_target"),
                   inlined_call=bool(d.get("inlined_call", False)),
                   inline_chain=tuple(InlineContext.from_dict(c)
                                        for c in d.get("inline_chain", ())),
                   comment=d.get("comment", ""))


@dataclass(frozen=True)
class MirEdge:
    src: int
    dst: int
    kind: str = "next"  # next|fallthrough|jump|branch_true|branch_false|call|return|inline_enter|inline_return

    def to_dict(self) -> dict:
        return {"src": self.src, "dst": self.dst, "kind": self.kind}


@dataclass
class MirFunction:
    name: str
    entry: int
    params: tuple = ()

    def to_dict(self) -> dict:
        return {"name": self.name, "entry": self.entry, "params": list(self.params)}


class MirGraph:
    """Nodes/edges step graph over MIR instructions (OP-M1 shaped)."""

    def __init__(self, entry_fn: str | None = None):
        self.nodes: dict[int, MirNode] = {}
        self.edges: list[MirEdge] = []
        self.functions: dict[str, MirFunction] = {}
        self.entry_fn = entry_fn

    # -- construction ----------------------------------------------------
    def add_function(self, name: str, entry: int, params: Iterable[str] = ()) -> MirFunction:
        if name in self.functions:
            raise GraphError(f"duplicate function {name!r}")
        fn = MirFunction(name=name, entry=int(entry), params=tuple(params))
        self.functions[name] = fn
        fn_entry = self.nodes.get(fn.entry)
        if fn_entry is not None and fn_entry.fn != name and not fn_entry.inline_chain:
            raise GraphError(f"entry node {fn.entry} belongs to {fn_entry.fn!r}, not {name!r}")
        if self.entry_fn is None:
            self.entry_fn = name
        return fn

    def add_node(self, node: MirNode) -> MirNode:
        if node.id in self.nodes:
            raise GraphError(f"duplicate node id {node.id}")
        self.nodes[node.id] = node
        return node

    def add(self, node_id: int, fn: str, block: str, opcode: str,
            token: str, line: int, file: str = "main.nova", **kw) -> MirNode:
        """Convenience builder: node with an explicit span token."""
        span = kw.pop("span", None) or Span(file=file, line=line, token=token)
        return self.add_node(MirNode(id=node_id, fn=fn, block=block,
                                     opcode=opcode, span=span, **kw))

    def add_edge(self, src: int, dst: int, kind: str = "next") -> MirEdge:
        e = MirEdge(src=int(src), dst=int(dst), kind=kind)
        self.edges.append(e)
        return e

    def link(self, pairs) -> None:
        """Add (src, dst[, kind]) edges in order."""
        for p in pairs:
            self.add_edge(p[0], p[1], p[2] if len(p) > 2 else "next")

    # -- queries ---------------------------------------------------------
    def node(self, node_id: int) -> MirNode:
        try:
            return self.nodes[node_id]
        except KeyError:
            raise GraphError(f"no node {node_id}") from None

    def entry_node(self) -> int:
        if self.entry_fn is not None and self.entry_fn in self.functions:
            return self.functions[self.entry_fn].entry
        if self.functions:
            return next(iter(self.functions.values())).entry
        raise GraphError("graph has no entry function")

    def edges_from(self, src: int) -> list[MirEdge]:
        return [e for e in self.edges if e.src == src]

    def edges_to(self, dst: int) -> list[MirEdge]:
        return [e for e in self.edges if e.dst == dst]

    def successors(self, src: int) -> list[int]:
        return [e.dst for e in self.edges_from(src)]

    def edge_target(self, src: int, *kinds: str) -> int | None:
        for kind in kinds:
            for e in self.edges_from(src):
                if e.kind == kind:
                    return e.dst
        return None

    def nodes_with_token(self, token: str) -> list[int]:
        return sorted(n.id for n in self.nodes.values() if n.token == token)

    def logical_path(self, node_id: int) -> list[str]:
        """Function names on the logical stack at a node (static view).

        For an inlined node this expands through its inline chain:
        e.g. ["main", "inc"] even though both live in main's body.
        """
        n = self.node(node_id)
        if not n.inline_chain:
            return [n.fn]
        return [n.inline_chain[0].caller] + [c.callee for c in n.inline_chain]

    # -- validation --------------------------------------------------------
    def validate(self) -> list[str]:
        issues: list[str] = []
        seen_edges: dict[tuple[int, str], int] = {}
        for e in self.edges:
            if e.src not in self.nodes:
                issues.append(f"edge {e.kind} from missing node {e.src}")
            if e.dst not in self.nodes:
                issues.append(f"edge {e.kind} {e.src}->{e.dst}: dst missing")
            key = (e.src, e.kind)
            seen_edges[key] = seen_edges.get(key, 0) + 1
        for (src, kind), count in sorted(seen_edges.items()):
            if count > 1:
                issues.append(f"node {src}: duplicate {kind!r} edge ({count})")
        if not self.functions:
            issues.append("graph has no functions")
        for name, fn in sorted(self.functions.items()):
            if fn.entry not in self.nodes:
                issues.append(f"function {name!r}: entry node {fn.entry} missing")
            if len(set(fn.params)) != len(fn.params):
                issues.append(f"function {name!r}: duplicate params {fn.params}")
        try:
            self.entry_node()
        except GraphError as exc:
            issues.append(str(exc))
        for n in sorted(self.nodes.values(), key=lambda x: x.id):
            if self.functions and n.fn not in self.functions and not n.inline_chain:
                issues.append(f"node {n.id}: fn {n.fn!r} not in graph functions")
            if n.opcode == "call":
                if not n.call_target:
                    issues.append(f"node {n.id}: call without call_target")
                elif n.call_target not in self.functions:
                    issues.append(f"node {n.id}: call target {n.call_target!r} not a graph function")
                if n.inlined_call:
                    first = self.edge_target(n.id, "inline_enter", "call", "next")
                    if first is None:
                        issues.append(f"node {n.id}: inlined call has no inline_enter edge")
                    elif first in self.nodes:
                        chain = self.nodes[first].inline_chain
                        if not chain or chain[-1].callee != n.call_target \
                                or chain[-1].callsite_node != n.id:
                            issues.append(
                                f"node {n.id}: first inlined node {first} inline_chain "
                                f"does not end at this callsite for {n.call_target!r}")
                else:
                    if self.edge_target(n.id, "call") is None and n.call_target in self.functions:
                        issues.append(f"node {n.id}: non-inlined call has no 'call' edge")
            if n.opcode == "branch":
                if self.edge_target(n.id, "branch_true") is None \
                        or self.edge_target(n.id, "branch_false") is None:
                    issues.append(f"node {n.id}: branch needs branch_true and branch_false edges")
            for ctx in n.inline_chain:
                if ctx.callsite_node not in self.nodes:
                    issues.append(f"node {n.id}: inline callsite node {ctx.callsite_node} missing")
        return issues

    def check(self) -> None:
        issues = self.validate()
        if issues:
            raise GraphError("invalid MIR graph: " + "; ".join(issues))

    # -- serialization -----------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "entry_fn": self.entry_fn,
            "functions": [self.functions[k].to_dict() for k in sorted(self.functions)],
            "nodes": [self.nodes[k].to_dict() for k in sorted(self.nodes)],
            "edges": [e.to_dict() for e in self.edges],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "MirGraph":
        g = cls(entry_fn=d.get("entry_fn"))
        for nd in d.get("nodes", []):
            g.add_node(MirNode.from_dict(nd))
        for fd in d.get("functions", []):
            g.functions[fd["name"]] = MirFunction(
                name=fd["name"], entry=int(fd["entry"]), params=tuple(fd.get("params", ())))
        for ed in d.get("edges", []):
            g.add_edge(int(ed["src"]), int(ed["dst"]), ed.get("kind", "next"))
        return g


# ---------------------------------------------------------------------------
# breakpoints keyed by span token

@dataclass
class Breakpoint:
    id: int
    token: str
    enabled: bool = True
    bound_nodes: list = field(default_factory=list)  # node ids in current graph
    status: str = "pending"  # pending|bound|ambiguous|unbound

    def to_dict(self) -> dict:
        return {"id": self.id, "token": self.token, "enabled": self.enabled,
                "bound_nodes": list(self.bound_nodes), "status": self.status}


class BreakpointManager:
    """Breakpoints stored by span token; (re)bound against a graph.

    Binding is purely token-based: node ids, lines, and addresses may
    all change across a rebuild (recompile / re-optimize) and the
    breakpoint follows its token. Multiple nodes sharing a token
    (e.g. one source span inlined at two callsites) bind to all of
    them and report status ``ambiguous``.
    """

    def __init__(self):
        self._next_id = 1
        self.by_token: dict[str, Breakpoint] = {}
        self.graph: MirGraph | None = None

    def add(self, token: str | None = None, span: Span | None = None) -> Breakpoint:
        tok = token or (span.token if span else None)
        if not tok:
            raise DebuggerError("breakpoint needs a span token (or span)")
        if tok in self.by_token:
            return self.by_token[tok]
        bp = Breakpoint(id=self._next_id, token=tok)
        self._next_id += 1
        self.by_token[tok] = bp
        if self.graph is not None:
            self._bind_one(bp, self.graph)
        return bp

    def remove(self, token: str) -> bool:
        return self.by_token.pop(token, None) is not None

    def set_enabled(self, token: str, enabled: bool) -> Breakpoint:
        bp = self._get(token)
        bp.enabled = bool(enabled)
        return bp

    def _get(self, token: str) -> Breakpoint:
        try:
            return self.by_token[token]
        except KeyError:
            raise DebuggerError(f"no breakpoint for token {token!r}") from None

    def _bind_one(self, bp: Breakpoint, graph: MirGraph) -> Breakpoint:
        nodes = graph.nodes_with_token(bp.token)
        bp.bound_nodes = nodes
        bp.status = "unbound" if not nodes else ("ambiguous" if len(nodes) > 1 else "bound")
        return bp

    def bind(self, graph: MirGraph) -> dict:
        """(Re)bind every breakpoint against ``graph``; return a report."""
        self.graph = graph
        report = {}
        for tok in sorted(self.by_token):
            bp = self._bind_one(self.by_token[tok], graph)
            report[tok] = {"id": bp.id, "status": bp.status,
                           "nodes": list(bp.bound_nodes), "enabled": bp.enabled}
        return report

    # Backwards-friendly alias: rebinding after a rebuild is a bind().
    def rebind(self, graph: MirGraph | None = None) -> dict:
        return self.bind(graph or self.graph) if (graph or self.graph) is not None \
            else {tok: {"id": bp.id, "status": bp.status, "nodes": [],
                        "enabled": bp.enabled}
                  for tok, bp in sorted(self.by_token.items())}

    def hit_at(self, graph: MirGraph, node_id: int) -> Breakpoint | None:
        node = graph.nodes.get(node_id)
        if node is None:
            return None
        bp = self.by_token.get(node.token)
        if bp is not None and bp.enabled and node_id in bp.bound_nodes:
            return bp
        return None

    def list(self) -> list[Breakpoint]:
        return [self.by_token[k] for k in sorted(self.by_token,
                                                  key=lambda t: self.by_token[t].id)]

    def to_dict(self) -> list:
        return [bp.to_dict() for bp in self.list()]


# ---------------------------------------------------------------------------
# read-only expression eval
#
# Grammar (pure expressions only). Anything effectful is rejected
# statically, before evaluation:
#   expr    := or_expr (assignment_op ...)        -> EvalRejected
#   or      := and ("||" and)*
#   and     := cmp ("&&" cmp)*
#   cmp     := add (("=="|"!="|"<"|"<="|">"|">=") add)*
#   add     := mul (("+"|"-") mul)*
#   mul     := unary (("*"|"/"|"%") unary)*
#   unary   := ("!"|"-") unary | postfix
#   postfix := primary ("." postfix / "[" ... / "++" ...) -> EvalRejected
#   primary := int | string | true | false | ident | "(" expr ")"
#              | ident "(" args ")"                    -> parsed, then rejected
#              | "let" / "++" ...                       -> EvalRejected

@dataclass
class _Tok:
    kind: str  # NUM|STR|IDENT|OP|EOF
    text: str


@dataclass
class _Lit:
    value: object


@dataclass
class _Var:
    name: str


@dataclass
class _Unary:
    op: str
    operand: object


@dataclass
class _Binary:
    op: str
    left: object
    right: object


@dataclass
class _CallExpr:
    callee: object
    args: list


_MULTI_OPS = ["&&", "||", "==", "!=", "<=", ">=", "+=", "-=", "++", "--"]
_SINGLE_OPS = set("+-*/%<>!=(),[]{};..")
_ASSIGN_OPS = {"=", "+=", "-="}


def _lex_expr(src: str) -> list[_Tok]:
    toks: list[_Tok] = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c.isspace():
            i += 1
            continue
        if c.isdigit():
            j = i
            while j < n and src[j].isdigit():
                j += 1
            toks.append(_Tok("NUM", src[i:j]))
            i = j
            continue
        if c == '"':
            j = i + 1
            buf: list[str] = []
            while j < n and src[j] != '"':
                if src[j] == "\\" and j + 1 < n:
                    esc = src[j + 1]
                    buf.append({"n": "\n", "t": "\t", "\\": "\\", '"': '"'}.get(esc, esc))
                    j += 2
                else:
                    buf.append(src[j])
                    j += 1
            if j >= n:
                raise EvalError(f"unterminated string in {src!r}")
            toks.append(_Tok("STR", "".join(buf)))
            i = j + 1
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            toks.append(_Tok("IDENT", src[i:j]))
            i = j
            continue
        matched = False
        for op in _MULTI_OPS:
            if src.startswith(op, i):
                toks.append(_Tok("OP", op))
                i += len(op)
                matched = True
                break
        if matched:
            continue
        if c in _SINGLE_OPS:
            toks.append(_Tok("OP", c))
            i += 1
            continue
        raise EvalRejected(f"unsupported character {c!r} in read-only expression")
    toks.append(_Tok("EOF", ""))
    return toks


class _ExprParser:
    def __init__(self, toks: list[_Tok]):
        self.toks = toks
        self.pos = 0

    def peek(self) -> _Tok:
        return self.toks[self.pos]

    def next(self) -> _Tok:
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def at_op(self, *ops: str) -> bool:
        t = self.peek()
        return t.kind == "OP" and t.text in ops

    def expect_op(self, op: str, what: str = ""):
        if not self.at_op(op):
            got = self.peek().text or "end of expression"
            raise EvalError(f"expected {op!r} {what}got {got!r}".replace("  ", " "))
        self.next()

    def parse(self):
        node = self.parse_expr()
        if self.peek().kind != "EOF":
            if self.peek().text in _ASSIGN_OPS:
                raise EvalRejected("assignment is mutation; read-only eval rejects it")
            raise EvalError(f"unexpected trailing token {self.peek().text!r}")
        return node

    def parse_expr(self):
        node = self.parse_or()
        if self.at_op(*_ASSIGN_OPS):
            raise EvalRejected("assignment is mutation; read-only eval rejects it")
        return node

    def _binary_level(self, sub, ops):
        node = sub()
        while self.at_op(*ops):
            op = self.next().text
            node = _Binary(op, node, sub())
        return node

    def parse_or(self):
        return self._binary_level(self.parse_and, ("||",))

    def parse_and(self):
        return self._binary_level(self.parse_cmp, ("&&",))

    def parse_cmp(self):
        return self._binary_level(self.parse_add, ("==", "!=", "<", "<=", ">", ">="))

    def parse_add(self):
        return self._binary_level(self.parse_mul, ("+", "-"))

    def parse_mul(self):
        return self._binary_level(self.parse_unary, ("*", "/", "%"))

    def parse_unary(self):
        if self.at_op("++", "--"):
            raise EvalRejected("++/-- is mutation; read-only eval rejects it")
        if self.at_op("!", "-"):
            op = self.next().text
            return _Unary(op, self.parse_unary())
        return self.parse_postfix()

    def parse_postfix(self):
        node = self.parse_primary()
        while True:
            if self.at_op(".", "[", "++", "--"):
                bad = self.next().text
                raise EvalRejected(
                    f"{bad!r} (index/field/mutation) is rejected in read-only eval")
            if self.at_op("("):
                self.next()
                args = []
                if not self.at_op(")"):
                    args.append(self.parse_expr())
                    while self.at_op(","):
                        self.next()
                        args.append(self.parse_expr())
                self.expect_op(")", "to close call arguments ")
                node = _CallExpr(node, args)
                continue
            return node

    def parse_primary(self):
        t = self.next()
        if t.kind == "NUM":
            v = int(t.text)
            if v > I64_MAX:
                raise EvalError(f"integer literal {v} overflows i64")
            return _Lit(v)
        if t.kind == "STR":
            return _Lit(t.text)
        if t.kind == "IDENT":
            if t.text == "true":
                return _Lit(True)
            if t.text == "false":
                return _Lit(False)
            if t.text in ("let", "var"):
                raise EvalRejected(f"{t.text!r} is a declaration/mutation; "
                                   "read-only eval rejects it")
            return _Var(t.text)
        if t.kind == "OP" and t.text == "(":
            node = self.parse_expr()
            self.expect_op(")", "to close parenthesised expression ")
            return node
        if t.kind == "OP" and t.text in (".", "["):
            raise EvalRejected(f"{t.text!r} (index/field access) is rejected "
                               "in read-only eval")
        got = t.text or "end of expression"
        raise EvalError(f"unexpected token {got!r}")


def _reject_effects(node) -> None:
    """Static walk: no call (or nested effect form) survives, even on a
    short-circuited side. Defence in depth: the parser already raises
    on mutation forms; this walk owns the call rejection."""
    if isinstance(node, _CallExpr):
        callee = node.callee.name if isinstance(node.callee, _Var) else "expression"
        raise EvalRejected(
            f"call to {callee!r} is rejected: read-only eval allows no calls/effects")
    if isinstance(node, _Unary):
        _reject_effects(node.operand)
    elif isinstance(node, _Binary):
        _reject_effects(node.left)
        _reject_effects(node.right)


def _is_int(v) -> bool:
    return type(v) is int


def _require_bool(v, what: str) -> bool:
    if type(v) is not bool:
        raise EvalError(f"{what} must be bool, got {type(v).__name__}")
    return v


def _trunc_divmod(left: int, right: int):
    q = abs(left) // abs(right)
    if (left < 0) != (right < 0):
        q = -q
    return q, left - q * right


def _apply_binary(op: str, left, right):
    """Pure binary semantics shared by read-only eval and MIR binop nodes.
    Raises EvalError on type errors / div0 / overflow (trap surface)."""
    if op in ("==", "!="):
        if type(left) is not type(right) and not (left is None and right is None):
            raise EvalError(f"cannot compare {type(left).__name__} with "
                            f"{type(right).__name__} using {op!r}")
        return (left == right) if op == "==" else (left != right)
    if op in ("<", "<=", ">", ">="):
        if not ((_is_int(left) and _is_int(right))
                or (type(left) is str and type(right) is str)):
            raise EvalError(f"{op!r} needs two ints or two strings")
        return {"<": left < right, "<=": left <= right,
                ">": left > right, ">=": left >= right}[op]
    if op == "+" and type(left) is str and type(right) is str:
        return left + right
    if not (_is_int(left) and _is_int(right)):
        raise EvalError(f"{op!r} needs int operands, got "
                        f"{type(left).__name__} and {type(right).__name__}")
    if op == "+":
        return _checked(left + right, "addition")
    if op == "-":
        return _checked(left - right, "subtraction")
    if op == "*":
        return _checked(left * right, "multiplication")
    if op in ("/", "%"):
        if right == 0:
            raise EvalError(f"integer {'/' if op == '/' else '%'} by zero")
        if left == I64_MIN and right == -1:
            raise EvalError("i64 min / -1 overflows")
        q, r = _trunc_divmod(left, right)
        return q if op == "/" else r
    raise EvalError(f"unknown operator {op!r}")


def _eval_pure(node, env: Mapping):
    if isinstance(node, _Lit):
        return node.value
    if isinstance(node, _Var):
        if node.name not in env:
            raise EvalError(f"unbound name {node.name!r} in read-only eval")
        return env[node.name]
    if isinstance(node, _Unary):
        v = _eval_pure(node.operand, env)
        if node.op == "!":
            return not _require_bool(v, "operand of '!'")
        if not _is_int(v):
            raise EvalError(f"operand of unary '-' must be int, got {type(v).__name__}")
        return _checked(-v, "negation")
    if isinstance(node, _Binary):
        if node.op == "&&":
            left = _require_bool(_eval_pure(node.left, env), "operand of '&&'")
            if not left:
                return False
            return _require_bool(_eval_pure(node.right, env), "operand of '&&'")
        if node.op == "||":
            left = _require_bool(_eval_pure(node.left, env), "operand of '||'")
            if left:
                return True
            return _require_bool(_eval_pure(node.right, env), "operand of '||'")
        return _apply_binary(node.op, _eval_pure(node.left, env),
                             _eval_pure(node.right, env))
    # _CallExpr cannot reach here: _reject_effects ran first.
    raise EvalRejected("calls are rejected in read-only eval")


def eval_readonly(expr: str, env: Mapping) -> object:
    """Evaluate a pure expression against a snapshot of ``env``.

    Rejects (EvalRejected, before any evaluation): function calls of
    any form, assignments (``=``, ``+=``, ...), ``++``/``--``, index
    and field access, and ``let``/``var`` declarations. Never mutates
    ``env`` (it is copied up front) and never calls user code.
    Raises EvalError for syntax/type/div0/unbound/overflow failures.
    """
    if not isinstance(expr, str) or not expr.strip():
        raise EvalError("empty expression")
    snapshot = dict(env)
    ast = _ExprParser(_lex_expr(expr)).parse()
    _reject_effects(ast)
    return _eval_pure(ast, snapshot)


# ---------------------------------------------------------------------------
# session: logical frames + stepping

@dataclass
class Frame:
    fn: str
    pc: int
    locals: dict = field(default_factory=dict)
    return_to: int | None = None     # node to resume in caller (None = top)
    callsite: int | None = None      # call node that pushed this frame
    call_dest: str | None = None     # caller local receiving the result
    inlined: bool = False            # logical-only frame (no physical frame)

    def to_dict(self) -> dict:
        return {"fn": self.fn, "pc": self.pc, "locals": dict(self.locals),
                "return_to": self.return_to, "callsite": self.callsite,
                "call_dest": self.call_dest, "inlined": self.inlined}


@dataclass(frozen=True)
class LogicalFrame:
    fn: str
    node_id: int
    token: str
    inlined: bool = False
    callsite: int | None = None

    def to_dict(self) -> dict:
        return {"fn": self.fn, "node_id": self.node_id, "token": self.token,
                "inlined": self.inlined, "callsite": self.callsite}


@dataclass
class StopInfo:
    reason: str  # entry|step-into|step-over|step-out|breakpoint|finished|trapped|max-steps
    node_id: int | None = None
    fn: str | None = None
    token: str | None = None
    depth: int = 0
    message: str = ""
    value: object = None

    def to_dict(self) -> dict:
        return {"reason": self.reason, "node_id": self.node_id, "fn": self.fn,
                "token": self.token, "depth": self.depth,
                "message": self.message, "value": self.value}


class _Trap(Exception):
    """Internal: node executed a trap (div0/overflow/unbound/unknown op)."""


_INT_TOKEN = re.compile(r"^-?\d+$")


class Session:
    """A paused-at-entry debugging session over a ``MirGraph``.

    The session stack is the *logical* stack: non-inlined calls and
    inlined regions both push frames (inlined ones flagged
    ``inlined=True``). Step-into executes one node; step-over runs a
    call to its resume node (stopping early on a breakpoint inside);
    step-out runs until the logical depth drops below the start
    depth. Breakpoints encountered en route during over/out/continue
    pause *before* the breakpoint node executes.
    """

    def __init__(self, graph: MirGraph, breakpoints: BreakpointManager | None = None,
                 max_steps: int = 10_000):
        graph.check()
        self.graph = graph
        self.breakpoints = breakpoints or BreakpointManager()
        self.breakpoints.bind(graph)
        self.max_steps = max_steps
        self.outputs: list[str] = []
        self.trace: list[int] = []     # node ids actually executed, in order
        self.status = "paused"         # paused|finished|trapped
        self.result = None
        self.trap_message = ""
        self.last_stop: StopInfo | None = None
        self._bp_stop_pc: int | None = None  # node we are parked on (bp hit)
        self._reset()

    # -- lifecycle ---------------------------------------------------------
    def _reset(self) -> None:
        entry_fn = self.graph.entry_fn or next(iter(self.graph.functions))
        entry = self.graph.functions[entry_fn].entry
        self.stack: list[Frame] = [Frame(fn=entry_fn, pc=entry)]
        self.status = "paused"
        self.result = None
        self.trap_message = ""
        self._bp_stop_pc = None
        self.last_stop = self._stop("entry")

    def set_graph(self, graph: MirGraph) -> dict:
        """Swap in a rebuilt graph and rebind breakpoints by span token.

        Execution restarts at the new entry (this skeleton does not
        try to migrate a mid-execution pc across a rebuild); the
        breakpoint *token* set is preserved and rebound.
        """
        graph.check()
        self.graph = graph
        report = self.breakpoints.bind(graph)
        self.outputs = []
        self.trace = []
        self._reset()
        return report

    def rebind(self) -> dict:
        return self.breakpoints.bind(self.graph)

    # -- introspection -------------------------------------------------------
    @property
    def pc(self) -> int | None:
        return self.stack[-1].pc if self.stack else None

    def current_node(self) -> MirNode | None:
        pc = self.pc
        return self.graph.nodes.get(pc) if pc is not None else None

    @property
    def depth(self) -> int:
        return len(self.stack)

    def logical_frames(self) -> list[LogicalFrame]:
        out: list[LogicalFrame] = []
        for fr in self.stack:
            node = self.graph.nodes[fr.pc]
            out.append(LogicalFrame(fn=fr.fn, node_id=fr.pc, token=node.token,
                                    inlined=fr.inlined, callsite=fr.callsite))
        return out

    def format_stack(self) -> list[str]:
        lines = []
        for i, lf in enumerate(self.logical_frames()):
            tag = f" [inlined @ node {lf.callsite}]" if lf.inlined else ""
            lines.append(f"#{i} {lf.fn} node={lf.node_id} token={lf.token}{tag}")
        return lines

    def visible_env(self) -> dict:
        """Innermost-first flattened locals (inner frames shadow outer)."""
        env: dict = {}
        for fr in self.stack:  # outermost first, inner overwrites
            env.update(fr.locals)
        return env

    def _stop(self, reason: str, message: str = "") -> StopInfo:
        node = self.current_node()
        info = StopInfo(reason=reason,
                        node_id=node.id if node else None,
                        fn=node.fn if node else None,
                        token=node.token if node else None,
                        depth=len(self.stack), message=message)
        if reason == "finished":
            info.value = self.result
        self.last_stop = info
        return info

    # -- read-only eval in the current scope ---------------------------------
    def eval(self, expr: str):
        """Read-only eval against visible locals (see ``eval_readonly``)."""
        return eval_readonly(expr, self.visible_env())

    # convenience pass-throughs
    def set_breakpoint(self, token: str) -> Breakpoint:
        return self.breakpoints.add(token=token)

    def clear_breakpoint(self, token: str) -> bool:
        return self.breakpoints.remove(token)

    # -- operand resolution --------------------------------------------------
    def _operand(self, token, what: str = "operand"):
        if token is None:
            raise _Trap(f"missing {what}")
        if isinstance(token, (int, bool)):
            return token
        s = str(token)
        name = s[1:] if s.startswith("%") else s
        for fr in reversed(self.stack):
            if name in fr.locals:
                return fr.locals[name]
            if s in fr.locals:
                return fr.locals[s]
        if _INT_TOKEN.match(s):
            return _checked(int(s), "literal")
        if s == "true":
            return True
        if s == "false":
            return False
        if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
            return s[1:-1]
        raise _Trap(f"unbound {what} {s!r}")

    # -- one-node execution ----------------------------------------------------
    def _execute_one(self) -> None:
        frame = self.stack[-1]
        node = self.graph.node(frame.pc)
        self.trace.append(node.id)
        self._bp_stop_pc = None
        try:
            self._exec_node(node, frame)
        except _Trap as exc:
            self.status = "trapped"
            self.trap_message = f"node {node.id} ({node.opcode}): {exc}"
            self.last_stop = self._stop("trapped", self.trap_message)
        except EvalError as exc:
            self.status = "trapped"
            self.trap_message = f"node {node.id} ({node.opcode}): {exc}"
            self.last_stop = self._stop("trapped", self.trap_message)

    def _exec_node(self, node: MirNode, frame: Frame) -> None:
        op = node.opcode
        if op == "return":
            value = self._operand(node.operands[0], "return value") \
                if node.operands else None
            popped = self.stack.pop()
            if not self.stack:
                self.status = "finished"
                self.result = value
                self.last_stop = self._stop("finished")
                return
            caller = self.stack[-1]
            if popped.return_to is None:
                raise _Trap("return with no resume node in caller")
            if popped.call_dest:
                caller.locals[popped.call_dest] = value
            caller.pc = popped.return_to
            return
        if op == "call":
            self._exec_call(node, frame)
            return
        if op == "branch":
            if not node.operands:
                raise _Trap("branch without condition operand")
            cond = self._operand(node.operands[0], "branch condition")
            if type(cond) is not bool:
                raise _Trap(f"branch condition must be bool, got {type(cond).__name__}")
            kind = "branch_true" if cond else "branch_false"
            nxt = self.graph.edge_target(node.id, kind)
            if nxt is None:
                raise _Trap(f"branch {kind} edge missing")
            frame.pc = nxt
            return
        if op == "jump":
            nxt = self.graph.edge_target(node.id, "jump", "next", "fallthrough")
            if nxt is None:
                raise _Trap("jump without successor")
            frame.pc = nxt
            return

        value = None
        if op == "const":
            value = node.value
            if value is None and node.operands:
                value = self._operand(node.operands[0], "const operand")
        elif op == "copy":
            value = self._operand(node.operands[0]) if node.operands else None
        elif op == "binop":
            if len(node.operands) < 2 or not node.op:
                raise _Trap("binop needs op and two operands")
            value = _apply_binary(node.op, self._operand(node.operands[0]),
                                  self._operand(node.operands[1]))
        elif op == "unary":
            if not node.operands or not node.op:
                raise _Trap("unary needs op and one operand")
            v = self._operand(node.operands[0])
            if node.op == "!":
                if type(v) is not bool:
                    raise _Trap("operand of '!' must be bool")
                value = not v
            elif node.op == "-":
                if type(v) is not int:
                    raise _Trap("operand of unary '-' must be int")
                value = _checked(-v, "negation")
            else:
                raise _Trap(f"unknown unary op {node.op!r}")
        elif op == "cast":
            value = self._operand(node.operands[0]) if node.operands else None
        elif op == "phi":
            # Skeleton phi: first resolvable operand wins (a real MIR
            # debugger would need predecessor-edge identity here).
            value = None
            for operand in node.operands:
                try:
                    value = self._operand(operand)
                    break
                except _Trap:
                    continue
            else:
                raise _Trap("phi with no resolvable operand")
        elif op == "effect":
            if node.op == "print":
                v = self._operand(node.operands[0]) if node.operands else None
                self.outputs.append(display(v))
            else:
                raise _Trap(f"effect op {node.op!r} not interpreted by skeleton")
        elif op in ("nop", "enter", "scope-enter", "scope-exit"):
            value = None
        elif op in ("load", "store"):
            raise _Trap(f"{op} is not interpreted by this debugger skeleton")
        else:
            raise _Trap(f"unknown opcode {op!r}")

        if node.dest:
            frame.locals[node.dest] = value
        nxt = self.graph.edge_target(node.id, "next", "fallthrough", "jump")
        if nxt is None:
            raise _Trap(f"node {node.id} ({op}) fell off the graph (no successor)")
        frame.pc = nxt

    def _exec_call(self, node: MirNode, frame: Frame) -> None:
        target = node.call_target
        if target not in self.graph.functions:
            raise _Trap(f"call to unknown function {target!r}")
        fn = self.graph.functions[target]
        args = [self._operand(o, "call argument") for o in node.operands]
        if len(args) != len(fn.params):
            raise _Trap(f"{target} takes {len(fn.params)} argument(s), got {len(args)}")
        new_locals = dict(zip(fn.params, args))
        if node.inlined_call:
            first = self.graph.edge_target(node.id, "inline_enter", "call", "next")
            resume = self.graph.edge_target(node.id, "inline_return", "return", "next")
            if first is None:
                raise _Trap("inlined call without inline_enter edge")
            self.stack.append(Frame(fn=target, pc=first, locals=new_locals,
                                    return_to=resume, callsite=node.id,
                                    call_dest=node.dest, inlined=True))
        else:
            first = self.graph.edge_target(node.id, "call") or fn.entry
            resume = self.graph.edge_target(node.id, "return", "next", "fallthrough")
            if resume is None:
                raise _Trap("non-inlined call without return/resume edge")
            self.stack.append(Frame(fn=target, pc=first, locals=new_locals,
                                    return_to=resume, callsite=node.id,
                                    call_dest=node.dest, inlined=False))

    # -- stepping drivers ------------------------------------------------------
    def _bp_hit_here(self) -> Breakpoint | None:
        pc = self.pc
        if pc is None or pc == self._bp_stop_pc:
            return None
        return self.breakpoints.hit_at(self.graph, pc)

    def _park_on_breakpoint(self, bp: Breakpoint) -> StopInfo:
        self._bp_stop_pc = self.pc
        return self._stop("breakpoint", f"breakpoint #{bp.id} token={bp.token}")

    def step_into(self) -> StopInfo:
        """Execute exactly one node (into a callee / inlined body)."""
        if self.status != "paused":
            return self.last_stop or self._stop(self.status)
        self._execute_one()
        if self.status != "paused":
            return self.last_stop
        bp = self.breakpoints.hit_at(self.graph, self.pc) \
            if self.pc is not None else None
        if bp is not None:
            return self._park_on_breakpoint(bp)
        return self._stop("step-into")

    def step_over(self) -> StopInfo:
        """Run over a call to its resume node; single-step otherwise.

        Breakpoints inside the callee still stop the step-over.
        """
        if self.status != "paused":
            return self.last_stop or self._stop(self.status)
        node = self.current_node()
        if node is None or node.opcode != "call":
            info = self.step_into()
            if info.reason == "step-into":
                info.reason = "step-over"
                self.last_stop = info
            return info
        start_depth = len(self.stack)
        start_frame = self.stack[-1]
        executed = 0
        while self.status == "paused":
            if executed >= self.max_steps:
                return self._stop("max-steps", f"step-over exceeded {self.max_steps} steps")
            if executed > 0:
                bp = self._bp_hit_here()
                if bp is not None:
                    return self._park_on_breakpoint(bp)
                if len(self.stack) <= start_depth and self.stack \
                        and self.stack[-1] is start_frame:
                    return self._stop("step-over")
            self._execute_one()
            executed += 1
        return self.last_stop

    def step_out(self) -> StopInfo:
        """Run until the logical depth drops below the current depth
        (or the program finishes / a breakpoint fires)."""
        if self.status != "paused":
            return self.last_stop or self._stop(self.status)
        start_depth = len(self.stack)
        executed = 0
        while self.status == "paused":
            if executed >= self.max_steps:
                return self._stop("max-steps", f"step-out exceeded {self.max_steps} steps")
            if executed > 0:
                if len(self.stack) < start_depth:
                    return self._stop("step-out")
                bp = self._bp_hit_here()
                if bp is not None:
                    return self._park_on_breakpoint(bp)
            self._execute_one()
            executed += 1
        return self.last_stop

    def continue_run(self) -> StopInfo:
        """Run until a breakpoint, finish, trap, or the step budget."""
        if self.status != "paused":
            return self.last_stop or self._stop(self.status)
        executed = 0
        while self.status == "paused":
            if executed >= self.max_steps:
                return self._stop("max-steps",
                                  f"continue exceeded {self.max_steps} steps")
            bp = self._bp_hit_here()
            if bp is not None:
                return self._park_on_breakpoint(bp)
            self._execute_one()
            executed += 1
        return self.last_stop

    # ``run`` alias reads better in scripts/tests.
    def run(self) -> StopInfo:
        return self.continue_run()

    # -- scripted sessions -----------------------------------------------------
    def run_script(self, lines: Iterable[str]) -> list[str]:
        return run_script(self, lines)


# ---------------------------------------------------------------------------
# demo graph + scripted session runner

def build_demo_graph(id_offset: int = 0, line_offset: int = 0) -> MirGraph:
    """The demo program used by --demo and the tests:

        main:  x=2; y=3; r = add(x, y)      (real call)
               t = inc(r)                   (inc *inlined* here)
               print(t); return t
        add(a, b):  s = a + b; return s
        inc(v)   :  u = v + 1; return u    (body present inline in main)

    ``id_offset``/``line_offset`` simulate a rebuild/re-optimization
    that renumbers every node and moves every line while keeping
    span tokens -- the rebind-by-token scenario.
    """
    def nid(n: int) -> int:
        return n + id_offset

    def line(n: int) -> int:
        return n + line_offset

    inc_ctx = InlineContext(callsite_node=nid(3), caller="main", callee="inc",
                            callsite_token="tok.main.call_inc")
    g = MirGraph(entry_fn="main")
    # main
    g.add(nid(0), "main", "bb0", "const", "tok.main.x", line(10),
          dest="x", value=2)
    g.add(nid(1), "main", "bb0", "const", "tok.main.y", line(11),
          dest="y", value=3)
    g.add(nid(2), "main", "bb0", "call", "tok.main.call_add", line(12),
          dest="r", operands=("x", "y"), call_target="add")
    g.add(nid(3), "main", "bb0", "call", "tok.main.call_inc", line(13),
          dest="t", operands=("r",), call_target="inc", inlined_call=True)
    # inc body, inlined into main (physical fn main, logical fn inc)
    g.add(nid(20), "main", "bb0", "binop", "tok.inc.body", line(30),
          op="+", dest="u", operands=("v", "1"), inline_chain=(inc_ctx,))
    g.add(nid(21), "main", "bb0", "return", "tok.inc.return", line(31),
          operands=("u",), inline_chain=(inc_ctx,))
    g.add(nid(4), "main", "bb0", "effect", "tok.main.print", line(14),
          op="print", operands=("t",))
    g.add(nid(5), "main", "bb0", "return", "tok.main.return", line(15),
          operands=("t",))
    # add body (non-inlined)
    g.add(nid(10), "add", "bb0", "binop", "tok.add.body", line(20),
          op="+", dest="s", operands=("a", "b"))
    g.add(nid(11), "add", "bb0", "return", "tok.add.return", line(21),
          operands=("s",))
    g.link([
        (nid(0), nid(1), "next"),
        (nid(1), nid(2), "next"),
        (nid(2), nid(10), "call"),
        (nid(2), nid(3), "return"),
        (nid(3), nid(20), "inline_enter"),
        (nid(3), nid(4), "inline_return"),
        (nid(20), nid(21), "next"),
        (nid(21), nid(4), "inline_return"),
        (nid(4), nid(5), "next"),
        (nid(10), nid(11), "next"),
        (nid(11), nid(3), "return"),
    ])
    g.add_function("main", nid(0))
    g.add_function("add", nid(10), params=("a", "b"))
    g.add_function("inc", nid(20), params=("v",))
    return g


DEMO_SCRIPT = [
    "break tok.add.body",
    "run",
    "eval a + b",
    "step-out",
    "eval r",
    "step-into",
    "stack",
    "eval v + 1",
    "step-over",
    "step-out",
    "eval t * 2",
    "continue",
]


def _format_stop(info: StopInfo, session: Session) -> str:
    parts = [f"STOP reason={info.reason}"]
    if info.node_id is not None:
        parts.append(f"node={info.node_id}")
    if info.fn is not None:
        parts.append(f"fn={info.fn}")
    if info.token is not None:
        parts.append(f"token={info.token}")
    parts.append(f"depth={info.depth}")
    if info.reason == "finished":
        parts.append(f"value={display(info.value)}")
        if session.outputs:
            parts.append(f"output={session.outputs!r}")
    elif info.message:
        parts.append(info.message)
    return " ".join(parts)


def run_script(session: Session, lines: Iterable[str]) -> list[str]:
    """Run debugger commands, returning a deterministic transcript.

    Command errors (unknown command, eval rejection, bad breakpoint)
    are recorded in the transcript and do not abort the script.
    """
    out: list[str] = []
    for raw in lines:
        cmd = raw.strip()
        if not cmd or cmd.startswith("#"):
            continue
        out.append(f"> {cmd}")
        try:
            parts = shlex.split(cmd)
        except ValueError as exc:
            out.append(f"ERROR {exc}")
            continue
        if not parts:
            continue
        verb, rest = parts[0].lower(), parts[1:]
        arg = " ".join(rest)
        if verb in ("quit", "exit"):
            out.append("BYE")
            break
        elif verb == "break":
            if not arg:
                out.append("ERROR break needs a span token")
                continue
            bp = session.set_breakpoint(arg)
            status = bp.status if session.breakpoints.graph is not None else "pending"
            nodes = ",".join(str(n) for n in bp.bound_nodes) or "unbound"
            out.append(f"BREAKPOINT #{bp.id} token={bp.token} status={status} nodes={nodes}")
        elif verb == "unbreak":
            out.append(f"UNBREAK token={arg} removed={session.clear_breakpoint(arg)}")
        elif verb in ("enable", "disable"):
            bp = session.breakpoints.set_enabled(arg, verb == "enable")
            out.append(f"BREAKPOINT #{bp.id} token={bp.token} enabled={bp.enabled}")
        elif verb == "breakpoints":
            bps = session.breakpoints.list()
            if not bps:
                out.append("BREAKPOINTS (none)")
            for bp in bps:
                out.append(f"#{bp.id} token={bp.token} status={bp.status} "
                           f"enabled={bp.enabled} nodes={bp.bound_nodes}")
        elif verb in ("run", "continue", "c"):
            out.append(_format_stop(session.continue_run(), session))
        elif verb in ("step-into", "into", "s"):
            out.append(_format_stop(session.step_into(), session))
        elif verb in ("step-over", "over", "n"):
            out.append(_format_stop(session.step_over(), session))
        elif verb in ("step-out", "out"):
            out.append(_format_stop(session.step_out(), session))
        elif verb == "eval":
            if not arg:
                out.append("ERROR eval needs an expression")
                continue
            try:
                value = session.eval(arg)
            except EvalRejected as exc:
                out.append(f"EVAL-REJECTED {exc}")
            except EvalError as exc:
                out.append(f"EVAL-ERROR {exc}")
            else:
                out.append(f"= {display(value)}")
        elif verb in ("stack", "bt", "frames"):
            out.extend(session.format_stack() or ["(no frames)"])
        elif verb in ("locals", "vars"):
            env = session.visible_env()
            if not env:
                out.append("(no locals)")
            else:
                out.append("LOCALS " + " ".join(
                    f"{k}={display(env[k])}" for k in sorted(env)))
        elif verb in ("pc", "where"):
            node = session.current_node()
            if node is None:
                out.append(f"pc=(finished) status={session.status}")
            else:
                out.append(f"pc node={node.id} fn={node.fn} opcode={node.opcode} "
                           f"token={node.token} line={node.span.line}")
        elif verb == "graph":
            g = session.graph
            out.append(f"GRAPH functions={sorted(g.functions)} "
                       f"nodes={len(g.nodes)} edges={len(g.edges)} "
                       f"entry={g.entry_fn}")
        else:
            out.append(f"ERROR unknown command {verb!r}")
    return out


# ---------------------------------------------------------------------------
# CLI

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="debugger",
        description="Nova MIR debugger skeleton: MIR step graph, "
                    "span-token breakpoints, logical inline frames, "
                    "read-only eval, scripted step-into/over/out.")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true",
                      help="run the canned scripted demo session")
    mode.add_argument("--script", metavar="FILE",
                      help="run script commands from FILE ('-' = stdin)")
    mode.add_argument("--dump-graph", action="store_true",
                      help="print the demo MIR graph as JSON")
    args = p.parse_args(argv)

    if args.dump_graph:
        print(json.dumps(build_demo_graph().to_dict(), indent=2, sort_keys=True))
        return 0

    if args.demo:
        lines = DEMO_SCRIPT
    else:
        try:
            if args.script == "-":
                lines = sys.stdin.read().splitlines()
            else:
                lines = Path(args.script).read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            print(f"debugger: cannot read script {args.script!r}: {exc}",
                  file=sys.stderr)
            return 2

    session = Session(build_demo_graph())
    try:
        transcript = session.run_script(lines)
    except (GraphError, DebuggerError) as exc:
        print(f"debugger: {exc}", file=sys.stderr)
        return 1
    for line in transcript:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
