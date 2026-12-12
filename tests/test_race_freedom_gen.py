"""Seeded generative race-freedom tests (``tools/race_check.py`` + checker).

For each of >=100 deterministic seeds this generates random
``lock``/``scope``/``spawn`` programs in four families and runs both
static tools over every generated program:

``legal``
    Rank-ordered locks (every activation acquires its subset in strictly
    increasing rank order, releases in reverse) and every guard released
    -- explicitly, or by inner-block end -- before any ``join()``.
    Asserted **clean by both tools** (no false positives): the race
    heuristic returns ``[]`` and the checker (``src/checker``) returns
    ``[]``.
``inverted``
    The same legal shapes with exactly one defect injected, selected by
    seed rotation: pair-order lock inversion, guard across ``join()``,
    guard across a checkpoint (``sleep``/``recv``), or reentrant lock.
    Asserted to produce exactly the pinned race diagnostic
    (``lock-order-inversion``/NOVA-R002, ``guard-across-join``/NOVA-R005,
    ``guard-across-checkpoint``/NOVA-R005, ``lock-reentrant``/NOVA-R004).
    The checker skeleton has no lock-rank/guard rules (see
    ``src/checker/README.md`` non-goals), so it is asserted *clean* here --
    detection is race_check's job, and pinning the checker's silence
    documents where the two tools' contracts differ.
``rank_legal`` / ``rank_inverted``
    The same legal/inverted shapes spelled with the canonical
    ``Mutex::new(rank: N, v)`` surface that only race_check understands.
    Legal must be race-clean; inverted must flag NOVA-R002 at the
    descending acquire. The checker parser *does* accept ``::`` paths
    now (no ``ParseError``), but the checker proper does not model the
    rank surface's builtins (``Mutex::new``, ``Guard::get``, free
    ``lock``/``try_lock``/``release``/``drop``, ``.lock()`` methods on
    the resulting unknown), and it has no lock-rank rules. So for both
    rank families the checker is asserted to return only
    ``UNKNOWN_NAME`` diagnostics (exit 1 via the CLI, no traceback) --
    i.e. parsed-but-unmodelled, not checker-clean and not a rank
    diagnostic. That pin is held by
    ``test_checker_parses_but_does_not_model_rank_surface`` so a future
    checker upgrade that models ``Mutex`` (which would make these
    programs checker-clean) must update this file deliberately.

Intersection-surface note: ``legal``/``inverted`` spell locks through
user-defined ``lock(i64) -> Result<i64, str>`` / ``release(i64)`` helper
fns (mutex handles are plain ``i64`` parameters named by rank, e.g.
``m20``), because that is the surface *both* tools accept on the same
source. The two helper definitions deliberately use different parameter
names (``x`` vs ``y``): race_check keys mutex identity by variable name
file-wide, so reusing one name in both helper signatures would be misread
as the same mutex being acquired twice. ``Mutex::lock(&m)`` spelling is
also avoided here because the checker does not model ``::`` calls
(see the rank family above; race_check handles that spelling -- see the
``Mutex::lock`` regression snippet tests in ``tools/race_check.py``); the
spellings generated are ``lock(m)``, ``try_lock(m)``, ``lock(&m)``,
``m.lock()`` and ``m.try_lock()``.

A deterministic CLI subset (5 seeds x 4 families) additionally runs the
real entry points as subprocesses -- ``python3 tools/race_check.py
--json <file>`` and ``PYTHONPATH=src python3 -m checker <file>`` --
pinning exit codes (race_check: 0 clean / 1 diagnostics; checker:
0 clean / 1 diagnostics -- the rank families' ``UNKNOWN_NAME`` subset
diagnostics) and the absence of Python tracebacks.

Generation depends only on ``random.Random(seed)``; seed/index residues
select the spawn style (simple / block-scoped guard / nested spawn /
scope-without-spawn) and the injected defect, so coverage of every shape
is guaranteed by construction, not hoped for from random draws.

Run from <Nova>/:
    PYTHONPATH=src python3 -m unittest tests.test_race_freedom_gen -v
    python3 -m unittest discover -s tests -p test_race_freedom_gen.py -v
"""

from __future__ import annotations

import importlib.util
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]              # <Nova>/
SRC_DIR = ROOT / "src"                                  # PYTHONPATH entry
RACE_TOOL = ROOT / "tools" / "race_check.py"
sys.path.insert(0, str(SRC_DIR))

from checker import check_source as checker_check_source  # noqa: E402

_spec = importlib.util.spec_from_file_location("nova_race_check_gen", RACE_TOOL)
assert _spec is not None and _spec.loader is not None
race_check_mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = race_check_mod
_spec.loader.exec_module(race_check_mod)
race_check_source = race_check_mod.check_source

SEED_BASE = 20261211
NUM_SEEDS = 120                                         # >= 100 required
CLI_TIMEOUT_SECONDS = 10
CLI_SEED_INDICES = (0, 1, 2, 3, NUM_SEEDS - 1)          # all modes + last seed

EFFECTS_BIG = "!{alloc, sync, Suspend, ThreadSpawn}"

# Helpers shared by the intersection-surface families. Distinct parameter
# names (x vs y) are load-bearing -- see module docstring.
_INTERSECTION_HEADER = (
    "fn lock(x: i64) -> Result<i64, str> !{sync, Suspend} {\n"
    "    Ok(x)\n"
    "}\n"
    "\n"
    "fn try_lock(y: i64) -> Result<i64, str> !{sync, Suspend} {\n"
    "    Ok(y)\n"
    "}\n"
    "\n"
    "fn release(g: i64) !{} {\n"
    "}\n"
    "\n"
)

INVERTED_MODES = (
    "pair-inversion",
    "guard-across-join",
    "guard-across-checkpoint",
    "reentrant",
)

INVERTED_EXPECTED: dict[str, list[tuple[str, str]]] = {
    "pair-inversion": [("lock-order-inversion", "NOVA-R002")],
    "guard-across-join": [("guard-across-join", "NOVA-R005")],
    "guard-across-checkpoint": [("guard-across-checkpoint", "NOVA-R005")],
    "reentrant": [("lock-reentrant", "NOVA-R004")],
}

RANK_INVERTED_EXPECTED = [("lock-order-inversion", "NOVA-R002")]


@dataclass(frozen=True)
class GeneratedCase:
    seed: int
    index: int
    mutex_ranks: tuple[int, ...]
    spawn_style: int
    inverted_mode: str
    legal: str
    inverted: str
    rank_legal: str
    rank_inverted: str


# ---------------------------------------------------------------------------
# Generator helpers
# ---------------------------------------------------------------------------

def _params(ranks: tuple[int, ...]) -> str:
    return ", ".join(f"m{r}: i64" for r in ranks)


def _acquire_lines(rng: random.Random, subset, indent: str,
                   tag: str) -> tuple[list[str], list[str]]:
    """Acquire ``subset`` (already rank-ascending) via lock/try_lock."""
    lines: list[str] = []
    guards: list[str] = []
    for r in subset:
        guard = f"g{r}_{tag}"
        guards.append(guard)
        spelling = "try_lock" if rng.random() < 0.25 else "lock"
        lines.append(f"{indent}let {guard} = {spelling}(m{r})?;")
    return lines, guards


def _release_lines(guards: list[str], indent: str) -> list[str]:
    return [f"{indent}release({g});" for g in reversed(guards)]


def _sum_expr(guards: list[str]) -> str:
    return " + ".join(guards)


def _worker_fn(rng: random.Random, name: str, ranks: tuple[int, ...],
               idx: int) -> list[str]:
    subset = sorted(rng.sample(ranks, rng.randint(2, len(ranks))))
    lines = [
        f"fn {name}({_params(ranks)}) -> Result<i64, str> {EFFECTS_BIG} {{",
        f"    let mut acc: i64 = {rng.randint(0, 20)};",
    ]
    acquired, guards = _acquire_lines(rng, subset, "    ", f"w{idx}a")
    lines += acquired
    lines.append(f"    acc = acc + {_sum_expr(guards)};")
    if rng.random() < 0.5:
        lines.append(f"    acc = acc + {rng.randint(1, 5)};")
    if rng.random() < 0.3:
        lines += [
            "    if acc >= 0 {",
            f"        acc = acc + {rng.randint(1, 3)};",
            "    }",
        ]
    lines += _release_lines(guards, "    ")
    if rng.random() < 0.35:
        # Sequential re-acquisition after full release is legal (RC-LO3:
        # judged against the then-held set, which is empty).
        subset2 = sorted(rng.sample(ranks, rng.randint(2, len(ranks))))
        acquired2, guards2 = _acquire_lines(rng, subset2, "    ", f"w{idx}b")
        lines += acquired2
        lines.append(f"    acc = acc + {_sum_expr(guards2)};")
        lines += _release_lines(guards2, "    ")
    lines.append("    Ok(acc)")
    lines.append("}")
    lines.append("")
    return lines


def _legal_intersection(rng: random.Random, seed: int,
                        ranks: tuple[int, ...], spawn_style: int) -> str:
    lines: list[str] = [_INTERSECTION_HEADER]
    for idx in range(rng.randint(1, 3)):
        lines += _worker_fn(rng, f"w{idx}", ranks, idx)

    sig = f"fn main({_params(ranks)}) -> Result<i64, str> {EFFECTS_BIG} {{"
    init = seed % 97
    if spawn_style == 0:
        # Simple: acquire ascending, copy out, release all, then spawn+join.
        subset = sorted(rng.sample(ranks, rng.randint(2, len(ranks))))
        lines.append(sig)
        lines.append("    scope {")
        acquired, guards = _acquire_lines(rng, subset, "        ", "m")
        lines += acquired
        lines.append(f"        let v = {_sum_expr(guards)};")
        lines += _release_lines(guards, "        ")
        lines.append(f"        let t = spawn {{ Ok({rng.randint(1, 9)}) }};")
        lines.append("        let u = t.join()?;")
        lines.append(f"        Ok(v + u + {init})")
        lines.append("    }")
        lines.append("}")
    elif spawn_style == 1:
        # Block-scoped guard: lapses at the inner block's closing brace,
        # before the spawn/join below (RC-GC3 drop-stack release).
        subset = sorted(rng.sample(ranks, rng.randint(2, len(ranks))))
        lines.append(sig)
        lines.append("    scope {")
        lines.append("        let v = {")
        acquired, guards = _acquire_lines(rng, subset, "            ", "b")
        lines += acquired
        lines.append(f"            let w = {_sum_expr(guards)};")
        lines.append("            w")
        lines.append("        };")
        lines.append(f"        let t = spawn {{ Ok({rng.randint(1, 9)}) }};")
        lines.append(f"        Ok(v + t.join()? + {init})")
        lines.append("    }")
        lines.append("}")
    elif spawn_style == 2:
        # Nested spawn: parent guard is live while the child is spawned
        # (permitted, RC-GC2) and released before the parent's join; the
        # child's own guard is released before the child's inner join.
        parent_subset = sorted(rng.sample(ranks, rng.randint(1, len(ranks))))
        child_subset = sorted(rng.sample(ranks, rng.randint(1, len(ranks))))
        lines.append(sig)
        lines.append("    scope {")
        acquired, guards = _acquire_lines(rng, parent_subset, "        ", "p")
        lines += acquired
        lines.append(f"        let v = {_sum_expr(guards)};")
        lines.append("        let t = spawn {")
        child_acquired, child_guards = _acquire_lines(
            rng, child_subset, "            ", "c")
        lines += child_acquired
        lines.append(f"            let w = {_sum_expr(child_guards)};")
        lines += _release_lines(child_guards, "            ")
        lines.append(f"            let inner = spawn {{ Ok({rng.randint(1, 9)}) }};")
        lines.append("            Ok(w + inner.join()?)")
        lines.append("        };")
        lines += _release_lines(guards, "        ")
        lines.append(f"        Ok(v + t.join()? + {init})")
        lines.append("    }")
        lines.append("}")
    else:
        # Scope without spawn: two sequential ascending phases.
        lines.append(sig)
        lines.append("    scope {")
        for tag in ("s0", "s1"):
            subset = sorted(rng.sample(ranks, rng.randint(2, len(ranks))))
            acquired, guards = _acquire_lines(rng, subset, "        ", tag)
            lines += acquired
            lines.append(
                f"        let v{tag} = {_sum_expr(guards)};")
            lines += _release_lines(guards, "        ")
        lines.append(f"        Ok(vs0 + vs1 + {init})")
        lines.append("    }")
        lines.append("}")
    return "\n".join(lines) + "\n"


def _inverted_intersection(rng: random.Random, seed: int,
                           ranks: tuple[int, ...], mode: str) -> str:
    lines: list[str] = [_INTERSECTION_HEADER]
    init = seed % 89
    if mode == "pair-inversion":
        lo, hi = sorted(rng.sample(ranks, 2))
        for fname, first, second in (("w_first", lo, hi), ("main", hi, lo)):
            lines.append(
                f"fn {fname}(m{lo}: i64, m{hi}: i64) -> Result<i64, str> "
                f"{EFFECTS_BIG} {{")
            lines.append(f"    let mut acc: i64 = {init};")
            lines.append(f"    let gf = lock(m{first})?;")
            lines.append(f"    let gs = lock(m{second})?;")
            lines.append("    acc = acc + gf + gs;")
            lines.append("    release(gs);")
            lines.append("    release(gf);")
            lines.append("    Ok(acc)")
            lines.append("}")
            lines.append("")
    elif mode == "guard-across-join":
        (r,) = rng.sample(ranks, 1)
        lines += [
            f"fn main(m{r}: i64) -> Result<i64, str> {EFFECTS_BIG} {{",
            "    scope {",
            f"        let g{r} = lock(m{r})?;",
            f"        let t = spawn {{ Ok({rng.randint(1, 9)}) }};",
            "        let u = t.join()?;",
            f"        release(g{r});",
            f"        Ok(u + {init})",
            "    }",
            "}",
        ]
    elif mode == "guard-across-checkpoint":
        (r,) = rng.sample(ranks, 1)
        use_recv = rng.random() < 0.5
        params = f"m{r}: i64, ch: i64" if use_recv else f"m{r}: i64"
        lines.append(f"fn main({params}) -> Result<i64, str> {EFFECTS_BIG} {{")
        lines.append(f"    let g{r} = lock(m{r})?;")
        if use_recv:
            lines.append("    let w = recv(ch)?;")
            lines.append(f"    release(g{r});")
            lines.append(f"    Ok(g{r} + w + {init})")
        else:
            lines.append("    sleep(1);")
            lines.append(f"    release(g{r});")
            lines.append(f"    Ok(g{r} + {init})")
        lines.append("}")
    else:  # reentrant
        (r,) = rng.sample(ranks, 1)
        lines += [
            f"fn main(m{r}: i64) -> Result<i64, str> {EFFECTS_BIG} {{",
            f"    let g{r}a = lock(m{r})?;",
            f"    let g{r}b = lock(m{r})?;",
            f"    let mut acc: i64 = g{r}a + g{r}b;",
            f"    release(g{r}b);",
            f"    release(g{r}a);",
            f"    Ok(acc + {init})",
            "}",
        ]
    return "\n".join(lines) + "\n"


def _rank_program(rng: random.Random, ranks: tuple[int, ...],
                  inverted: bool) -> str:
    if inverted:
        lo, hi = sorted(rng.sample(ranks, 2))
        acquire_order = [hi, lo]          # descending: the defect
        scoped = False
    else:
        acquire_order = sorted(rng.sample(ranks, rng.randint(2, len(ranks))))
        scoped = rng.random() < 0.7
    rel = rng.choice(("release", "drop"))
    lines = [f"fn main() -> Result<i64, str> {EFFECTS_BIG} {{"]
    for r in ranks:
        lines.append(f"    let a{r} = Mutex::new(rank: {r}, 0)?;")
    indent = "        " if scoped else "    "
    if scoped:
        lines.append("    scope {")
    guards: list[str] = []
    for r in acquire_order:
        guard = f"g{r}"
        guards.append(guard)
        roll = rng.random()
        if roll < 0.4:
            call = f"lock(&a{r})"
        elif roll < 0.6:
            call = f"a{r}.lock()"
        elif roll < 0.8:
            call = f"try_lock(&a{r})"
        else:
            call = f"a{r}.try_lock()"
        lines.append(f"{indent}let {guard} = {call}?;")
    lines.append(f"{indent}let v = Guard::get(&{guards[-1]});")
    for g in reversed(guards):
        lines.append(f"{indent}{rel}({g});")
    if scoped:
        lines.append(f"{indent}let t = spawn {{ Ok({rng.randint(1, 9)}) }};")
        lines.append(f"{indent}Ok(v + t.join()?)")
        lines.append("    }")
    else:
        lines.append(f"{indent}Ok(v)")
    lines.append("}")
    return "\n".join(lines) + "\n"


def generate_case(seed: int, index: int | None = None) -> GeneratedCase:
    """All four program families for one seed, fully determined by it."""
    if index is None:
        index = seed % 4 if seed >= 0 else (-seed) % 4
    rng = random.Random(seed)
    rotation = index % 4
    n_mutex = rng.randint(2, 5)
    step = rng.choice((5, 10, 10, 20))
    ranks = tuple(step * (i + 1) for i in range(n_mutex))
    return GeneratedCase(
        seed=seed,
        index=index,
        mutex_ranks=ranks,
        spawn_style=rotation,
        inverted_mode=INVERTED_MODES[rotation],
        legal=_legal_intersection(rng, seed, ranks, rotation),
        inverted=_inverted_intersection(
            rng, seed, ranks, INVERTED_MODES[rotation]),
        rank_legal=_rank_program(rng, ranks, inverted=False),
        rank_inverted=_rank_program(rng, ranks, inverted=True),
    )


# ---------------------------------------------------------------------------
# CLI helpers (deterministic subset)
# ---------------------------------------------------------------------------

def _cli_env() -> dict[str, str]:
    env = dict(os.environ)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(SRC_DIR) if not existing \
        else str(SRC_DIR) + os.pathsep + existing
    return env


def _run_cli(argv: list[str], seed: int, family: str,
             source: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, cwd=str(ROOT),
            env=_cli_env(), timeout=CLI_TIMEOUT_SECONDS, check=False)
    except subprocess.TimeoutExpired as exc:
        raise AssertionError(
            f"CLI timed out seed={seed} family={family} argv={argv}\n"
            f"source:\n{source}\nstdout={exc.stdout!r} stderr={exc.stderr!r}")


def _race_pairs(source: str) -> list[tuple[str, str]]:
    return [(d.construct, d.code) for d in race_check_source(source)]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestRaceFreedomGen(unittest.TestCase):
    """Seeded generation: legal clean in both tools, defects detected."""

    def test_generator_is_seeded_deterministic_and_varied(self):
        self.assertGreaterEqual(NUM_SEEDS, 100)
        for seed in (SEED_BASE, SEED_BASE + 1, SEED_BASE + 23, 0, 1, 12345, -7):
            with self.subTest(seed=seed):
                self.assertEqual(generate_case(seed), generate_case(seed))
        legals = [generate_case(SEED_BASE + i, i).legal for i in range(NUM_SEEDS)]
        inverteds = [generate_case(SEED_BASE + i, i).inverted
                     for i in range(NUM_SEEDS)]
        self.assertGreaterEqual(len(set(legals)), 100, len(set(legals)))
        self.assertGreaterEqual(len(set(inverteds)), 100, len(set(inverteds)))

    def test_seeded_legal_clean_and_inverted_detected(self):
        mode_counts: Counter = Counter()
        style_counts: Counter = Counter()
        n_mutex_counts: Counter = Counter()
        legal_spawn = legal_scope = 0

        for index in range(NUM_SEEDS):
            seed = SEED_BASE + index
            case = generate_case(seed, index)
            # Regeneration must be byte-identical (determinism per seed).
            self.assertEqual(case, generate_case(seed, index),
                             f"non-deterministic generation seed={seed}")
            mode_counts[case.inverted_mode] += 1
            style_counts[case.spawn_style] += 1
            n_mutex_counts[len(case.mutex_ranks)] += 1
            legal_spawn += "spawn {" in case.legal
            legal_scope += "scope {" in case.legal

            with self.subTest(seed=seed, family="legal"):
                self.assertEqual(
                    _race_pairs(case.legal), [],
                    f"race FP on legal seed={seed}\nsource:\n{case.legal}\n"
                    f"diags={race_check_source(case.legal)}")
                self.assertEqual(
                    checker_check_source(case.legal), [],
                    f"checker FP on legal seed={seed}\nsource:\n{case.legal}")

            with self.subTest(seed=seed, family="inverted",
                              mode=case.inverted_mode):
                self.assertEqual(
                    _race_pairs(case.inverted),
                    INVERTED_EXPECTED[case.inverted_mode],
                    f"inverted not detected seed={seed} "
                    f"mode={case.inverted_mode}\nsource:\n{case.inverted}")
                # Checker skeleton: no rank/guard rules (documented
                # non-goal); pinned clean so the split of contracts is
                # explicit rather than accidental.
                self.assertEqual(
                    checker_check_source(case.inverted), [],
                    f"checker disagrees on inverted seed={seed} "
                    f"mode={case.inverted_mode}\nsource:\n{case.inverted}")

            with self.subTest(seed=seed, family="rank_legal"):
                self.assertEqual(
                    _race_pairs(case.rank_legal), [],
                    f"race FP on rank_legal seed={seed}\n"
                    f"source:\n{case.rank_legal}")
                # Checker parses `::` (no ParseError) but does not model
                # Mutex/Guard/lock builtins: only UNKNOWN_NAME, never a
                # rank/type diagnostic. (Probed: 120/120 seeds.)
                rank_legal_codes = [
                    d.code for d in checker_check_source(case.rank_legal)]
                self.assertTrue(
                    rank_legal_codes,
                    f"rank_legal unexpectedly checker-clean seed={seed}\n"
                    f"source:\n{case.rank_legal}")
                self.assertEqual(
                    set(rank_legal_codes), {"UNKNOWN_NAME"},
                    f"rank_legal checker codes seed={seed}\n"
                    f"source:\n{case.rank_legal}")

            with self.subTest(seed=seed, family="rank_inverted"):
                self.assertEqual(
                    _race_pairs(case.rank_inverted), RANK_INVERTED_EXPECTED,
                    f"rank inversion not detected seed={seed}\n"
                    f"source:\n{case.rank_inverted}")
                # Same checker outcome as rank_legal: the checker has
                # no rank rules, so inversion adds no checker diagnostic
                # beyond the UNKNOWN_NAME subset noise; R002 detection
                # is race_check's job (asserted just above).
                rank_inverted_codes = [
                    d.code
                    for d in checker_check_source(case.rank_inverted)]
                self.assertEqual(
                    set(rank_inverted_codes), {"UNKNOWN_NAME"},
                    f"rank_inverted checker codes seed={seed}\n"
                    f"source:\n{case.rank_inverted}")

        # Coverage guaranteed by index rotation: every defect mode and
        # every spawn style appears NUM_SEEDS/4 times; if a generator
        # change silently drops a shape this fails instead of passing
        # vacuously over identical trivial programs.
        self.assertEqual(sum(mode_counts.values()), NUM_SEEDS, dict(mode_counts))
        for mode in INVERTED_MODES:
            self.assertEqual(mode_counts[mode], NUM_SEEDS // 4,
                             f"{mode}: {dict(mode_counts)}")
        for style in range(4):
            self.assertEqual(style_counts[style], NUM_SEEDS // 4,
                             f"style {style}: {dict(style_counts)}")
        self.assertGreaterEqual(legal_spawn, 3 * NUM_SEEDS // 4,
                                f"spawn in {legal_spawn}/{NUM_SEEDS} legals")
        self.assertEqual(legal_scope, NUM_SEEDS, legal_scope)
        self.assertGreaterEqual(len(n_mutex_counts), 3, dict(n_mutex_counts))

    def test_checker_parses_but_does_not_model_rank_surface(self):
        # Canonical rank surface from tools/race_check.py snippet tests,
        # legal and inverted twins. Probed actual checker behavior:
        # `::` paths parse (no ParseError, even since traits/paths work
        # improved), but Mutex/Guard/lock/release are unbound in the
        # checker subset, yielding exactly seven UNKNOWN_NAME
        # diagnostics for each twin (2x `new`, 2x `lock`, `get`, 2x
        # `release`). The inverted twin differs only in race_check
        # (R002) -- the checker has no rank rules, so its code set is
        # identical. If the checker learns to model Mutex::new(rank:)
        # these pins fail (programs become checker-clean) and this file
        # must be updated deliberately.
        legal_src = (
            "fn f() -> Result<i64, str> !{alloc, sync, Suspend} {\n"
            "    let a = Mutex::new(rank: 10, 0)?;\n"
            "    let b = Mutex::new(rank: 20, 0)?;\n"
            "    let ga = lock(&a)?;\n"
            "    let gb = lock(&b)?;\n"
            "    let v = Guard::get(&gb);\n"
            "    release(gb);\n"
            "    release(ga);\n"
            "    Ok(v)\n"
            "}\n"
        )
        inverted_src = (
            "fn f() -> Result<i64, str> !{alloc, sync, Suspend} {\n"
            "    let a = Mutex::new(rank: 10, 0)?;\n"
            "    let b = Mutex::new(rank: 20, 0)?;\n"
            "    let ga = lock(&b)?;\n"
            "    let gb = lock(&a)?;\n"
            "    let v = Guard::get(&gb);\n"
            "    release(gb);\n"
            "    release(ga);\n"
            "    Ok(v)\n"
            "}\n"
        )
        self.assertEqual(_race_pairs(legal_src), [], legal_src)
        self.assertEqual(
            _race_pairs(inverted_src), RANK_INVERTED_EXPECTED, inverted_src)
        for label, src in (("legal", legal_src), ("inverted", inverted_src)):
            codes = [d.code for d in checker_check_source(src)]
            # Checker parses the rank surface (Mutex::new(rank:..), lock,
            # Guard::get, release) but does not model it: every such name
            # is UNKNOWN_NAME and there are no other diagnostics. (Exact
            # count grew 7 -> 9 when path-call resolution changed; the
            # invariant is all-UNKNOWN_NAME, not the count.)
            self.assertTrue(codes and all(c == "UNKNOWN_NAME" for c in codes),
                            f"{label}: {codes}\n{src}")

    def test_cli_tools_on_deterministic_subset(self):
        with tempfile.TemporaryDirectory() as td:
            for index in CLI_SEED_INDICES:
                seed = SEED_BASE + index
                case = generate_case(seed, index)
                families = {
                    "legal": (case.legal, 0, []),
                    "inverted": (
                        case.inverted, 1,
                        INVERTED_EXPECTED[case.inverted_mode]),
                    "rank_legal": (case.rank_legal, 0, []),
                    "rank_inverted": (case.rank_inverted, 1,
                                      RANK_INVERTED_EXPECTED),
                }
                for family, (source, want_race_rc, want_pairs) in families.items():
                    path = Path(td) / f"seed{seed}_{family}.nova"
                    path.write_text(source, encoding="utf-8")
                    with self.subTest(seed=seed, family=family, tool="race_check"):
                        proc = _run_cli(
                            [sys.executable, str(RACE_TOOL), "--json", str(path)],
                            seed, family, source)
                        self.assertNotIn("Traceback", proc.stderr, proc.stderr)
                        self.assertEqual(
                            proc.returncode, want_race_rc,
                            f"seed={seed} family={family}\n{source}\n"
                            f"stdout={proc.stdout!r} stderr={proc.stderr!r}")
                        diags = json.loads(proc.stdout)
                        self.assertEqual(
                            [(d["construct"], d["code"]) for d in diags],
                            want_pairs,
                            f"seed={seed} family={family}\n{source}")
                    with self.subTest(seed=seed, family=family, tool="checker"):
                        proc = _run_cli(
                            [sys.executable, "-m", "checker", str(path)],
                            seed, family, source)
                        self.assertNotIn("Traceback", proc.stderr, proc.stderr)
                        if family.startswith("rank_"):
                            # Checker parses `::` (no exit-2 parse
                            # error) but does not model Mutex/Guard/
                            # lock: exit 1 with UNKNOWN_NAME subset
                            # diagnostics for both legal and inverted
                            # (there are no rank rules in the checker).
                            self.assertEqual(
                                proc.returncode, 1,
                                f"seed={seed} family={family}\n{source}\n"
                                f"stdout={proc.stdout!r} stderr={proc.stderr!r}")
                            self.assertIn("UNKNOWN_NAME", proc.stderr)
                            self.assertNotIn("parse error:", proc.stderr)
                        else:
                            self.assertEqual(
                                proc.returncode, 0,
                                f"seed={seed} family={family}\n{source}\n"
                                f"stdout={proc.stdout!r} stderr={proc.stderr!r}")


if __name__ == "__main__":
    unittest.main()
