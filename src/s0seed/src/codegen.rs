//! Naive code generation to x86-64 machine code (via `crate::asm`),
//! mirroring the Python `src/codegen/compiler.py` general path:
//! expression results in RAX, right operands in RCX (left operand
//! spilled with `push`/`pop`), params/locals in `[rbp - slot]`
//! slots, SysV register calling convention (max 6 args).
//!
//! Runtime representation (narrowed subset, see `README.md`):
//! every value occupies one 8-byte slot. Extended values are
//! pointers (held in an i64 slot) into a bump-arena obtained with
//! `mmap` at process entry (256 KiB, `PROT_READ|PROT_WRITE`,
//! `MAP_PRIVATE|MAP_ANONYMOUS`; BOOTSTRAP SS8 tier syscall 9), or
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
//! * checked `i64` arithmetic: overflow, division/modulo by zero and
//!   `i64::MIN / -1` jump to a trap stub exiting with code 101
//!   (never wrap; cf. SPEC-0001 Numerics, BOOTSTRAP BS-O3).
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
//! (`len`, `bump_alloc`, `read_file`, `write_file`) are value
//! expressions and their names are reserved (user `fn`s may not
//! redefine them).

use crate::asm::*;
use crate::parser::{
    BinOp, Block, CtorArgs, DeferBody, Else, Expr, FnDecl, MatchArm, Pattern, PatternCtorArgs,
    Program, Stmt, Ty, UnaryOp, VariantPayload,
};
use crate::{codegen_error, Result};

const ENTRY_LABEL: &str = "__s0_entry";
const TRAP_LABEL: &str = "__s0_trap";
const MAIN_ERR_LABEL: &str = "__s0_main_err";
const RESERVED_PREFIX: &str = "__s0_";

/// Bump arena size mapped at entry (bytes).
const ARENA_SIZE: i64 = 262_144;
/// Hard cap on `read_file` content bytes (narrowed subset).
const READ_CAP: i64 = 65_536;

/// Builtin expression/statement names user fns may not redefine.
const BUILTIN_NAMES: &[&str] = &[
    "print",
    "len",
    "bump_alloc",
    "read_file",
    "write_file",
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

/// Effects a declaration may list in this subset (BOOTSTRAP SS3.1).
/// Parsed and membership-checked; not otherwise enforced.
const ALLOWED_EFFECTS: &[&str] = &[
    "alloc",
    "panic",
    "sync",
    "log",
    "Suspend",
    "IoRead",
    "IoWrite",
    "FsRead",
    "FsWrite",
    "FsMetadata",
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
    Array(Box<TyKind>),
    Struct(String),
    Enum(String),
    Option(Box<TyKind>),
    Result(Box<TyKind>, Box<TyKind>),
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

fn is_integer_literal(expr: &Expr) -> bool {
    matches!(expr, Expr::Int(_) | Expr::UInt(_))
}

fn literal_fits(expr: &Expr, ty: &TyKind) -> bool {
    let Some((min, max)) = int_bounds(ty) else {
        return false;
    };
    match expr {
        Expr::Int(v) => (*v as i128) >= min && (*v as i128) <= max,
        Expr::UInt(v) => (*v as i128) >= min && (*v as i128) <= max,
        _ => false,
    }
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
    "Unit", "str", "String", "Array", "Result", "Option",
];

fn resolve_ty(
    ty: &Ty,
    struct_names: &[String],
    enum_names: &[String],
    what: &str,
) -> Result<TyKind> {
    match ty {
        Ty::I64 => Ok(TyKind::I64),
        Ty::Int { signed, width } => Err(codegen_error(format!(
            "outside the S0 subset: {what} has type `{}{width}` (integer widths other than `i64` are not supported in the S0 subset)",
            if *signed { "i" } else { "u" }
        ))),
        Ty::Bool => Ok(TyKind::Bool),
        Ty::Unit => Ok(TyKind::Unit),
        Ty::Str => Ok(TyKind::Str),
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
            if struct_names.iter().any(|n| n == name) {
                Ok(TyKind::Struct(name.clone()))
            } else if enum_names.iter().any(|n| n == name) {
                Ok(TyKind::Enum(name.clone()))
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
                    "outside the S0 subset: {what} has type `{name}` (only i64/Bool/()/str/Array[...]/declared structs/enums/Result<..>/Option<..> supported)"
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
            return Err(codegen_error(format!(
                "duplicate enum `{}` declaration",
                e.name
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
            return Err(codegen_error(format!(
                "duplicate struct `{}` declaration",
                s.name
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

struct FnCtx {
    name: String,
    vars: Vec<(String, VarInfo)>,
    next_slot: i32,
    scratch_end: i32,
    ret_label: String,
    ret_ty: TyKind,
    loops: Vec<(String, String)>, // (break, continue)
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

fn count_lets_block(block: &Block) -> usize {
    let mut n: usize = block.stmts.iter().map(count_lets_stmt).sum();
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
        Pattern::Wildcard | Pattern::Int(_) | Pattern::Bool(_) | Pattern::Str(_) | Pattern::Unit => 0,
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
    let mut seen: Vec<&str> = Vec::new();
    let mut has_main = false;
    for f in &prog.fns {
        if seen.contains(&f.name.as_str()) {
            return Err(codegen_error(format!(
                "duplicate fn `{}`() definition",
                f.name
            )));
        }
        seen.push(&f.name);
        if f.name == "main" {
            has_main = true;
        }
        if BUILTIN_NAMES.contains(&f.name.as_str()) {
            return Err(codegen_error(format!(
                "fn {}() is reserved by the S0 subset (builtin intrinsic)",
                f.name
            )));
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
                "fn main() return type must be i64/Bool/Unit or Result<i64/Bool/Unit, E> in the S0 subset (its Ok value becomes the exit code; Err exits 101)",
            ));
        }
        for atom in &f.effects {
            if !ALLOWED_EFFECTS.contains(&atom.as_str()) {
                return Err(codegen_error(format!(
                    "outside the S0 subset: effect `{atom}` on fn `{}`() (only alloc/panic/sync/log/Suspend/IoRead/IoWrite/FsRead/FsWrite/FsMetadata may be declared)",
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
    Ok(())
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
        self.prog.fns.iter().find(|f| f.name == name)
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
            other => Err(codegen_error(format!(
                "type `{}` is not an enum/Result/Option type in the S0 subset",
                vty_name(other)
            ))),
        }
    }

    fn is_enum_like(ty: &TyKind) -> bool {
        matches!(ty, TyKind::Enum(_) | TyKind::Option(_) | TyKind::Result(_, _))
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
        let builtin_specs: Vec<(&str, &str, Vec<VariantInfo>, usize)> = vec![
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
            | Pattern::Unit => {
                match pat {
                    Pattern::Int(_) if *ty != TyKind::I64 => {
                        return Err(codegen_error(format!(
                            "integer pattern against non-i64 type `{}` in match",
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
                if &sname != name {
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
            Pattern::Int(_) | Pattern::Bool(_) | Pattern::Str(_) => false,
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
                    .find(|(n, _)| n == name)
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
            TyKind::Enum(_) | TyKind::Option(_) | TyKind::Result(_, _) => {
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
    fn type_compatible(&self, inferred: &TyKind, expected: &TyKind, expr: &Expr) -> bool {
        if inferred == expected {
            return true;
        }
        if self.expr_is_never(expr) {
            return true;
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

    fn compile(mut self) -> Result<Vec<u8>> {
        // Entry: mmap the bump arena, then call main and exit with
        // its return value (low 8 bits by OS convention).
        self.asm.label(ENTRY_LABEL);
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
        self.asm.mov_r64_r64(RBX, RAX); // bump cursor
        self.asm.mov_r64_r64(R12, RAX);
        self.asm.add_r64_imm(R12, ARENA_SIZE); // arena end
        self.asm.call("main");
        // Result-returning main: Ok(payload) -> exit with payload
        // (i64/Bool/Unit only, validated); Err(..) or a bad tag -> 101.
        let main_ret = self
            .prog
            .fns
            .iter()
            .find(|f| f.name == "main")
            .and_then(|f| ret_ty_kind(&f.ret, "main", &self.struct_names, &self.enum_names).ok());
        if matches!(main_ret, Some(TyKind::Result(_, _))) {
            self.asm.mov_r64_load(RCX, RAX, 0); // tag
            self.asm.cmp_r64_imm(RCX, 0);
            self.asm.jcc(CC_NE, TRAP_LABEL);
            self.asm.mov_r64_load(RAX, RAX, 8); // Ok payload
        }
        self.asm.mov_r64_r64(RDI, RAX);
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
        let total_slots = (f.params.len() + count_lets_block(&f.body)) as i32;
        let frame = (total_slots * 8 + 32 + 15) / 16 * 16;
        let ret_ty = ret_ty_kind(&f.ret, &f.name, &self.struct_names, &self.enum_names)?;
        let mut ctx = FnCtx {
            name: f.name.clone(),
            vars: Vec::new(),
            next_slot: f.params.len() as i32 * 8,
            scratch_end: total_slots * 8,
            ret_label: format!("__s0_ret_{}", f.name),
            ret_ty,
            loops: Vec::new(),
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
        for stmt in &block.stmts {
            self.gen_stmt(ctx, stmt)?;
        }
        match &block.tail {
            Some(tail) => self.gen_expr(ctx, tail)?,
            None => {
                if want_tail {
                    self.asm.mov_r64_imm(RAX, 0);
                }
            }
        }
        ctx.vars.truncate(saved);
        Ok(())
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
                ctx.loops.push((l_end.clone(), l_cond.clone()));
                self.gen_block(ctx, body, false)?;
                ctx.loops.pop();
                self.asm.jmp(&l_cond);
                self.asm.label(&l_end);
                Ok(())
            }
            Stmt::Break => match ctx.loops.last() {
                Some((brk, _)) => {
                    let target = brk.clone();
                    self.asm.jmp(&target);
                    Ok(())
                }
                None => Err(codegen_error("`break` outside a while loop")),
            },
            Stmt::Continue => match ctx.loops.last() {
                Some((_, cont)) => {
                    let target = cont.clone();
                    self.asm.jmp(&target);
                    Ok(())
                }
                None => Err(codegen_error("`continue` outside a while loop")),
            },
            Stmt::For { .. } => Err(codegen_error(
                "outside the S0 subset: `for ... in` loops are not supported in the S0 subset",
            )),
            Stmt::Defer(_) => Err(codegen_error(
                "`defer` is not supported in the S0 subset (outside the S0 subset)",
            )),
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
                match op {
                    None => self.gen_expr(ctx, value)?,
                    Some(binop) => {
                        self.asm.mov_r64_load(RAX, RBP, -info.slot);
                        self.asm.push_r64(RAX);
                        self.gen_expr(ctx, value)?;
                        self.asm.mov_r64_r64(RCX, RAX);
                        self.asm.pop_r64(RAX);
                        self.gen_alu(binop)?;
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
                let (off, _) = self.field_offset(&sname, name)?;
                match op {
                    None => {
                        self.gen_expr(ctx, base)?;
                        self.asm.push_r64(RAX);
                        self.gen_expr(ctx, value)?;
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
                        self.gen_alu(binop)?;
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
                match &bty {
                    TyKind::Array(_) => {}
                    TyKind::Str => {
                        return Err(codegen_error(
                            "cannot assign to a string index in the S0 subset (str values are immutable; build a new string)",
                        ))
                    }
                    other => {
                        return Err(codegen_error(format!(
                            "index assignment on non-array type `{}`",
                            vty_name(other)
                        )))
                    }
                }
                match op {
                    None => {
                        // Stack: [rsp]=value, [+8]=idx, [+16]=base.
                        self.gen_expr(ctx, base)?;
                        self.asm.push_r64(RAX);
                        self.gen_expr(ctx, index)?;
                        self.asm.push_r64(RAX);
                        self.gen_expr(ctx, value)?;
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
                        self.gen_alu(binop)?;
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
            // Literals in (i64::MAX, u64::MAX] are only valid for a
            // `u64` target, and `u64` is rejected by `resolve_ty`
            // above (integer widths other than `i64` are outside
            // the narrowed subset), so no context in gen_expr can
            // accept one. Reject explicitly; never truncate to i64.
            Expr::UInt(v) => Err(codegen_error(format!(
                "outside the S0 subset: integer literal `{v}` exceeds `i64::MAX` (only valid for `u64`, and integer widths other than `i64` are rejected in the S0 subset)"
            ))),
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
            Expr::Unit => {
                self.asm.mov_r64_imm(RAX, 0);
                Ok(())
            }
            Expr::Fail(inner) => self.gen_fail(ctx, inner),
            Expr::Try(inner) => self.gen_try(ctx, inner),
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
                self.gen_expr(ctx, expr)?;
                self.asm.neg_r64(RAX);
                self.asm.jcc(CC_O, TRAP_LABEL); // -(i64::MIN) overflows
                Ok(())
            }
            Expr::Unary {
                op: UnaryOp::Not,
                expr,
            } => {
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
            Expr::Range { .. } => Err(codegen_error(
                "outside the S0 subset: range expressions are only supported as `for ... in` iterables, and `for ... in` is not supported in the S0 subset",
            )),
        }
    }

    fn gen_index(&mut self, ctx: &mut FnCtx, base: &Expr, index: &Expr) -> Result<()> {
        let bty = self.infer(ctx, base)?;
        let is_str = match &bty {
            TyKind::Str => true,
            TyKind::Array(_) => false,
            other => {
                return Err(codegen_error(format!(
                    "indexing non-indexable type `{}` in the S0 subset (expected str/Array)",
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
        let is_str = match &bty {
            TyKind::Str => true,
            TyKind::Array(_) => false,
            other => {
                return Err(codegen_error(format!(
                    "slicing non-sliceable type `{}` in the S0 subset (expected str/Array)",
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
        if is_str {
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
        if !elems.is_empty() {
            let first = self.infer(ctx, &elems[0])?;
            for e in &elems[1..] {
                let t = self.infer(ctx, e)?;
                if t != first {
                    return Err(codegen_error(format!(
                        "array literal element type mismatch: `{}` vs `{}`",
                        vty_name(&first),
                        vty_name(&t)
                    )));
                }
            }
        }
        for e in elems {
            self.gen_expr(ctx, e)?;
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
            .find(|(n, _)| n == name)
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
        for (_, e) in fields {
            self.gen_expr(ctx, e)?;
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
        let (_, variant, max_payload, _) = self.resolve_ctor(name, args)?;
        let exprs: Vec<&Expr> = match args {
            CtorArgs::Unit => Vec::new(),
            CtorArgs::Tuple(a) => a.iter().collect(),
            CtorArgs::Struct(fields) => fields.iter().map(|(_, e)| e).collect(),
        };
        for e in &exprs {
            self.gen_expr(ctx, e)?;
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
        self.asm.push_r64(RAX); // error value
        self.emit_enum_record(1, 1, &[8]); // Err(e)
        let ret = ctx.ret_label.clone();
        self.asm.jmp(&ret);
        Ok(())
    }

    fn gen_try(&mut self, ctx: &mut FnCtx, inner: &Expr) -> Result<()> {
        let _ = self.infer(ctx, &Expr::Try(Box::new(inner.clone())))?;
        self.gen_expr(ctx, inner)?;
        self.asm.mov_r64_load(RCX, RAX, 0); // tag
        self.asm.cmp_r64_imm(RCX, 1);
        let ret = ctx.ret_label.clone();
        // Err: RAX still points at the (identical-layout) Err record;
        // returning it directly implements identity-From propagation.
        // Unbalanced expression temporaries are discarded by `leave`.
        self.asm.jcc(CC_E, &ret);
        self.asm.cmp_r64_imm(RCX, 0);
        self.asm.jcc(CC_NE, TRAP_LABEL);
        self.asm.mov_r64_load(RAX, RAX, 8); // Ok payload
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
                self.asm.cmp_r64_imm(RAX, *v);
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
                    .find(|(n, _)| n == name)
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
        if matches!(lt, Some(TyKind::Array(_)) | Some(TyKind::Struct(_)) | Some(TyKind::Enum(_)) | Some(TyKind::Option(_)) | Some(TyKind::Result(_, _)))
            || matches!(rt, Some(TyKind::Array(_)) | Some(TyKind::Struct(_)) | Some(TyKind::Enum(_)) | Some(TyKind::Option(_)) | Some(TyKind::Result(_, _)))
        {
            return Err(codegen_error(
                "binary operator on Array/struct/enum value in the S0 subset (aggregates support only field/index/len and passing; enum equality is outside the subset)",
            ));
        }
        self.gen_expr(ctx, left)?;
        self.asm.push_r64(RAX);
        self.gen_expr(ctx, right)?;
        self.asm.mov_r64_r64(RCX, RAX);
        self.asm.pop_r64(RAX);
        // Existing light typing: Bool arithmetic is rejected via
        // infer in let/print contexts; here a Bool operand would
        // compute as 0/1. Reject explicitly when inferable.
        if lt == Some(TyKind::Bool) || rt == Some(TyKind::Bool) {
            if matches!(op, BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div | BinOp::Mod) {
                return Err(codegen_error(
                    "arithmetic requires i64 operands in the S0 subset (Bool operand)",
                ));
            }
        }
        self.gen_alu(op)
    }

    /// RAX = left, RCX = right on entry; result in RAX.
    /// Arithmetic is checked (trap 101 on overflow/div0/INT_MIN/-1).
    fn gen_alu(&mut self, op: BinOp) -> Result<()> {
        match op {
            BinOp::Add => {
                self.asm.add_r64_r64(RAX, RCX);
                self.asm.jcc(CC_O, TRAP_LABEL);
            }
            BinOp::Sub => {
                self.asm.sub_r64_r64(RAX, RCX);
                self.asm.jcc(CC_O, TRAP_LABEL);
            }
            BinOp::Mul => {
                self.asm.imul_r64_r64(RAX, RCX);
                self.asm.jcc(CC_O, TRAP_LABEL);
            }
            BinOp::Div | BinOp::Mod => {
                let l_norm = self.new_label("__s0_L");
                self.asm.test_r64_r64(RCX, RCX);
                self.asm.jcc(CC_E, TRAP_LABEL); // divisor == 0
                self.asm.cmp_r64_imm(RCX, -1);
                self.asm.jcc(CC_NE, &l_norm);
                self.asm.mov_r64_imm(R8, i64::MIN);
                self.asm.cmp_r64_r64(RAX, R8);
                self.asm.jcc(CC_NE, &l_norm);
                self.asm.jmp(TRAP_LABEL); // i64::MIN / -1
                self.asm.label(&l_norm);
                self.asm.cqo();
                self.asm.idiv_r64(RCX);
                if op == BinOp::Mod {
                    self.asm.mov_r64_r64(RAX, RDX);
                }
            }
            BinOp::Eq | BinOp::Ne | BinOp::Lt | BinOp::Le | BinOp::Gt | BinOp::Ge => {
                let cc = match op {
                    BinOp::Eq => CC_E,
                    BinOp::Ne => CC_NE,
                    BinOp::Lt => CC_L,
                    BinOp::Le => CC_LE,
                    BinOp::Gt => CC_G,
                    BinOp::Ge => CC_GE,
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

    /// `left + right` on str values: fresh bump buffer
    /// `[total][left bytes][right bytes][NUL]`. Stack during the
    /// sequence: [rsp]=right, [+8]=left.
    fn gen_str_concat(&mut self, ctx: &mut FnCtx, left: &Expr, right: &Expr) -> Result<()> {
        self.gen_expr(ctx, left)?;
        self.asm.push_r64(RAX);
        self.gen_expr(ctx, right)?;
        self.asm.push_r64(RAX);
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
        Ok(())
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
                if !matches!(t, TyKind::Str | TyKind::Array(_)) {
                    return Err(codegen_error(format!(
                        "len argument must be str/Array in the S0 subset, got `{}`",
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
                for a in args {
                    let t = self.infer(ctx, a)?;
                    if t != TyKind::Str {
                        return Err(codegen_error(format!(
                            "write_file arguments must be str, got `{}`",
                            vty_name(&t)
                        )));
                    }
                }
                return self.gen_write_file(ctx, &args[0], &args[1]);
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
            if matches!(arg, Expr::ArrayLit(e) if e.is_empty()) {
                continue;
            }
            if let Ok(at) = self.infer(ctx, arg) {
                let pt = resolve_ty(&p.ty, &self.struct_names, &self.enum_names, "parameter")?;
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
        for arg in args {
            self.gen_expr(ctx, arg)?;
            self.asm.push_r64(RAX);
        }
        for i in (0..args.len()).rev() {
            self.asm.pop_r64(ARG_REGS[i]);
        }
        self.asm.call(name);
        Ok(())
    }

    /// `read_file(path)`: openat(O_RDONLY) + read loop into a fresh
    /// bump buffer `[len][bytes][NUL]`, capped at READ_CAP bytes.
    /// Traps 101 on open/read/close error or oversize files.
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
        self.asm.mov_r64_imm(RAX, READ_CAP + 9);
        self.gen_bump_alloc_inplace();
        self.asm.mov_r64_r64(R14, RAX); // buf
        self.asm.mov_r64_r64(R15, R14);
        self.asm.add_r64_imm(R15, 8); // cursor
        let l_top = self.new_label("__s0_L");
        let l_done = self.new_label("__s0_L");
        let l_read = self.new_label("__s0_L");
        self.asm.label(&l_top);
        self.asm.mov_r64_r64(RDX, R14);
        self.asm.add_r64_imm(RDX, READ_CAP + 8);
        self.asm.sub_r64_r64(RDX, R15); // remaining capacity
        self.asm.jcc(CC_NE, &l_read);
        // Buffer exactly full (alloc has one spare byte for this
        // probe + the NUL): a 1-byte probe distinguishes a file of
        // exactly READ_CAP bytes (EOF -> done) from oversize.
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
        let ty = self.infer(ctx, arg).unwrap_or(TyKind::I64);
        if ty == TyKind::Unit {
            return Err(codegen_error(
                "print argument has unit type in the S0 subset (expected i64/Bool/str)",
            ));
        }
        if matches!(ty, TyKind::Array(_) | TyKind::Struct(_) | TyKind::Enum(_) | TyKind::Option(_) | TyKind::Result(_, _)) {
            return Err(codegen_error(format!(
                "print argument has aggregate type `{}` in the S0 subset (expected i64/Bool/str; print a field/element/len instead)",
                vty_name(&ty)
            )));
        }
        self.gen_expr(ctx, arg)?;
        match ty {
            TyKind::Bool => self.gen_print_bool(),
            TyKind::Str => self.gen_print_str_in_rax(),
            _ => self.gen_print_int(ctx),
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

    fn gen_print_int(&mut self, ctx: &FnCtx) {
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
        self.asm.test_r64_r64(RAX, RAX);
        self.asm.jcc(CC_NS, &l_pos);
        self.asm.mov_r64_imm(R8, 1);
        self.asm.neg_r64(RAX);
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
                "outside the S0 subset: integer literal `{v}` exceeds `i64::MAX` (only valid for `u64`, and integer widths other than `i64` are rejected in the S0 subset)"
            ))),
            Expr::Bool(_) => Ok(TyKind::Bool),
            Expr::Str(_) => Ok(TyKind::Str),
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
                TyKind::Str => Ok(TyKind::I64),
                other => Err(codegen_error(format!(
                    "indexing non-indexable type `{}`",
                    vty_name(&other)
                ))),
            },
            Expr::Slice { base, .. } => match self.infer(ctx, base)? {
                t @ (TyKind::Str | TyKind::Array(_)) => Ok(t),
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
                let first = self.infer(ctx, &elems[0])?;
                for e in &elems[1..] {
                    if self.infer(ctx, e)? != first {
                        return Err(codegen_error(
                            "array literal element types differ in the S0 subset",
                        ));
                    }
                }
                Ok(TyKind::Array(Box::new(first)))
            }
            Expr::StructLit { name, .. } => {
                if self.structs.iter().any(|(n, _)| n == name) {
                    Ok(TyKind::Struct(name.clone()))
                } else {
                    Err(codegen_error(format!("unknown struct `{name}`")))
                }
            }
            Expr::Unary { op, expr } => {
                let t = self.infer(ctx, expr)?;
                match op {
                    UnaryOp::Neg => {
                        if t != TyKind::I64 {
                            return Err(codegen_error(format!(
                                "unary `-` requires an i64 operand in the S0 subset, got `{}`",
                                vty_name(&t)
                            )));
                        }
                        Ok(TyKind::I64)
                    }
                    UnaryOp::Not => {
                        if matches!(t, TyKind::Str | TyKind::Array(_) | TyKind::Struct(_) | TyKind::Enum(_) | TyKind::Option(_) | TyKind::Result(_, _)) {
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
                let lt = self.infer(ctx, left)?;
                let rt = self.infer(ctx, right)?;
                if lt == TyKind::Str || rt == TyKind::Str {
                    if lt != TyKind::Str || rt != TyKind::Str {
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
                if matches!(lt, TyKind::Array(_) | TyKind::Struct(_) | TyKind::Enum(_) | TyKind::Option(_) | TyKind::Result(_, _))
                    || matches!(rt, TyKind::Array(_) | TyKind::Struct(_) | TyKind::Enum(_) | TyKind::Option(_) | TyKind::Result(_, _))
                {
                    return Err(codegen_error(
                        "binary operator on Array/struct/enum value in the S0 subset",
                    ));
                }
                match op {
                    BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div | BinOp::Mod => {
                        if lt == TyKind::Bool || rt == TyKind::Bool {
                            return Err(codegen_error(
                                "arithmetic requires i64 operands in the S0 subset",
                            ));
                        }
                        Ok(TyKind::I64)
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
                        TyKind::Str | TyKind::Array(_) => Ok(TyKind::I64),
                        other => Err(codegen_error(format!(
                            "len argument must be str/Array, got `{}`",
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
                let it = self.infer(ctx, inner)?;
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
                                let at = self.infer(ctx, arg)?;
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
                                let at = self.infer(ctx, fexpr)?;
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
                    let arg0 = match args {
                        CtorArgs::Tuple(a) if a.len() == 1 => &a[0],
                        _ => {
                            return Err(codegen_error(format!(
                                "builtin constructor `.{name}` takes exactly 1 payload argument in the S0 subset"
                            )))
                        }
                    };
                    match builtin.as_deref() {
                        Some("Some") => {
                            let a = self.infer(ctx, arg0)?;
                            Ok(TyKind::Option(Box::new(a)))
                        }
                        Some("Ok") => {
                            let a = self.infer(ctx, arg0)?;
                            Ok(TyKind::Result(Box::new(a), Box::new(TyKind::I64)))
                        }
                        Some("Err") => {
                            let a = self.infer(ctx, arg0)?;
                            Ok(TyKind::Result(Box::new(TyKind::I64), Box::new(a)))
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
                "outside the S0 subset: range expressions are not supported in the S0 subset",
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
                loops: Vec::new(),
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
            loops: Vec::new(),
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
        // Diagnostic naming only: `resolve_ty` rejects `Ty::Int`, so
        // this kind is unreachable in accepted programs.
        TyKind::Int { signed, width } => {
            format!("{}{width}", if *signed { "i" } else { "u" })
        }
        TyKind::Bool => "Bool".to_string(),
        TyKind::Unit => "()".to_string(),
        TyKind::Str => "str".to_string(),
        TyKind::Array(e) => format!("Array[{}]", vty_name(e)),
        TyKind::Struct(n) => n.clone(),
        TyKind::Enum(n) => n.clone(),
        TyKind::Option(e) => format!("Option<{}>", vty_name(e)),
        TyKind::Result(ok, err) => format!("Result<{}, {}>", vty_name(ok), vty_name(err)),
    }
}

pub fn compile_program(prog: &Program) -> Result<Vec<u8>> {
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
