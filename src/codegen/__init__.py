"""Nova codegen: subset -> direct ELF64 via tools/elf_emitter.

    from codegen import compile_source, compile_file, CodegenError
    Path("hello").write_bytes(compile_source('fn main() { print("hi"); }'))
    Path("fib").write_bytes(compile_source(Path("fib.nova").read_text()))

`lower_source` returns a `CompiledProgram` (legacy literal subset,
exact stdout payload + exit code) or a `MachineProgram` (general
subset: real calls/registers/stack code, value computed at runtime).
See compiler.py's module docstring for the exact subsets.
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
    lower_source,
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
    "lower_source",
]
