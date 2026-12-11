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
    (signed; division by zero traps, like the hardware),
    comparisons, short-circuit ``&&``/``||``, unary ``-``/``!``,
    ``if`` expressions and block expressions.

General codegen is naive by design: parameters/locals live in
``[rbp - slot]`` stack slots, binary operands are spilled with
``push``/``pop`` around the right-hand side, results flow through
RAX (RCX holds the right operand), and ``print(e)`` for i64 ``e``
uses a runtime itoa over a stack scratch buffer (one ``write(2)``;
string/bool literals are embedded data). Name resolution is a flat
per-function scope (``let`` shadows, does not escape its block).
Types/effects are parsed; only the i64 restriction is enforced --
no full type checking.

Optimisation levels (``opt_level`` parameter / CLI ``-O``):

* ``-O0`` (default): exactly the naive shape above, byte-for-byte.
  This is the level ``bench/compare_codegen.py`` historically
  measured as "Nova codegen".
* ``-O1``: only semantics-preserving, local rewrites, in order:
  (a) constant folding of literal expressions
  (:mod:`codegen.folding` -- wrapping i64 arithmetic, truncating
  division, trapping ``/0`` and ``INT64_MIN / -1`` left to runtime,
  side-effecting operands never dropped except where short-circuit
  semantics already skip them); (b) binary-op peepholes -- an
  immediate RHS for ``+``/``-``/comparisons uses the assembler's
  ALU-immediate forms, and a simple RHS (literal, variable, ``-var``)
  is loaded straight into RCX instead of the ``push``/``pop`` spill.
  Locals stay in stack slots; there is still no register allocation,
  inlining, or loop transformation. The legacy literal path ignores
  the level (its payload is already exact). See
  ``OPTIMIZATIONS.md`` beside this file for the cost model, the
  rejected alternatives (register-resident loop variables,
  ``setcc``), and measured -O0 vs -O1 numbers.

Canonical example (``examples/fib.nova``,
prints ``55``)::

    fn fib(n: i64) -> i64 {
        if n < 2 { return n; }
        return fib(n - 1) + fib(n - 2);
    }
    fn main() { print(fib(10)); }
"""
from __future__ import annotations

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
    from .folding import fold_expr, literal_value, wrap_i64
except ImportError:  # direct-module load fallback
    from folding import fold_expr, literal_value, wrap_i64  # noqa: F401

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
    if opt_level not in (0, 1):
        raise CodegenError(
            f"unsupported opt_level {opt_level!r} (want 0 or 1; "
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
    if main.name != "main" or main.params:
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
    default; 1 = constant folding + binary-op peepholes, see the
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
    decls = _parse(source)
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


def _validate_general_program(decls) -> dict:
    """Program-level rules of the general subset; returns name->FnDecl."""
    if not decls:
        raise CodegenError("program has no fn main()")
    functions = {}
    for d in decls:
        if d.name in functions:
            raise CodegenError(f"duplicate fn {d.name}() definitions")
        functions[d.name] = d
    if "main" not in functions:
        raise CodegenError("program has no fn main()")
    if "print" in functions:
        raise CodegenError("fn print() is reserved by the codegen subset")
    for d in decls:
        if d.name.startswith("__nova_"):
            raise CodegenError(
                f"fn name {d.name!r} is reserved (prefix __nova_)")
        if len(d.params) > len(ARG_REGS):
            raise CodegenError(
                f"fn {d.name}() has {len(d.params)} parameters; subset "
                f"allows at most {len(ARG_REGS)} (SysV register args)")
        seen = set()
        for p in d.params:
            if p.name in seen:
                raise CodegenError(
                    f"duplicate parameter {p.name!r} in fn {d.name}()")
            seen.add(p.name)
            _check_i64_type(p.ty, f"parameter {p.name!r} of fn {d.name}()")
        _check_i64_type(d.ret, f"return type of fn {d.name}()",
                        allow_unit=True)
    if functions["main"].params:
        raise CodegenError("fn main() must take no parameters")
    return functions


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
    __slots__ = ("name", "slots", "next_slot", "scratch_end",
                 "ret_label", "loops")

    def __init__(self, name, slots, next_slot, scratch_end, ret_label):
        self.name = name
        self.slots = slots            # name -> positive [rbp - slot]
        self.next_slot = next_slot    # magnitude of the next free slot
        self.scratch_end = scratch_end  # magnitude of itoa buffer end
        self.ret_label = ret_label
        self.loops = []               # stack of (break, continue) labels


class _GeneralCompiler:
    def __init__(self, decls, asm, opt_level: int = 0):
        self.opt_level = _check_opt_level(opt_level)
        self._opt = self.opt_level >= 1
        self.decls = list(decls)
        self.functions = _validate_general_program(self.decls)
        self.asm = asm
        self._counter = 0
        self._ctx = None

    def _new_label(self, prefix="__nova_L") -> str:
        self._counter += 1
        return f"{prefix}{self._counter}"

    def compile(self) -> bytes:
        asm = self.asm
        asm.label(_ENTRY_LABEL)
        asm.call("main")
        asm.mov_r64_r64(RDI, RAX)
        asm.mov_r64_imm(RAX, 60)  # SYS_exit
        asm.syscall()
        for fn in self.decls:
            self._gen_function(fn)
        return asm.finish()

    # -- functions / blocks / statements --
    def _gen_function(self, fn) -> None:
        asm = self.asm
        total_slots = len(fn.params) + _count_lets(fn.body)
        frame = (total_slots * 8 + 32 + 15) // 16 * 16
        slots = {p.name: (i + 1) * 8 for i, p in enumerate(fn.params)}
        self._ctx = _FnCtx(fn.name, slots, len(fn.params) * 8,
                           total_slots * 8, f"__nova_ret_{fn.name}")
        asm.label(fn.name)
        asm.push_r64(RBP)
        asm.mov_r64_r64(RBP, RSP)
        if frame:
            asm.sub_r64_imm(RSP, frame)
        for i, p in enumerate(fn.params):
            asm.mov_r64_store(RBP, -slots[p.name], ARG_REGS[i])
        self._gen_block(fn.body, want_tail=True)
        asm.label(self._ctx.ret_label)
        asm.leave()
        asm.ret()
        self._ctx = None

    def _gen_block(self, block, *, want_tail: bool) -> None:
        """Statements of `block`; if want_tail, its tail (or 0) ends
        in RAX. Lets are scoped to the block (slot numbers are not
        reused, so shadowing never aliases)."""
        ctx = self._ctx
        saved = dict(ctx.slots)
        for stmt in block.stmts:
            self._gen_stmt(stmt)
        if block.tail is not None:
            self._gen_expr(block.tail)
        elif want_tail:
            self.asm.mov_r64_imm(RAX, 0)
        ctx.slots = saved

    def _alloc_slot(self) -> int:
        self._ctx.next_slot += 8
        return self._ctx.next_slot

    def _slot_of(self, name: str) -> int:
        try:
            return self._ctx.slots[name]
        except KeyError:
            raise CodegenError(
                f"undeclared variable {name!r} in fn {self._ctx.name}() "
                "(subset: parameters and lets only)") from None

    def _gen_stmt(self, stmt) -> None:
        asm = self.asm
        if isinstance(stmt, _A.Let):
            self._gen_expr(stmt.value)
            slot = self._alloc_slot()
            asm.mov_r64_store(RBP, -slot, RAX)
            self._ctx.slots[stmt.name] = slot
            return
        if isinstance(stmt, _A.Assign):
            if not isinstance(stmt.place, _A.Var):
                raise CodegenError(
                    "assignment place must be a variable "
                    "(subset: no dereference assignment)")
            slot = self._slot_of(stmt.place.name)
            self._gen_expr(stmt.value)
            asm.mov_r64_store(RBP, -slot, RAX)
            return
        if isinstance(stmt, _A.Return):
            if stmt.value is not None:
                self._gen_expr(stmt.value)
            else:
                asm.mov_r64_imm(RAX, 0)
            asm.jmp(self._ctx.ret_label)
            return
        if isinstance(stmt, _A.While):
            l_cond = self._new_label()
            l_end = self._new_label()
            asm.label(l_cond)
            self._gen_expr(stmt.cond)
            asm.test_r64_r64(RAX, RAX)
            asm.jcc(CC_E, l_end)
            self._ctx.loops.append((l_end, l_cond))
            self._gen_block(stmt.body, want_tail=False)
            self._ctx.loops.pop()
            asm.jmp(l_cond)
            asm.label(l_end)
            return
        if isinstance(stmt, (_A.Break, _A.Continue)):
            if not self._ctx.loops:
                kind = "break" if isinstance(stmt, _A.Break) else "continue"
                raise CodegenError(f"`{kind}` outside a while loop")
            target = self._ctx.loops[-1][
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
        raise CodegenError(
            f"unsupported statement {type(stmt).__name__} in fn "
            f"{self._ctx.name}() (subset: let/assign/return/while/"
            "break/continue/expression statements)")

    # -- expressions (result in RAX) --
    def _gen_expr(self, expr) -> None:
        asm = self.asm
        if self._opt:
            expr = fold_expr(expr)  # -O1 constant folding (folding.py)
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
            asm.mov_r64_load(RAX, RBP, -self._slot_of(expr.name))
            return
        if isinstance(expr, _A.Unary) and expr.op == "-":
            self._gen_expr(expr.operand)
            asm.neg_r64(RAX)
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
        if isinstance(expr, _A.StrLit):
            raise CodegenError(
                "string literal is only supported as a print(...) "
                "argument in the codegen subset (i64 expressions only)")
        raise CodegenError(
            f"unsupported expression {type(expr).__name__} (subset: "
            "i64 literals, variables, calls, arithmetic/comparison/"
            "logic, if/block expressions)")

    def _gen_binary(self, expr) -> None:
        asm = self.asm
        op = expr.op
        if op in ("&&", "||"):
            l_short, l_end = self._new_label(), self._new_label()
            self._gen_expr(expr.left)
            asm.test_r64_r64(RAX, RAX)
            asm.jcc(CC_E if op == "&&" else CC_NE, l_short)
            self._gen_expr(expr.right)
            asm.test_r64_r64(RAX, RAX)
            asm.jcc(CC_E, l_short)
            asm.mov_r64_imm(RAX, 1)
            asm.jmp(l_end)
            asm.label(l_short)
            asm.mov_r64_imm(RAX, 0)
            asm.label(l_end)
            return
        # -O1 peepholes (opt-in; the -O0 path below is byte-identical
        # to the historical naive spill). Evaluation order is kept:
        # the left operand is always generated first. A literal RHS
        # may use ALU-immediate forms; a simple RHS (literal/var/-var)
        # is loaded straight into RCX after the left operand, so the
        # push/pop spill of the left value is unnecessary. A simple
        # RHS cannot trap or call, and a callee cannot mutate this
        # frame's slots, so loading it after a left-side call still
        # yields the same value.
        if self._opt:
            rv = literal_value(expr.right)
            if rv is not None and -2**31 <= rv < 2**31:
                if op == "+":
                    self._gen_expr(expr.left)
                    asm.add_r64_imm(RAX, rv)
                    return
                if op == "-":
                    self._gen_expr(expr.left)
                    asm.sub_r64_imm(RAX, rv)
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
        elif op == "-":
            asm.sub_r64_r64(RAX, RCX)
        elif op == "*":
            asm.imul_r64_r64(RAX, RCX)
        elif op == "/":
            asm.cqo()
            asm.idiv_r64(RCX)
        elif op == "%":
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
        """Emit `expr` into `reg` if it is a simple (non-trapping,
        non-calling) operand; return False (emitting nothing) if not.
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
            asm.mov_r64_load(reg, RBP, -self._slot_of(expr.name))
            return True
        if isinstance(expr, _A.Unary) and expr.op == "-":
            operand = expr.operand
            if isinstance(operand, _A.Var):
                asm.mov_r64_load(reg, RBP, -self._slot_of(operand.name))
                asm.neg_r64(reg)
                return True
            v = literal_value(operand)
            if v is not None:
                asm.mov_r64_imm(reg, wrap_i64(-v))
                return True
        return False

    def _gen_call(self, expr) -> None:
        asm = self.asm
        callee = expr.callee
        if not isinstance(callee, _A.Var):
            raise CodegenError(
                f"unsupported call target {type(callee).__name__} "
                "(subset: direct calls to named functions)")
        name = callee.name
        if name == "print":
            raise CodegenError(
                "print(...) is a statement in the codegen subset, "
                "not a value-returning expression")
        fn = self.functions.get(name)
        if fn is None:
            raise CodegenError(
                f"unsupported call to {name!r} (no such fn in program)")
        if len(expr.args) != len(fn.params):
            raise CodegenError(
                f"call to {name!r} takes {len(fn.params)} argument(s), "
                f"got {len(expr.args)}")
        for arg in expr.args:  # left-to-right, spilled on the stack
            self._gen_expr(arg)
            asm.push_r64(RAX)
        for i in reversed(range(len(expr.args))):
            asm.pop_r64(ARG_REGS[i])
        asm.call(name)

    # -- print --
    def _gen_print(self, args) -> None:
        if len(args) != 1:
            raise CodegenError(f"print takes 1 argument, got {len(args)}")
        arg = args[0]
        if isinstance(arg, _A.StrLit):
            self._gen_write_payload(arg.value.encode("utf-8") + b"\n")
        elif isinstance(arg, _A.BoolLit):
            self._gen_write_payload(b"true\n" if arg.value else b"false\n")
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
    constant folding + binary-op peepholes (see module docstring)."""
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
