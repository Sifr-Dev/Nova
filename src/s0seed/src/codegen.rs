//! Naive code generation to x86-64 machine code (via `crate::asm`),
//! mirroring the Python `src/codegen/compiler.py` general path:
//! expression results in RAX, right operands in RCX (left operand
//! spilled with `push`/`pop`), params/locals in `[rbp - slot]`
//! slots, SysV register calling convention (max 6 args), and a
//! runtime itoa scratch buffer in the frame for `print(i64)`.
//!
//! Deliberate divergences from the Python general path, both toward
//! the O0 oracle / BOOTSTRAP semantics:
//! * checked `i64` arithmetic: overflow, division/modulo by zero and
//!   `i64::MIN / -1` jump to a trap stub exiting with code 101
//!   (never wrap; cf. SPEC-0001 Numerics, BOOTSTRAP BS-O3). The
//!   Python path relies on hardware `#DE` for division only.
//! * `print` of a `Bool`-typed expression prints `true`/`false`
//!   (oracle Display), not `1`/`0`. `Bool` literals go through the
//!   same runtime branch.
//! * assignment to an immutable `let` is a compile error (the oracle
//!   traps it; a real checker rejects it statically).
//!
//! `print` is a statement, not an expression. String literals are
//! accepted only as a `print(...)` argument.

use crate::asm::*;
use crate::parser::{BinOp, Block, Else, Expr, FnDecl, Program, Stmt, Ty, UnaryOp};
use crate::{codegen_error, Result};

const ENTRY_LABEL: &str = "__s0_entry";
const TRAP_LABEL: &str = "__s0_trap";
const RESERVED_PREFIX: &str = "__s0_";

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

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum TyKind {
    I64,
    Bool,
    Unit,
}

fn ty_kind(ty: &Ty, what: &str) -> Result<TyKind> {
    match ty {
        Ty::I64 => Ok(TyKind::I64),
        Ty::Bool => Ok(TyKind::Bool),
        Ty::Unit => Ok(TyKind::Unit),
        Ty::Other(name) => Err(codegen_error(format!(
            "outside the S0 subset: {what} has type `{name}` (only i64/Bool/() supported)"
        ))),
    }
}

fn ret_ty_kind(ret: &Option<Ty>, fn_name: &str) -> Result<TyKind> {
    match ret {
        None => Ok(TyKind::Unit),
        Some(t) => ty_kind(t, &format!("return type of fn `{fn_name}`()")),
    }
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
        Stmt::Assign { value, .. } => count_lets_expr(value),
        Stmt::Return(Some(e)) => count_lets_expr(e),
        Stmt::Return(None) => 0,
        Stmt::While { cond, body } => count_lets_expr(cond) + count_lets_block(body),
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
        _ => 0,
    }
}

fn validate_program(prog: &Program) -> Result<()> {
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
        if f.name == "print" {
            return Err(codegen_error(
                "fn print() is reserved by the S0 subset (print is a builtin statement)",
            ));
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
            pnames.push(&p.name);
            ty_kind(
                &p.ty,
                &format!("parameter `{}` of fn `{}`()", p.name, f.name),
            )?;
        }
        ret_ty_kind(&f.ret, &f.name)?;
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
}

impl<'a> Compiler<'a> {
    fn new_label(&mut self, prefix: &str) -> String {
        self.counter += 1;
        format!("{prefix}{}", self.counter)
    }

    fn find_fn(&self, name: &str) -> Option<&'a FnDecl> {
        self.prog.fns.iter().find(|f| f.name == name)
    }

    fn compile(mut self) -> Result<Vec<u8>> {
        self.asm.label(ENTRY_LABEL);
        self.asm.call("main");
        self.asm.mov_r64_r64(RDI, RAX);
        self.asm.mov_r64_imm(RAX, 60); // SYS_exit
        self.asm.syscall();
        // Trap stub: checked-arithmetic failures exit 101 (oracle).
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

    fn gen_function(&mut self, f: &FnDecl) -> Result<()> {
        let total_slots = (f.params.len() + count_lets_block(&f.body)) as i32;
        let frame = (total_slots * 8 + 32 + 15) / 16 * 16;
        let mut ctx = FnCtx {
            name: f.name.clone(),
            vars: Vec::new(),
            next_slot: f.params.len() as i32 * 8,
            scratch_end: total_slots * 8,
            ret_label: format!("__s0_ret_{}", f.name),
            loops: Vec::new(),
        };
        for (i, p) in f.params.iter().enumerate() {
            ctx.vars.push((
                p.name.clone(),
                VarInfo {
                    slot: (i as i32 + 1) * 8,
                    ty: ty_kind(&p.ty, "parameter")?,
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
                self.gen_expr(ctx, value)?;
                let vty = match ty {
                    Some(t) => ty_kind(t, &format!("let `{name}`"))?,
                    None => self.infer(ctx, value).unwrap_or(TyKind::I64),
                };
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
            Stmt::Assign { name, op, value } => {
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
                        self.gen_alu(*binop)?;
                    }
                }
                self.asm.mov_r64_store(RBP, -info.slot, RAX);
                Ok(())
            }
            Stmt::Return(value) => {
                match value {
                    Some(e) => self.gen_expr(ctx, e)?,
                    None => self.asm.mov_r64_imm(RAX, 0),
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

    fn gen_expr(&mut self, ctx: &mut FnCtx, expr: &Expr) -> Result<()> {
        match expr {
            Expr::Int(v) => {
                self.asm.mov_r64_imm(RAX, *v);
                Ok(())
            }
            Expr::Bool(b) => {
                self.asm.mov_r64_imm(RAX, if *b { 1 } else { 0 });
                Ok(())
            }
            Expr::Str(_) => Err(codegen_error(
                "string literal is only supported as a print(...) argument in the S0 subset",
            )),
            Expr::Var(name) => {
                let slot = lookup(ctx, name)?.slot;
                self.asm.mov_r64_load(RAX, RBP, -slot);
                Ok(())
            }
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
        }
    }

    fn gen_binary(&mut self, ctx: &mut FnCtx, op: BinOp, left: &Expr, right: &Expr) -> Result<()> {
        if matches!(op, BinOp::And | BinOp::Or) {
            // Short-circuit: `&&` skips the right side when the left is
            // false (result 0); `||` skips it when the left is true
            // (result 1). The right-false path is 0 for both ops, so it
            // needs its own label distinct from the left-short path.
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
        // RAX = left (pushed), RCX = right.
        self.gen_expr(ctx, left)?;
        self.asm.push_r64(RAX);
        self.gen_expr(ctx, right)?;
        self.asm.mov_r64_r64(RCX, RAX);
        self.asm.pop_r64(RAX);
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

    fn gen_call(&mut self, ctx: &mut FnCtx, name: &str, args: &[Expr]) -> Result<()> {
        if name == "print" {
            return Err(codegen_error(
                "print(...) is a statement in the S0 subset, not a value-returning expression",
            ));
        }
        let arity = {
            let callee = self
                .find_fn(name)
                .ok_or_else(|| codegen_error(format!("call to undefined fn `{name}`()")))?;
            callee.params.len()
        };
        if args.len() != arity {
            return Err(codegen_error(format!(
                "call to `{name}`() takes {arity} argument(s), got {}",
                args.len()
            )));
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
                "print argument has unit type in the S0 subset (expected i64/Bool/string literal)",
            ));
        }
        self.gen_expr(ctx, arg)?;
        match ty {
            TyKind::Bool => self.gen_print_bool(),
            _ => self.gen_print_int(ctx),
        }
        Ok(())
    }

    /// Lightweight type inference used only to (a) type `let`s
    /// without annotation and (b) choose the `print` runtime
    /// (itoa vs true/false). Lets declared inside a block that is
    /// itself an expression are not visible here; callers fall back
    /// to `I64` in that case (codegen still enforces undeclared
    /// variables). Not a substitute for a checker.
    fn infer(&self, ctx: &FnCtx, expr: &Expr) -> Result<TyKind> {
        match expr {
            Expr::Int(_) => Ok(TyKind::I64),
            Expr::Bool(_) => Ok(TyKind::Bool),
            Expr::Str(_) => Err(codegen_error(
                "string literal is only supported as a print(...) argument in the S0 subset",
            )),
            Expr::Var(name) => Ok(lookup(ctx, name)?.ty),
            Expr::Unary {
                op: UnaryOp::Neg,
                expr,
            } => {
                if self.infer(ctx, expr)? == TyKind::Bool {
                    return Err(codegen_error(
                        "unary `-` requires an i64 operand in the S0 subset",
                    ));
                }
                Ok(TyKind::I64)
            }
            Expr::Unary {
                op: UnaryOp::Not,
                expr,
            } => {
                self.infer(ctx, expr)?;
                Ok(TyKind::Bool)
            }
            Expr::Binary { op, left, right } => match op {
                BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div | BinOp::Mod => {
                    let lt = self.infer(ctx, left)?;
                    let rt = self.infer(ctx, right)?;
                    if lt == TyKind::Bool || rt == TyKind::Bool {
                        return Err(codegen_error(
                            "arithmetic requires i64 operands in the S0 subset",
                        ));
                    }
                    Ok(TyKind::I64)
                }
                _ => {
                    self.infer(ctx, left)?;
                    self.infer(ctx, right)?;
                    Ok(TyKind::Bool)
                }
            },
            Expr::Call { name, args } => {
                if name == "print" {
                    return Err(codegen_error(
                        "print(...) is a statement in the S0 subset, not a value",
                    ));
                }
                let callee = self
                    .find_fn(name)
                    .ok_or_else(|| codegen_error(format!("call to undefined fn `{name}`()")))?;
                if args.len() != callee.params.len() {
                    return Err(codegen_error(format!(
                        "call to `{name}`() takes {} argument(s), got {}",
                        callee.params.len(),
                        args.len()
                    )));
                }
                ret_ty_kind(&callee.ret, name)
            }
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
        }
    }

    fn block_tail_ty(&self, ctx: &FnCtx, block: &Block) -> Result<TyKind> {
        match &block.tail {
            Some(t) => self.infer(ctx, t),
            None => Ok(TyKind::Unit),
        }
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
}

pub fn compile_program(prog: &Program) -> Result<Vec<u8>> {
    validate_program(prog)?;
    let compiler = Compiler {
        prog,
        asm: Assembler::new(),
        counter: 0,
    };
    let code = compiler.compile()?;
    crate::elf::emit_code_checked(&code)
}
