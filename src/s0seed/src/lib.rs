//! S0 seed compiler (pre-freeze, narrowed subset).
//!
//! Rust std-only compiler for a deliberately small subset of Nova:
//! `i8`–`u64`/`Bool`/`str`/`char`/distinct `Bytes`/`Array[...]`/
//! struct/enum functions and records, string interpolation
//! (`"{expr}"` holes with Display), builtin `Result<T, E>`/
//! `Option<T>` with `?`/`fail`,
//! `match` (`.Ctor` patterns, `when` guards, exhaustive-checked),
//! `if`/`else`, `while`/`break`/`continue`, `for` over arrays and
//! ranges, `defer` (LIFO on structured exits), `return`,
//! `let`/`let mut`, assignment (incl. compound, field and index
//! places), calls and recursion, checked arithmetic, `print` of an
//! integer width, a `Bool`, a `str`, or a `char` (`Bytes` printing
//! is rejected: no Display), and the `len`/`bump_alloc`/
//! `read_file`/`write_file`/`argv_len`/`argv_get` intrinsics
//! (BUILTIN-IO SS3.0 argv surface: `Result<Str, ArgvError>` with
//! `.OutOfBounds`/`.InvalidUtf8` errors as values, never traps)
//! over a 16 MiB `mmap` bump arena (virtual reservation). Output
//! is a direct strict-profile x86-64 Linux ELF
//! (layout ported from `tools/elf_emitter.py`). Multiple files
//! form one translation unit (see [`compile_sources`]): each file
//! is a module, `pub` items are exported across files, and
//! non-`pub` items from another file are rejected (SV205).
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
    compile_sources(&[SourceFile {
        module: String::new(),
        source: source.to_string(),
    }])
}

/// One source file of a multi-file compilation unit: its dotted
/// module name (e.g. `helper`, `util.math`) and its text.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SourceFile {
    pub module: String,
    pub source: String,
}

impl SourceFile {
    pub fn new(module: impl Into<String>, source: impl Into<String>) -> Self {
        SourceFile {
            module: module.into(),
            source: source.into(),
        }
    }
}

fn normalize_module(module: &str) -> String {
    module.trim().replace("::", ".")
}

fn validate_module(module: &str, multi: bool) -> Result<()> {
    if module.is_empty() {
        if multi {
            return Err(codegen_error(
                "multi-file compilation requires a non-empty module name for every file",
            ));
        }
        return Ok(());
    }
    for seg in module.split('.') {
        let mut chars = seg.chars();
        let ok = match chars.next() {
            Some(c) if c.is_alphabetic() || c == '_' => {
                chars.all(|c| c.is_alphanumeric() || c == '_')
            }
            _ => false,
        };
        if !ok {
            return Err(codegen_error(format!(
                "invalid module name `{module}` (segments must be identifiers joined by `.`)"
            )));
        }
    }
    Ok(())
}

/// Lexically normalise a path into components (`/` sentinel first
/// for absolute paths; `.` dropped; `..` resolved lexically). No
/// filesystem access and no canonicalisation.
fn path_components(path: &std::path::Path) -> Vec<String> {
    use std::path::Component;
    let mut out: Vec<String> = Vec::new();
    let absolute = path.is_absolute();
    if absolute {
        out.push("/".to_string());
    }
    for comp in path.components() {
        match comp {
            Component::RootDir => {
                if !absolute {
                    out.push("/".to_string());
                }
            }
            Component::CurDir => {}
            Component::ParentDir => {
                let can_pop = matches!(out.last().map(|s| s.as_str()), Some(s) if s != "/" && s != "..");
                if can_pop {
                    out.pop();
                } else if !absolute {
                    out.push("..".to_string());
                }
            }
            Component::Normal(s) => out.push(s.to_string_lossy().into_owned()),
            Component::Prefix(p) => out.push(p.as_os_str().to_string_lossy().into_owned()),
        }
    }
    out
}

fn sanitize_segment(seg: &str) -> String {
    let mut out: String = seg
        .chars()
        .map(|c| {
            if c.is_alphanumeric() || c == '_' {
                c
            } else {
                '_'
            }
        })
        .collect();
    if out.is_empty() {
        out.push('_');
    }
    if out.chars().next().map(|c| c.is_ascii_digit()).unwrap_or(false) {
        out.insert(0, '_');
    }
    out
}

/// Map file paths to dotted module names (src layout): the common
/// root is the longest common directory prefix of all paths
/// (lexical, no canonicalisation); a file's module is its path
/// relative to that root, without the `.nova` suffix, with `/`
/// replaced by `.` and other non-identifier characters by `_`.
/// E.g. `src/main.nova` + `src/util/math.nova` -> `main`,
/// `util.math`. Returns one module per path, in input order.
pub fn modules_for_paths<P: AsRef<std::path::Path>>(paths: &[P]) -> Result<Vec<String>> {
    if paths.is_empty() {
        return Err(codegen_error("no input files"));
    }
    let all: Vec<Vec<String>> = paths.iter().map(|p| path_components(p.as_ref())).collect();
    for (i, comps) in all.iter().enumerate() {
        if comps.len() < 2 && !(comps.len() == 1 && comps[0] != "/") {
            // A bare file name has one component; "/" alone has none.
            if comps.is_empty() || (comps.len() == 1 && comps[0] == "/") {
                return Err(codegen_error(format!(
                    "input path `{}` has no file name",
                    paths[i].as_ref().display()
                )));
            }
        }
    }
    // Longest common directory prefix.
    let mut common = all[0].len().saturating_sub(1);
    for comps in &all[1..] {
        let mut n = 0;
        while n < common && n < comps.len().saturating_sub(1) && all[0][n] == comps[n] {
            n += 1;
        }
        common = n;
    }
    let mut out = Vec::new();
    for comps in &all {
        let rel = &comps[common..];
        if rel.is_empty() {
            return Err(codegen_error("input path has no file name"));
        }
        let mut segs: Vec<String> = Vec::new();
        for (idx, comp) in rel.iter().enumerate() {
            if idx + 1 == rel.len() {
                // File component: strip the final `.extension`.
                let stem = match comp.rfind('.') {
                    Some(0) | None => comp.as_str(),
                    Some(dot) => &comp[..dot],
                };
                segs.push(sanitize_segment(stem));
            } else {
                segs.push(sanitize_segment(comp));
            }
        }
        out.push(segs.join("."));
    }
    Ok(out)
}

/// Compile several `(path, source)` files as one translation unit,
/// deriving each file's module with [`modules_for_paths`].
pub fn compile_files(files: &[(std::path::PathBuf, String)]) -> Result<Vec<u8>> {
    let paths: Vec<std::path::PathBuf> = files.iter().map(|(p, _)| p.clone()).collect();
    let modules = modules_for_paths(&paths)?;
    let sources: Vec<SourceFile> = files
        .iter()
        .zip(modules)
        .map(|((_, s), m)| SourceFile {
            module: m,
            source: s.clone(),
        })
        .collect();
    compile_sources(&sources)
}

/// Compile a multi-file compilation unit (narrowed F0 multi-file
/// surface) to a strict-profile ELF.
///
/// Files are processed in sorted module order (bytewise), so the
/// caller's listing order never affects the artifact. All files
/// merge into one translation unit: item names live in one
/// namespace (a duplicate declaration anywhere is an error),
/// forward references across files work, and exactly one
/// `fn main` must exist. Visibility is basic `pub` enforcement:
/// an item declared without `pub` may only be referenced from its
/// own module (file); cross-module references to non-`pub` fns,
/// structs, or enums — bare, qualified (`helper::x`, `a.b::x`),
/// or via `use` — are rejected with an SV205-style codegen error
/// naming the item. `use a.b;` must resolve to a module (or
/// module+item) in the unit; unknown targets are rejected.
pub fn compile_sources(files: &[SourceFile]) -> Result<Vec<u8>> {
    if files.is_empty() {
        return Err(codegen_error(
            "outside the S0 subset: program has no fn main()",
        ));
    }
    let multi = files.len() > 1;
    let mut units: Vec<SourceFile> = files.to_vec();
    for u in &mut units {
        u.module = normalize_module(&u.module);
        validate_module(&u.module, multi)?;
    }
    // Sorted explicit order (BOOTSTRAP SS4.3): module byte order.
    units.sort_by(|a, b| a.module.cmp(&b.module).then_with(|| a.source.cmp(&b.source)));
    for w in units.windows(2) {
        if w[0].module == w[1].module {
            return Err(codegen_error(format!(
                "duplicate module `{}` in this compilation unit (each file must map to its own module)",
                if w[0].module.is_empty() {
                    "<root>"
                } else {
                    &w[0].module
                }
            )));
        }
    }
    // Lex all files first, collecting every struct name so cross-file
    // struct literals parse in the using file.
    let mut lexed: Vec<(String, Vec<lexer::Token>)> = Vec::new();
    let mut all_struct_names: Vec<String> = Vec::new();
    for u in &units {
        let toks = lexer::lex(&u.source).map_err(|e| tag_module(e, &u.module))?;
        for w in toks.windows(2) {
            if w[0].kind == lexer::Kind::StructKw {
                if let lexer::Kind::Ident(n) = &w[1].kind {
                    if !all_struct_names.contains(n) {
                        all_struct_names.push(n.clone());
                    }
                }
            }
        }
        lexed.push((u.module.clone(), toks));
    }
    let mut merged = parser::Program {
        fns: Vec::new(),
        structs: Vec::new(),
        enums: Vec::new(),
        uses: Vec::new(),
        modules: Vec::new(),
    };
    for (module, toks) in lexed {
        let mut prog =
            parser::parse_with_known_struct_names(toks, &all_struct_names)
                .map_err(|e| tag_module(e, &module))?;
        for f in &mut prog.fns {
            f.module = module.clone();
        }
        for s in &mut prog.structs {
            s.module = module.clone();
        }
        for e in &mut prog.enums {
            e.module = module.clone();
        }
        for u in &mut prog.uses {
            u.module = module.clone();
        }
        merged.modules.push(module.clone());
        merged.fns.append(&mut prog.fns);
        merged.structs.append(&mut prog.structs);
        merged.enums.append(&mut prog.enums);
        merged.uses.append(&mut prog.uses);
    }
    codegen::compile_program(&merged)
}

fn tag_module(e: CompileError, module: &str) -> CompileError {
    if module.is_empty() {
        e
    } else {
        CompileError(format!("{} [module `{module}`]", e.0))
    }
}
