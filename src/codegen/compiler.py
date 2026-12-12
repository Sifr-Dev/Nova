"""Nova -> direct-ELF compiler.

Two lowering paths, both emitting direct x86-64 ELF (the strict
profile of ``tools/elf_check.py``; no assembler/linker needed):

1. **Legacy literal path** (unchanged byte-for-byte): a lone
   ``fn main()`` whose body is only ``print(<string|int|bool
   literal>);`` statements, an optional ``return <int literal>;`` /
   bare ``return;``, and an optional int-literal tail. All prints are
   concatenated into one stdout payload handed to
   ``tools/elf_emitter.emit`` (vendored fallback when the tool is
   absent). ``lower_source`` returns a :class:`CompiledProgram`.

2. **General path** (:class:`MachineProgram`): real machine code via
   ``tools/elf_emitter.Assembler`` (vendored fallback copy when the
   tool is absent), for programs using the wider subset sketched
   below. ``lower_source`` returns a :class:`MachineProgram` whose
   ``to_bytes()`` emits the ELF. Everything else is a
   ``CodegenError``; syntax errors propagate as the checker parser's
   ``ParseError``.

Semantics mirror the oracle (``src/oracle``) for these programs: each
``print(x)`` emits ``Display(x)`` followed by ``"\\n"`` on stdout, in
source order; falling off the end (or a bare ``return;``) exits 0.

General subset::

    fn name(p: i64, ...) [-> i64] [!{...}] { stmts... [tail-expr] }

  * any number of ``i64`` functions (max 6 params; SysV register
    calling convention RDI/RSI/RDX/RCX/R8/R9, result in RAX),
    recursion included; ``fn main`` is the entry point and its
    return value becomes the exit status (low 8 bits, as on Unix);
  * statements: ``let [mut] x [: i64] = e;``, ``x = e;``, expression
    statements (calls, ``if``/block expressions), ``return [e];``,
    ``while e { ... }`` with ``break``/``continue``; a block tail
    expression is the block's value;
  * expressions: i64/bool literals, variables, calls, ``+ - * / %``
    (signed; checked like the oracle: overflow, division/modulo by
    zero, ``INT64_MIN / -1`` and ``-INT64_MIN`` trap with exit code
    101, never wrap, never fault), comparisons, short-circuit
    ``&&``/``||``, unary ``-``/``!``, ``if`` expressions and block
    expressions;
  * structs: ``struct Name { f: T, ... }`` with field types ``i64``/
    ``Bool``, a declared struct, or a declared enum (no array/unit
    fields, no generics, no recursive by-value cycles). Layout is
    declaration order, 8-byte slots: field *k* at offset ``8*k``
    (nested composites occupy their full size). Construction is
    ``Name { f: e, ... }`` (any field order, shorthand ``Name { f }``
    for a same-named variable), access ``p.f`` / ``r.origin.x``, and
    field assignment ``p.f = e;``. Structs are values: ``let``/assign
    copies the whole region;
  * enums + ``match``: ``enum Name { .Ctor(T, ...), .Unit }``
    (tuple/unit payloads of the same field types; struct-style
    variants rejected), construction ``.Ctor(args)`` / ``.Unit``
    (resolved against an expected enum type, else the unique enum
    declaring the variant -- ambiguous names are rejected), layout
    ``{ tag: i64, payload }`` with tag = variant index.
    ``match scrut { pat | pat when guard => result, ... }`` with
    ``.Ctor``/binding/``_``/literal/struct patterns, ``when`` guards,
    and ``name @ pat`` bindings; tuple/mode patterns and ``fail``
    arms are rejected, and non-exhaustive matches are rejected at
    compile time;
  * sequences + ``for``: list literals ``[e, ...]`` of i64/Bool,
    ``Array[i64, N]`` and rectangular ``Tensor[i64, shape]`` values,
    bounds-checked flat/multi-index reads and writes, and the bounded
    ``Vec<i64>`` constructor/push used by the bootstrap examples.
    ``for`` accepts sequences, ranges and ``chars(s)`` (Unicode scalar
    order, no normalization); ``break``/``continue`` work in all three.
    Arrays as ``fn`` parameters/returns use the value ABI below. Slices
    are rejected;
  * text: ``str`` is a length-prefixed UTF-8 literal value, and owned
    ``String`` has inline growable storage (256-byte bootstrap cap).
    ``len`` counts UTF-8 bytes (Tensor/Vec/Array length is elements),
    interpolation ``"{expr}"`` formats i64/Bool/str/String left-to-right
    into an owned String, and mutable ``push_str``/``push`` append text
    or one scalar. Printing any of these values uses Display;
  * ``Result<T, E>`` is a builtin tag+payload enum (``Ok`` = tag 0,
    ``Err`` = tag 1, payload at offset 8), built by ``Ok(e)``/``Err(e)``
    against an expected Result type. ``e?`` unwraps Ok and propagates a
    matching Err; ``fail e;``/fail arms construct Err directly.
    ``reshape_checked[Target](seq)`` synthesizes ``Result<Target, str>``
    and returns Err on a length mismatch. A Result-returning ``main``
    maps Ok to exit 0 and Err to exit 1; legacy i64/Unit main is
    unchanged;
  * ``Option<T>`` reuses the same enum machinery (``Some`` = tag 0,
    ``None`` = tag 1, payload at offset 8). Bare ``Some(x)``/``None``
    and dotted constructors work in values, parameters, returns and
    exhaustive ``match`` expressions. As with user enums, an ambiguous
    constructor without an expected type is rejected;
  * a deliberately small **cooperative inline** concurrency subset:
    ``scope`` owns direct ``let h[: Handle<T>] = spawn { ... };``
    statements; the spawn body is a structured task that does *not*
    run at the spawn statement. ``h.join()`` is a suspension barrier:
    it runs a still-pending child to completion at that point and
    consumes the handle (a second execution traps exit 101, like the
    oracle's double-join trap; the body never re-runs). Scope exit
    auto-joins every still-pending child once, in spawn order, before
    delivering the scope value; the first undelivered
    ``Result<_, E>`` child ``Err`` (in spawn order) then propagates
    when the enclosing function returns a matching ``Result`` and
    cancels the remaining pending siblings (their bodies do not run).
    An explicitly joined child's value -- including an ``Err`` -- is
    delivered only at that join. Handles are scope-bound: they may
    only be used as a ``join()`` receiver inside their owning scope
    (no copying, storing, passing, or returning). This is sequential
    inline code on the parent frame, **not** detached or native
    concurrency and not oracle fibres: bodies run whole at
    join/scope-exit barriers, so side-effect interleaving at
    ``sleep``/channel checkpoints diverges from the oracle's
    deterministic interleaving (documented divergence; results are
    the same for programs whose children do not interleave through
    shared checkpoints). Nested scopes/tasks, child capture of
    handles, and abrupt ``return``/``fail``/``?`` (and loop control
    targeting a loop outside) crossing a scope/task boundary are
    outside the subset. Channels, select, shield, deadlines/sleep,
    and detached spawning are not implemented.

Composite ABI (internal convention, consistent caller/callee): a
struct/enum/array parameter is passed as a pointer (in its SysV
register) to the caller's value and copied into the callee frame on
entry; a composite return uses a hidden first argument (RDI)
pointing at the caller's destination (sret), so params + sret must
fit the 6 argument registers. ``fn main`` may not return a composite
except ``Result<T, E>`` (entry maps Ok->0, Err->1; see above).
``print`` still accepts only scalar/string/Bool-typed expressions.

General codegen is naive by design: parameters/locals live in
``[rbp - slot]`` stack slots, binary operands are spilled with
``push``/``pop`` around the right-hand side, results flow through
RAX (RCX holds the right operand), and ``print(e)`` for i64 ``e``
uses a runtime itoa over a stack scratch buffer (one ``write(2)``;
string payloads are embedded data and a ``Bool``-typed ``e`` prints
``true``/``false``). Name resolution is a flat
per-function scope (``let`` shadows, does not escape its block).
Types/effects are parsed; only the i64 restriction is enforced --
no full type checking.

Optimisation levels (``opt_level`` parameter / CLI ``-O``):

* ``-O0`` (default): the naive shape above (stack slots,
  ``push``/``pop`` spills; checked arithmetic traps exit 101).
  One correction vs the historical code: ``||`` with a truthy left
  operand used to load 0 (see ``_gen_binary``); it now loads 1,
  matching the oracle.
* ``-O1``: only semantics-preserving, local rewrites, in order:
  (a) constant folding of literal expressions
  (:mod:`codegen.folding` -- checked i64 arithmetic: only
  in-range results fold, truncating division, and every trapping
  case (overflow, ``/0``, ``INT64_MIN / -1``, ``-INT64_MIN``) is
  left unfolded so the runtime trap fires exactly as at ``-O0``;
  side-effecting operands are never dropped except where
  short-circuit semantics already skip them); (b) binary-op
  peepholes (each preserving the overflow-trap check) -- an
  immediate RHS for ``+``/``-``/comparisons uses the assembler's
  ALU-immediate forms, and a simple RHS (literal, variable, ``-var``)
  is loaded straight into RCX instead of the ``push``/``pop`` spill.
  Locals stay in stack slots; there is still no register allocation,
  inlining, or loop transformation. The legacy literal path ignores
  the level (its payload is already exact).
* ``-O2``: -O1 plus a conservative loop-local register allocation
  (:mod:`codegen.regalloc`): a whole-function planner accepts only
  straight-line / ``while`` code over explicitly ``i64``/``Bool``-
  annotated ``let`` bindings, direct calls to scalar-signature
  functions, and ``print`` of scalar expressions; anything else
  (``if``/``for``/``match``, composites, address-of, ``scope``,
  unannotated lets, ...) disables allocation for that function and
  it falls back to stack slots exactly as at -O1. At most three
  bindings (RBX/R12/R13, callee-saved, saved/restored in the
  prologue/epilogue of allocating functions) stay register-resident
  for their whole lexical interval; all other bindings keep stack
  slots. Because the registers are callee-saved and no other emitted
  path touches them, no spill is needed at calls. See
  ``OPTIMIZATIONS.md`` beside this file for the cost model, the
  rejected alternatives (``setcc``), and measured numbers.

Canonical example (``examples/fib.nova``,
prints ``55``)::

    fn fib(n: i64) -> i64 {
        if n < 2 { return n; }
        return fib(n - 1) + fib(n - 2);
    }
    fn main() { print(fib(10)); }
"""
from __future__ import annotations

import copy
import importlib
import importlib.util
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

# Sibling front-end (src/checker). Insert src/ so this works under
# `PYTHONPATH=src`, plain `python3 -m codegen`, and direct imports.
_SRC_DIR = Path(__file__).resolve().parents[1]
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from checker import ast_nodes as _A  # noqa: E402
from checker.lexer import ParseError  # noqa: E402  (re-exported)
from checker.parser import parse as _parse  # noqa: E402

try:  # package import (normal: `codegen.compiler`)
    from .folding import INT64_MIN, fold_expr, literal_value, wrap_i64
except ImportError:  # direct-module load fallback
    from folding import INT64_MIN, fold_expr, literal_value, wrap_i64  # noqa: F401,E402

try:  # codegen-local array/for/text frontend additions (see frontend.py)
    from .frontend import (
        ArrayLit, ArrayType, CharLit, For, Index, InterpStr, RangeExpr,
        TensorIndex, parse_extended,
    )
    from .regalloc import plan_loop_registers
except ImportError:  # direct-module load fallback
    from frontend import (  # noqa: F401,E402
        ArrayLit, ArrayType, CharLit, For, Index, InterpStr, RangeExpr,
        TensorIndex, parse_extended,
    )
    from regalloc import plan_loop_registers  # noqa: E402

# Checker-AST ranges (checker.ast_nodes.RangeExpr) and frontend ranges
# (frontend.RangeExpr) are distinct classes with identical fields; the
# checker parser now accepts ranges, so _analyze_for/_gen_for must
# recognise both (the frontend fallback only fires for unparsed forms).
_RANGE_TYPES = (RangeExpr, _A.RangeExpr)

__all__ = [
    "CodegenError",
    "CompiledProgram",
    "MachineProgram",
    "ParseError",
    "compile_file",
    "compile_source",
    "compile_program",
    "default_output_path",
    "fold_expr",
    "lower_source",
    "wrap_i64",
]


class CodegenError(Exception):
    """Source parsed but is outside the codegen subset (or the exit
    code is not representable). CLI exit code 2, like a parse error."""


def _check_opt_level(opt_level: int) -> int:
    if opt_level not in (0, 1, 2):
        raise CodegenError(
            f"unsupported opt_level {opt_level!r} (want 0, 1 or 2; "
            "see module docstring 'Optimisation levels')")
    return opt_level


@dataclass(frozen=True)
class CompiledProgram:
    """Lowered program: exact stdout payload + process exit code."""

    output: bytes  # every print's Display text + "\n", concatenated
    exit_code: int  # 0..255 (enforced by lower_source)

    @property
    def payload(self) -> bytes:
        return self.output

    def to_bytes(self) -> bytes:
        """The direct ELF64 executable bytes for this program."""
        return _emit_elf(self.output, self.exit_code)

    @property
    def elf_bytes(self) -> bytes:
        return self.to_bytes()


# ---------------------------------------------------------------- lowering

def _const_int(expr, what: str) -> int:
    """Value of an int-literal expression (unary `-` allowed)."""
    if isinstance(expr, _A.IntLit):
        return expr.value
    if isinstance(expr, _A.Unary) and expr.op == "-":
        return -_const_int(expr.operand, what)
    raise CodegenError(
        f"{what} requires an int literal, got {type(expr).__name__} "
        "(subset: literals only, no variables or arithmetic)")


def _display_bytes(expr) -> bytes:
    """Oracle Display text (no newline) for a literal print argument."""
    if isinstance(expr, _A.StrLit):
        return expr.value.encode("utf-8")
    if isinstance(expr, _A.BoolLit):
        return b"true" if expr.value else b"false"
    if isinstance(expr, (_A.IntLit, _A.Unary)):
        return str(_const_int(expr, "print argument")).encode("ascii")
    raise CodegenError(
        f"unsupported print argument {type(expr).__name__} "
        "(subset: string, int, or bool literal)")


def _check_exit_code(code: int, what: str) -> int:
    if not 0 <= code <= 0xFF:
        raise CodegenError(
            f"{what} {code} is not a valid exit code (must be 0..255; "
            "the OS truncates exit status to 8 bits)")
    return code


def _is_legacy_program(decls) -> bool:
    """True iff `decls` fit the legacy literal path exactly (module
    docstring path 1): one param-less main, straight-line literal
    prints, optional literal return/tail. Anything else -- however
    close -- goes through the general path, which has its own
    (clearer) errors for constructs outside its subset."""
    if len(decls) != 1:
        return False
    main = decls[0]
    if not isinstance(main, _A.FnDecl):
        return False
    if main.name != "main" or main.params:
        return False
    # A Result-returning main goes through the general path even when
    # its body is literal prints only (Ok(_) -> exit 0 mapping and
    # `return <int>;` must not be treated as an i64 exit code).
    if isinstance(main.ret, _A.PathType) and main.ret.name == "Result":
        return False
    for stmt in main.body.stmts:
        if isinstance(stmt, _A.Return):
            if stmt.value is None:
                return True
            try:
                _const_int(stmt.value, "return value")
            except CodegenError:
                return False
            return True  # statements after return are unreachable
        if isinstance(stmt, _A.ExprStmt):
            expr = stmt.expr
            if not (isinstance(expr, _A.Call)
                    and isinstance(expr.callee, _A.Var)
                    and expr.callee.name == "print"
                    and len(expr.args) == 1):
                return False
            try:
                _display_bytes(expr.args[0])
            except CodegenError:
                return False
            continue
        return False
    if main.body.tail is None:
        return True
    try:
        _const_int(main.body.tail, "tail expression")
    except CodegenError:
        return False
    return True


def _lower_legacy_decls(decls) -> CompiledProgram:
    """Legacy lowering of already-parsed declarations (path 1)."""
    mains = [d for d in decls if d.name == "main"]
    if not mains:
        raise CodegenError("program has no fn main()")
    if len(mains) > 1:
        raise CodegenError("duplicate fn main() definitions")
    if len(decls) != 1:
        other = next(d.name for d in decls if d.name != "main")
        raise CodegenError(
            f"unsupported: only fn main() is supported, found fn {other!r}")
    main = mains[0]
    if main.params:
        raise CodegenError("fn main() must take no parameters")

    payload = bytearray()
    exit_code = 0
    returned = False
    for stmt in main.body.stmts:
        if isinstance(stmt, _A.Return):
            if stmt.value is not None:
                exit_code = _check_exit_code(
                    _const_int(stmt.value, "return value"), "return value")
            returned = True
            break  # statements after return are unreachable
        if isinstance(stmt, _A.ExprStmt):
            expr = stmt.expr
            if not isinstance(expr, _A.Call):
                raise CodegenError(
                    f"unsupported statement ExprStmt "
                    f"({type(expr).__name__}) "
                    "(subset: print(<literal>); only)")
            callee = expr.callee
            if not (isinstance(callee, _A.Var) and callee.name == "print"):
                name = callee.name if isinstance(callee, _A.Var) \
                    else type(callee).__name__
                raise CodegenError(
                    f"unsupported call to {name!r} (subset: print(<literal>); only)")
            if len(expr.args) != 1:
                raise CodegenError(
                    f"print takes 1 argument, got {len(expr.args)}")
            payload += _display_bytes(expr.args[0]) + b"\n"
            continue
        raise CodegenError(
            f"unsupported statement {type(stmt).__name__} in fn main "
            "(subset: print(<literal>); and return <int>; only)")
    if not returned and main.body.tail is not None:
        exit_code = _check_exit_code(
            _const_int(main.body.tail, "tail expression"), "tail expression")
    return CompiledProgram(bytes(payload), exit_code)


@dataclass(frozen=True)
class MachineProgram:
    """Program lowered to real machine code (general path, path 2).

    ``decls`` are the parsed checker AST declarations; ``to_bytes()``
    (re)generates the direct ELF deterministically. Validation of the
    program-level subset rules happens eagerly in ``__post_init__``.
    ``opt_level`` selects the optimisation level (0 = naive, the
    default; 1 = constant folding + binary-op peepholes; 2 = -O1
    plus conservative loop-local register allocation, see the
    module docstring).
    """

    decls: tuple
    opt_level: int = 0

    def __post_init__(self):
        _check_opt_level(self.opt_level)
        _validate_general_program(self.decls)

    def to_bytes(self) -> bytes:
        """The direct ELF64 executable bytes for this program."""
        return _generate_general_elf(self.decls, opt_level=self.opt_level)

    @property
    def elf_bytes(self) -> bytes:
        return self.to_bytes()


def _contains_interpolation(root) -> bool:
    """Whether checker parsing hid a string hole inside a plain StrLit."""
    stack = [root]
    while stack:
        obj = stack.pop()
        if isinstance(obj, _A.StrLit) and ("{" in obj.value or "}" in obj.value):
            return True
        if isinstance(obj, (list, tuple)):
            stack.extend(obj)
        elif hasattr(obj, "__dict__"):
            stack.extend(vars(obj).values())
    return False


def lower_source(source: str, *, opt_level: int = 0):
    """Parse + lower `source`.

    Returns :class:`CompiledProgram` for legacy-literal programs
    (exact stdout payload + exit code known at compile time; the
    legacy path ignores `opt_level`) and :class:`MachineProgram`
    for general-subset programs (value computed by the emitted code
    at runtime). Both expose ``to_bytes()`` / ``elf_bytes``. Raises
    ``ParseError`` for syntax errors and ``CodegenError`` for
    anything outside both subsets (or an unsupported `opt_level`).
    """
    _check_opt_level(opt_level)
    try:
        decls = _parse(source)
    except ParseError as first_error:
        # Range iterations (`for i in lo..hi`) are still outside the
        # checker subset; retry through the codegen-local extended
        # frontend (frontend.py) and surface the original error if
        # that also fails. (Checker-parsed array/for forms are
        # canonicalised in _validate_extended_program instead.)
        try:
            decls = parse_extended(source)
        except ParseError:
            raise first_error from None
        return MachineProgram(tuple(decls), opt_level=opt_level)
    if _contains_interpolation(decls):
        # Reparse with the codegen-local hole-aware lexer. The checker AST is
        # otherwise unchanged; interpolation becomes InterpStr + hole exprs.
        decls = parse_extended(source)
    if _is_legacy_program(decls):
        return _lower_legacy_decls(decls)
    return MachineProgram(tuple(decls), opt_level=opt_level)


# ---------------------------------------------------------------- ELF emit

_elf_emitter_cache = ...


def _load_elf_emitter():
    """`tools/elf_emitter.py` module if present, else None (fallback)."""
    global _elf_emitter_cache
    if _elf_emitter_cache is not ...:
        return _elf_emitter_cache
    module = None
    tool = Path(__file__).resolve().parents[2] / "tools" / "elf_emitter.py"
    if tool.is_file():
        spec = importlib.util.spec_from_file_location(
            "_nova_tools_elf_emitter", tool)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    else:
        try:
            module = importlib.import_module("elf_emitter")
        except ImportError:
            module = None
    _elf_emitter_cache = module
    return module


def _wrap_fallback_code(code: bytes, entry_offset: int = 0) -> bytes:
    """Vendored copy of tools/elf_emitter._wrap (strict ELF layout)."""
    if not code:
        raise CodegenError("cannot emit an empty program")
    if not 0 <= entry_offset < len(code):
        raise CodegenError(f"entry_offset {entry_offset} outside code")
    total = 64 + 2 * 56 + len(code)
    ident = b"\x7fELF" + bytes([2, 1, 1, 0, 0]) + b"\x00" * 7
    ehdr = struct.pack("<16sHHIQQQIHHHHHH", ident, 2, 62, 1,
                       0x400000 + 64 + 2 * 56 + entry_offset, 64, 0, 0, 64,
                       56, 2, 0, 0, 0)
    phdrs = (
        struct.pack("<IIQQQQQQ", 1, 5, 0, 0x400000, 0x400000,
                    total, total, 0x1000)                     # PT_LOAD R+X
        + struct.pack("<IIQQQQQQ", 0x6474E551, 6, 0, 0, 0, 0, 0, 16)
    )  # PT_GNU_STACK R+W
    return ehdr + phdrs + bytes(code)


def _emit_fallback(message: bytes | None, exit_code: int) -> bytes:
    """Vendored copy of tools/elf_emitter's layout, used only when the
    tool is absent: base 0x400000, one R+X PT_LOAD + PT_GNU_STACK,
    optional write(1, msg, len) syscall, then exit(exit_code)."""
    code = bytearray()
    if message is not None:
        code += b"\xb8\x01\x00\x00\x00"          # mov eax, SYS_write (1)
        code += b"\xbf\x01\x00\x00\x00"          # mov edi, 1 (stdout)
        lea_at = len(code)
        code += b"\x48\x8d\x35\x00\x00\x00\x00"  # lea rsi, [rip+disp32]
        code += b"\xba" + struct.pack("<I", len(message))  # mov edx, len
        code += b"\x0f\x05"                      # syscall
    code += b"\xb8\x3c\x00\x00\x00"              # mov eax, SYS_exit (60)
    code += b"\xbf" + struct.pack("<I", exit_code)  # mov edi, exit_code
    code += b"\x0f\x05"                          # syscall
    if message is not None:
        struct.pack_into("<i", code, lea_at + 3,
                         len(code) - (lea_at + 7))
        code += message
    return _wrap_fallback_code(bytes(code))


def _emit_elf(payload: bytes, exit_code: int) -> bytes:
    module = _load_elf_emitter()
    try:
        if module is not None:
            if payload:
                return module.emit(payload, exit_code)
            return module.emit_exit(exit_code)
        return _emit_fallback(payload or None, exit_code)
    except ValueError as e:  # e.g. exit code out of range (direct calls)
        raise CodegenError(str(e)) from e


# ------------------------------------------------------ fallback assembler
# Vendored copy of tools/elf_emitter.Assembler (same encodings, same
# output bytes), used only when tools/elf_emitter.py is absent. The
# general compiler below is written against this interface; a test
# asserts both assemblers produce identical bytes for fib.

RAX, RCX, RDX, RBX, RSP, RBP, RSI, RDI = range(8)
R8, R9, R10, R11, R12, R13, R14, R15 = range(8, 16)
ARG_REGS = (RDI, RSI, RDX, RCX, R8, R9)
_LOOP_REGS = (RBX, R12, R13)  # callee-saved; -O2 loop-local allocation only

CC_O, CC_NO, CC_B, CC_AE, CC_E, CC_NE, CC_BE, CC_A = range(8)
CC_S, CC_NS, CC_P, CC_NP, CC_L, CC_GE, CC_LE, CC_G = range(8, 16)

_FB_SYSCALL = b"\x0f\x05"


def _fb_rex(w=False, r=False, b=False) -> bytes:
    return bytes([0x40 | (0x08 if w else 0) | (0x04 if r else 0)
                  | (0x01 if b else 0)])


def _fb_modrm(mod: int, reg: int, rm: int) -> int:
    return ((mod & 3) << 6) | ((reg & 7) << 3) | (rm & 7)


class _FallbackAssembler:
    """See tools/elf_emitter.Assembler (identical encodings)."""

    def __init__(self):
        self.code = bytearray()
        self.data = bytearray()
        self.labels: dict[str, int] = {}
        self.data_labels: dict[str, int] = {}
        self._fixups: list[tuple[int, str]] = []

    def emit(self, blob: bytes):
        self.code += blob
        return self

    def label(self, name: str):
        if name in self.labels or name in self.data_labels:
            raise ValueError(f"duplicate label {name!r}")
        self.labels[name] = len(self.code)
        return self

    def data_label(self, name: str, payload: bytes):
        if name in self.labels or name in self.data_labels:
            raise ValueError(f"duplicate label {name!r}")
        self.data_labels[name] = len(self.data)
        self.data += payload
        return self

    def _rel32(self, label: str):
        self._fixups.append((len(self.code), label))
        self.code += b"\x00\x00\x00\x00"
        return self

    def finish(self) -> bytes:
        out = bytearray(self.code)
        for pos, name in self._fixups:
            if name in self.labels:
                target = self.labels[name]
            elif name in self.data_labels:
                target = len(self.code) + self.data_labels[name]
            else:
                raise ValueError(f"undefined label {name!r}")
            disp = target - (pos + 4)
            if not -2**31 <= disp < 2**31:
                raise ValueError(f"rel32 out of range to {name!r}")
            struct.pack_into("<i", out, pos, disp)
        return bytes(out) + bytes(self.data)

    def mov_r64_imm(self, reg: int, value: int):
        if -2**31 <= value < 2**31:
            self.code += _fb_rex(w=True, b=reg >= 8)
            self.code += bytes([0xC7, _fb_modrm(3, 0, reg)])
            self.code += struct.pack("<i", value)
        elif -2**63 <= value < 2**64:
            self.code += _fb_rex(w=True, b=reg >= 8)
            self.code += bytes([0xB8 + (reg & 7)])
            self.code += struct.pack("<Q", value & 0xFFFFFFFFFFFFFFFF)
        else:
            raise ValueError(f"immediate out of range: {value!r}")
        return self

    def mov_r64_r64(self, dst: int, src: int):
        self.code += _fb_rex(w=True, r=src >= 8, b=dst >= 8)
        self.code += bytes([0x89, _fb_modrm(3, src, dst)])
        return self

    def _mem(self, opcode: int, reg: int, base: int, disp: int):
        self.code += _fb_rex(w=True, r=reg >= 8, b=base >= 8)
        self.code += bytes([opcode])
        if disp == 0 and (base & 7) != 5:
            mod, tail = 0, b""
        elif -128 <= disp <= 127:
            mod, tail = 1, struct.pack("<b", disp)
        else:
            mod, tail = 2, struct.pack("<i", disp)
        sib = b"\x24" if (base & 7) == 4 else b""
        self.code += bytes([_fb_modrm(mod, reg, base)]) + sib + tail
        return self

    def mov_r64_load(self, dst: int, base: int, disp: int):
        return self._mem(0x8B, dst, base, disp)

    def mov_r64_store(self, base: int, disp: int, src: int):
        return self._mem(0x89, src, base, disp)

    def lea_r64_mem(self, dst: int, base: int, disp: int):
        return self._mem(0x8D, dst, base, disp)

    def lea_r64_label(self, dst: int, name: str):
        self.code += _fb_rex(w=True, r=dst >= 8)
        self.code += bytes([0x8D, _fb_modrm(0, dst, 5)])
        return self._rel32(name)

    def push_r64(self, reg: int):
        if reg >= 8:
            self.code += b"\x41"
        self.code += bytes([0x50 + (reg & 7)])
        return self

    def pop_r64(self, reg: int):
        if reg >= 8:
            self.code += b"\x41"
        self.code += bytes([0x58 + (reg & 7)])
        return self

    def push_imm(self, value: int):
        if -128 <= value <= 127:
            self.code += b"\x6a" + struct.pack("<b", value)
        elif -2**31 <= value < 2**31:
            self.code += b"\x68" + struct.pack("<i", value)
        else:
            raise ValueError(f"push_imm out of range: {value!r}")
        return self

    def _alu_r64_r64(self, opcode: int, dst: int, src: int):
        self.code += _fb_rex(w=True, r=src >= 8, b=dst >= 8)
        self.code += bytes([opcode, _fb_modrm(3, src, dst)])
        return self

    def add_r64_r64(self, dst, src):
        return self._alu_r64_r64(0x01, dst, src)

    def sub_r64_r64(self, dst, src):
        return self._alu_r64_r64(0x29, dst, src)

    def cmp_r64_r64(self, dst, src):
        return self._alu_r64_r64(0x39, dst, src)

    def test_r64_r64(self, dst, src):
        return self._alu_r64_r64(0x85, dst, src)

    def xor_r64_r64(self, dst, src):
        return self._alu_r64_r64(0x31, dst, src)

    def _alu_r64_imm(self, ext: int, reg: int, value: int):
        self.code += _fb_rex(w=True, b=reg >= 8)
        if -128 <= value <= 127:
            self.code += bytes([0x83, _fb_modrm(3, ext, reg)])
            self.code += struct.pack("<b", value)
        elif -2**31 <= value < 2**31:
            self.code += bytes([0x81, _fb_modrm(3, ext, reg)])
            self.code += struct.pack("<i", value)
        else:
            raise ValueError(f"imm32 out of range: {value!r}")
        return self

    def add_r64_imm(self, reg, value):
        return self._alu_r64_imm(0, reg, value)

    def sub_r64_imm(self, reg, value):
        return self._alu_r64_imm(5, reg, value)

    def cmp_r64_imm(self, reg, value):
        return self._alu_r64_imm(7, reg, value)

    def _unary_r64(self, ext: int, reg: int):
        self.code += _fb_rex(w=True, b=reg >= 8)
        self.code += bytes([0xF7, _fb_modrm(3, ext, reg)])
        return self

    def neg_r64(self, reg):
        return self._unary_r64(3, reg)

    def not_r64(self, reg):
        return self._unary_r64(2, reg)

    def div_r64(self, reg):
        return self._unary_r64(6, reg)

    def idiv_r64(self, reg):
        return self._unary_r64(7, reg)

    def imul_r64_r64(self, dst, src):
        self.code += _fb_rex(w=True, r=dst >= 8, b=src >= 8)
        self.code += b"\x0f\xaf" + bytes([_fb_modrm(3, dst, src)])
        return self

    def cqo(self):
        self.code += b"\x48\x99"
        return self

    def inc_r64(self, reg):
        self.code += _fb_rex(w=True, b=reg >= 8)
        self.code += bytes([0xFF, _fb_modrm(3, 0, reg)])
        return self

    def dec_r64(self, reg):
        self.code += _fb_rex(w=True, b=reg >= 8)
        self.code += bytes([0xFF, _fb_modrm(3, 1, reg)])
        return self

    def setcc_r64(self, cc: int, reg: int):
        self.xor_r64_r64(reg, reg)
        if reg >= 8:
            self.code += b"\x41"
        self.code += bytes([0x0F, 0x90 + cc, _fb_modrm(3, 0, reg)])
        return self

    def movzx_r64_r32(self, dst, src):
        self.code += _fb_rex(w=True, r=src >= 8, b=dst >= 8)
        self.code += b"\x0f\xb7" + bytes([_fb_modrm(3, src, dst)])
        return self

    def store_byte_r64(self, ptr: int, src8: int):
        if (ptr & 7) == 4:
            raise ValueError("byte store through rsp/r12 needs a SIB byte")
        self.code += _fb_rex(r=src8 >= 8, b=ptr >= 8)
        self.code += bytes([0x88, _fb_modrm(0, src8, ptr)])
        return self

    def store_byte_imm(self, ptr: int, value: int):
        if (ptr & 7) == 4:
            raise ValueError("byte store through rsp/r12 needs a SIB byte")
        if not 0 <= value <= 0xFF:
            raise ValueError(f"byte out of range: {value!r}")
        self.code += _fb_rex(b=ptr >= 8)
        self.code += bytes([0xC6, _fb_modrm(0, 0, ptr), value])
        return self

    def jmp(self, name: str):
        self.code += b"\xe9"
        return self._rel32(name)

    def call(self, name: str):
        self.code += b"\xe8"
        return self._rel32(name)

    def jcc(self, cc: int, name: str):
        self.code += bytes([0x0F, 0x80 + cc])
        return self._rel32(name)

    def ret(self):
        self.code += b"\xc3"
        return self

    def leave(self):
        self.code += b"\xc9"
        return self

    def syscall(self):
        self.code += _FB_SYSCALL
        return self

    def nop(self):
        self.code += b"\x90"
        return self


# ------------------------------------------------------- general codegen
# Naive stack-machine-ish lowering over the assembler interface above:
# expression results in RAX, right operands in RCX (left operand pushed
# on the stack while the right side -- which may call -- is evaluated),
# locals/params in [rbp - slot] slots, call arguments pushed then
# popped into SysV argument registers in reverse order.

_CMP_CC = {"==": CC_E, "!=": CC_NE, "<": CC_L,
           "<=": CC_LE, ">": CC_G, ">=": CC_GE}
_ENTRY_LABEL = "__nova_entry"
_TRAP_LABEL = "__nova_trap101"
_I64_MIN = -(2**63)


def _emit_load_byte(asm, dst: int, base: int, disp: int = 0) -> None:
    """movzx dst32, byte [base+disp] (available on both assembler backends)."""
    asm.emit(_fb_rex(r=dst >= 8, b=base >= 8) + b"\x0f\xb6")
    if disp == 0 and (base & 7) != 5:
        mod, tail = 0, b""
    elif -128 <= disp <= 127:
        mod, tail = 1, struct.pack("<b", disp)
    else:
        mod, tail = 2, struct.pack("<i", disp)
    sib = b"\x24" if (base & 7) == 4 else b""
    asm.emit(bytes([_fb_modrm(mod, dst, base)]) + sib + tail)


def _emit_and_imm8(asm, reg: int, value: int) -> None:
    """and reg, imm8 (sign-extended by the processor, as required for masks)."""
    if not 0 <= value <= 255:
        raise ValueError("and imm8 out of range")
    asm.emit(_fb_rex(w=True, b=reg >= 8)
             + bytes([0x83, _fb_modrm(3, 4, reg), value]))


def _type_name(ty) -> str:
    if ty is None:
        return "()"
    if isinstance(ty, _A.PathType):
        return ty.name
    if isinstance(ty, _A.TupleType):
        return "()" if not ty.elems else "(...)"
    if isinstance(ty, _A.RefType):
        return "&T"
    return type(ty).__name__


def _check_i64_type(ty, what: str, *, allow_unit: bool = False) -> None:
    if ty is None:
        return
    if isinstance(ty, _A.PathType) and ty.name == "i64":
        return
    if allow_unit and isinstance(ty, _A.TupleType) and not ty.elems:
        return
    raise CodegenError(
        f"{what} must be i64 in the codegen subset, got {_type_name(ty)!r}")


# --- extended type representation -------------------------------------
# Types are tuples: ("i64",) scalar (int/Bool share the slot), ("unit",),
# ("str",) a pointer to length-prefixed UTF-8 data, ("char",) a Unicode scalar,
# ("string",) an owned inline UTF-8 buffer, ("struct", name), ("enum", name),
# ("array", elem, length), ("tensor", elem, shape), ("vec", elem), and internal
# range/chars iterable markers. Owned String/Vec storage is deliberately bounded
# in this bootstrap subset; exceeding it takes the usual exit-101 trap.
_SCALAR = ("i64",)
_UNIT = ("unit",)
_STR = ("str",)
_CHAR = ("char",)
_STRING = ("string",)
_VEC = ("vec", _SCALAR)
_RANGE = ("range",)
_CHARS = ("chars",)
_STRING_CAPACITY = 256
_VEC_CAPACITY = 64
_RESULT_PREFIX = "__nova_Result_"
_OPTION_PREFIX = "__nova_Option_"


def _is_unit_node(ty) -> bool:
    return ((isinstance(ty, _A.TupleType) and not ty.elems)
            or (isinstance(ty, _A.PathType) and ty.name == "Unit"))


def _const_type_arg_value(arg):
    """Integer value of a const type argument, else None. The checker
    parser represents `Array[i64, 3]`'s `3` as a `ConstTypeArg` (a
    const-binder spelling gives a str value, which is not a literal
    length); the frontend/synthetic spellings may be an `IntLit`."""
    if isinstance(arg, _A.ConstTypeArg):
        return arg.value if type(arg.value) is int else None
    if isinstance(arg, _A.IntLit):
        return arg.value
    return None


def _path_type_arg_nodes(ty) -> list:
    """All type arguments of a checker `PathType`: the angle form
    (`Array<i64, 3>`, in ``args``) plus the indexed square form
    (`Array[i64, 3]`, in ``square_args``)."""
    return list(getattr(ty, "args", []) or []) \
        + list(getattr(ty, "square_args", []) or [])


def _type_key(ty) -> str:
    """Canonical structural key for a type node (Result naming)."""
    if isinstance(ty, _A.PathType):
        key = ty.name
        for a in _path_type_arg_nodes(ty):
            key += "_" + _type_key(a)
        return key
    if isinstance(ty, _A.ConstTypeArg):
        return f"Const_{ty.value}"
    if isinstance(ty, _A.TupleType):
        return "Unit" if not ty.elems else \
            "Tuple_" + "_".join(_type_key(e) for e in ty.elems)
    if isinstance(ty, ArrayType):
        return f"Array_{_type_key(ty.elem)}_{ty.length}"
    if isinstance(ty, _A.RefType):
        return "Ref_" + _type_key(ty.inner)
    return type(ty).__name__


def _canonicalize_extended_node(node, _active=None):
    """Rebuild `node` with checker-parser array/for nodes rewritten to
    the codegen-frontend forms the general compiler understands.

    The checker parser now accepts list literals, single indexing,
    `for` over an array, and `Array[T, N]` (``square_args`` with a
    `ConstTypeArg` length), so `lower_source` no longer falls back to
    ``codegen.frontend`` for those programs. Canonicalise at the
    validation boundary instead, without mutating the caller's AST:
    ``ListLit`` -> `ArrayLit`, single-index checker `Index` ->
    frontend `Index`, checker `For` with a binding/wildcard pattern
    -> frontend `For`, checker `CharLit` -> frontend `CharLit`, and
    `Array[...]`/`Array<...>` with an integer
    length -> frontend `ArrayType`. Everything else is rebuilt
    unchanged (shallow-copied, children canonicalised); constructs
    the subset rejects (multi-index, non-binding `for` patterns,
    non-literal Array lengths) are left in checker form so the
    compiler rejects them as before.
    """
    if isinstance(node, list):
        return [_canonicalize_extended_node(v, _active) for v in node]
    if isinstance(node, tuple):
        return tuple(_canonicalize_extended_node(v, _active) for v in node)
    if isinstance(node, _A.ListLit):
        return ArrayLit(
            [_canonicalize_extended_node(e, _active) for e in node.elems],
            node.line, node.col)
    if isinstance(node, _A.Index):
        base = _canonicalize_extended_node(node.obj, _active)
        if len(node.indices) == 1:
            return Index(base,
                         _canonicalize_extended_node(node.indices[0], _active),
                         node.line, node.col)
        return TensorIndex(
            base, [_canonicalize_extended_node(i, _active)
                   for i in node.indices], node.line, node.col)
    if (isinstance(node, _A.Call) and isinstance(node.callee, _A.Var)
            and node.callee.name == "Some"):
        # Bare Option constructors have the same representation and
        # expected-type resolution as their dotted spellings. Do this at
        # the canonical AST boundary so every enum path (ABI, temporaries,
        # layout and match) is shared rather than special-cased in codegen.
        return _A.CtorExpr(
            "Some", [_canonicalize_extended_node(a, _active)
                     for a in node.args], None, False, node.line, node.col)
    if (isinstance(node, _A.Var) and node.name == "None"
            and not node.type_args
            and tuple(getattr(node, "segments", ()) or ()) in ((), ("None",))):
        return _A.CtorExpr("None", None, None, False,
                           node.line, node.col)
    if isinstance(node, _A.CharLit):
        # The checker and codegen-local frontends have distinct CharLit
        # classes; the generator only understands the frontend one.
        # Without this, standalone char literals on the checker-first
        # route (print('x'), c == 'é', String.push('é')) were rejected
        # even though interpolated programs (reparsed extended) worked.
        return CharLit(node.value, node.line, node.col)
    if isinstance(node, _A.For) and isinstance(
            node.pattern, (_A.BindingPat, _A.WildcardPat)):
        var = node.pattern.name \
            if isinstance(node.pattern, _A.BindingPat) else None
        return For(var,
                   _canonicalize_extended_node(node.iter, _active),
                   _canonicalize_extended_node(node.body, _active),
                   node.line, node.col)
    if isinstance(node, _A.PathType) and node.name == "Array":
        arg_nodes = _path_type_arg_nodes(node)
        if len(arg_nodes) == 2:
            length = _const_type_arg_value(arg_nodes[1])
            if length is not None:
                return ArrayType(
                    _canonicalize_extended_node(arg_nodes[0], _active),
                    length, node.line, node.col)
    if hasattr(node, "__dict__"):
        if _active is None:
            _active = set()
        node_id = id(node)
        if node_id in _active:  # cyclic synthetic graph: leave as-is
            return node
        _active.add(node_id)
        try:
            cloned = copy.copy(node)
            for key, value in list(vars(node).items()):
                setattr(cloned, key,
                        _canonicalize_extended_node(value, _active))
        finally:
            _active.discard(node_id)
        return cloned
    return node


def _sanitize_key(key: str) -> str:
    return "".join(c if (c.isalnum() or c == "_") else "_" for c in key)


def _result_enum_name(ok_ty, err_ty) -> str:
    return (_RESULT_PREFIX + _sanitize_key(_type_key(ok_ty))
            + "_E_" + _sanitize_key(_type_key(err_ty)))


def _is_result_enum_name(name) -> bool:
    return isinstance(name, str) and name.startswith(_RESULT_PREFIX)


def _collect_result_types(root, out) -> None:
    """Collect every `Result<T, E>` type node under `root` into
    {synthetic_enum_name: (ok_node, err_node)} (deterministic order
    is irrelevant: naming is structural)."""
    stack = [root]
    while stack:
        obj = stack.pop()
        if isinstance(obj, _A.PathType) and obj.name == "Result" \
                and len(obj.args) == 2:
            out[_result_enum_name(obj.args[0], obj.args[1])] = \
                (obj.args[0], obj.args[1])
        if isinstance(obj, (list, tuple)):
            stack.extend(obj)
        elif hasattr(obj, "__dict__"):
            stack.extend(vars(obj).values())


def _collect_reshape_result_types(root, out) -> None:
    """Register Result<Target, str> for each reshape_checked[Target] call."""
    stack = [root]
    while stack:
        obj = stack.pop()
        if (isinstance(obj, _A.Call) and isinstance(obj.callee, _A.Var)
                and obj.callee.name == "reshape_checked"):
            if len(obj.type_args) == 1:
                target = obj.type_args[0]
                out[_result_enum_name(target, _A.PathType("str"))] = (
                    target, _A.PathType("str"))
        if isinstance(obj, (list, tuple)):
            stack.extend(obj)
        elif hasattr(obj, "__dict__"):
            stack.extend(vars(obj).values())


def _is_option_enum_name(name) -> bool:
    return isinstance(name, str) and name.startswith(_OPTION_PREFIX)


def _option_enum_name(payload_node) -> str:
    return _OPTION_PREFIX + _sanitize_key(_type_key(payload_node))


def _type_key_from_t(t) -> str:
    """Structural key for a resolved type tuple, matching `_type_key`
    for the spellings annotations produce (on-demand Option naming)."""
    if t == _SCALAR:
        return "i64"
    if t == _UNIT:
        return "Unit"
    if t == _STR:
        return "str"
    if t == _CHAR:
        return "char"
    if t == _STRING:
        return "String"
    if t[0] in ("struct", "enum"):
        return t[1]
    if t[0] == "array":
        return f"Array_{_type_key_from_t(t[1])}_{t[2]}"
    if t[0] == "tensor":
        if len(t[2]) == 1:
            shape = f"Const_{t[2][0]}"
        else:
            shape = "Tuple_" + "_".join(f"Const_{d}" for d in t[2])
        return f"Tensor_{_type_key_from_t(t[1])}_{shape}"
    if t[0] == "vec":
        return f"Vec_{_type_key_from_t(t[1])}"
    if t[0] == "handle":
        return f"Handle_{_type_key_from_t(t[1])}"
    return t[0]


def _node_from_resolved_t(t):
    """A type *node* resolving to the resolved type tuple `t` (used to
    register an inferred Option<T> payload)."""
    if t == _SCALAR:
        return _A.PathType("i64")
    if t == _UNIT:
        return _A.PathType("Unit")
    if t == _STR:
        return _A.PathType("str")
    if t == _CHAR:
        return _A.PathType("char")
    if t == _STRING:
        return _A.PathType("String")
    if t[0] in ("struct", "enum"):
        return _A.PathType(t[1])
    if t[0] == "array":
        return ArrayType(_node_from_resolved_t(t[1]), t[2])
    if t[0] == "tensor":
        if len(t[2]) == 1:
            shape = _A.ConstTypeArg(t[2][0])
        else:
            shape = _A.TupleType([_A.ConstTypeArg(d) for d in t[2]])
        return _A.PathType("Tensor", [_node_from_resolved_t(t[1]), shape])
    if t[0] == "vec":
        return _A.PathType("Vec", [_node_from_resolved_t(t[1])])
    if t[0] == "handle":
        return _A.PathType("Handle", [_node_from_resolved_t(t[1])])
    raise CodegenError(f"unsupported type {_type_str(t)!r} in codegen subset")


def _collect_option_types(root, out) -> None:
    """Collect every `Option<T>` type node under `root` into
    {synthetic_enum_name: payload_node}."""
    stack = [root]
    while stack:
        obj = stack.pop()
        if isinstance(obj, _A.PathType) and obj.name == "Option":
            args = _path_type_arg_nodes(obj)
            if len(args) == 1:
                out[_option_enum_name(args[0])] = args[0]
        if isinstance(obj, (list, tuple)):
            stack.extend(obj)
        elif hasattr(obj, "__dict__"):
            stack.extend(vars(obj).values())


def _is_composite_t(t) -> bool:
    return t[0] in ("struct", "enum", "array", "tensor", "vec", "string",
                    "handle")


def _type_str(t) -> str:
    if t == _SCALAR:
        return "i64"
    if t == _UNIT:
        return "()"
    if t[0] in ("struct", "enum"):
        if t[0] == "enum" and _is_result_enum_name(t[1]):
            body = t[1][len(_RESULT_PREFIX):]
            ok_s, _, err_s = body.partition("_E_")
            return f"Result<{ok_s}, {err_s}>"
        if t[0] == "enum" and _is_option_enum_name(t[1]):
            return f"Option<{t[1][len(_OPTION_PREFIX):]}>"
        return t[1]
    if t[0] == "handle":
        return f"Handle<{_type_str(t[1])}>"
    if t[0] == "array":
        return f"Array[{_type_str(t[1])}, {t[2]}]"
    if t[0] == "tensor":
        return f"Tensor[{_type_str(t[1])}, {t[2]}]"
    if t[0] == "vec":
        return f"Vec<{_type_str(t[1])}>"
    if t == _STRING:
        return "String"
    return t[0]


def _closed_shape(node, what: str) -> tuple:
    """Closed Tensor shape type argument -> tuple of non-negative ints."""
    elems = node.elems if isinstance(node, _A.TupleType) else [node]
    if not elems:
        raise CodegenError(f"{what}: Tensor shape must not be empty")
    dims = []
    for elem in elems:
        dim = _const_type_arg_value(elem)
        if dim is None or dim < 0:
            raise CodegenError(
                f"{what}: Tensor dimensions must be non-negative integer literals")
        dims.append(dim)
    return tuple(dims)


def _resolve_type_node(ty, structs, enums, what: str):
    """Annotation type node -> type tuple (see above)."""
    if ty is None:
        return _UNIT
    if isinstance(ty, ArrayType):
        elem = _resolve_type_node(ty.elem, structs, enums, what)
        if elem != _SCALAR:
            raise CodegenError(
                f"{what}: array element type must be i64 in the codegen "
                f"subset, got {_type_str(elem)!r}")
        if ty.length < 0:
            raise CodegenError(f"{what}: negative Array length {ty.length}")
        return ("array", elem, ty.length)
    if isinstance(ty, _A.PathType):
        if ty.name in ("i64", "Bool", "bool"):
            return _SCALAR
        if ty.name == "Unit":
            return _UNIT
        if ty.name == "char":
            return _CHAR
        if ty.name == "str":
            return _STR
        if ty.name == "String":
            if _path_type_arg_nodes(ty):
                raise CodegenError(f"{what}: String takes no type arguments")
            return _STRING
        if ty.name == "Vec":
            args = _path_type_arg_nodes(ty)
            if len(args) != 1 or _resolve_type_node(
                    args[0], structs, enums, what) != _SCALAR:
                raise CodegenError(
                    f"{what}: Vec needs one i64 element type in the codegen subset")
            return _VEC
        if ty.name == "Tensor":
            args = _path_type_arg_nodes(ty)
            if len(args) != 2 or _resolve_type_node(
                    args[0], structs, enums, what) != _SCALAR:
                raise CodegenError(
                    f"{what}: Tensor needs an i64 element type and a closed shape")
            return ("tensor", _SCALAR, _closed_shape(args[1], what))
        if ty.name == "Result":
            if len(ty.args) != 2:
                raise CodegenError(
                    f"{what}: Result needs 2 type arguments "
                    "(Result<T, E>) in the codegen subset")
            ename = _result_enum_name(ty.args[0], ty.args[1])
            if ename in enums:
                return ("enum", ename)
            raise CodegenError(
                f"{what}: Result<{_type_key(ty.args[0])}, "
                f"{_type_key(ty.args[1])}> is outside the codegen "
                "subset (unsupported Result instantiation)")
        if ty.name == "Option":
            args = _path_type_arg_nodes(ty)
            if len(args) != 1:
                raise CodegenError(
                    f"{what}: Option needs 1 type argument "
                    "(Option<T>) in the codegen subset")
            ename = _option_enum_name(args[0])
            if ename in enums:
                return ("enum", ename)
            raise CodegenError(
                f"{what}: Option<{_type_key(args[0])}> is outside "
                "the codegen subset (unsupported Option instantiation)")
        if ty.name == "Handle":
            args = _path_type_arg_nodes(ty)
            if len(args) != 1:
                raise CodegenError(
                    f"{what}: Handle needs 1 type argument "
                    "(Handle<T>) in the codegen subset")
            payload_t = _resolve_type_node(args[0], structs, enums, what)
            if payload_t[0] == "handle":
                raise CodegenError(
                    f"{what}: nested Handle<Handle<...>> is outside "
                    "the codegen subset")
            return ("handle", payload_t)
        if ty.name == "Array":
            # Checker square form `Array[i64, N]` arrives in
            # `square_args` (length a ConstTypeArg); the angle form
            # `Array<i64, N>` arrives in `args`. Accept both
            # equivalently (canonicalised decls normally reach the
            # ArrayType branch above before this point).
            arg_nodes = _path_type_arg_nodes(ty)
            if arg_nodes:
                if len(arg_nodes) != 2:
                    raise CodegenError(
                        f"{what}: Array needs 2 type arguments "
                        "(Array[i64, N]) in the codegen subset, got "
                        f"{len(arg_nodes)}")
                length = _const_type_arg_value(arg_nodes[1])
                if length is None:
                    raise CodegenError(
                        f"{what}: Array length must be an integer "
                        "literal in the codegen subset")
                elem = _resolve_type_node(arg_nodes[0], structs, enums,
                                          what)
                if elem != _SCALAR or length < 0:
                    raise CodegenError(
                        f"{what}: array element type must be i64 with a "
                        "non-negative length in the codegen subset")
                return ("array", elem, length)
        if ty.name in structs:
            return ("struct", ty.name)
        if ty.name in enums:
            return ("enum", ty.name)
    raise CodegenError(
        f"{what} must be i64, a declared struct/enum type, or "
        f"Array[i64, N] in the codegen subset, got {_type_name(ty)!r}")


def _static_sequence_length(t):
    if t[0] == "array":
        return t[2]
    if t[0] == "tensor":
        n = 1
        for dim in t[2]:
            n *= dim
        return n
    return None


def _decl_type_size(t, structs, enums, seen=()) -> int:
    """Byte size (multiple of 8, at least 8) of a type tuple.
    Layout: struct fields in declaration order; enum = 8-byte tag +
    widest payload; array = length * element size."""
    kind = t[0]
    if kind in ("i64", "unit", "str", "char"):
        return 8
    if kind == "handle":
        # [consumed-state slot][result region of the payload type]
        return 8 + _decl_type_size(t[1], structs, enums, seen)
    if kind == "string":
        return 8 + _STRING_CAPACITY
    if kind == "vec":
        return 8 + _decl_type_size(t[1], structs, enums, seen) * _VEC_CAPACITY
    if kind == "tensor":
        numel = 1
        for dim in t[2]:
            numel *= dim
        return max(8, _decl_type_size(t[1], structs, enums, seen) * numel)
    if kind == "array":
        return max(8, _decl_type_size(t[1], structs, enums, seen) * t[2])
    if kind == "struct":
        name = t[1]
        if name in seen:
            raise CodegenError(
                f"recursive by-value type {name!r} in the codegen subset "
                "(recursive struct/enum layout has no finite size)")
        total = 0
        for f in structs[name].fields:
            ft = _resolve_type_node(
                f.ty, structs, enums, f"field {f.name!r} of struct {name!r}")
            total += _decl_type_size(ft, structs, enums, seen + (name,))
        return max(8, total)
    if kind == "enum":
        name = t[1]
        if name in seen:
            raise CodegenError(
                f"recursive by-value type {name!r} in the codegen subset "
                "(recursive struct/enum layout has no finite size)")
        widest = 0
        for v in enums[name].variants:
            if v.payload_kind == "struct":
                raise CodegenError(
                    f"enum {name!r} variant .{v.name}: struct-style "
                    "variants are outside the codegen subset")
            total = 0
            for pty in v.payload:
                pt = _resolve_type_node(
                    pty, structs, enums,
                    f"payload of variant .{v.name} in enum {name!r}")
                total += _decl_type_size(pt, structs, enums,
                                         seen + (name,))
            widest = max(widest, total)
        return max(8, 8 + widest)
    raise CodegenError(f"unsupported type {_type_str(t)!r} in codegen subset")


def _validate_extended_program(decls):
    """Program-level rules; returns (functions, structs, enums,
    fn_types, result_info, decls) where fn_types maps name -> (param
    type tuples, return type tuple), result_info maps a synthetic
    Result enum name -> (ok, err, ok_payload, err_payload) types, and
    decls are the canonicalised declarations (see
    ``_canonicalize_extended_node``) the generator walks."""
    if not decls:
        raise CodegenError("program has no fn main()")
    decls = tuple(_canonicalize_extended_node(d) for d in decls)
    functions, structs, enums = {}, {}, {}
    for d in decls:
        if isinstance(d, _A.StructDecl):
            if d.name in structs or d.name in enums:
                raise CodegenError(f"duplicate type {d.name!r} definitions")
            structs[d.name] = d
        elif isinstance(d, _A.EnumDecl):
            if d.name in structs or d.name in enums:
                raise CodegenError(f"duplicate type {d.name!r} definitions")
            enums[d.name] = d
        elif isinstance(d, _A.FnDecl):
            if d.name in functions:
                raise CodegenError(f"duplicate fn {d.name}() definitions")
            functions[d.name] = d
        else:
            raise CodegenError(
                f"unsupported declaration {type(d).__name__} in the "
                "codegen subset (only fn/struct/enum declarations)")
    if "main" not in functions:
        raise CodegenError("program has no fn main()")
    if "print" in functions:
        raise CodegenError("fn print() is reserved by the codegen subset")
    for name in list(structs) + list(enums):
        if name in functions:
            raise CodegenError(
                f"name {name!r} is both a type and a fn in the program")
        if name.startswith("__nova_"):
            raise CodegenError(
                f"type name {name!r} is reserved (prefix __nova_)")
        if name in ("Option", "Handle"):
            raise CodegenError(
                f"type name {name!r} is reserved by the builtin "
                f"{name} type in the codegen subset")
    # Register one synthetic enum per distinct Result<T, E> used
    # anywhere in the program (signatures, fields, payloads, let
    # annotations): .Ok = tag 0, .Err = tag 1, payload at offset 8.
    # Unit payloads ride in an i64 placeholder slot (value 0).
    result_nodes = {}
    for d in decls:
        _collect_result_types(d, result_nodes)
        _collect_reshape_result_types(d, result_nodes)
    for ename, (ok_node, err_node) in result_nodes.items():
        if ename in enums:  # user decl cannot collide (__nova_ check)
            continue

        def _payload_node(node):
            return _A.PathType("i64") if _is_unit_node(node) else node

        enums[ename] = _A.EnumDecl(name=ename, variants=[
            _A.VariantDecl("Ok", "tuple", [_payload_node(ok_node)]),
            _A.VariantDecl("Err", "tuple", [_payload_node(err_node)]),
        ])
    # name -> (ok_type, err_type, ok_payload_type, err_payload_type);
    # payload types differ from ok/err only for Unit (i64 slot).
    result_info = {}
    for ename, (ok_node, err_node) in result_nodes.items():
        ok_t = _resolve_type_node(ok_node, structs, enums,
                                  f"Result Ok payload of {ename!r}")
        err_t = _resolve_type_node(err_node, structs, enums,
                                   f"Result Err payload of {ename!r}")
        result_info[ename] = (
            ok_t, err_t,
            _SCALAR if ok_t == _UNIT else ok_t,
            _SCALAR if err_t == _UNIT else err_t)
    # Register one synthetic enum per distinct Option<T> used anywhere
    # in the program: .Some = tag 0, .None = tag 1, payload at +8.
    option_nodes = {}
    for d in decls:
        _collect_option_types(d, option_nodes)
    for ename, payload_node in option_nodes.items():
        if ename in enums:
            continue
        pnode = _A.PathType("i64") if _is_unit_node(payload_node) \
            else payload_node
        enums[ename] = _A.EnumDecl(name=ename, variants=[
            _A.VariantDecl("Some", "tuple", [pnode]),
            _A.VariantDecl("None", "unit", []),
        ])
    # ename -> (payload_type, payload_slot_type); the slot type differs
    # only for Unit (i64 placeholder).
    option_info = {}
    for ename, payload_node in option_nodes.items():
        payload_t = _resolve_type_node(
            payload_node, structs, enums, f"Option payload of {ename!r}")
        option_info[ename] = (
            payload_t, _SCALAR if payload_t == _UNIT else payload_t)
    for sd in structs.values():
        if getattr(sd, "generics", None):
            raise CodegenError(
                f"generic struct {sd.name!r} is outside the codegen subset")
        seen = set()
        for f in sd.fields:
            if f.name in seen:
                raise CodegenError(
                    f"duplicate field {f.name!r} in struct {sd.name!r}")
            seen.add(f.name)
            ft = _resolve_type_node(
                f.ty, structs, enums,
                f"field {f.name!r} of struct {sd.name!r}")
            if ft[0] == "array":
                raise CodegenError(
                    f"struct {sd.name!r} field {f.name!r}: array fields "
                    "are outside the codegen subset (array field)")
            if ft == _UNIT:
                raise CodegenError(
                    f"struct {sd.name!r} field {f.name!r}: Unit fields "
                    "are outside the codegen subset")
            if ft[0] == "handle":
                raise CodegenError(
                    f"struct {sd.name!r} field {f.name!r}: Handle "
                    "fields are outside the codegen subset (handles "
                    "are scope-bound)")
    for ed in enums.values():
        if getattr(ed, "generics", None):
            raise CodegenError(
                f"generic enum {ed.name!r} is outside the codegen subset")
        seen = set()
        for v in ed.variants:
            if v.name in seen:
                raise CodegenError(
                    f"duplicate variant .{v.name} in enum {ed.name!r}")
            seen.add(v.name)
            if v.payload_kind == "struct":
                raise CodegenError(
                    f"enum {ed.name!r} variant .{v.name}: struct-style "
                    "variants are outside the codegen subset")
            for pty in v.payload:
                pt = _resolve_type_node(
                    pty, structs, enums,
                    f"payload of variant .{v.name} in enum {ed.name!r}")
                if pt[0] == "handle":
                    raise CodegenError(
                        f"enum {ed.name!r} variant .{v.name}: Handle "
                        "payloads are outside the codegen subset "
                        "(handles are scope-bound)")
                if pt[0] in ("array", "tensor") \
                        and not _is_result_enum_name(ed.name) \
                        and not _is_option_enum_name(ed.name):
                    raise CodegenError(
                        f"enum {ed.name!r} variant .{v.name}: array/Tensor "
                        "payloads are outside the codegen subset")
                if pt == _UNIT:
                    raise CodegenError(
                        f"enum {ed.name!r} variant .{v.name}: Unit "
                        "payloads are outside the codegen subset")
    # Eager layout: surfaces recursive by-value cycles at compile time.
    for name in structs:
        _decl_type_size(("struct", name), structs, enums)
    for name in enums:
        _decl_type_size(("enum", name), structs, enums)
    fn_types = {}
    for d in functions.values():
        if d.name.startswith("__nova_"):
            raise CodegenError(
                f"fn name {d.name!r} is reserved (prefix __nova_)")
        if getattr(d, "generics", None):
            raise CodegenError(
                f"generic fn {d.name}() is outside the codegen subset")
        if getattr(d, "has_receiver", False):
            raise CodegenError(
                f"method fn {d.name}() (receiver) is outside the "
                "codegen subset")
        seen = set()
        param_ts = []
        for p in d.params:
            if p.name in seen:
                raise CodegenError(
                    f"duplicate parameter {p.name!r} in fn {d.name}()")
            seen.add(p.name)
            pt = _resolve_type_node(
                p.ty, structs, enums, f"parameter {p.name!r} of fn {d.name}()")
            if pt == _UNIT:
                raise CodegenError(
                    f"parameter {p.name!r} of fn {d.name}() must be i64, "
                    "a declared struct/enum type, or Array[i64, N] in the "
                    "codegen subset, got 'Unit'")
            if pt[0] == "handle":
                raise CodegenError(
                    f"parameter {p.name!r} of fn {d.name}(): Handle "
                    "parameters are outside the codegen subset "
                    "(handles are scope-bound and may only be joined "
                    "inside their owning scope)")
            param_ts.append(pt)
        ret_t = (_UNIT if d.ret is None else _resolve_type_node(
            d.ret, structs, enums, f"return type of fn {d.name}()"))
        if ret_t[0] == "handle":
            raise CodegenError(
                f"return type of fn {d.name}(): Handle returns are "
                "outside the codegen subset (handles are scope-bound)")
        regs = len(param_ts) + (1 if _is_composite_t(ret_t) else 0)
        if regs > len(ARG_REGS):
            raise CodegenError(
                f"fn {d.name}() needs {regs} argument registers "
                f"(parameters plus composite-return pointer); subset "
                f"allows at most {len(ARG_REGS)} (SysV register args)")
        fn_types[d.name] = (tuple(param_ts), ret_t)
    if functions["main"].params:
        raise CodegenError("fn main() must take no parameters")
    main_ret_t = fn_types["main"][1]
    main_ret_is_result = (main_ret_t[0] == "enum"
                          and main_ret_t[1] in result_info)
    if _is_composite_t(main_ret_t) and not main_ret_is_result:
        raise CodegenError(
            "fn main() must return i64, Unit, or Result<T, E> in the "
            "codegen subset (a composite return has no exit-code "
            "meaning; Result maps Ok->0, Err->1)")
    if result_info and ("Ok" in functions or "Err" in functions):
        raise CodegenError(
            "fn Ok()/Err() are reserved by the Result constructors "
            "in the codegen subset")
    if option_info and "Some" in functions:
        raise CodegenError(
            "fn Some() is reserved by the Option constructor "
            "in the codegen subset")
    return (functions, structs, enums, fn_types, result_info,
            option_info, decls)


def _validate_general_program(decls) -> dict:
    """Program-level rules of the general subset; returns name->FnDecl."""
    return _validate_extended_program(decls)[0]


def _count_lets(node) -> int:
    """Number of Let nodes anywhere under `node` (frame sizing)."""
    count = 0
    stack = [node]
    while stack:
        obj = stack.pop()
        if isinstance(obj, _A.Let):
            count += 1
        if isinstance(obj, (list, tuple)):
            stack.extend(obj)
        elif hasattr(obj, "__dict__"):
            stack.extend(vars(obj).values())
    return count


class _FnCtx:
    __slots__ = ("name", "slots", "types", "vartypes", "temps", "ret_t",
                 "result_mag", "sret_mag", "next_slot", "scratch_end",
                 "ret_label", "loops", "regs", "reg_plan", "scopes",
                 "in_task", "spawn_direct")

    def __init__(self, name, slots, next_slot, scratch_end, ret_label,
                 types=None):
        self.name = name
        self.slots = slots            # name -> positive [rbp - slot]
        self.regs = {}                # name -> _LOOP_REGS phys reg (-O2)
        self.reg_plan = {}            # id(Let) -> _LOOP_REGS index (-O2)
        self.types = types or {}      # name -> "i64" | "Bool" | "unit" | ...
        self.vartypes = {}            # name -> type tuple (extended subset)
        self.temps = {}               # id(node) -> [rbp - mag] temp region
        self.ret_t = _SCALAR
        self.result_mag = None        # composite return staging region
        self.sret_mag = None          # hidden slot holding sret pointer
        self.next_slot = next_slot    # magnitude of the next free slot
        self.scratch_end = scratch_end  # magnitude of itoa buffer end
        self.ret_label = ret_label
        self.loops = []               # stack of (break, continue) labels
        # Scope/spawn (cooperative inline subset): stack of per-scope
        # handle-record lists, whether generation is inside a spawn
        # body (a task), and whether a direct scope-body statement is
        # being generated (spawn lets are only allowed there).
        self.scopes = []
        self.in_task = False
        self.spawn_direct = False


class _GeneralCompiler:
    def __init__(self, decls, asm, opt_level: int = 0):
        self.opt_level = _check_opt_level(opt_level)
        self._opt = self.opt_level >= 1
        self._opt2 = self.opt_level >= 2
        self.decls = list(decls)
        (self.functions, self.structs, self.enums,
         self.fn_types, self.result_info, self.option_info,
         self.decls) = _validate_extended_program(self.decls)
        self.asm = asm
        self._counter = 0
        self._ctx = None

    def _new_label(self, prefix="__nova_L") -> str:
        self._counter += 1
        return f"{prefix}{self._counter}"

    def _result_info_for(self, t):
        """(ok, err, ok_payload, err_payload) for a Result type
        tuple, else None."""
        if t is not None and t[0] == "enum":
            return self.result_info.get(t[1])
        return None

    def _is_result_t(self, t) -> bool:
        return self._result_info_for(t) is not None

    def _option_info_for(self, t):
        """(payload, payload_slot) for an Option type tuple, else None."""
        if t is not None and t[0] == "enum":
            return self.option_info.get(t[1])
        return None

    def _is_option_t(self, t) -> bool:
        return self._option_info_for(t) is not None

    def _ensure_option_enum(self, payload_t):
        """Register (once) the synthetic Option<payload_t> enum for an
        inferred bare ``Some(x)`` with no expected type; returns its
        enum name. Layout is the same tag+payload shape `_validate`
        registers for annotated Option types."""
        payload_slot = _SCALAR if payload_t == _UNIT else payload_t
        ename = (_OPTION_PREFIX
                 + _sanitize_key(_type_key_from_t(payload_t)))
        if ename not in self.enums:
            self.enums[ename] = _A.EnumDecl(name=ename, variants=[
                _A.VariantDecl("Some", "tuple",
                               [_node_from_resolved_t(payload_slot)]),
                _A.VariantDecl("None", "unit", []),
            ])
            self.option_info[ename] = (payload_t, payload_slot)
        return ename

    def compile(self) -> bytes:
        asm = self.asm
        asm.label(_ENTRY_LABEL)
        main_ret_t = self.fn_types["main"][1]
        if self._is_result_t(main_ret_t):
            # Result main (sret): reserve the result region on the
            # entry stack, call main with RDI = &result, then map
            # the tag: Ok(0) -> exit 0, Err(1) -> exit 1.
            size = self._type_size(main_ret_t)
            frame = max(16, (size + 15) // 16 * 16)
            asm.sub_r64_imm(RSP, frame)
            asm.lea_r64_mem(RDI, RSP, 0)
            asm.call("main")
            asm.mov_r64_load(RAX, RSP, 0)  # tag
            asm.test_r64_r64(RAX, RAX)
            l_err = self._new_label()
            asm.jcc(CC_NE, l_err)
            asm.mov_r64_imm(RDI, 0)
            asm.mov_r64_imm(RAX, 60)  # SYS_exit
            asm.syscall()
            asm.label(l_err)
            asm.mov_r64_imm(RDI, 1)
            asm.mov_r64_imm(RAX, 60)  # SYS_exit
            asm.syscall()
        else:
            asm.call("main")
            asm.mov_r64_r64(RDI, RAX)
            asm.mov_r64_imm(RAX, 60)  # SYS_exit
            asm.syscall()
        # Shared checked-arithmetic trap: exit(101), matching the
        # oracle (prior prints are already written). Placed after the
        # entry exit syscall, so it is reachable only by jump.
        asm.label(_TRAP_LABEL)
        asm.mov_r64_imm(RDI, 101)
        asm.mov_r64_imm(RAX, 60)  # SYS_exit
        asm.syscall()
        for fn in self.decls:
            if isinstance(fn, _A.FnDecl):
                self._gen_function(fn)
        return asm.finish()

    def _gen_overflow_trap(self) -> None:
        """Jump to the shared exit(101) trap block on signed overflow.

        Emit immediately after the flag-setting arithmetic (``add``/
        ``sub``/``imul``/``neg`` set OF exactly on overflow)."""
        self.asm.jcc(CC_O, _TRAP_LABEL)

    def _gen_div_trap_checks(self) -> None:
        """Trap (101) before ``idiv`` when RCX == 0 or RAX/RCX is the
        overflowing INT64_MIN / -1 -- cases the hardware would fault
        (#DE/SIGFPE) instead of exiting 101. RAX=dividend, RCX=divisor;
        clobbers RDX (the ``cqo`` that follows overwrites it anyway)."""
        asm = self.asm
        l_ok = self._new_label()
        asm.test_r64_r64(RCX, RCX)
        asm.jcc(CC_E, _TRAP_LABEL)
        asm.cmp_r64_imm(RCX, -1)
        asm.jcc(CC_NE, l_ok)
        asm.mov_r64_imm(RDX, _I64_MIN)
        asm.cmp_r64_r64(RAX, RDX)
        asm.jcc(CC_NE, l_ok)
        asm.jmp(_TRAP_LABEL)
        asm.label(l_ok)

    # -- functions / blocks / statements --
    def _safe_scalar_calls(self):
        """Direct-call names the -O2 planner may see through: every
        parameter and the result are scalar (i64/Bool share _SCALAR)
        or Unit. Resolved types, not surface annotations."""
        return {name for name, (pts, rt) in self.fn_types.items()
                if all(pt == _SCALAR for pt in pts)
                and rt in (_SCALAR, _UNIT)}

    def _reg_of(self, name):
        """Physical callee-saved register holding `name` (-O2), else None."""
        return self._ctx.regs.get(name)

    def _gen_function(self, fn) -> None:
        asm = self.asm
        param_ts, ret_t = self.fn_types[fn.name]
        used = self._frame_used(fn, param_ts, ret_t)
        frame = (used + 32 + 15) // 16 * 16
        self._ctx = _FnCtx(fn.name, {}, 0, used, f"__nova_ret_{fn.name}")
        ctx = self._ctx
        # -O2 loop-local allocation: the planner either accepts the
        # whole function (whitelist in regalloc.py) or returns {}
        # and the function is emitted exactly as at -O1.
        if self._opt2:
            ctx.reg_plan = plan_loop_registers(
                fn, self._safe_scalar_calls())
        used_loop_regs = [_LOOP_REGS[i]
                          for i in sorted(set(ctx.reg_plan.values()))]
        ctx.ret_t = ret_t
        composite_ret = _is_composite_t(ret_t)
        if composite_ret:
            ctx.sret_mag = self._alloc_region(8)
            ctx.result_mag = self._alloc_region(self._type_size(ret_t))
        for p, pt in zip(fn.params, param_ts):
            mag = self._alloc_region(self._type_size(pt))
            ctx.slots[p.name] = mag
            ctx.vartypes[p.name] = pt
            ctx.types[p.name] = self._display_type(p.ty, pt)
        asm.label(fn.name)
        asm.push_r64(RBP)
        asm.mov_r64_r64(RBP, RSP)
        if frame:
            asm.sub_r64_imm(RSP, frame)
        # Callee-saved loop registers this function will clobber;
        # restored at the (single) return label below. No other
        # emitted path in this compiler touches RBX/R12/R13, so
        # callers' register-resident values survive calls to any
        # function in the program without spilling at the call site.
        for reg in used_loop_regs:
            asm.push_r64(reg)
        shift = 1 if composite_ret else 0
        if composite_ret:
            # Hidden sret pointer (RDI) -> hidden slot; the real
            # arguments follow in RSI, RDX, ... (see _gen_call).
            asm.mov_r64_store(RBP, -ctx.sret_mag, RDI)
        for i, (p, pt) in enumerate(zip(fn.params, param_ts)):
            mag = ctx.slots[p.name]
            if _is_composite_t(pt):
                # Pointer to the caller's value: copy into our slot.
                self._copy_reg_to_mag(mag, ARG_REGS[i + shift], 0,
                                      self._type_size(pt))
            else:
                asm.mov_r64_store(RBP, -mag, ARG_REGS[i + shift])
        self._gen_block(fn.body, want_tail=True,
                        dest_mag=ctx.result_mag if composite_ret else None,
                        dest_size=(self._type_size(ret_t)
                                   if composite_ret else None),
                        expected=ret_t)
        asm.label(ctx.ret_label)
        if composite_ret:
            asm.mov_r64_load(R10, RBP, -ctx.sret_mag)
            self._copy_mag_to_ptr(ctx.result_mag, R10,
                                  self._type_size(ret_t))
        for reg in reversed(used_loop_regs):
            asm.pop_r64(reg)
        asm.leave()
        asm.ret()
        self._ctx = None

    def _gen_block(self, block, *, want_tail: bool, dest_mag=None,
                   dest_size=None, expected=None) -> None:
        """Statements of `block`; if want_tail, its tail (or 0) ends
        in RAX (or, with `dest_mag`, in that composite region). Lets
        are scoped to the block (slot numbers are not reused, so
        shadowing never aliases)."""
        ctx = self._ctx
        saved = dict(ctx.slots)
        saved_types = dict(ctx.types)
        saved_vartypes = dict(ctx.vartypes)
        saved_regs = dict(ctx.regs)
        saved_direct = ctx.spawn_direct
        ctx.spawn_direct = False
        for stmt in block.stmts:
            self._gen_stmt(stmt)
        if block.tail is not None:
            self._gen_expr(block.tail, dest_mag=dest_mag, expected=expected)
            if want_tail and dest_mag is None:
                # A Unit tail (e.g. a match whose arms print) leaves
                # no meaningful RAX (print leaves the write count);
                # normalise to the Unit payload 0.
                _tt = self._analyze_expr(block.tail, ctx.vartypes,
                                         ctx.name, ctx.ret_t,
                                         expected=expected)
                if _tt == _UNIT:
                    self.asm.mov_r64_imm(RAX, 0)
        elif want_tail:
            if dest_mag is not None:
                self._zero_region(dest_mag, dest_size or 8)
            else:
                self.asm.mov_r64_imm(RAX, 0)
        ctx.slots = saved
        ctx.types = saved_types
        ctx.vartypes = saved_vartypes
        ctx.regs = saved_regs
        ctx.spawn_direct = saved_direct

    def _alloc_slot(self) -> int:
        return self._alloc_region(8)

    def _alloc_region(self, size: int) -> int:
        """Allocate `size` contiguous frame bytes below the current
        lowest slot; returns the [rbp - mag] magnitude of the region
        base (its lowest address)."""
        self._ctx.next_slot += size
        return self._ctx.next_slot

    # -- region copies (all sizes are multiples of 8) --
    def _copy_mag_to_mag(self, dst_mag, src_mag, size) -> None:
        if dst_mag == src_mag:
            return
        asm = self.asm
        for off in range(0, size, 8):
            asm.mov_r64_load(RAX, RBP, off - src_mag)
            asm.mov_r64_store(RBP, off - dst_mag, RAX)

    def _copy_reg_to_mag(self, dst_mag, src_reg, src_off, size) -> None:
        asm = self.asm
        for off in range(0, size, 8):
            asm.mov_r64_load(RAX, src_reg, src_off + off)
            asm.mov_r64_store(RBP, off - dst_mag, RAX)

    def _copy_mag_to_ptr(self, src_mag, ptr_reg, size) -> None:
        asm = self.asm
        for off in range(0, size, 8):
            asm.mov_r64_load(RAX, RBP, off - src_mag)
            asm.mov_r64_store(ptr_reg, off, RAX)

    def _zero_region(self, mag, size) -> None:
        asm = self.asm
        asm.mov_r64_imm(RAX, 0)
        for off in range(0, size, 8):
            asm.mov_r64_store(RBP, off - mag, RAX)

    def _temp_for(self, node, t) -> int:
        """Per-node composite temp region (cached by node identity)."""
        key = id(node)
        mag = self._ctx.temps.get(key)
        if mag is None:
            mag = self._alloc_region(self._type_size(t))
            self._ctx.temps[key] = mag
        return mag

    def _type_size(self, t) -> int:
        return _decl_type_size(t, self.structs, self.enums)

    def _resolve_type(self, ty, what: str):
        return _resolve_type_node(ty, self.structs, self.enums, what)

    @staticmethod
    def _display_type(ty, t) -> str:
        if isinstance(ty, _A.PathType) and ty.name in ("Bool", "bool"):
            return "Bool"
        if t == _SCALAR:
            return "i64"
        if t == _UNIT:
            return "unit"
        return _type_str(t)

    def _struct_layout(self, name):
        """[(field_name, offset, type)] in declaration order."""
        out = []
        off = 0
        for f in self.structs[name].fields:
            ft = self._resolve_type(
                f.ty, f"field {f.name!r} of struct {name!r}")
            out.append((f.name, off, ft))
            off += self._type_size(ft)
        return out

    def _enum_layout(self, name):
        """[(variant_name, tag, [(offset, type), ...])] in decl order."""
        out = []
        for idx, v in enumerate(self.enums[name].variants):
            payloads = []
            off = 0
            for pty in v.payload:
                pt = self._resolve_type(
                    pty, f"payload of variant .{v.name} in enum {name!r}")
                payloads.append((off, pt))
                off += self._type_size(pt)
            out.append((v.name, idx, payloads))
        return out

    def _variant_of(self, enum_name, variant_name):
        for vname, _idx, payloads in self._enum_layout(enum_name):
            if vname == variant_name:
                return payloads
        return None

    def _slot_of(self, name: str) -> int:
        try:
            return self._ctx.slots[name]
        except KeyError:
            raise CodegenError(
                f"undeclared variable {name!r} in fn {self._ctx.name}() "
                "(subset: parameters and lets only)") from None

    # -- tiny syntactic type inference (only `print` needs it, to pick
    # true/false vs decimal rendering; no full type checking) --
    @staticmethod
    def _declared_type(ty):
        """Print-rendering type name for a `let` annotation, or None."""
        if ty is None:
            return None
        name = _type_name(ty)
        if name in ("Bool", "bool"):
            return "Bool"
        if name == "()":
            return "unit"
        return name

    def _block_tail_type(self, block):
        tail = getattr(block, "tail", None)
        return self._expr_type(tail) if tail is not None else None

    def _expr_type(self, expr) -> str:
        if isinstance(expr, _A.BoolLit):
            return "Bool"
        if isinstance(expr, _A.IntLit):
            return "i64"
        if isinstance(expr, _A.UnitLit):
            return "unit"
        if isinstance(expr, _A.StrLit):
            return "Str"
        if isinstance(expr, _A.Var):
            return self._ctx.types.get(expr.name, "i64")
        if isinstance(expr, _A.Unary):
            return "Bool" if expr.op == "!" else \
                self._expr_type(expr.operand)
        if isinstance(expr, _A.Binary):
            if expr.op in ("&&", "||", "==", "!=", "<", "<=", ">", ">="):
                return "Bool"
            return "i64"
        if isinstance(expr, _A.Call):
            callee = expr.callee
            if isinstance(callee, _A.Var):
                fn = self.functions.get(callee.name)
                if fn is not None:
                    return self._declared_type(fn.ret) or "unit"
            return "i64"
        if isinstance(expr, _A.If):
            return self._block_tail_type(expr.then_body) or \
                (self._expr_type(expr.else_body)
                 if isinstance(expr.else_body, _A.If) else "i64")
        if isinstance(expr, _A.BlockExpr):
            return self._block_tail_type(expr.block) or "i64"
        if isinstance(expr, _A.Try):
            inner = expr.expr
            if (isinstance(inner, _A.Call)
                    and isinstance(inner.callee, _A.Var)):
                fn = self.functions.get(inner.callee.name)
                if (fn is not None and isinstance(fn.ret, _A.PathType)
                        and fn.ret.name == "Result" and fn.ret.args):
                    return self._declared_type(fn.ret.args[0]) or "i64"
            return "i64"
        return "i64"

    # -- typed analysis: one walk backs inference (gen) and frame
    #    sizing (counter=[bytes] counts every let/binding/temp the
    #    generator will allocate, so the frame always fits) --
    @staticmethod
    def _types_compatible(expected, actual) -> bool:
        if expected == actual:
            return True
        # Unit is the zero value: accepted wherever a scalar slot is
        # expected and vice versa (the historical loose behaviour).
        return {expected, actual} <= {_SCALAR, _UNIT}

    def _analyze_expr(self, expr, env, fn_name, ret_t, expected=None,
                      counter=None):
        t = self._analyze_inner(expr, env, fn_name, ret_t, expected,
                                counter)
        if (counter is not None and _is_composite_t(t)
                and not isinstance(expr, (_A.Var, _A.Field, Index))):
            counter[0] += self._type_size(t)  # per-node temp region
        return t

    def _analyze_inner(self, expr, env, fn_name, ret_t, expected,
                       counter):
        if isinstance(expr, _A.IntLit):
            return _SCALAR
        if isinstance(expr, _A.BoolLit):
            return _SCALAR
        if isinstance(expr, _A.UnitLit):
            return _UNIT
        if isinstance(expr, CharLit):
            if len(expr.value) != 1:
                raise CodegenError("char literal must contain exactly one scalar")
            return _CHAR
        if isinstance(expr, _A.StrLit):
            if expected in (None, _STR, _STRING):
                return expected or _STR
            raise CodegenError(
                f"string literal cannot initialize {_type_str(expected)} "
                "in the codegen subset")
        if isinstance(expr, InterpStr):
            for part in expr.parts:
                if isinstance(part, _A.StrLit):
                    continue
                pt = self._analyze_expr(part, env, fn_name, ret_t,
                                        counter=counter)
                if pt not in (_SCALAR, _STR, _STRING, _CHAR):
                    raise CodegenError(
                        "interpolation holes need Display (i64/Bool/str/String), "
                        f"got {_type_str(pt)}")
            return _STRING
        if isinstance(expr, _A.Var):
            t = env.get(expr.name)
            if t is None:
                raise CodegenError(
                    f"undeclared variable {expr.name!r} in fn {fn_name}() "
                    "(subset: parameters and lets only)")
            return t
        if isinstance(expr, _A.Field):
            bt = self._analyze_expr(expr.base, env, fn_name, ret_t,
                                    counter=counter)
            if bt[0] != "struct":
                raise CodegenError(
                    f"field access .{expr.name} on {_type_str(bt)} in "
                    "the codegen subset (fields need a struct value)")
            for fname, _off, ft in self._struct_layout(bt[1]):
                if fname == expr.name:
                    return ft
            raise CodegenError(
                f"struct {bt[1]!r} has no field {expr.name!r} "
                f"(unknown field {expr.name!r})")
        if isinstance(expr, Index):
            bt = self._analyze_expr(expr.base, env, fn_name, ret_t,
                                    counter=counter)
            if bt[0] not in ("array", "tensor", "vec"):
                raise CodegenError(
                    f"indexing a non-sequence value with index (index "
                    f"needs an Array/Tensor/Vec, got {_type_str(bt)})")
            it = self._analyze_expr(expr.index, env, fn_name, ret_t,
                                    counter=counter)
            if it != _SCALAR:
                raise CodegenError(
                    f"sequence index must be i64 in the codegen subset, "
                    f"got {_type_str(it)}")
            return bt[1]
        if isinstance(expr, TensorIndex):
            bt = self._analyze_expr(expr.base, env, fn_name, ret_t,
                                    counter=counter)
            if bt[0] != "tensor":
                raise CodegenError(
                    f"multi-index needs a Tensor, got {_type_str(bt)}")
            if len(expr.indices) != len(bt[2]):
                raise CodegenError(
                    f"Tensor shape {bt[2]} takes {len(bt[2])} indices, "
                    f"got {len(expr.indices)}")
            for index in expr.indices:
                it = self._analyze_expr(index, env, fn_name, ret_t,
                                        counter=counter)
                if it != _SCALAR:
                    raise CodegenError("Tensor indices must be i64")
            return bt[1]
        if isinstance(expr, ArrayLit):
            if expected is not None and expected[0] == "tensor":
                def check_tensor_literal(node, dims):
                    if not isinstance(node, ArrayLit) or len(node.elems) != dims[0]:
                        got = len(node.elems) if isinstance(node, ArrayLit) else "scalar"
                        raise CodegenError(
                            f"Tensor literal does not match shape {expected[2]} "
                            f"(expected {dims[0]} elements, got {got})")
                    for elem in node.elems:
                        if len(dims) > 1:
                            check_tensor_literal(elem, dims[1:])
                        else:
                            et = self._analyze_expr(
                                elem, env, fn_name, ret_t, expected=_SCALAR,
                                counter=counter)
                            if et != _SCALAR:
                                raise CodegenError("Tensor elements must be i64")
                check_tensor_literal(expr, expected[2])
                return expected
            if not expr.elems:
                if expected is not None and expected[0] == "array":
                    return expected
                raise CodegenError(
                    "cannot infer the type of an empty array literal "
                    "(annotate it Array[i64, 0] ... in the subset)")
            for e in expr.elems:
                et = self._analyze_expr(e, env, fn_name, ret_t,
                                        expected=_SCALAR, counter=counter)
                if et != _SCALAR:
                    raise CodegenError(
                        f"array element must be i64 in the codegen "
                        f"subset, got {_type_str(et)}")
            if expected is not None and expected[0] == "array":
                if len(expr.elems) != expected[2]:
                    raise CodegenError(
                        f"array literal length {len(expr.elems)} != {expected[2]}")
                return expected
            return ("array", _SCALAR, len(expr.elems))
        if isinstance(expr, _A.StructLit):
            return self._analyze_struct_lit(expr, env, fn_name, ret_t,
                                            counter)
        if isinstance(expr, _A.CtorExpr):
            return self._analyze_ctor(expr, env, fn_name, ret_t, expected,
                                      counter)
        if isinstance(expr, RangeExpr):
            return _RANGE
        if isinstance(expr, _A.Unary):
            if expr.op == "*":
                raise CodegenError(
                    "unsupported dereference expression in the codegen "
                    "subset (assignment place must be a variable, field, "
                    "or index)")
            ot = self._analyze_expr(expr.operand, env, fn_name, ret_t,
                                    counter=counter)
            if ot not in (_SCALAR, _UNIT):
                raise CodegenError(
                    f"unary {expr.op!r} needs an i64 operand in the "
                    f"codegen subset, got {_type_str(ot)}")
            return _SCALAR
        if isinstance(expr, _A.Binary):
            lt = self._analyze_expr(expr.left, env, fn_name, ret_t,
                                    counter=counter)
            rt = self._analyze_expr(expr.right, env, fn_name, ret_t,
                                    counter=counter)
            # char x char comparisons (e.g. `c == 'é'` over chars(s)):
            # chars are Unicode scalars in an i64 slot, so ordering is
            # scalar ordering. Arithmetic/logic on chars stays rejected.
            if lt == _CHAR or rt == _CHAR:
                if (lt == _CHAR and rt == _CHAR
                        and expr.op in ("==", "!=", "<", "<=", ">", ">=")):
                    return _SCALAR
                raise CodegenError(
                    f"binary operator {expr.op!r} needs i64 operands "
                    f"in the codegen subset, got "
                    f"{_type_str(lt)} and {_type_str(rt)}")
            for t in (lt, rt):
                if t not in (_SCALAR, _UNIT):
                    raise CodegenError(
                        f"binary operator {expr.op!r} needs i64 "
                        f"operands in the codegen subset, got "
                        f"{_type_str(t)}")
            return _SCALAR
        if isinstance(expr, _A.Try):
            return self._analyze_try(expr, env, fn_name, ret_t, counter)
        if isinstance(expr, _A.Call):
            return self._analyze_call(expr, env, fn_name, ret_t, counter,
                                      expected)
        if isinstance(expr, _A.If):
            ct = self._analyze_expr(expr.cond, env, fn_name, ret_t,
                                    counter=counter)
            if ct not in (_SCALAR, _UNIT):
                raise CodegenError(
                    f"if condition must be i64/Bool in the codegen "
                    f"subset, got {_type_str(ct)}")
            tt = self._analyze_block(expr.then_body, env, fn_name, ret_t,
                                     counter, expected=expected)
            if expr.else_body is None:
                et = _UNIT
            elif isinstance(expr.else_body, _A.If):
                et = self._analyze_expr(expr.else_body, env, fn_name,
                                        ret_t,
                                        expected=expected
                                        if expected is not None else tt,
                                        counter=counter)
            else:
                et = self._analyze_block(
                    expr.else_body, env, fn_name, ret_t, counter,
                    expected=expected if expected is not None else tt)
            return self._common_type(tt, et, "if branches disagree")
        if isinstance(expr, _A.BlockExpr):
            return self._analyze_block(expr.block, env, fn_name, ret_t,
                                       counter, expected=expected)
        if isinstance(expr, _A.MatchExpr):
            return self._analyze_match(expr, env, fn_name, ret_t, expected,
                                       counter)
        if isinstance(expr, _A.Scope):
            self._scan_scope_body(expr.body)
            tail_t = self._analyze_block(expr.body, env, fn_name, ret_t,
                                         counter, expected=expected)
            if tail_t[0] == "handle":
                raise CodegenError(
                    "a scope block may not yield a Handle<...> value "
                    "in the codegen subset (handles are scope-bound)")
            return tail_t
        if isinstance(expr, _A.Spawn):
            payload_expected = expected[1] \
                if expected is not None and expected[0] == "handle" else None
            body_t = self._analyze_block(expr.body, env, fn_name, ret_t,
                                         counter, expected=payload_expected)
            if body_t[0] == "handle":
                raise CodegenError(
                    "a spawn body may not yield a Handle<...> value "
                    "in the codegen subset (handles are scope-bound)")
            if payload_expected is not None:
                if not self._types_compatible(payload_expected, body_t):
                    raise CodegenError(
                        f"spawn body type {_type_str(body_t)} does not "
                        f"match annotated Handle payload "
                        f"{_type_str(payload_expected)}")
                return ("handle", payload_expected)
            return ("handle", body_t)
        raise CodegenError(
            f"unsupported expression {type(expr).__name__} in the "
            "codegen subset (subset: i64 literals, variables, calls, "
            "arithmetic/comparison/logic, if/block/match expressions, "
            "struct/enum/array construction, field/index access)")

    def _common_type(self, a, b, what):
        if self._types_compatible(a, b):
            if _is_composite_t(a) or _is_composite_t(b):
                if a == b:
                    return a
            elif a == _SCALAR or b == _SCALAR:
                return _SCALAR
            else:
                return _UNIT
        raise CodegenError(
            f"{what}: {_type_str(a)} vs {_type_str(b)} in the codegen "
            "subset")

    def _analyze_struct_lit(self, expr, env, fn_name, ret_t, counter):
        if expr.type_args:
            raise CodegenError(
                f"generic struct literal {expr.name!r} is outside the "
                "codegen subset")
        if expr.name in self.enums:
            raise CodegenError(
                f"{expr.name!r} is an enum: construct it with a "
                ".Ctor(...) value, not a struct literal")
        if expr.name not in self.structs:
            raise CodegenError(
                f"unknown struct {expr.name!r} in struct literal")
        layout = {n: (off, ft)
                  for n, off, ft in self._struct_layout(expr.name)}
        provided = {}
        for finfo in expr.fields:
            if finfo.name in provided:
                raise CodegenError(
                    f"duplicate field {finfo.name!r} in struct literal "
                    f"for {expr.name!r}")
            if finfo.name not in layout:
                raise CodegenError(
                    f"struct {expr.name!r} has no field {finfo.name!r} "
                    f"(unknown field {finfo.name!r})")
            provided[finfo.name] = finfo
        for fname in layout:
            if fname not in provided:
                raise CodegenError(
                    f"struct literal for {expr.name!r} is missing "
                    f"field {fname!r}")
        for fname, finfo in provided.items():
            ft = layout[fname][1]
            init = finfo.value
            if init is None:
                init = _A.Var(fname, finfo.line, finfo.col)
            it = self._analyze_expr(init, env, fn_name, ret_t,
                                    expected=ft, counter=counter)
            if not self._types_compatible(ft, it):
                raise CodegenError(
                    f"field {fname!r} of struct {expr.name!r}: type "
                    f"{_type_str(it)} != {_type_str(ft)}")
        return ("struct", expr.name)

    def _resolve_ctor_enum(self, expr, expected):
        """(enum_name, variant) for a CtorExpr, per expected-type rules."""
        if expr.fields is not None:
            raise CodegenError(
                f"struct-style constructor .{expr.name} {{ ... }} is "
                "outside the codegen subset (tuple payloads only)")
        if expected is not None and expected[0] == "enum":
            ename = expected[1]
            payloads = self._variant_of(ename, expr.name)
            if payloads is None:
                raise CodegenError(
                    f"unknown constructor .{expr.name} for enum "
                    f"{ename!r}")
            return ename, payloads
        if expected is not None:
            raise CodegenError(
                f"constructor .{expr.name} cannot be used where "
                f"{_type_str(expected)} is expected in the codegen subset")
        candidates = [name for name in self.enums
                      if self._variant_of(name, expr.name) is not None]
        if not candidates:
            raise CodegenError(
                f"unknown constructor .{expr.name} in the codegen subset")
        if len(candidates) > 1:
            raise CodegenError(
                f"ambiguous constructor .{expr.name} (declared by "
                f"{sorted(candidates)}): annotate the expected enum type")
        ename = candidates[0]
        return ename, self._variant_of(ename, expr.name)

    def _analyze_ctor(self, expr, env, fn_name, ret_t, expected, counter):
        args0 = expr.args or []
        if expected is None and expr.name == "Some" and len(args0) == 1 \
                and not [n for n in self.enums
                         if self._variant_of(n, "Some") is not None]:
            # Inferred bare Some(x): no Option<T> annotation anywhere
            # registered the enum, so infer T from the argument and
            # register the synthetic Option<T> on demand.
            at = self._analyze_expr(args0[0], env, fn_name, ret_t,
                                    counter=counter)
            if at[0] == "handle":
                raise CodegenError(
                    "Some(...) of a Handle<...> value is outside the "
                    "codegen subset (handles are scope-bound)")
            return ("enum", self._ensure_option_enum(at))
        ename, payloads = self._resolve_ctor_enum(expr, expected)
        args = expr.args or []
        if len(args) != len(payloads):
            raise CodegenError(
                f"constructor .{expr.name} takes {len(payloads)} "
                f"argument(s), got {len(args)}")
        for arg, (_off, pt) in zip(args, payloads):
            at = self._analyze_expr(arg, env, fn_name, ret_t,
                                    expected=pt, counter=counter)
            if not self._types_compatible(pt, at):
                raise CodegenError(
                    f"argument of .{expr.name}: type {_type_str(at)} "
                    f"!= {_type_str(pt)}")
        return ("enum", ename)

    def _analyze_try(self, expr, env, fn_name, ret_t, counter):
        """`e?`: unwrap Ok(e), diverge with Err(e) -- requires a
        Result inner value and a Result-returning enclosing fn with
        the same Err payload type (no From conversions)."""
        inner_t = self._analyze_expr(expr.expr, env, fn_name, ret_t,
                                     counter=counter)
        inner_info = self._result_info_for(inner_t)
        if inner_info is None:
            raise CodegenError(
                f"`?` requires a Result value in the codegen subset, "
                f"got {_type_str(inner_t)}")
        fn_info = self._result_info_for(ret_t)
        if fn_info is None:
            raise CodegenError(
                f"`?` in fn {fn_name!r} requires the enclosing fn to "
                f"return Result<_, E> in the codegen subset, got "
                f"{_type_str(ret_t)}")
        if inner_info[3] != fn_info[3]:
            raise CodegenError(
                f"`?` Err type {_type_str(inner_info[1])} does not "
                f"match enclosing fn {_type_str(ret_t)} Err type "
                f"{_type_str(fn_info[1])} in the codegen subset "
                "(no error conversion)")
        return inner_info[0]

    def _analyze_call(self, expr, env, fn_name, ret_t, counter,
                      expected=None):
        callee = expr.callee
        if isinstance(callee, _A.Field):
            name = callee.name
            if name == "join":
                receiver_t = self._analyze_expr(
                    callee.base, env, fn_name, ret_t, counter=counter)
                if receiver_t[0] != "handle":
                    raise CodegenError(
                        f".join() needs a Handle<T> receiver in the "
                        f"codegen subset, got {_type_str(receiver_t)}")
                if len(expr.args) != 0:
                    raise CodegenError(
                        f".join() takes 0 arguments, got {len(expr.args)}")
                return receiver_t[1]
            if name not in ("push", "push_str"):
                raise CodegenError(
                    f"unsupported method .{name}() in the codegen subset")
            receiver_t = self._analyze_expr(
                callee.base, env, fn_name, ret_t, counter=counter)
            if len(expr.args) != 1:
                raise CodegenError(f".{name}() takes 1 argument, got {len(expr.args)}")
            arg = expr.args[0]
            if receiver_t == _STRING:
                if name == "push_str":
                    at = self._analyze_expr(arg, env, fn_name, ret_t,
                                            expected=_STR, counter=counter)
                    if at not in (_STR, _STRING):
                        raise CodegenError("String.push_str needs str/String")
                else:
                    if isinstance(arg, _A.StrLit) and len(arg.value) == 1:
                        at = _CHAR
                    else:
                        at = self._analyze_expr(arg, env, fn_name, ret_t,
                                                counter=counter)
                    if at != _CHAR:
                        raise CodegenError("String.push needs one char scalar")
                return _UNIT
            if receiver_t[0] == "vec" and name == "push":
                at = self._analyze_expr(arg, env, fn_name, ret_t,
                                        expected=receiver_t[1], counter=counter)
                if at != receiver_t[1]:
                    raise CodegenError("Vec.push argument has the wrong type")
                return _UNIT
            raise CodegenError(
                f".{name}() needs a mutable String/Vec receiver, "
                f"got {_type_str(receiver_t)}")
        if not isinstance(callee, _A.Var):
            raise CodegenError(
                f"unsupported call target {type(callee).__name__} "
                "(subset: direct calls to named functions)")
        name = callee.name
        if name == "print":
            raise CodegenError(
                "print(...) is a statement in the codegen subset, "
                "not a value-returning expression")
        if name == "len":
            if len(expr.args) != 1:
                raise CodegenError(f"len takes 1 argument, got {len(expr.args)}")
            at = self._analyze_expr(expr.args[0], env, fn_name, ret_t,
                                    counter=counter)
            if at not in (_STR, _STRING) and at[0] not in ("array", "tensor", "vec"):
                raise CodegenError(f"len needs str/String/Array/Tensor/Vec, got {_type_str(at)}")
            return _SCALAR
        if name == "chars":
            if len(expr.args) != 1:
                raise CodegenError(f"chars takes 1 argument, got {len(expr.args)}")
            at = self._analyze_expr(expr.args[0], env, fn_name, ret_t,
                                    expected=_STR, counter=counter)
            if at not in (_STR, _STRING):
                raise CodegenError(f"chars needs str/String, got {_type_str(at)}")
            return _CHARS
        if name == "Vec":
            targs = expr.type_args or getattr(callee, "type_args", [])
            if len(targs) != 1 or self._resolve_type(
                    targs[0], "Vec element type") != _SCALAR:
                raise CodegenError("Vec constructor needs Vec<i64>")
            if len(expr.args) > 1:
                raise CodegenError("Vec constructor takes at most one capacity")
            if expr.args:
                cap = expr.args[0]
                if isinstance(cap, _A.LabelledArg):
                    if cap.label != "capacity":
                        raise CodegenError(f"Vec constructor unknown label {cap.label!r}")
                    cap = cap.expr
                if _const_int(cap, "Vec capacity") < 0:
                    raise CodegenError("Vec capacity must be non-negative")
            return _VEC
        if name == "reshape_checked":
            if len(expr.type_args) != 1:
                raise CodegenError("reshape_checked needs exactly one [Target] type")
            if len(expr.args) != 1:
                raise CodegenError("reshape_checked takes 1 argument")
            target_t = self._resolve_type(expr.type_args[0], "reshape_checked target")
            if target_t[0] not in ("array", "tensor"):
                raise CodegenError("reshape_checked target must be Array or Tensor")
            source_t = self._analyze_expr(expr.args[0], env, fn_name, ret_t,
                                          counter=counter)
            if source_t[0] not in ("array", "tensor", "vec"):
                raise CodegenError(
                    f"reshape_checked source must be a sequence, got {_type_str(source_t)}")
            ename = _result_enum_name(expr.type_args[0], _A.PathType("str"))
            if ename not in self.result_info:
                raise CodegenError("reshape_checked Result instantiation was not registered")
            return ("enum", ename)
        if name in ("Ok", "Err"):
            info = self._result_info_for(expected)
            if info is None:
                raise CodegenError(
                    f"{name}(...) needs an expected Result<...> type "
                    "in the codegen subset (annotate the let, return "
                    "type, or parameter it flows into)")
            payload_t = info[2] if name == "Ok" else info[3]
            if len(expr.args) != 1:
                raise CodegenError(
                    f"{name} takes 1 argument, got {len(expr.args)}")
            at = self._analyze_expr(expr.args[0], env, fn_name, ret_t,
                                    expected=payload_t, counter=counter)
            if not self._types_compatible(payload_t, at):
                raise CodegenError(
                    f"argument of {name}: type {_type_str(at)} != "
                    f"{_type_str(payload_t)}")
            return expected
        fn = self.functions.get(name)
        if fn is None:
            raise CodegenError(
                f"unsupported call to {name!r} (no such fn in program)")
        param_ts, fret_t = self.fn_types[name]
        if len(expr.args) != len(fn.params):
            raise CodegenError(
                f"call to {name!r} takes {len(fn.params)} argument(s), "
                f"got {len(expr.args)}")
        for i, (arg, pt) in enumerate(zip(expr.args, param_ts)):
            at = self._analyze_expr(arg, env, fn_name, ret_t,
                                    expected=pt, counter=counter)
            if not self._types_compatible(pt, at):
                raise CodegenError(
                    f"argument {i} of {name!r}: type {_type_str(at)} "
                    f"!= {_type_str(pt)}")
        return fret_t

    def _pattern_bindings(self, pat, scrut_t, fn_name):
        """name -> type bound by `pat` against a `scrut_t` scrutinee."""
        if isinstance(pat, _A.WildcardPat):
            return {}
        if isinstance(pat, _A.BindingPat):
            return {pat.name: scrut_t}
        if isinstance(pat, _A.AtPat):
            out = self._pattern_bindings(pat.inner, scrut_t, fn_name)
            if pat.name in out:
                raise CodegenError(
                    f"duplicate binding {pat.name!r} in pattern")
            out[pat.name] = scrut_t
            return out
        if isinstance(pat, _A.LiteralPat):
            if _is_composite_t(scrut_t):
                raise CodegenError(
                    f"literal pattern on {_type_str(scrut_t)} scrutinee "
                    "in the codegen subset")
            if pat.kind == "str":
                raise CodegenError(
                    "string literal patterns are outside the codegen subset")
            if pat.kind == "char" and scrut_t != _CHAR:
                raise CodegenError(
                    f"char literal pattern on {_type_str(scrut_t)} scrutinee "
                    "in the codegen subset")
            if pat.kind in ("int", "bool") and scrut_t == _CHAR:
                raise CodegenError(
                    f"{pat.kind} literal pattern on char scrutinee "
                    "in the codegen subset")
            return {}
        if isinstance(pat, _A.TuplePat):
            raise CodegenError(
                "tuple pattern is outside the codegen subset")
        if isinstance(pat, _A.ModePat):
            raise CodegenError(
                f"pattern mode {pat.mode!r} is outside the codegen subset")
        if isinstance(pat, _A.CtorPat):
            if scrut_t[0] != "enum":
                raise CodegenError(
                    f"constructor pattern .{pat.name} on "
                    f"{_type_str(scrut_t)} scrutinee in the codegen subset")
            ename = scrut_t[1]
            if pat.fields is not None:
                raise CodegenError(
                    f"struct-style constructor pattern .{pat.name} is "
                    "outside the codegen subset (tuple payloads only)")
            payloads = self._variant_of(ename, pat.name)
            if payloads is None:
                raise CodegenError(
                    f"unknown constructor .{pat.name} for enum {ename!r}")
            subs = pat.args or []
            if len(subs) != len(payloads):
                raise CodegenError(
                    f"constructor .{pat.name} takes {len(payloads)} "
                    f"pattern(s), got {len(subs)}")
            out = {}
            for sub, (_off, pt) in zip(subs, payloads):
                for n, t in self._pattern_bindings(sub, pt, fn_name).items():
                    if n in out:
                        raise CodegenError(
                            f"duplicate binding {n!r} in pattern")
                    out[n] = t
            return out
        if isinstance(pat, _A.StructPat):
            if scrut_t[0] != "struct":
                raise CodegenError(
                    f"struct pattern {pat.name!r} on "
                    f"{_type_str(scrut_t)} scrutinee in the codegen subset")
            layout = {n: ft for n, _o, ft
                      in self._struct_layout(scrut_t[1])}
            out = {}
            for fname, sub in pat.fields:
                if fname not in layout:
                    raise CodegenError(
                        f"struct {scrut_t[1]!r} has no field {fname!r} "
                        f"(unknown field {fname!r})")
                for n, t in self._pattern_bindings(
                        sub, layout[fname], fn_name).items():
                    if n in out:
                        raise CodegenError(
                            f"duplicate binding {n!r} in pattern")
                    out[n] = t
            return out
        raise CodegenError(
            f"unsupported pattern {type(pat).__name__} in codegen subset")

    def _analyze_match(self, expr, env, fn_name, ret_t, expected, counter):
        scrut_t = self._analyze_expr(expr.scrutinee, env, fn_name, ret_t,
                                     counter=counter)
        if scrut_t == _RANGE:
            raise CodegenError(
                "range scrutinee in match is outside the codegen subset")
        if scrut_t[0] == "handle":
            raise CodegenError(
                "match on a Handle<...> value is outside the codegen "
                "subset (handles are scope-bound; use join())")
        if counter is not None:
            counter[0] += 8  # hidden scrutinee slot
        if not expr.arms:
            raise CodegenError("non-exhaustive match (no arms)")
        covered = set()
        catchall = False
        result_t = None
        for arm in expr.arms:
            patterns = arm.patterns or [None]  # None: guard-only arm
            alt_bindings = []
            for pat in patterns:
                if pat is None:
                    alt_bindings.append({})
                    catchall = catchall or arm.guard is None
                    continue
                bindings = self._pattern_bindings(pat, scrut_t, fn_name)
                alt_bindings.append(bindings)
                if arm.guard is None:
                    if isinstance(pat, _A.CtorPat):
                        covered.add(pat.name)
                    elif isinstance(pat, (_A.BindingPat, _A.WildcardPat,
                                          _A.StructPat)):
                        catchall = True
                    elif isinstance(pat, _A.AtPat) and isinstance(
                            pat.inner, (_A.BindingPat, _A.WildcardPat)):
                        catchall = True
            first = alt_bindings[0]
            for other in alt_bindings[1:]:
                if other != first:
                    raise CodegenError(
                        "match alternatives must bind the same names "
                        "with the same types in the codegen subset")
            if counter is not None:
                counter[0] += sum(self._type_size(t)
                                  for t in first.values())
            arm_env = dict(env)
            arm_env.update(first)
            if arm.guard is not None:
                gt = self._analyze_expr(arm.guard, arm_env, fn_name,
                                        ret_t, counter=counter)
                if gt not in (_SCALAR, _UNIT):
                    raise CodegenError(
                        f"match guard must be i64/Bool in the codegen "
                        f"subset, got {_type_str(gt)}")
            if isinstance(arm.result, _A.FailArm):
                # Diverging arm: no result type; requires the
                # enclosing fn to return Result<_, E> with E the
                # fail value's (payload) type.
                info = self._result_info_for(ret_t)
                if info is None:
                    raise CodegenError(
                        "`fail` match arm requires the enclosing fn "
                        "to return Result<_, E> in the codegen subset")
                ft = self._analyze_expr(arm.result.value, arm_env,
                                         fn_name, ret_t,
                                         expected=info[3],
                                         counter=counter)
                if not self._types_compatible(info[3], ft):
                    raise CodegenError(
                        f"`fail` arm value type {_type_str(ft)} != "
                        f"Err type {_type_str(info[1])}")
                at = None  # diverging: excluded from result_t below
            elif isinstance(arm.result, _A.BlockStmt):
                at = self._analyze_block(arm.result, arm_env, fn_name,
                                         ret_t, counter,
                                         expected=expected)
            elif (isinstance(arm.result, _A.Call)
                    and isinstance(arm.result.callee, _A.Var)
                    and arm.result.callee.name == "print"):
                # Canonical `=> print(x)` arm: a Unit statement result.
                if len(arm.result.args) != 1:
                    raise CodegenError(
                        f"print takes 1 argument, got "
                        f"{len(arm.result.args)}")
                parg = arm.result.args[0]
                if not isinstance(parg, _A.StrLit):
                    pat_t = self._analyze_expr(parg, arm_env, fn_name,
                                               ret_t, counter=counter)
                    if pat_t not in (_SCALAR, _UNIT, _STR, _STRING, _CHAR):
                        raise CodegenError(
                            "print argument must have Display "
                            f"(i64/Bool/str/String), got {_type_str(pat_t)}")
                at = _UNIT
            else:
                at = self._analyze_expr(arm.result, arm_env, fn_name,
                                        ret_t, expected=expected,
                                        counter=counter)
            if at is None:
                continue  # `fail` arm diverges; no result type
            if result_t is None:
                result_t = at
            else:
                result_t = self._common_type(result_t, at,
                                             "match arms disagree")
        if scrut_t[0] == "enum":
            all_variants = {v.name
                            for v in self.enums[scrut_t[1]].variants}
            if not catchall and covered != all_variants:
                missing = sorted(all_variants - covered)
                raise CodegenError(
                    f"non-exhaustive match for enum {scrut_t[1]!r} "
                    f"(missing: {', '.join(missing)}) in codegen subset")
        elif not catchall:
            raise CodegenError(
                "non-exhaustive match (no unguarded wildcard/binding "
                "arm) in the codegen subset")
        return result_t if result_t is not None else _UNIT

    def _scan_scope_body(self, body) -> None:
        """Validate the cooperative-inline scope subset shape in
        `body` (a Scope's BlockStmt): spawns only as direct lets of
        this block, no nested scopes/tasks, no handle use besides
        ``join()`` receivers in this scope, and no abrupt control
        (return/fail/`?`/outer-loop break/continue) crossing the
        scope or a task boundary. Raises CodegenError."""
        direct_spawn_ids = set()
        handle_names = set()
        for stmt in body.stmts:
            if isinstance(stmt, _A.Let) and isinstance(stmt.value, _A.Spawn):
                direct_spawn_ids.add(id(stmt.value))
                pat = getattr(stmt, "pattern", None)
                if not isinstance(pat, _A.WildcardPat) \
                        and stmt.name and stmt.name != "_":
                    handle_names.add(stmt.name)
        allowed_join_vars = set()

        def children(node):
            if isinstance(node, (list, tuple)):
                yield from node
            elif hasattr(node, "__dict__"):
                yield from vars(node).values()

        def visit(node, in_task, loop_depth):
            if isinstance(node, _A.Spawn):
                if id(node) not in direct_spawn_ids:
                    raise CodegenError(
                        "spawn { ... } in the codegen subset is only "
                        "supported as a direct `let h[: Handle<T>] = "
                        "spawn { ... };` statement of a scope body "
                        "(cooperative inline Scope subset)")
                if in_task:
                    raise CodegenError(
                        "spawn inside a spawn body (nested tasks) is "
                        "outside the cooperative inline Scope subset")
                visit(node.body, True, 0)
                return
            if isinstance(node, _A.Scope):
                raise CodegenError(
                    "nested scope blocks are outside the cooperative "
                    "inline Scope subset in the codegen subset")
            if isinstance(node, (_A.Return, _A.Fail, _A.Try, _A.FailArm)):
                kind = { _A.Return: "`return`", _A.Fail: "`fail`",
                         _A.Try: "`?`", _A.FailArm: "`fail` arm"}[type(node)]
                where = "a spawn body" if in_task else "a scope body"
                raise CodegenError(
                    f"{kind} inside {where} is outside the cooperative "
                    "inline Scope subset (it would cross the "
                    "scope/task boundary without auto-join delivery)")
            if isinstance(node, (_A.Break, _A.Continue)):
                if loop_depth == 0:
                    kind = "break" if isinstance(node, _A.Break) \
                        else "continue"
                    raise CodegenError(
                        f"`{kind}` inside a scope/spawn body must "
                        "target a loop inside the same scope/spawn "
                        "in the codegen subset (crossing the "
                        "scope/task boundary is unsupported)")
                return
            if isinstance(node, _A.While):
                visit(node.cond, in_task, loop_depth)
                visit(node.body, in_task, loop_depth + 1)
                return
            if isinstance(node, (For, _A.For)):
                iterable = getattr(node, "iterable", None)
                if iterable is None:
                    iterable = getattr(node, "iter", None)
                visit(iterable, in_task, loop_depth)
                visit(node.body, in_task, loop_depth + 1)
                return
            if isinstance(node, _A.Call) \
                    and isinstance(node.callee, _A.Field) \
                    and node.callee.name == "join":
                if in_task:
                    raise CodegenError(
                        "join() inside a spawn body captures a handle "
                        "from outside the task and is outside the "
                        "cooperative inline Scope subset")
                receiver = node.callee.base
                if not isinstance(receiver, _A.Var):
                    raise CodegenError(
                        "join() receiver must be a scope-owned handle "
                        "variable in the codegen subset")
                if receiver.name not in handle_names:
                    raise CodegenError(
                        f"join() on {receiver.name!r}: not a handle "
                        "owned by this scope (handles are "
                        "scope-bound) in the codegen subset")
                allowed_join_vars.add(id(receiver))
                visit(receiver, in_task, loop_depth)
                for arg in node.args:
                    visit(arg, in_task, loop_depth)
                return
            if isinstance(node, _A.Var):
                if node.name in handle_names \
                        and id(node) not in allowed_join_vars:
                    raise CodegenError(
                        f"handle {node.name!r} may only be used as a "
                        "join() receiver inside its owning scope in "
                        "the codegen subset (handles are scope-bound; "
                        "copying/storing/passing a handle is "
                        "unsupported)")
                return
            for child in children(node):
                visit(child, in_task, loop_depth)

        visit(body, False, 0)

    def _analyze_block(self, block, env, fn_name, ret_t, counter,
                       expected=None):
        local = dict(env)
        for stmt in block.stmts:
            self._analyze_stmt(stmt, local, fn_name, ret_t, counter)
        if block.tail is not None:
            return self._analyze_expr(block.tail, local, fn_name, ret_t,
                                      expected=expected,
                                      counter=counter)
        return _UNIT

    def _analyze_stmt(self, stmt, env, fn_name, ret_t, counter):
        if isinstance(stmt, _A.Let):
            pat = getattr(stmt, "pattern", None)
            if pat is not None and not isinstance(
                    pat, (_A.BindingPat, _A.WildcardPat)):
                raise CodegenError(
                    f"let pattern {type(pat).__name__} is outside the "
                    "codegen subset (simple bindings only)")
            ann_t = (self._resolve_type(
                stmt.ty, f"let {stmt.name!r} annotation")
                if stmt.ty is not None else None)
            expected_t = ann_t
            if expected_t is None and stmt.mutable and isinstance(stmt.value, _A.StrLit):
                # A mutable unannotated string binding owns growable storage.
                expected_t = _STRING
            t = self._analyze_expr(stmt.value, env, fn_name, ret_t,
                                   expected=expected_t, counter=counter)
            if ann_t is not None and not self._types_compatible(ann_t, t):
                raise CodegenError(
                    f"let {stmt.name!r}: initializer type "
                    f"{_type_str(t)} != annotated {_type_str(ann_t)}")
            final_t = ann_t if ann_t is not None else t
            if final_t[0] == "handle" \
                    and not isinstance(stmt.value, _A.Spawn):
                raise CodegenError(
                    f"let {stmt.name!r}: a Handle<...> binding in the "
                    "codegen subset must be a direct spawn let inside "
                    "a scope (handles are scope-bound and cannot be "
                    "copied from another handle)")
            if isinstance(pat, _A.WildcardPat):
                return
            name = stmt.name
            if counter is not None:
                counter[0] += self._type_size(final_t)
            env[name] = final_t
            return
        if isinstance(stmt, _A.Assign):
            place = stmt.place
            if not isinstance(place, (_A.Var, _A.Field, Index, TensorIndex)):
                raise CodegenError(
                    "assignment place must be a variable, field, or "
                    "index (subset: no dereference assignment)")
            pt = self._analyze_expr(place, env, fn_name, ret_t,
                                    counter=counter)
            vt = self._analyze_expr(stmt.value, env, fn_name, ret_t,
                                    expected=pt, counter=counter)
            if pt[0] == "handle" or vt[0] == "handle":
                raise CodegenError(
                    "assigning a Handle<...> value is outside the "
                    "codegen subset (handles are scope-bound; a "
                    "handle may only be joined inside its scope)")
            if not self._types_compatible(pt, vt):
                raise CodegenError(
                    f"assignment type {_type_str(vt)} != "
                    f"{_type_str(pt)}")
            if (counter is not None and _is_composite_t(pt)
                    and not isinstance(place, _A.Var)):
                counter[0] += self._type_size(pt)  # staging temp
            return
        if isinstance(stmt, _A.Return):
            if stmt.value is not None:
                t = self._analyze_expr(stmt.value, env, fn_name, ret_t,
                                       expected=ret_t, counter=counter)
                if t[0] == "handle":
                    raise CodegenError(
                        "returning a Handle<...> value is outside the "
                        "codegen subset (handles are scope-bound)")
                if not self._types_compatible(ret_t, t):
                    raise CodegenError(
                        f"return type {_type_str(t)} does not match "
                        f"{_type_str(ret_t)} in fn {fn_name!r}")
            return
        if isinstance(stmt, _A.While):
            ct = self._analyze_expr(stmt.cond, env, fn_name, ret_t,
                                    counter=counter)
            if ct not in (_SCALAR, _UNIT):
                raise CodegenError(
                    f"while condition must be i64/Bool in the codegen "
                    f"subset, got {_type_str(ct)}")
            self._analyze_block(stmt.body, env, fn_name, ret_t, counter)
            return
        if isinstance(stmt, For):
            self._analyze_for(stmt, env, fn_name, ret_t, counter)
            return
        if isinstance(stmt, _A.ExprStmt):
            expr = stmt.expr
            if (isinstance(expr, _A.Call)
                    and isinstance(expr.callee, _A.Var)
                    and expr.callee.name == "print"):
                if len(expr.args) != 1:
                    raise CodegenError(
                        f"print takes 1 argument, got {len(expr.args)}")
                arg = expr.args[0]
                if not isinstance(arg, _A.StrLit):
                    at = self._analyze_expr(arg, env, fn_name, ret_t,
                                            counter=counter)
                    if at not in (_SCALAR, _UNIT, _STR, _STRING, _CHAR):
                        raise CodegenError(
                            "print argument must have Display "
                            f"(i64/Bool/str/String), got {_type_str(at)}")
                return
            self._analyze_expr(expr, env, fn_name, ret_t,
                               counter=counter)
            return
        if isinstance(stmt, _A.BlockStmt):
            self._analyze_block(stmt, env, fn_name, ret_t, counter)
            return
        if isinstance(stmt, _A.Fail):
            info = self._result_info_for(ret_t)
            if info is None:
                raise CodegenError(
                    "Fail statement (`fail ...;`) requires a "
                    f"Result<_, E> return type in the codegen "
                    f"subset, got {_type_str(ret_t)}")
            ft = self._analyze_expr(stmt.value, env, fn_name, ret_t,
                                    expected=info[3], counter=counter)
            if not self._types_compatible(info[3], ft):
                raise CodegenError(
                    f"`fail` value type {_type_str(ft)} != Err type "
                    f"{_type_str(info[1])}")
            return
        if isinstance(stmt, (_A.Break, _A.Continue)):
            return
        raise CodegenError(
            f"unsupported statement {type(stmt).__name__} in fn "
            f"{fn_name}() (subset: let/assign/return/while/for/"
            "break/continue/expression statements)")

    def _analyze_for(self, stmt, env, fn_name, ret_t, counter):
        if isinstance(stmt.iterable, _RANGE_TYPES):
            for bound in (stmt.iterable.start, stmt.iterable.end):
                bt = self._analyze_expr(bound, env, fn_name, ret_t,
                                        counter=counter)
                if bt != _SCALAR:
                    raise CodegenError(
                        f"for range bound must be i64 in the codegen "
                        f"subset, got {_type_str(bt)}")
            var_t = _SCALAR
            if counter is not None:
                counter[0] += 16  # loop var (counter) + hidden end slot
        else:
            it = self._analyze_expr(stmt.iterable, env, fn_name, ret_t,
                                    counter=counter)
            if it == _CHARS:
                var_t = _CHAR
                if counter is not None:
                    counter[0] += 32  # data pointer, byte length/offset, scalar
            elif it[0] in ("array", "tensor", "vec"):
                var_t = it[1]
                if counter is not None:
                    counter[0] += 16 + self._type_size(var_t)
            else:
                raise CodegenError(
                    f"for loop iterable must be an array, Tensor, Vec, range, "
                    f"or chars(s), got {_type_str(it)}")
        body_env = dict(env)
        if stmt.var is not None:
            body_env[stmt.var] = var_t
        self._analyze_block(stmt.body, body_env, fn_name, ret_t, counter)

    def _frame_used(self, fn, param_ts, ret_t) -> int:
        """Total frame bytes the generator will allocate (see the
        counter contract on _analyze_expr)."""
        counter = [sum(self._type_size(pt) for pt in param_ts)]
        if _is_composite_t(ret_t):
            counter[0] += 8 + self._type_size(ret_t)  # sret slot + result
        env = {p.name: pt for p, pt in zip(fn.params, param_ts)}
        tail_t = self._analyze_block(fn.body, env, fn.name, ret_t,
                                     counter, expected=ret_t)
        if fn.body.tail is not None and not self._types_compatible(
                ret_t, tail_t):
            raise CodegenError(
                f"fn {fn.name!r} tail type {_type_str(tail_t)} does not "
                f"match return type {_type_str(ret_t)}")
        return counter[0]

    def _publish(self, name, mag, t, ty_node=None):
        self._ctx.slots[name] = mag
        self._ctx.vartypes[name] = t
        self._ctx.types[name] = self._display_type(ty_node, t)
        # A freshly published binding lives in its stack slot until
        # the -O2 let path (the only _publish caller that may keep a
        # binding register-resident) records a register residence
        # for it right after publishing. Params, for-vars and match
        # bindings therefore always read through their slots.
        self._ctx.regs.pop(name, None)

    def _try_gen_reg_assign(self, name, reg, value) -> bool:
        """-O2 direct form for `name = name <op> rhs` where `name` is
        register-resident in `reg`: emit the operation on `reg`
        itself instead of the RAX/RCX round-trip. Only `+`/`-`/`*`
        and comparisons, with an imm32 literal RHS or a simple RHS
        (loaded into RCX by _gen_simple_into, which never touches
        `reg` -- the left operand has no trap/call, so evaluating
        the RHS after it keeps source order and traps). Returns
        False emitting nothing when the shape does not apply."""
        asm = self.asm
        if not (isinstance(value, _A.Binary)
                and value.op in ("+", "-", "*") + tuple(_CMP_CC)
                and isinstance(value.left, _A.Var)
                and value.left.name == name
                and self._ctx.regs.get(name) == reg):
            return False
        op = value.op
        rv = literal_value(value.right)
        if rv is not None and -2**31 <= rv < 2**31 and op != "*":
            if op == "+":
                asm.add_r64_imm(reg, rv)
                self._gen_overflow_trap()
            elif op == "-":
                asm.sub_r64_imm(reg, rv)
                self._gen_overflow_trap()
            else:  # comparison: flags -> RAX 0/1 -> reg
                asm.cmp_r64_imm(reg, rv)
                self._gen_cmp_result(_CMP_CC[op])
                asm.mov_r64_r64(reg, RAX)
            return True
        if not self._gen_simple_into(value.right, RCX):
            return False  # nothing emitted by the failed probe
        if op == "+":
            asm.add_r64_r64(reg, RCX)
            self._gen_overflow_trap()
        elif op == "-":
            asm.sub_r64_r64(reg, RCX)
            self._gen_overflow_trap()
        elif op == "*":
            asm.imul_r64_r64(reg, RCX)
            self._gen_overflow_trap()
        else:
            asm.cmp_r64_r64(reg, RCX)
            self._gen_cmp_result(_CMP_CC[op])
            asm.mov_r64_r64(reg, RAX)
        return True

    def _gen_spawn_let(self, stmt) -> None:
        """`let h[: Handle<T>] = spawn { body };` as a direct scope
        statement: allocate the handle region ([state][result],
        state 0 = pending) and record the deferred task. The body is
        NOT generated here -- it runs at the join()/scope-exit
        barrier (cooperative inline subset)."""
        ctx = self._ctx
        if ctx.in_task:
            raise CodegenError(
                "spawn inside a spawn body (nested tasks) is outside "
                "the cooperative inline Scope subset")
        if not ctx.scopes:
            raise CodegenError(
                "spawn { ... } outside a scope in the codegen subset "
                "(Scope/spawn subset: spawn is only supported as a "
                "direct `let h[: Handle<T>] = spawn { ... };` inside "
                "a scope block)")
        if not ctx.spawn_direct:
            raise CodegenError(
                "spawn { ... } in the codegen subset must be a direct "
                "statement of a scope body (`let h[: Handle<T>] = "
                "spawn { ... };`)")
        ann_t = (self._resolve_type(
            stmt.ty, f"let {stmt.name!r} annotation")
            if stmt.ty is not None else None)
        t = self._analyze_expr(stmt.value, ctx.vartypes, ctx.name,
                               ctx.ret_t, expected=ann_t)
        final_t = ann_t if ann_t is not None else t
        if final_t[0] != "handle":
            raise CodegenError(
                f"let {stmt.name!r}: spawn initializer must have a "
                f"Handle<T> type in the codegen subset, got "
                f"{_type_str(final_t)}")
        size = self._type_size(final_t)
        mag = self._alloc_region(size)
        self._zero_region(mag, size)  # state = pending (0)
        pat = getattr(stmt, "pattern", None)
        record = {
            "name": None if isinstance(pat, _A.WildcardPat) else stmt.name,
            "mag": mag,
            "result_mag": mag - 8,
            "payload_t": final_t[1],
            "body": stmt.value.body,
            # Captures bind the places visible at the spawn statement.
            "env_slots": dict(ctx.slots),
            "env_types": dict(ctx.types),
            "env_vartypes": dict(ctx.vartypes),
            "env_regs": dict(ctx.regs),
        }
        ctx.scopes[-1].append(record)
        if record["name"] is not None:
            self._publish(stmt.name, mag, final_t, stmt.ty)

    def _gen_stmt(self, stmt) -> None:
        asm = self.asm
        ctx = self._ctx
        if isinstance(stmt, _A.Let) and isinstance(stmt.value, _A.Spawn):
            self._gen_spawn_let(stmt)
            return
        if isinstance(stmt, _A.Let):
            pat = getattr(stmt, "pattern", None)
            ann_t = (self._resolve_type(
                stmt.ty, f"let {stmt.name!r} annotation")
                if stmt.ty is not None else None)
            if isinstance(pat, _A.WildcardPat):
                self._gen_expr(stmt.value, expected=ann_t)  # discarded
                return
            # Infer before overwriting any shadowed outer binding.
            expected_t = ann_t
            if expected_t is None and stmt.mutable and isinstance(stmt.value, _A.StrLit):
                expected_t = _STRING
            t = self._analyze_expr(stmt.value, ctx.vartypes, ctx.name,
                                   ctx.ret_t, expected=expected_t)
            final_t = ann_t if ann_t is not None else t
            reg_idx = ctx.reg_plan.get(id(stmt))
            if _is_composite_t(final_t):
                mag = self._alloc_region(self._type_size(final_t))
                self._gen_expr(stmt.value, dest_mag=mag, expected=final_t)
                reg_idx = None  # planner never allocates composites
            else:
                # Initializer is generated before publishing, so a
                # same-named outer binding still resolves (and reads
                # its own slot/register) here -- shadowing is safe.
                self._gen_expr(stmt.value, expected=final_t)
                mag = self._alloc_region(8)
                if reg_idx is None:
                    asm.mov_r64_store(RBP, -mag, RAX)
                else:
                    asm.mov_r64_r64(_LOOP_REGS[reg_idx], RAX)
            # Print-rendering name (Bool vs i64) like the scalar path.
            tyname = self._declared_type(stmt.ty) or \
                self._expr_type(stmt.value)
            self._publish(stmt.name, mag, final_t, stmt.ty)
            if reg_idx is not None:
                ctx.regs[stmt.name] = _LOOP_REGS[reg_idx]
            if tyname in ("Bool", "unit"):
                ctx.types[stmt.name] = tyname
            return
        if isinstance(stmt, _A.Assign):
            place = stmt.place
            if isinstance(place, _A.Var):
                pt = ctx.vartypes.get(place.name)
                if pt is None:  # undeclared: _slot_of raises the usual msg
                    self._slot_of(place.name)
                slot = self._slot_of(place.name)
                if _is_composite_t(pt):
                    self._gen_expr(stmt.value, dest_mag=slot, expected=pt)
                else:
                    reg = self._reg_of(place.name)
                    if reg is not None and self._try_gen_reg_assign(
                            place.name, reg, stmt.value):
                        return
                    self._gen_expr(stmt.value, expected=pt)
                    if reg is not None:
                        asm.mov_r64_r64(reg, RAX)
                    else:
                        asm.mov_r64_store(RBP, -slot, RAX)
                return
            if isinstance(place, (_A.Field, Index, TensorIndex)):
                pt = self._analyze_expr(place, ctx.vartypes, ctx.name,
                                        ctx.ret_t)
                if _is_composite_t(pt):
                    self._gen_place_addr(place)
                    asm.push_r64(RAX)
                    temp_mag = self._temp_for(stmt, pt)
                    self._gen_expr(stmt.value, dest_mag=temp_mag,
                                   expected=pt)
                    asm.pop_r64(R10)
                    self._copy_mag_to_ptr(temp_mag, R10,
                                          self._type_size(pt))
                else:
                    self._gen_place_addr(place)
                    asm.push_r64(RAX)
                    self._gen_expr(stmt.value, expected=pt)
                    asm.pop_r64(RCX)
                    asm.mov_r64_store(RCX, 0, RAX)
                return
            raise CodegenError(
                "assignment place must be a variable, field, or index "
                "(subset: no dereference assignment)")
        if isinstance(stmt, _A.Return):
            if ctx.ret_t is not None and _is_composite_t(ctx.ret_t):
                if stmt.value is None:
                    self._zero_region(ctx.result_mag,
                                      self._type_size(ctx.ret_t))
                else:
                    self._gen_expr(stmt.value, dest_mag=ctx.result_mag,
                                   expected=ctx.ret_t)
            elif stmt.value is not None:
                self._gen_expr(stmt.value, expected=ctx.ret_t)
            else:
                asm.mov_r64_imm(RAX, 0)
            asm.jmp(ctx.ret_label)
            return
        if isinstance(stmt, _A.While):
            l_cond = self._new_label()
            l_end = self._new_label()
            asm.label(l_cond)
            self._gen_expr(stmt.cond)
            asm.test_r64_r64(RAX, RAX)
            asm.jcc(CC_E, l_end)
            ctx.loops.append((l_end, l_cond))
            self._gen_block(stmt.body, want_tail=False)
            ctx.loops.pop()
            asm.jmp(l_cond)
            asm.label(l_end)
            return
        if isinstance(stmt, For):
            self._gen_for(stmt)
            return
        if isinstance(stmt, (_A.Break, _A.Continue)):
            if not ctx.loops:
                kind = "break" if isinstance(stmt, _A.Break) else "continue"
                raise CodegenError(f"`{kind}` outside a loop")
            target = ctx.loops[-1][
                0 if isinstance(stmt, _A.Break) else 1]
            asm.jmp(target)
            return
        if isinstance(stmt, _A.ExprStmt):
            expr = stmt.expr
            if (isinstance(expr, _A.Call)
                    and isinstance(expr.callee, _A.Var)
                    and expr.callee.name == "print"):
                self._gen_print(expr.args)
            else:
                self._gen_expr(expr)  # result discarded
            return
        if isinstance(stmt, _A.BlockStmt):
            self._gen_block(stmt, want_tail=False)
            return
        if isinstance(stmt, _A.Fail):
            self._gen_fail_diverge(stmt.value)
            return
        raise CodegenError(
            f"unsupported statement {type(stmt).__name__} in fn "
            f"{ctx.name}() (subset: let/assign/return/while/for/"
            "break/continue/expression statements)")

    def _gen_for(self, stmt) -> None:
        asm = self.asm
        ctx = self._ctx
        saved_slots = dict(ctx.slots)
        saved_types = dict(ctx.types)
        saved_vartypes = dict(ctx.vartypes)
        saved_regs = dict(ctx.regs)
        l_cond = self._new_label()
        l_inc = self._new_label()
        l_end = self._new_label()
        if isinstance(stmt.iterable, _RANGE_TYPES):
            rng = stmt.iterable
            loop_mag = self._alloc_region(8)
            end_mag = self._alloc_region(8)
            self._gen_expr(rng.start, expected=_SCALAR)
            asm.mov_r64_store(RBP, -loop_mag, RAX)
            self._gen_expr(rng.end, expected=_SCALAR)
            asm.mov_r64_store(RBP, -end_mag, RAX)
            if stmt.var is not None:
                self._publish(stmt.var, loop_mag, _SCALAR)
            asm.label(l_cond)
            asm.mov_r64_load(RAX, RBP, -loop_mag)
            asm.mov_r64_load(RCX, RBP, -end_mag)
            asm.cmp_r64_r64(RAX, RCX)
            asm.jcc(CC_G if rng.inclusive else CC_GE, l_end)
            ctx.loops.append((l_end, l_inc))
            self._gen_block(stmt.body, want_tail=False)
            ctx.loops.pop()
            asm.label(l_inc)
            asm.mov_r64_load(RAX, RBP, -loop_mag)
            asm.add_r64_imm(RAX, 1)
            asm.mov_r64_store(RBP, -loop_mag, RAX)
            asm.jmp(l_cond)
            asm.label(l_end)
        else:
            arr_t = self._analyze_expr(stmt.iterable, ctx.vartypes,
                                       ctx.name, ctx.ret_t)
            if arr_t == _CHARS:
                self._gen_chars_for(stmt, l_cond, l_inc, l_end)
            else:
                elem_t, length = arr_t[1], _static_sequence_length(arr_t)
                base_mag = self._alloc_region(8)
                idx_mag = self._alloc_region(8)
                loop_mag = self._alloc_region(self._type_size(elem_t))
                self._gen_addr_of(stmt.iterable, arr_t)
                asm.mov_r64_store(RBP, -base_mag, RAX)
                asm.mov_r64_imm(RAX, 0)
                asm.mov_r64_store(RBP, -idx_mag, RAX)
                if stmt.var is not None:
                    self._publish(stmt.var, loop_mag, elem_t)
                asm.label(l_cond)
                asm.mov_r64_load(RAX, RBP, -idx_mag)
                if length is None:
                    asm.mov_r64_load(RCX, RBP, -base_mag)
                    asm.mov_r64_load(RCX, RCX, 0)
                    asm.cmp_r64_r64(RAX, RCX)
                else:
                    asm.cmp_r64_imm(RAX, length)
                asm.jcc(CC_AE, l_end)
                # loop_var = base[idx] (elements are i64 in this subset)
                asm.mov_r64_load(R10, RBP, -base_mag)
                if arr_t[0] == "vec":
                    asm.add_r64_imm(R10, 8)
                asm.mov_r64_load(RAX, RBP, -idx_mag)
                asm.mov_r64_r64(RCX, RAX)
                asm.mov_r64_imm(RDX, 8)
                asm.imul_r64_r64(RCX, RDX)
                asm.add_r64_r64(R10, RCX)
                asm.mov_r64_load(RAX, R10, 0)
                asm.mov_r64_store(RBP, -loop_mag, RAX)
                ctx.loops.append((l_end, l_inc))
                self._gen_block(stmt.body, want_tail=False)
                ctx.loops.pop()
                asm.label(l_inc)
                asm.mov_r64_load(RAX, RBP, -idx_mag)
                asm.add_r64_imm(RAX, 1)
                asm.mov_r64_store(RBP, -idx_mag, RAX)
                asm.jmp(l_cond)
                asm.label(l_end)
        ctx.slots = saved_slots
        ctx.types = saved_types
        ctx.vartypes = saved_vartypes
        ctx.regs = saved_regs

    def _gen_chars_for(self, stmt, l_cond, l_inc, l_end) -> None:
        """Decode UTF-8 one scalar at a time for `for c in chars(s)`."""
        asm = self.asm
        ctx = self._ctx
        arg = stmt.iterable.args[0]
        at = self._analyze_expr(arg, ctx.vartypes, ctx.name, ctx.ret_t)
        base_mag = self._alloc_region(8)
        len_mag = self._alloc_region(8)
        idx_mag = self._alloc_region(8)
        char_mag = self._alloc_region(8)
        self._gen_display_source(arg, at)
        asm.mov_r64_store(RBP, -base_mag, RSI)
        asm.mov_r64_store(RBP, -len_mag, RDX)
        asm.mov_r64_imm(RAX, 0)
        asm.mov_r64_store(RBP, -idx_mag, RAX)
        if stmt.var is not None:
            self._publish(stmt.var, char_mag, _CHAR)
        asm.label(l_cond)
        asm.mov_r64_load(RAX, RBP, -idx_mag)
        asm.mov_r64_load(RCX, RBP, -len_mag)
        asm.cmp_r64_r64(RAX, RCX)
        asm.jcc(CC_AE, l_end)
        asm.mov_r64_load(R10, RBP, -base_mag)
        asm.add_r64_r64(R10, RAX)
        _emit_load_byte(asm, RAX, R10)
        l_one, l_two, l_three, l_four, l_decoded, l_body = (
            self._new_label(), self._new_label(), self._new_label(),
            self._new_label(), self._new_label(), self._new_label())
        asm.cmp_r64_imm(RAX, 0x80)
        asm.jcc(CC_B, l_one)
        asm.cmp_r64_imm(RAX, 0xE0)
        asm.jcc(CC_B, l_two)
        asm.cmp_r64_imm(RAX, 0xF0)
        asm.jcc(CC_B, l_three)
        asm.cmp_r64_imm(RAX, 0xF5)
        asm.jcc(CC_B, l_four)
        asm.jmp(_TRAP_LABEL)
        for label, count, mask, minimum in (
                (l_two, 2, 0x1F, 0x80), (l_three, 3, 0x0F, 0x800),
                (l_four, 4, 0x07, 0x10000)):
            asm.label(label)
            asm.mov_r64_imm(R9, count)
            asm.mov_r64_load(R8, RBP, -idx_mag)
            asm.add_r64_imm(R8, count)
            asm.mov_r64_load(RCX, RBP, -len_mag)
            asm.cmp_r64_r64(R8, RCX)
            asm.jcc(CC_A, _TRAP_LABEL)
            _emit_and_imm8(asm, RAX, mask)
            for off in range(1, count):
                _emit_load_byte(asm, RDX, R10, off)
                asm.mov_r64_r64(R8, RDX)
                _emit_and_imm8(asm, R8, 0xC0)
                asm.cmp_r64_imm(R8, 0x80)
                asm.jcc(CC_NE, _TRAP_LABEL)
                _emit_and_imm8(asm, RDX, 0x3F)
                asm.mov_r64_imm(RCX, 64)
                asm.imul_r64_r64(RAX, RCX)
                asm.add_r64_r64(RAX, RDX)
            asm.cmp_r64_imm(RAX, minimum)
            asm.jcc(CC_B, _TRAP_LABEL)
            asm.jmp(l_decoded)
        asm.label(l_one)
        asm.mov_r64_imm(R9, 1)
        asm.label(l_decoded)
        asm.cmp_r64_imm(RAX, 0x10FFFF)
        asm.jcc(CC_A, _TRAP_LABEL)
        asm.cmp_r64_imm(RAX, 0xD800)
        asm.jcc(CC_B, l_body)
        asm.cmp_r64_imm(RAX, 0xDFFF)
        asm.jcc(CC_BE, _TRAP_LABEL)
        asm.label(l_body)
        asm.mov_r64_store(RBP, -char_mag, RAX)
        asm.mov_r64_load(RAX, RBP, -idx_mag)
        asm.add_r64_r64(RAX, R9)
        asm.mov_r64_store(RBP, -idx_mag, RAX)
        ctx.loops.append((l_end, l_inc))
        self._gen_block(stmt.body, want_tail=False)
        ctx.loops.pop()
        asm.label(l_inc)
        asm.jmp(l_cond)
        asm.label(l_end)

    # -- Result divergence: `fail e`, `fail e` arms, and `?` on Err --
    def _gen_fail_diverge(self, value) -> None:
        """Build Err(value) into the fn's result region and jump to
        the return label (enclosing fn must return Result<_, E>)."""
        asm = self.asm
        ctx = self._ctx
        info = self._result_info_for(ctx.ret_t)
        if info is None or ctx.result_mag is None:
            raise CodegenError(
                "Fail statement (`fail ...;`) requires a Result<_, "
                "E> return type in the codegen subset")
        err_payload_t = info[3]
        if _is_composite_t(err_payload_t):
            self._gen_expr(value, dest_mag=ctx.result_mag - 8,
                           expected=err_payload_t)
        else:
            self._gen_expr(value, expected=err_payload_t)
            asm.mov_r64_store(RBP, 8 - ctx.result_mag, RAX)
        asm.mov_r64_imm(RAX, 1)  # Err tag
        asm.mov_r64_store(RBP, -ctx.result_mag, RAX)
        asm.jmp(ctx.ret_label)

    def _gen_try_err_from_mag(self, src_mag) -> None:
        """Diverge with Err(payload) copied from the Result region
        whose base magnitude is `src_mag` (payload at +8)."""
        asm = self.asm
        ctx = self._ctx
        err_payload_t = self._result_info_for(ctx.ret_t)[3]
        asm.mov_r64_imm(RAX, 1)  # Err tag
        asm.mov_r64_store(RBP, -ctx.result_mag, RAX)
        self._copy_mag_to_mag(ctx.result_mag - 8, src_mag - 8,
                              self._type_size(err_payload_t))
        asm.jmp(ctx.ret_label)

    def _gen_try(self, expr, dest_mag, ok_t) -> None:
        """`e?` generation. On Ok the payload lands in RAX (scalar/
        unit/str Ok) or in `dest_mag` with its address in RAX
        (composite Ok); on Err this diverges via the fn return."""
        asm = self.asm
        ctx = self._ctx
        inner_t = self._analyze_expr(expr.expr, ctx.vartypes, ctx.name,
                                     ctx.ret_t)
        inner_info = self._result_info_for(inner_t)
        if inner_info is None:
            raise CodegenError(
                "`?` requires a Result value in the codegen subset")
        if ctx.result_mag is None:
            raise CodegenError(
                "`?` requires the enclosing fn to return "
                "Result<_, E> in the codegen subset")
        err_payload_t = self._result_info_for(ctx.ret_t)[3]
        err_size = self._type_size(err_payload_t)
        l_err = self._new_label()
        l_end = self._new_label()
        if isinstance(expr.expr, (_A.Var, _A.Field, Index)):
            # Place: read tag/payload through its address in R10
            # (no temp region -- matches the frame counter, which
            # only charges temps for non-place composite exprs).
            self._gen_place_addr(expr.expr)
            asm.mov_r64_r64(R10, RAX)
            asm.mov_r64_load(RAX, R10, 0)
            asm.test_r64_r64(RAX, RAX)
            asm.jcc(CC_NE, l_err)
            if _is_composite_t(ok_t):
                self._copy_reg_to_mag(dest_mag, R10, 8,
                                      self._type_size(ok_t))
                asm.lea_r64_mem(RAX, RBP, -dest_mag)
            else:
                asm.mov_r64_load(RAX, R10, 8)
            asm.jmp(l_end)
            asm.label(l_err)
            asm.mov_r64_imm(RAX, 1)  # Err tag
            asm.mov_r64_store(RBP, -ctx.result_mag, RAX)
            self._copy_reg_to_mag(ctx.result_mag - 8, R10, 8, err_size)
            asm.jmp(ctx.ret_label)
            asm.label(l_end)
            return
        tmp = self._temp_for(expr.expr, inner_t)
        self._gen_expr(expr.expr, dest_mag=tmp, expected=inner_t)
        asm.mov_r64_load(RAX, RBP, -tmp)
        asm.test_r64_r64(RAX, RAX)
        asm.jcc(CC_NE, l_err)
        if _is_composite_t(ok_t):
            self._copy_mag_to_mag(dest_mag, tmp - 8,
                                  self._type_size(ok_t))
            asm.lea_r64_mem(RAX, RBP, -dest_mag)
        else:
            asm.mov_r64_load(RAX, RBP, 8 - tmp)
        asm.jmp(l_end)
        asm.label(l_err)
        self._gen_try_err_from_mag(tmp)
        asm.label(l_end)

    # -- scope/spawn/join: cooperative inline tasks --
    def _gen_task_body(self, record) -> None:
        """Generate a spawn body now (at a join/scope-exit barrier),
        with the environment captured at its spawn statement. Leaves
        the value in the handle's result region (scalar bodies in
        RAX are stored there)."""
        ctx = self._ctx
        asm = self.asm
        payload_t = record["payload_t"]
        saved_slots = dict(ctx.slots)
        saved_types = dict(ctx.types)
        saved_vartypes = dict(ctx.vartypes)
        saved_regs = dict(ctx.regs)
        ctx.slots = dict(record["env_slots"])
        ctx.types = dict(record["env_types"])
        ctx.vartypes = dict(record["env_vartypes"])
        ctx.regs = dict(record["env_regs"])
        prev_task = ctx.in_task
        prev_direct = ctx.spawn_direct
        ctx.in_task = True
        ctx.spawn_direct = False
        try:
            if _is_composite_t(payload_t):
                self._gen_block(record["body"], want_tail=True,
                                dest_mag=record["result_mag"],
                                dest_size=self._type_size(payload_t),
                                expected=payload_t)
            else:
                self._gen_block(record["body"], want_tail=True,
                                expected=payload_t)
                asm.mov_r64_store(RBP, -record["result_mag"], RAX)
        finally:
            ctx.in_task = prev_task
            ctx.spawn_direct = prev_direct
            ctx.slots = saved_slots
            ctx.types = saved_types
            ctx.vartypes = saved_vartypes
            ctx.regs = saved_regs

    def _gen_scope_barrier(self, record) -> None:
        """Scope-exit auto-join for one pending handle: run its body
        once (spawn order is the caller's loop order). A still-
        pending Result child delivering Err to a matching fn Result
        diverges here -- the first undelivered error wins and the
        remaining pending siblings are cancelled (not run)."""
        ctx = self._ctx
        asm = self.asm
        l_done = self._new_label()
        asm.mov_r64_load(RAX, RBP, -record["mag"])  # state
        asm.cmp_r64_imm(RAX, 0)
        asm.jcc(CC_NE, l_done)  # already delivered by an explicit join
        asm.mov_r64_imm(RAX, 1)
        asm.mov_r64_store(RBP, -record["mag"], RAX)  # consumed
        self._gen_task_body(record)
        info = self._result_info_for(record["payload_t"])
        fn_info = self._result_info_for(ctx.ret_t)
        if info is not None and fn_info is not None \
                and info[3] == fn_info[3] and ctx.result_mag is not None:
            l_ok = self._new_label()
            asm.mov_r64_load(RAX, RBP, -record["result_mag"])  # tag
            asm.cmp_r64_imm(RAX, 1)
            asm.jcc(CC_NE, l_ok)
            self._gen_try_err_from_mag(record["result_mag"])
            asm.label(l_ok)
        asm.label(l_done)

    def _gen_scope(self, expr, dest_mag, expected) -> None:
        """`scope { ... }` generation: direct statements (spawn lets
        only record tasks), then the tail, then spawn-order auto-join
        barriers for still-pending handles, then the scope value."""
        ctx = self._ctx
        asm = self.asm
        if ctx.in_task:
            raise CodegenError(
                "scope inside a spawn body is outside the cooperative "
                "inline Scope subset")
        result_t = self._analyze_expr(expr, ctx.vartypes, ctx.name,
                                      ctx.ret_t, expected=expected)
        dest = dest_mag
        if _is_composite_t(result_t) and dest is None:
            dest = self._temp_for(expr, result_t)
        saved_slots = dict(ctx.slots)
        saved_types = dict(ctx.types)
        saved_vartypes = dict(ctx.vartypes)
        saved_regs = dict(ctx.regs)
        records = []
        ctx.scopes.append(records)
        for stmt in expr.body.stmts:
            ctx.spawn_direct = True
            try:
                self._gen_stmt(stmt)
            finally:
                ctx.spawn_direct = False
        tail = expr.body.tail
        if tail is not None:
            if _is_composite_t(result_t):
                self._gen_expr(tail, dest_mag=dest, expected=expected)
            else:
                self._gen_expr(tail, expected=expected)
                asm.push_r64(RAX)  # staged across the auto-join barriers
        elif _is_composite_t(result_t):
            self._zero_region(dest, self._type_size(result_t))
        else:
            asm.mov_r64_imm(RAX, 0)
            asm.push_r64(RAX)
        for record in records:
            self._gen_scope_barrier(record)
        ctx.scopes.pop()
        if _is_composite_t(result_t):
            asm.lea_r64_mem(RAX, RBP, -dest)
        else:
            asm.pop_r64(RAX)
        ctx.slots = saved_slots
        ctx.types = saved_types
        ctx.vartypes = saved_vartypes
        ctx.regs = saved_regs

    def _gen_join(self, expr, dest_mag=None) -> None:
        """`h.join()`: barrier that runs the pending task once and
        consumes the handle; re-executing a consumed handle traps
        exit 101 (oracle double-join) without re-running the body."""
        ctx = self._ctx
        asm = self.asm
        base = expr.callee.base
        if not isinstance(base, _A.Var):
            raise CodegenError(
                "join() receiver must be a scope-owned handle "
                "variable in the codegen subset")
        if len(expr.args) != 0:
            raise CodegenError(
                f".join() takes 0 arguments, got {len(expr.args)}")
        record = None
        for scope_records in reversed(ctx.scopes):
            for rec in scope_records:
                if rec["name"] == base.name:
                    record = rec
                    break
            if record is not None:
                break
        if record is None:
            raise CodegenError(
                f"join() on {base.name!r}: not a handle owned by an "
                "enclosing scope in the codegen subset (handles are "
                "scope-bound and may only be joined inside their "
                "owning scope)")
        payload_t = record["payload_t"]
        asm.mov_r64_load(RAX, RBP, -record["mag"])  # state
        asm.cmp_r64_imm(RAX, 0)
        asm.jcc(CC_NE, _TRAP_LABEL)  # consumed: double-join trap (101)
        asm.mov_r64_imm(RAX, 1)
        asm.mov_r64_store(RBP, -record["mag"], RAX)  # consume before running
        self._gen_task_body(record)
        if _is_composite_t(payload_t):
            dest = dest_mag if dest_mag is not None \
                else self._temp_for(expr, payload_t)
            self._copy_mag_to_mag(dest, record["result_mag"],
                                  self._type_size(payload_t))
            asm.lea_r64_mem(RAX, RBP, -dest)
        else:
            asm.mov_r64_load(RAX, RBP, -record["result_mag"])

    # -- expressions (scalar result in RAX; composite result is
    #    written to `dest_mag` and its address left in RAX) --
    def _gen_expr(self, expr, dest_mag=None, expected=None) -> None:
        asm = self.asm
        ctx = self._ctx
        if self._opt:
            expr = fold_expr(expr)  # -O1 constant folding (folding.py)
        t = self._analyze_expr(expr, ctx.vartypes, ctx.name, ctx.ret_t,
                               expected=expected)
        if _is_composite_t(t):
            if dest_mag is None and isinstance(
                    expr, (_A.Var, _A.Field, Index)):
                self._gen_place_addr(expr)  # address in RAX, no copy
                return
            dest = dest_mag if dest_mag is not None \
                else self._temp_for(expr, t)
            self._gen_composite_into(expr, dest, t, expected)
            asm.lea_r64_mem(RAX, RBP, -dest)
            return
        if isinstance(expr, CharLit):
            asm.mov_r64_imm(RAX, ord(expr.value))
            return
        if isinstance(expr, _A.IntLit):
            asm.mov_r64_imm(RAX, expr.value)
            return
        if isinstance(expr, _A.BoolLit):
            asm.mov_r64_imm(RAX, 1 if expr.value else 0)
            return
        if isinstance(expr, _A.UnitLit):
            asm.mov_r64_imm(RAX, 0)
            return
        if isinstance(expr, _A.Var):
            reg = self._reg_of(expr.name)
            if reg is not None:
                asm.mov_r64_r64(RAX, reg)
            else:
                asm.mov_r64_load(RAX, RBP, -self._slot_of(expr.name))
            return
        if isinstance(expr, (_A.Field, Index, TensorIndex)):
            self._gen_place_addr(expr)
            asm.mov_r64_load(RAX, RAX, 0)
            return
        if isinstance(expr, _A.Unary) and expr.op == "-":
            self._gen_expr(expr.operand)
            asm.neg_r64(RAX)
            self._gen_overflow_trap()  # -INT64_MIN overflows
            return
        if isinstance(expr, _A.Unary) and expr.op == "!":
            self._gen_expr(expr.operand)
            l_false, l_end = self._new_label(), self._new_label()
            asm.test_r64_r64(RAX, RAX)
            asm.jcc(CC_NE, l_false)
            asm.mov_r64_imm(RAX, 1)
            asm.jmp(l_end)
            asm.label(l_false)
            asm.mov_r64_imm(RAX, 0)
            asm.label(l_end)
            return
        if isinstance(expr, _A.Binary):
            self._gen_binary(expr)
            return
        if isinstance(expr, _A.Call):
            self._gen_call(expr)
            return
        if isinstance(expr, _A.If):
            self._gen_expr(expr.cond)
            l_else, l_end = self._new_label(), self._new_label()
            asm.test_r64_r64(RAX, RAX)
            asm.jcc(CC_E, l_else)
            self._gen_block(expr.then_body, want_tail=True)
            asm.jmp(l_end)
            asm.label(l_else)
            if expr.else_body is None:
                asm.mov_r64_imm(RAX, 0)
            elif isinstance(expr.else_body, _A.If):
                self._gen_expr(expr.else_body)
            else:
                self._gen_block(expr.else_body, want_tail=True)
            asm.label(l_end)
            return
        if isinstance(expr, _A.BlockExpr):
            self._gen_block(expr.block, want_tail=True)
            return
        if isinstance(expr, _A.MatchExpr):
            self._gen_match(expr, dest_mag=None, expected=expected)
            return
        if isinstance(expr, _A.Scope):
            self._gen_scope(expr, None, expected)
            return
        if isinstance(expr, _A.Try):
            self._gen_try(expr, None, t)
            return
        if isinstance(expr, _A.StrLit):
            if t == _STR:
                # str slot: address of bytes preceded by their i64 length.
                payload = expr.value.encode("utf-8")
                label = self._new_label("__nova_data")
                asm.data_label(label, struct.pack("<Q", len(payload)) + payload)
                asm.lea_r64_label(RAX, label)
                asm.add_r64_imm(RAX, 8)
                return
            raise CodegenError(
                "string literal is only supported as a print(...) "
                "argument (or a str-typed Result payload / fail "
                "value, e.g. Err(\"msg\")) in the codegen subset")
        raise CodegenError(
            f"unsupported expression {type(expr).__name__} (subset: "
            "i64 literals, variables, calls, arithmetic/comparison/"
            "logic, if/block/match expressions, struct/enum/array "
            "construction, field/index access)")

    def _gen_composite_into(self, expr, dest, t, expected) -> None:
        """Evaluate composite `expr` into the region at [rbp-dest]."""
        asm = self.asm
        ctx = self._ctx
        size = self._type_size(t)
        if isinstance(expr, _A.Var):
            if self._reg_of(expr.name) is not None:
                # Unreachable for planner-accepted functions (it
                # rejects composites/address-of); never silently
                # copy the stale slot of a register-resident var.
                raise CodegenError(
                    f"internal: register-resident variable "
                    f"{expr.name!r} reached composite lowering")
            self._copy_mag_to_mag(dest, self._slot_of(expr.name), size)
            return
        if isinstance(expr, (_A.Field, TensorIndex)):
            self._gen_place_addr(expr)
            asm.mov_r64_r64(R10, RAX)
            self._copy_reg_to_mag(dest, R10, 0, size)
            return
        if isinstance(expr, _A.StrLit) and t == _STRING:
            self._gen_owned_literal(dest, expr.value.encode("utf-8"))
            return
        if isinstance(expr, InterpStr):
            self._gen_interpolation(expr, dest)
            return
        if (isinstance(expr, _A.Call) and isinstance(expr.callee, _A.Var)
                and expr.callee.name == "Vec" and t[0] == "vec"):
            self._zero_region(dest, 8)
            return
        if isinstance(expr, _A.StructLit):
            layout = {n: (off, ft)
                      for n, off, ft in self._struct_layout(t[1])}
            for finfo in expr.fields:
                off, ft = layout[finfo.name]
                init = finfo.value
                if init is None:
                    init = _A.Var(finfo.name, finfo.line, finfo.col)
                fdest = dest - off
                if _is_composite_t(ft):
                    self._gen_expr(init, dest_mag=fdest, expected=ft)
                else:
                    self._gen_expr(init, expected=ft)
                    asm.mov_r64_store(RBP, -fdest, RAX)
            return
        if isinstance(expr, _A.Try):
            self._gen_try(expr, dest, t)
            return
        if isinstance(expr, _A.Scope):
            self._gen_scope(expr, dest, expected)
            return
        if isinstance(expr, _A.Spawn):
            raise CodegenError(
                "spawn { ... } in the codegen subset is only "
                "supported as a direct `let h[: Handle<T>] = "
                "spawn { ... };` statement of a scope body "
                "(cooperative inline Scope subset)")
        if isinstance(expr, _A.CtorExpr) or (
                isinstance(expr, _A.Call)
                and isinstance(expr.callee, _A.Var)
                and expr.callee.name in ("Ok", "Err")):
            # Enum ctor (.Ctor(args)) or Result ctor (Ok(e)/Err(e)).
            vname = expr.name if isinstance(expr, _A.CtorExpr) \
                else expr.callee.name
            cargs = (expr.args or []) if isinstance(expr, _A.CtorExpr) \
                else expr.args
            layout = self._enum_layout(t[1])
            payloads = tag = None
            for vn, idx, pls in layout:
                if vn == vname:
                    payloads, tag = pls, idx
                    break
            asm.mov_r64_imm(RAX, tag)
            asm.mov_r64_store(RBP, -dest, RAX)
            for arg, (off, pt) in zip(cargs, payloads):
                pdest = dest - 8 - off
                if _is_composite_t(pt):
                    self._gen_expr(arg, dest_mag=pdest, expected=pt)
                else:
                    self._gen_expr(arg, expected=pt)
                    asm.mov_r64_store(RBP, -pdest, RAX)
            return
        if isinstance(expr, ArrayLit):
            flat = []
            def flatten(node):
                if t[0] == "tensor" and isinstance(node, ArrayLit):
                    for child in node.elems:
                        flatten(child)
                else:
                    flat.append(node)
            # Tensor literals are nested by rank; array literals stay flat.
            if t[0] == "tensor":
                for child in expr.elems:
                    flatten(child)
            else:
                flat = list(expr.elems)
            for i, elem in enumerate(flat):
                self._gen_expr(elem, expected=_SCALAR)
                asm.mov_r64_store(RBP, -(dest - 8 * i), RAX)
            return
        if isinstance(expr, _A.Call):
            self._gen_call(expr, dest_mag=dest, expected=expected)
            return
        if isinstance(expr, _A.If):
            self._gen_expr(expr.cond)
            l_else, l_end = self._new_label(), self._new_label()
            asm.test_r64_r64(RAX, RAX)
            asm.jcc(CC_E, l_else)
            self._gen_block(expr.then_body, want_tail=True, dest_mag=dest,
                            dest_size=size, expected=t)
            asm.jmp(l_end)
            asm.label(l_else)
            if expr.else_body is None:
                self._zero_region(dest, size)
            elif isinstance(expr.else_body, _A.If):
                self._gen_expr(expr.else_body, dest_mag=dest, expected=t)
            else:
                self._gen_block(expr.else_body, want_tail=True,
                                dest_mag=dest, dest_size=size, expected=t)
            asm.label(l_end)
            return
        if isinstance(expr, _A.BlockExpr):
            self._gen_block(expr.block, want_tail=True, dest_mag=dest,
                            dest_size=size, expected=t)
            return
        if isinstance(expr, _A.MatchExpr):
            self._gen_match(expr, dest_mag=dest, expected=expected)
            return
        raise CodegenError(
            f"unsupported composite expression {type(expr).__name__} "
            "in the codegen subset")

    def _gen_addr_of(self, expr, t) -> None:
        """Address of a composite value in RAX (place in frame, or a
        materialised temp for non-place expressions)."""
        if isinstance(expr, (_A.Var, _A.Field, Index, TensorIndex)):
            self._gen_place_addr(expr)
        else:
            self._gen_expr(expr, expected=t)

    def _gen_place_addr(self, expr) -> None:
        """Address of a place (Var/Field/Index) in RAX."""
        asm = self.asm
        ctx = self._ctx
        if isinstance(expr, _A.Var):
            if self._reg_of(expr.name) is not None:
                # See _gen_composite_into: planner-accepted code
                # never takes the address of a register-resident var.
                raise CodegenError(
                    f"internal: register-resident variable "
                    f"{expr.name!r} reached place-address lowering")
            asm.lea_r64_mem(RAX, RBP, -self._slot_of(expr.name))
            return
        if isinstance(expr, _A.Field):
            bt = self._analyze_expr(expr.base, ctx.vartypes, ctx.name,
                                    ctx.ret_t)
            off = next(o for n, o, _ft in self._struct_layout(bt[1])
                       if n == expr.name)
            self._gen_addr_of(expr.base, bt)
            if off:
                asm.add_r64_imm(RAX, off)
            return
        if isinstance(expr, Index):
            bt = self._analyze_expr(expr.base, ctx.vartypes, ctx.name,
                                    ctx.ret_t)
            self._gen_addr_of(expr.base, bt)
            asm.push_r64(RAX)
            self._gen_expr(expr.index, expected=_SCALAR)
            asm.mov_r64_r64(R10, RAX)  # index (no calls until popped)
            length = _static_sequence_length(bt)
            if length is None:  # Vec: dynamic length in its first slot
                asm.pop_r64(RCX)
                asm.mov_r64_load(R8, RCX, 0)
                asm.cmp_r64_r64(R10, R8)
                asm.push_r64(RCX)
            else:
                asm.cmp_r64_imm(R10, length)
            asm.jcc(CC_AE, _TRAP_LABEL)  # negative and index >= length
            asm.pop_r64(RCX)
            if bt[0] == "vec":
                asm.add_r64_imm(RCX, 8)
            asm.mov_r64_imm(R8, 8)
            asm.imul_r64_r64(R10, R8)
            asm.add_r64_r64(RCX, R10)
            asm.mov_r64_r64(RAX, RCX)
            return
        if isinstance(expr, TensorIndex):
            bt = self._analyze_expr(expr.base, ctx.vartypes, ctx.name,
                                    ctx.ret_t)
            self._gen_addr_of(expr.base, bt)
            asm.push_r64(RAX)       # base
            asm.mov_r64_imm(RAX, 0)
            asm.push_r64(RAX)       # row-major scalar offset
            for dim, index in zip(bt[2], expr.indices):
                self._gen_expr(index, expected=_SCALAR)
                asm.cmp_r64_imm(RAX, dim)
                asm.jcc(CC_AE, _TRAP_LABEL)
                asm.pop_r64(RCX)
                asm.mov_r64_imm(R8, dim)
                asm.imul_r64_r64(RCX, R8)
                asm.add_r64_r64(RCX, RAX)
                asm.push_r64(RCX)
            asm.pop_r64(R10)
            asm.pop_r64(RCX)
            asm.mov_r64_imm(R8, 8)
            asm.imul_r64_r64(R10, R8)
            asm.add_r64_r64(RCX, R10)
            asm.mov_r64_r64(RAX, RCX)
            return
        raise CodegenError(
            f"unsupported place expression {type(expr).__name__} in "
            "the codegen subset (variable, field, or index only)")

    def _gen_match(self, expr, dest_mag=None, expected=None) -> None:
        asm = self.asm
        ctx = self._ctx
        t = self._analyze_expr(expr, ctx.vartypes, ctx.name, ctx.ret_t,
                               expected=expected)
        scrut_t = self._analyze_expr(expr.scrutinee, ctx.vartypes,
                                     ctx.name, ctx.ret_t)
        scrut_mag = self._alloc_region(8)
        if _is_composite_t(scrut_t):
            self._gen_addr_of(expr.scrutinee, scrut_t)
        else:
            self._gen_expr(expr.scrutinee, expected=_SCALAR)
        asm.mov_r64_store(RBP, -scrut_mag, RAX)
        root_scalar = not _is_composite_t(scrut_t)
        l_end = self._new_label()
        for arm in expr.arms:
            patterns = arm.patterns or [None]
            if patterns[0] is None:
                bindings = {}
            else:
                bindings = self._pattern_bindings(patterns[0], scrut_t,
                                                  ctx.name)
            binding_mags = {}
            for bname, bt in bindings.items():
                binding_mags[bname] = self._alloc_region(
                    self._type_size(bt))
            saved_slots = dict(ctx.slots)
            saved_types = dict(ctx.types)
            saved_vartypes = dict(ctx.vartypes)
            for bname, bt in bindings.items():
                self._publish(bname, binding_mags[bname], bt)
            l_next = self._new_label()
            l_body = self._new_label()
            for pat in patterns:
                l_fail = self._new_label()
                if pat is not None:
                    self._gen_pattern(pat, scrut_t, scrut_mag, 0,
                                      root_scalar, l_fail, binding_mags)
                if arm.guard is not None:
                    self._gen_expr(arm.guard, expected=_SCALAR)
                    asm.test_r64_r64(RAX, RAX)
                    asm.jcc(CC_E, l_next)
                asm.jmp(l_body)
                asm.label(l_fail)
            asm.jmp(l_next)
            asm.label(l_body)
            if isinstance(arm.result, _A.FailArm):
                self._gen_fail_diverge(arm.result.value)
            elif isinstance(arm.result, _A.BlockStmt):
                self._gen_block(arm.result, want_tail=True,
                                dest_mag=dest_mag,
                                dest_size=(self._type_size(t)
                                           if _is_composite_t(t) else None),
                                expected=t)
            elif (isinstance(arm.result, _A.Call)
                    and isinstance(arm.result.callee, _A.Var)
                    and arm.result.callee.name == "print"):
                self._gen_print(arm.result.args)
            else:
                self._gen_expr(arm.result, dest_mag=dest_mag, expected=t)
            ctx.slots = saved_slots
            ctx.types = saved_types
            ctx.vartypes = saved_vartypes
            asm.jmp(l_end)
            asm.label(l_next)
        # No arm matched (only reachable with a guarded catch-all):
        # trap exit 101 like the checked-arithmetic failures.
        asm.jmp(_TRAP_LABEL)
        asm.label(l_end)

    def _load_pattern_at(self, scrut_mag, base_off, root_scalar, reg):
        asm = self.asm
        if root_scalar:
            asm.mov_r64_load(reg, RBP, -scrut_mag)
        else:
            asm.mov_r64_load(R10, RBP, -scrut_mag)
            asm.mov_r64_load(reg, R10, base_off)

    def _gen_pattern(self, pat, cur_t, scrut_mag, base_off, root_scalar,
                     fail_label, binding_mags) -> None:
        asm = self.asm
        if isinstance(pat, _A.WildcardPat):
            return
        if isinstance(pat, _A.BindingPat):
            mag = binding_mags[pat.name]
            if _is_composite_t(cur_t):
                asm.mov_r64_load(R10, RBP, -scrut_mag)
                self._copy_reg_to_mag(mag, R10, base_off,
                                      self._type_size(cur_t))
            else:
                self._load_pattern_at(scrut_mag, base_off, root_scalar, RAX)
                asm.mov_r64_store(RBP, -mag, RAX)
            return
        if isinstance(pat, _A.AtPat):
            self._gen_pattern(_A.BindingPat(pat.name), cur_t, scrut_mag,
                              base_off, root_scalar, fail_label,
                              binding_mags)
            self._gen_pattern(pat.inner, cur_t, scrut_mag, base_off,
                              root_scalar, fail_label, binding_mags)
            return
        if isinstance(pat, _A.LiteralPat):
            if pat.kind == "int":
                value = pat.value
            elif pat.kind == "bool":
                value = 1 if pat.value else 0
            elif pat.kind == "char":
                if not (isinstance(pat.value, str) and len(pat.value) == 1):
                    raise CodegenError(
                        "char literal pattern must contain exactly one scalar")
                value = ord(pat.value)
            else:
                raise CodegenError(
                    "string literal patterns are outside the codegen subset")
            self._load_pattern_at(scrut_mag, base_off, root_scalar, RAX)
            asm.cmp_r64_imm(RAX, value)
            asm.jcc(CC_NE, fail_label)
            return
        if isinstance(pat, _A.CtorPat):
            tag = next(idx for vname, idx, _pls
                       in self._enum_layout(cur_t[1]) if vname == pat.name)
            payloads = self._variant_of(cur_t[1], pat.name)
            self._load_pattern_at(scrut_mag, base_off, root_scalar, RAX)
            asm.cmp_r64_imm(RAX, tag)
            asm.jcc(CC_NE, fail_label)
            for sub, (off, pt) in zip(pat.args or [], payloads):
                self._gen_pattern(sub, pt, scrut_mag, base_off + 8 + off,
                                  False, fail_label, binding_mags)
            return
        if isinstance(pat, _A.StructPat):
            layout = {n: (off, ft) for n, off, ft
                      in self._struct_layout(cur_t[1])}
            for fname, sub in pat.fields:
                off, ft = layout[fname]
                self._gen_pattern(sub, ft, scrut_mag, base_off + off,
                                  False, fail_label, binding_mags)
            return
        raise CodegenError(
            f"unsupported pattern {type(pat).__name__} in codegen subset")

    def _gen_binary(self, expr) -> None:
        asm = self.asm
        op = expr.op
        for _side in (expr.left, expr.right):
            _st = self._analyze_expr(_side, self._ctx.vartypes,
                                     self._ctx.name, self._ctx.ret_t)
            if _is_composite_t(_st):
                raise CodegenError(
                    f"binary operator {op!r} needs i64 operands in the "
                    f"codegen subset, got {_type_str(_st)}")
        if op == "&&":
            l_short, l_end = self._new_label(), self._new_label()
            self._gen_expr(expr.left)
            asm.test_r64_r64(RAX, RAX)
            asm.jcc(CC_E, l_short)
            self._gen_expr(expr.right)
            asm.test_r64_r64(RAX, RAX)
            asm.jcc(CC_E, l_short)
            asm.mov_r64_imm(RAX, 1)
            asm.jmp(l_end)
            asm.label(l_short)
            asm.mov_r64_imm(RAX, 0)
            asm.label(l_end)
            return
        if op == "||":
            # Bugfix (found via -O1 folding, which is oracle-correct):
            # the historical shared &&/|| shape jumped to the load-0
            # label when the left operand of || was truthy, so
            # `1 || x` evaluated to 0 at -O0. Truthy on either side
            # now goes to the load-1 label, matching the oracle.
            l_one, l_end = self._new_label(), self._new_label()
            self._gen_expr(expr.left)
            asm.test_r64_r64(RAX, RAX)
            asm.jcc(CC_NE, l_one)
            self._gen_expr(expr.right)
            asm.test_r64_r64(RAX, RAX)
            asm.jcc(CC_NE, l_one)
            asm.mov_r64_imm(RAX, 0)
            asm.jmp(l_end)
            asm.label(l_one)
            asm.mov_r64_imm(RAX, 1)
            asm.label(l_end)
            return
        # -O1 peepholes (opt-in; the -O0 path below is byte-identical
        # to the historical naive spill). Evaluation order is kept:
        # the left operand is always generated first. A literal RHS
        # may use ALU-immediate forms; a simple RHS (literal/var/-var)
        # is loaded straight into RCX after the left operand, so the
        # push/pop spill of the left value is unnecessary. A simple
        # RHS cannot call (its only possible trap is `-INT64_MIN`,
        # still taken after the left operand, in source order), and
        # a callee cannot mutate this frame's slots, so loading it
        # after a left-side call still yields the same value.
        if self._opt:
            rv = literal_value(expr.right)
            if rv is not None and -2**31 <= rv < 2**31:
                if op == "+":
                    self._gen_expr(expr.left)
                    asm.add_r64_imm(RAX, rv)
                    self._gen_overflow_trap()
                    return
                if op == "-":
                    self._gen_expr(expr.left)
                    asm.sub_r64_imm(RAX, rv)
                    self._gen_overflow_trap()
                    return
                if op in _CMP_CC:
                    self._gen_expr(expr.left)
                    asm.cmp_r64_imm(RAX, rv)
                    self._gen_cmp_result(_CMP_CC[op])
                    return
            self._gen_expr(expr.left)
            if not self._gen_simple_into(expr.right, RCX):
                # Complex RHS (may call): spill left, as at -O0.
                asm.push_r64(RAX)
                self._gen_expr(expr.right)
                asm.mov_r64_r64(RCX, RAX)
                asm.pop_r64(RAX)
        else:
            # Naive stack spill: RAX = left (pushed), RCX = right.
            self._gen_expr(expr.left)
            asm.push_r64(RAX)
            self._gen_expr(expr.right)
            asm.mov_r64_r64(RCX, RAX)
            asm.pop_r64(RAX)
        if op == "+":
            asm.add_r64_r64(RAX, RCX)
            self._gen_overflow_trap()
        elif op == "-":
            asm.sub_r64_r64(RAX, RCX)
            self._gen_overflow_trap()
        elif op == "*":
            asm.imul_r64_r64(RAX, RCX)
            self._gen_overflow_trap()
        elif op == "/":
            self._gen_div_trap_checks()
            asm.cqo()
            asm.idiv_r64(RCX)
        elif op == "%":
            self._gen_div_trap_checks()
            asm.cqo()
            asm.idiv_r64(RCX)
            asm.mov_r64_r64(RAX, RDX)
        elif op in _CMP_CC:
            asm.cmp_r64_r64(RAX, RCX)
            self._gen_cmp_result(_CMP_CC[op])
        else:
            raise CodegenError(
                f"unsupported binary operator {op!r} in the codegen subset")

    def _gen_cmp_result(self, cc: int) -> None:
        """Flags (just set by a cmp) -> RAX = 0/1 via a branch pair.

        ``mov`` does not disturb flags, so clearing RAX first is
        safe. The assembler's ``setcc_r64`` helper cannot be used
        here: it zeroes its target with ``xor`` *before* ``setcc``,
        which would destroy the comparison flags it means to read.
        """
        asm = self.asm
        l_true, l_end = self._new_label(), self._new_label()
        asm.mov_r64_imm(RAX, 0)
        asm.jcc(cc, l_true)
        asm.jmp(l_end)
        asm.label(l_true)
        asm.mov_r64_imm(RAX, 1)
        asm.label(l_end)

    def _gen_simple_into(self, expr, reg: int) -> bool:
        """Emit `expr` into `reg` if it is a simple (non-calling)
        operand; return False (emitting nothing) if not.
        Handles literals (after folding, unary-minus literals are
        already IntLits), variables, and ``-var``/``-literal``."""
        asm = self.asm
        if isinstance(expr, _A.IntLit):
            asm.mov_r64_imm(reg, expr.value)
            return True
        if isinstance(expr, _A.BoolLit):
            asm.mov_r64_imm(reg, 1 if expr.value else 0)
            return True
        if isinstance(expr, _A.UnitLit):
            asm.mov_r64_imm(reg, 0)
            return True
        if isinstance(expr, _A.Var):
            src = self._reg_of(expr.name)
            if src is not None:
                asm.mov_r64_r64(reg, src)
            else:
                asm.mov_r64_load(reg, RBP, -self._slot_of(expr.name))
            return True
        if isinstance(expr, _A.Unary) and expr.op == "-":
            operand = expr.operand
            if isinstance(operand, _A.Var):
                src = self._reg_of(operand.name)
                if src is not None:
                    asm.mov_r64_r64(reg, src)
                else:
                    asm.mov_r64_load(reg, RBP, -self._slot_of(operand.name))
                asm.neg_r64(reg)
                self._gen_overflow_trap()  # -INT64_MIN overflows
                return True
            v = literal_value(operand)
            if v is not None and v != INT64_MIN:
                # -INT64_MIN traps; literal_value is None for it in
                # the outer expression, and here we decline the
                # peephole so the generic path emits the checked neg.
                asm.mov_r64_imm(reg, -v)
                return True
        return False

    # -- text values and builtin sequence operations --
    def _gen_i64_buffer(self) -> None:
        """RAX i64 -> decimal bytes in scratch: RSI=start, RDX=length."""
        asm = self.asm
        end_disp = -self._ctx.scratch_end
        l_pos, l_loop, l_done = (self._new_label(), self._new_label(),
                                 self._new_label())
        asm.lea_r64_mem(RSI, RBP, end_disp)
        asm.mov_r64_imm(R8, 0)
        asm.test_r64_r64(RAX, RAX)
        asm.jcc(CC_NS, l_pos)
        asm.mov_r64_imm(R8, 1)
        asm.neg_r64(RAX)  # unsigned division also handles INT64_MIN
        asm.label(l_pos)
        asm.label(l_loop)
        asm.xor_r64_r64(RDX, RDX)
        asm.mov_r64_imm(RCX, 10)
        asm.div_r64(RCX)
        asm.add_r64_imm(RDX, 48)
        asm.dec_r64(RSI)
        asm.store_byte_r64(RSI, RDX)
        asm.test_r64_r64(RAX, RAX)
        asm.jcc(CC_NE, l_loop)
        asm.test_r64_r64(R8, R8)
        asm.jcc(CC_E, l_done)
        asm.dec_r64(RSI)
        asm.store_byte_imm(RSI, 45)
        asm.label(l_done)
        asm.lea_r64_mem(RDX, RBP, end_disp)
        asm.sub_r64_r64(RDX, RSI)

    def _gen_char_buffer(self) -> None:
        """RAX Unicode scalar -> UTF-8 in scratch: RSI=start, RDX=length."""
        asm = self.asm
        l_ascii, l_two, l_three, l_four, l_done, l_range = (
            self._new_label(), self._new_label(), self._new_label(),
            self._new_label(), self._new_label(), self._new_label())
        asm.cmp_r64_imm(RAX, 0x10FFFF)
        asm.jcc(CC_A, _TRAP_LABEL)
        asm.cmp_r64_imm(RAX, 0xD800)
        asm.jcc(CC_B, l_range)
        asm.cmp_r64_imm(RAX, 0xDFFF)
        asm.jcc(CC_BE, _TRAP_LABEL)
        asm.label(l_range)
        asm.cmp_r64_imm(RAX, 0x80)
        asm.jcc(CC_B, l_ascii)
        asm.cmp_r64_imm(RAX, 0x800)
        asm.jcc(CC_B, l_two)
        asm.cmp_r64_imm(RAX, 0x10000)
        asm.jcc(CC_B, l_three)
        asm.jmp(l_four)
        asm.label(l_ascii)
        asm.lea_r64_mem(RSI, RBP, -self._ctx.scratch_end)
        asm.dec_r64(RSI)
        asm.store_byte_r64(RSI, RAX)
        asm.jmp(l_done)
        for label, count, prefix in ((l_two, 2, 0xC0),
                                     (l_three, 3, 0xE0),
                                     (l_four, 4, 0xF0)):
            asm.label(label)
            asm.lea_r64_mem(RSI, RBP, -self._ctx.scratch_end)
            for _ in range(count - 1):
                asm.xor_r64_r64(RDX, RDX)
                asm.mov_r64_imm(RCX, 64)
                asm.div_r64(RCX)
                asm.add_r64_imm(RDX, 0x80)
                asm.dec_r64(RSI)
                asm.store_byte_r64(RSI, RDX)
            asm.add_r64_imm(RAX, prefix)
            asm.dec_r64(RSI)
            asm.store_byte_r64(RSI, RAX)
            asm.jmp(l_done)
        asm.label(l_done)
        asm.lea_r64_mem(RDX, RBP, -self._ctx.scratch_end)
        asm.sub_r64_r64(RDX, RSI)

    def _gen_display_source(self, expr, t) -> None:
        """Evaluate Display(expr), returning bytes in RSI/RDX (no newline)."""
        asm = self.asm
        if isinstance(expr, _A.StrLit):
            payload = expr.value.encode("utf-8")
            label = self._new_label("__nova_data")
            asm.data_label(label, payload)
            asm.lea_r64_label(RSI, label)
            asm.mov_r64_imm(RDX, len(payload))
            return
        if t == _STR:
            self._gen_expr(expr, expected=_STR)
            asm.mov_r64_r64(RSI, RAX)
            asm.mov_r64_load(RDX, RAX, -8)
            return
        if t == _STRING:
            self._gen_addr_of(expr, t)
            asm.mov_r64_load(RDX, RAX, 0)
            asm.lea_r64_mem(RSI, RAX, 8)
            return
        if t == _CHAR:
            self._gen_expr(expr, expected=_CHAR)
            self._gen_char_buffer()
            return
        if t == _SCALAR and self._expr_type(expr) == "Bool":
            l_false, l_end = self._new_label(), self._new_label()
            self._gen_expr(expr, expected=_SCALAR)
            asm.test_r64_r64(RAX, RAX)
            asm.jcc(CC_E, l_false)
            label = self._new_label("__nova_data")
            asm.data_label(label, b"true")
            asm.lea_r64_label(RSI, label)
            asm.mov_r64_imm(RDX, 4)
            asm.jmp(l_end)
            asm.label(l_false)
            label = self._new_label("__nova_data")
            asm.data_label(label, b"false")
            asm.lea_r64_label(RSI, label)
            asm.mov_r64_imm(RDX, 5)
            asm.label(l_end)
            return
        self._gen_expr(expr, expected=_SCALAR)
        self._gen_i64_buffer()

    def _gen_append_bytes(self) -> None:
        """Append RSI/RDX bytes to the owned String object at RDI."""
        asm = self.asm
        l_loop, l_done = self._new_label(), self._new_label()
        asm.mov_r64_r64(R10, RSI)  # source cursor
        asm.mov_r64_r64(RCX, RDX)  # bytes remaining
        asm.mov_r64_load(R8, RDI, 0)
        asm.mov_r64_r64(R9, R8)
        asm.add_r64_r64(R9, RDX)
        asm.cmp_r64_imm(R9, _STRING_CAPACITY)
        asm.jcc(CC_A, _TRAP_LABEL)
        asm.lea_r64_mem(R11, RDI, 8)
        asm.add_r64_r64(R11, R8)
        asm.label(l_loop)
        asm.test_r64_r64(RCX, RCX)
        asm.jcc(CC_E, l_done)
        _emit_load_byte(asm, RAX, R10)
        asm.store_byte_r64(R11, RAX)
        asm.inc_r64(R10)
        asm.inc_r64(R11)
        asm.dec_r64(RCX)
        asm.jmp(l_loop)
        asm.label(l_done)
        asm.mov_r64_store(RDI, 0, R9)

    def _gen_owned_literal(self, dest: int, payload: bytes) -> None:
        asm = self.asm
        asm.mov_r64_imm(RAX, 0)
        asm.mov_r64_store(RBP, -dest, RAX)
        label = self._new_label("__nova_data")
        asm.data_label(label, payload)
        asm.lea_r64_label(RSI, label)
        asm.mov_r64_imm(RDX, len(payload))
        asm.lea_r64_mem(RDI, RBP, -dest)
        self._gen_append_bytes()

    def _gen_interpolation(self, expr, dest: int) -> None:
        self.asm.mov_r64_imm(RAX, 0)
        self.asm.mov_r64_store(RBP, -dest, RAX)
        for part in expr.parts:
            if isinstance(part, _A.StrLit):
                pt = _STR
            else:
                pt = self._analyze_expr(part, self._ctx.vartypes,
                                        self._ctx.name, self._ctx.ret_t)
            self._gen_display_source(part, pt)
            self.asm.lea_r64_mem(RDI, RBP, -dest)
            self._gen_append_bytes()

    def _gen_method_call(self, expr) -> None:
        asm = self.asm
        receiver = expr.callee.base
        name = expr.callee.name
        if name == "join":
            self._gen_join(expr)
            return
        receiver_t = self._analyze_expr(receiver, self._ctx.vartypes,
                                        self._ctx.name, self._ctx.ret_t)
        self._gen_place_addr(receiver)
        if receiver_t == _STRING:
            asm.push_r64(RAX)
            arg = expr.args[0]
            if name == "push" and isinstance(arg, _A.StrLit) and len(arg.value) == 1:
                # A one-scalar string is accepted by the older surface subset.
                self._gen_display_source(arg, _STR)
            else:
                at = self._analyze_expr(arg, self._ctx.vartypes,
                                        self._ctx.name, self._ctx.ret_t)
                self._gen_display_source(arg, at)
            asm.pop_r64(RDI)
            self._gen_append_bytes()
            asm.mov_r64_imm(RAX, 0)
            return
        # Vec.push: length at +0, inline elements at +8.
        asm.push_r64(RAX)
        self._gen_expr(expr.args[0], expected=receiver_t[1])
        asm.pop_r64(RCX)
        asm.mov_r64_load(RDX, RCX, 0)
        asm.cmp_r64_imm(RDX, _VEC_CAPACITY)
        asm.jcc(CC_AE, _TRAP_LABEL)
        asm.mov_r64_r64(RDI, RDX)
        asm.mov_r64_imm(R8, 8)
        asm.imul_r64_r64(RDI, R8)
        asm.add_r64_r64(RDI, RCX)
        asm.mov_r64_store(RDI, 8, RAX)
        asm.inc_r64(RDX)
        asm.mov_r64_store(RCX, 0, RDX)
        asm.mov_r64_imm(RAX, 0)

    def _gen_len(self, expr) -> None:
        asm = self.asm
        arg = expr.args[0]
        at = self._analyze_expr(arg, self._ctx.vartypes,
                                self._ctx.name, self._ctx.ret_t)
        if at in (_STR, _STRING):
            self._gen_display_source(arg, at)
            asm.mov_r64_r64(RAX, RDX)
            return
        self._gen_addr_of(arg, at)  # evaluate even when the length is static
        length = _static_sequence_length(at)
        if length is None:
            asm.mov_r64_load(RAX, RAX, 0)
        else:
            asm.mov_r64_imm(RAX, length)

    def _gen_reshape_checked(self, expr, dest: int) -> None:
        asm = self.asm
        target_t = self._resolve_type(expr.type_args[0], "reshape_checked target")
        source_t = self._analyze_expr(expr.args[0], self._ctx.vartypes,
                                      self._ctx.name, self._ctx.ret_t)
        wanted = _static_sequence_length(target_t)
        source_len = _static_sequence_length(source_t)
        l_err, l_end = self._new_label(), self._new_label()
        self._gen_addr_of(expr.args[0], source_t)
        asm.mov_r64_r64(R10, RAX)
        src_off = 0
        if source_t[0] == "vec":
            asm.mov_r64_load(RCX, R10, 0)
            src_off = 8
        else:
            asm.mov_r64_imm(RCX, source_len)
        asm.cmp_r64_imm(RCX, wanted)
        asm.jcc(CC_NE, l_err)
        asm.mov_r64_imm(RAX, 0)
        asm.mov_r64_store(RBP, -dest, RAX)
        self._copy_reg_to_mag(dest - 8, R10, src_off, wanted * 8)
        asm.jmp(l_end)
        asm.label(l_err)
        asm.mov_r64_imm(RAX, 1)
        asm.mov_r64_store(RBP, -dest, RAX)
        self._gen_expr(_A.StrLit("length mismatch"), expected=_STR)
        asm.mov_r64_store(RBP, 8 - dest, RAX)
        asm.label(l_end)

    def _gen_call(self, expr, dest_mag=None, expected=None) -> None:
        asm = self.asm
        callee = expr.callee
        if isinstance(callee, _A.Field):
            if callee.name == "join":
                self._gen_join(expr, dest_mag=dest_mag)
                return
            self._gen_method_call(expr)
            return
        if not isinstance(callee, _A.Var):
            raise CodegenError(
                f"unsupported call target {type(callee).__name__} "
                "(subset: direct calls to named functions)")
        name = callee.name
        if name == "print":
            raise CodegenError(
                "print(...) is a statement in the codegen subset, "
                "not a value-returning expression")
        if name == "len":
            self._gen_len(expr)
            return
        if name == "chars":
            raise CodegenError("chars(s) is supported as a for-loop iterable")
        if name == "reshape_checked":
            if dest_mag is None:
                dest_mag = self._temp_for(expr, expected)
            self._gen_reshape_checked(expr, dest_mag)
            return
        if name == "Vec":
            self._zero_region(dest_mag, 8)
            return
        fn = self.functions.get(name)
        if fn is None:
            raise CodegenError(
                f"unsupported call to {name!r} (no such fn in program)")
        param_ts, ret_t = self.fn_types[name]
        if len(expr.args) != len(fn.params):
            raise CodegenError(
                f"call to {name!r} takes {len(fn.params)} argument(s), "
                f"got {len(expr.args)}")
        composite_ret = _is_composite_t(ret_t)
        shift = 1 if composite_ret else 0
        sret_dest = dest_mag
        if composite_ret and sret_dest is None:
            sret_dest = self._temp_for(expr, ret_t)
        for arg, pt in zip(expr.args, param_ts):
            # Left-to-right, spilled on the stack: scalar value in
            # RAX, or the address of a composite value (place/temp).
            self._gen_expr(arg, expected=pt)
            asm.push_r64(RAX)
        for i in reversed(range(len(expr.args))):
            asm.pop_r64(ARG_REGS[i + shift])
        if composite_ret:
            asm.lea_r64_mem(RDI, RBP, -sret_dest)
        asm.call(name)

    # -- print --
    def _gen_print(self, args) -> None:
        if len(args) != 1:
            raise CodegenError(f"print takes 1 argument, got {len(args)}")
        arg = args[0]
        if isinstance(arg, _A.StrLit):
            self._gen_write_payload(arg.value.encode("utf-8") + b"\n")
            return
        _at = self._analyze_expr(arg, self._ctx.vartypes, self._ctx.name,
                                 self._ctx.ret_t)
        if _at in (_STR, _STRING, _CHAR):
            self._gen_display_source(arg, _at)
            self.asm.mov_r64_imm(RAX, 1)
            self.asm.mov_r64_imm(RDI, 1)
            self.asm.syscall()
            self._gen_write_payload(b"\n")
            return
        if _at not in (_SCALAR, _UNIT):
            raise CodegenError(
                "print argument must have Display (i64/Bool/str/String), "
                f"got {_type_str(_at)}")
        tyname = self._expr_type(arg)
        if tyname == "Bool":
            # Display(Bool) is true/false, not the 0/1 int payload.
            asm = self.asm
            l_false, l_end = self._new_label(), self._new_label()
            self._gen_expr(arg)
            asm.test_r64_r64(RAX, RAX)
            asm.jcc(CC_E, l_false)
            self._gen_write_payload(b"true\n")
            asm.jmp(l_end)
            asm.label(l_false)
            self._gen_write_payload(b"false\n")
            asm.label(l_end)
        elif tyname == "unit":
            self._gen_expr(arg)
            self._gen_write_payload(b"\n")  # Display(Unit) is empty
        else:
            self._gen_expr(arg)
            self._gen_print_int()

    def _gen_write_payload(self, payload: bytes) -> None:
        asm = self.asm
        label = self._new_label("__nova_data")
        asm.data_label(label, payload)
        asm.mov_r64_imm(RAX, 1)   # SYS_write
        asm.mov_r64_imm(RDI, 1)   # stdout
        asm.lea_r64_label(RSI, label)
        asm.mov_r64_imm(RDX, len(payload))
        asm.syscall()

    def _gen_print_int(self) -> None:
        """Runtime itoa: RAX -> decimal + newline via one write(2).

        Builds the text backwards in the frame's scratch buffer
        (magnitude first, unsigned division so INT64_MIN works),
        hence clobbers RAX/RCX/RDX/RSI/RDI/R8 -- all caller-saved,
        and locals live in [rbp - slot], never in registers.
        """
        asm = self.asm
        end_disp = -self._ctx.scratch_end
        l_pos, l_loop, l_done = (self._new_label(), self._new_label(),
                                 self._new_label())
        # r8 = negative flag; rsi walks the buffer backwards
        asm.lea_r64_mem(RSI, RBP, end_disp)
        asm.mov_r64_imm(R8, 0)
        asm.test_r64_r64(RAX, RAX)
        asm.jcc(CC_NS, l_pos)
        asm.mov_r64_imm(R8, 1)
        asm.neg_r64(RAX)
        asm.label(l_pos)
        asm.dec_r64(RSI)
        asm.store_byte_imm(RSI, 10)  # '\n'
        asm.label(l_loop)
        asm.xor_r64_r64(RDX, RDX)
        asm.mov_r64_imm(RCX, 10)
        asm.div_r64(RCX)
        asm.add_r64_imm(RDX, 48)  # '0'
        asm.dec_r64(RSI)
        asm.store_byte_r64(RSI, RDX)
        asm.test_r64_r64(RAX, RAX)
        asm.jcc(CC_NE, l_loop)
        asm.test_r64_r64(R8, R8)
        asm.jcc(CC_E, l_done)
        asm.dec_r64(RSI)
        asm.store_byte_imm(RSI, 45)  # '-'
        asm.label(l_done)
        asm.lea_r64_mem(RDX, RBP, end_disp)
        asm.sub_r64_r64(RDX, RSI)
        asm.mov_r64_imm(RDI, 1)
        asm.mov_r64_imm(RAX, 1)  # SYS_write
        asm.syscall()


def _generate_general_elf(decls, *, use_tools: bool = True,
                          opt_level: int = 0) -> bytes:
    """General-path ELF for parsed `decls` (deterministic bytes)."""
    module = _load_elf_emitter() if use_tools else None
    asm_cls = (getattr(module, "Assembler", None) if module else None) \
        or _FallbackAssembler
    code = _GeneralCompiler(list(decls), asm_cls(),
                            opt_level=opt_level).compile()
    if module is not None and hasattr(module, "emit_code"):
        return module.emit_code(code)
    return _wrap_fallback_code(code)


# ------------------------------------------------------------------- files

def compile_source(source: str, *, opt_level: int = 0) -> bytes:
    """Compile Nova source (subset above) to direct ELF64 bytes.

    `opt_level` 0 (default) is the historical naive codegen; 1 adds
    constant folding + binary-op peepholes; 2 adds conservative
    loop-local register allocation (see module docstring)."""
    return lower_source(source, opt_level=opt_level).to_bytes()


compile_program = compile_source  # alias


def default_output_path(input_path) -> Path:
    """`hello.nova` -> `hello` (never equal to the input path)."""
    p = Path(input_path)
    out = p.with_suffix("") if p.suffix else p
    if out == p:
        out = p.with_name(p.name + ".out")
    return out


def _write_executable(path: Path, data: bytes) -> None:
    path.write_bytes(data)
    path.chmod(0o755)


def compile_file(input_path, output_path=None, *, opt_level: int = 0) -> Path:
    """Compile `input_path` (.nova) to an executable at `output_path`
    (default: `default_output_path(input_path)`); returns its Path."""
    src = Path(input_path)
    data = compile_source(src.read_text(encoding="utf-8"),
                          opt_level=opt_level)
    out = Path(output_path) if output_path is not None \
        else default_output_path(src)
    _write_executable(out, data)
    return out
