//! Naive code generation to x86-64 machine code (via `crate::asm`),
//! mirroring the Python `src/codegen/compiler.py` general path:
//! expression results in RAX, right operands in RCX (left operand
//! spilled with `push`/`pop`), params/locals in `[rbp - slot]`
//! slots, SysV register calling convention (max 6 args).
//!
//! Runtime representation (narrowed subset, see `README.md`):
//! every value occupies one 8-byte slot. Extended values are
//! pointers (held in an i64 slot) into a bump-arena obtained with
//! `mmap` at process entry (16 MiB virtual reservation,
//! `PROT_READ|PROT_WRITE`, `MAP_PRIVATE|MAP_ANONYMOUS`; BOOTSTRAP
//! SS8 tier syscall 9 — anonymous pages are demand-backed, so the
//! reservation costs address space, not resident memory), or
//! into read-only data for string literals:
//! * `str` — `[+0]=byte_len, [+8..]=bytes, NUL after` (the NUL is
//!   not counted; `len()` returns the header = byte length).
//! * `Array[T]` — `[+0]=elem_count, [+8+8*i]=element slot`.
//! * `struct` — field `i` at `[+8*i]`, no header. Assignment copies
//!   the pointer (aliasing records), not a deep value copy; this is
//!   documented narrowed semantics, not GRAMMAR move/copy rules.
//!
//! The bump cursor lives in RBX and the arena end in R12 for the
//! whole process; R13/R14/R15 are reserved scratch for the file /
//! concat / slice helpers. No other generated code uses RBX or
//! R12-R15, so no callee-save juggling is needed around calls
//! between generated functions. The arena is never freed
//! (`bump_alloc` has no free; exhaustion traps 101).
//!
//! Deliberate divergences from the Python general path, all toward
//! the O0 oracle / BOOTSTRAP semantics:
//! * checked per-width arithmetic (`i8`–`u64`, canonical 8-byte
//!   slots): overflow at the operand width, division/modulo by
//!   zero and `MIN_w / -1` jump to a trap stub exiting with code
//!   101 (never wrap; cf. SPEC-0001 Numerics, BOOTSTRAP BS-O3).
//!   `defer` bodies are inlined LIFO at structured exits only;
//!   a trap exits 101 without running pending defers (narrowed
//!   divergence from SM-U1). `main -> Result<..>` maps `Err` to
//!   exit 1 (Python codegen parity), not the trap stub.
//! * `print` of a `Bool`-typed expression prints `true`/`false`
//!   (oracle Display), not `1`/`0`. `Bool` literals go through the
//!   same runtime branch. `print` of a `str` value writes its bytes
//!   plus `\n` (oracle Display + newline).
//! * assignment to an immutable `let` is a compile error (the
//!   oracle traps it; a real checker rejects it statically).
//! * string indexing yields the byte value (i64 0..=255); string
//!   assignment through an index is rejected (strings immutable).
//!   String `+` concatenates and `==`/`!=` compare contents
//!   (oracle semantics); ordering comparisons on strings are
//!   rejected in this subset.
//!
//! `print` is a statement, not an expression. The other intrinsics
//! (`len`, `bump_alloc`, `read_file`, `write_file`, `argv_len`,
//! `argv_get`) are value expressions and their names are reserved
//! (user `fn`s may not redefine them).
//!
//! Argv storage: at entry the OS `argc`/`argv` pointer pair (stack
//! `[rsp]`/`[rsp+8]`, previously discarded) is saved into the first
//! 16 bytes of the arena (`[base+0]`/`[base+8]`; the bump cursor
//! starts at `base+16`). The base is recoverable as `R12 -
//! ARENA_SIZE` because R12 (arena end) is invariant. `argv_len()`
//! loads `argc`; `argv_get(i)` (BUILTIN-IO SS3.0/BIO-ARGV*) returns
//! `Err(.OutOfBounds(i, argc))` or `Err(.InvalidUtf8(i))` as values
//! — never a trap — and on success a fresh arena `str` copy (the
//! seed's header-prefixed `str` layout cannot view OS bytes in
//! place; arena exhaustion on that copy is the only trap path,
//! like `read_file`).

use crate::asm::*;
use crate::parser::{
    BinOp, Block, CtorArgs, DeferBody, Else, Expr, FnDecl, InterpPart, MatchArm, Pattern,
    PatternCtorArgs, Program, Stmt, Ty, UnaryOp, VariantPayload,
};
use crate::{codegen_error, Result};
use std::collections::{BTreeMap, BTreeSet};

const ENTRY_LABEL: &str = "__s0_entry";
const TRAP_LABEL: &str = "__s0_trap";
const MAIN_ERR_LABEL: &str = "__s0_main_err";
const RESERVED_PREFIX: &str = "__s0_";

/// Bump arena size mapped at entry (bytes): a 16 MiB virtual
/// reservation (`MAP_PRIVATE|MAP_ANONYMOUS`, so pages commit only
/// as touched). The entry stub maps exactly this many bytes, sets
/// the arena end (`R12 = base + ARENA_SIZE`), starts the bump
/// cursor at `base + 16` (past the parked argc/argv pair at
/// `base+0`/`base+8`), and `emit_arena_base` recovers the base as
/// `R12 - ARENA_SIZE` — every use must go through this constant.
const ARENA_SIZE: i64 = 16 * 1024 * 1024;
/// Hard cap on `read_file` content bytes (narrowed subset).
/// Mirrored exactly in src/s1/codegen.nova `cg_readfile_sub`
/// (cmp/mov/add immediates 4194304 / 4194313 / 4194312); the two
/// must change in lockstep or S1-emitted programs diverge from
/// seed-emitted ones at the cap boundary.
const READ_CAP: i64 = 4_194_304;

/// Builtin expression/statement names user fns may not redefine.
const BUILTIN_NAMES: &[&str] = &[
    "print",
    "len",
    "bump_alloc",
    "read_file",
    "write_file",
    "argv_len",
    "argv_get",
    "Ok",
    "Err",
    "Some",
    "None",
    "i8",
    "i16",
    "i32",
    "i64",
    "u8",
    "u16",
    "u32",
    "u64",
];

/// Effects a declaration may list: the closed atom set of
/// GRAMMAR SS3.2 (retained `alloc`/`panic`/`sync`/`log`/`Suspend`
/// plus the 18 granular atoms). Membership is checked for every
/// declared atom, and (when a `!{...}` clause is present at all)
/// inferred effects must be a subset of the declared set; see
/// [`check_effects`].
const ALLOWED_EFFECTS: &[&str] = &[
    "alloc",
    "panic",
    "sync",
    "log",
    "Suspend",
    "ClockRead",
    "EnvRead",
    "EnvWrite",
    "FsCreate",
    "FsDelete",
    "FsMetadata",
    "FsRead",
    "FsWrite",
    "IoRead",
    "IoWrite",
    "NetConnect",
    "NetListen",
    "NetRecv",
    "NetSend",
    "ProcessControl",
    "ProcessSpawn",
    "RandomRead",
    "ThreadSpawn",
];

#[derive(Debug, Clone, PartialEq, Eq)]
enum TyKind {
    I64,
    /// Integer widths other than `i64` (`i8`/`i16`/`i32` signed,
    /// `u8`/`u16`/`u32`/`u64` unsigned). Invariant: such a value in
    /// any 8-byte slot/register/element/field is stored
    /// canonicalised — sign-extended from bit `width-1` (signed) or
    /// zero-extended from bit `width-1` (unsigned) — so the slot
    /// ABI and Array/struct/enum layouts are width-independent.
    Int { signed: bool, width: u8 },
    Bool,
    Unit,
    Str,
    /// `char`: one Unicode scalar stored as its codepoint value in
    /// the 8-byte slot (TX-CHAR). Distinct from `str`/`i64`.
    Char,
    /// `Bytes`: header-prefixed byte buffer, same layout as `Str`
    /// but a distinct type with no Display (TX-OWN/TX-DISP).
    Bytes,
    Array(Box<TyKind>),
    Struct(String),
    Enum(String),
    Option(Box<TyKind>),
    Result(Box<TyKind>, Box<TyKind>),
    /// Builtin `ArgvError` (BUILTIN-IO SS1): `OutOfBounds(i64, i64)`
    /// tag 0, `InvalidUtf8(i64)` tag 1. Only used when the program
    /// does not itself declare `enum ArgvError` with exactly that
    /// shape (then `Enum("ArgvError")` is used instead; see
    /// `resolve_ty`/`argv_error_ty`).
    ArgvError,
}

fn int_parts(ty: &TyKind) -> Option<(bool, u8)> {
    match ty {
        TyKind::I64 => Some((true, 64)),
        TyKind::Int { signed, width } => Some((*signed, *width)),
        _ => None,
    }
}

fn int_bounds(ty: &TyKind) -> Option<(i128, i128)> {
    let (signed, width) = int_parts(ty)?;
    if signed {
        let magnitude = 1i128 << (width - 1);
        Some((-magnitude, magnitude - 1))
    } else if width == 64 {
        Some((0, u64::MAX as i128))
    } else {
        Some((0, (1i128 << width) - 1))
    }
}

/// Mathematical value of an integer literal expression, if it is
/// one (`-lit`/`-(lit)` count, however written; parser folds most
/// `-lit` forms to `Expr::Int` already). `u64` magnitudes up to
/// `u64::MAX` fit `i128` exactly.
fn literal_int_value(expr: &Expr) -> Option<i128> {
    match expr {
        Expr::Int(v) => Some(*v as i128),
        Expr::UInt(v) => Some(*v as i128),
        Expr::Unary {
            op: UnaryOp::Neg,
            expr: inner,
        } => literal_int_value(inner).map(|v| -v),
        _ => None,
    }
}

fn literal_fits_value(value: i128, ty: &TyKind) -> bool {
    match int_bounds(ty) {
        Some((min, max)) => value >= min && value <= max,
        None => false,
    }
}

/// Compile-time value of a constant integer expression built
/// only from literals (`0 - 1`, `200 - 100`, ...). Such
/// expressions adapt like literals in annotated positions and
/// as binary operands. `None` on any non-literal subexpression,
/// division by zero, or `i128` overflow.
fn const_int_value(expr: &Expr) -> Option<i128> {
    if let Some(v) = literal_int_value(expr) {
        return Some(v);
    }
    match expr {
        Expr::Binary { op, left, right } => {
            let a = const_int_value(left)?;
            let b = const_int_value(right)?;
            match op {
                BinOp::Add => a.checked_add(b),
                BinOp::Sub => a.checked_sub(b),
                BinOp::Mul => a.checked_mul(b),
                BinOp::Div => {
                    if b == 0 {
                        None
                    } else {
                        a.checked_div(b)
                    }
                }
                BinOp::Mod => {
                    if b == 0 {
                        None
                    } else {
                        a.checked_rem(b)
                    }
                }
                _ => None,
            }
        }
        _ => None,
    }
}

/// Whether the expression is a `u64`-only magnitude literal (a bare
/// literal in `(i64::MAX, u64::MAX]`, possibly negated). Such
/// literals are valid only in `u64` positions.
fn is_u64_magnitude_literal(expr: &Expr) -> bool {
    match expr {
        Expr::UInt(_) => true,
        Expr::Unary {
            op: UnaryOp::Neg,
            expr: inner,
        } => is_u64_magnitude_literal(inner),
        _ => false,
    }
}

/// Checked integer-conversion target for a width name used as a
/// call (`u8(x)`, `i32(x)`, ...; GRAMMAR SS2.3).
fn conversion_target(name: &str) -> Option<TyKind> {
    Some(match name {
        "i8" => TyKind::Int {
            signed: true,
            width: 8,
        },
        "i16" => TyKind::Int {
            signed: true,
            width: 16,
        },
        "i32" => TyKind::Int {
            signed: true,
            width: 32,
        },
        "i64" => TyKind::I64,
        "u8" => TyKind::Int {
            signed: false,
            width: 8,
        },
        "u16" => TyKind::Int {
            signed: false,
            width: 16,
        },
        "u32" => TyKind::Int {
            signed: false,
            width: 32,
        },
        "u64" => TyKind::Int {
            signed: false,
            width: 64,
        },
        _ => return None,
    })
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum PayloadKind {
    Unit,
    Tuple(Vec<TyKind>),
    Struct(Vec<(String, TyKind)>),
}

#[derive(Debug, Clone)]
struct VariantResolved {
    name: String,
    payload: PayloadKind,
}

type EnumRegistry = Vec<(String, Vec<VariantResolved>)>;

#[derive(Debug, Clone)]
struct VariantInfo {
    name: String,
    tag: i64,
    /// `(field_name, type)`; name is `Some` for struct payloads.
    fields: Vec<(Option<String>, TyKind)>,
    is_struct: bool,
}

#[derive(Debug, Clone)]
struct EnumInfo {
    display: String,
    variants: Vec<VariantInfo>,
}

impl EnumInfo {
    fn max_payload(&self) -> usize {
        self.variants.iter().map(|v| v.fields.len()).max().unwrap_or(0)
    }
    fn variant(&self, name: &str) -> Option<&VariantInfo> {
        self.variants.iter().find(|v| v.name == name)
    }
}

const RESERVED_TYPE_NAMES: &[&str] = &[
    "i8", "i16", "i32", "i64", "u8", "u16", "u32", "u64", "Bool", "bool",
    "Unit", "str", "String", "Str", "char", "Bytes", "Array", "Result", "Option",
];

/// Bare item name of a possibly qualified reference
/// (`a.b::Point` -> `Point`); the merged translation unit has one
/// namespace, so bare names are unambiguous after module checks.
fn bare_item_name(name: &str) -> &str {
    name.rsplit("::").next().unwrap_or(name)
}

fn resolve_ty(
    ty: &Ty,
    struct_names: &[String],
    enum_names: &[String],
    what: &str,
) -> Result<TyKind> {
    match ty {
        Ty::I64 => Ok(TyKind::I64),
        Ty::Int { signed, width } => Ok(TyKind::Int {
            signed: *signed,
            width: *width,
        }),
        Ty::Bool => Ok(TyKind::Bool),
        Ty::Unit => Ok(TyKind::Unit),
        Ty::Str => Ok(TyKind::Str),
        Ty::Char => Ok(TyKind::Char),
        Ty::Bytes => Ok(TyKind::Bytes),
        Ty::Array { elem, .. } => Ok(TyKind::Array(Box::new(resolve_ty(
            elem,
            struct_names,
            enum_names,
            what,
        )?))),
        Ty::Result { ok, err } => Ok(TyKind::Result(
            Box::new(resolve_ty(ok, struct_names, enum_names, what)?),
            Box::new(resolve_ty(err, struct_names, enum_names, what)?),
        )),
        Ty::Option { elem } => Ok(TyKind::Option(Box::new(resolve_ty(
            elem,
            struct_names,
            enum_names,
            what,
        )?))),
        Ty::Other(name) => {
            // Qualified `a.b::Point` types normalise to their bare
            // item name here (visibility was checked earlier).
            let bare = bare_item_name(name);
            if bare == "ArgvError" {
                // Builtin ArgvError (BUILTIN-IO SS1), unless the
                // program declares `enum ArgvError` itself with
                // exactly the spec shape (validated in
                // `build_enum_registry`), in which case that enum
                // is the very same type.
                if enum_names.iter().any(|n| n == bare) {
                    Ok(TyKind::Enum(bare.to_string()))
                } else {
                    Ok(TyKind::ArgvError)
                }
            } else if struct_names.iter().any(|n| n == bare) {
                Ok(TyKind::Struct(bare.to_string()))
            } else if enum_names.iter().any(|n| n == bare) {
                Ok(TyKind::Enum(bare.to_string()))
            } else if name == "Result" || name == "Option" {
                Err(codegen_error(format!(
                    "outside the S0 subset: {what} has bare type `{name}` (use `{}`)",
                    if name == "Result" {
                        "Result<T, E>"
                    } else {
                        "Option<T>"
                    }
                )))
            } else {
                Err(codegen_error(format!(
                    "outside the S0 subset: {what} has type `{name}` (only i8/i16/i32/i64/u8/u16/u32/u64/Bool/()/str/char/Bytes/Array[...]/declared structs/enums/Result<..>/Option<..> supported)"
                )))
            }
        }
    }
}

fn build_enum_registry(
    prog: &Program,
    struct_names: &[String],
    enum_names: &[String],
) -> Result<EnumRegistry> {
    let mut out: EnumRegistry = Vec::new();
    for e in &prog.enums {
        if out.iter().any(|(n, _)| n == &e.name) {
            let first = prog
                .enums
                .iter()
                .find(|x| x.name == e.name && !std::ptr::eq(x, &e))
                .map(|x| module_display(&x.module));
            return Err(codegen_error(format!(
                "duplicate enum `{}` declaration in modules `{}` and `{}`",
                e.name,
                first.as_deref().unwrap_or("<unknown>"),
                module_display(&e.module)
            )));
        }
        if struct_names.iter().any(|n| n == &e.name) {
            return Err(codegen_error(format!(
                "enum `{}` collides with struct `{}` (one name, one namespace in the S0 subset)",
                e.name, e.name
            )));
        }
        if BUILTIN_NAMES.contains(&e.name.as_str())
            || RESERVED_TYPE_NAMES.contains(&e.name.as_str())
        {
            return Err(codegen_error(format!(
                "enum name `{}` is reserved in the S0 subset",
                e.name
            )));
        }
        let mut variants: Vec<VariantResolved> = Vec::new();
        for v in &e.variants {
            if variants.iter().any(|x: &VariantResolved| x.name == v.name) {
                return Err(codegen_error(format!(
                    "duplicate variant `{}` in enum `{}`",
                    v.name, e.name
                )));
            }
            if matches!(v.name.as_str(), "Ok" | "Err" | "Some" | "None") {
                return Err(codegen_error(format!(
                    "enum variant `{}` in enum `{}` is reserved for the builtin Result/Option constructors in the S0 subset",
                    v.name, e.name
                )));
            }
            if v.name.starts_with(RESERVED_PREFIX) {
                return Err(codegen_error(format!(
                    "enum variant name `{}` is reserved (prefix `{RESERVED_PREFIX}`)",
                    v.name
                )));
            }
            let payload = match &v.payload {
                VariantPayload::Unit => PayloadKind::Unit,
                VariantPayload::Tuple(tys) => {
                    let mut out_tys = Vec::new();
                    for t in tys {
                        out_tys.push(resolve_ty(
                            t,
                            struct_names,
                            enum_names,
                            &format!("payload of variant `.{}` of enum `{}`", v.name, e.name),
                        )?);
                    }
                    PayloadKind::Tuple(out_tys)
                }
                VariantPayload::Struct(fields) => {
                    let mut out_fields: Vec<(String, TyKind)> = Vec::new();
                    for (fname, fty) in fields {
                        if out_fields.iter().any(|(n, _)| n == fname) {
                            return Err(codegen_error(format!(
                                "duplicate field `{fname}` in struct variant `.{}` of enum `{}`",
                                v.name, e.name
                            )));
                        }
                        out_fields.push((
                            fname.clone(),
                            resolve_ty(
                                fty,
                                struct_names,
                                enum_names,
                                &format!(
                                    "field `{fname}` of struct variant `.{}` of enum `{}`",
                                    v.name, e.name
                                ),
                            )?,
                        ));
                    }
                    PayloadKind::Struct(out_fields)
                }
            };
            variants.push(VariantResolved {
                name: v.name.clone(),
                payload,
            });
        }
        if e.name == "ArgvError" {
            // A user declaration of the builtin error enum is only
            // accepted at exactly the BUILTIN-IO SS1 shape: the
            // `argv_get` runtime constructs tags in this order, so
            // any other shape would silently miscompile matches.
            let spec_shape = variants.len() == 2
                && variants[0].name == "OutOfBounds"
                && variants[0].payload == PayloadKind::Tuple(vec![TyKind::I64, TyKind::I64])
                && variants[1].name == "InvalidUtf8"
                && variants[1].payload == PayloadKind::Tuple(vec![TyKind::I64]);
            if !spec_shape {
                return Err(codegen_error(
                    "enum `ArgvError` must be declared exactly as in BUILTIN-IO SS1 (`pub enum ArgvError { .OutOfBounds(i64, i64), .InvalidUtf8(i64) }`) when declared in the S0 subset (the builtin `argv_get` constructs these variants/tags)",
                ));
            }
        }
        out.push((e.name.clone(), variants));
    }
    Ok(out)
}

type StructRegistry = Vec<(String, Vec<(String, TyKind)>)>;

fn build_registry(prog: &Program, enum_names: &[String]) -> Result<StructRegistry> {
    let names: Vec<String> = prog.structs.iter().map(|s| s.name.clone()).collect();
    let mut out: StructRegistry = Vec::new();
    for s in &prog.structs {
        if out.iter().any(|(n, _)| n == &s.name) {
            let first = prog
                .structs
                .iter()
                .find(|x| x.name == s.name && !std::ptr::eq(x, &s))
                .map(|x| module_display(&x.module));
            return Err(codegen_error(format!(
                "duplicate struct `{}` declaration in modules `{}` and `{}`",
                s.name,
                first.as_deref().unwrap_or("<unknown>"),
                module_display(&s.module)
            )));
        }
        if enum_names.iter().any(|n| n == &s.name) {
            return Err(codegen_error(format!(
                "struct `{}` collides with enum `{}` (one name, one namespace in the S0 subset)",
                s.name, s.name
            )));
        }
        if BUILTIN_NAMES.contains(&s.name.as_str())
            || RESERVED_TYPE_NAMES.contains(&s.name.as_str())
        {
            return Err(codegen_error(format!(
                "struct name `{}` is reserved in the S0 subset",
                s.name
            )));
        }
        if s.name == "ArgvError" {
            return Err(codegen_error(
                "struct name `ArgvError` is reserved in the S0 subset (builtin error enum of BUILTIN-IO SS1; declare it as `enum ArgvError { .OutOfBounds(i64, i64), .InvalidUtf8(i64) }` or use the builtin)",
            ));
        }
        let mut fields: Vec<(String, TyKind)> = Vec::new();
        for (fname, fty) in &s.fields {
            if fields.iter().any(|(n, _)| n == fname) {
                return Err(codegen_error(format!(
                    "duplicate field `{fname}` in struct `{}`",
                    s.name
                )));
            }
            let kind = resolve_ty(
                fty,
                &names,
                enum_names,
                &format!("field `{fname}` of struct `{}`", s.name),
            )?;
            fields.push((fname.clone(), kind));
        }
        out.push((s.name.clone(), fields));
    }
    Ok(out)
}

fn ret_ty_kind(
    ret: &Option<Ty>,
    fn_name: &str,
    struct_names: &[String],
    enum_names: &[String],
) -> Result<TyKind> {
    match ret {
        None => Ok(TyKind::Unit),
        Some(t) => resolve_ty(
            t,
            struct_names,
            enum_names,
            &format!("return type of fn `{fn_name}`()"),
        ),
    }
}

/// A pattern-test value source: a local slot, or a payload/field
/// slot of a record value loaded from another source. Pure loads
/// (no side effects), so re-evaluating a source is safe.
#[derive(Debug, Clone)]
enum PatSrc {
    Slot(i32),
    Field(Box<PatSrc>, i32),
}

#[derive(Debug, Clone)]
struct VarInfo {
    slot: i32,
    ty: TyKind,
    mutable: bool,
}

/// A registered `defer`: body plus the name->place snapshot taken
/// at registration (captures are slot identities, so later
/// mutations through the same slot are observed — SM-R4).
/// `slot_base` is the `next_slot` cursor reserved for the body's
/// own lets at registration; every emission of the body restarts
/// allocation there (emissions are on mutually exclusive paths).
#[derive(Debug, Clone)]
struct DeferEntry {
    body: DeferBody,
    vars: Vec<(String, VarInfo)>,
    slot_base: i32,
}

#[derive(Debug, Clone)]
struct LoopInfo {
    break_label: String,
    continue_label: String,
    /// `defer_frames.len()` before the loop body block pushed its
    /// frame: break/continue unwind frames at indices `>=` this.
    defer_base: usize,
}

struct FnCtx {
    name: String,
    vars: Vec<(String, VarInfo)>,
    next_slot: i32,
    scratch_end: i32,
    ret_label: String,
    ret_ty: TyKind,
    /// Hidden slot sealing a fn-boundary exit value (`return` /
    /// `fail` / `?`-Err) across defer execution at that exit.
    ret_slot: i32,
    loops: Vec<LoopInfo>,
    /// Per-block-frame defer stacks, innermost last (SM-R4).
    defer_frames: Vec<Vec<DeferEntry>>,
}

fn lookup<'a>(ctx: &'a FnCtx, name: &str) -> Result<&'a VarInfo> {
    ctx.vars
        .iter()
        .rev()
        .find(|(n, _)| n == name)
        .map(|(_, v)| v)
        .ok_or_else(|| {
            codegen_error(format!(
                "undeclared variable `{name}` in fn `{}`() (S0 subset: parameters and lets only)",
                ctx.name
            ))
        })
}

/// Name of the root variable of a place expression, if any.
fn place_root(place: &Expr) -> Option<String> {
    match place {
        Expr::Var(n) => Some(n.clone()),
        Expr::Field { base, .. } => place_root(base),
        Expr::Index { base, .. } => place_root(base),
        Expr::Slice { base, .. } => place_root(base),
        _ => None,
    }
}

/// A `defer` body must not exit the enclosing activation
/// (SC-P5): no `return` anywhere inside it, no
/// `break`/`continue` targeting a loop outside the body, and no
/// `fail`/`?` escaping it. Loops wholly inside the body are fine.
fn validate_defer_body(body: &DeferBody) -> Result<()> {
    match body {
        DeferBody::Expr(e) => validate_defer_expr(e, 0),
        DeferBody::Block(b) => validate_defer_block(b, 0),
    }
}

fn validate_defer_block(block: &Block, loop_depth: usize) -> Result<()> {
    for stmt in &block.stmts {
        validate_defer_stmt(stmt, loop_depth)?;
    }
    if let Some(tail) = &block.tail {
        validate_defer_expr(tail, loop_depth)?;
    }
    Ok(())
}

fn validate_defer_stmt(stmt: &Stmt, loop_depth: usize) -> Result<()> {
    match stmt {
        Stmt::Let { value, .. } => validate_defer_expr(value, loop_depth),
        Stmt::Assign { place, value, .. } => {
            validate_defer_expr(place, loop_depth)?;
            validate_defer_expr(value, loop_depth)
        }
        Stmt::Return(_) => Err(codegen_error(
            "`return` inside a `defer` body is not supported in the S0 subset (a defer body cannot exit the enclosing fn)",
        )),
        Stmt::While { cond, body } => {
            validate_defer_expr(cond, loop_depth)?;
            validate_defer_block(body, loop_depth + 1)
        }
        Stmt::For { iterable, body, .. } => {
            validate_defer_expr(iterable, loop_depth)?;
            validate_defer_block(body, loop_depth + 1)
        }
        Stmt::Defer(inner) => validate_defer_body(inner),
        Stmt::Break | Stmt::Continue => {
            if loop_depth == 0 {
                Err(codegen_error(
                    "`break`/`continue` inside a `defer` body targeting a loop outside the body is not supported in the S0 subset",
                ))
            } else {
                Ok(())
            }
        }
        Stmt::ExprStmt(e) => validate_defer_expr(e, loop_depth),
    }
}

fn validate_defer_expr(expr: &Expr, loop_depth: usize) -> Result<()> {
    match expr {
        Expr::Fail(_) => Err(codegen_error(
            "`fail` inside a `defer` body is not supported in the S0 subset (a defer body cannot exit the enclosing fn)",
        )),
        Expr::Try(_) => Err(codegen_error(
            "`?` inside a `defer` body is not supported in the S0 subset (a defer body cannot propagate out of the enclosing fn)",
        )),
        Expr::Block(b) => validate_defer_block(b, loop_depth),
        Expr::If { cond, then, els } => {
            validate_defer_expr(cond, loop_depth)?;
            validate_defer_block(then, loop_depth)?;
            match els {
                Some(Else::Block(b)) => validate_defer_block(b, loop_depth),
                Some(Else::If(e)) => validate_defer_expr(e, loop_depth),
                None => Ok(()),
            }
        }
        Expr::Binary { left, right, .. } => {
            validate_defer_expr(left, loop_depth)?;
            validate_defer_expr(right, loop_depth)
        }
        Expr::Unary { expr, .. } => validate_defer_expr(expr, loop_depth),
        Expr::Call { args, .. } => {
            for a in args {
                validate_defer_expr(a, loop_depth)?;
            }
            Ok(())
        }
        Expr::Field { base, .. } => validate_defer_expr(base, loop_depth),
        Expr::Index { base, index } => {
            validate_defer_expr(base, loop_depth)?;
            validate_defer_expr(index, loop_depth)
        }
        Expr::Slice { base, lo, hi } => {
            validate_defer_expr(base, loop_depth)?;
            if let Some(e) = lo {
                validate_defer_expr(e, loop_depth)?;
            }
            if let Some(e) = hi {
                validate_defer_expr(e, loop_depth)?;
            }
            Ok(())
        }
        Expr::ArrayLit(elems) => {
            for e in elems {
                validate_defer_expr(e, loop_depth)?;
            }
            Ok(())
        }
        Expr::StructLit { fields, .. } => {
            for (_, e) in fields {
                validate_defer_expr(e, loop_depth)?;
            }
            Ok(())
        }
        Expr::Ctor { args, .. } => {
            match args {
                CtorArgs::Unit => Ok(()),
                CtorArgs::Tuple(a) => {
                    for e in a {
                        validate_defer_expr(e, loop_depth)?;
                    }
                    Ok(())
                }
                CtorArgs::Struct(fields) => {
                    for (_, e) in fields {
                        validate_defer_expr(e, loop_depth)?;
                    }
                    Ok(())
                }
            }
        }
        Expr::Match { scrutinee, arms } => {
            validate_defer_expr(scrutinee, loop_depth)?;
            for arm in arms {
                if let Some(g) = &arm.guard {
                    validate_defer_expr(g, loop_depth)?;
                }
                validate_defer_expr(&arm.result, loop_depth)?;
            }
            Ok(())
        }
        Expr::Range { lo, hi, .. } => {
            validate_defer_expr(lo, loop_depth)?;
            validate_defer_expr(hi, loop_depth)
        }
        Expr::Interp(parts) => {
            for part in parts {
                if let InterpPart::Hole(e) = part {
                    validate_defer_expr(e, loop_depth)?;
                }
            }
            Ok(())
        }
        _ => Ok(()),
    }
}

fn count_lets_block(block: &Block) -> usize {
    // +1: upper bound for this block's `defer` tail-seal slot
    // (`gen_block` allocates it only when the block registered
    // defers and its tail value must survive them).
    let mut n: usize = block.stmts.iter().map(count_lets_stmt).sum::<usize>() + 1;
    if let Some(tail) = &block.tail {
        n += count_lets_expr(tail);
    }
    n
}

fn count_lets_stmt(stmt: &Stmt) -> usize {
    match stmt {
        Stmt::Let { value, .. } => 1 + count_lets_expr(value),
        Stmt::Assign { place, value, .. } => {
            count_lets_expr(place) + count_lets_expr(value)
        }
        Stmt::Return(Some(e)) => count_lets_expr(e),
        Stmt::Return(None) => 0,
        Stmt::While { cond, body } => count_lets_expr(cond) + count_lets_block(body),
        // Upper bound for hidden iterable/length/index/end slots plus
        // the per-iteration binding (range form needs fewer).
        Stmt::For {
            iterable, body, ..
        } => 4 + count_lets_expr(iterable) + count_lets_block(body),
        Stmt::Defer(DeferBody::Expr(e)) => count_lets_expr(e),
        Stmt::Defer(DeferBody::Block(b)) => count_lets_block(b),
        Stmt::Break | Stmt::Continue => 0,
        Stmt::ExprStmt(e) => count_lets_expr(e),
    }
}

fn count_lets_expr(expr: &Expr) -> usize {
    match expr {
        Expr::Block(b) => count_lets_block(b),
        Expr::If { cond, then, els } => {
            let mut n = count_lets_expr(cond) + count_lets_block(then);
            if let Some(els) = els {
                n += match els {
                    Else::Block(b) => count_lets_block(b),
                    Else::If(e) => count_lets_expr(e),
                };
            }
            n
        }
        Expr::Binary { left, right, .. } => count_lets_expr(left) + count_lets_expr(right),
        Expr::Unary { expr, .. } => count_lets_expr(expr),
        Expr::Call { args, .. } => args.iter().map(count_lets_expr).sum(),
        Expr::Field { base, .. } => count_lets_expr(base),
        Expr::Index { base, index } => count_lets_expr(base) + count_lets_expr(index),
        Expr::Slice { base, lo, hi } => {
            count_lets_expr(base)
                + lo.as_ref().map(|e| count_lets_expr(e)).unwrap_or(0)
                + hi.as_ref().map(|e| count_lets_expr(e)).unwrap_or(0)
        }
        Expr::ArrayLit(elems) => elems.iter().map(count_lets_expr).sum(),
        Expr::StructLit { fields, .. } => {
            fields.iter().map(|(_, e)| count_lets_expr(e)).sum()
        }
        Expr::Unit => 0,
        Expr::Interp(parts) => parts
            .iter()
            .map(|p| match p {
                InterpPart::Lit(_) => 0,
                InterpPart::Hole(e) => count_lets_expr(e),
            })
            .sum(),
        Expr::Range { lo, hi, .. } => count_lets_expr(lo) + count_lets_expr(hi),
        Expr::Fail(e) | Expr::Try(e) => count_lets_expr(e),
        Expr::Ctor { args, .. } => match args {
            CtorArgs::Unit => 0,
            CtorArgs::Tuple(args) => args.iter().map(count_lets_expr).sum(),
            CtorArgs::Struct(fields) => fields.iter().map(|(_, e)| count_lets_expr(e)).sum(),
        },
        Expr::Match { scrutinee, arms } => {
            // 1 scrutinee temp slot + over-counted binding slots per
            // alternative (frame sizing only needs an upper bound).
            let mut n = 1 + count_lets_expr(scrutinee);
            for arm in arms {
                for alt in &arm.alternatives {
                    n += count_pattern_binds(alt);
                }
                if let Some(g) = &arm.guard {
                    n += count_lets_expr(g);
                }
                n += count_lets_expr(&arm.result);
            }
            n
        }
        _ => 0,
    }
}

fn count_pattern_binds(pat: &Pattern) -> usize {
    match pat {
        Pattern::Wildcard | Pattern::Int(_) | Pattern::Bool(_) | Pattern::Str(_)
        | Pattern::Char(_) | Pattern::Unit => 0,
        Pattern::Bind(_) => 1,
        Pattern::At { sub, .. } => 1 + count_pattern_binds(sub),
        Pattern::Ctor { args, .. } => match args {
            PatternCtorArgs::Unit => 0,
            PatternCtorArgs::Tuple(subs) => subs.iter().map(count_pattern_binds).sum(),
            PatternCtorArgs::Struct { fields, .. } => {
                fields.iter().map(|(_, p)| count_pattern_binds(p)).sum()
            }
        },
        Pattern::Struct { fields, .. } => fields.iter().map(|(_, p)| count_pattern_binds(p)).sum(),
        Pattern::Or(alts) => alts.iter().map(count_pattern_binds).sum(),
    }
}

fn ctor_form_fits(v: &VariantInfo, form: &CtorArgs) -> bool {
    match form {
        CtorArgs::Unit => v.fields.is_empty(),
        CtorArgs::Tuple(args) => {
            !v.is_struct && args.len() == v.fields.len()
        }
        CtorArgs::Struct(fields) => {
            if !v.is_struct || fields.len() != v.fields.len() {
                return false;
            }
            let mut names: Vec<&str> = fields.iter().map(|(n, _)| n.as_str()).collect();
            names.sort();
            let mut declared: Vec<&str> = v
                .fields
                .iter()
                .filter_map(|(n, _)| n.as_deref())
                .collect();
            declared.sort();
            names == declared && names.iter().enumerate().all(|(i, n)| *n == declared[i])
        }
    }
}

// ---------------------------------------------------------------------
// Multi-file module resolution + basic `pub` visibility (narrowed).
//
// One translation unit, one bare namespace: every file's items are
// merged, so a bare name resolves to the single declaration of that
// name. Modules only gate *reach*: an item declared without `pub`
// in another module may not be referenced (bare, qualified, in a
// type, or via `use`) — violations are SV205-style codegen errors
// naming the item. `pub` items are reachable cross-module bare or
// qualified (`helper::x`, `a.b::x`, dotted source spellings are
// canonicalised to `::` by the parser). `use a.b;` must resolve to
// a module (or module+item) in the unit and imports that module's
// `pub` items bare into the importing file; `use a.b as x;` binds
// `x` as a module alias for qualified paths; `use a.b::item as y;`
// binds the (pub, cross-module) item as `y`. Normalisation rewrites
// qualified/aliased references to bare item names in a cloned
// program before the ordinary validation/codegen path.

fn module_display(module: &str) -> String {
    if module.is_empty() {
        "<root>".to_string()
    } else {
        module.to_string()
    }
}

fn sv205_error(msg: String) -> crate::CompileError {
    codegen_error(format!("SV205: {msg}"))
}

#[derive(Debug, Clone)]
struct ItemInfo {
    kind: &'static str,
    module: String,
    is_pub: bool,
}

struct ModuleIndex {
    modules: BTreeSet<String>,
    fns: Vec<(String, ItemInfo)>,
    structs: Vec<(String, ItemInfo)>,
    enums: Vec<(String, ItemInfo)>,
    /// (variant, enum name, enum module, enum is_pub)
    enum_variants: Vec<(String, String, String, bool)>,
}

impl ModuleIndex {
    fn find(&self, kind: &str, bare: &str) -> Option<ItemInfo> {
        let found = match kind {
            "fn" => self.fns.iter().find(|(n, _)| n == bare),
            "struct" => self.structs.iter().find(|(n, _)| n == bare),
            "enum" => self.enums.iter().find(|(n, _)| n == bare),
            // "type": struct or enum (one namespace, but be permissive here;
            // later validation reports the real collision).
            _ => self
                .structs
                .iter()
                .find(|(n, _)| n == bare)
                .or_else(|| self.enums.iter().find(|(n, _)| n == bare)),
        };
        found.map(|(_, info)| info.clone())
    }

    fn find_in_module(&self, module: &str, bare: &str) -> Option<ItemInfo> {
        self.fns
            .iter()
            .chain(self.structs.iter())
            .chain(self.enums.iter())
            .find(|(n, info)| n == bare && info.module == module)
            .map(|(_, info)| info.clone())
    }

    fn items_in_module(&self, module: &str) -> Vec<(String, ItemInfo)> {
        self.fns
            .iter()
            .chain(self.structs.iter())
            .chain(self.enums.iter())
            .filter(|(_, info)| info.module == module)
            .cloned()
            .collect()
    }
}

fn build_module_index(prog: &Program) -> ModuleIndex {
    let mut modules = BTreeSet::new();
    let mut fns = Vec::new();
    let mut structs = Vec::new();
    let mut enums = Vec::new();
    let mut enum_variants = Vec::new();
    for f in &prog.fns {
        modules.insert(f.module.clone());
        fns.push((
            f.name.clone(),
            ItemInfo {
                kind: "fn",
                module: f.module.clone(),
                is_pub: f.is_pub,
            },
        ));
    }
    for s in &prog.structs {
        modules.insert(s.module.clone());
        structs.push((
            s.name.clone(),
            ItemInfo {
                kind: "struct",
                module: s.module.clone(),
                is_pub: s.is_pub,
            },
        ));
    }
    for e in &prog.enums {
        modules.insert(e.module.clone());
        enums.push((
            e.name.clone(),
            ItemInfo {
                kind: "enum",
                module: e.module.clone(),
                is_pub: e.is_pub,
            },
        ));
        for v in &e.variants {
            enum_variants.push((v.name.clone(), e.name.clone(), e.module.clone(), e.is_pub));
        }
    }
    for u in &prog.uses {
        modules.insert(u.module.clone());
    }
    for m in &prog.modules {
        modules.insert(m.clone());
    }
    ModuleIndex {
        modules,
        fns,
        structs,
        enums,
        enum_variants,
    }
}

type ModuleAliases = BTreeMap<String, BTreeMap<String, String>>;
type ItemAliases = BTreeMap<String, BTreeMap<String, (String, String)>>;

enum UseTarget {
    Module(String),
    Item(String, String),
}

fn classify_use_path(
    segs: &[String],
    index: &ModuleIndex,
    importer: &str,
    original: &str,
) -> Result<UseTarget> {
    let dotted = segs.join(".");
    for k in (1..=segs.len()).rev() {
        let cand = segs[..k].join(".");
        if !index.modules.contains(&cand) {
            continue;
        }
        if k == segs.len() {
            return Ok(UseTarget::Module(cand));
        }
        if k + 1 == segs.len() {
            let item = &segs[k];
            if index.find_in_module(&cand, item).is_some() {
                return Ok(UseTarget::Item(cand, item.clone()));
            }
            return Err(sv205_error(format!(
                "`use {original}` in module `{}` names unknown item `{item}` in module `{cand}`",
                module_display(importer)
            )));
        }
        return Err(sv205_error(format!(
            "`use {original}` in module `{}` names unknown item `{}` in module `{cand}`",
            module_display(importer),
            segs[k..].join(".")
        )));
    }
    let known: Vec<&str> = index.modules.iter().map(|m| m.as_str()).collect();
    Err(sv205_error(format!(
        "`use {dotted}` in module `{}` does not match any module in this compilation unit (known modules: {})",
        module_display(importer),
        if known.is_empty() {
            "<none>".to_string()
        } else {
            known.join(", ")
        }
    )))
}

fn resolve_uses(
    prog: &Program,
    index: &ModuleIndex,
) -> Result<(ModuleAliases, ItemAliases)> {
    let mut module_aliases: ModuleAliases = BTreeMap::new();
    let mut item_aliases: ItemAliases = BTreeMap::new();

    fn record_item_alias(
        item_aliases: &mut ItemAliases,
        importer: &str,
        local: &str,
        target: (String, String),
    ) -> Result<()> {
        let map = item_aliases.entry(importer.to_string()).or_default();
        if let Some(existing) = map.get(local) {
            if *existing != target {
                return Err(codegen_error(format!(
                    "duplicate import `{local}` in module `{}` (from modules `{}` and `{}`)",
                    module_display(importer),
                    module_display(&existing.0),
                    module_display(&target.0)
                )));
            }
            return Ok(());
        }
        map.insert(local.to_string(), target);
        Ok(())
    }

    let record_module = |u: &crate::parser::UseDecl,
                             target: &str,
                             module_aliases: &mut ModuleAliases,
                             item_aliases: &mut ItemAliases|
     -> Result<()> {
        let importer = u.module.clone();
        let local = u.alias.clone().unwrap_or_else(|| {
            if target.is_empty() {
                String::new()
            } else {
                target.rsplit('.').next().unwrap_or(target).to_string()
            }
        });
        {
            let map = module_aliases.entry(importer.clone()).or_default();
            if let Some(existing) = map.get(&local) {
                if existing != target {
                    return Err(codegen_error(format!(
                        "duplicate import `{local}` in module `{}` (modules `{}` and `{}`)",
                        module_display(&importer),
                        module_display(existing),
                        module_display(target)
                    )));
                }
            } else {
                map.insert(local, target.to_string());
            }
        }
        // `use a.b;` (no alias) also imports the module's pub items
        // bare into the importing file.
        if u.alias.is_none() {
            for (bare, info) in index.items_in_module(target) {
                if info.module != importer && !info.is_pub {
                    continue;
                }
                record_item_alias(
                    item_aliases,
                    &importer,
                    &bare.clone(),
                    (target.to_string(), bare),
                )?;
            }
        }
        Ok(())
    };

    let record_item = |u: &crate::parser::UseDecl,
                           target_module: &str,
                           item: &str,
                           index: &ModuleIndex,
                           item_aliases: &mut ItemAliases|
     -> Result<()> {
        let importer = &u.module;
        let info = index
            .find_in_module(target_module, item)
            .expect("classified item exists");
        if info.module != *importer && !info.is_pub {
            return Err(sv205_error(format!(
                "{} `{item}` is private to module `{}` (declare it `pub {} {item}`) but is imported by module `{}` (`use {}`)",
                info.kind,
                module_display(&info.module),
                info.kind,
                module_display(importer),
                u.path.join(".")
            )));
        }
        let local = u.alias.clone().unwrap_or_else(|| item.to_string());
        record_item_alias(
            item_aliases,
            importer,
            &local,
            (target_module.to_string(), item.to_string()),
        )
    };

    let mut deferred: Vec<(&crate::parser::UseDecl, Option<crate::CompileError>)> = Vec::new();
    for u in &prog.uses {
        let original = u.path.join(".");
        match classify_use_path(&u.path, index, &u.module, &original) {
            Ok(UseTarget::Module(target)) => {
                record_module(u, &target, &mut module_aliases, &mut item_aliases)?;
            }
            Ok(UseTarget::Item(_, _)) => deferred.push((u, None)),
            Err(e) => deferred.push((u, Some(e))),
        }
    }
    for (u, first_err) in deferred {
        // Expand a leading module-alias segment, if any.
        let expanded: Vec<String> =
            match module_aliases.get(&u.module).and_then(|m| m.get(&u.path[0])) {
                Some(target) if !target.is_empty() => {
                    let mut v: Vec<String> = target.split('.').map(|s| s.to_string()).collect();
                    v.extend(u.path[1..].iter().cloned());
                    v
                }
                _ => u.path.clone(),
            };
        let original = u.path.join(".");
        match classify_use_path(&expanded, index, &u.module, &original) {
            Ok(UseTarget::Module(target)) => {
                record_module(u, &target, &mut module_aliases, &mut item_aliases)?;
            }
            Ok(UseTarget::Item(target_module, item)) => {
                record_item(u, &target_module, &item, index, &mut item_aliases)?;
            }
            Err(e) => return Err(first_err.unwrap_or(e)),
        }
    }
    // An imported local name must not collide with a declaration in
    // the importing module.
    for (importer, locals) in &item_aliases {
        for (local, (target_module, _)) in locals {
            if target_module == importer {
                continue;
            }
            let collides = index
                .items_in_module(importer)
                .iter()
                .any(|(n, _)| n == local);
            if collides {
                return Err(codegen_error(format!(
                    "duplicate import `{local}` in module `{}` collides with a local declaration of `{local}`",
                    module_display(importer)
                )));
            }
        }
    }
    Ok((module_aliases, item_aliases))
}

struct NormCtx<'a> {
    index: &'a ModuleIndex,
    module_aliases: &'a ModuleAliases,
    item_aliases: &'a ItemAliases,
}

impl<'a> NormCtx<'a> {
    fn expand_prefix(&self, segs: &[&str], importer: &str) -> String {
        if segs.is_empty() {
            return String::new();
        }
        if let Some(map) = self.module_aliases.get(importer) {
            if let Some(target) = map.get(segs[0]) {
                let mut parts: Vec<String> = Vec::new();
                if !target.is_empty() {
                    parts.extend(target.split('.').map(|s| s.to_string()));
                }
                parts.extend(segs[1..].iter().map(|s| s.to_string()));
                return parts.join(".");
            }
        }
        segs.iter().map(|s| s.to_string()).collect::<Vec<_>>().join(".")
    }

    fn check_pub(&self, importer: &str, info: &ItemInfo, item: &str, raw: &str) -> Result<()> {
        if info.module != importer && !info.is_pub {
            return Err(sv205_error(format!(
                "{} `{item}` is private to module `{}` (declare it `pub {} {item} ...`) but is referenced from module `{}` as `{raw}`",
                info.kind,
                module_display(&info.module),
                info.kind,
                module_display(importer)
            )));
        }
        Ok(())
    }

    /// Validate a reference and return its bare item name.
    fn check_ref(&self, importer: &str, raw: &str, kind: &str) -> Result<String> {
        if raw.contains("::") {
            let segs: Vec<&str> = raw.split("::").collect();
            let item = *segs.last().unwrap();
            let claimed = self.expand_prefix(&segs[..segs.len() - 1], importer);
            if let Some(info) = self.index.find(kind, item) {
                if info.module != claimed {
                    return Err(sv205_error(format!(
                        "{} `{item}` is declared in module `{}` , not `{claimed}`, but is referenced from module `{}` as `{raw}`",
                        info.kind,
                        module_display(&info.module),
                        module_display(importer)
                    )));
                }
                self.check_pub(importer, &info, item, raw)?;
            }
            return Ok(item.to_string());
        }
        if let Some((_, bare)) = self
            .item_aliases
            .get(importer)
            .and_then(|m| m.get(raw))
        {
            return Ok(bare.clone());
        }
        if let Some(info) = self.index.find(kind, raw) {
            self.check_pub(importer, &info, raw, raw)?;
        }
        Ok(raw.to_string())
    }

    fn check_ctor(&self, importer: &str, variant: &str) -> Result<()> {
        let mut first_private: Option<&(String, String, String, bool)> = None;
        for cand in self.index.enum_variants.iter().filter(|v| v.0 == variant) {
            if cand.2 == importer || cand.3 {
                return Ok(());
            }
            if first_private.is_none() {
                first_private = Some(cand);
            }
        }
        if let Some((_, ename, emodule, _)) = first_private {
            return Err(sv205_error(format!(
                "enum `{ename}` variant `.{variant}` is private to module `{}` (declare it `pub enum {ename} ...`) but is referenced from module `{}`",
                module_display(emodule),
                module_display(importer)
            )));
        }
        Ok(())
    }

    fn norm_ty(&self, ty: &mut Ty, importer: &str) -> Result<()> {
        match ty {
            Ty::Array { elem, .. } => self.norm_ty(elem, importer),
            Ty::Result { ok, err } => {
                self.norm_ty(ok, importer)?;
                self.norm_ty(err, importer)
            }
            Ty::Option { elem } => self.norm_ty(elem, importer),
            Ty::Other(name) => {
                let checked = self.check_ref(importer, name, "type")?;
                *name = checked;
                Ok(())
            }
            _ => Ok(()),
        }
    }

    fn norm_block(&self, block: &mut Block, importer: &str) -> Result<()> {
        for stmt in &mut block.stmts {
            self.norm_stmt(stmt, importer)?;
        }
        if let Some(tail) = &mut block.tail {
            self.norm_expr(tail, importer)?;
        }
        Ok(())
    }

    fn norm_stmt(&self, stmt: &mut Stmt, importer: &str) -> Result<()> {
        match stmt {
            Stmt::Let { ty, value, .. } => {
                if let Some(t) = ty {
                    self.norm_ty(t, importer)?;
                }
                self.norm_expr(value, importer)
            }
            Stmt::Assign { place, value, .. } => {
                self.norm_expr(place, importer)?;
                self.norm_expr(value, importer)
            }
            Stmt::Return(Some(e)) => self.norm_expr(e, importer),
            Stmt::Return(None) | Stmt::Break | Stmt::Continue => Ok(()),
            Stmt::While { cond, body } => {
                self.norm_expr(cond, importer)?;
                self.norm_block(body, importer)
            }
            Stmt::For { iterable, body, .. } => {
                self.norm_expr(iterable, importer)?;
                self.norm_block(body, importer)
            }
            Stmt::Defer(DeferBody::Expr(e)) => self.norm_expr(e, importer),
            Stmt::Defer(DeferBody::Block(b)) => self.norm_block(b, importer),
            Stmt::ExprStmt(e) => self.norm_expr(e, importer),
        }
    }

    fn norm_pattern(&self, pat: &mut Pattern, importer: &str) -> Result<()> {
        match pat {
            Pattern::Ctor { name, args } => {
                self.check_ctor(importer, name)?;
                match args {
                    PatternCtorArgs::Unit => Ok(()),
                    PatternCtorArgs::Tuple(subs) => {
                        for s in subs.iter_mut() {
                            self.norm_pattern(s, importer)?;
                        }
                        Ok(())
                    }
                    PatternCtorArgs::Struct { fields, .. } => {
                        for (_, s) in fields.iter_mut() {
                            self.norm_pattern(s, importer)?;
                        }
                        Ok(())
                    }
                }
            }
            Pattern::Struct { name, fields, .. } => {
                let checked = self.check_ref(importer, name, "struct")?;
                *name = checked;
                for (_, s) in fields.iter_mut() {
                    self.norm_pattern(s, importer)?;
                }
                Ok(())
            }
            Pattern::At { sub, .. } => self.norm_pattern(sub, importer),
            Pattern::Or(alts) => {
                for a in alts.iter_mut() {
                    self.norm_pattern(a, importer)?;
                }
                Ok(())
            }
            _ => Ok(()),
        }
    }

    fn norm_expr(&self, expr: &mut Expr, importer: &str) -> Result<()> {
        match expr {
            Expr::Call { name, args } => {
                if !BUILTIN_NAMES.contains(&name.as_str()) {
                    let checked = self.check_ref(importer, name, "fn")?;
                    *name = checked;
                }
                for a in args.iter_mut() {
                    self.norm_expr(a, importer)?;
                }
                Ok(())
            }
            Expr::StructLit { name, fields } => {
                let checked = self.check_ref(importer, name, "struct")?;
                *name = checked;
                for (_, e) in fields.iter_mut() {
                    self.norm_expr(e, importer)?;
                }
                Ok(())
            }
            Expr::Ctor { name, args } => {
                self.check_ctor(importer, name)?;
                match args {
                    CtorArgs::Unit => Ok(()),
                    CtorArgs::Tuple(a) => {
                        for e in a.iter_mut() {
                            self.norm_expr(e, importer)?;
                        }
                        Ok(())
                    }
                    CtorArgs::Struct(fields) => {
                        for (_, e) in fields.iter_mut() {
                            self.norm_expr(e, importer)?;
                        }
                        Ok(())
                    }
                }
            }
            Expr::Interp(parts) => {
                for p in parts.iter_mut() {
                    if let InterpPart::Hole(e) = p {
                        self.norm_expr(e, importer)?;
                    }
                }
                Ok(())
            }
            Expr::Match { scrutinee, arms } => {
                self.norm_expr(scrutinee, importer)?;
                for arm in arms.iter_mut() {
                    for alt in &mut arm.alternatives {
                        self.norm_pattern(alt, importer)?;
                    }
                    if let Some(g) = &mut arm.guard {
                        self.norm_expr(g, importer)?;
                    }
                    self.norm_expr(&mut arm.result, importer)?;
                }
                Ok(())
            }
            Expr::Binary { left, right, .. } => {
                self.norm_expr(left, importer)?;
                self.norm_expr(right, importer)
            }
            Expr::Unary { expr, .. } => self.norm_expr(expr, importer),
            Expr::Field { base, .. } => self.norm_expr(base, importer),
            Expr::Index { base, index } => {
                self.norm_expr(base, importer)?;
                self.norm_expr(index, importer)
            }
            Expr::Slice { base, lo, hi } => {
                self.norm_expr(base, importer)?;
                if let Some(e) = lo {
                    self.norm_expr(e, importer)?;
                }
                if let Some(e) = hi {
                    self.norm_expr(e, importer)?;
                }
                Ok(())
            }
            Expr::ArrayLit(elems) => {
                for e in elems.iter_mut() {
                    self.norm_expr(e, importer)?;
                }
                Ok(())
            }
            Expr::If { cond, then, els } => {
                self.norm_expr(cond, importer)?;
                self.norm_block(then, importer)?;
                match els {
                    Some(Else::Block(b)) => self.norm_block(b, importer),
                    Some(Else::If(e)) => self.norm_expr(e, importer),
                    None => Ok(()),
                }
            }
            Expr::Block(b) => self.norm_block(b, importer),
            Expr::Fail(e) | Expr::Try(e) => self.norm_expr(e, importer),
            Expr::Range { lo, hi, .. } => {
                self.norm_expr(lo, importer)?;
                self.norm_expr(hi, importer)
            }
            _ => Ok(()),
        }
    }
}

/// Validate `use` declarations and cross-module visibility, then
/// return a cloned program with qualified/aliased references
/// rewritten to bare item names.
fn normalize_program(prog: &Program) -> Result<Program> {
    let index = build_module_index(prog);
    let (module_aliases, item_aliases) = resolve_uses(prog, &index)?;
    let ctx = NormCtx {
        index: &index,
        module_aliases: &module_aliases,
        item_aliases: &item_aliases,
    };
    let mut out = prog.clone();
    for f in &mut out.fns {
        let importer = f.module.clone();
        if let Some(ret) = &mut f.ret {
            ctx.norm_ty(ret, &importer)?;
        }
        for p in &mut f.params {
            ctx.norm_ty(&mut p.ty, &importer)?;
        }
        ctx.norm_block(&mut f.body, &importer)?;
    }
    for s in &mut out.structs {
        let importer = s.module.clone();
        for (_, ty) in &mut s.fields {
            ctx.norm_ty(ty, &importer)?;
        }
    }
    for e in &mut out.enums {
        let importer = e.module.clone();
        for v in &mut e.variants {
            match &mut v.payload {
                VariantPayload::Unit => {}
                VariantPayload::Tuple(tys) => {
                    for t in tys.iter_mut() {
                        ctx.norm_ty(t, &importer)?;
                    }
                }
                VariantPayload::Struct(fields) => {
                    for (_, t) in fields.iter_mut() {
                        ctx.norm_ty(t, &importer)?;
                    }
                }
            }
        }
    }
    Ok(out)
}

/// Inherent effect charge for a builtin (non-user-fn) call name in
/// this subset. `len`, integer conversions and the `Ok`/`Err`/
/// `Some`/`None` constructors charge nothing. Implicit trap paths
/// (checked-arithmetic overflow/div-by-zero, index/slice bounds,
/// conversion range, IO write failure) deliberately charge no
/// `panic`: per `spec/DLOG-FREEZE.md` Q8 a trap exit is ambient
/// language semantics, and `panic` is charged only by explicit
/// panicking operations. `spawn`/`panic` are not parseable
/// constructs in this subset today, but are charged here if such a
/// call node is ever present.
fn builtin_call_effects(name: &str) -> &'static [&'static str] {
    match name {
        "print" => &["IoWrite"],
        "read_file" => &["FsRead", "alloc"],
        "write_file" => &["FsWrite", "alloc"],
        "bump_alloc" => &["alloc"],
        // BUILTIN-IO BIO-E2: argv access is pure (`!{}`); entry
        // data is immutable for the run.
        "argv_len" | "argv_get" => &[],
        "spawn" => &["ThreadSpawn"],
        "panic" => &["panic"],
        _ => &[],
    }
}

fn collect_effects_block(
    block: &Block,
    user_fns: &BTreeSet<String>,
    direct: &mut BTreeSet<String>,
    callees: &mut BTreeSet<String>,
) {
    for stmt in &block.stmts {
        collect_effects_stmt(stmt, user_fns, direct, callees);
    }
    if let Some(tail) = &block.tail {
        collect_effects_expr(tail, user_fns, direct, callees);
    }
}

fn collect_effects_stmt(
    stmt: &Stmt,
    user_fns: &BTreeSet<String>,
    direct: &mut BTreeSet<String>,
    callees: &mut BTreeSet<String>,
) {
    match stmt {
        Stmt::Let { value, .. } => collect_effects_expr(value, user_fns, direct, callees),
        Stmt::Assign { place, value, .. } => {
            collect_effects_expr(place, user_fns, direct, callees);
            collect_effects_expr(value, user_fns, direct, callees);
        }
        Stmt::Return(value) => {
            if let Some(value) = value {
                collect_effects_expr(value, user_fns, direct, callees);
            }
        }
        Stmt::While { cond, body } => {
            collect_effects_expr(cond, user_fns, direct, callees);
            collect_effects_block(body, user_fns, direct, callees);
        }
        Stmt::For {
            iterable, body, ..
        } => {
            collect_effects_expr(iterable, user_fns, direct, callees);
            collect_effects_block(body, user_fns, direct, callees);
        }
        Stmt::Defer(body) => match body {
            DeferBody::Expr(expr) => collect_effects_expr(expr, user_fns, direct, callees),
            DeferBody::Block(block) => {
                collect_effects_block(block, user_fns, direct, callees)
            }
        },
        Stmt::Break | Stmt::Continue => {}
        Stmt::ExprStmt(expr) => collect_effects_expr(expr, user_fns, direct, callees),
    }
}

fn collect_effects_expr(
    expr: &Expr,
    user_fns: &BTreeSet<String>,
    direct: &mut BTreeSet<String>,
    callees: &mut BTreeSet<String>,
) {
    match expr {
        Expr::Int(_)
        | Expr::UInt(_)
        | Expr::Bool(_)
        | Expr::Unit
        | Expr::Str(_)
        | Expr::Char(_)
        | Expr::Bytes(_)
        | Expr::Var(_) => {}
        Expr::Fail(inner) | Expr::Try(inner) => {
            collect_effects_expr(inner, user_fns, direct, callees)
        }
        Expr::Range { lo, hi, .. } => {
            collect_effects_expr(lo, user_fns, direct, callees);
            collect_effects_expr(hi, user_fns, direct, callees);
        }
        Expr::Ctor { args, .. } => match args {
            CtorArgs::Unit => {}
            CtorArgs::Tuple(args) => {
                for arg in args {
                    collect_effects_expr(arg, user_fns, direct, callees);
                }
            }
            CtorArgs::Struct(fields) => {
                for (_, value) in fields {
                    collect_effects_expr(value, user_fns, direct, callees);
                }
            }
        },
        Expr::Match { scrutinee, arms } => {
            collect_effects_expr(scrutinee, user_fns, direct, callees);
            for arm in arms {
                if let Some(guard) = &arm.guard {
                    collect_effects_expr(guard, user_fns, direct, callees);
                }
                collect_effects_expr(&arm.result, user_fns, direct, callees);
            }
        }
        Expr::Interp(parts) => {
            for part in parts {
                if let InterpPart::Hole(hole) = part {
                    collect_effects_expr(hole, user_fns, direct, callees);
                }
            }
        }
        Expr::Field { base, .. } => collect_effects_expr(base, user_fns, direct, callees),
        Expr::Index { base, index } => {
            collect_effects_expr(base, user_fns, direct, callees);
            collect_effects_expr(index, user_fns, direct, callees);
        }
        Expr::Slice { base, lo, hi } => {
            collect_effects_expr(base, user_fns, direct, callees);
            if let Some(lo) = lo {
                collect_effects_expr(lo, user_fns, direct, callees);
            }
            if let Some(hi) = hi {
                collect_effects_expr(hi, user_fns, direct, callees);
            }
        }
        Expr::ArrayLit(elems) => {
            for elem in elems {
                collect_effects_expr(elem, user_fns, direct, callees);
            }
        }
        Expr::StructLit { fields, .. } => {
            for (_, value) in fields {
                collect_effects_expr(value, user_fns, direct, callees);
            }
        }
        Expr::Call { name, args } => {
            let bare = bare_item_name(name);
            if user_fns.contains(bare) {
                callees.insert(bare.to_string());
            } else {
                for atom in builtin_call_effects(bare) {
                    direct.insert((*atom).to_string());
                }
            }
            for arg in args {
                collect_effects_expr(arg, user_fns, direct, callees);
            }
        }
        Expr::Unary { expr, .. } => collect_effects_expr(expr, user_fns, direct, callees),
        Expr::Binary { left, right, .. } => {
            collect_effects_expr(left, user_fns, direct, callees);
            collect_effects_expr(right, user_fns, direct, callees);
        }
        Expr::If { cond, then, els } => {
            collect_effects_expr(cond, user_fns, direct, callees);
            collect_effects_block(then, user_fns, direct, callees);
            match els {
                Some(Else::Block(block)) => {
                    collect_effects_block(block, user_fns, direct, callees)
                }
                Some(Else::If(expr)) => collect_effects_expr(expr, user_fns, direct, callees),
                None => {}
            }
        }
        Expr::Block(block) => collect_effects_block(block, user_fns, direct, callees),
    }
}

/// Enforce inferred-subset-of-declared effects (GRAMMAR SS3.2) for
/// every fn that writes a `!{...}` clause. Inferred effects are the
/// transitive closure over the call graph of each fn's direct
/// builtin charges (see [`builtin_call_effects`]); a call also
/// charges the callee's declared set when the callee is annotated
/// (the checker's contract rule), so effects propagate through
/// helpers — including unannotated helpers, via their inferred
/// sets. A fn with no `!{...}` written (`has_effect_set == false`,
/// checker parity) is recorded but not enforced. Over-declaration
/// is permitted.
fn check_effects(prog: &Program) -> Result<()> {
    let user_fns: BTreeSet<String> = prog.fns.iter().map(|f| f.name.clone()).collect();
    let index: BTreeMap<String, usize> = prog
        .fns
        .iter()
        .enumerate()
        .map(|(i, f)| (f.name.clone(), i))
        .collect();
    let mut direct: Vec<BTreeSet<String>> = Vec::with_capacity(prog.fns.len());
    let mut callees: Vec<Vec<usize>> = Vec::with_capacity(prog.fns.len());
    for f in &prog.fns {
        let mut d: BTreeSet<String> = BTreeSet::new();
        let mut c: BTreeSet<String> = BTreeSet::new();
        collect_effects_block(&f.body, &user_fns, &mut d, &mut c);
        callees.push(
            c.iter()
                .filter_map(|name| index.get(name).copied())
                .collect(),
        );
        direct.push(d);
    }
    let mut inferred = direct;
    loop {
        let mut changed = false;
        for i in 0..prog.fns.len() {
            let mut next = inferred[i].clone();
            for &j in &callees[i] {
                next.extend(inferred[j].iter().cloned());
                if prog.fns[j].has_effect_set {
                    next.extend(prog.fns[j].effects.iter().cloned());
                }
            }
            if next != inferred[i] {
                inferred[i] = next;
                changed = true;
            }
        }
        if !changed {
            break;
        }
    }
    for (f, inf) in prog.fns.iter().zip(&inferred) {
        if !f.has_effect_set {
            continue;
        }
        let declared: BTreeSet<&str> = f.effects.iter().map(|a| a.as_str()).collect();
        let missing: Vec<&String> = inf
            .iter()
            .filter(|atom| !declared.contains(atom.as_str()))
            .collect();
        if !missing.is_empty() {
            let missing_list = missing
                .iter()
                .map(|atom| format!("'{atom}'"))
                .collect::<Vec<_>>()
                .join(", ");
            let declared_list = declared.iter().copied().collect::<Vec<_>>().join(", ");
            let add_list = missing
                .iter()
                .map(|atom| atom.as_str())
                .collect::<Vec<_>>()
                .join(", ");
            return Err(codegen_error(format!(
                "fn '{}'() uses effect{} {} but its signature declares !{{{declared_list}}} -- add {add_list} to the effect set",
                f.name,
                if missing.len() == 1 { "" } else { "s" },
                missing_list,
            )));
        }
    }
    Ok(())
}

fn validate_program(prog: &Program) -> Result<()> {
    let enum_names: Vec<String> = prog.enums.iter().map(|e| e.name.clone()).collect();
    let registry = build_registry(prog, &enum_names)?;
    let struct_names: Vec<String> = registry.iter().map(|(n, _)| n.clone()).collect();
    build_enum_registry(prog, &struct_names, &enum_names)?;
    if prog.fns.is_empty() {
        return Err(codegen_error(
            "outside the S0 subset: program has no fn main()",
        ));
    }
    let mut seen: Vec<(&str, &str)> = Vec::new();
    let mut has_main = false;
    for f in &prog.fns {
        if let Some((_, first_module)) = seen.iter().find(|(n, _)| *n == f.name.as_str()) {
            return Err(codegen_error(format!(
                "duplicate fn `{}`() definition in modules `{}` and `{}`",
                f.name,
                module_display(first_module),
                module_display(&f.module)
            )));
        }
        seen.push((&f.name, &f.module));
        if f.name == "main" {
            has_main = true;
        }
        if BUILTIN_NAMES.contains(&f.name.as_str()) {
            return Err(codegen_error(format!(
                "fn {}() is reserved by the S0 subset (builtin intrinsic)",
                f.name
            )));
        }
        if f.name == "ArgvError" {
            return Err(codegen_error(
                "fn `ArgvError`() is reserved by the S0 subset (builtin error enum of BUILTIN-IO SS1)",
            ));
        }
        if struct_names.contains(&f.name) {
            return Err(codegen_error(format!(
                "fn `{}`() collides with struct `{}` (one name, one namespace in the S0 subset)",
                f.name, f.name
            )));
        }
        if enum_names.contains(&f.name) {
            return Err(codegen_error(format!(
                "fn `{}`() collides with enum `{}` (one name, one namespace in the S0 subset)",
                f.name, f.name
            )));
        }
        if f.name.starts_with(RESERVED_PREFIX) {
            return Err(codegen_error(format!(
                "fn name `{}` is reserved (prefix `{RESERVED_PREFIX}`)",
                f.name
            )));
        }
        if f.params.len() > ARG_REGS.len() {
            return Err(codegen_error(format!(
                "fn `{}`() has {} parameters; S0 subset allows at most {} (SysV register args)",
                f.name,
                f.params.len(),
                ARG_REGS.len()
            )));
        }
        let mut pnames: Vec<&str> = Vec::new();
        for p in &f.params {
            if pnames.contains(&p.name.as_str()) {
                return Err(codegen_error(format!(
                    "duplicate parameter `{}` in fn `{}`()",
                    p.name, f.name
                )));
            }
            if struct_names.contains(&p.name) {
                return Err(codegen_error(format!(
                    "parameter `{}` of fn `{}`() shadows struct `{}` (struct-literal syntax would be ambiguous)",
                    p.name, f.name, p.name
                )));
            }
            pnames.push(&p.name);
            resolve_ty(
                &p.ty,
                &struct_names,
                &enum_names,
                &format!("parameter `{}` of fn `{}`()", p.name, f.name),
            )?;
        }
        let rk = ret_ty_kind(&f.ret, &f.name, &struct_names, &enum_names)?;
        let main_ok = matches!(rk, TyKind::I64 | TyKind::Bool | TyKind::Unit)
            || matches!(
                &rk,
                TyKind::Result(ok, _)
                    if matches!(ok.as_ref(), TyKind::I64 | TyKind::Bool | TyKind::Unit)
            );
        if f.name == "main" && !main_ok {
            return Err(codegen_error(
                "fn main() return type must be i64/Bool/Unit or Result<i64/Bool/Unit, E> in the S0 subset (its Ok value becomes the exit code; Err exits 1)",
            ));
        }
        for atom in &f.effects {
            if !ALLOWED_EFFECTS.contains(&atom.as_str()) {
                return Err(codegen_error(format!(
                    "outside the S0 subset: effect `{atom}` on fn `{}`() is not in the closed GRAMMAR 3.2 effect atom set",
                    f.name
                )));
            }
        }
    }
    if !has_main {
        return Err(codegen_error(
            "outside the S0 subset: program has no fn main()",
        ));
    }
    let main = prog.fns.iter().find(|f| f.name == "main").unwrap();
    if !main.params.is_empty() {
        return Err(codegen_error(
            "fn main() must take no parameters in the S0 subset",
        ));
    }
    check_effects(prog)
}

struct Compiler<'a> {
    prog: &'a Program,
    asm: Assembler,
    counter: usize,
    structs: StructRegistry,
    struct_names: Vec<String>,
    enums: EnumRegistry,
    enum_names: Vec<String>,
}

impl<'a> Compiler<'a> {
    fn new_label(&mut self, prefix: &str) -> String {
        self.counter += 1;
        format!("{prefix}{}", self.counter)
    }

    fn find_fn(&self, name: &str) -> Option<&'a FnDecl> {
        let bare = bare_item_name(name);
        self.prog.fns.iter().find(|f| f.name == bare)
    }

    /// The `ArgvError` type of this unit: the user's own
    /// `enum ArgvError` when declared (exact spec shape, SS1),
    /// otherwise the builtin type.
    fn argv_error_ty(&self) -> TyKind {
        if self.enum_names.iter().any(|n| n == "ArgvError") {
            TyKind::Enum("ArgvError".to_string())
        } else {
            TyKind::ArgvError
        }
    }

    fn field_offset(&self, struct_name: &str, field: &str) -> Result<(i32, TyKind)> {
        let fields = self
            .structs
            .iter()
            .find(|(n, _)| n == struct_name)
            .map(|(_, f)| f.clone())
            .ok_or_else(|| {
                codegen_error(format!("unknown struct `{struct_name}` in the S0 subset"))
            })?;
        fields
            .iter()
            .position(|(n, _)| n == field)
            .map(|i| ((i as i32) * 8, fields[i].1.clone()))
            .ok_or_else(|| {
                codegen_error(format!(
                    "struct `{struct_name}` has no field `{field}` in the S0 subset"
                ))
            })
    }

    fn enum_info_for_type(&self, ty: &TyKind) -> Result<EnumInfo> {
        let mk = |display: &str, variants: Vec<VariantInfo>| EnumInfo {
            display: display.to_string(),
            variants,
        };
        match ty {
            TyKind::Enum(name) => {
                let vars = self
                    .enums
                    .iter()
                    .find(|(n, _)| n == name)
                    .map(|(_, v)| v.clone())
                    .ok_or_else(|| {
                        codegen_error(format!("unknown enum `{name}` in the S0 subset"))
                    })?;
                let mut out = Vec::new();
                for (tag, v) in vars.iter().enumerate() {
                    let (fields, is_struct) = match &v.payload {
                        PayloadKind::Unit => (Vec::new(), false),
                        PayloadKind::Tuple(tys) => (
                            tys.iter().map(|t| (None, t.clone())).collect(),
                            false,
                        ),
                        PayloadKind::Struct(fields) => (
                            fields
                                .iter()
                                .map(|(n, t)| (Some(n.clone()), t.clone()))
                                .collect(),
                            true,
                        ),
                    };
                    out.push(VariantInfo {
                        name: v.name.clone(),
                        tag: tag as i64,
                        fields,
                        is_struct,
                    });
                }
                Ok(mk(name, out))
            }
            TyKind::Option(elem) => Ok(mk(
                &format!("Option<{}>", vty_name(elem)),
                vec![
                    VariantInfo {
                        name: "Some".to_string(),
                        tag: 0,
                        fields: vec![(None, (**elem).clone())],
                        is_struct: false,
                    },
                    VariantInfo {
                        name: "None".to_string(),
                        tag: 1,
                        fields: Vec::new(),
                        is_struct: false,
                    },
                ],
            )),
            TyKind::Result(ok, err) => Ok(mk(
                &format!("Result<{}, {}>", vty_name(ok), vty_name(err)),
                vec![
                    VariantInfo {
                        name: "Ok".to_string(),
                        tag: 0,
                        fields: vec![(None, (**ok).clone())],
                        is_struct: false,
                    },
                    VariantInfo {
                        name: "Err".to_string(),
                        tag: 1,
                        fields: vec![(None, (**err).clone())],
                        is_struct: false,
                    },
                ],
            )),
            TyKind::ArgvError => Ok(mk(
                "ArgvError",
                vec![
                    VariantInfo {
                        name: "OutOfBounds".to_string(),
                        tag: 0,
                        fields: vec![(None, TyKind::I64), (None, TyKind::I64)],
                        is_struct: false,
                    },
                    VariantInfo {
                        name: "InvalidUtf8".to_string(),
                        tag: 1,
                        fields: vec![(None, TyKind::I64)],
                        is_struct: false,
                    },
                ],
            )),
            other => Err(codegen_error(format!(
                "type `{}` is not an enum/Result/Option type in the S0 subset",
                vty_name(other)
            ))),
        }
    }

    fn is_enum_like(ty: &TyKind) -> bool {
        matches!(
            ty,
            TyKind::Enum(_) | TyKind::Option(_) | TyKind::Result(_, _) | TyKind::ArgvError
        )
    }

    /// Resolve a constructor by (unique) variant name + form. Returns
    /// `(enum_type_for_display, variant, max_payload, builtin_name)`.
    /// Builtin payload types in `variant.fields` are placeholders;
    /// `infer` computes the real `Result`/`Option` type from arguments.
    fn resolve_ctor(
        &self,
        name: &str,
        form: &CtorArgs,
    ) -> Result<(String, VariantInfo, usize, Option<String>)> {
        let mut candidates: Vec<(String, VariantInfo, usize, Option<String>)> = Vec::new();
        let mut seen_elsewhere: Vec<String> = Vec::new();
        for ename in &self.enum_names {
            let info = self.enum_info_for_type(&TyKind::Enum(ename.clone()))?;
            if let Some(v) = info.variant(name) {
                seen_elsewhere.push(ename.clone());
                if ctor_form_fits(&v.clone(), form) {
                    candidates.push((
                        ename.clone(),
                        v.clone(),
                        info.max_payload(),
                        None,
                    ));
                }
            }
        }
        let mut builtin_specs: Vec<(&str, &str, Vec<VariantInfo>, usize)> = vec![
            (
                "Some",
                "Option",
                vec![VariantInfo {
                    name: "Some".to_string(),
                    tag: 0,
                    fields: vec![(None, TyKind::I64)],
                    is_struct: false,
                }],
                1,
            ),
            (
                "None",
                "Option",
                vec![VariantInfo {
                    name: "None".to_string(),
                    tag: 1,
                    fields: Vec::new(),
                    is_struct: false,
                }],
                1,
            ),
            (
                "Ok",
                "Result",
                vec![VariantInfo {
                    name: "Ok".to_string(),
                    tag: 0,
                    fields: vec![(None, TyKind::I64)],
                    is_struct: false,
                }],
                1,
            ),
            (
                "Err",
                "Result",
                vec![VariantInfo {
                    name: "Err".to_string(),
                    tag: 1,
                    fields: vec![(None, TyKind::I64)],
                    is_struct: false,
                }],
                1,
            ),
        ];
        // Builtin ArgvError constructors (BUILTIN-IO SS1), only
        // when the unit does not declare `enum ArgvError` itself
        // (then the user-enum loop above already found them, and
        // adding the builtin specs too would make every such
        // constructor ambiguous). Max payload is 2 (the widest
        // variant), matching the runtime record layout.
        if !self.enum_names.iter().any(|n| n == "ArgvError") {
            builtin_specs.push((
                "OutOfBounds",
                "ArgvError",
                vec![VariantInfo {
                    name: "OutOfBounds".to_string(),
                    tag: 0,
                    fields: vec![(None, TyKind::I64), (None, TyKind::I64)],
                    is_struct: false,
                }],
                2,
            ));
            builtin_specs.push((
                "InvalidUtf8",
                "ArgvError",
                vec![VariantInfo {
                    name: "InvalidUtf8".to_string(),
                    tag: 1,
                    fields: vec![(None, TyKind::I64)],
                    is_struct: false,
                }],
                2,
            ));
        }
        for (bname, disp, vars, maxp) in &builtin_specs {
            if let Some(v) = vars.iter().find(|v| &v.name == name) {
                seen_elsewhere.push(disp.to_string());
                if ctor_form_fits(v, form) {
                    candidates.push((
                        disp.to_string(),
                        v.clone(),
                        *maxp,
                        Some(bname.to_string()),
                    ));
                }
            }
        }
        match candidates.len() {
            1 => Ok(candidates.into_iter().next().unwrap()),
            0 => {
                if !seen_elsewhere.is_empty() {
                    Err(codegen_error(format!(
                        "constructor `.{name}` has the wrong payload shape/arity in the S0 subset (declared in: {})",
                        seen_elsewhere.join(", ")
                    )))
                } else {
                    Err(codegen_error(format!(
                        "unknown enum variant `.{name}` in the S0 subset (no declared enum or builtin Result/Option variant with that name)"
                    )))
                }
            }
            _ => Err(codegen_error(format!(
                "ambiguous constructor `.{name}` in the S0 subset (variant name is declared by multiple enums; the seed has no expected-type tracking)"
            ))),
        }
    }

    fn collect_pattern_bindings(
        &self,
        ty: &TyKind,
        pat: &Pattern,
        out: &mut Vec<(String, TyKind)>,
    ) -> Result<()> {
        match pat {
            Pattern::Wildcard | Pattern::Int(_) | Pattern::Bool(_) | Pattern::Str(_)
            | Pattern::Char(_) | Pattern::Unit => {
                match pat {
                    Pattern::Int(v) if *ty != TyKind::I64 && !literal_fits_value(*v as i128, ty) => {
                        return Err(codegen_error(format!(
                            "integer pattern `{v}` against type `{}` (not an integer type, or out of its range) in match",
                            vty_name(ty)
                        )))
                    }
                    Pattern::Bool(_) if *ty != TyKind::Bool => {
                        return Err(codegen_error(format!(
                            "Bool pattern against non-Bool type `{}` in match",
                            vty_name(ty)
                        )))
                    }
                    Pattern::Str(_) if *ty != TyKind::Str => {
                        return Err(codegen_error(format!(
                            "string pattern against non-str type `{}` in match",
                            vty_name(ty)
                        )))
                    }
                    Pattern::Char(_) if *ty != TyKind::Char => {
                        return Err(codegen_error(format!(
                            "char pattern against non-char type `{}` in match",
                            vty_name(ty)
                        )))
                    }
                    Pattern::Unit if *ty != TyKind::Unit => {
                        return Err(codegen_error(format!(
                            "unit pattern `()` against non-unit type `{}` in match",
                            vty_name(ty)
                        )))
                    }
                    _ => {}
                }
                Ok(())
            }
            Pattern::Bind(name) => {
                out.push((name.clone(), ty.clone()));
                Ok(())
            }
            Pattern::At { name, sub } => {
                out.push((name.clone(), ty.clone()));
                self.collect_pattern_bindings(ty, sub, out)
            }
            Pattern::Or(_) => Err(codegen_error(
                "nested pattern alternatives (`|` inside a pattern) are outside the S0 subset (arm-level `|` only)",
            )),
            Pattern::Ctor { name, args } => {
                if !Self::is_enum_like(ty) {
                    return Err(codegen_error(format!(
                        "constructor pattern `.{name}` against non-enum type `{}` in match",
                        vty_name(ty)
                    )));
                }
                let info = self.enum_info_for_type(ty)?;
                let v = info.variant(name).ok_or_else(|| {
                    codegen_error(format!(
                        "pattern `.{name}` is not a variant of type `{}` in match",
                        info.display
                    ))
                })?.clone();
                match (&v.fields.is_empty(), v.is_struct, args) {
                    (_, _, PatternCtorArgs::Unit) => {
                        if !v.fields.is_empty() {
                            return Err(codegen_error(format!(
                                "pattern `.{name}` needs {} payload pattern(s) for type `{}`",
                                v.fields.len(),
                                info.display
                            )));
                        }
                        Ok(())
                    }
                    (_, false, PatternCtorArgs::Tuple(subs)) => {
                        if subs.len() != v.fields.len() {
                            return Err(codegen_error(format!(
                                "pattern `.{name}` takes {} payload pattern(s), got {} for type `{}`",
                                v.fields.len(),
                                subs.len(),
                                info.display
                            )));
                        }
                        for (sub, (_, pty)) in subs.iter().zip(v.fields.iter()) {
                            self.collect_pattern_bindings(pty, sub, out)?;
                        }
                        Ok(())
                    }
                    (_, true, PatternCtorArgs::Tuple(_)) => Err(codegen_error(format!(
                        "pattern `.{name}` is a struct variant of type `{}` (use `.{name} {{ ... }}` form)",
                        info.display
                    ))),
                    (_, false, PatternCtorArgs::Struct { .. }) => Err(codegen_error(format!(
                        "pattern `.{name}` is not a struct variant of type `{}` (use `.{name}(...)` form)",
                        info.display
                    ))),
                    (_, true, PatternCtorArgs::Struct { fields, rest }) => {
                        let mut seen: Vec<&str> = Vec::new();
                        for (fname, sub) in fields {
                            if seen.contains(&fname.as_str()) {
                                return Err(codegen_error(format!(
                                    "duplicate field `{fname}` in pattern `.{name}`"
                                )));
                            }
                            seen.push(fname.as_str());
                            let fty = v
                                .fields
                                .iter()
                                .find(|(n, _)| n.as_deref() == Some(fname.as_str()))
                                .map(|(_, t)| t.clone())
                                .ok_or_else(|| {
                                    codegen_error(format!(
                                        "pattern `.{name}` has no field `{fname}` for type `{}`",
                                        info.display
                                    ))
                                })?;
                            self.collect_pattern_bindings(&fty, sub, out)?;
                        }
                        if !rest && seen.len() != v.fields.len() {
                            return Err(codegen_error(format!(
                                "struct pattern `.{name}` is missing field(s) for type `{}` (add fields or `..`)",
                                info.display
                            )));
                        }
                        Ok(())
                    }
                }
            }
            Pattern::Struct { name, fields, rest } => {
                let sname = match ty {
                    TyKind::Struct(n) => n.clone(),
                    other => {
                        return Err(codegen_error(format!(
                            "struct pattern `{name}` against non-struct type `{}` in match",
                            vty_name(other)
                        )))
                    }
                };
                if sname != bare_item_name(name) {
                    return Err(codegen_error(format!(
                        "struct pattern `{name}` against value of struct type `{sname}` in match"
                    )));
                }
                let declared = self
                    .structs
                    .iter()
                    .find(|(n, _)| n == &sname)
                    .map(|(_, f)| f.clone())
                    .ok_or_else(|| codegen_error(format!("unknown struct `{sname}`")))?;
                let mut seen: Vec<&str> = Vec::new();
                for (fname, sub) in fields {
                    if seen.contains(&fname.as_str()) {
                        return Err(codegen_error(format!(
                            "duplicate field `{fname}` in struct pattern `{name}`"
                        )));
                    }
                    seen.push(fname.as_str());
                    let fty = declared
                        .iter()
                        .find(|(n, _)| n == fname)
                        .map(|(_, t)| t.clone())
                        .ok_or_else(|| {
                            codegen_error(format!(
                                "struct pattern `{name}` has no field `{fname}`"
                            ))
                        })?;
                    self.collect_pattern_bindings(&fty, sub, out)?;
                }
                if !rest && seen.len() != declared.len() {
                    return Err(codegen_error(format!(
                        "struct pattern `{name}` is missing field(s) (add fields or `..`)"
                    )));
                }
                Ok(())
            }
        }
    }

    fn pattern_is_total(&self, ty: &TyKind, pat: &Pattern) -> bool {
        match pat {
            Pattern::Wildcard | Pattern::Bind(_) => true,
            Pattern::At { sub, .. } => self.pattern_is_total(ty, sub),
            Pattern::Or(alts) => alts.iter().any(|a| self.pattern_is_total(ty, a)),
            Pattern::Unit => *ty == TyKind::Unit,
            Pattern::Int(_) | Pattern::Bool(_) | Pattern::Str(_) | Pattern::Char(_) => false,
            Pattern::Ctor { name, args } => {
                let info = match self.enum_info_for_type(ty) {
                    Ok(i) => i,
                    Err(_) => return false,
                };
                if info.variants.len() != 1 {
                    return false;
                }
                let v = match info.variant(name) {
                    Some(v) => v.clone(),
                    None => return false,
                };
                match args {
                    PatternCtorArgs::Unit => v.fields.is_empty(),
                    PatternCtorArgs::Tuple(subs) => {
                        subs.len() == v.fields.len()
                            && subs
                                .iter()
                                .zip(v.fields.iter())
                                .all(|(s, (_, t))| self.pattern_is_total(t, s))
                    }
                    PatternCtorArgs::Struct { fields, rest } => {
                        if !v.is_struct {
                            return false;
                        }
                        let _ = rest;
                        v.fields.iter().all(|(fname, fty)| {
                            let fname = fname.as_ref().unwrap();
                            match fields.iter().find(|(n, _)| n == fname) {
                                Some((_, sub)) => self.pattern_is_total(fty, sub),
                                None => *rest,
                            }
                        })
                    }
                }
            }
            Pattern::Struct { name, fields, rest } => {
                let declared = match self
                    .structs
                    .iter()
                    .find(|(n, _)| n == bare_item_name(name))
                    .map(|(_, f)| f.clone())
                {
                    Some(d) => d,
                    None => return false,
                };
                declared.iter().all(|(fname, fty)| {
                    match fields.iter().find(|(n, _)| n == fname) {
                        Some((_, sub)) => self.pattern_is_total(fty, sub),
                        None => *rest,
                    }
                })
            }
        }
    }

    fn strip_at<'p>(&self, pat: &'p Pattern) -> &'p Pattern {
        match pat {
            Pattern::At { sub, .. } => self.strip_at(sub),
            other => other,
        }
    }

    /// Validate pattern shapes/bindings and static exhaustiveness.
    /// Guarded arms never count toward exhaustiveness.
    fn validate_match(&self, sty: &TyKind, arms: &[MatchArm]) -> Result<()> {
        if arms.is_empty() {
            return Err(codegen_error(format!(
                "non-exhaustive match on `{}`: match has no arms",
                vty_name(sty)
            )));
        }
        for arm in arms {
            let mut expected: Option<Vec<(String, TyKind)>> = None;
            for alt in &arm.alternatives {
                let mut binds: Vec<(String, TyKind)> = Vec::new();
                self.collect_pattern_bindings(sty, alt, &mut binds)?;
                let mut names: Vec<&str> = Vec::new();
                for (n, _) in &binds {
                    if names.contains(&n.as_str()) {
                        return Err(codegen_error(format!(
                            "duplicate binding `{n}` in match pattern"
                        )));
                    }
                    names.push(n.as_str());
                }
                match &expected {
                    None => expected = Some(binds),
                    Some(exp) => {
                        let mut a = exp.clone();
                        let mut b = binds.clone();
                        a.sort_by(|x, y| x.0.cmp(&y.0));
                        b.sort_by(|x, y| x.0.cmp(&y.0));
                        if a != b {
                            return Err(codegen_error(
                                "match arm alternatives must bind the same names with the same types in the S0 subset",
                            ));
                        }
                    }
                }
            }
        }
        // Exhaustiveness.
        let any_total = arms.iter().filter(|a| a.guard.is_none()).any(|a| {
            a.alternatives
                .iter()
                .any(|p| self.pattern_is_total(sty, p))
        });
        if any_total {
            return Ok(());
        }
        let mut missing: Vec<String> = Vec::new();
        match sty {
            TyKind::Enum(_) | TyKind::Option(_) | TyKind::Result(_, _) | TyKind::ArgvError => {
                let info = self.enum_info_for_type(sty)?;
                for v in &info.variants {
                    let covered = arms.iter().filter(|a| a.guard.is_none()).any(|a| {
                        a.alternatives.iter().any(|p| {
                            matches!(self.strip_at(p), Pattern::Ctor { name, .. } if name == &v.name)
                        })
                    });
                    if !covered {
                        missing.push(format!(".{}", v.name));
                    }
                }
            }
            TyKind::Bool => {
                for b in [true, false] {
                    let covered = arms.iter().filter(|a| a.guard.is_none()).any(|a| {
                        a.alternatives
                            .iter()
                            .any(|p| matches!(self.strip_at(p), Pattern::Bool(x) if *x == b))
                    });
                    if !covered {
                        missing.push(b.to_string());
                    }
                }
            }
            TyKind::Unit => {
                let covered = arms.iter().filter(|a| a.guard.is_none()).any(|a| {
                    a.alternatives
                        .iter()
                        .any(|p| matches!(self.strip_at(p), Pattern::Unit))
                });
                if !covered {
                    missing.push("()".to_string());
                }
            }
            _ => missing.push("a catch-all (`_` or binding) arm".to_string()),
        }
        if !missing.is_empty() {
            return Err(codegen_error(format!(
                "non-exhaustive match on `{}`: missing {} (guarded arms do not count toward exhaustiveness in the S0 subset)",
                vty_name(sty),
                missing.join(", ")
            )));
        }
        Ok(())
    }

    fn expr_is_never(&self, expr: &Expr) -> bool {
        match expr {
            Expr::Fail(_) => true,
            Expr::Match { arms, .. } => {
                !arms.is_empty() && arms.iter().all(|a| self.expr_is_never(&a.result))
            }
            Expr::Block(b) => match &b.tail {
                Some(t) => self.expr_is_never(t),
                None => false,
            },
            _ => false,
        }
    }

    /// Compatibility for the light checks (let annotation / return /
    /// call argument / fail operand): builtin ctors with an unknown
    /// type component (`Ok(..)`'s `E`, `Err(..)`'s `T`, `None`'s
    /// payload) match any expected type in that component, and
    /// never-typed expressions (`fail`, all-fail matches) match.
    fn structural_array_lit_compatible(elems: &[Expr], expected_elem: &TyKind) -> bool {
        elems.iter().all(|e| {
            if let Some(v) = const_int_value(e) {
                return literal_fits_value(v, expected_elem);
            }
            match (e, expected_elem) {
                (Expr::ArrayLit(inner), TyKind::Array(inner_ty)) => {
                    Self::structural_array_lit_compatible(inner, inner_ty)
                }
                _ => false,
            }
        })
    }

    fn type_compatible(&self, inferred: &TyKind, expected: &TyKind, expr: &Expr) -> bool {
        if inferred == expected {
            return true;
        }
        if self.expr_is_never(expr) {
            return true;
        }
        // Integer literals adapt to an expected integer type iff
        // they fit it (compile-time range check; see also
        // `check_int_value` at the sites that do not reach here
        // because `infer` fails on `u64` magnitudes).
        if let Some(v) = const_int_value(expr) {
            return literal_fits_value(v, expected);
        }
        if let Expr::ArrayLit(elems) = expr {
            if let TyKind::Array(expected_elem) = expected {
                if Self::structural_array_lit_compatible(elems, expected_elem) {
                    return true;
                }
                // Non-literal elements already agreed with the
                // inferred element type; compatibility then holds
                // iff every element is a fitting literal (handled
                // above) — fall through to `false`.
            }
        }
        let (kind, arg): (Option<&str>, Option<&Expr>) = match expr {
            Expr::Ctor { name, args } => match args {
                CtorArgs::Tuple(a) if a.len() == 1 => (Some(name.as_str()), Some(&a[0])),
                CtorArgs::Unit => (Some("None"), None),
                _ => (None, None),
            },
            Expr::Call { name, args } if args.len() == 1 => {
                (Some(name.as_str()), Some(&args[0]))
            }
            Expr::Call { name, args } if name == "None" && args.is_empty() => {
                (Some("None"), None)
            }
            Expr::Var(name) if name == "None" => (Some("None"), None),
            _ => (None, None),
        };
        match (kind, arg) {
            (Some("None"), _) => matches!(expected, TyKind::Option(_)),
            (Some("Some"), Some(a)) => match (inferred, expected) {
                (TyKind::Option(i), TyKind::Option(e)) => {
                    self.type_compatible(i, e, a)
                }
                _ => false,
            },
            (Some("Ok"), Some(a)) => match (inferred, expected) {
                (TyKind::Result(i, _), TyKind::Result(e, _)) => {
                    self.type_compatible(i, e, a)
                }
                _ => false,
            },
            (Some("Err"), Some(a)) => match (inferred, expected) {
                (TyKind::Result(_, i), TyKind::Result(_, e)) => {
                    self.type_compatible(i, e, a)
                }
                _ => false,
            },
            _ => false,
        }
    }

    /// Values are already pushed on the stack in written order
    /// (`written_offsets` parallel to them). Allocates a
    /// `[tag][payload slots...]` record (zero-filled slots), stores
    /// payloads, result pointer in RAX.
    fn emit_enum_record(&mut self, tag: i64, max_payload: usize, written_offsets: &[i32]) {
        let size = 8 + 8 * max_payload as i64;
        self.asm.mov_r64_imm(RAX, size);
        self.gen_bump_alloc_inplace();
        self.asm.mov_r64_r64(R10, RAX); // record ptr
        self.asm.mov_r64_imm(RCX, tag);
        self.asm.mov_r64_store(R10, 0, RCX);
        self.asm.mov_r64_imm(RCX, 0);
        for i in 0..max_payload {
            self.asm.mov_r64_store(R10, 8 + 8 * i as i32, RCX);
        }
        for off in written_offsets.iter().rev() {
            self.asm.pop_r64(RCX);
            self.asm.mov_r64_store(R10, *off, RCX);
        }
        self.asm.mov_r64_r64(RAX, R10);
    }

    /// Canonicalise `reg` to integer width `ty` in place:
    /// sign-extend (signed) via `shl`/`sar`, zero-extend
    /// (unsigned) via a mask load into R10. No-op for width 64
    /// and non-integer types. Clobbers R10 (unsigned < 64 only).
    fn gen_normalize_int(&mut self, reg: u8, ty: &TyKind) {
        let Some((signed, width)) = int_parts(ty) else {
            return;
        };
        if width >= 64 {
            return;
        }
        if signed {
            let s = 64 - width;
            self.asm.shl_r64_imm(reg, s);
            self.asm.sar_r64_imm(reg, s);
        } else {
            let mask = ((1u64 << width) - 1) as i64;
            self.asm.mov_r64_imm(R10, mask);
            self.asm.and_r64_r64(reg, R10);
        }
    }

    /// Trap 101 if `reg` (holding a same-width arithmetic result
    /// in 64-bit form) lies outside `ty`'s range. Width-64 types
    /// are checked by the arithmetic itself (`jo` / carry /
    /// pre-checks in `gen_alu`). Clobbers R10 for unsigned < 64.
    fn gen_range_check_int(&mut self, reg: u8, ty: &TyKind) {
        let Some((signed, width)) = int_parts(ty) else {
            return;
        };
        if width >= 64 {
            return;
        }
        let (min, max) = int_bounds(ty).unwrap();
        if signed {
            self.asm.cmp_r64_imm(reg, min as i64);
            self.asm.jcc(CC_L, TRAP_LABEL);
            self.asm.cmp_r64_imm(reg, max as i64);
            self.asm.jcc(CC_G, TRAP_LABEL);
        } else {
            self.asm.mov_r64_imm(R10, max as u64 as i64);
            self.asm.cmp_r64_r64(reg, R10);
            self.asm.jcc(CC_A, TRAP_LABEL);
        }
    }

    /// Checked conversion test: trap 101 unless the mathematical
    /// value in `reg` (canonical for `src`) fits `dst`. Caller
    /// normalises to `dst` afterwards. Clobbers R10.
    fn gen_check_conversion(&mut self, reg: u8, src: &TyKind, dst: &TyKind) {
        let Some((d_signed, d_w)) = int_parts(dst) else {
            return;
        };
        let (s_signed, s_w) = int_parts(src).unwrap_or((true, 64));
        let (_, d_max) = int_bounds(dst).unwrap();
        if d_signed && d_w == 64 {
            if !s_signed && s_w == 64 {
                self.asm.mov_r64_imm(R10, i64::MAX);
                self.asm.cmp_r64_r64(reg, R10);
                self.asm.jcc(CC_A, TRAP_LABEL);
            }
        } else if d_signed {
            let (d_min, _) = int_bounds(dst).unwrap();
            if s_signed {
                self.asm.cmp_r64_imm(reg, d_min as i64);
                self.asm.jcc(CC_L, TRAP_LABEL);
                self.asm.cmp_r64_imm(reg, d_max as i64);
                self.asm.jcc(CC_G, TRAP_LABEL);
            } else {
                self.asm.mov_r64_imm(R10, d_max as u64 as i64);
                self.asm.cmp_r64_r64(reg, R10);
                self.asm.jcc(CC_A, TRAP_LABEL);
            }
        } else if d_w == 64 {
            if s_signed {
                self.asm.cmp_r64_imm(reg, 0);
                self.asm.jcc(CC_L, TRAP_LABEL);
            }
        } else {
            if s_signed {
                self.asm.cmp_r64_imm(reg, 0);
                self.asm.jcc(CC_L, TRAP_LABEL);
            }
            self.asm.mov_r64_imm(R10, d_max as u64 as i64);
            self.asm.cmp_r64_r64(reg, R10);
            self.asm.jcc(CC_A, TRAP_LABEL);
        }
    }

    /// Compile-time check of a value flowing into an integer
    /// position of type `expected` (`what` names the position):
    /// literals must fit (compile error, not a runtime trap);
    /// inferable values must have exactly that integer type.
    /// Non-integer positions keep the seed's permissive light
    /// typing (no check). Never-typed expressions (`fail`, ...)
    /// are exempt.
    fn check_int_value(
        &self,
        ctx: &FnCtx,
        expected: &TyKind,
        expr: &Expr,
        what: &str,
    ) -> Result<()> {
        if int_parts(expected).is_none() || self.expr_is_never(expr) {
            return Ok(());
        }
        if let Some(v) = const_int_value(expr) {
            if literal_fits_value(v, expected) {
                return Ok(());
            }
            let (min, max) = int_bounds(expected).unwrap();
            return Err(codegen_error(format!(
                "integer literal `{v}` is out of range for {what} type `{}` (valid range {min}..={max}) in fn `{}`()",
                vty_name(expected),
                ctx.name
            )));
        }
        if let Ok(at) = self.infer(ctx, expr) {
            if at != *expected && int_parts(&at).is_some() {
                return Err(codegen_error(format!(
                    "{what} has integer type `{}` but `{}` is required in fn `{}`() (mixed integer widths are not supported; convert explicitly)",
                    vty_name(&at),
                    vty_name(expected),
                    ctx.name
                )));
            }
            if at != *expected && int_parts(&at).is_none() {
                return Err(codegen_error(format!(
                    "{what} has type `{}` but integer type `{}` is required in fn `{}`()",
                    vty_name(&at),
                    vty_name(expected),
                    ctx.name
                )));
            }
        }
        Ok(())
    }

    /// Resolve the shared integer type of a binary operation (or
    /// `for` range bounds) from the operand types: integer
    /// literals adapt to the other operand's type (compile error
    /// if out of range); two literal operands default to `i64`
    /// (a bare `u64`-magnitude literal among them is a compile
    /// error); two typed operands must agree exactly. Returns
    /// `None` when neither side is an inferable integer (caller
    /// keeps its previous default behaviour).
    fn resolve_int_operands(
        &self,
        ctx: &FnCtx,
        left: &Expr,
        right: &Expr,
    ) -> Result<Option<TyKind>> {
        let lit_l = const_int_value(left);
        let lit_r = const_int_value(right);
        let fit_err = |v: i128, t: &TyKind| {
            let (min, max) = int_bounds(t).unwrap();
            codegen_error(format!(
                "integer literal `{v}` is out of range for type `{}` (valid range {min}..={max}) in fn `{}`()",
                vty_name(t),
                ctx.name
            ))
        };
        match (lit_l, lit_r) {
            (Some(a), Some(b)) => {
                if is_u64_magnitude_literal(left) || is_u64_magnitude_literal(right) {
                    return Err(codegen_error(format!(
                        "integer literals `{a}`/`{b}` exceed `i64::MAX` in an unannotated operation in fn `{}`() (unconstrained literals default to `i64`; annotate a `u64` variable or use `u64(...)` conversions)",
                        ctx.name
                    )));
                }
                Ok(Some(TyKind::I64))
            }
            (Some(v), None) => match self.infer(ctx, right) {
                Ok(t) if int_parts(&t).is_some() => {
                    if literal_fits_value(v, &t) {
                        Ok(Some(t))
                    } else {
                        Err(fit_err(v, &t))
                    }
                }
                Ok(_) => Ok(None),
                Err(_) => Ok(Some(TyKind::I64)),
            },
            (None, Some(v)) => match self.infer(ctx, left) {
                Ok(t) if int_parts(&t).is_some() => {
                    if literal_fits_value(v, &t) {
                        Ok(Some(t))
                    } else {
                        Err(fit_err(v, &t))
                    }
                }
                Ok(_) => Ok(None),
                Err(_) => Ok(Some(TyKind::I64)),
            },
            (None, None) => match (self.infer(ctx, left), self.infer(ctx, right)) {
                (Ok(a), Ok(b)) if int_parts(&a).is_some() && int_parts(&b).is_some() => {
                    if a == b {
                        Ok(Some(a))
                    } else {
                        Err(codegen_error(format!(
                            "mixed integer widths in one operation in fn `{}`(): `{}` vs `{}` (operands must share a type; convert explicitly)",
                            ctx.name,
                            vty_name(&a),
                            vty_name(&b)
                        )))
                    }
                }
                (Ok(a), _) if int_parts(&a).is_some() => Ok(Some(a)),
                (_, Ok(b)) if int_parts(&b).is_some() => Ok(Some(b)),
                _ => Ok(Some(TyKind::I64)),
            },
        }
    }

    /// Element type of an array literal with literal adaptation:
    /// the first non-literal element's type (all-literal arrays
    /// default to `i64`, or `u64` if a `u64` magnitude appears).
    fn array_elem_ty(&self, ctx: &FnCtx, elems: &[Expr]) -> Result<TyKind> {
        if elems.is_empty() {
            return Ok(TyKind::I64);
        }
        let mut base: Option<TyKind> = None;
        for e in elems {
            if const_int_value(e).is_none() {
                base = Some(self.infer(ctx, e)?);
                break;
            }
        }
        let base = match base {
            Some(b) => b,
            None => {
                if elems.iter().any(is_u64_magnitude_literal) {
                    TyKind::Int {
                        signed: false,
                        width: 64,
                    }
                } else {
                    TyKind::I64
                }
            }
        };
        for e in elems {
            if let Some(v) = const_int_value(e) {
                if literal_fits_value(v, &base) {
                    continue;
                }
                if int_parts(&base).is_some() {
                    let (min, max) = int_bounds(&base).unwrap();
                    return Err(codegen_error(format!(
                        "array literal element `{v}` is out of range for element type `{}` (valid range {min}..={max})",
                        vty_name(&base)
                    )));
                }
                return Err(codegen_error(format!(
                    "array literal element type mismatch: `{}` vs `{}`",
                    vty_name(&base),
                    vty_name(&TyKind::I64)
                )));
            }
            let t = self.infer(ctx, e)?;
            if t != base && !self.type_compatible(&t, &base, e) {
                return Err(codegen_error(format!(
                    "array literal element type mismatch: `{}` vs `{}`",
                    vty_name(&base),
                    vty_name(&t)
                )));
            }
        }
        Ok(base)
    }

    /// `infer` with one relaxation: a direct `u64`-magnitude
    /// literal infers as `u64` (used where an expected `u64`
    /// payload may legitimately be written bare).
    fn infer_or_u64_literal(&self, ctx: &FnCtx, expr: &Expr) -> Result<TyKind> {
        if matches!(expr, Expr::UInt(_)) {
            return Ok(TyKind::Int {
                signed: false,
                width: 64,
            });
        }
        self.infer(ctx, expr)
    }

    fn compile(mut self) -> Result<Vec<u8>> {
        // Entry: capture the OS argc/argv pair from the initial
        // stack (`[rsp]` = argc, `[rsp+8]` = argv[0] pointer)
        // before anything can clobber it, mmap the bump arena,
        // park the pair in the arena's first 16 bytes for
        // `argv_len`/`argv_get`, then call main and exit with its
        // return value (low 8 bits by OS convention). The capture
        // registers R13/R14 survive the mmap syscall (syscall
        // clobbers only RAX/RCX/R11).
        self.asm.label(ENTRY_LABEL);
        self.asm.mov_r64_load(R13, RSP, 0); // argc
        self.asm.lea_r64_mem(R14, RSP, 8); // &argv[0]
        self.asm.mov_r64_imm(RAX, 9); // SYS_mmap
        self.asm.mov_r64_imm(RDI, 0);
        self.asm.mov_r64_imm(RSI, ARENA_SIZE);
        self.asm.mov_r64_imm(RDX, 3); // PROT_READ|PROT_WRITE
        self.asm.mov_r64_imm(R10, 0x22); // MAP_PRIVATE|MAP_ANONYMOUS
        self.asm.mov_r64_imm(R8, -1);
        self.asm.mov_r64_imm(R9, 0);
        self.asm.syscall();
        self.asm.mov_r64_imm(R10, -4095);
        self.asm.cmp_r64_r64(RAX, R10);
        self.asm.jcc(CC_AE, TRAP_LABEL); // mmap error range -> trap
        self.asm.mov_r64_store(RAX, 0, R13); // argc at arena base +0
        self.asm.mov_r64_store(RAX, 8, R14); // argv ptr at arena base +8
        self.asm.mov_r64_r64(RBX, RAX); // bump cursor (past reserved pair)
        self.asm.add_r64_imm(RBX, 16);
        self.asm.mov_r64_r64(R12, RAX);
        self.asm.add_r64_imm(R12, ARENA_SIZE); // arena end
        self.asm.call("main");
        // Result-returning main: Ok(payload) -> exit with payload
        // (i64/Bool/Unit only, validated); Err(..) (any nonzero
        // tag) -> exit 1, mirroring the Python codegen.
        let main_ret = self
            .prog
            .fns
            .iter()
            .find(|f| f.name == "main")
            .and_then(|f| ret_ty_kind(&f.ret, "main", &self.struct_names, &self.enum_names).ok());
        if matches!(main_ret, Some(TyKind::Result(_, _))) {
            self.asm.mov_r64_load(RCX, RAX, 0); // tag
            self.asm.cmp_r64_imm(RCX, 0);
            self.asm.jcc(CC_NE, MAIN_ERR_LABEL);
            self.asm.mov_r64_load(RAX, RAX, 8); // Ok payload
        }
        self.asm.mov_r64_r64(RDI, RAX);
        self.asm.mov_r64_imm(RAX, 60); // SYS_exit
        self.asm.syscall();
        // `main` returned `Err(..)`: exit 1 (Python codegen parity;
        // distinct from the 101 trap stub below).
        self.asm.label(MAIN_ERR_LABEL);
        self.asm.mov_r64_imm(RDI, 1);
        self.asm.mov_r64_imm(RAX, 60); // SYS_exit
        self.asm.syscall();
        // Trap stub: checked-arithmetic / bounds / IO failures exit
        // 101 (oracle trap discipline).
        self.asm.label(TRAP_LABEL);
        self.asm.mov_r64_imm(RDI, 101);
        self.asm.mov_r64_imm(RAX, 60);
        self.asm.syscall();
        for f in &self.prog.fns {
            let f = f.clone();
            self.gen_function(&f)?;
        }
        self.asm.finish()
    }

    /// Inline bump allocation. Entry: RAX = requested bytes.
    /// Exit: RAX = aligned pointer; RBX advanced. Clobbers
    /// RAX/R10/R11/RBX; stack untouched; traps 101 on negative
    /// size or arena exhaustion. R8/R9/R13-R15 preserved.
    fn gen_bump_alloc_inplace(&mut self) {
        self.asm.test_r64_r64(RAX, RAX);
        self.asm.jcc(CC_S, TRAP_LABEL); // negative size
        self.asm.mov_r64_r64(R10, RAX);
        self.asm.add_r64_imm(R10, 7);
        self.asm.and_r64_imm(R10, -8);
        self.asm.mov_r64_r64(RAX, RBX);
        self.asm.mov_r64_r64(R11, RBX);
        self.asm.add_r64_r64(R11, R10);
        self.asm.cmp_r64_r64(R11, R12);
        self.asm.jcc(CC_A, TRAP_LABEL); // past arena end
        self.asm.mov_r64_r64(RBX, R11);
    }

    /// RAX = arena base. The base is `R12 - ARENA_SIZE` because
    /// R12 (arena end) is invariant for the whole process; the
    /// first 16 arena bytes hold the entry argc/argv pair (see
    /// `compile`). Clobbers `dst` only (not R12).
    fn emit_arena_base(&mut self, dst: u8) {
        self.asm.mov_r64_r64(dst, R12);
        self.asm.sub_r64_imm(dst, ARENA_SIZE);
    }

    /// Load the OS argc (`[base+0]`) into `dst`.
    fn emit_load_argc(&mut self, dst: u8) {
        self.emit_arena_base(dst);
        self.asm.mov_r64_load(dst, dst, 0);
    }

    /// Write-all loop. Entry: R15 = cursor, R8 = remaining bytes.
    /// `fd_reg == None` writes to stdout (fd 1); `Some(r)` writes to
    /// fd held in register `r`. Clobbers RAX/RDI/RSI/RDX/RCX/R11
    /// plus R15/R8. Traps 101 on write error / zero progress.
    fn emit_write_all(&mut self, fd_reg: Option<u8>) {
        let l_top = self.new_label("__s0_L");
        let l_done = self.new_label("__s0_L");
        self.asm.label(&l_top);
        self.asm.test_r64_r64(R8, R8);
        self.asm.jcc(CC_E, &l_done);
        self.asm.mov_r64_imm(RAX, 1); // SYS_write
        match fd_reg {
            Some(r) => self.asm.mov_r64_r64(RDI, r),
            None => self.asm.mov_r64_imm(RDI, 1),
        }
        self.asm.mov_r64_r64(RSI, R15);
        self.asm.mov_r64_r64(RDX, R8);
        self.asm.syscall();
        self.asm.test_r64_r64(RAX, RAX);
        self.asm.jcc(CC_LE, TRAP_LABEL); // error or no progress
        self.asm.add_r64_r64(R15, RAX);
        self.asm.sub_r64_r64(R8, RAX);
        self.asm.jmp(&l_top);
        self.asm.label(&l_done);
    }

    fn gen_function(&mut self, f: &FnDecl) -> Result<()> {
        // +1 slot: the hidden fn-boundary exit seal (`ret_slot`).
        let total_slots = (f.params.len() + count_lets_block(&f.body) + 1) as i32;
        let frame = (total_slots * 8 + 32 + 15) / 16 * 16;
        let ret_ty = ret_ty_kind(&f.ret, &f.name, &self.struct_names, &self.enum_names)?;
        let mut ctx = FnCtx {
            name: f.name.clone(),
            vars: Vec::new(),
            next_slot: f.params.len() as i32 * 8 + 8,
            scratch_end: total_slots * 8,
            ret_label: format!("__s0_ret_{}", f.name),
            ret_ty,
            ret_slot: f.params.len() as i32 * 8 + 8,
            loops: Vec::new(),
            defer_frames: Vec::new(),
        };
        for (i, p) in f.params.iter().enumerate() {
            let pty = resolve_ty(&p.ty, &self.struct_names, &self.enum_names, "parameter")?;
            ctx.vars.push((
                p.name.clone(),
                VarInfo {
                    slot: (i as i32 + 1) * 8,
                    ty: pty,
                    mutable: true,
                },
            ));
        }
        self.asm.label(&f.name);
        self.asm.push_r64(RBP);
        self.asm.mov_r64_r64(RBP, RSP);
        if frame != 0 {
            self.asm.sub_r64_imm(RSP, frame as i64);
        }
        for i in 0..f.params.len() {
            let slot = ctx.vars[i].1.slot;
            self.asm.mov_r64_store(RBP, -slot, ARG_REGS[i]);
        }
        self.gen_block(&mut ctx, &f.body, true)?;
        self.asm.label(&ctx.ret_label.clone());
        self.asm.leave();
        self.asm.ret();
        Ok(())
    }

    fn gen_block(&mut self, ctx: &mut FnCtx, block: &Block, want_tail: bool) -> Result<()> {
        let saved = ctx.vars.len();
        // Every block is a defer frame (SM-R4): defers registered
        // by its direct statements run LIFO on fallthrough below,
        // and on `break`/`continue`/`return`/`fail`/`?` exits via
        // `gen_unwind_defers` at those sites. Traps do NOT run
        // defers in this seed (documented divergence, README).
        ctx.defer_frames.push(Vec::new());
        for stmt in &block.stmts {
            self.gen_stmt(ctx, stmt)?;
        }
        let frame_nonempty = ctx
            .defer_frames
            .last()
            .map(|f| !f.is_empty())
            .unwrap_or(false);
        let depth = ctx.defer_frames.len() - 1;
        match &block.tail {
            Some(tail) => {
                self.gen_expr(ctx, tail)?;
                if frame_nonempty {
                    if want_tail {
                        // Seal the tail value so defer bodies
                        // (which clobber RAX) cannot destroy it.
                        ctx.next_slot += 8;
                        let seal = ctx.next_slot;
                        self.asm.mov_r64_store(RBP, -seal, RAX);
                        self.gen_unwind_defers(ctx, depth)?;
                        self.asm.mov_r64_load(RAX, RBP, -seal);
                    } else {
                        self.gen_unwind_defers(ctx, depth)?;
                    }
                }
            }
            None => {
                if frame_nonempty {
                    self.gen_unwind_defers(ctx, depth)?;
                }
                if want_tail {
                    self.asm.mov_r64_imm(RAX, 0);
                }
            }
        }
        ctx.defer_frames.pop();
        ctx.vars.truncate(saved);
        Ok(())
    }

    /// Emit one registered defer body under its registration-time
    /// name->place snapshot. Slot allocation restarts at the
    /// body's reserved `slot_base`; the caller's cursor is
    /// restored afterwards (each emission site is a distinct
    /// runtime path, so reusing the reserved slots is sound).
    fn gen_defer_body(&mut self, ctx: &mut FnCtx, entry: &DeferEntry) -> Result<()> {
        let saved_vars = std::mem::replace(&mut ctx.vars, entry.vars.clone());
        let saved_slot = ctx.next_slot;
        ctx.next_slot = entry.slot_base;
        let r = match &entry.body {
            DeferBody::Expr(e) => {
                if let Expr::Call { name, args } = e {
                    if name == "print" {
                        // `print` is a statement in this subset;
                        // `defer print(x);` is the idiomatic form.
                        match self.gen_print(ctx, args) {
                            Ok(()) => {
                                self.asm.mov_r64_imm(RAX, 0);
                                Ok(())
                            }
                            Err(e) => Err(e),
                        }
                    } else {
                        self.gen_expr(ctx, e)
                    }
                } else {
                    self.gen_expr(ctx, e)
                }
            }
            DeferBody::Block(b) => self.gen_block(ctx, b, false),
        };
        ctx.vars = saved_vars;
        ctx.next_slot = saved_slot;
        r
    }

    /// Emit defers of frames `target_depth..` innermost-first,
    /// each frame LIFO (the structured-exit unwind of SM-R4,
    /// narrowed: no trap unwinding in this seed).
    fn gen_unwind_defers(&mut self, ctx: &mut FnCtx, target_depth: usize) -> Result<()> {
        let mut entries: Vec<DeferEntry> = Vec::new();
        if target_depth < ctx.defer_frames.len() {
            for frame in ctx.defer_frames[target_depth..].iter().rev() {
                for e in frame.iter().rev() {
                    entries.push(e.clone());
                }
            }
        }
        for e in &entries {
            self.gen_defer_body(ctx, e)?;
        }
        Ok(())
    }

    /// `for name in iterable { body }`: array or explicit-bounds
    /// range iterable, evaluated once (SM-E2). The loop variable
    /// is an immutable, per-iteration-rebound slot of the element
    /// / bound type; `continue` targets the increment. Array
    /// elements are loaded fresh each iteration (mutations
    /// through the cached pointer alias are visible); the cached
    /// header length cannot change through the language.
    fn gen_for(
        &mut self,
        ctx: &mut FnCtx,
        name: &str,
        iterable: &Expr,
        body: &Block,
    ) -> Result<()> {
        if self.struct_names.iter().any(|n| n == name) {
            return Err(codegen_error(format!(
                "for-loop variable `{name}` shadows struct `{name}` (struct-literal syntax would be ambiguous in the S0 subset)"
            )));
        }
        let l_cond = self.new_label("__s0_L");
        let l_inc = self.new_label("__s0_L");
        let l_end = self.new_label("__s0_L");
        match iterable {
            Expr::Range {
                lo,
                hi,
                inclusive,
            } => {
                for bound in [lo.as_ref(), hi.as_ref()] {
                    if let Ok(t) = self.infer(ctx, bound) {
                        if int_parts(&t).is_none() {
                            return Err(codegen_error(format!(
                                "`for` range bound must be an integer in the S0 subset, got `{}`",
                                vty_name(&t)
                            )));
                        }
                    }
                }
                let var_ty = self
                    .resolve_int_operands(ctx, lo, hi)?
                    .unwrap_or(TyKind::I64);
                ctx.next_slot += 8;
                let counter_slot = ctx.next_slot;
                ctx.next_slot += 8;
                let end_slot = ctx.next_slot;
                self.gen_expr(ctx, lo)?;
                self.gen_normalize_int(RAX, &var_ty);
                self.asm.mov_r64_store(RBP, -counter_slot, RAX);
                self.gen_expr(ctx, hi)?;
                self.gen_normalize_int(RAX, &var_ty);
                self.asm.mov_r64_store(RBP, -end_slot, RAX);
                let saved_vars = ctx.vars.len();
                ctx.vars.push((
                    name.to_string(),
                    VarInfo {
                        slot: counter_slot,
                        ty: var_ty.clone(),
                        mutable: false,
                    },
                ));
                self.asm.label(&l_cond);
                self.asm.mov_r64_load(RAX, RBP, -counter_slot);
                self.asm.mov_r64_load(RCX, RBP, -end_slot);
                self.asm.cmp_r64_r64(RAX, RCX);
                let (signed, _) = int_parts(&var_ty).unwrap();
                let cc_end = if signed {
                    if *inclusive {
                        CC_G
                    } else {
                        CC_GE
                    }
                } else if *inclusive {
                    CC_A
                } else {
                    CC_AE
                };
                self.asm.jcc(cc_end, &l_end);
                ctx.loops.push(LoopInfo {
                    break_label: l_end.clone(),
                    continue_label: l_inc.clone(),
                    defer_base: ctx.defer_frames.len(),
                });
                let r = self.gen_block(ctx, body, false);
                ctx.loops.pop();
                ctx.vars.truncate(saved_vars);
                r?;
                self.asm.label(&l_inc);
                if *inclusive {
                    // Terminate at `cur == hi` BEFORE incrementing:
                    // `..=MAX` must finish without computing
                    // `MAX + 1` (which would trap).
                    self.asm.mov_r64_load(RAX, RBP, -counter_slot);
                    self.asm.mov_r64_load(RCX, RBP, -end_slot);
                    self.asm.cmp_r64_r64(RAX, RCX);
                    self.asm.jcc(CC_E, &l_end);
                }
                self.asm.mov_r64_load(RAX, RBP, -counter_slot);
                self.asm.mov_r64_imm(RCX, 1);
                self.gen_alu(BinOp::Add, Some(&var_ty))?;
                self.asm.mov_r64_store(RBP, -counter_slot, RAX);
                self.asm.jmp(&l_cond);
                self.asm.label(&l_end);
                Ok(())
            }
            _ => {
                let it_ty = self.infer(ctx, iterable)?;
                let elem_ty = match &it_ty {
                    TyKind::Array(e) => (**e).clone(),
                    other => {
                        return Err(codegen_error(format!(
                            "`for` iterable must be an Array or an explicit-bounds range in the S0 subset, got `{}` (iteration over `str` directly is outside the subset)",
                            vty_name(other)
                        )))
                    }
                };
                ctx.next_slot += 8;
                let ptr_slot = ctx.next_slot;
                ctx.next_slot += 8;
                let len_slot = ctx.next_slot;
                ctx.next_slot += 8;
                let idx_slot = ctx.next_slot;
                ctx.next_slot += 8;
                let var_slot = ctx.next_slot;
                self.gen_expr(ctx, iterable)?;
                self.asm.mov_r64_store(RBP, -ptr_slot, RAX);
                self.asm.mov_r64_load(RAX, RAX, 0); // cached header len
                self.asm.mov_r64_store(RBP, -len_slot, RAX);
                self.asm.mov_r64_imm(RAX, 0);
                self.asm.mov_r64_store(RBP, -idx_slot, RAX);
                let saved_vars = ctx.vars.len();
                ctx.vars.push((
                    name.to_string(),
                    VarInfo {
                        slot: var_slot,
                        ty: elem_ty,
                        mutable: false,
                    },
                ));
                self.asm.label(&l_cond);
                self.asm.mov_r64_load(RAX, RBP, -idx_slot);
                self.asm.mov_r64_load(RCX, RBP, -len_slot);
                self.asm.cmp_r64_r64(RAX, RCX);
                self.asm.jcc(CC_AE, &l_end);
                // Bindloop var = ptr[8 + 8*idx] (fresh load).
                self.asm.mov_r64_load(RAX, RBP, -ptr_slot);
                self.asm.mov_r64_load(RCX, RBP, -idx_slot);
                self.asm.shl_r64_imm(RCX, 3);
                self.asm.add_r64_r64(RAX, RCX);
                self.asm.mov_r64_load(RAX, RAX, 8);
                self.asm.mov_r64_store(RBP, -var_slot, RAX);
                ctx.loops.push(LoopInfo {
                    break_label: l_end.clone(),
                    continue_label: l_inc.clone(),
                    defer_base: ctx.defer_frames.len(),
                });
                let r = self.gen_block(ctx, body, false);
                ctx.loops.pop();
                ctx.vars.truncate(saved_vars);
                r?;
                self.asm.label(&l_inc);
                self.asm.mov_r64_load(RAX, RBP, -idx_slot);
                self.asm.add_r64_imm(RAX, 1);
                self.asm.mov_r64_store(RBP, -idx_slot, RAX);
                self.asm.jmp(&l_cond);
                self.asm.label(&l_end);
                Ok(())
            }
        }
    }

    fn gen_stmt(&mut self, ctx: &mut FnCtx, stmt: &Stmt) -> Result<()> {
        match stmt {
            Stmt::Let {
                name,
                mutable,
                ty,
                value,
            } => {
                if self.struct_names.contains(name) {
                    return Err(codegen_error(format!(
                        "let `{name}` shadows struct `{name}` (struct-literal syntax would be ambiguous in the S0 subset)"
                    )));
                }
                self.gen_expr(ctx, value)?;
                let vty = match ty {
                    Some(t) => resolve_ty(t, &self.struct_names, &self.enum_names, &format!("let `{name}`"))?,
                    None => self.infer(ctx, value).unwrap_or(TyKind::I64),
                };
                if let Some(t) = ty {
                    if let Ty::Array {
                        len: Some(n),
                        ..
                    } = t
                    {
                        if let Expr::ArrayLit(elems) = value {
                            if elems.len() != *n {
                                return Err(codegen_error(format!(
                                    "array literal has {} element(s) but annotation `Array[_, {n}]` requires {n}",
                                    elems.len()
                                )));
                            }
                        }
                    }
                }
                if ty.is_some() {
                    self.check_int_value(ctx, &vty, value, "let annotation value")?;
                } else if matches!(value, Expr::UInt(_))
                    || matches!(value, Expr::ArrayLit(elems) if elems.iter().any(|e| matches!(e, Expr::UInt(_))))
                {
                    return Err(codegen_error(format!(
                        "integer literal exceeds `i64::MAX` in unannotated `let` in fn `{}`() (unconstrained literals default to `i64`; annotate the binding `u64`)",
                        ctx.name
                    )));
                }
                if ty.is_some() && !matches!(value, Expr::ArrayLit(e) if e.is_empty()) {
                    if let Ok(inf) = self.infer(ctx, value) {
                        if !self.type_compatible(&inf, &vty, value) {
                            return Err(codegen_error(format!(
                                "let `{name}` annotation `{}` does not match value type `{}` in fn `{}`()",
                                vty_name(&vty),
                                vty_name(&inf),
                                ctx.name
                            )));
                        }
                    }
                }
                self.gen_normalize_int(RAX, &vty);
                ctx.next_slot += 8;
                let slot = ctx.next_slot;
                self.asm.mov_r64_store(RBP, -slot, RAX);
                ctx.vars.push((
                    name.clone(),
                    VarInfo {
                        slot,
                        ty: vty,
                        mutable: *mutable,
                    },
                ));
                Ok(())
            }
            Stmt::Assign { place, op, value } => self.gen_assign(ctx, place, *op, value),
            Stmt::Return(value) => {
                match value {
                    Some(e) => {
                        self.gen_expr(ctx, e)?;
                        self.check_int_value(ctx, &ctx.ret_ty.clone(), e, "return value")?;
                        if let Ok(t) = self.infer(ctx, e) {
                            if !self.type_compatible(&t, &ctx.ret_ty, e) {
                                return Err(codegen_error(format!(
                                    "return value type `{}` does not match fn `{}`() return type `{}`",
                                    vty_name(&t),
                                    ctx.name,
                                    vty_name(&ctx.ret_ty)
                                )));
                            }
                        }
                        let ret_ty = ctx.ret_ty.clone();
                        self.gen_normalize_int(RAX, &ret_ty);
                    }
                    None => {
                        if ctx.ret_ty != TyKind::Unit {
                            // Runtime value is 0; kept permissive for
                            // bare `return;` in typed fns only where
                            // the oracle tolerates it. Typed fns
                            // should return a value; documented.
                        }
                        self.asm.mov_r64_imm(RAX, 0);
                    }
                }
                // Seal the exit value across defer execution:
                // defers see (and may mutate) the locals, but the
                // returned value is the one computed above.
                self.asm.mov_r64_store(RBP, -ctx.ret_slot, RAX);
                self.gen_unwind_defers(ctx, 0)?;
                self.asm.mov_r64_load(RAX, RBP, -ctx.ret_slot);
                let ret = ctx.ret_label.clone();
                self.asm.jmp(&ret);
                Ok(())
            }
            Stmt::While { cond, body } => {
                let l_cond = self.new_label("__s0_L");
                let l_end = self.new_label("__s0_L");
                self.asm.label(&l_cond);
                self.gen_expr(ctx, cond)?;
                self.asm.test_r64_r64(RAX, RAX);
                self.asm.jcc(CC_E, &l_end);
                ctx.loops.push(LoopInfo {
                    break_label: l_end.clone(),
                    continue_label: l_cond.clone(),
                    defer_base: ctx.defer_frames.len(),
                });
                self.gen_block(ctx, body, false)?;
                ctx.loops.pop();
                self.asm.jmp(&l_cond);
                self.asm.label(&l_end);
                Ok(())
            }
            Stmt::Break => match ctx.loops.last().cloned() {
                Some(info) => {
                    // Iteration-frame defers run before the jump.
                    self.gen_unwind_defers(ctx, info.defer_base)?;
                    self.asm.jmp(&info.break_label);
                    Ok(())
                }
                None => Err(codegen_error("`break` outside a loop")),
            },
            Stmt::Continue => match ctx.loops.last().cloned() {
                Some(info) => {
                    self.gen_unwind_defers(ctx, info.defer_base)?;
                    self.asm.jmp(&info.continue_label);
                    Ok(())
                }
                None => Err(codegen_error("`continue` outside a loop")),
            },
            Stmt::For {
                name,
                iterable,
                body,
            } => self.gen_for(ctx, name, iterable, body),
            Stmt::Defer(body) => {
                validate_defer_body(body)?;
                let n_slots = match body {
                    DeferBody::Expr(e) => count_lets_expr(e),
                    DeferBody::Block(b) => count_lets_block(b),
                } as i32;
                let slot_base = ctx.next_slot;
                ctx.next_slot += n_slots * 8;
                let frame = ctx.defer_frames.last_mut().ok_or_else(|| {
                    codegen_error("internal: `defer` outside any block frame")
                })?;
                frame.push(DeferEntry {
                    body: body.clone(),
                    vars: ctx.vars.clone(),
                    slot_base,
                });
                Ok(())
            }
            Stmt::ExprStmt(expr) => {
                if let Expr::Call { name, args } = expr {
                    if name == "print" {
                        return self.gen_print(ctx, args);
                    }
                }
                self.gen_expr(ctx, expr)
            }
        }
    }

    fn gen_assign(
        &mut self,
        ctx: &mut FnCtx,
        place: &Expr,
        op: Option<BinOp>,
        value: &Expr,
    ) -> Result<()> {
        match place {
            Expr::Var(name) => {
                let info = lookup(ctx, name)?.clone();
                if !info.mutable {
                    return Err(codegen_error(format!(
                        "cannot assign to immutable let `{name}` in fn `{}`() (declare it `let mut`)",
                        ctx.name
                    )));
                }
                if matches!(info.ty, TyKind::Char | TyKind::Bytes) {
                    if op.is_some() {
                        return Err(codegen_error(format!(
                            "compound assignment on `{}` value `{name}` is not supported in the S0 subset (char/Bytes have no arithmetic/concat here)",
                            vty_name(&info.ty)
                        )));
                    }
                    if let Ok(t) = self.infer(ctx, value) {
                        if t != info.ty && !self.expr_is_never(value) {
                            return Err(codegen_error(format!(
                                "assignment value has type `{}` but `{name}` has type `{}` in fn `{}`() (char/Bytes are distinct types; no implicit conversion)",
                                vty_name(&t),
                                vty_name(&info.ty),
                                ctx.name
                            )));
                        }
                    }
                }
                self.check_int_value(ctx, &info.ty, value, "assignment value")?;
                match op {
                    None => {
                        self.gen_expr(ctx, value)?;
                        self.gen_normalize_int(RAX, &info.ty);
                    }
                    Some(binop) => {
                        self.asm.mov_r64_load(RAX, RBP, -info.slot);
                        self.asm.push_r64(RAX);
                        self.gen_expr(ctx, value)?;
                        self.asm.mov_r64_r64(RCX, RAX);
                        self.asm.pop_r64(RAX);
                        self.gen_alu(binop, Some(&info.ty))?;
                    }
                }
                self.asm.mov_r64_store(RBP, -info.slot, RAX);
                Ok(())
            }
            Expr::Field { base, name } => {
                let root = place_root(place).ok_or_else(|| {
                    codegen_error("field assignment place must root at a local variable in the S0 subset")
                })?;
                let rinfo = lookup(ctx, &root)?.clone();
                if !rinfo.mutable {
                    return Err(codegen_error(format!(
                        "cannot assign through immutable let `{root}` in fn `{}`() (declare it `let mut`)",
                        ctx.name
                    )));
                }
                let bty = self.infer(ctx, base)?;
                let sname = match &bty {
                    TyKind::Struct(n) => n.clone(),
                    other => {
                        return Err(codegen_error(format!(
                            "field assignment `.{name}` on non-struct type `{}`",
                            vty_name(other)
                        )))
                    }
                };
                let (off, fty) = self.field_offset(&sname, name)?;
                if matches!(fty, TyKind::Char | TyKind::Bytes) {
                    if op.is_some() {
                        return Err(codegen_error(format!(
                            "compound assignment on `{}` field `.{name}` is not supported in the S0 subset",
                            vty_name(&fty)
                        )));
                    }
                    if let Ok(t) = self.infer(ctx, value) {
                        if t != fty && !self.expr_is_never(value) {
                            return Err(codegen_error(format!(
                                "field assignment value has type `{}` but field `.{name}` has type `{}` in fn `{}`() (char/Bytes are distinct types)",
                                vty_name(&t),
                                vty_name(&fty),
                                ctx.name
                            )));
                        }
                    }
                }
                self.check_int_value(ctx, &fty, value, "field assignment value")?;
                match op {
                    None => {
                        self.gen_expr(ctx, base)?;
                        self.asm.push_r64(RAX);
                        self.gen_expr(ctx, value)?;
                        self.gen_normalize_int(RAX, &fty);
                        self.asm.pop_r64(RCX);
                        self.asm.mov_r64_store(RCX, off, RAX);
                    }
                    Some(binop) => {
                        // Stack: [rsp]=current, [+8]=base ptr.
                        self.gen_expr(ctx, base)?;
                        self.asm.push_r64(RAX);
                        self.asm.mov_r64_load(RAX, RAX, off);
                        self.asm.push_r64(RAX);
                        self.gen_expr(ctx, value)?;
                        self.asm.mov_r64_r64(RCX, RAX);
                        self.asm.pop_r64(RAX); // current
                        self.gen_alu(binop, Some(&fty))?;
                        self.asm.pop_r64(RCX); // base
                        self.asm.mov_r64_store(RCX, off, RAX);
                    }
                }
                Ok(())
            }
            Expr::Index { base, index } => {
                let root = place_root(place).ok_or_else(|| {
                    codegen_error("index assignment place must root at a local variable in the S0 subset")
                })?;
                let rinfo = lookup(ctx, &root)?.clone();
                if !rinfo.mutable {
                    return Err(codegen_error(format!(
                        "cannot assign through immutable let `{root}` in fn `{}`() (declare it `let mut`)",
                        ctx.name
                    )));
                }
                let bty = self.infer(ctx, base)?;
                let elem_ty = match &bty {
                    TyKind::Array(e) => (**e).clone(),
                    _ => TyKind::I64,
                };
                match &bty {
                    TyKind::Array(_) => {}
                    TyKind::Str => {
                        return Err(codegen_error(
                            "cannot assign to a string index in the S0 subset (str values are immutable; build a new string)",
                        ))
                    }
                    TyKind::Bytes => {
                        return Err(codegen_error(
                            "cannot assign to a Bytes index in the S0 subset (Bytes mutation is outside this seed; build a new Bytes value)",
                        ))
                    }
                    other => {
                        return Err(codegen_error(format!(
                            "index assignment on non-array type `{}`",
                            vty_name(other)
                        )))
                    }
                }
                self.check_int_value(ctx, &elem_ty, value, "index assignment value")?;
                match op {
                    None => {
                        // Stack: [rsp]=value, [+8]=idx, [+16]=base.
                        self.gen_expr(ctx, base)?;
                        self.asm.push_r64(RAX);
                        self.gen_expr(ctx, index)?;
                        self.asm.push_r64(RAX);
                        self.gen_expr(ctx, value)?;
                        self.gen_normalize_int(RAX, &elem_ty);
                        self.asm.push_r64(RAX);
                        self.asm.mov_r64_load(RCX, RSP, 8); // idx
                        self.asm.mov_r64_load(R10, RSP, 16); // base
                        self.asm.mov_r64_load(R11, R10, 0); // len
                        self.asm.cmp_r64_r64(RCX, R11);
                        self.asm.jcc(CC_AE, TRAP_LABEL);
                        self.asm.mov_r64_r64(RDX, RCX);
                        self.asm.shl_r64_imm(RDX, 3);
                        self.asm.add_r64_r64(R10, RDX);
                        self.asm.add_r64_imm(R10, 8);
                        self.asm.pop_r64(RAX); // value
                        self.asm.mov_r64_store(R10, 0, RAX);
                        self.asm.add_r64_imm(RSP, 16);
                    }
                    Some(binop) => {
                        // Stack after addr/current pushes:
                        // current, addr, idx, base.
                        self.gen_expr(ctx, base)?;
                        self.asm.push_r64(RAX);
                        self.gen_expr(ctx, index)?;
                        self.asm.push_r64(RAX);
                        self.asm.mov_r64_load(RCX, RSP, 0); // idx
                        self.asm.mov_r64_load(R10, RSP, 8); // base
                        self.asm.mov_r64_load(R11, R10, 0); // len
                        self.asm.cmp_r64_r64(RCX, R11);
                        self.asm.jcc(CC_AE, TRAP_LABEL);
                        self.asm.mov_r64_r64(RDX, RCX);
                        self.asm.shl_r64_imm(RDX, 3);
                        self.asm.add_r64_r64(R10, RDX);
                        self.asm.add_r64_imm(R10, 8); // elem addr in R10
                        self.asm.push_r64(R10); // addr
                        self.asm.mov_r64_load(RAX, R10, 0); // current
                        self.asm.push_r64(RAX); // current
                        self.gen_expr(ctx, value)?;
                        self.asm.mov_r64_r64(RCX, RAX);
                        self.asm.pop_r64(RAX); // current
                        self.gen_alu(binop, Some(&elem_ty))?;
                        self.asm.pop_r64(R10); // addr
                        self.asm.mov_r64_store(R10, 0, RAX);
                        self.asm.add_r64_imm(RSP, 16);
                    }
                }
                Ok(())
            }
            Expr::Slice { .. } => Err(codegen_error(
                "cannot assign to a slice in the S0 subset (slices are fresh copies)",
            )),
            _ => Err(codegen_error(
                "assignment place must be a variable, struct field, or array index in the S0 subset",
            )),
        }
    }

    fn gen_expr(&mut self, ctx: &mut FnCtx, expr: &Expr) -> Result<()> {
        match expr {
            Expr::Int(v) => {
                self.asm.mov_r64_imm(RAX, *v);
                Ok(())
            }
            // Literals in `(i64::MAX, u64::MAX]` load their exact
            // 64-bit pattern. Typing sites (annotated lets, args,
            // returns, conversions, binary resolution above in
            // `infer`/`gen_binary`) ensure such a literal only
            // reaches here in a `u64` position; bare positions are
            // rejected there, never silently truncated to `i64`.
            Expr::UInt(v) => {
                self.asm.mov_r64_imm(RAX, *v as i64);
                Ok(())
            }
            Expr::Bool(b) => {
                self.asm.mov_r64_imm(RAX, if *b { 1 } else { 0 });
                Ok(())
            }
            Expr::Str(s) => {
                // Read-only literal: [len][bytes][NUL] in data.
                let mut payload = (s.len() as u64).to_le_bytes().to_vec();
                payload.extend_from_slice(s.as_bytes());
                payload.push(0);
                let label = self.new_label("__s0_data");
                self.asm.data_label(&label, &payload);
                self.asm.lea_r64_label(RAX, &label);
                Ok(())
            }
            Expr::Char(c) => {
                // One scalar: codepoint in the 8-byte slot (TX-CHAR).
                self.asm.mov_r64_imm(RAX, *c as i64);
                Ok(())
            }
            Expr::Bytes(bytes) => {
                // Same [len][bytes][NUL] layout as a str literal,
                // but a distinct Bytes value (TX-OWN).
                let mut payload = (bytes.len() as u64).to_le_bytes().to_vec();
                payload.extend_from_slice(bytes);
                payload.push(0);
                let label = self.new_label("__s0_data");
                self.asm.data_label(&label, &payload);
                self.asm.lea_r64_label(RAX, &label);
                Ok(())
            }
            Expr::Interp(parts) => self.gen_interp(ctx, parts),
            Expr::Unit => {
                self.asm.mov_r64_imm(RAX, 0);
                Ok(())
            }
            Expr::Fail(inner) => self.gen_fail(ctx, inner),
            Expr::Try(inner) => self.gen_try(ctx, inner),
            Expr::Range { .. } => Err(codegen_error(
                "range expressions are only valid as a `for` iterable in the S0 subset",
            )),
            Expr::Ctor { name, args } => self.gen_ctor(ctx, name, args),
            Expr::Match { scrutinee, arms } => self.gen_match(ctx, scrutinee, arms),
            Expr::Var(name) => {
                match lookup(ctx, name) {
                    Ok(info) => {
                        let slot = info.slot;
                        self.asm.mov_r64_load(RAX, RBP, -slot);
                        Ok(())
                    }
                    Err(e) => {
                        if name == "None" {
                            // Bare builtin `None` (a bound variable named
                            // `None` would have matched lookup above).
                            self.emit_enum_record(1, 1, &[]);
                            Ok(())
                        } else {
                            Err(e)
                        }
                    }
                }
            }
            Expr::Field { base, name } => {
                let bty = self.infer(ctx, base)?;
                let sname = match &bty {
                    TyKind::Struct(n) => n.clone(),
                    other => {
                        return Err(codegen_error(format!(
                            "field access `.{name}` on non-struct type `{}`",
                            vty_name(other)
                        )))
                    }
                };
                let (off, _) = self.field_offset(&sname, name)?;
                self.gen_expr(ctx, base)?;
                self.asm.mov_r64_load(RAX, RAX, off);
                Ok(())
            }
            Expr::Index { base, index } => self.gen_index(ctx, base, index),
            Expr::Slice { base, lo, hi } => self.gen_slice(ctx, base, lo.as_deref(), hi.as_deref()),
            Expr::ArrayLit(elems) => self.gen_array_lit(ctx, elems),
            Expr::StructLit { name, fields } => self.gen_struct_lit(ctx, name, fields),
            Expr::Unary {
                op: UnaryOp::Neg,
                expr,
            } => {
                // Negation is checked in the operand's own width:
                // signed `MIN_w` traps; unsigned negation traps
                // for every nonzero operand (`u64` has no range
                // check, so test zero explicitly).
                let operand_ty = if literal_int_value(expr).is_some() {
                    // Literal operand defaults to `i64` for the
                    // negation itself (`infer` range-checks it);
                    // a `u64` magnitude is rejected by `infer`.
                    let _ = self.infer(ctx, expr)?;
                    TyKind::I64
                } else {
                    match self.infer(ctx, expr) {
                        Ok(t) if int_parts(&t).is_some() => t,
                        Ok(t) => {
                            return Err(codegen_error(format!(
                                "unary `-` requires an integer operand in the S0 subset, got `{}`",
                                vty_name(&t)
                            )))
                        }
                        Err(_) => TyKind::I64,
                    }
                };
                self.gen_expr(ctx, expr)?;
                let (signed, width) = int_parts(&operand_ty).unwrap();
                if !signed && width == 64 {
                    self.asm.test_r64_r64(RAX, RAX);
                    self.asm.jcc(CC_NE, TRAP_LABEL);
                    Ok(())
                } else {
                    self.asm.neg_r64(RAX);
                    if signed && width == 64 {
                        self.asm.jcc(CC_O, TRAP_LABEL); // -(i64::MIN)
                    } else {
                        self.gen_range_check_int(RAX, &operand_ty);
                        self.gen_normalize_int(RAX, &operand_ty);
                    }
                    Ok(())
                }
            }
            Expr::Unary {
                op: UnaryOp::Not,
                expr,
            } => {
                // Rejects `!` on str/char/Bytes/aggregates.
                let ot = self.infer(ctx, expr)?;
                if matches!(ot, TyKind::Str | TyKind::Char | TyKind::Bytes | TyKind::Array(_) | TyKind::Struct(_) | TyKind::Enum(_) | TyKind::Option(_) | TyKind::Result(_, _) | TyKind::ArgvError) {
                    return Err(codegen_error(format!(
                        "unary `!` requires an i64/Bool operand in the S0 subset, got `{}`",
                        vty_name(&ot)
                    )));
                }
                self.gen_expr(ctx, expr)?;
                let l_false = self.new_label("__s0_L");
                let l_end = self.new_label("__s0_L");
                self.asm.test_r64_r64(RAX, RAX);
                self.asm.jcc(CC_NE, &l_false);
                self.asm.mov_r64_imm(RAX, 1);
                self.asm.jmp(&l_end);
                self.asm.label(&l_false);
                self.asm.mov_r64_imm(RAX, 0);
                self.asm.label(&l_end);
                Ok(())
            }
            Expr::Binary { op, left, right } => self.gen_binary(ctx, *op, left, right),
            Expr::Call { name, args } => self.gen_call(ctx, name, args),
            Expr::If { cond, then, els } => {
                self.gen_expr(ctx, cond)?;
                let l_else = self.new_label("__s0_L");
                let l_end = self.new_label("__s0_L");
                self.asm.test_r64_r64(RAX, RAX);
                self.asm.jcc(CC_E, &l_else);
                self.gen_block(ctx, then, true)?;
                self.asm.jmp(&l_end);
                self.asm.label(&l_else);
                match els {
                    None => self.asm.mov_r64_imm(RAX, 0),
                    Some(Else::Block(b)) => self.gen_block(ctx, b, true)?,
                    Some(Else::If(e)) => self.gen_expr(ctx, e)?,
                }
                self.asm.label(&l_end);
                Ok(())
            }
            Expr::Block(b) => self.gen_block(ctx, b, true),
        }
    }

    fn gen_index(&mut self, ctx: &mut FnCtx, base: &Expr, index: &Expr) -> Result<()> {
        let bty = self.infer(ctx, base)?;
        let is_str = match &bty {
            // str (legacy byte value) and Bytes (u8) share the
            // packed-byte load; only the inferred result type differs.
            TyKind::Str | TyKind::Bytes => true,
            TyKind::Array(_) => false,
            other => {
                return Err(codegen_error(format!(
                    "indexing non-indexable type `{}` in the S0 subset (expected str/Bytes/Array)",
                    vty_name(other)
                )))
            }
        };
        self.gen_expr(ctx, base)?;
        self.asm.push_r64(RAX);
        self.gen_expr(ctx, index)?;
        self.asm.mov_r64_r64(RCX, RAX); // idx
        self.asm.pop_r64(RAX); // base
        self.asm.mov_r64_load(RDX, RAX, 0); // len
        self.asm.cmp_r64_r64(RCX, RDX);
        self.asm.jcc(CC_AE, TRAP_LABEL); // idx-unsigned >= len (incl. negative)
        if is_str {
            self.asm.mov_r64_r64(RDX, RAX);
            self.asm.add_r64_r64(RDX, RCX);
            self.asm.add_r64_imm(RDX, 8);
            self.asm.movzx_r64_load_byte(RAX, RDX, 0);
        } else {
            self.asm.mov_r64_r64(RDX, RCX);
            self.asm.shl_r64_imm(RDX, 3);
            self.asm.add_r64_r64(RDX, RAX);
            self.asm.mov_r64_load(RAX, RDX, 8);
        }
        Ok(())
    }

    fn gen_slice(
        &mut self,
        ctx: &mut FnCtx,
        base: &Expr,
        lo: Option<&Expr>,
        hi: Option<&Expr>,
    ) -> Result<()> {
        let bty = self.infer(ctx, base)?;
        // str slices check scalar boundaries; Bytes slices may
        // split anywhere (TX-SLICE). The copy machinery is shared.
        let (is_str, check_boundary) = match &bty {
            TyKind::Str => (true, true),
            TyKind::Bytes => (true, false),
            TyKind::Array(_) => (false, false),
            other => {
                return Err(codegen_error(format!(
                    "slicing non-sliceable type `{}` in the S0 subset (expected str/Bytes/Array)",
                    vty_name(other)
                )))
            }
        };
        // Stack after evals: [rsp]=hi, [+8]=lo, [+16]=base.
        self.gen_expr(ctx, base)?;
        self.asm.push_r64(RAX);
        match lo {
            Some(e) => self.gen_expr(ctx, e)?,
            None => self.asm.mov_r64_imm(RAX, 0),
        }
        self.asm.push_r64(RAX);
        match hi {
            Some(e) => self.gen_expr(ctx, e)?,
            None => {
                // Stack here: [rsp]=lo, [+8]=base (hi not pushed yet).
                self.asm.mov_r64_load(RAX, RSP, 8); // base
                self.asm.mov_r64_load(RAX, RAX, 0); // len
            }
        }
        self.asm.push_r64(RAX);
        // Bounds: lo <= hi <= len (unsigned; negatives trap).
        self.asm.mov_r64_load(R10, RSP, 16); // base
        self.asm.mov_r64_load(R11, R10, 0); // len
        self.asm.mov_r64_load(RCX, RSP, 0); // hi
        self.asm.cmp_r64_r64(RCX, R11);
        self.asm.jcc(CC_A, TRAP_LABEL);
        self.asm.mov_r64_load(RDX, RSP, 8); // lo
        self.asm.cmp_r64_r64(RDX, R11);
        self.asm.jcc(CC_A, TRAP_LABEL);
        self.asm.cmp_r64_r64(RDX, RCX);
        self.asm.jcc(CC_A, TRAP_LABEL); // lo > hi
        self.asm.mov_r64_r64(R8, RCX);
        self.asm.sub_r64_r64(R8, RDX); // total (preserved by alloc)
        if check_boundary {
            // Scalar-boundary check for lo and hi (skip pos == len):
            // byte at pos must not be a UTF-8 continuation (10xxxxxx).
            for pos_off in [8i32, 0i32] {
                let l_ok = self.new_label("__s0_L");
                self.asm.mov_r64_load(R9, RSP, pos_off); // pos
                self.asm.cmp_r64_r64(R9, R11);
                self.asm.jcc(CC_E, &l_ok);
                self.asm.mov_r64_r64(RDX, R10);
                self.asm.add_r64_r64(RDX, R9);
                self.asm.add_r64_imm(RDX, 8);
                self.asm.movzx_r64_load_byte(R9, RDX, 0);
                self.asm.and_r64_imm(R9, 192);
                self.asm.cmp_r64_imm(R9, 128);
                self.asm.jcc(CC_E, TRAP_LABEL);
                self.asm.label(&l_ok);
            }
        }
        // Alloc result buffer.
        self.asm.mov_r64_r64(RAX, R8);
        if is_str {
            self.asm.add_r64_imm(RAX, 9);
        } else {
            self.asm.shl_r64_imm(RAX, 3);
            self.asm.add_r64_imm(RAX, 8);
        }
        self.gen_bump_alloc_inplace();
        self.asm.mov_r64_r64(R14, RAX); // result buf
        self.asm.mov_r64_store(R14, 0, R8); // header = total
        // Copy loop setup.
        self.asm.mov_r64_load(R15, RSP, 16); // base
        self.asm.mov_r64_load(R9, RSP, 8); // lo
        if is_str {
            self.asm.add_r64_r64(R15, R9);
            self.asm.add_r64_imm(R15, 8);
        } else {
            self.asm.shl_r64_imm(R9, 3);
            self.asm.add_r64_r64(R15, R9);
            self.asm.add_r64_imm(R15, 8);
        }
        self.asm.mov_r64_r64(R13, R14);
        self.asm.add_r64_imm(R13, 8); // dst cursor
        self.asm.mov_r64_r64(R10, R8); // remaining
        let l_top = self.new_label("__s0_L");
        let l_done = self.new_label("__s0_L");
        self.asm.label(&l_top);
        self.asm.test_r64_r64(R10, R10);
        self.asm.jcc(CC_E, &l_done);
        if is_str {
            self.asm.movzx_r64_load_byte(RAX, R15, 0);
            self.asm.store_byte_r64(R13, RAX);
            self.asm.inc_r64(R15);
            self.asm.inc_r64(R13);
        } else {
            self.asm.mov_r64_load(RAX, R15, 0);
            self.asm.mov_r64_store(R13, 0, RAX);
            self.asm.add_r64_imm(R15, 8);
            self.asm.add_r64_imm(R13, 8);
        }
        self.asm.dec_r64(R10);
        self.asm.jmp(&l_top);
        self.asm.label(&l_done);
        if is_str {
            self.asm.store_byte_imm(R13, 0);
        }
        self.asm.add_r64_imm(RSP, 24);
        self.asm.mov_r64_r64(RAX, R14);
        Ok(())
    }

    fn gen_array_lit(&mut self, ctx: &mut FnCtx, elems: &[Expr]) -> Result<()> {
        let elem_ty = if elems.is_empty() {
            TyKind::I64
        } else {
            self.array_elem_ty(ctx, elems)?
        };
        for e in elems {
            self.gen_expr(ctx, e)?;
            self.gen_normalize_int(RAX, &elem_ty);
            self.asm.push_r64(RAX);
        }
        self.asm.mov_r64_imm(RAX, 8 + 8 * elems.len() as i64);
        self.gen_bump_alloc_inplace();
        self.asm.mov_r64_r64(R10, RAX); // buf
        self.asm.mov_r64_imm(RCX, elems.len() as i64);
        self.asm.mov_r64_store(R10, 0, RCX); // header
        for i in (0..elems.len()).rev() {
            self.asm.pop_r64(RCX);
            self.asm.mov_r64_store(R10, 8 + 8 * i as i32, RCX);
        }
        self.asm.mov_r64_r64(RAX, R10);
        Ok(())
    }

    fn gen_struct_lit(
        &mut self,
        ctx: &mut FnCtx,
        name: &str,
        fields: &[(String, Expr)],
    ) -> Result<()> {
        let declared = self
            .structs
            .iter()
            .find(|(n, _)| n == bare_item_name(name))
            .map(|(_, f)| f.clone())
            .ok_or_else(|| {
                codegen_error(format!("unknown struct `{name}` in the S0 subset"))
            })?;
        // Validate exact field set (all declared, none unknown/dup).
        let mut offsets: Vec<i32> = Vec::new();
        for (fname, _) in fields {
            let pos = declared
                .iter()
                .position(|(n, _)| n == fname)
                .ok_or_else(|| {
                    codegen_error(format!("struct `{name}` has no field `{fname}`"))
                })?;
            if offsets.contains(&((pos as i32) * 8)) {
                return Err(codegen_error(format!(
                    "duplicate field `{fname}` in {name} literal"
                )));
            }
            offsets.push((pos as i32) * 8);
        }
        if fields.len() != declared.len() {
            let missing: Vec<&str> = declared
                .iter()
                .filter(|(n, _)| !fields.iter().any(|(f, _)| f == n))
                .map(|(n, _)| n.as_str())
                .collect();
            return Err(codegen_error(format!(
                "struct `{name}` literal is missing field(s): {}",
                missing.join(", ")
            )));
        }
        // Evaluate written fields left-to-right, spilling each.
        for (fname, e) in fields {
            let fty = declared
                .iter()
                .find(|(n, _)| n == fname)
                .map(|(_, t)| t.clone())
                .unwrap_or(TyKind::I64);
            self.check_int_value(ctx, &fty, e, "struct field value")?;
            self.gen_expr(ctx, e)?;
            self.gen_normalize_int(RAX, &fty);
            self.asm.push_r64(RAX);
        }
        self.asm
            .mov_r64_imm(RAX, 8 * declared.len() as i64);
        self.gen_bump_alloc_inplace();
        self.asm.mov_r64_r64(R10, RAX); // record ptr
        for off in offsets.iter().rev() {
            self.asm.pop_r64(RCX);
            self.asm.mov_r64_store(R10, *off, RCX);
        }
        self.asm.mov_r64_r64(RAX, R10);
        Ok(())
    }

    fn gen_ctor(&mut self, ctx: &mut FnCtx, name: &str, args: &CtorArgs) -> Result<()> {
        // `infer` validates payload types/shapes for user variants.
        let _ = self.infer(ctx, &Expr::Ctor {
            name: name.to_string(),
            args: args.clone(),
        })?;
        let (_, variant, max_payload, builtin) = self.resolve_ctor(name, args)?;
        let exprs: Vec<&Expr> = match args {
            CtorArgs::Unit => Vec::new(),
            CtorArgs::Tuple(a) => a.iter().collect(),
            CtorArgs::Struct(fields) => fields.iter().map(|(_, e)| e).collect(),
        };
        // Payload types parallel to `exprs` (builtin placeholders
        // are `i64`, whose normalisation is a no-op; user-variant
        // payloads canonicalise to their declared width).
        let payload_tys: Vec<TyKind> = match args {
            CtorArgs::Unit => Vec::new(),
            CtorArgs::Tuple(_) => variant.fields.iter().map(|(_, t)| t.clone()).collect(),
            CtorArgs::Struct(fields) => fields
                .iter()
                .map(|(fname, _)| {
                    variant
                        .fields
                        .iter()
                        .find(|(n, _)| n.as_deref() == Some(fname.as_str()))
                        .map(|(_, t)| t.clone())
                        .unwrap_or(TyKind::I64)
                })
                .collect(),
        };
        for (e, pty) in exprs.iter().zip(payload_tys.iter()) {
            if builtin.is_none() {
                self.check_int_value(ctx, pty, e, "constructor payload")?;
            }
            self.gen_expr(ctx, e)?;
            self.gen_normalize_int(RAX, pty);
            self.asm.push_r64(RAX);
        }
        let offsets: Vec<i32> = match args {
            CtorArgs::Unit => Vec::new(),
            CtorArgs::Tuple(_) => (0..exprs.len()).map(|i| 8 + 8 * i as i32).collect(),
            CtorArgs::Struct(fields) => {
                let mut offs = Vec::new();
                for (fname, _) in fields {
                    let idx = variant
                        .fields
                        .iter()
                        .position(|(n, _)| n.as_deref() == Some(fname.as_str()))
                        .ok_or_else(|| {
                            codegen_error(format!(
                                "constructor `.{name}` has no field `{fname}`"
                            ))
                        })?;
                    offs.push(8 + 8 * idx as i32);
                }
                offs
            }
        };
        self.emit_enum_record(variant.tag, max_payload, &offsets);
        Ok(())
    }

    fn gen_fail(&mut self, ctx: &mut FnCtx, inner: &Expr) -> Result<()> {
        // Validate via infer (Result-returning fn, err type match).
        let _ = self.infer(ctx, &Expr::Fail(Box::new(inner.clone())))?;
        self.gen_expr(ctx, inner)?;
        if let TyKind::Result(_, err) = &ctx.ret_ty {
            let err = (**err).clone();
            self.gen_normalize_int(RAX, &err);
        }
        self.asm.push_r64(RAX); // error value
        self.emit_enum_record(1, 1, &[8]); // Err(e)
        // Structured fn exit: seal the Err record across defers.
        self.asm.mov_r64_store(RBP, -ctx.ret_slot, RAX);
        self.gen_unwind_defers(ctx, 0)?;
        self.asm.mov_r64_load(RAX, RBP, -ctx.ret_slot);
        let ret = ctx.ret_label.clone();
        self.asm.jmp(&ret);
        Ok(())
    }

    fn gen_try(&mut self, ctx: &mut FnCtx, inner: &Expr) -> Result<()> {
        let _ = self.infer(ctx, &Expr::Try(Box::new(inner.clone())))?;
        self.gen_expr(ctx, inner)?;
        let l_err = self.new_label("__s0_L");
        let l_end = self.new_label("__s0_L");
        self.asm.mov_r64_load(RCX, RAX, 0); // tag
        self.asm.cmp_r64_imm(RCX, 1);
        self.asm.jcc(CC_E, &l_err);
        self.asm.cmp_r64_imm(RCX, 0);
        self.asm.jcc(CC_NE, TRAP_LABEL);
        self.asm.mov_r64_load(RAX, RAX, 8); // Ok payload
        self.asm.jmp(&l_end);
        // Err: RAX still points at the (identical-layout) Err
        // record; returning it directly implements identity-From
        // propagation. Seal it across defer execution first.
        // Unbalanced expression temporaries are discarded by
        // `leave` at the fn boundary.
        self.asm.label(&l_err);
        self.asm.mov_r64_store(RBP, -ctx.ret_slot, RAX);
        self.gen_unwind_defers(ctx, 0)?;
        self.asm.mov_r64_load(RAX, RBP, -ctx.ret_slot);
        let ret = ctx.ret_label.clone();
        self.asm.jmp(&ret);
        self.asm.label(&l_end);
        Ok(())
    }

    fn gen_match(
        &mut self,
        ctx: &mut FnCtx,
        scrutinee: &Expr,
        arms: &[MatchArm],
    ) -> Result<()> {
        let sty = self.infer(ctx, scrutinee)?;
        self.validate_match(&sty, arms)?;
        let _ = self.infer_match(ctx, &sty, arms)?;
        // Scrutinee evaluated once into a dedicated temp slot.
        ctx.next_slot += 8;
        let scr_slot = ctx.next_slot;
        self.gen_expr(ctx, scrutinee)?;
        self.asm.mov_r64_store(RBP, -scr_slot, RAX);
        let l_end = self.new_label("__s0_L");
        for arm in arms {
            let mut binds: Vec<(String, TyKind)> = Vec::new();
            self.collect_pattern_bindings(&sty, &arm.alternatives[0], &mut binds)?;
            let mut slot_map: Vec<(String, i32, TyKind)> = Vec::new();
            for (bname, bty) in &binds {
                ctx.next_slot += 8;
                slot_map.push((bname.clone(), ctx.next_slot, bty.clone()));
            }
            let l_next = self.new_label("__s0_L");
            let l_win = self.new_label("__s0_L");
            for alt in &arm.alternatives {
                let l_fail = self.new_label("__s0_L");
                self.gen_pat_test(ctx, &PatSrc::Slot(scr_slot), &sty, alt, &slot_map, &l_fail)?;
                self.asm.jmp(&l_win);
                self.asm.label(&l_fail);
            }
            self.asm.jmp(&l_next);
            self.asm.label(&l_win);
            let saved = ctx.vars.len();
            for (bname, bslot, bty) in &slot_map {
                ctx.vars.push((
                    bname.clone(),
                    VarInfo {
                        slot: *bslot,
                        ty: bty.clone(),
                        mutable: false,
                    },
                ));
            }
            let mut gen_result = || -> Result<()> {
                if let Some(guard) = &arm.guard {
                    let gt = self.infer(ctx, guard)?;
                    if gt != TyKind::Bool {
                        return Err(codegen_error(format!(
                            "match guard must be Bool in the S0 subset, got `{}`",
                            vty_name(&gt)
                        )));
                    }
                    self.gen_expr(ctx, guard)?;
                    self.asm.test_r64_r64(RAX, RAX);
                    self.asm.jcc(CC_E, &l_next);
                }
                if let Expr::Call { name, args } = arm.result.as_ref() {
                    if name == "print" {
                        self.gen_print(ctx, args)?;
                        self.asm.mov_r64_imm(RAX, 0);
                        return Ok(());
                    }
                }
                self.gen_expr(ctx, &arm.result)
            };
            let r = gen_result();
            ctx.vars.truncate(saved);
            r?;
            self.asm.jmp(&l_end);
            self.asm.label(&l_next);
        }
        // Statically exhaustive (validated above); defensive trap.
        self.asm.jmp(TRAP_LABEL);
        self.asm.label(&l_end);
        Ok(())
    }

    fn load_pat_src(&mut self, src: &PatSrc, dst: u8) {
        match src {
            PatSrc::Slot(slot) => {
                self.asm.mov_r64_load(dst, RBP, -*slot);
            }
            PatSrc::Field(base, off) => {
                self.load_pat_src(base, dst);
                self.asm.mov_r64_load(dst, dst, *off);
            }
        }
    }

    fn gen_pat_test(
        &mut self,
        ctx: &mut FnCtx,
        src: &PatSrc,
        ty: &TyKind,
        pat: &Pattern,
        slots: &[(String, i32, TyKind)],
        fail: &str,
    ) -> Result<()> {
        match pat {
            Pattern::Wildcard | Pattern::Unit => Ok(()),
            Pattern::Bind(name) => {
                let slot = slots
                    .iter()
                    .find(|(n, _, _)| n == name)
                    .map(|(_, s, _)| *s)
                    .ok_or_else(|| {
                        codegen_error(format!("internal: pattern binding `{name}` has no slot"))
                    })?;
                self.load_pat_src(src, RAX);
                self.asm.mov_r64_store(RBP, -slot, RAX);
                Ok(())
            }
            Pattern::At { name, sub } => {
                self.gen_pat_test(
                    ctx,
                    src,
                    ty,
                    &Pattern::Bind(name.clone()),
                    slots,
                    fail,
                )?;
                self.gen_pat_test(ctx, src, ty, sub, slots, fail)
            }
            Pattern::Int(v) => {
                self.load_pat_src(src, RAX);
                // Load via R10: pattern values for wider types
                // (e.g. `u32::MAX`) exceed the imm32 cmp range.
                self.asm.mov_r64_imm(R10, *v);
                self.asm.cmp_r64_r64(RAX, R10);
                self.asm.jcc(CC_NE, fail);
                Ok(())
            }
            Pattern::Bool(b) => {
                self.load_pat_src(src, RAX);
                self.asm.cmp_r64_imm(RAX, if *b { 1 } else { 0 });
                self.asm.jcc(CC_NE, fail);
                Ok(())
            }
            Pattern::Str(s) => {
                self.load_pat_src(src, RAX);
                self.asm.push_r64(RAX);
                self.gen_expr(ctx, &Expr::Str(s.clone()))?;
                self.asm.push_r64(RAX);
                self.emit_str_eq_on_stack(true);
                self.asm.test_r64_r64(RAX, RAX);
                self.asm.jcc(CC_E, fail);
                Ok(())
            }
            Pattern::Char(c) => {
                self.load_pat_src(src, RAX);
                self.asm.mov_r64_imm(R10, *c as i64);
                self.asm.cmp_r64_r64(RAX, R10);
                self.asm.jcc(CC_NE, fail);
                Ok(())
            }
            Pattern::Or(_) => Err(codegen_error(
                "nested pattern alternatives (`|` inside a pattern) are outside the S0 subset (arm-level `|` only)",
            )),
            Pattern::Ctor { name, args } => {
                let info = self.enum_info_for_type(ty)?;
                let v = info.variant(name).cloned().ok_or_else(|| {
                    codegen_error(format!(
                        "pattern `.{name}` is not a variant of type `{}`",
                        info.display
                    ))
                })?;
                self.load_pat_src(src, RAX);
                self.asm.mov_r64_load(RCX, RAX, 0);
                self.asm.cmp_r64_imm(RCX, v.tag);
                self.asm.jcc(CC_NE, fail);
                match args {
                    PatternCtorArgs::Unit => Ok(()),
                    PatternCtorArgs::Tuple(subs) => {
                        for (i, sub) in subs.iter().enumerate() {
                            let pty = v.fields[i].1.clone();
                            let fsrc = PatSrc::Field(Box::new(src.clone()), 8 + 8 * i as i32);
                            self.gen_pat_test(ctx, &fsrc, &pty, sub, slots, fail)?;
                        }
                        Ok(())
                    }
                    PatternCtorArgs::Struct { fields, .. } => {
                        for (idx, (fname, fty)) in v.fields.iter().enumerate() {
                            let fname = fname.as_ref().unwrap();
                            if let Some((_, sub)) =
                                fields.iter().find(|(n, _)| n == fname)
                            {
                                let fsrc =
                                    PatSrc::Field(Box::new(src.clone()), 8 + 8 * idx as i32);
                                self.gen_pat_test(ctx, &fsrc, fty, sub, slots, fail)?;
                            }
                        }
                        Ok(())
                    }
                }
            }
            Pattern::Struct { name, fields, .. } => {
                let declared = self
                    .structs
                    .iter()
                    .find(|(n, _)| n == bare_item_name(name))
                    .map(|(_, f)| f.clone())
                    .ok_or_else(|| codegen_error(format!("unknown struct `{name}`")))?;
                for (idx, (fname, fty)) in declared.iter().enumerate() {
                    if let Some((_, sub)) = fields.iter().find(|(n, _)| n == fname) {
                        let fsrc =
                            PatSrc::Field(Box::new(src.clone()), 8 * idx as i32);
                        self.gen_pat_test(ctx, &fsrc, fty, sub, slots, fail)?;
                    }
                }
                Ok(())
            }
        }
    }

    fn gen_binary(&mut self, ctx: &mut FnCtx, op: BinOp, left: &Expr, right: &Expr) -> Result<()> {
        if matches!(op, BinOp::And | BinOp::Or) {
            let l_short = self.new_label("__s0_L");
            let l_false = self.new_label("__s0_L");
            let l_end = self.new_label("__s0_L");
            self.gen_expr(ctx, left)?;
            self.asm.test_r64_r64(RAX, RAX);
            self.asm
                .jcc(if op == BinOp::And { CC_E } else { CC_NE }, &l_short);
            self.gen_expr(ctx, right)?;
            self.asm.test_r64_r64(RAX, RAX);
            self.asm.jcc(CC_E, &l_false);
            self.asm.mov_r64_imm(RAX, 1);
            self.asm.jmp(&l_end);
            self.asm.label(&l_short);
            self.asm
                .mov_r64_imm(RAX, if op == BinOp::And { 0 } else { 1 });
            self.asm.jmp(&l_end);
            self.asm.label(&l_false);
            self.asm.mov_r64_imm(RAX, 0);
            self.asm.label(&l_end);
            return Ok(());
        }
        // String / aggregate handling when types are inferable.
        let lt = self.infer(ctx, left).ok();
        let rt = self.infer(ctx, right).ok();
        if lt == Some(TyKind::Char) || rt == Some(TyKind::Char) {
            // char comparisons are by scalar value (TX-CHAR); any
            // other char operation (arithmetic, mixing with
            // str/i64) is rejected — char is a distinct type.
            if lt != Some(TyKind::Char) || rt != Some(TyKind::Char) {
                return Err(codegen_error(
                    "char operation with non-char operand in the S0 subset (char is distinct from str/i64; compare char with char only)",
                ));
            }
            if !matches!(op, BinOp::Eq | BinOp::Ne | BinOp::Lt | BinOp::Le | BinOp::Gt | BinOp::Ge) {
                return Err(codegen_error(
                    "arithmetic on char values is outside the S0 subset (char supports only `== != < <= > >=` by scalar value)",
                ));
            }
            // Fall through: scalar codepoints compare correctly in
            // the generic i64 path (all values are < 2^21).
        }
        if lt == Some(TyKind::Bytes) || rt == Some(TyKind::Bytes) {
            if lt != Some(TyKind::Bytes) || rt != Some(TyKind::Bytes) {
                return Err(codegen_error(
                    "Bytes operation with non-Bytes operand in the S0 subset (Bytes is distinct from str; `Bytes == Bytes` by contents only)",
                ));
            }
            return match op {
                BinOp::Eq => self.gen_str_eq(ctx, left, right, true),
                BinOp::Ne => self.gen_str_eq(ctx, left, right, false),
                _ => Err(codegen_error(
                    "Bytes operator outside the S0 subset (only `==`/`!=` on Bytes; no ordering/concat)",
                )),
            };
        }
        if lt == Some(TyKind::Str) || rt == Some(TyKind::Str) {
            if lt != Some(TyKind::Str) || rt != Some(TyKind::Str) {
                return Err(codegen_error(
                    "string operation with non-string operand in the S0 subset (str + str / str == str only)",
                ));
            }
            return match op {
                BinOp::Add => self.gen_str_concat(ctx, left, right),
                BinOp::Eq => self.gen_str_eq(ctx, left, right, true),
                BinOp::Ne => self.gen_str_eq(ctx, left, right, false),
                _ => Err(codegen_error(
                    "string ordering/arithmetic operator outside the S0 subset (only `+`, `==`, `!=` on str)",
                )),
            };
        }
        if matches!(lt, Some(TyKind::Array(_)) | Some(TyKind::Struct(_)) | Some(TyKind::Enum(_)) | Some(TyKind::Option(_)) | Some(TyKind::Result(_, _)) | Some(TyKind::ArgvError))
            || matches!(rt, Some(TyKind::Array(_)) | Some(TyKind::Struct(_)) | Some(TyKind::Enum(_)) | Some(TyKind::Option(_)) | Some(TyKind::Result(_, _)) | Some(TyKind::ArgvError))
        {
            return Err(codegen_error(
                "binary operator on Array/struct/enum value in the S0 subset (aggregates support only field/index/len and passing; enum equality is outside the subset)",
            ));
        }
        // Resolve the shared integer width (literal adaptation,
        // mixed-width rejection) before generating operands.
        let resolved = self.resolve_int_operands(ctx, left, right)?;
        if lt == Some(TyKind::Bool) || rt == Some(TyKind::Bool) {
            if matches!(op, BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div | BinOp::Mod) {
                return Err(codegen_error(
                    "arithmetic requires integer operands in the S0 subset (Bool operand)",
                ));
            }
        }
        self.gen_expr(ctx, left)?;
        self.asm.push_r64(RAX);
        self.gen_expr(ctx, right)?;
        self.asm.mov_r64_r64(RCX, RAX);
        self.asm.pop_r64(RAX);
        self.gen_alu(op, resolved.as_ref())
    }

    /// RAX = left, RCX = right on entry (canonical for `ty`);
    /// result in RAX, canonical for `ty` (comparisons: Bool 0/1).
    /// Arithmetic is checked in width `ty` (default `i64`):
    /// overflow, division/modulo by zero and `MIN_w / -1` trap
    /// 101, never wrap. Widths < 64 compute in 64 bits on
    /// canonical inputs (products of `i32` operands fit `i64`)
    /// and range-check the result; `u64` uses unsigned
    /// carry/borrow and pre-multiplication checks. Clobbers
    /// R8/R10/RDX as documented per op.
    fn gen_alu(&mut self, op: BinOp, ty: Option<&TyKind>) -> Result<()> {
        let default_ty = TyKind::I64;
        let ty = ty
            .filter(|t| int_parts(t).is_some())
            .unwrap_or(&default_ty);
        let (signed, width) = int_parts(ty).unwrap();
        match op {
            BinOp::Add => {
                if !signed && width == 64 {
                    self.asm.mov_r64_r64(R8, RAX);
                    self.asm.add_r64_r64(RAX, RCX);
                    self.asm.cmp_r64_r64(RAX, R8);
                    self.asm.jcc(CC_B, TRAP_LABEL); // carry: result < a
                } else {
                    self.asm.add_r64_r64(RAX, RCX);
                    if signed && width == 64 {
                        self.asm.jcc(CC_O, TRAP_LABEL);
                    } else {
                        self.gen_range_check_int(RAX, ty);
                        self.gen_normalize_int(RAX, ty);
                    }
                }
            }
            BinOp::Sub => {
                if !signed && width == 64 {
                    self.asm.mov_r64_r64(R8, RAX);
                    self.asm.sub_r64_r64(RAX, RCX);
                    self.asm.cmp_r64_r64(RAX, R8);
                    self.asm.jcc(CC_A, TRAP_LABEL); // borrow: result > a
                } else {
                    self.asm.sub_r64_r64(RAX, RCX);
                    if signed && width == 64 {
                        self.asm.jcc(CC_O, TRAP_LABEL);
                    } else {
                        self.gen_range_check_int(RAX, ty);
                        self.gen_normalize_int(RAX, ty);
                    }
                }
            }
            BinOp::Mul => {
                if !signed && width == 64 {
                    // Overflow iff `a > u64::MAX / b` (for b != 0).
                    let l_mul = self.new_label("__s0_L");
                    self.asm.mov_r64_r64(R8, RAX);
                    self.asm.test_r64_r64(RCX, RCX);
                    self.asm.jcc(CC_E, &l_mul);
                    self.asm.mov_r64_imm(RAX, -1); // u64::MAX bits
                    self.asm.xor_r64_r64(RDX, RDX);
                    self.asm.div_r64(RCX);
                    self.asm.cmp_r64_r64(R8, RAX);
                    self.asm.jcc(CC_A, TRAP_LABEL);
                    self.asm.mov_r64_r64(RAX, R8);
                    self.asm.label(&l_mul);
                    self.asm.imul_r64_r64(RAX, RCX);
                } else {
                    self.asm.imul_r64_r64(RAX, RCX);
                    if signed && width == 64 {
                        self.asm.jcc(CC_O, TRAP_LABEL);
                    } else {
                        self.gen_range_check_int(RAX, ty);
                        self.gen_normalize_int(RAX, ty);
                    }
                }
            }
            BinOp::Div | BinOp::Mod => {
                self.asm.test_r64_r64(RCX, RCX);
                self.asm.jcc(CC_E, TRAP_LABEL); // divisor == 0
                if signed {
                    let l_norm = self.new_label("__s0_L");
                    self.asm.cmp_r64_imm(RCX, -1);
                    self.asm.jcc(CC_NE, &l_norm);
                    let (min_w, _) = int_bounds(ty).unwrap();
                    self.asm.mov_r64_imm(R8, min_w as i64);
                    self.asm.cmp_r64_r64(RAX, R8);
                    self.asm.jcc(CC_NE, &l_norm);
                    self.asm.jmp(TRAP_LABEL); // MIN_w / -1
                    self.asm.label(&l_norm);
                    self.asm.cqo();
                    self.asm.idiv_r64(RCX);
                } else {
                    self.asm.xor_r64_r64(RDX, RDX);
                    self.asm.div_r64(RCX);
                }
                if op == BinOp::Mod {
                    self.asm.mov_r64_r64(RAX, RDX);
                }
                self.gen_range_check_int(RAX, ty);
                self.gen_normalize_int(RAX, ty);
            }
            BinOp::Eq | BinOp::Ne | BinOp::Lt | BinOp::Le | BinOp::Gt | BinOp::Ge => {
                let cc = match op {
                    BinOp::Eq => CC_E,
                    BinOp::Ne => CC_NE,
                    BinOp::Lt => {
                        if signed {
                            CC_L
                        } else {
                            CC_B
                        }
                    }
                    BinOp::Le => {
                        if signed {
                            CC_LE
                        } else {
                            CC_BE
                        }
                    }
                    BinOp::Gt => {
                        if signed {
                            CC_G
                        } else {
                            CC_A
                        }
                    }
                    BinOp::Ge => {
                        if signed {
                            CC_GE
                        } else {
                            CC_AE
                        }
                    }
                    _ => unreachable!(),
                };
                self.asm.cmp_r64_r64(RAX, RCX);
                let l_true = self.new_label("__s0_L");
                let l_end = self.new_label("__s0_L");
                self.asm.mov_r64_imm(RAX, 0);
                self.asm.jcc(cc, &l_true);
                self.asm.jmp(&l_end);
                self.asm.label(&l_true);
                self.asm.mov_r64_imm(RAX, 1);
                self.asm.label(&l_end);
            }
            BinOp::And | BinOp::Or => {
                return Err(codegen_error("internal: logical op reached gen_alu"));
            }
        }
        Ok(())
    }

    /// Evaluate `expr` and format it with Display into a fresh
    /// arena str value in RAX (TX-DISP): integer widths (decimal),
    /// `Bool` (`true`/`false`), `str` (verbatim), `char` (scalar,
    /// unquoted). Any other type — notably `Bytes` — is a compile
    /// error (no Display, no Debug fallback).
    fn gen_format_display(&mut self, ctx: &mut FnCtx, expr: &Expr) -> Result<()> {
        let ty = self.infer(ctx, expr)?;
        if !matches!(
            ty,
            TyKind::I64 | TyKind::Int { .. } | TyKind::Bool | TyKind::Str | TyKind::Char
        ) {
            return Err(codegen_error(format!(
                "interpolation hole has type `{}` which has no Display in the S0 subset (only integer widths, Bool, str and char holes are supported; Bytes/aggregates/Unit have no Display)",
                vty_name(&ty)
            )));
        }
        self.gen_expr(ctx, expr)?;
        match ty {
            TyKind::Bool => {
                // RAX holds 0/1 -> static "true"/"false" str values.
                let l_true = self.new_label("__s0_L");
                let l_end = self.new_label("__s0_L");
                self.asm.test_r64_r64(RAX, RAX);
                self.asm.jcc(CC_NE, &l_true);
                let mut payload = (5u64).to_le_bytes().to_vec();
                payload.extend_from_slice(b"false");
                payload.push(0);
                let lf = self.new_label("__s0_data");
                self.asm.data_label(&lf, &payload);
                self.asm.lea_r64_label(RAX, &lf);
                self.asm.jmp(&l_end);
                self.asm.label(&l_true);
                let mut payload = (4u64).to_le_bytes().to_vec();
                payload.extend_from_slice(b"true");
                payload.push(0);
                let lt = self.new_label("__s0_data");
                self.asm.data_label(&lt, &payload);
                self.asm.lea_r64_label(RAX, &lt);
                self.asm.label(&l_end);
            }
            TyKind::Char => self.gen_format_char_str(),
            TyKind::Str => {}
            _ => {
                let unsigned = matches!(ty, TyKind::Int { signed: false, .. });
                self.gen_format_int_str(unsigned);
            }
        }
        Ok(())
    }

    /// UTF-8-encode the scalar in RAX into a fresh arena str value
    /// `[len][bytes][NUL]` in RAX (Display of a `char`). Clobbers
    /// RAX/R8-R15 except RBX/R12 (bump cursor/end).
    fn gen_format_char_str(&mut self) {
        self.asm.mov_r64_r64(R14, RAX); // scalar
        self.asm.mov_r64_imm(RAX, 16);
        self.gen_bump_alloc_inplace();
        self.asm.mov_r64_r64(R13, RAX); // buf
        self.asm.mov_r64_r64(R15, R13);
        self.asm.add_r64_imm(R15, 8); // cursor
        let l_one = self.new_label("__s0_L");
        let l_two = self.new_label("__s0_L");
        let l_three = self.new_label("__s0_L");
        let l_four = self.new_label("__s0_L");
        let l_done = self.new_label("__s0_L");
        self.asm.cmp_r64_imm(R14, 0x80);
        self.asm.jcc(CC_B, &l_one);
        self.asm.cmp_r64_imm(R14, 0x800);
        self.asm.jcc(CC_B, &l_two);
        self.asm.cmp_r64_imm(R14, 0x10000);
        self.asm.jcc(CC_B, &l_three);
        self.asm.jmp(&l_four);
        self.asm.label(&l_one);
        self.asm.store_byte_r64(R15, R14);
        self.asm.inc_r64(R15);
        self.asm.mov_r64_imm(R8, 1);
        self.asm.jmp(&l_done);
        self.asm.label(&l_two);
        self.asm.mov_r64_r64(R9, R14);
        self.asm.sar_r64_imm(R9, 6);
        self.asm.add_r64_imm(R9, 0xC0);
        self.asm.store_byte_r64(R15, R9);
        self.asm.inc_r64(R15);
        self.asm.mov_r64_r64(R9, R14);
        self.asm.and_r64_imm(R9, 0x3F);
        self.asm.add_r64_imm(R9, 0x80);
        self.asm.store_byte_r64(R15, R9);
        self.asm.inc_r64(R15);
        self.asm.mov_r64_imm(R8, 2);
        self.asm.jmp(&l_done);
        self.asm.label(&l_three);
        self.asm.mov_r64_r64(R9, R14);
        self.asm.sar_r64_imm(R9, 12);
        self.asm.add_r64_imm(R9, 0xE0);
        self.asm.store_byte_r64(R15, R9);
        self.asm.inc_r64(R15);
        self.asm.mov_r64_r64(R9, R14);
        self.asm.sar_r64_imm(R9, 6);
        self.asm.and_r64_imm(R9, 0x3F);
        self.asm.add_r64_imm(R9, 0x80);
        self.asm.store_byte_r64(R15, R9);
        self.asm.inc_r64(R15);
        self.asm.mov_r64_r64(R9, R14);
        self.asm.and_r64_imm(R9, 0x3F);
        self.asm.add_r64_imm(R9, 0x80);
        self.asm.store_byte_r64(R15, R9);
        self.asm.inc_r64(R15);
        self.asm.mov_r64_imm(R8, 3);
        self.asm.jmp(&l_done);
        self.asm.label(&l_four);
        self.asm.mov_r64_r64(R9, R14);
        self.asm.sar_r64_imm(R9, 18);
        self.asm.add_r64_imm(R9, 0xF0);
        self.asm.store_byte_r64(R15, R9);
        self.asm.inc_r64(R15);
        self.asm.mov_r64_r64(R9, R14);
        self.asm.sar_r64_imm(R9, 12);
        self.asm.and_r64_imm(R9, 0x3F);
        self.asm.add_r64_imm(R9, 0x80);
        self.asm.store_byte_r64(R15, R9);
        self.asm.inc_r64(R15);
        self.asm.mov_r64_r64(R9, R14);
        self.asm.sar_r64_imm(R9, 6);
        self.asm.and_r64_imm(R9, 0x3F);
        self.asm.add_r64_imm(R9, 0x80);
        self.asm.store_byte_r64(R15, R9);
        self.asm.inc_r64(R15);
        self.asm.mov_r64_r64(R9, R14);
        self.asm.and_r64_imm(R9, 0x3F);
        self.asm.add_r64_imm(R9, 0x80);
        self.asm.store_byte_r64(R15, R9);
        self.asm.inc_r64(R15);
        self.asm.mov_r64_imm(R8, 4);
        self.asm.label(&l_done);
        self.asm.mov_r64_store(R13, 0, R8);
        self.asm.store_byte_imm(R15, 0);
        self.asm.mov_r64_r64(RAX, R13);
    }

    /// Decimal-format the integer in RAX into a fresh arena str
    /// value `[len][bytes][NUL]` in RAX (Display of an integer
    /// hole). Mirrors `gen_print_int`'s unsigned-division loop
    /// (so `i64::MIN` works) but writes into the arena buffer
    /// instead of the frame scratch. Clobbers RAX/RCX/RDX/R8-R11/
    /// R13-R15 except RBX/R12.
    fn gen_format_int_str(&mut self, unsigned: bool) {
        self.asm.mov_r64_r64(R14, RAX); // value
        self.asm.mov_r64_imm(RAX, 40);
        self.gen_bump_alloc_inplace();
        self.asm.mov_r64_r64(R13, RAX); // buf
        self.asm.mov_r64_r64(R15, R13);
        self.asm.add_r64_imm(R15, 32); // end of text area (buf+8+24)
        self.asm.store_byte_imm(R15, 0); // NUL
        self.asm.mov_r64_imm(R8, 0); // neg flag
        let l_pos = self.new_label("__s0_L");
        let l_loop = self.new_label("__s0_L");
        let l_done = self.new_label("__s0_L");
        if unsigned {
            self.asm.mov_r64_r64(RAX, R14);
            self.asm.jmp(&l_loop);
        } else {
            self.asm.test_r64_r64(R14, R14);
            self.asm.jcc(CC_NS, &l_pos);
            self.asm.mov_r64_imm(R8, 1);
            self.asm.mov_r64_r64(RAX, R14);
            self.asm.neg_r64(RAX);
            self.asm.jmp(&l_loop);
            self.asm.label(&l_pos);
            self.asm.mov_r64_r64(RAX, R14);
        }
        self.asm.label(&l_loop);
        self.asm.xor_r64_r64(RDX, RDX);
        self.asm.mov_r64_imm(RCX, 10);
        self.asm.div_r64(RCX);
        self.asm.add_r64_imm(RDX, 48); // '0'
        self.asm.dec_r64(R15);
        self.asm.store_byte_r64(R15, RDX);
        self.asm.test_r64_r64(RAX, RAX);
        self.asm.jcc(CC_NE, &l_loop);
        self.asm.test_r64_r64(R8, R8);
        self.asm.jcc(CC_E, &l_done);
        self.asm.dec_r64(R15);
        self.asm.store_byte_imm(R15, b'-');
        self.asm.label(&l_done);
        // Digits were built backwards ending at R15 (right-aligned
        // in the text area); a str value's bytes must start at
        // buf+8, so copy [R15, buf+32) down to buf+8.
        self.asm.mov_r64_r64(R9, R13);
        self.asm.add_r64_imm(R9, 32);
        self.asm.sub_r64_r64(R9, R15); // len
        self.asm.mov_r64_r64(R14, R9); // len (value no longer needed)
        self.asm.mov_r64_r64(R10, R13);
        self.asm.add_r64_imm(R10, 8); // dst = buf+8
        self.asm.mov_r64_r64(R11, R15); // src = text start
        self.asm.mov_r64_r64(RCX, R14); // remaining
        let l_copy = self.new_label("__s0_L");
        let l_cdone = self.new_label("__s0_L");
        self.asm.label(&l_copy);
        self.asm.test_r64_r64(RCX, RCX);
        self.asm.jcc(CC_E, &l_cdone);
        self.asm.movzx_r64_load_byte(RAX, R11, 0);
        self.asm.store_byte_r64(R10, RAX);
        self.asm.inc_r64(R11);
        self.asm.inc_r64(R10);
        self.asm.dec_r64(RCX);
        self.asm.jmp(&l_copy);
        self.asm.label(&l_cdone);
        self.asm.store_byte_imm(R10, 0);
        self.asm.mov_r64_store(R13, 0, R14);
        self.asm.mov_r64_r64(RAX, R13);
    }

    /// Interpolated string (TX-INTERP): holes evaluate strictly
    /// left-to-right, each formatted with Display, literal segments
    /// concatenated in source order. The accumulator lives on the
    /// stack (survives calls made while evaluating later holes):
    /// stack holds exactly the accumulator between segments.
    fn gen_interp(&mut self, ctx: &mut FnCtx, parts: &[InterpPart]) -> Result<()> {
        let mut acc = false;
        for part in parts {
            match part {
                InterpPart::Lit(s) if s.is_empty() => continue,
                InterpPart::Lit(s) => self.gen_expr(ctx, &Expr::Str(s.clone()))?,
                InterpPart::Hole(e) => self.gen_format_display(ctx, e)?,
            }
            if acc {
                self.asm.push_r64(RAX); // right segment
                self.emit_str_concat_on_stack();
            }
            self.asm.push_r64(RAX); // accumulator (or first segment)
            acc = true;
        }
        if acc {
            self.asm.pop_r64(RAX);
        } else {
            self.gen_expr(ctx, &Expr::Str(String::new()))?;
        }
        Ok(())
    }

    /// `left + right` on str values: fresh bump buffer
    /// `[total][left bytes][right bytes][NUL]`. Stack during the
    /// sequence: [rsp]=right, [+8]=left.
    fn gen_str_concat(&mut self, ctx: &mut FnCtx, left: &Expr, right: &Expr) -> Result<()> {
        self.gen_expr(ctx, left)?;
        self.asm.push_r64(RAX);
        self.gen_expr(ctx, right)?;
        self.asm.push_r64(RAX);
        self.emit_str_concat_on_stack();
        Ok(())
    }

    /// Concat the two str values on the stack ([rsp]=right,
    /// [+8]=left); result in RAX, both operands popped.
    fn emit_str_concat_on_stack(&mut self) {
        self.asm.mov_r64_load(R10, RSP, 0); // right ptr
        self.asm.mov_r64_load(R10, R10, 0); // lenR = header
        self.asm.mov_r64_load(R11, RSP, 8); // left ptr
        self.asm.mov_r64_load(R11, R11, 0); // lenL = header
        self.asm.mov_r64_r64(R8, R10);
        self.asm.add_r64_r64(R8, R11); // total (R8 survives alloc)
        self.asm.mov_r64_r64(RAX, R8);
        self.asm.add_r64_imm(RAX, 9);
        self.gen_bump_alloc_inplace();
        self.asm.mov_r64_r64(R14, RAX);
        self.asm.mov_r64_store(R14, 0, R8);
        self.asm.mov_r64_r64(R13, R14);
        self.asm.add_r64_imm(R13, 8); // dst cursor
        for off in [8i32, 0i32] {
            // src cursor R15, remaining R10 (reloaded after alloc).
            self.asm.mov_r64_load(R15, RSP, off);
            self.asm.add_r64_imm(R15, 8);
            self.asm.mov_r64_load(R10, RSP, off);
            self.asm.mov_r64_load(R10, R10, 0); // remaining = header len
            let l_top = self.new_label("__s0_L");
            let l_done = self.new_label("__s0_L");
            self.asm.label(&l_top);
            self.asm.test_r64_r64(R10, R10);
            self.asm.jcc(CC_E, &l_done);
            self.asm.movzx_r64_load_byte(RAX, R15, 0);
            self.asm.store_byte_r64(R13, RAX);
            self.asm.inc_r64(R15);
            self.asm.inc_r64(R13);
            self.asm.dec_r64(R10);
            self.asm.jmp(&l_top);
            self.asm.label(&l_done);
        }
        self.asm.store_byte_imm(R13, 0);
        self.asm.add_r64_imm(RSP, 16);
        self.asm.mov_r64_r64(RAX, R14);
    }

    /// Content equality on str values; result 0/1 in RAX.
    /// `want_eq=true` computes `==`, false computes `!=`.
    /// Stack during the sequence: [rsp]=right, [+8]=left.
    fn gen_str_eq(
        &mut self,
        ctx: &mut FnCtx,
        left: &Expr,
        right: &Expr,
        want_eq: bool,
    ) -> Result<()> {
        self.gen_expr(ctx, left)?;
        self.asm.push_r64(RAX);
        self.gen_expr(ctx, right)?;
        self.asm.push_r64(RAX);
        self.emit_str_eq_on_stack(want_eq);
        Ok(())
    }

    /// Stack on entry: [rsp]=right ptr, [+8]=left ptr. Computes the
    /// equality bool in RAX and pops both operands.
    fn emit_str_eq_on_stack(&mut self, want_eq: bool) {
        let l_eq = self.new_label("__s0_L");
        let l_mismatch = self.new_label("__s0_L");
        let l_end = self.new_label("__s0_L");
        self.asm.mov_r64_load(R10, RSP, 0); // right ptr
        self.asm.mov_r64_load(R10, R10, 0); // lenR = header
        self.asm.mov_r64_load(R11, RSP, 8); // left ptr
        self.asm.mov_r64_load(R11, R11, 0); // lenL = header
        self.asm.cmp_r64_r64(R10, R11);
        self.asm.jcc(CC_NE, &l_mismatch);
        self.asm.mov_r64_load(R15, RSP, 8);
        self.asm.add_r64_imm(R15, 8); // srcL
        self.asm.mov_r64_load(R9, RSP, 0);
        self.asm.add_r64_imm(R9, 8); // srcR
        self.asm.mov_r64_r64(R8, R10); // remaining
        let l_top = self.new_label("__s0_L");
        self.asm.label(&l_top);
        self.asm.test_r64_r64(R8, R8);
        self.asm.jcc(CC_E, &l_eq);
        self.asm.movzx_r64_load_byte(RAX, R15, 0);
        self.asm.movzx_r64_load_byte(RCX, R9, 0);
        self.asm.cmp_r64_r64(RAX, RCX);
        self.asm.jcc(CC_NE, &l_mismatch);
        self.asm.inc_r64(R15);
        self.asm.inc_r64(R9);
        self.asm.dec_r64(R8);
        self.asm.jmp(&l_top);
        self.asm.label(&l_eq);
        self.asm.mov_r64_imm(RAX, if want_eq { 1 } else { 0 });
        self.asm.jmp(&l_end);
        self.asm.label(&l_mismatch);
        self.asm.mov_r64_imm(RAX, if want_eq { 0 } else { 1 });
        self.asm.label(&l_end);
        self.asm.add_r64_imm(RSP, 16);
    }

    fn gen_call(&mut self, ctx: &mut FnCtx, name: &str, args: &[Expr]) -> Result<()> {
        match name {
            "print" => {
                return Err(codegen_error(
                    "print(...) is a statement in the S0 subset, not a value-returning expression",
                ))
            }
            "len" => {
                if args.len() != 1 {
                    return Err(codegen_error(format!(
                        "len takes 1 argument, got {}",
                        args.len()
                    )));
                }
                let t = self.infer(ctx, &args[0])?;
                if !matches!(t, TyKind::Str | TyKind::Bytes | TyKind::Array(_)) {
                    return Err(codegen_error(format!(
                        "len argument must be str/Bytes/Array in the S0 subset, got `{}`",
                        vty_name(&t)
                    )));
                }
                self.gen_expr(ctx, &args[0])?;
                self.asm.mov_r64_load(RAX, RAX, 0);
                return Ok(());
            }
            "bump_alloc" => {
                if args.len() != 1 {
                    return Err(codegen_error(format!(
                        "bump_alloc takes 1 argument, got {}",
                        args.len()
                    )));
                }
                if let Ok(t) = self.infer(ctx, &args[0]) {
                    if t != TyKind::I64 {
                        return Err(codegen_error(format!(
                            "bump_alloc argument must be i64, got `{}`",
                            vty_name(&t)
                        )));
                    }
                }
                self.gen_expr(ctx, &args[0])?;
                self.gen_bump_alloc_inplace();
                return Ok(());
            }
            "read_file" => {
                if args.len() != 1 {
                    return Err(codegen_error(format!(
                        "read_file takes 1 argument, got {}",
                        args.len()
                    )));
                }
                let t = self.infer(ctx, &args[0])?;
                if t != TyKind::Str {
                    return Err(codegen_error(format!(
                        "read_file path must be str, got `{}`",
                        vty_name(&t)
                    )));
                }
                return self.gen_read_file(ctx, &args[0]);
            }
            "write_file" => {
                if args.len() != 2 {
                    return Err(codegen_error(format!(
                        "write_file takes 2 arguments (path, data), got {}",
                        args.len()
                    )));
                }
                if self.infer(ctx, &args[0])? != TyKind::Str {
                    return Err(codegen_error("write_file path must be str"));
                }
                let data_ty = self.infer(ctx, &args[1])?;
                if data_ty != TyKind::Str
                    && !matches!(data_ty, TyKind::Array(ref elem) if **elem == TyKind::I64)
                {
                    return Err(codegen_error(format!(
                        "write_file data must be str or Array[i64] byte slots, got `{}`",
                        vty_name(&data_ty)
                    )));
                }
                return self.gen_write_file(ctx, &args[0], &args[1]);
            }
            "argv_len" => {
                if !args.is_empty() {
                    return Err(codegen_error(format!(
                        "argv_len takes 0 arguments, got {}",
                        args.len()
                    )));
                }
                self.emit_load_argc(RAX);
                return Ok(());
            }
            "argv_get" => {
                if args.len() != 1 {
                    return Err(codegen_error(format!(
                        "argv_get takes 1 argument, got {}",
                        args.len()
                    )));
                }
                if let Ok(t) = self.infer(ctx, &args[0]) {
                    if t != TyKind::I64 {
                        return Err(codegen_error(format!(
                            "argv_get index must be i64, got `{}`",
                            vty_name(&t)
                        )));
                    }
                }
                return self.gen_argv_get(ctx, &args[0]);
            }
            "OutOfBounds" => {
                if args.len() != 2 {
                    return Err(codegen_error(format!(
                        "OutOfBounds takes 2 arguments, got {}",
                        args.len()
                    )));
                }
                let form = CtorArgs::Tuple(args.to_vec());
                return self.gen_ctor(ctx, name, &form);
            }
            "InvalidUtf8" => {
                if args.len() != 1 {
                    return Err(codegen_error(format!(
                        "InvalidUtf8 takes 1 argument, got {}",
                        args.len()
                    )));
                }
                let form = CtorArgs::Tuple(args.to_vec());
                return self.gen_ctor(ctx, name, &form);
            }
            "Ok" | "Err" | "Some" => {
                if args.len() != 1 {
                    return Err(codegen_error(format!(
                        "{name} takes 1 argument, got {}",
                        args.len()
                    )));
                }
                let form = CtorArgs::Tuple(args.to_vec());
                return self.gen_ctor(ctx, name, &form);
            }
            "None" => {
                if !args.is_empty() {
                    return Err(codegen_error(format!(
                        "None takes 0 arguments, got {}",
                        args.len()
                    )));
                }
                return self.gen_ctor(ctx, "None", &CtorArgs::Unit);
            }
            name if conversion_target(name).is_some() => {
                // Checked integer conversion `w(x)`: runtime
                // range test (trap 101), then canonicalise.
                if args.len() != 1 {
                    return Err(codegen_error(format!(
                        "integer conversion `{name}(...)` takes 1 argument, got {}",
                        args.len()
                    )));
                }
                let target = conversion_target(name).unwrap();
                let arg = &args[0];
                let src_ty = if literal_int_value(arg).is_some() {
                    if is_u64_magnitude_literal(arg) {
                        TyKind::Int {
                            signed: false,
                            width: 64,
                        }
                    } else {
                        TyKind::I64
                    }
                } else {
                    let t = self.infer(ctx, arg)?;
                    if int_parts(&t).is_none() {
                        return Err(codegen_error(format!(
                            "integer conversion `{name}(...)` requires an integer operand, got `{}`",
                            vty_name(&t)
                        )));
                    }
                    t
                };
                self.gen_expr(ctx, arg)?;
                self.gen_check_conversion(RAX, &src_ty, &target);
                self.gen_normalize_int(RAX, &target);
                return Ok(());
            }
            _ => {}
        }
        let callee = self
            .find_fn(name)
            .ok_or_else(|| codegen_error(format!("call to undefined fn `{name}`()")))?
            .clone();
        if args.len() != callee.params.len() {
            return Err(codegen_error(format!(
                "call to `{name}`() takes {} argument(s), got {}",
                callee.params.len(),
                args.len()
            )));
        }
        // Light argument type check when inferable (empty array
        // literals are exempt: their element type is unknown).
        for (arg, p) in args.iter().zip(callee.params.iter()) {
            let pt = resolve_ty(&p.ty, &self.struct_names, &self.enum_names, "parameter")?;
            self.check_int_value(ctx, &pt, arg, "call argument")?;
            if matches!(arg, Expr::ArrayLit(e) if e.is_empty()) {
                continue;
            }
            if let Ok(at) = self.infer(ctx, arg) {
                if !self.type_compatible(&at, &pt, arg) {
                    return Err(codegen_error(format!(
                        "argument to `{}`() parameter `{}` has type `{}` (expected `{}`)",
                        name,
                        p.name,
                        vty_name(&at),
                        vty_name(&pt)
                    )));
                }
            }
        }
        for (arg, p) in args.iter().zip(callee.params.iter()) {
            self.gen_expr(ctx, arg)?;
            let pt = resolve_ty(&p.ty, &self.struct_names, &self.enum_names, "parameter")?;
            self.gen_normalize_int(RAX, &pt);
            self.asm.push_r64(RAX);
        }
        for i in (0..args.len()).rev() {
            self.asm.pop_r64(ARG_REGS[i]);
        }
        self.asm.call(bare_item_name(name));
        Ok(())
    }

    /// `argv_get(i) -> Result<str, ArgvError>` (BUILTIN-IO
    /// SS3.0/BIO-ARGV*): checked accessor over the OS argv array
    /// parked at entry. Out-of-range (including negative) yields
    /// `Err(.OutOfBounds(i, argc))`, OS bytes that are not valid
    /// UTF-8 yield `Err(.InvalidUtf8(i))` — both ordinary `Err`
    /// values, never traps, validated lazily per accessed index
    /// only. On success the OS bytes are copied (with a full
    /// UTF-8 scalar validation: no overlongs, surrogates, or
    /// out-of-range codepoints) into a fresh arena `str` buffer
    /// and wrapped in `Ok(..)`; arena exhaustion on that copy (or
    /// on the `Result` record) is the only trap path, as with
    /// `read_file`.
    ///
    /// Registers: R13 = index (dead on the success path), R14 =
    /// argc then OS string pointer, R15 = cursor, R8 = byte
    /// offset/length, R9 = lead byte / copy destination, R10 =
    /// continuation-byte temp. `gen_bump_alloc_inplace` preserves
    /// R8/R9/R13-R15, which the copy path relies on.
    fn gen_argv_get(&mut self, ctx: &mut FnCtx, index: &Expr) -> Result<()> {
        let l_oob = self.new_label("__s0_L");
        let l_invalid = self.new_label("__s0_L");
        let l_top = self.new_label("__s0_L");
        let l_ascii = self.new_label("__s0_L");
        let l_two = self.new_label("__s0_L");
        let l_three = self.new_label("__s0_L");
        let l_three_e0 = self.new_label("__s0_L");
        let l_three_ed = self.new_label("__s0_L");
        let l_three_c2 = self.new_label("__s0_L");
        let l_four = self.new_label("__s0_L");
        let l_four_f0 = self.new_label("__s0_L");
        let l_four_f4 = self.new_label("__s0_L");
        let l_four_c2 = self.new_label("__s0_L");
        let l_four_c3 = self.new_label("__s0_L");
        let l_valid = self.new_label("__s0_L");
        let l_copy_top = self.new_label("__s0_L");
        let l_copy_done = self.new_label("__s0_L");
        let l_end = self.new_label("__s0_L");

        self.gen_expr(ctx, index)?;
        self.asm.mov_r64_r64(R13, RAX); // index
        self.emit_load_argc(R14); // R14 = argc
        self.asm.cmp_r64_imm(R13, 0);
        self.asm.jcc(CC_L, &l_oob); // negative index
        self.asm.cmp_r64_r64(R13, R14);
        self.asm.jcc(CC_AE, &l_oob); // index >= argc (unsigned; i >= 0 here)
        // OS string pointer: argv[index] via the parked array ptr.
        self.emit_arena_base(R15);
        self.asm.mov_r64_load(R15, R15, 8); // &argv[0]
        self.asm.mov_r64_r64(RAX, R13);
        self.asm.shl_r64_imm(RAX, 3);
        self.asm.add_r64_r64(RAX, R15);
        self.asm.mov_r64_load(R14, RAX, 0); // OS bytes ptr
        self.asm.test_r64_r64(R14, R14);
        self.asm.jcc(CC_E, &l_invalid); // defensive: kernel never yields NULL here
        // Validate UTF-8 + measure length: R15 cursor, R8 offset.
        self.asm.mov_r64_r64(R15, R14);
        self.asm.mov_r64_imm(R8, 0);
        self.asm.label(&l_top);
        self.asm.movzx_r64_load_byte(R9, R15, 0); // lead byte
        self.asm.test_r64_r64(R9, R9);
        self.asm.jcc(CC_E, &l_valid); // NUL terminator: R8 = byte length
        self.asm.cmp_r64_imm(R9, 0x80);
        self.asm.jcc(CC_B, &l_ascii); // ASCII
        self.asm.cmp_r64_imm(R9, 0xC2);
        self.asm.jcc(CC_B, &l_invalid); // 80..BF stray continuation, C0/C1 overlong
        self.asm.cmp_r64_imm(R9, 0xE0);
        self.asm.jcc(CC_B, &l_two);
        self.asm.cmp_r64_imm(R9, 0xF0);
        self.asm.jcc(CC_B, &l_three);
        self.asm.cmp_r64_imm(R9, 0xF5);
        self.asm.jcc(CC_B, &l_four);
        self.asm.jmp(&l_invalid); // F5..FF lead
        self.asm.label(&l_ascii);
        self.asm.inc_r64(R15);
        self.asm.inc_r64(R8);
        self.asm.jmp(&l_top);
        // 2-byte: lead C2..DF, one continuation 80..BF. Continuation
        // loads stop at the NUL terminator at the latest, so a
        // truncated sequence is rejected without reading past it.
        self.asm.label(&l_two);
        self.asm.movzx_r64_load_byte(R10, R15, 1);
        self.asm.cmp_r64_imm(R10, 0x80);
        self.asm.jcc(CC_B, &l_invalid);
        self.asm.cmp_r64_imm(R10, 0xBF);
        self.asm.jcc(CC_A, &l_invalid);
        self.asm.add_r64_imm(R15, 2);
        self.asm.add_r64_imm(R8, 2);
        self.asm.jmp(&l_top);
        // 3-byte: lead E0..EF; first continuation is A0..BF for E0
        // (overlong), 80..9F for ED (surrogates), else 80..BF.
        self.asm.label(&l_three);
        self.asm.movzx_r64_load_byte(R10, R15, 1);
        self.asm.cmp_r64_imm(R9, 0xE0);
        self.asm.jcc(CC_E, &l_three_e0);
        self.asm.cmp_r64_imm(R9, 0xED);
        self.asm.jcc(CC_E, &l_three_ed);
        self.asm.cmp_r64_imm(R10, 0x80);
        self.asm.jcc(CC_B, &l_invalid);
        self.asm.cmp_r64_imm(R10, 0xBF);
        self.asm.jcc(CC_A, &l_invalid);
        self.asm.jmp(&l_three_c2);
        self.asm.label(&l_three_e0);
        self.asm.cmp_r64_imm(R10, 0xA0);
        self.asm.jcc(CC_B, &l_invalid);
        self.asm.cmp_r64_imm(R10, 0xBF);
        self.asm.jcc(CC_A, &l_invalid);
        self.asm.jmp(&l_three_c2);
        self.asm.label(&l_three_ed);
        self.asm.cmp_r64_imm(R10, 0x80);
        self.asm.jcc(CC_B, &l_invalid);
        self.asm.cmp_r64_imm(R10, 0x9F);
        self.asm.jcc(CC_A, &l_invalid);
        self.asm.label(&l_three_c2);
        self.asm.movzx_r64_load_byte(R10, R15, 2);
        self.asm.cmp_r64_imm(R10, 0x80);
        self.asm.jcc(CC_B, &l_invalid);
        self.asm.cmp_r64_imm(R10, 0xBF);
        self.asm.jcc(CC_A, &l_invalid);
        self.asm.add_r64_imm(R15, 3);
        self.asm.add_r64_imm(R8, 3);
        self.asm.jmp(&l_top);
        // 4-byte: lead F0..F4; first continuation is 90..BF for F0
        // (overlong), 80..8F for F4 (> U+10FFFF), else 80..BF.
        self.asm.label(&l_four);
        self.asm.movzx_r64_load_byte(R10, R15, 1);
        self.asm.cmp_r64_imm(R9, 0xF0);
        self.asm.jcc(CC_E, &l_four_f0);
        self.asm.cmp_r64_imm(R9, 0xF4);
        self.asm.jcc(CC_E, &l_four_f4);
        self.asm.cmp_r64_imm(R10, 0x80);
        self.asm.jcc(CC_B, &l_invalid);
        self.asm.cmp_r64_imm(R10, 0xBF);
        self.asm.jcc(CC_A, &l_invalid);
        self.asm.jmp(&l_four_c2);
        self.asm.label(&l_four_f0);
        self.asm.cmp_r64_imm(R10, 0x90);
        self.asm.jcc(CC_B, &l_invalid);
        self.asm.cmp_r64_imm(R10, 0xBF);
        self.asm.jcc(CC_A, &l_invalid);
        self.asm.jmp(&l_four_c2);
        self.asm.label(&l_four_f4);
        self.asm.cmp_r64_imm(R10, 0x80);
        self.asm.jcc(CC_B, &l_invalid);
        self.asm.cmp_r64_imm(R10, 0x8F);
        self.asm.jcc(CC_A, &l_invalid);
        self.asm.label(&l_four_c2);
        self.asm.movzx_r64_load_byte(R10, R15, 2);
        self.asm.cmp_r64_imm(R10, 0x80);
        self.asm.jcc(CC_B, &l_invalid);
        self.asm.cmp_r64_imm(R10, 0xBF);
        self.asm.jcc(CC_A, &l_invalid);
        self.asm.label(&l_four_c3);
        self.asm.movzx_r64_load_byte(R10, R15, 3);
        self.asm.cmp_r64_imm(R10, 0x80);
        self.asm.jcc(CC_B, &l_invalid);
        self.asm.cmp_r64_imm(R10, 0xBF);
        self.asm.jcc(CC_A, &l_invalid);
        self.asm.add_r64_imm(R15, 4);
        self.asm.add_r64_imm(R8, 4);
        self.asm.jmp(&l_top);
        // Valid: copy the OS bytes into a fresh arena str buffer.
        self.asm.label(&l_valid);
        self.asm.mov_r64_r64(RAX, R8);
        self.asm.add_r64_imm(RAX, 9); // header + bytes + NUL
        self.gen_bump_alloc_inplace(); // RAX = buffer (traps 101 if exhausted)
        self.asm.mov_r64_r64(R13, RAX); // buffer (index dead here)
        self.asm.mov_r64_store(R13, 0, R8); // len header
        self.asm.mov_r64_r64(R15, R14); // src = OS bytes
        self.asm.mov_r64_r64(R9, R13);
        self.asm.add_r64_imm(R9, 8); // dst cursor
        self.asm.label(&l_copy_top);
        self.asm.test_r64_r64(R8, R8);
        self.asm.jcc(CC_E, &l_copy_done);
        self.asm.movzx_r64_load_byte(RAX, R15, 0);
        self.asm.store_byte_r64(R9, RAX);
        self.asm.inc_r64(R15);
        self.asm.inc_r64(R9);
        self.asm.dec_r64(R8);
        self.asm.jmp(&l_copy_top);
        self.asm.label(&l_copy_done);
        self.asm.store_byte_imm(R9, 0);
        self.asm.mov_r64_r64(RAX, R13);
        self.asm.push_r64(RAX);
        self.emit_enum_record(0, 1, &[8]); // Ok(str)
        self.asm.jmp(&l_end);
        // Err(.OutOfBounds(i, argc)): R13/R14 still hold i/argc.
        self.asm.label(&l_oob);
        self.asm.push_r64(R13);
        self.asm.push_r64(R14);
        self.emit_enum_record(0, 2, &[8, 16]);
        self.asm.push_r64(RAX);
        self.emit_enum_record(1, 1, &[8]); // Err(..)
        self.asm.jmp(&l_end);
        // Err(.InvalidUtf8(i))
        self.asm.label(&l_invalid);
        self.asm.push_r64(R13);
        self.emit_enum_record(1, 2, &[8]);
        self.asm.push_r64(RAX);
        self.emit_enum_record(1, 1, &[8]); // Err(..)
        self.asm.label(&l_end);
        Ok(())
    }

    /// `read_file(path)`: openat(O_RDONLY) + read loop into a fresh
    /// bump buffer `[len][bytes][NUL]`, capped at READ_CAP bytes.
    /// Traps 101 on open/read/close error or oversize files.
    ///
    /// Allocation is exact where the size is knowable up front: a
    /// regular file is sized with `fstat` (BOOT-tier syscall 5;
    /// `st_size` at `stat` offset 48, `st_mode` at offset 24) and
    /// bump-allocates `size + 16` bytes (the allocator aligns the
    /// request to 8), instead of the old fixed `READ_CAP + 9`
    /// charge for every read. A regular file larger than READ_CAP
    /// traps 101 before allocating, as before. Non-regular files,
    /// zero-size regular files (a truly empty file or a size-less
    /// pseudo-file such as procfs, whose reported size cannot be
    /// trusted), and `fstat` failures fall back to the old
    /// max-size buffer; that fallback buffer is `READ_CAP + 9`
    /// bytes with limit `buf + 8 + READ_CAP`, so it too covers
    /// files up to the full cap (the allocation's spare bytes
    /// take the 1-byte limit probe and the NUL), at a transient
    /// `READ_CAP + 9` bump charge that the end-of-read rewind
    /// below reduces to the exact rounded size. On that path
    /// (and if a regular file shrank since the `fstat`) the bump
    /// cursor is rewound at the end to `buf + align8(len + 16)`,
    /// so the net arena charge is the exact rounded size either
    /// way. The read loop is bounded by
    /// a limit pointer in R9 (preserved by `gen_bump_alloc_inplace`
    /// and by syscalls): `buf + alloc - 1` on the exact path
    /// (reserving the NUL), `buf + 8 + READ_CAP` on the fallback
    /// path (whose spare byte takes the probe + NUL). Reaching the
    /// limit probes one more byte: EOF finishes, anything else
    /// (more data, or an error) traps 101 — so a file of exactly
    /// READ_CAP bytes succeeds and READ_CAP+1 traps, as before.
    fn gen_read_file(&mut self, ctx: &mut FnCtx, path: &Expr) -> Result<()> {
        self.gen_expr(ctx, path)?;
        self.asm.mov_r64_r64(R15, RAX); // path buffer
        self.asm.mov_r64_imm(RAX, 257); // SYS_openat
        self.asm.mov_r64_imm(RDI, -100); // AT_FDCWD
        self.asm.mov_r64_r64(RSI, R15);
        self.asm.add_r64_imm(RSI, 8);
        self.asm.mov_r64_imm(RDX, 0); // O_RDONLY
        self.asm.mov_r64_imm(R10, 0);
        self.asm.syscall();
        self.asm.test_r64_r64(RAX, RAX);
        self.asm.jcc(CC_S, TRAP_LABEL);
        self.asm.mov_r64_r64(R13, RAX); // fd
        let l_fallback = self.new_label("__s0_L");
        let l_top = self.new_label("__s0_L");
        let l_done = self.new_label("__s0_L");
        let l_read = self.new_label("__s0_L");
        // Size the file with fstat into a 144-byte stack buffer
        // (`struct stat` on x86-64 Linux is 144 bytes).
        self.asm.sub_r64_imm(RSP, 144);
        self.asm.mov_r64_imm(RAX, 5); // SYS_fstat
        self.asm.mov_r64_r64(RDI, R13);
        self.asm.mov_r64_r64(RSI, RSP);
        self.asm.syscall();
        self.asm.test_r64_r64(RAX, RAX);
        self.asm.jcc(CC_S, &l_fallback); // fstat failed -> fallback
        self.asm.mov_r64_load(R8, RSP, 48); // st_size
        self.asm.mov_r64_load(R9, RSP, 24); // st_mode (+ st_uid above)
        self.asm.and_r64_imm(R9, 0xF000); // S_IFMT
        self.asm.cmp_r64_imm(R9, 0x8000); // S_IFREG
        self.asm.jcc(CC_NE, &l_fallback); // not a regular file
        self.asm.test_r64_r64(R8, R8);
        self.asm.jcc(CC_S, TRAP_LABEL); // negative size (cannot happen)
        self.asm.jcc(CC_E, &l_fallback); // zero size: trust no reported size
        self.asm.cmp_r64_imm(R8, READ_CAP);
        self.asm.jcc(CC_A, TRAP_LABEL); // oversize: trap before allocating
        self.asm.add_r64_imm(RSP, 144);
        self.asm.mov_r64_r64(R9, R8); // size (preserved by bump_alloc)
        self.asm.mov_r64_r64(RAX, R8);
        self.asm.add_r64_imm(RAX, 16); // exact request; allocator aligns
        self.gen_bump_alloc_inplace();
        self.asm.mov_r64_r64(R14, RAX); // buf
        self.asm.mov_r64_r64(R15, R14);
        self.asm.add_r64_imm(R15, 8); // cursor
        // Limit = buf + align8(size + 16) - 1 (reserve the NUL).
        self.asm.add_r64_imm(R9, 16);
        self.asm.and_r64_imm(R9, -8);
        self.asm.add_r64_r64(R9, R14);
        self.asm.sub_r64_imm(R9, 1);
        self.asm.jmp(&l_top);
        // Fallback: old max-size buffer (rsp still holds the stat
        // scratch on every path that lands here).
        self.asm.label(&l_fallback);
        self.asm.add_r64_imm(RSP, 144);
        self.asm.mov_r64_imm(RAX, READ_CAP + 9);
        self.gen_bump_alloc_inplace();
        self.asm.mov_r64_r64(R14, RAX); // buf
        self.asm.mov_r64_r64(R15, R14);
        self.asm.add_r64_imm(R15, 8); // cursor
        self.asm.mov_r64_r64(R9, R14);
        self.asm.add_r64_imm(R9, READ_CAP + 8); // limit (see doc)
        self.asm.label(&l_top);
        self.asm.mov_r64_r64(RDX, R9);
        self.asm.sub_r64_r64(RDX, R15); // remaining capacity
        self.asm.jcc(CC_NE, &l_read);
        // At the limit (the allocation has a spare byte here for
        // this probe + the NUL): a 1-byte probe distinguishes a
        // file ending exactly at the limit (EOF -> done) from one
        // with more data (oversize / grew since the fstat).
        self.asm.mov_r64_imm(RAX, 0); // SYS_read
        self.asm.mov_r64_r64(RDI, R13);
        self.asm.mov_r64_r64(RSI, R15);
        self.asm.mov_r64_imm(RDX, 1);
        self.asm.syscall();
        self.asm.test_r64_r64(RAX, RAX);
        self.asm.jcc(CC_E, &l_done);
        self.asm.jmp(TRAP_LABEL); // error or oversize byte
        self.asm.label(&l_read);
        self.asm.mov_r64_imm(RAX, 0); // SYS_read
        self.asm.mov_r64_r64(RDI, R13);
        self.asm.mov_r64_r64(RSI, R15);
        self.asm.syscall();
        self.asm.test_r64_r64(RAX, RAX);
        self.asm.jcc(CC_S, TRAP_LABEL);
        self.asm.jcc(CC_E, &l_done);
        self.asm.add_r64_r64(R15, RAX);
        self.asm.jmp(&l_top);
        self.asm.label(&l_done);
        self.asm.mov_r64_r64(RAX, R15);
        self.asm.sub_r64_r64(RAX, R14);
        self.asm.sub_r64_imm(RAX, 8);
        self.asm.mov_r64_store(R14, 0, RAX); // len header
        self.asm.store_byte_imm(R15, 0);
        self.asm.mov_r64_imm(RAX, 3); // SYS_close
        self.asm.mov_r64_r64(RDI, R13);
        self.asm.syscall();
        self.asm.test_r64_r64(RAX, RAX);
        self.asm.jcc(CC_S, TRAP_LABEL);
        // Rewind the bump cursor to the exact rounded charge
        // `align8(len + 16)` (a no-op when the exact path read a
        // full-size file; frees the tail on the fallback path and
        // when a regular file shrank since the fstat).
        self.asm.mov_r64_r64(RAX, R15);
        self.asm.sub_r64_r64(RAX, R14);
        self.asm.sub_r64_imm(RAX, 8); // len
        self.asm.add_r64_imm(RAX, 16);
        self.asm.and_r64_imm(RAX, -8);
        self.asm.mov_r64_r64(RBX, R14);
        self.asm.add_r64_r64(RBX, RAX);
        self.asm.mov_r64_r64(RAX, R14);
        Ok(())
    }

    /// `write_file(path, data)`: openat(O_WRONLY|O_CREAT|O_TRUNC,
    /// 0644) + write-all + close. Returns bytes written in RAX.
    /// Traps 101 on any IO error.
    fn gen_write_file(&mut self, ctx: &mut FnCtx, path: &Expr, data: &Expr) -> Result<()> {
        self.gen_expr(ctx, path)?;
        self.asm.push_r64(RAX);
        self.gen_expr(ctx, data)?;
        self.asm.mov_r64_r64(R14, RAX); // data buffer
        self.asm.pop_r64(R15); // path buffer
        self.asm.mov_r64_imm(RAX, 257); // SYS_openat
        self.asm.mov_r64_imm(RDI, -100); // AT_FDCWD
        self.asm.mov_r64_r64(RSI, R15);
        self.asm.add_r64_imm(RSI, 8);
        self.asm.mov_r64_imm(RDX, 577); // O_WRONLY|O_CREAT|O_TRUNC
        self.asm.mov_r64_imm(R10, 420); // 0644
        self.asm.syscall();
        self.asm.test_r64_r64(RAX, RAX);
        self.asm.jcc(CC_S, TRAP_LABEL);
        self.asm.mov_r64_r64(R13, RAX); // fd
        self.asm.mov_r64_r64(R15, R14);
        self.asm.add_r64_imm(R15, 8); // cursor
        self.asm.mov_r64_load(R8, R14, 0); // remaining
        self.asm.mov_r64_r64(R9, R8); // total (returned)
        self.emit_write_all(Some(R13));
        self.asm.mov_r64_imm(RAX, 3); // SYS_close
        self.asm.mov_r64_r64(RDI, R13);
        self.asm.syscall();
        self.asm.test_r64_r64(RAX, RAX);
        self.asm.jcc(CC_S, TRAP_LABEL);
        self.asm.mov_r64_r64(RAX, R9);
        Ok(())
    }

    /// Print a str value in RAX (bytes + `\n`) to stdout.
    fn gen_print_str_in_rax(&mut self) {
        self.asm.mov_r64_r64(R14, RAX);
        self.asm.mov_r64_r64(R15, R14);
        self.asm.add_r64_imm(R15, 8);
        self.asm.mov_r64_load(R8, R14, 0);
        self.emit_write_all(None);
        self.gen_write_payload(b"\n");
    }

    fn gen_print(&mut self, ctx: &mut FnCtx, args: &[Expr]) -> Result<()> {
        if args.len() != 1 {
            return Err(codegen_error(format!(
                "print takes 1 argument, got {}",
                args.len()
            )));
        }
        let arg = &args[0];
        if let Expr::Str(s) = arg {
            let mut payload = s.clone().into_bytes();
            payload.push(b'\n');
            self.gen_write_payload(&payload);
            return Ok(());
        }
        if matches!(arg, Expr::UInt(_)) {
            return Err(codegen_error(
                "integer literal exceeds `i64::MAX` in an unannotated `print` (unconstrained literals default to `i64`; assign it to a `u64` variable or wrap it in `u64(...)` first)",
            ));
        }
        let ty = self.infer(ctx, arg).unwrap_or(TyKind::I64);
        if ty == TyKind::Bytes {
            return Err(codegen_error(
                "print argument has type `Bytes` in the S0 subset (Bytes has no Display; print `len(b)`/`b[i]` or encode the bytes explicitly first)",
            ));
        }
        if ty == TyKind::Unit {
            return Err(codegen_error(
                "print argument has unit type in the S0 subset (expected i64/Bool/str/char)",
            ));
        }
        if matches!(ty, TyKind::Array(_) | TyKind::Struct(_) | TyKind::Enum(_) | TyKind::Option(_) | TyKind::Result(_, _) | TyKind::ArgvError) {
            return Err(codegen_error(format!(
                "print argument has aggregate type `{}` in the S0 subset (expected i64/Bool/str/char; print a field/element/len instead)",
                vty_name(&ty)
            )));
        }
        self.gen_expr(ctx, arg)?;
        match ty {
            TyKind::Bool => self.gen_print_bool(),
            TyKind::Str => self.gen_print_str_in_rax(),
            // char Display is the scalar itself, unquoted (TX-DISP):
            // UTF-8-encode it, then print like a str (+ `\n`).
            TyKind::Char => {
                self.gen_format_char_str();
                self.gen_print_str_in_rax();
            }
            _ => {
                let unsigned = matches!(ty, TyKind::Int { signed: false, .. });
                self.gen_print_int(ctx, unsigned)
            }
        }
        Ok(())
    }

    fn gen_write_payload(&mut self, payload: &[u8]) {
        let label = self.new_label("__s0_data");
        self.asm.data_label(&label, payload);
        self.asm.mov_r64_imm(RAX, 1); // SYS_write
        self.asm.mov_r64_imm(RDI, 1); // stdout
        self.asm.lea_r64_label(RSI, &label);
        self.asm.mov_r64_imm(RDX, payload.len() as i64);
        self.asm.syscall();
    }

    fn gen_print_bool(&mut self) {
        // RAX holds 0/1.
        let l_false = self.new_label("__s0_L");
        let l_end = self.new_label("__s0_L");
        self.asm.test_r64_r64(RAX, RAX);
        self.asm.jcc(CC_E, &l_false);
        self.gen_write_payload(b"true\n");
        self.asm.jmp(&l_end);
        self.asm.label(&l_false);
        self.gen_write_payload(b"false\n");
        self.asm.label(&l_end);
    }

    fn gen_print_int(&mut self, ctx: &FnCtx, unsigned: bool) {
        // Runtime itoa: RAX -> decimal + newline via one write(2).
        // Builds text backwards in the frame scratch buffer (unsigned
        // division so i64::MIN works). Clobbers caller-saved regs
        // only; locals live in [rbp - slot].
        let end_disp = -ctx.scratch_end;
        let l_pos = self.new_label("__s0_L");
        let l_loop = self.new_label("__s0_L");
        let l_done = self.new_label("__s0_L");
        self.asm.lea_r64_mem(RSI, RBP, end_disp);
        self.asm.mov_r64_imm(R8, 0);
        if unsigned {
            // `u64` values may set bit 63: print the unsigned
            // magnitude directly (the existing div loop is
            // unsigned) with no sign handling.
            self.asm.jmp(&l_pos);
        } else {
            self.asm.test_r64_r64(RAX, RAX);
            self.asm.jcc(CC_NS, &l_pos);
            self.asm.mov_r64_imm(R8, 1);
            self.asm.neg_r64(RAX);
        }
        self.asm.label(&l_pos);
        self.asm.dec_r64(RSI);
        self.asm.store_byte_imm(RSI, b'\n');
        self.asm.label(&l_loop);
        self.asm.xor_r64_r64(RDX, RDX);
        self.asm.mov_r64_imm(RCX, 10);
        self.asm.div_r64(RCX);
        self.asm.add_r64_imm(RDX, 48); // '0'
        self.asm.dec_r64(RSI);
        self.asm.store_byte_r64(RSI, RDX);
        self.asm.test_r64_r64(RAX, RAX);
        self.asm.jcc(CC_NE, &l_loop);
        self.asm.test_r64_r64(R8, R8);
        self.asm.jcc(CC_E, &l_done);
        self.asm.dec_r64(RSI);
        self.asm.store_byte_imm(RSI, b'-');
        self.asm.label(&l_done);
        self.asm.lea_r64_mem(RDX, RBP, end_disp);
        self.asm.sub_r64_r64(RDX, RSI);
        self.asm.mov_r64_imm(RDI, 1);
        self.asm.mov_r64_imm(RAX, 1); // SYS_write
        self.asm.syscall();
    }

    /// Lightweight type inference used only to (a) type `let`s
    /// without annotation, (b) choose the `print` runtime
    /// (itoa vs true/false vs str bytes), (c) validate builtin
    /// intrinsic arguments and struct/array element shapes, and
    /// (d) enforce the light annotation/argument/return checks
    /// where inference succeeds. Block tails are inferred with the
    /// block's own `let`s simulated (`block_tail_ty`). Not a
    /// substitute for a checker.
    fn infer(&self, ctx: &FnCtx, expr: &Expr) -> Result<TyKind> {
        match expr {
            Expr::Int(_) => Ok(TyKind::I64),
            Expr::UInt(v) => Err(codegen_error(format!(
                "integer literal `{v}` exceeds `i64::MAX`: unconstrained literals default to `i64`, so this is only valid in a `u64`-typed position (annotated `let`/parameter/return/field, or nested in a `u64` operation)"
            ))),
            Expr::Bool(_) => Ok(TyKind::Bool),
            Expr::Str(_) => Ok(TyKind::Str),
            Expr::Char(_) => Ok(TyKind::Char),
            Expr::Bytes(_) => Ok(TyKind::Bytes),
            Expr::Interp(parts) => {
                // Result is a str value; every hole must have a
                // Display type (integer widths/Bool/str/char).
                for part in parts {
                    if let InterpPart::Hole(e) = part {
                        let ht = self.infer(ctx, e)?;
                        if !matches!(
                            ht,
                            TyKind::I64 | TyKind::Int { .. } | TyKind::Bool | TyKind::Str | TyKind::Char
                        ) {
                            return Err(codegen_error(format!(
                                "interpolation hole has type `{}` which has no Display in the S0 subset (only integer widths, Bool, str and char holes are supported)",
                                vty_name(&ht)
                            )));
                        }
                    }
                }
                Ok(TyKind::Str)
            }
            Expr::Var(name) => match lookup(ctx, name) {
                Ok(info) => Ok(info.ty.clone()),
                Err(e) => {
                    if name == "None" {
                        Ok(TyKind::Option(Box::new(TyKind::I64)))
                    } else {
                        Err(e)
                    }
                }
            },
            Expr::Field { base, name } => {
                let bt = self.infer(ctx, base)?;
                let sname = match &bt {
                    TyKind::Struct(n) => n.clone(),
                    other => {
                        return Err(codegen_error(format!(
                            "field access `.{name}` on non-struct type `{}`",
                            vty_name(other)
                        )))
                    }
                };
                let (_, ft) = self.field_offset(&sname, name)?;
                Ok(ft)
            }
            Expr::Index { base, .. } => match self.infer(ctx, base)? {
                TyKind::Array(e) => Ok(*e),
                // Legacy seed rule: str indexing yields the byte as i64.
                TyKind::Str => Ok(TyKind::I64),
                // Bytes indexing yields u8 (TX-SLICE).
                TyKind::Bytes => Ok(TyKind::Int {
                    signed: false,
                    width: 8,
                }),
                other => Err(codegen_error(format!(
                    "indexing non-indexable type `{}`",
                    vty_name(&other)
                ))),
            },
            Expr::Slice { base, .. } => match self.infer(ctx, base)? {
                t @ (TyKind::Str | TyKind::Bytes | TyKind::Array(_)) => Ok(t),
                other => Err(codegen_error(format!(
                    "slicing non-sliceable type `{}`",
                    vty_name(&other)
                ))),
            },
            Expr::ArrayLit(elems) => {
                if elems.is_empty() {
                    // Element type unknown; defaults to i64. Callers
                    // with an annotation exempt the empty literal.
                    return Ok(TyKind::Array(Box::new(TyKind::I64)));
                }
                Ok(TyKind::Array(Box::new(self.array_elem_ty(ctx, elems)?)))
            }
            Expr::StructLit { name, .. } => {
                let bare = bare_item_name(name);
                if self.structs.iter().any(|(n, _)| n == bare) {
                    Ok(TyKind::Struct(bare.to_string()))
                } else {
                    Err(codegen_error(format!("unknown struct `{name}`")))
                }
            }
            Expr::Unary { op, expr } => {
                match op {
                    UnaryOp::Neg => {
                        // Literal operand: the negated value must
                        // fit the default `i64` (parser folds most
                        // `-lit` forms; this covers `-(lit)`).
                        if let Some(v) = literal_int_value(expr) {
                            let nv = -v;
                            if nv < i64::MIN as i128 || nv > i64::MAX as i128 {
                                return Err(codegen_error(format!(
                                    "integer literal `{v}` negated is out of range for the default `i64` type in fn `{}`()",
                                    ctx.name
                                )));
                            }
                            return Ok(TyKind::I64);
                        }
                        let t = self.infer(ctx, expr)?;
                        if int_parts(&t).is_none() {
                            return Err(codegen_error(format!(
                                "unary `-` requires an integer operand in the S0 subset, got `{}`",
                                vty_name(&t)
                            )));
                        }
                        Ok(t)
                    }
                    UnaryOp::Not => {
                        let t = self.infer(ctx, expr)?;
                        if matches!(t, TyKind::Str | TyKind::Char | TyKind::Bytes | TyKind::Array(_) | TyKind::Struct(_) | TyKind::Enum(_) | TyKind::Option(_) | TyKind::Result(_, _) | TyKind::ArgvError) {
                            return Err(codegen_error(format!(
                                "unary `!` requires an i64/Bool operand in the S0 subset, got `{}`",
                                vty_name(&t)
                            )));
                        }
                        Ok(TyKind::Bool)
                    }
                }
            }
            Expr::Binary { op, left, right } => {
                let lt = self.infer(ctx, left).ok();
                let rt = self.infer(ctx, right).ok();
                if lt == Some(TyKind::Char) || rt == Some(TyKind::Char) {
                    if lt != Some(TyKind::Char) || rt != Some(TyKind::Char) {
                        return Err(codegen_error(
                            "char operation with non-char operand in the S0 subset (char is distinct from str/i64)",
                        ));
                    }
                    return match op {
                        BinOp::Eq | BinOp::Ne | BinOp::Lt | BinOp::Le | BinOp::Gt | BinOp::Ge => {
                            Ok(TyKind::Bool)
                        }
                        _ => Err(codegen_error(
                            "arithmetic on char values is outside the S0 subset (char supports only comparisons)",
                        )),
                    };
                }
                if lt == Some(TyKind::Bytes) || rt == Some(TyKind::Bytes) {
                    if lt != Some(TyKind::Bytes) || rt != Some(TyKind::Bytes) {
                        return Err(codegen_error(
                            "Bytes operation with non-Bytes operand in the S0 subset (Bytes is distinct from str)",
                        ));
                    }
                    return match op {
                        BinOp::Eq | BinOp::Ne => Ok(TyKind::Bool),
                        _ => Err(codegen_error(
                            "Bytes operator outside the S0 subset (only `==`/`!=` on Bytes)",
                        )),
                    };
                }
                if lt == Some(TyKind::Str) || rt == Some(TyKind::Str) {
                    if lt != Some(TyKind::Str) || rt != Some(TyKind::Str) {
                        return Err(codegen_error(
                            "string operation with non-string operand in the S0 subset",
                        ));
                    }
                    return match op {
                        BinOp::Add => Ok(TyKind::Str),
                        BinOp::Eq | BinOp::Ne => Ok(TyKind::Bool),
                        _ => Err(codegen_error(
                            "string ordering/arithmetic operator outside the S0 subset (only `+`, `==`, `!=` on str)",
                        )),
                    };
                }
                if matches!(lt, Some(TyKind::Array(_)) | Some(TyKind::Struct(_)) | Some(TyKind::Enum(_)) | Some(TyKind::Option(_)) | Some(TyKind::Result(_, _)) | Some(TyKind::ArgvError))
                    || matches!(rt, Some(TyKind::Array(_)) | Some(TyKind::Struct(_)) | Some(TyKind::Enum(_)) | Some(TyKind::Option(_)) | Some(TyKind::Result(_, _)) | Some(TyKind::ArgvError))
                {
                    return Err(codegen_error(
                        "binary operator on Array/struct/enum value in the S0 subset",
                    ));
                }
                match op {
                    BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div | BinOp::Mod => {
                        if lt == Some(TyKind::Bool) || rt == Some(TyKind::Bool) {
                            return Err(codegen_error(
                                "arithmetic requires integer operands in the S0 subset (Bool operand)",
                            ));
                        }
                        Ok(self
                            .resolve_int_operands(ctx, left, right)?
                            .unwrap_or(TyKind::I64))
                    }
                    BinOp::Eq | BinOp::Ne | BinOp::Lt | BinOp::Le | BinOp::Gt | BinOp::Ge => {
                        if lt == Some(TyKind::Bool) || rt == Some(TyKind::Bool) {
                            // Bool comparisons: no width resolution.
                            if !(lt == Some(TyKind::Bool) && rt == Some(TyKind::Bool)) {
                                // Keep the seed's permissive light
                                // typing for mixed Bool/int compares.
                            }
                            return Ok(TyKind::Bool);
                        }
                        let _ = self.resolve_int_operands(ctx, left, right)?;
                        Ok(TyKind::Bool)
                    }
                    _ => Ok(TyKind::Bool),
                }
            }
            Expr::Call { name, args } => match name.as_str() {
                "print" => Err(codegen_error(
                    "print(...) is a statement in the S0 subset, not a value",
                )),
                "len" => {
                    if args.len() != 1 {
                        return Err(codegen_error(format!(
                            "len takes 1 argument, got {}",
                            args.len()
                        )));
                    }
                    match self.infer(ctx, &args[0])? {
                        TyKind::Str | TyKind::Bytes | TyKind::Array(_) => Ok(TyKind::I64),
                        other => Err(codegen_error(format!(
                            "len argument must be str/Bytes/Array, got `{}`",
                            vty_name(&other)
                        ))),
                    }
                }
                "bump_alloc" => {
                    if args.len() != 1 {
                        return Err(codegen_error(format!(
                            "bump_alloc takes 1 argument, got {}",
                            args.len()
                        )));
                    }
                    Ok(TyKind::I64)
                }
                "read_file" => {
                    if args.len() != 1 {
                        return Err(codegen_error(format!(
                            "read_file takes 1 argument, got {}",
                            args.len()
                        )));
                    }
                    if self.infer(ctx, &args[0])? != TyKind::Str {
                        return Err(codegen_error("read_file path must be str"));
                    }
                    Ok(TyKind::Str)
                }
                "write_file" => {
                    if args.len() != 2 {
                        return Err(codegen_error(format!(
                            "write_file takes 2 arguments, got {}",
                            args.len()
                        )));
                    }
                    for a in args {
                        if self.infer(ctx, a)? != TyKind::Str {
                            return Err(codegen_error("write_file arguments must be str"));
                        }
                    }
                    Ok(TyKind::I64)
                }
                "argv_len" => {
                    if !args.is_empty() {
                        return Err(codegen_error(format!(
                            "argv_len takes 0 arguments, got {}",
                            args.len()
                        )));
                    }
                    Ok(TyKind::I64)
                }
                "argv_get" => {
                    if args.len() != 1 {
                        return Err(codegen_error(format!(
                            "argv_get takes 1 argument, got {}",
                            args.len()
                        )));
                    }
                    if self.infer(ctx, &args[0])? != TyKind::I64 {
                        return Err(codegen_error("argv_get index must be i64"));
                    }
                    Ok(TyKind::Result(
                        Box::new(TyKind::Str),
                        Box::new(self.argv_error_ty()),
                    ))
                }
                "OutOfBounds" => {
                    // Bare `OutOfBounds(i, n)` spelling of the
                    // `.OutOfBounds` ArgvError constructor.
                    if args.len() != 2 {
                        return Err(codegen_error(format!(
                            "OutOfBounds takes 2 arguments, got {}",
                            args.len()
                        )));
                    }
                    for a in args {
                        let at = self.infer_or_u64_literal(ctx, a)?;
                        if int_parts(&at).is_none() {
                            return Err(codegen_error(format!(
                                "constructor `OutOfBounds` payload must be i64, got `{}`",
                                vty_name(&at)
                            )));
                        }
                    }
                    Ok(self.argv_error_ty())
                }
                "InvalidUtf8" => {
                    if args.len() != 1 {
                        return Err(codegen_error(format!(
                            "InvalidUtf8 takes 1 argument, got {}",
                            args.len()
                        )));
                    }
                    let at = self.infer_or_u64_literal(ctx, &args[0])?;
                    if int_parts(&at).is_none() {
                        return Err(codegen_error(format!(
                            "constructor `InvalidUtf8` payload must be i64, got `{}`",
                            vty_name(&at)
                        )));
                    }
                    Ok(self.argv_error_ty())
                }
                "Some" => {
                    if args.len() != 1 {
                        return Err(codegen_error(format!("Some takes 1 argument, got {}", args.len())));
                    }
                    Ok(TyKind::Option(Box::new(self.infer(ctx, &args[0])?)))
                }
                "Ok" => {
                    if args.len() != 1 {
                        return Err(codegen_error(format!("Ok takes 1 argument, got {}", args.len())));
                    }
                    Ok(TyKind::Result(Box::new(self.infer(ctx, &args[0])?), Box::new(TyKind::I64)))
                }
                "Err" => {
                    if args.len() != 1 {
                        return Err(codegen_error(format!("Err takes 1 argument, got {}", args.len())));
                    }
                    Ok(TyKind::Result(Box::new(TyKind::I64), Box::new(self.infer(ctx, &args[0])?)))
                }
                "None" => {
                    if !args.is_empty() {
                        return Err(codegen_error(format!("None takes 0 arguments, got {}", args.len())));
                    }
                    Ok(TyKind::Option(Box::new(TyKind::I64)))
                }
                "i8" | "i16" | "i32" | "i64" | "u8" | "u16" | "u32" | "u64" => {
                    if args.len() != 1 {
                        return Err(codegen_error(format!(
                            "integer conversion `{name}(...)` takes 1 argument, got {}",
                            args.len()
                        )));
                    }
                    let target = conversion_target(name).unwrap();
                    if literal_int_value(&args[0]).is_none() {
                        let at = self.infer(ctx, &args[0])?;
                        if int_parts(&at).is_none() {
                            return Err(codegen_error(format!(
                                "integer conversion `{name}(...)` requires an integer operand, got `{}`",
                                vty_name(&at)
                            )));
                        }
                    }
                    Ok(target)
                }
                _ => {
                    let callee = self.find_fn(name).ok_or_else(|| {
                        codegen_error(format!("call to undefined fn `{name}`()"))
                    })?;
                    if args.len() != callee.params.len() {
                        return Err(codegen_error(format!(
                            "call to `{name}`() takes {} argument(s), got {}",
                            callee.params.len(),
                            args.len()
                        )));
                    }
                    ret_ty_kind(&callee.ret, name, &self.struct_names, &self.enum_names)
                }
            },
            Expr::If { then, els, .. } => {
                let tt = self.block_tail_ty(ctx, then)?;
                match els {
                    Some(Else::Block(b)) => {
                        let et = self.block_tail_ty(ctx, b)?;
                        Ok(if tt != TyKind::Unit { tt } else { et })
                    }
                    Some(Else::If(e)) => {
                        let et = self.infer(ctx, e)?;
                        Ok(if tt != TyKind::Unit { tt } else { et })
                    }
                    None => Ok(tt),
                }
            }
            Expr::Block(b) => self.block_tail_ty(ctx, b),
            Expr::Unit => Ok(TyKind::Unit),
            Expr::Fail(inner) => {
                let (_, err) = match &ctx.ret_ty {
                    TyKind::Result(ok, err) => ((**ok).clone(), (**err).clone()),
                    other => {
                        return Err(codegen_error(format!(
                            "`fail` outside a Result-returning fn in the S0 subset (fn `{}`() returns `{}`)",
                            ctx.name,
                            vty_name(other)
                        )))
                    }
                };
                let it = self.infer_or_u64_literal(ctx, inner)?;
                if !self.type_compatible(&it, &err, inner) {
                    return Err(codegen_error(format!(
                        "`fail` value type `{}` does not match fn `{}`() error type `{}`",
                        vty_name(&it),
                        ctx.name,
                        vty_name(&err)
                    )));
                }
                Ok(TyKind::Unit)
            }
            Expr::Try(inner) => {
                let t = self.infer(ctx, inner)?;
                let (ok, err) = match &t {
                    TyKind::Result(ok, err) => ((**ok).clone(), (**err).clone()),
                    TyKind::Option(_) => {
                        return Err(codegen_error(
                            "`?` does not apply to Option in the S0 subset (`?` requires a Result value)",
                        ))
                    }
                    other => {
                        return Err(codegen_error(format!(
                            "`?` requires a Result value in the S0 subset, got `{}`",
                            vty_name(other)
                        )))
                    }
                };
                match &ctx.ret_ty {
                    TyKind::Result(_, ferr) => {
                        if (**ferr).clone() != err {
                            return Err(codegen_error(format!(
                                "`?` error type `{}` does not match enclosing fn `{}`() error type `{}` (identity From only in the S0 subset)",
                                vty_name(&err),
                                ctx.name,
                                vty_name(ferr)
                            )));
                        }
                    }
                    other => {
                        return Err(codegen_error(format!(
                            "`?` outside a Result-returning fn in the S0 subset (fn `{}`() returns `{}`)",
                            ctx.name,
                            vty_name(other)
                        )))
                    }
                }
                Ok(ok)
            }
            Expr::Ctor { name, args } => {
                let (disp, variant, _, builtin) = self.resolve_ctor(name, args)?;
                if builtin.is_none() {
                    match args {
                        CtorArgs::Tuple(a) => {
                            for (arg, (_, pty)) in a.iter().zip(variant.fields.iter()) {
                                let at = self.infer_or_u64_literal(ctx, arg)?;
                                if !self.type_compatible(&at, pty, arg) {
                                    return Err(codegen_error(format!(
                                        "constructor `.{name}` payload argument has type `{}` (expected `{}`)",
                                        vty_name(&at),
                                        vty_name(pty)
                                    )));
                                }
                            }
                        }
                        CtorArgs::Struct(fields) => {
                            for (fname, fexpr) in fields {
                                let pty = variant
                                    .fields
                                    .iter()
                                    .find(|(n, _)| n.as_deref() == Some(fname.as_str()))
                                    .map(|(_, t)| t.clone())
                                    .ok_or_else(|| {
                                        codegen_error(format!(
                                            "constructor `.{name}` has no field `{fname}`"
                                        ))
                                    })?;
                                let at = self.infer_or_u64_literal(ctx, fexpr)?;
                                if !self.type_compatible(&at, &pty, fexpr) {
                                    return Err(codegen_error(format!(
                                        "constructor `.{name}` field `{fname}` has type `{}` (expected `{}`)",
                                        vty_name(&at),
                                        vty_name(&pty)
                                    )));
                                }
                            }
                        }
                        CtorArgs::Unit => {}
                    }
                    Ok(TyKind::Enum(disp))
                } else {
                    // Arity per-variant was already checked by
                    // `resolve_ctor` (`ctor_form_fits`): 1 payload
                    // for Some/Ok/Err/InvalidUtf8, 2 for
                    // OutOfBounds. `arg0` is the first payload.
                    let arg0 = match args {
                        CtorArgs::Tuple(a) if !a.is_empty() => &a[0],
                        _ => {
                            return Err(codegen_error(format!(
                                "builtin constructor `.{name}` takes a payload argument in the S0 subset"
                            )))
                        }
                    };
                    match builtin.as_deref() {
                        Some("Some") => {
                            let a = self.infer_or_u64_literal(ctx, arg0)?;
                            Ok(TyKind::Option(Box::new(a)))
                        }
                        Some("Ok") => {
                            let a = self.infer_or_u64_literal(ctx, arg0)?;
                            Ok(TyKind::Result(Box::new(a), Box::new(TyKind::I64)))
                        }
                        Some("Err") => {
                            let a = self.infer_or_u64_literal(ctx, arg0)?;
                            Ok(TyKind::Result(Box::new(TyKind::I64), Box::new(a)))
                        }
                        Some("OutOfBounds") => {
                            // `.OutOfBounds(i, n)`: both payloads i64
                            // (BUILTIN-IO SS1). `arg0` is only the
                            // first payload; arity was checked by
                            // `resolve_ctor`, types are checked here
                            // over the full argument list.
                            let all = match args {
                                CtorArgs::Tuple(a) => a,
                                _ => unreachable!("tuple form checked by resolve_ctor"),
                            };
                            for a in all {
                                let at = self.infer_or_u64_literal(ctx, a)?;
                                if int_parts(&at).is_none() {
                                    return Err(codegen_error(format!(
                                        "constructor `.OutOfBounds` payload must be i64, got `{}`",
                                        vty_name(&at)
                                    )));
                                }
                            }
                            Ok(TyKind::ArgvError)
                        }
                        Some("InvalidUtf8") => {
                            let at = self.infer_or_u64_literal(ctx, arg0)?;
                            if int_parts(&at).is_none() {
                                return Err(codegen_error(format!(
                                    "constructor `.InvalidUtf8` payload must be i64, got `{}`",
                                    vty_name(&at)
                                )));
                            }
                            Ok(TyKind::ArgvError)
                        }
                        _ => Ok(TyKind::Option(Box::new(TyKind::I64))),
                    }
                }
            }
            Expr::Match { scrutinee, arms } => {
                let sty = self.infer(ctx, scrutinee)?;
                self.infer_match(ctx, &sty, arms)
            }
            Expr::Range { .. } => Err(codegen_error(
                "range expressions are only valid as a `for` iterable in the S0 subset",
            )),
        }
    }

    fn infer_match(&self, ctx: &FnCtx, sty: &TyKind, arms: &[MatchArm]) -> Result<TyKind> {
        self.validate_match(sty, arms)?;
        let mut result_ty: Option<TyKind> = None;
        for arm in arms {
            let mut binds: Vec<(String, TyKind)> = Vec::new();
            self.collect_pattern_bindings(sty, &arm.alternatives[0], &mut binds)?;
            let mut sim = FnCtx {
                name: ctx.name.clone(),
                vars: ctx.vars.clone(),
                next_slot: 0,
                scratch_end: 0,
                ret_label: ctx.ret_label.clone(),
                ret_ty: ctx.ret_ty.clone(),
                ret_slot: 0,
                loops: Vec::new(),
                defer_frames: ctx.defer_frames.clone(),
            };
            for (n, t) in binds {
                sim.vars.push((
                    n,
                    VarInfo {
                        slot: 0,
                        ty: t,
                        mutable: false,
                    },
                ));
            }
            if let Some(guard) = &arm.guard {
                let gt = self.infer(&sim, guard)?;
                if gt != TyKind::Bool {
                    return Err(codegen_error(format!(
                        "match guard must be Bool in the S0 subset, got `{}`",
                        vty_name(&gt)
                    )));
                }
            }
            if self.expr_is_never(&arm.result) {
                continue;
            }
            let rt = if let Expr::Call { name, .. } = arm.result.as_ref() {
                if name == "print" {
                    TyKind::Unit
                } else {
                    self.infer(&sim, &arm.result)?
                }
            } else {
                self.infer(&sim, &arm.result)?
            };
            match &result_ty {
                None => result_ty = Some(rt),
                Some(prev) if *prev != rt => {
                    return Err(codegen_error(format!(
                        "match arm result types differ in the S0 subset: `{}` vs `{}`",
                        vty_name(prev),
                        vty_name(&rt)
                    )))
                }
                _ => {}
            }
        }
        Ok(result_ty.unwrap_or(TyKind::Unit))
    }

    fn block_tail_ty(&self, ctx: &FnCtx, block: &Block) -> Result<TyKind> {
        // Simulate the block's own `let`s so tail expressions that
        // reference them infer correctly (slots are irrelevant
        // here; only types/name resolution matter).
        let mut sim = FnCtx {
            name: ctx.name.clone(),
            vars: ctx.vars.clone(),
            next_slot: 0,
            scratch_end: 0,
            ret_label: ctx.ret_label.clone(),
            ret_ty: ctx.ret_ty.clone(),
            ret_slot: 0,
            loops: Vec::new(),
            defer_frames: ctx.defer_frames.clone(),
        };
        for stmt in &block.stmts {
            if let Stmt::Let {
                name,
                mutable,
                ty,
                value,
            } = stmt
            {
                let vt = match ty {
                    Some(t) => resolve_ty(t, &self.struct_names, &self.enum_names, "let")?,
                    None => self.infer(&sim, value).unwrap_or(TyKind::I64),
                };
                sim.vars.push((
                    name.clone(),
                    VarInfo {
                        slot: 0,
                        ty: vt,
                        mutable: *mutable,
                    },
                ));
            }
        }
        match &block.tail {
            Some(t) => self.infer(&sim, t),
            None => Ok(TyKind::Unit),
        }
    }

}

fn vty_name(t: &TyKind) -> String {
    match t {
        TyKind::I64 => "i64".to_string(),
        // Integer width kinds (`i8`/`u16`/...) display by name.
        TyKind::Int { signed, width } => {
            format!("{}{width}", if *signed { "i" } else { "u" })
        }
        TyKind::Bool => "Bool".to_string(),
        TyKind::Unit => "()".to_string(),
        TyKind::Str => "str".to_string(),
        TyKind::Char => "char".to_string(),
        TyKind::Bytes => "Bytes".to_string(),
        TyKind::Array(e) => format!("Array[{}]", vty_name(e)),
        TyKind::Struct(n) => n.clone(),
        TyKind::Enum(n) => n.clone(),
        TyKind::Option(e) => format!("Option<{}>", vty_name(e)),
        TyKind::Result(ok, err) => format!("Result<{}, {}>", vty_name(ok), vty_name(err)),
        TyKind::ArgvError => "ArgvError".to_string(),
    }
}

pub fn compile_program(prog: &Program) -> Result<Vec<u8>> {
    // Module/`use` resolution + `pub` visibility first (SV205 on
    // private cross-module references), then ordinary validation
    // and codegen over the normalised (bare-name) program.
    let normalized = normalize_program(prog)?;
    let prog = &normalized;
    validate_program(prog)?;
    let enum_names: Vec<String> = prog.enums.iter().map(|e| e.name.clone()).collect();
    let registry = build_registry(prog, &enum_names)?;
    let struct_names: Vec<String> = registry.iter().map(|(n, _)| n.clone()).collect();
    let enums = build_enum_registry(prog, &struct_names, &enum_names)?;
    let compiler = Compiler {
        prog,
        asm: Assembler::new(),
        counter: 0,
        structs: registry,
        struct_names,
        enums,
        enum_names,
    };
    let code = compiler.compile()?;
    crate::elf::emit_code_checked(&code)
}
