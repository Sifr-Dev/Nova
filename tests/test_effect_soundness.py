"""Property tests for checker effect soundness (``src/checker``).

Run from <Nova>/:
    PYTHONPATH=src python3 -m unittest tests.test_effect_soundness -v
    python3 -m unittest discover -s tests -p test_effect_soundness.py -v

The checker contract being pinned (``src/checker/checker.py``,
``src/checker/README.md`` §Effects) is:

* a call to a user fn charges that fn's *declared* effect set;
* inherent charges: ``sleep``/``suspend`` -> ``Suspend``;
  ``recv``/``send`` (plain or method) -> ``Suspend``+``sync``;
  ``h.join()`` -> ``Suspend``+``sync``; ``print`` -> ``IoWrite``;
  ``spawn {..}`` -> ``ThreadSpawn``; ``scope {..}`` -> ``Suspend``
  (scope exit auto-joins);
* a ``spawn`` body is checked in the spawner's context, so effects
  used inside the body (including calls to effectful fns) charge the
  *spawner* -- there is no separate effect context for the child;
* per fn, ``inferred ⊆ declared`` is required; each missing atom is
  one ``MISSING_EFFECT`` diagnostic naming the fn and the atom.
  Over-declaration is allowed.

Two levels are asserted on randomly generated call graphs (seeded,
hence reproducible from the seed in any failure):

P1 (exact per-fn charging): for every generated fn ``f`` the set of
atoms in its ``MISSING_EFFECT`` diagnostics equals
``(direct_f ∪ ⋃_{g ∈ callees(f)} declared_g) − declared_f``, where
``direct_f`` is the inherent charges syntactically present in ``f``
(incl. inside ``spawn``/``scope``/``if``/``while`` bodies), and the
generated programs are otherwise type-clean (no other diagnostics).

P2 (global soundness, inferred ⊆ declared transitively): let
``True_f`` be the least fixed point ``direct_f ∪ ⋃ True_g`` over the
call graph (cycles/self-recursion included).  If the checker reports
no ``MISSING_EFFECT`` at all, then ``True_f ⊆ declared_f`` for every
``f``.  Equivalently, any transitive violation produces at least one
``MISSING_EFFECT`` somewhere.  (Per-fn, P1's checker-inferred set can
differ from ``True_f`` when a callee is under/over-declared -- that is
the documented declared-set charging rule; P2 is the soundness
statement that survives it, by the usual fixed-point argument.)

Targeted tests pin the individual propagation routes (``Suspend``
through ``sleep``/``recv``/``send``/``join``, spawn-body charging,
every syntactic position a call can occupy) and two regressions found
while building this file: duplicate ``fn`` bodies were re-checked
against the first decl's signature, and a local/param shadowing a
user ``fn`` name silently charged that fn's effects.  Both are fixed
in ``src/checker/checker.py`` and pinned here.
"""

from __future__ import annotations

import random
import re
import sys
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # <Nova>/
SRC_DIR = ROOT / "src"                              # PYTHONPATH entry
sys.path.insert(0, str(SRC_DIR))

from checker import ParseError, check_source  # noqa: E402

SEED_BASE = 20261211
NUM_RANDOM_PROGRAMS = 300          # 100 per declared-effect mode
MODES = ("exact", "overclosed", "random")

MISSING_RE = re.compile(r"fn '([^']+)' uses effect '([^']+)'")

# Atom universe used for random/over declarations: the atoms the
# generator can charge, plus decoys that must never suppress or
# invent a *direct* charge (over-declaring a callee with a decoy does
# propagate the decoy as a declared charge -- see P1).
ATOM_UNIVERSE = ("Suspend", "sync", "IoWrite", "ThreadSpawn",
                 "FsRead", "alloc", "panic")


def missing_by_fn(source: str) -> dict[str, set[str]]:
    """{fn_name: {atoms}} parsed from MISSING_EFFECT diagnostics.

    Every MISSING_EFFECT diagnostic must match the documented
    message shape; anything else is a test failure, not a KeyError.
    """
    out: dict[str, set[str]] = {}
    for d in check_source(source):
        if d.code != "MISSING_EFFECT":
            continue
        m = MISSING_RE.search(d.message)
        assert m is not None, f"unparsable MISSING_EFFECT message: {d.message!r}"
        out.setdefault(m.group(1), set()).add(m.group(2))
    return out


def non_missing_codes(source: str) -> list[str]:
    return [d.code for d in check_source(source) if d.code != "MISSING_EFFECT"]


# ---------------------------------------------------------------------------
# Random program generator: i64 fns over a random call graph.
#
# Every fn has params (x: i64, h: Handle<i64>) so that user calls,
# `h.join()`, and int args are uniformly available in every position.
# Bodies are straight-line mixes of primitive statements, user-call
# statements (any callee incl. self => cycles), let/spawn/scope
# constructs, if/while with effectful contents, and an i64 tail.
# The generator records, per fn, its direct inherent charges and its
# callee set *as it emits*, which is the test oracle for P1/P2.
# ---------------------------------------------------------------------------

# key -> (inherent effects, statement text).  All are valid statements
# in the checker subset with the (x, h) params above.
PRIMITIVES: dict[str, tuple[frozenset, str]] = {
    "sleep": (frozenset({"Suspend"}), "sleep(1);"),
    "suspend": (frozenset({"Suspend"}), "suspend(1);"),
    "recv": (frozenset({"Suspend", "sync"}), "recv(1);"),
    "send": (frozenset({"Suspend", "sync"}), "send(1);"),
    "recv_method": (frozenset({"Suspend", "sync"}), "x.recv();"),
    "send_method": (frozenset({"Suspend", "sync"}), "x.send();"),
    "print": (frozenset({"IoWrite"}), "print(1);"),
    "join": (frozenset({"Suspend", "sync"}), "h.join();"),
}
PRIMITIVE_KEYS = tuple(PRIMITIVES)


class _FnBuilder:
    """Emits one fn body while recording its oracle direct/edges."""

    def __init__(self, rng: random.Random, names: tuple[str, ...]):
        self.rng = rng
        self.names = names
        self.direct: set[str] = set()
        self.edges: set[str] = set()
        self._fresh = 0

    def fresh(self, prefix: str) -> str:
        self._fresh += 1
        return f"{prefix}{self._fresh}"

    def prim_stmt(self, out: list[str]) -> None:
        key = self.rng.choice(PRIMITIVE_KEYS)
        effects, text = PRIMITIVES[key]
        self.direct |= effects
        out.append(text)

    def call_stmt(self, out: list[str], callee: str | None = None) -> str:
        callee = callee or self.rng.choice(self.names)
        self.edges.add(callee)
        out.append(f"{callee}(x, h);")
        return callee

    def inner_block(self) -> list[str]:
        """Statements for a spawn/scope body (prims + calls)."""
        out: list[str] = []
        for _ in range(self.rng.randint(0, 1)):
            self.prim_stmt(out)
        if self.rng.random() < 0.5:
            self.call_stmt(out)
        return out

    def build_body(self) -> str:
        rng = self.rng
        lines: list[str] = []
        for _ in range(rng.randint(0, 2)):
            self.prim_stmt(lines)
        for _ in range(rng.randint(0, 3)):
            self.call_stmt(lines)

        # spawn / scope constructs (spawn body charges the spawner).
        for _ in range(rng.randint(0, 2)):
            kind = rng.choice(("spawn", "scope", "spawn_in_scope"))
            inner = " ".join([*self.inner_block(), "1"])
            if kind == "spawn":
                lines.append(f"let {self.fresh('sp')} = spawn {{ {inner} }};")
                self.direct.add("ThreadSpawn")
            elif kind == "scope":
                lines.append(f"let {self.fresh('sc')} = scope {{ {inner} }};")
                self.direct.add("Suspend")
            else:  # canonical scope { spawn { .. } }
                lines.append(
                    f"let {self.fresh('sp')} = scope {{ spawn {{ {inner} }} }};")
                self.direct.add("ThreadSpawn")
                self.direct.add("Suspend")

        # if with a user call in the condition and prims/calls inside.
        if rng.random() < 0.5:
            cond = self.rng.choice(self.names)
            self.edges.add(cond)
            then_lines: list[str] = []
            if rng.random() < 0.5:
                self.prim_stmt(then_lines)
            if rng.random() < 0.5:
                self.call_stmt(then_lines)  # appends "c(x, h);"
                then_lines[-1] = then_lines[-1][:-1]  # drop ';' => tail call
            else:
                then_lines.append("1")
            lines.append(
                f"if {cond}(x, h) == 0 {{ {' '.join(then_lines)} }} "
                f"else {{ 0 }}")

        # while whose body performs a prim or a call, then breaks.
        if rng.random() < 0.4:
            body: list[str] = []
            if rng.random() < 0.5:
                self.prim_stmt(body)
            else:
                self.call_stmt(body)
            body.append("break;")
            lines.append(f"while x == 0 {{ {' '.join(body)} }}")

        # let binding whose initializer is calls in a binary expr.
        if rng.random() < 0.4:
            c1 = self.rng.choice(self.names)
            c2 = self.rng.choice(self.names)
            self.edges.update((c1, c2))
            lines.append(f"let {self.fresh('v')}: i64 = {c1}(x, h) + {c2}(x, h);")

        tail = "x"
        roll = rng.random()
        if roll < 0.45:
            callee = rng.choice(self.names)
            self.edges.add(callee)
            tail = f"{callee}(x, h)"
        elif roll < 0.6:
            callee = rng.choice(self.names)
            self.edges.add(callee)
            tail = f"{callee}(x, h) + 1"
        return " ".join([*lines, tail])


def _transitive(direct, edges: dict[str, set[str]]) -> dict[str, set[str]]:
    """Least fixed point True_f = direct_f ∪ ⋃_{g ∈ callees(f)} True_g."""
    true = {name: set(d) for name, d in direct.items()}
    changed = True
    while changed:
        changed = False
        for name, callees in edges.items():
            merged = set(direct[name])
            for callee in callees:
                merged |= true[callee]
            if merged != true[name]:
                true[name] = merged
                changed = True
    return true


def generate_program(seed: int, mode: str):
    """One random program + oracle data, fully determined by (seed, mode).

    Returns (source, direct, edges, declared, true).
    ``mode`` picks how declarations are assigned:
      exact      -- declared == True (least fixed point); must be clean
      overclosed -- declared ⊇ True, closed under the checker's
                    declared-charging rule with random extra atoms;
                    must be clean
      random     -- declared is a random subset of ATOM_UNIVERSE;
                    P1 must hold exactly and P2 by contrapositive
    """
    assert mode in MODES, mode
    rng = random.Random(seed)
    n = rng.randint(2, 6)
    names = tuple(f"f{i}" for i in range(n))

    direct: dict[str, set[str]] = {}
    edges: dict[str, set[str]] = {}
    bodies: dict[str, str] = {}
    for name in names:
        builder = _FnBuilder(rng, names)
        bodies[name] = builder.build_body()
        direct[name] = builder.direct
        edges[name] = builder.edges

    true = _transitive(direct, edges)

    if mode == "exact":
        declared = {name: set(true[name]) for name in names}
    elif mode == "overclosed":
        declared = {
            name: set(true[name])
            | {a for a in ATOM_UNIVERSE if rng.random() < 0.2}
            for name in names
        }
        changed = True
        while changed:
            changed = False
            for name in names:
                need = set(direct[name])
                for callee in edges[name]:
                    need |= declared[callee]
                if not need <= declared[name]:
                    declared[name] |= need
                    changed = True
    else:  # random
        declared = {
            name: {a for a in ATOM_UNIVERSE if rng.random() < 0.35}
            for name in names
        }

    parts = []
    for name in names:
        effects = ", ".join(sorted(declared[name]))
        parts.append(
            f"fn {name}(x: i64, h: Handle<i64>) -> i64 !{{{effects}}} "
            f"{{ {bodies[name]} }}")
    return "\n".join(parts) + "\n", direct, edges, declared, true


def _has_cycle(names, edges) -> bool:
    """True if the call graph has a cycle (incl. self-loop)."""
    state = {name: 0 for name in names}  # 0=white 1=grey 2=black

    def visit(u: str) -> bool:
        state[u] = 1
        for v in edges[u]:
            if state[v] == 1:
                return True
            if state[v] == 0 and visit(v):
                return True
        state[u] = 2
        return False

    return any(state[n] == 0 and visit(n) for n in names)


def checker_missing(direct, edges, declared) -> dict[str, set[str]]:
    """Oracle for P1: per-fn missing atoms under declared-set charging."""
    out = {}
    for name in direct:
        inferred = set(direct[name])
        for callee in edges[name]:
            inferred |= declared[callee]
        missing = inferred - declared[name]
        if missing:
            out[name] = missing
    return out


class TestRandomCallGraphs(unittest.TestCase):
    """Seeded random call graphs: P1 exactly, P2 soundness, coverage."""

    def test_generator_is_seeded_deterministic_and_varied(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                first = generate_program(SEED_BASE, mode)
                self.assertEqual(first, generate_program(SEED_BASE, mode))
        sources = {generate_program(SEED_BASE + i, "random")[0]
                   for i in range(24)}
        self.assertEqual(len(sources), 24)

    def test_random_call_graphs(self):
        stats: Counter = Counter()
        for index in range(NUM_RANDOM_PROGRAMS):
            mode = MODES[index % len(MODES)]
            seed = SEED_BASE + index
            source, direct, edges, declared, true = generate_program(seed, mode)
            names = tuple(direct)
            with self.subTest(seed=seed, mode=mode):
                try:
                    diags = check_source(source)
                except ParseError as exc:
                    self.fail(f"generator produced unparsable program "
                              f"(seed={seed}, mode={mode}): {exc}\nsource:\n{source}")
                # Generated programs are type-clean by construction:
                # the only legal diagnostics are MISSING_EFFECT.
                self.assertEqual(
                    [d.code for d in diags if d.code != "MISSING_EFFECT"], [],
                    f"unexpected diagnostics (seed={seed}, mode={mode})\n"
                    f"source:\n{source}\ndiags={diags}")
                got = {}
                for d in diags:
                    m = MISSING_RE.search(d.message)
                    self.assertIsNotNone(
                        m, f"malformed MISSING_EFFECT: {d.message!r}\n{source}")
                    atoms = got.setdefault(m.group(1), set())
                    self.assertNotIn(
                        m.group(2), atoms,
                        f"duplicate MISSING_EFFECT for {m.group(1)}/"
                        f"{m.group(2)}\n{source}")
                    atoms.add(m.group(2))
                expected = checker_missing(direct, edges, declared)
                self.assertEqual(
                    got, expected,
                    f"P1 violated (seed={seed}, mode={mode})\n"
                    f"source:\n{source}\n"
                    f"direct={direct}\nedges={edges}\n"
                    f"declared={declared}\ntrue={true}")

                # P2: no missing anywhere => True ⊆ declared everywhere;
                # equivalently a transitive violation forces a diagnostic.
                violation = any(not true[n] <= declared[n] for n in names)
                if not got:
                    for n in names:
                        self.assertLessEqual(
                            true[n], declared[n],
                            f"P2 unsound: fn {n!r} true={sorted(true[n])} "
                            f"declared={sorted(declared[n])} but checker "
                            f"accepted (seed={seed}, mode={mode})\n{source}")
                if violation:
                    self.assertTrue(
                        got,
                        f"P2 unsound: transitive violation present but no "
                        f"MISSING_EFFECT (seed={seed}, mode={mode})\n{source}\n"
                        f"true={true}\ndeclared={declared}")

                # --- coverage bookkeeping (asserted non-vacuous below) ---
                stats["programs"] += 1
                stats[f"mode_{mode}"] += 1
                if got:
                    stats["with_missing"] += 1
                else:
                    stats["clean"] += 1
                if violation:
                    stats["with_true_violation"] += 1
                if "spawn {" in source:
                    stats["with_spawn"] += 1
                if "scope {" in source:
                    stats["with_scope"] += 1
                if "sleep(1)" in source:
                    stats["with_sleep"] += 1
                if ".join()" in source:
                    stats["with_join"] += 1
                if "recv" in source:
                    stats["with_recv"] += 1
                if any(n in edges[n] for n in names):
                    stats["with_self_loop"] += 1
                if _has_cycle(names, edges):
                    stats["with_cycle"] += 1

        # Anti-vacuity: the 300 seeded programs above must actually
        # exercise every route, both verdicts, and cyclic graphs, or
        # the property above proved nothing.
        expected_modes = NUM_RANDOM_PROGRAMS // len(MODES)
        for mode in MODES:
            self.assertEqual(stats[f"mode_{mode}"], expected_modes, dict(stats))
        self.assertEqual(stats["programs"], NUM_RANDOM_PROGRAMS, dict(stats))
        self.assertEqual(stats["clean"] + stats["with_missing"],
                         NUM_RANDOM_PROGRAMS, dict(stats))
        for key in ("with_missing", "with_true_violation", "with_spawn",
                    "with_scope", "with_sleep", "with_join", "with_recv",
                    "with_self_loop", "with_cycle"):
            self.assertGreater(stats[key], 0, f"{key} never exercised: {dict(stats)}")


# ---------------------------------------------------------------------------
# Targeted propagation routes
# ---------------------------------------------------------------------------

class TestSuspendPropagation(unittest.TestCase):
    """Suspend (and sync) must propagate through sleep/recv/send/join."""

    def assertMissing(self, source, expected):
        self.assertEqual(non_missing_codes(source), [], source)
        self.assertEqual(missing_by_fn(source), expected, source)

    def test_sleep_requires_suspend(self):
        self.assertMissing(
            "fn main() -> i64 !{} { sleep(1); 0 }", {"main": {"Suspend"}})
        self.assertMissing(
            "fn main() -> i64 !{Suspend} { sleep(1); 0 }", {})

    def test_suspend_builtin_requires_suspend(self):
        self.assertMissing(
            "fn main() -> i64 !{} { suspend(1); 0 }", {"main": {"Suspend"}})

    def test_recv_plain_requires_suspend_and_sync(self):
        self.assertMissing(
            "fn main() -> i64 !{} { recv(1); 0 }",
            {"main": {"Suspend", "sync"}})
        self.assertMissing(
            "fn main() -> i64 !{Suspend} { recv(1); 0 }",
            {"main": {"sync"}})
        self.assertMissing(
            "fn main() -> i64 !{Suspend, sync} { recv(1); 0 }", {})

    def test_send_plain_requires_suspend_and_sync(self):
        self.assertMissing(
            "fn main() -> i64 !{} { send(1); 0 }",
            {"main": {"Suspend", "sync"}})
        self.assertMissing(
            "fn main() -> i64 !{Suspend, sync} { send(1); 0 }", {})

    def test_recv_send_as_methods_require_suspend_and_sync(self):
        self.assertMissing(
            "fn main(x: i64) -> i64 !{} { x.recv(); 0 }",
            {"main": {"Suspend", "sync"}})
        self.assertMissing(
            "fn main(x: i64) -> i64 !{} { x.send(); 0 }",
            {"main": {"Suspend", "sync"}})
        self.assertMissing(
            "fn main(x: i64) -> i64 !{Suspend, sync} { x.recv(); x.send(); 0 }",
            {})

    def test_join_on_handle_param(self):
        self.assertMissing(
            "fn f(h: Handle<i64>) -> i64 !{} { h.join() }",
            {"f": {"Suspend", "sync"}})
        self.assertMissing(
            "fn f(h: Handle<i64>) -> i64 !{Suspend} { h.join() }",
            {"f": {"sync"}})
        self.assertMissing(
            "fn f(h: Handle<i64>) -> i64 !{Suspend, sync} { h.join() }", {})

    def test_join_on_spawned_handle(self):
        self.assertMissing(
            "fn main() -> i64 !{} { let h = spawn { 1 }; "
            "let y: i64 = h.join(); y }",
            {"main": {"Suspend", "sync", "ThreadSpawn"}})

    def test_join_directly_on_spawn(self):
        self.assertMissing(
            "fn main() -> i64 !{} { spawn { 1 }.join() }",
            {"main": {"Suspend", "sync", "ThreadSpawn"}})

    def test_join_on_call_result(self):
        self.assertMissing(
            "fn geth(h: Handle<i64>) -> Handle<i64> !{} { h } "
            "fn main(h: Handle<i64>) -> i64 !{} { geth(h).join() }",
            {"main": {"Suspend", "sync"}})

    def test_print_requires_iowrite_not_suspend(self):
        self.assertMissing(
            "fn main() -> i64 !{} { print(1); 0 }", {"main": {"IoWrite"}})
        self.assertMissing(
            "fn main() -> i64 !{Suspend} { print(1); 0 }",
            {"main": {"IoWrite"}})


class TestSpawnChargesSpawner(unittest.TestCase):
    """Effects inside a spawn body charge the spawner's signature."""

    def assertMissing(self, source, expected):
        self.assertEqual(non_missing_codes(source), [], source)
        self.assertEqual(missing_by_fn(source), expected, source)

    def test_spawn_sleep_charges_suspend_and_threadspawn(self):
        self.assertMissing(
            "fn main() -> i64 !{} { let h = spawn { sleep(1); 1 }; 0 }",
            {"main": {"Suspend", "ThreadSpawn"}})
        self.assertMissing(
            "fn main() -> i64 !{ThreadSpawn} "
            "{ let h = spawn { sleep(1); 1 }; 0 }",
            {"main": {"Suspend"}})
        self.assertMissing(
            "fn main() -> i64 !{ThreadSpawn, Suspend} "
            "{ let h = spawn { sleep(1); 1 }; 0 }", {})

    def test_spawn_body_print_and_recv(self):
        self.assertMissing(
            "fn main() -> i64 !{ThreadSpawn} "
            "{ let h = spawn { print(1); 1 }; 0 }",
            {"main": {"IoWrite"}})
        self.assertMissing(
            "fn main() -> i64 !{ThreadSpawn} "
            "{ let h = spawn { recv(1); 1 }; 0 }",
            {"main": {"Suspend", "sync"}})

    def test_spawn_body_join(self):
        self.assertMissing(
            "fn main(h: Handle<i64>) -> i64 !{ThreadSpawn} "
            "{ let s = spawn { h.join(); 1 }; 0 }",
            {"main": {"Suspend", "sync"}})

    def test_spawn_body_call_charges_callee_declared(self):
        self.assertMissing(
            "fn nap() -> i64 !{Suspend} { sleep(1); 1 } "
            "fn main() -> i64 !{ThreadSpawn} "
            "{ let h = spawn { nap() }; 0 }",
            {"main": {"Suspend"}})
        self.assertMissing(
            "fn talk() -> i64 !{IoWrite} { print(1); 1 } "
            "fn main() -> i64 !{ThreadSpawn} "
            "{ let h = spawn { talk() }; 0 }",
            {"main": {"IoWrite"}})

    def test_spawn_inside_scope(self):
        # Canonical shape: scope charges Suspend, spawn ThreadSpawn,
        # body sleep charges Suspend -- all to the spawner.
        self.assertMissing(
            "fn main() -> i64 !{} "
            "{ let h = scope { spawn { sleep(1); 1 } }; 0 }",
            {"main": {"Suspend", "ThreadSpawn"}})
        self.assertMissing(
            "fn main() -> i64 !{Suspend, ThreadSpawn} "
            "{ let h = scope { spawn { sleep(1); 1 } }; 0 }", {})

    def test_nested_spawn_charges_outermost_spawner(self):
        self.assertMissing(
            "fn main() -> i64 !{ThreadSpawn} "
            "{ let h = spawn { let h2 = spawn { sleep(1); 1 }; 1 }; 0 }",
            {"main": {"Suspend"}})

    def test_spawn_effects_propagate_transitively_to_callers(self):
        # helper spawns a sleeper and declares both atoms; a caller of
        # helper is charged helper's declared set.
        self.assertMissing(
            "fn helper() -> i64 !{ThreadSpawn, Suspend} "
            "{ let h = spawn { sleep(1); 1 }; 0 } "
            "fn main() -> i64 !{} { helper() }",
            {"main": {"Suspend", "ThreadSpawn"}})

    def test_scope_alone_charges_suspend(self):
        # scope exit auto-joins (README table): Suspend even when empty.
        self.assertMissing(
            "fn main() -> i64 !{} { let y = scope { 1 }; 0 }",
            {"main": {"Suspend"}})
        self.assertMissing(
            "fn main() -> i64 !{Suspend} { let y = scope { 1 }; 0 }", {})


class TestCallGraphTargeted(unittest.TestCase):
    """Chains, cycles, and the declared-charging nuance (P1 vs P2)."""

    def assertMissing(self, source, expected):
        self.assertEqual(non_missing_codes(source), [], source)
        self.assertEqual(missing_by_fn(source), expected, source)

    def test_chain_exact_declarations_accepted(self):
        self.assertMissing(
            "fn c() -> i64 !{Suspend} { sleep(1); 1 } "
            "fn b() -> i64 !{Suspend} { c() } "
            "fn main() -> i64 !{Suspend} { b() }", {})

    def test_chain_missing_at_top_only(self):
        self.assertMissing(
            "fn c() -> i64 !{Suspend} { sleep(1); 1 } "
            "fn b() -> i64 !{Suspend} { c() } "
            "fn main() -> i64 !{} { b() }",
            {"main": {"Suspend"}})

    def test_chain_missing_in_middle(self):
        # b under-declares (its own MISSING_EFFECT is the violation);
        # main is charged b's *declared* set, so main itself is clean
        # per P1 -- but the program is still rejected, which is P2.
        self.assertMissing(
            "fn c() -> i64 !{Suspend} { sleep(1); 1 } "
            "fn b() -> i64 !{} { c() } "
            "fn main() -> i64 !{Suspend} { b() }",
            {"b": {"Suspend"}})

    def test_overdeclared_callee_charges_its_declared_set(self):
        # c over-declares IoWrite (allowed for c itself); callers are
        # charged c's declared set, so main must declare IoWrite too
        # to be clean.  This is the documented charging rule.
        self.assertMissing(
            "fn c() -> i64 !{Suspend, IoWrite} { sleep(1); 1 } "
            "fn main() -> i64 !{Suspend} { c() }",
            {"main": {"IoWrite"}})
        self.assertMissing(
            "fn c() -> i64 !{Suspend, IoWrite} { sleep(1); 1 } "
            "fn main() -> i64 !{Suspend, IoWrite} { c() }", {})

    def test_self_recursion_exact_and_underdeclared(self):
        self.assertMissing(
            "fn f(n: i64) -> i64 !{Suspend} "
            "{ if n == 0 { sleep(1); 0 } else { f(n - 1) } }", {})
        self.assertMissing(
            "fn f(n: i64) -> i64 !{} "
            "{ if n == 0 { sleep(1); 0 } else { f(n - 1) } }",
            {"f": {"Suspend"}})

    def test_mutual_recursion_exact_and_underdeclared(self):
        self.assertMissing(
            "fn a(n: i64) -> i64 !{Suspend} { b(n) } "
            "fn b(n: i64) -> i64 !{Suspend} "
            "{ if n == 0 { sleep(1); 0 } else { a(n - 1) } }", {})
        # b under-declares; a charges b's declared (empty) set, so the
        # sole diagnostic is on b -- still a rejection (P2).
        self.assertMissing(
            "fn a(n: i64) -> i64 !{Suspend} { b(n) } "
            "fn b(n: i64) -> i64 !{} "
            "{ if n == 0 { sleep(1); 0 } else { a(n - 1) } }",
            {"b": {"Suspend"}})


# ---------------------------------------------------------------------------
# Every syntactic position: a call to nap() (!{Suspend}) placed in it
# must charge Suspend to the enclosing fn.
# ---------------------------------------------------------------------------

_NAP = "fn nap() -> i64 !{Suspend} { sleep(1); 1 }\n"
_NAPB = "fn napb() -> Bool !{Suspend} { sleep(1); true }\n"
_NAPE = 'fn nape() -> str !{Suspend} { sleep(1); "e" }\n'
_NAPIO = "fn napio() -> i64 !{IoWrite} { print(1); 1 }\n"

# (label, full source, expected missing atoms for 'main', allowed other codes)
POSITION_CASES = [
    ("expr_stmt", _NAP + "fn main() -> i64 !{} { nap(); 0 }",
     {"Suspend"}, frozenset()),
    ("let_init", _NAP + "fn main() -> i64 !{} { let y: i64 = nap(); y }",
     {"Suspend"}, frozenset()),
    ("assign_value",
     _NAP + "fn main() -> i64 !{} { let mut y: i64 = 0; y = nap(); y }",
     {"Suspend"}, frozenset()),
    ("binary_operand", _NAP + "fn main() -> i64 !{} { nap() + 1 }",
     {"Suspend"}, frozenset()),
    ("unary_operand", _NAP + "fn main() -> i64 !{} { -nap() }",
     {"Suspend"}, frozenset()),
    ("call_argument",
     _NAP + "fn g(x: i64) -> i64 !{} { x } fn main() -> i64 !{} { g(nap()) }",
     {"Suspend"}, frozenset()),
    ("tuple_element",
     _NAP + "fn main() -> i64 !{} { let t = (nap(), 1); 0 }",
     {"Suspend"}, frozenset()),
    ("if_condition",
     _NAP + "fn main() -> i64 !{} { if nap() == 0 { 1 } else { 2 } }",
     {"Suspend"}, frozenset()),
    ("if_then_tail",
     _NAP + "fn main() -> i64 !{} { if true { nap() } else { 2 } }",
     {"Suspend"}, frozenset()),
    ("if_else_tail",
     _NAP + "fn main() -> i64 !{} { if true { 1 } else { nap() } }",
     {"Suspend"}, frozenset()),
    ("else_if_tail",
     _NAP + "fn main() -> i64 !{} "
     "{ if false { 1 } else if true { nap() } else { 3 } }",
     {"Suspend"}, frozenset()),
    ("while_condition",
     _NAP + "fn main() -> i64 !{} { while nap() == 0 { break; } 0 }",
     {"Suspend"}, frozenset()),
    ("while_body",
     _NAP + "fn main() -> i64 !{} { while true { nap(); break; } 0 }",
     {"Suspend"}, frozenset()),
    ("while_body_let",
     _NAP + "fn main() -> i64 !{} { while true { let y = nap(); break; } 0 }",
     {"Suspend"}, frozenset()),
    ("return_value", _NAP + "fn main() -> i64 !{} { return nap(); }",
     {"Suspend"}, frozenset()),
    ("block_expr_let",
     _NAP + "fn main() -> i64 !{} { let y = { nap() }; y }",
     {"Suspend"}, frozenset()),
    ("bare_block_stmt", _NAP + "fn main() -> i64 !{} { { nap(); } 0 }",
     {"Suspend"}, frozenset()),
    ("scope_body_tail",
     _NAP + "fn main() -> i64 !{} { let y = scope { nap() }; 0 }",
     {"Suspend"}, frozenset()),
    ("scope_body_stmt",
     _NAP + "fn main() -> i64 !{} { let y = scope { nap(); 1 }; 0 }",
     {"Suspend"}, frozenset()),
    ("spawn_body_tail",
     _NAP + "fn main() -> i64 !{} { let h = spawn { nap() }; 0 }",
     {"Suspend", "ThreadSpawn"}, frozenset()),
    ("spawn_body_stmt",
     _NAP + "fn main() -> i64 !{} { let h = spawn { nap(); 1 }; 0 }",
     {"Suspend", "ThreadSpawn"}, frozenset()),
    ("spawn_scope",
     _NAP + "fn main() -> i64 !{} { let h = spawn { scope { nap() } }; 0 }",
     {"Suspend", "ThreadSpawn"}, frozenset()),
    ("scope_spawn",
     _NAP + "fn main() -> i64 !{} { let h = scope { spawn { nap() } }; 0 }",
     {"Suspend", "ThreadSpawn"}, frozenset()),
    ("spawn_if_branch",
     _NAP + "fn main() -> i64 !{} "
     "{ let h = spawn { if true { nap() } else { 2 } }; 0 }",
     {"Suspend", "ThreadSpawn"}, frozenset()),
    ("try_operand",
     "fn g() -> Result<i64, str> !{Suspend} { sleep(1); Ok(1) } "
     "fn main() -> Result<i64, str> !{} { let y = g()?; Ok(y) }",
     {"Suspend"}, frozenset()),
    ("ok_argument",
     _NAP + "fn main() -> Result<i64, str> !{} { Ok(nap()) }",
     {"Suspend"}, frozenset()),
    ("err_argument",
     _NAPE + "fn main() -> Result<i64, str> !{} { Err(nape()) }",
     {"Suspend"}, frozenset()),
    ("fail_operand",
     _NAPE + "fn main() -> Result<i64, str> !{} { fail nape(); }",
     {"Suspend"}, frozenset()),
    ("deref_assign_value",
     _NAP + "fn main(r: &mut i64) -> i64 !{} { *r = nap(); 0 }",
     {"Suspend"}, frozenset()),
    ("borrow_nonplace_operand",
     _NAP + "fn main() -> i64 !{} { let r = &nap(); 0 }",
     {"Suspend"}, frozenset({"NON_PLACE_BORROW"})),
    ("join_argument",
     _NAPIO + "fn main(h: Handle<i64>) -> i64 !{Suspend, sync} "
     "{ h.join(napio()) }",
     {"IoWrite"}, frozenset()),
    ("method_base_call",
     "fn geth(h: Handle<i64>) -> Handle<i64> !{Suspend} { sleep(1); h } "
     "fn main(h: Handle<i64>) -> i64 !{} { geth(h).join() }",
     {"Suspend", "sync"}, frozenset()),
    ("short_circuit_rhs",
     _NAPB + "fn main() -> i64 !{} { if true && napb() { 1 } else { 2 } }",
     {"Suspend"}, frozenset()),
    ("comparison_operand",
     _NAP + "fn main() -> i64 !{} { if nap() < 1 { 1 } else { 2 } }",
     {"Suspend"}, frozenset()),
    ("print_argument", _NAP + "fn main() -> i64 !{} { print(nap()); 0 }",
     {"Suspend", "IoWrite"}, frozenset()),
    ("recv_argument", _NAP + "fn main() -> i64 !{} { recv(nap()); 0 }",
     {"Suspend", "sync"}, frozenset()),
    ("sleep_argument", _NAP + "fn main() -> i64 !{} { sleep(nap()); 0 }",
     {"Suspend"}, frozenset()),
    ("send_argument", _NAP + "fn main() -> i64 !{} { send(nap()); 0 }",
     {"Suspend", "sync"}, frozenset()),
    ("callee_position",
     _NAP + "fn getf() -> i64 !{Suspend} { sleep(1); 1 } "
     "fn main() -> i64 !{} { getf()(nap()); 0 }",
     {"Suspend"}, frozenset({"TYPE_MISMATCH"})),
    ("spawn_direct_join",
     _NAP + "fn main() -> i64 !{} { spawn { nap() }.join() }",
     {"Suspend", "sync", "ThreadSpawn"}, frozenset()),
    ("scope_as_call_argument",
     _NAP + "fn g(x: i64) -> i64 !{} { x } "
     "fn main() -> i64 !{} { g(scope { nap() }) }",
     {"Suspend"}, frozenset()),
    ("spawn_as_call_argument",
     _NAP + "fn g(x: i64) -> i64 !{} { x } "
     "fn main() -> i64 !{} { g(spawn { nap() }) }",
     {"Suspend", "ThreadSpawn"}, frozenset()),
]


class TestEffectPositions(unittest.TestCase):
    """An effectful call charges in every syntactic position."""

    def test_call_in_every_position_charges_enclosing_fn(self):
        for label, source, expected_main, allowed_other in POSITION_CASES:
            with self.subTest(position=label):
                other = {c for c in non_missing_codes(source)} - allowed_other
                self.assertEqual(
                    other, set(),
                    f"position {label}: unexpected diagnostics\n{source}")
                self.assertEqual(
                    missing_by_fn(source), {"main": expected_main},
                    f"position {label}:\n{source}")


class TestNameResolutionRegressions(unittest.TestCase):
    """Bugs found by this property work, fixed in checker.py."""

    def test_duplicate_fn_body_not_checked_under_first_signature(self):
        # Before the fix the duplicate body was checked against the
        # first decl's signature, emitting a second, bogus
        # MISSING_EFFECT for 'f'.  Only the first decl is checked now.
        source = ("fn f() -> i64 !{} { sleep(1); 1 } "
                  "fn f() -> i64 !{} { sleep(1); 1 }")
        diags = check_source(source)
        self.assertEqual(sorted(d.code for d in diags),
                         ["DUPLICATE_FN", "MISSING_EFFECT"], diags)
        self.assertEqual(missing_by_fn(source), {"f": {"Suspend"}})

    def test_duplicate_fn_body_type_errors_not_reported(self):
        # The duplicate's body is rejected wholesale (DUPLICATE_FN);
        # its contents must not leak diagnostics, e.g. a return-type
        # mismatch computed against the first decl's signature.
        source = ('fn f() -> i64 !{Suspend} { 1 } '
                  'fn f() -> i64 !{} { sleep(1); "s" }')
        self.assertEqual([d.code for d in check_source(source)],
                         ["DUPLICATE_FN"])

    def test_local_shadowing_user_fn_is_not_a_call_to_it(self):
        # `let nap = 3; nap()` calls a value, not fn nap: it must be
        # rejected and must not charge nap's declared effects.
        # Before the fix this program was silently accepted when
        # main declared Suspend.
        source = ("fn nap() -> i64 !{Suspend} { sleep(1); 1 } "
                  "fn main() -> i64 !{Suspend} "
                  "{ let nap: i64 = 3; nap() }")
        self.assertEqual([d.code for d in check_source(source)],
                         ["TYPE_MISMATCH"])
        self.assertEqual(missing_by_fn(source), {})

    def test_param_shadowing_user_fn_is_not_a_call_to_it(self):
        source = ("fn nap() -> i64 !{Suspend} { sleep(1); 1 } "
                  "fn main(nap: i64) -> i64 !{} { nap() }")
        self.assertEqual([d.code for d in check_source(source)],
                         ["TYPE_MISMATCH"])
        self.assertEqual(missing_by_fn(source), {})

    def test_local_shadowing_builtin_is_not_a_call_to_it(self):
        source = "fn main() -> i64 !{} { let sleep: i64 = 3; sleep(1); 0 }"
        self.assertEqual([d.code for d in check_source(source)],
                         ["TYPE_MISMATCH"])
        self.assertEqual(missing_by_fn(source), {})

    def test_unshadowed_call_still_charges_declared(self):
        source = ("fn nap() -> i64 !{Suspend} { sleep(1); 1 } "
                  "fn main() -> i64 !{} { nap() }")
        self.assertEqual(missing_by_fn(source), {"main": {"Suspend"}})
        self.assertEqual(non_missing_codes(source), [])

    def test_user_fn_named_sleep_shadows_builtin(self):
        # A user fn definition takes precedence over the inherent
        # `sleep` charge: callers are charged its declared set.
        source = ("fn sleep() -> i64 !{IoWrite} { print(1); 1 } "
                  "fn main() -> i64 !{} { let x = sleep(); x }")
        self.assertEqual(non_missing_codes(source), [], source)
        self.assertEqual(missing_by_fn(source), {"main": {"IoWrite"}})


if __name__ == "__main__":
    unittest.main()
