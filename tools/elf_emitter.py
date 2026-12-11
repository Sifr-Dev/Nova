#!/usr/bin/env python3
"""Minimal direct ELF64 emitter for tiny x86-64 Linux programs.

Emits a static, interpreter-less ELF64 executable (base ``0x400000``)
containing hand-assembled syscall code -- no assembler or linker needed:

  * hello mode (default): ``write(1, msg, len(msg))`` then ``exit(code)``
  * exit-only mode:       ``exit(code)``
  * code mode:            arbitrary bytes from :class:`Assembler` /
    :func:`emit_code` -- named labels, ``call``/``jmp``/conditional
    branches (rel32), 64-bit register moves and arithmetic, and naive
    stack-slot access (``[rbp + disp]``), so compiled programs can have
    real functions, recursion, and a stack frame. The assembler is
    deliberately tiny and deterministic: no optimisation, register
    allocation is the caller's job (expression temps are pushed/popped
    on the stack by the compiler).

The layout satisfies the strict Nova direct ELF profile checked by
``tools/elf_check.py``: ET_EXEC / EM_X86_64, ``e_phoff == 64``, one
page-aligned (``p_align == 0x1000``) R+X PT_LOAD covering the whole file
at 0x400000, one non-exec PT_GNU_STACK, no sections, no notes, no
PT_INTERP/PT_DYNAMIC, and no padding bytes (hence deterministic output).

Usage:
    python3 tools/elf_emitter.py -o hello            # writes "hello\\n", exits 0
    python3 tools/elf_emitter.py -o exit42 --no-message --exit-code 42
    python3 tools/elf_emitter.py --message 'hi\\n' --exit-code 3 > out

As a library:
    from elf_emitter import emit_exit, emit_hello
    Path("exit42").write_bytes(emit_exit(42))
    Path("hello").write_bytes(emit_hello(b"hello\\n", exit_code=0))

    # Arbitrary code (e.g. compiled Nova functions that call each other):
    asm = Assembler()
    asm.label("_start").call("answer").mov_r64_r64(RDI, RAX)
    asm.mov_r64_imm(RAX, SYS_EXIT).syscall()
    asm.label("answer").mov_r64_imm(RAX, 42).ret()
    Path("prog").write_bytes(emit_code(asm.finish()))

Stdlib only. ``\\n``/``\\t``/``\\\\`` escapes in --message are decoded.
"""
from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

BASE = 0x400000
EHDR_SIZE = 64
PHDR_SIZE = 56

ET_EXEC = 2
EM_X86_64 = 62
PT_LOAD = 1
PT_GNU_STACK = 0x6474E551
PF_X, PF_W, PF_R = 1, 2, 4

_EHDR = struct.Struct("<16sHHIQQQIHHHHHH")  # 64 bytes
_PHDR = struct.Struct("<IIQQQQQQ")          # 56 bytes
assert _EHDR.size == EHDR_SIZE and _PHDR.size == PHDR_SIZE

# Linux x86-64 syscall numbers
SYS_WRITE = 1
SYS_EXIT = 60

# mov eax, imm32 / mov edi, imm32 / mov edx, imm32
_MOV_EAX = b"\xb8"
_MOV_EDI = b"\xbf"
_MOV_EDX = b"\xba"
# lea rsi, [rip + disp32]
_LEA_RSI_RIP = b"\x48\x8d\x35"
_SYSCALL = b"\x0f\x05"


def _mov(opcode: bytes, imm32: int) -> bytes:
    return opcode + struct.pack("<I", imm32)


def _code(message: bytes | None, exit_code: int) -> bytes:
    """Hand-assembled entry code; appends `message` after the syscalls."""
    if not 0 <= exit_code <= 0xFF:
        raise ValueError(f"exit_code must be in 0..255, got {exit_code!r}")
    code = bytearray()
    if message is not None:
        code += _mov(_MOV_EAX, SYS_WRITE)   # eax = write
        code += _mov(_MOV_EDI, 1)           # edi = stdout
        lea_at = len(code)
        code += _LEA_RSI_RIP + b"\x00\x00\x00\x00"  # rsi = &msg (patched below)
        code += _mov(_MOV_EDX, len(message))  # edx = length
        code += _SYSCALL
    code += _mov(_MOV_EAX, SYS_EXIT)        # eax = exit
    code += _mov(_MOV_EDI, exit_code)       # edi = code
    code += _SYSCALL
    if message is not None:
        # disp32 is relative to the end of the lea instruction; the
        # message immediately follows all of the code assembled so far.
        disp = len(code) - (lea_at + len(_LEA_RSI_RIP) + 4)
        struct.pack_into("<i", code, lea_at + len(_LEA_RSI_RIP), disp)
        code += message
    return bytes(code)


# --------------------------------------------------------------------------
# Tiny x86-64 assembler: registers, naive stack slots, calls/branches.
#
# Register numbers follow the encoding (and SysV AMD64 conventions):
#   RAX=0 RCX=1 RDX=2 RBX=3 RSP=4 RBP=5 RSI=6 RDI=7 R8..R15=8..15
# Argument registers: RDI, RSI, RDX, RCX, R8, R9; return value: RAX.
# All methods return `self` so calls can be chained. Output is a pure
# function of the emitted calls (label/data order is insertion order),
# hence deterministic ELF bytes.
# --------------------------------------------------------------------------

RAX, RCX, RDX, RBX, RSP, RBP, RSI, RDI = range(8)
R8, R9, R10, R11, R12, R13, R14, R15 = range(8, 16)
ARG_REGS = (RDI, RSI, RDX, RCX, R8, R9)

# Condition codes (low nibble of 0F 8x / 0F 9x)
CC_O, CC_NO, CC_B, CC_AE, CC_E, CC_NE, CC_BE, CC_A = range(8)
CC_S, CC_NS, CC_P, CC_NP, CC_L, CC_GE, CC_LE, CC_G = range(8, 16)


def _rex(w=False, r=False, b=False) -> bytes:
    return bytes([0x40 | (0x08 if w else 0) | (0x04 if r else 0)
                  | (0x01 if b else 0)])


def _modrm(mod: int, reg: int, rm: int) -> int:
    return ((mod & 3) << 6) | ((reg & 7) << 3) | (rm & 7)


class Assembler:
    """Minimal deterministic x86-64 assembler (subset used by codegen).

    Code labels (`label`) and data labels (`data_label`, payload appended
    after all code by `finish`) share one namespace for branches/leas;
    rel32 fixups are patched in `finish`. Memory operands support a
    single base register plus disp8/disp32 -- enough for the naive
    ``[rbp - slot]`` stack frame the Nova compiler emits (rsp needs a
    SIB byte, handled here; rsp/r12-based *byte* stores are rejected).
    """

    def __init__(self):
        self.code = bytearray()
        self.data = bytearray()
        self.labels: dict[str, int] = {}
        self.data_labels: dict[str, int] = {}
        self._fixups: list[tuple[int, str]] = []  # (disp32 offset, label)

    # -- buffer / labels --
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
        """Code + data, with all rel32 fixups patched (disp from the
        end of the referencing instruction)."""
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

    # -- moves / immediates --
    def mov_r64_imm(self, reg: int, value: int):
        if -2**31 <= value < 2**31:
            # mov r64, imm32: REX.W + C7 /0 (sign-extended; B8+r with
            # REX.W would be the imm64 movabs form instead)
            self.code += _rex(w=True, b=reg >= 8)
            self.code += bytes([0xC7, _modrm(3, 0, reg)])
            self.code += struct.pack("<i", value)
        elif -2**63 <= value < 2**64:  # movabs r64, imm64
            self.code += _rex(w=True, b=reg >= 8)
            self.code += bytes([0xB8 + (reg & 7)])
            self.code += struct.pack("<Q", value & 0xFFFFFFFFFFFFFFFF)
        else:
            raise ValueError(f"immediate out of range: {value!r}")
        return self

    def mov_r64_r64(self, dst: int, src: int):
        self.code += _rex(w=True, r=src >= 8, b=dst >= 8)
        self.code += bytes([0x89, _modrm(3, src, dst)])
        return self

    def _mem(self, opcode: int, reg: int, base: int, disp: int):
        """opcode /r with reg and [base + disp] (disp8/disp32/none)."""
        self.code += _rex(w=True, r=reg >= 8, b=base >= 8)
        self.code += bytes([opcode])
        if disp == 0 and (base & 7) != 5:
            mod, tail = 0, b""
        elif -128 <= disp <= 127:
            mod, tail = 1, struct.pack("<b", disp)
        else:
            mod, tail = 2, struct.pack("<i", disp)
        sib = b"\x24" if (base & 7) == 4 else b""  # [rsp]: no index
        self.code += bytes([_modrm(mod, reg, base)]) + sib + tail
        return self

    def mov_r64_load(self, dst: int, base: int, disp: int):
        return self._mem(0x8B, dst, base, disp)

    def mov_r64_store(self, base: int, disp: int, src: int):
        return self._mem(0x89, src, base, disp)

    def lea_r64_mem(self, dst: int, base: int, disp: int):
        return self._mem(0x8D, dst, base, disp)

    def lea_r64_label(self, dst: int, name: str):
        self.code += _rex(w=True, r=dst >= 8)
        self.code += bytes([0x8D, _modrm(0, dst, 5)])  # [rip + disp32]
        return self._rel32(name)

    # -- stack --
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

    # -- arithmetic --
    def _alu_r64_r64(self, opcode: int, dst: int, src: int):
        self.code += _rex(w=True, r=src >= 8, b=dst >= 8)
        self.code += bytes([opcode, _modrm(3, src, dst)])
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
        self.code += _rex(w=True, b=reg >= 8)
        if -128 <= value <= 127:
            self.code += bytes([0x83, _modrm(3, ext, reg)])
            self.code += struct.pack("<b", value)
        elif -2**31 <= value < 2**31:
            self.code += bytes([0x81, _modrm(3, ext, reg)])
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
        self.code += _rex(w=True, b=reg >= 8)
        self.code += bytes([0xF7, _modrm(3, ext, reg)])
        return self

    def neg_r64(self, reg):
        return self._unary_r64(3, reg)

    def not_r64(self, reg):
        return self._unary_r64(2, reg)

    def div_r64(self, reg):   # unsigned: rdx:rax /= reg
        return self._unary_r64(6, reg)

    def idiv_r64(self, reg):  # signed: rdx:rax /= reg (needs cqo first)
        return self._unary_r64(7, reg)

    def imul_r64_r64(self, dst, src):
        self.code += _rex(w=True, r=dst >= 8, b=src >= 8)
        self.code += b"\x0f\xaf" + bytes([_modrm(3, dst, src)])
        return self

    def cqo(self):
        self.code += b"\x48\x99"
        return self

    def inc_r64(self, reg):
        self.code += _rex(w=True, b=reg >= 8)
        self.code += bytes([0xFF, _modrm(3, 0, reg)])
        return self

    def dec_r64(self, reg):
        self.code += _rex(w=True, b=reg >= 8)
        self.code += bytes([0xFF, _modrm(3, 1, reg)])
        return self

    def setcc_r64(self, cc: int, reg: int):
        """reg = 1 if the last comparison satisfied `cc`, else 0."""
        self.xor_r64_r64(reg, reg)
        if reg >= 8:
            self.code += b"\x41"  # REX.B (byte op, no REX.W)
        self.code += bytes([0x0F, 0x90 + cc, _modrm(3, 0, reg)])
        return self

    def movzx_r64_r32(self, dst, src):
        self.code += _rex(w=True, r=src >= 8, b=dst >= 8)
        self.code += b"\x0f\xb7" + bytes([_modrm(3, src, dst)])
        return self

    # -- byte stores through a pointer register (itoa scratch buffer) --
    def store_byte_r64(self, ptr: int, src8: int):
        if (ptr & 7) == 4:
            raise ValueError("byte store through rsp/r12 needs a SIB byte")
        self.code += _rex(r=src8 >= 8, b=ptr >= 8)
        self.code += bytes([0x88, _modrm(0, src8, ptr)])
        return self

    def store_byte_imm(self, ptr: int, value: int):
        if (ptr & 7) == 4:
            raise ValueError("byte store through rsp/r12 needs a SIB byte")
        if not 0 <= value <= 0xFF:
            raise ValueError(f"byte out of range: {value!r}")
        self.code += _rex(b=ptr >= 8)
        self.code += bytes([0xC6, _modrm(0, 0, ptr), value])
        return self

    # -- control flow --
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
        self.code += _SYSCALL
        return self

    def nop(self):
        self.code += b"\x90"
        return self


def _wrap(code: bytes, entry_offset: int = 0) -> bytes:
    """Wrap raw code (+ trailing data) in the strict ELF layout."""
    if not code:
        raise ValueError("cannot emit an empty program")
    if not 0 <= entry_offset < len(code):
        raise ValueError(f"entry_offset {entry_offset} outside code")
    phnum = 2  # PT_LOAD + PT_GNU_STACK
    code_off = EHDR_SIZE + phnum * PHDR_SIZE
    entry = BASE + code_off + entry_offset
    total = code_off + len(code)

    ident = b"\x7fELF" + bytes([2, 1, 1, 0, 0]) + b"\x00" * 7
    ehdr = _EHDR.pack(
        ident, ET_EXEC, EM_X86_64, 1, entry, EHDR_SIZE, 0, 0,
        EHDR_SIZE, PHDR_SIZE, phnum, 0, 0, 0,
    )
    phdrs = b"".join((
        _PHDR.pack(PT_LOAD, PF_R | PF_X, 0, BASE, BASE, total, total, 0x1000),
        _PHDR.pack(PT_GNU_STACK, PF_R | PF_W, 0, 0, 0, 0, 0, 16),
    ))
    return ehdr + phdrs + code


def emit_code(code: bytes, entry_offset: int = 0) -> bytes:
    """Return a complete ELF64 for arbitrary `code` bytes.

    `entry_offset` is the byte offset of the entry point within `code`
    (default 0). Any trailing bytes are embedded data for the code to
    reference (e.g. ``Assembler.finish()`` output). Same strict layout
    as :func:`emit`, so the result passes ``elf_check --strict``.
    """
    return _wrap(bytes(code), entry_offset)


def emit(message: bytes | str | None = b"hello\n", exit_code: int = 0) -> bytes:
    """Return a complete ELF64 executable as bytes.

    `message=None` emits an exit-only program; otherwise the program
    writes `message` to stdout first. `exit_code` must be in 0..255.
    """
    if isinstance(message, str):
        message = message.encode()
    elif message is not None:
        message = bytes(message)
    if message is not None and len(message) > 0xFFFFFFFF:
        raise ValueError("message too long for imm32 length")

    return _wrap(_code(message, exit_code))


def emit_hello(message: bytes | str = b"hello\n", exit_code: int = 0) -> bytes:
    """ELF that writes `message` to stdout, then exits with `exit_code`."""
    return emit(message, exit_code)


def emit_exit(exit_code: int = 42) -> bytes:
    """ELF that only calls exit(`exit_code`)."""
    return emit(None, exit_code)


def _decode_escapes(text: str) -> bytes:
    # Interpret \n, \t, \\ (and leave other text) like a shell-ish literal.
    out = bytearray()
    i = 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            nxt = text[i + 1]
            simple = {"n": b"\n", "t": b"\t", "r": b"\r", "\\": b"\\"}
            if nxt in simple:
                out += simple[nxt]
                i += 2
                continue
        out += text[i].encode()
        i += 1
    return bytes(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="elf_emitter",
        description="Emit a tiny static x86-64 ELF64 (base 0x400000, no "
                    "interpreter) that writes a message and/or exits "
                    "with a code, via raw syscalls.",
    )
    ap.add_argument("output_pos", nargs="?", metavar="OUTPUT",
                    help="output file (same as -o)")
    ap.add_argument("-o", "--output", metavar="FILE",
                    help="write the ELF to FILE and make it executable; "
                         "without it, the ELF goes to stdout (binary)")
    ap.add_argument("--message", default="hello\\n",
                    help="message written to stdout (default: 'hello\\n'; "
                         "\\\\n, \\\\t, \\\\r, \\\\\\\\ decoded). Ignored with --no-message")
    ap.add_argument("--no-message", action="store_true",
                    help="emit an exit-only program (no write syscall)")
    ap.add_argument("--exit-code", type=int, default=0, metavar="N",
                    help="exit code in 0..255 (default: 0)")
    args = ap.parse_args(argv)

    if args.output_pos and args.output:
        ap.error("give OUTPUT either positionally or with -o/--output, not both")
    if not 0 <= args.exit_code <= 255:
        ap.error("--exit-code must be in 0..255")

    data = emit_exit(args.exit_code) if args.no_message else emit_hello(
        _decode_escapes(args.message), args.exit_code
    )

    out = args.output or args.output_pos
    if out:
        p = Path(out)
        p.write_bytes(data)
        p.chmod(0o755)
    else:
        sys.stdout.buffer.write(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
