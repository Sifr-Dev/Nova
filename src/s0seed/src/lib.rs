//! S0 seed compiler (pre-freeze, narrowed subset).
//!
//! Rust std-only compiler for a deliberately small subset of Nova:
//! `i8`–`u64`/`Bool`/`str`/`Array[...]`/struct/enum functions and
//! records, builtin `Result<T, E>`/`Option<T>` with `?`/`fail`,
//! `match` (`.Ctor` patterns, `when` guards, exhaustive-checked),
//! `if`/`else`, `while`/`break`/`continue`, `for` over arrays and
//! ranges, `defer` (LIFO on structured exits), `return`,
//! `let`/`let mut`, assignment (incl. compound, field and index
//! places), calls and recursion, checked arithmetic, `print` of an
//! integer width, a `Bool`, or a `str`, and the `len`/`bump_alloc`/
//! `read_file`/`write_file` intrinsics over a 256 KiB `mmap` bump
//! arena. Output is a direct strict-profile x86-64 Linux ELF
//! (layout ported from `tools/elf_emitter.py`).
//!
//! This is NOT the full frozen subset F0 of `spec/BOOTSTRAP.md` SS3:
//! everything outside the subset above is rejected fail-closed.
//! See `README.md` for the exact included/excluded lists. Milestone:
//! the oracle `hello`/`fib` examples compile and run with the same
//! stdout/exit code as the O0 oracle (`src/oracle/`).

use std::fmt;

pub mod asm;
pub mod codegen;
pub mod elf;
pub mod lexer;
pub mod parser;

/// A compile failure. `Display` is already prefixed with
/// `parse error:` / `codegen error:` (mirroring the Python codegen
/// CLI convention); the `s0seed` binary prints it verbatim and
/// exits 2 without publishing an output file.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CompileError(pub String);

impl fmt::Display for CompileError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for CompileError {}

pub type Result<T> = std::result::Result<T, CompileError>;

pub(crate) fn parse_error(msg: impl Into<String>, offset: usize) -> CompileError {
    CompileError(format!("parse error: {} at offset {}", msg.into(), offset))
}

pub(crate) fn codegen_error(msg: impl Into<String>) -> CompileError {
    CompileError(format!("codegen error: {}", msg.into()))
}

/// Compile Nova source (narrowed S0 subset, see crate docs) to a
/// complete direct strict-profile ELF64 executable.
pub fn compile_source(source: &str) -> Result<Vec<u8>> {
    let tokens = lexer::lex(source)?;
    let program = parser::parse(tokens)?;
    codegen::compile_program(&program)
}
