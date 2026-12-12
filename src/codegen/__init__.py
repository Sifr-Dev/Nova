"""Nova codegen: subset -> direct ELF64 via tools/elf_emitter.

    from codegen import compile_source, compile_file, CodegenError
    Path("hello").write_bytes(compile_source('fn main() { print("hi"); }'))
    Path("fib").write_bytes(compile_source(Path("fib.nova").read_text()))
    Path("fib").write_bytes(compile_source(src, opt_level=1))  # -O1
    Path("fib").write_bytes(compile_source(src, opt_level=2))  # -O2

`lower_source` returns a `CompiledProgram` (legacy literal subset,
exact stdout payload + exit code) or a `MachineProgram` (general
subset: real calls/registers/stack code, value computed at runtime).
`opt_level=1` enables constant folding + binary-op peepholes for the
general path (default 0 = historical naive codegen); `opt_level=2`
adds conservative loop-local register allocation. See
compiler.py's module docstring and OPTIMIZATIONS.md for the exact
subsets, the cost model, and measured numbers.
"""
from .compiler import (
    CodegenError,
    CompiledProgram,
    MachineProgram,
    ParseError,
    compile_file,
    compile_program,
    compile_source,
    default_output_path,
    fold_expr,
    lower_source,
    wrap_i64,
)

__version__ = "0.1.0"

__all__ = [
    "CodegenError",
    "CompiledProgram",
    "MachineProgram",
    "ParseError",
    "compile_file",
    "compile_program",
    "compile_source",
    "default_output_path",
    "fold_expr",
    "lower_source",
    "wrap_i64",
]
