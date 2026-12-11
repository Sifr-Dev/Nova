//! Minimal deterministic x86-64 assembler.
//!
//! Rust port of `tools/elf_emitter.py`'s `Assembler` (same encodings,
//! same output bytes for the same call sequence; the Python tests
//! assert byte-equality against the vendored fallback copy in
//! `src/codegen/compiler.py`). Differences: methods here do not
//! chain (Rust `&mut self` style) and record the first internal
//! error instead of raising, surfaced by `finish`.
//!
//! Register numbers follow the encoding / SysV AMD64 conventions:
//! RAX=0 RCX=1 RDX=2 RBX=3 RSP=4 RBP=5 RSI=6 RDI=7 R8..R15=8..15.
//! Argument registers RDI, RSI, RDX, RCX, R8, R9; result in RAX.

use crate::{codegen_error, CompileError, Result};

pub const RAX: u8 = 0;
pub const RCX: u8 = 1;
pub const RDX: u8 = 2;
pub const RBX: u8 = 3;
pub const RSP: u8 = 4;
pub const RBP: u8 = 5;
pub const RSI: u8 = 6;
pub const RDI: u8 = 7;
pub const R8: u8 = 8;
pub const R9: u8 = 9;
pub const R10: u8 = 10;
pub const R11: u8 = 11;
pub const R12: u8 = 12;
pub const R13: u8 = 13;
pub const R14: u8 = 14;
pub const R15: u8 = 15;

pub const ARG_REGS: [u8; 6] = [RDI, RSI, RDX, RCX, R8, R9];

// Condition codes (low nibble of 0F 8x / 0F 9x).
pub const CC_O: u8 = 0;
pub const CC_NO: u8 = 1;
pub const CC_B: u8 = 2;
pub const CC_AE: u8 = 3;
pub const CC_E: u8 = 4;
pub const CC_NE: u8 = 5;
pub const CC_BE: u8 = 6;
pub const CC_A: u8 = 7;
pub const CC_S: u8 = 8;
pub const CC_NS: u8 = 9;
pub const CC_P: u8 = 10;
pub const CC_NP: u8 = 11;
pub const CC_L: u8 = 12;
pub const CC_GE: u8 = 13;
pub const CC_LE: u8 = 14;
pub const CC_G: u8 = 15;

fn rex(w: bool, r: bool, b: bool) -> u8 {
    0x40 | ((w as u8) << 3) | ((r as u8) << 2) | ((b as u8) << 0)
}

fn modrm(mod_: u8, reg: u8, rm: u8) -> u8 {
    ((mod_ & 3) << 6) | ((reg & 7) << 3) | (rm & 7)
}

pub struct Assembler {
    code: Vec<u8>,
    data: Vec<u8>,
    labels: Vec<(String, usize)>,
    data_labels: Vec<(String, usize)>,
    fixups: Vec<(usize, String)>,
    err: Option<String>,
}

impl Assembler {
    pub fn new() -> Self {
        Assembler {
            code: Vec::new(),
            data: Vec::new(),
            labels: Vec::new(),
            data_labels: Vec::new(),
            fixups: Vec::new(),
            err: None,
        }
    }

    fn set_err(&mut self, msg: String) {
        if self.err.is_none() {
            self.err = Some(msg);
        }
    }

    pub fn label(&mut self, name: &str) {
        if self
            .labels
            .iter()
            .chain(self.data_labels.iter())
            .any(|(n, _)| n == name)
        {
            self.set_err(format!("duplicate label `{name}`"));
            return;
        }
        self.labels.push((name.to_string(), self.code.len()));
    }

    pub fn data_label(&mut self, name: &str, payload: &[u8]) {
        if self
            .labels
            .iter()
            .chain(self.data_labels.iter())
            .any(|(n, _)| n == name)
        {
            self.set_err(format!("duplicate label `{name}`"));
            return;
        }
        self.data_labels.push((name.to_string(), self.data.len()));
        self.data.extend_from_slice(payload);
    }

    fn rel32(&mut self, name: &str) {
        self.fixups.push((self.code.len(), name.to_string()));
        self.code.extend_from_slice(&[0, 0, 0, 0]);
    }

    pub fn finish(self) -> Result<Vec<u8>> {
        if let Some(e) = &self.err {
            return Err(codegen_error(format!("assembler: {e}")));
        }
        let mut out = self.code.clone();
        for (pos, name) in &self.fixups {
            let target = if let Some((_, off)) = self.labels.iter().find(|(n, _)| n == name) {
                *off
            } else if let Some((_, off)) = self.data_labels.iter().find(|(n, _)| n == name) {
                self.code.len() + *off
            } else {
                return Err(codegen_error(format!(
                    "assembler: undefined label `{name}`"
                )));
            };
            let disp = target as i64 - (*pos as i64 + 4);
            if !(-2_147_483_648..=2_147_483_647).contains(&disp) {
                return Err(codegen_error(format!(
                    "assembler: rel32 out of range to `{name}`"
                )));
            }
            out[*pos..*pos + 4].copy_from_slice(&(disp as i32).to_le_bytes());
        }
        out.extend_from_slice(&self.data);
        Ok(out)
    }

    // -- moves / immediates --
    pub fn mov_r64_imm(&mut self, reg: u8, value: i64) {
        if (-2_147_483_648..=2_147_483_647).contains(&value) {
            self.code.push(rex(true, false, reg >= 8));
            self.code.push(0xC7);
            self.code.push(modrm(3, 0, reg));
            self.code.extend_from_slice(&(value as i32).to_le_bytes());
        } else {
            self.code.push(rex(true, false, reg >= 8));
            self.code.push(0xB8 + (reg & 7));
            self.code.extend_from_slice(&(value as u64).to_le_bytes());
        }
    }

    pub fn mov_r64_r64(&mut self, dst: u8, src: u8) {
        self.code.push(rex(true, src >= 8, dst >= 8));
        self.code.push(0x89);
        self.code.push(modrm(3, src, dst));
    }

    fn mem(&mut self, opcode: u8, reg: u8, base: u8, disp: i32) {
        self.code.push(rex(true, reg >= 8, base >= 8));
        self.code.push(opcode);
        let tail: Vec<u8>;
        let mode: u8;
        if disp == 0 && (base & 7) != 5 {
            mode = 0;
            tail = Vec::new();
        } else if (-128..=127).contains(&disp) {
            mode = 1;
            tail = vec![disp as i8 as u8];
        } else {
            mode = 2;
            tail = disp.to_le_bytes().to_vec();
        }
        if (base & 7) == 4 {
            self.code.push(modrm(mode, reg, base));
            self.code.push(0x24); // SIB: [rsp]/[r12], no index
        } else {
            self.code.push(modrm(mode, reg, base));
        }
        self.code.extend_from_slice(&tail);
    }

    pub fn mov_r64_load(&mut self, dst: u8, base: u8, disp: i32) {
        self.mem(0x8B, dst, base, disp);
    }

    pub fn mov_r64_store(&mut self, base: u8, disp: i32, src: u8) {
        self.mem(0x89, src, base, disp);
    }

    pub fn lea_r64_mem(&mut self, dst: u8, base: u8, disp: i32) {
        self.mem(0x8D, dst, base, disp);
    }

    pub fn lea_r64_label(&mut self, dst: u8, name: &str) {
        self.code.push(rex(true, dst >= 8, false));
        self.code.push(0x8D);
        self.code.push(modrm(0, dst, 5)); // [rip + disp32]
        self.rel32(name);
    }

    // -- stack --
    pub fn push_r64(&mut self, reg: u8) {
        if reg >= 8 {
            self.code.push(0x41);
        }
        self.code.push(0x50 + (reg & 7));
    }

    pub fn pop_r64(&mut self, reg: u8) {
        if reg >= 8 {
            self.code.push(0x41);
        }
        self.code.push(0x58 + (reg & 7));
    }

    pub fn push_imm(&mut self, value: i64) {
        if (-128..=127).contains(&value) {
            self.code.push(0x6A);
            self.code.push(value as i8 as u8);
        } else if (-2_147_483_648..=2_147_483_647).contains(&value) {
            self.code.push(0x68);
            self.code.extend_from_slice(&(value as i32).to_le_bytes());
        } else {
            self.set_err(format!("push_imm out of range: {value}"));
        }
    }

    // -- arithmetic --
    fn alu_r64_r64(&mut self, opcode: u8, dst: u8, src: u8) {
        self.code.push(rex(true, src >= 8, dst >= 8));
        self.code.push(opcode);
        self.code.push(modrm(3, src, dst));
    }

    pub fn add_r64_r64(&mut self, dst: u8, src: u8) {
        self.alu_r64_r64(0x01, dst, src);
    }
    pub fn sub_r64_r64(&mut self, dst: u8, src: u8) {
        self.alu_r64_r64(0x29, dst, src);
    }
    pub fn cmp_r64_r64(&mut self, dst: u8, src: u8) {
        self.alu_r64_r64(0x39, dst, src);
    }
    pub fn test_r64_r64(&mut self, dst: u8, src: u8) {
        self.alu_r64_r64(0x85, dst, src);
    }
    pub fn xor_r64_r64(&mut self, dst: u8, src: u8) {
        self.alu_r64_r64(0x31, dst, src);
    }

    fn alu_r64_imm(&mut self, ext: u8, reg: u8, value: i64) {
        self.code.push(rex(true, false, reg >= 8));
        if (-128..=127).contains(&value) {
            self.code.push(0x83);
            self.code.push(modrm(3, ext, reg));
            self.code.push(value as i8 as u8);
        } else if (-2_147_483_648..=2_147_483_647).contains(&value) {
            self.code.push(0x81);
            self.code.push(modrm(3, ext, reg));
            self.code.extend_from_slice(&(value as i32).to_le_bytes());
        } else {
            self.set_err(format!("imm32 out of range: {value}"));
        }
    }

    pub fn add_r64_imm(&mut self, reg: u8, value: i64) {
        self.alu_r64_imm(0, reg, value);
    }
    pub fn sub_r64_imm(&mut self, reg: u8, value: i64) {
        self.alu_r64_imm(5, reg, value);
    }
    pub fn cmp_r64_imm(&mut self, reg: u8, value: i64) {
        self.alu_r64_imm(7, reg, value);
    }
    pub fn and_r64_imm(&mut self, reg: u8, value: i64) {
        self.alu_r64_imm(4, reg, value);
    }

    pub fn shl_r64_imm(&mut self, reg: u8, count: u8) {
        self.code.push(rex(true, false, reg >= 8));
        self.code.push(0xC1);
        self.code.push(modrm(3, 4, reg));
        self.code.push(count);
    }

    pub fn sar_r64_imm(&mut self, reg: u8, count: u8) {
        self.code.push(rex(true, false, reg >= 8));
        self.code.push(0xC1);
        self.code.push(modrm(3, 7, reg));
        self.code.push(count);
    }

    pub fn and_r64_r64(&mut self, dst: u8, src: u8) {
        self.alu_r64_r64(0x21, dst, src);
    }

    fn unary_r64(&mut self, ext: u8, reg: u8) {
        self.code.push(rex(true, false, reg >= 8));
        self.code.push(0xF7);
        self.code.push(modrm(3, ext, reg));
    }

    pub fn neg_r64(&mut self, reg: u8) {
        self.unary_r64(3, reg);
    }
    pub fn not_r64(&mut self, reg: u8) {
        self.unary_r64(2, reg);
    }
    pub fn div_r64(&mut self, reg: u8) {
        self.unary_r64(6, reg);
    }
    pub fn idiv_r64(&mut self, reg: u8) {
        self.unary_r64(7, reg);
    }

    pub fn imul_r64_r64(&mut self, dst: u8, src: u8) {
        self.code.push(rex(true, dst >= 8, src >= 8));
        self.code.push(0x0F);
        self.code.push(0xAF);
        self.code.push(modrm(3, dst, src));
    }

    pub fn cqo(&mut self) {
        self.code.extend_from_slice(&[0x48, 0x99]);
    }

    pub fn inc_r64(&mut self, reg: u8) {
        self.code.push(rex(true, false, reg >= 8));
        self.code.push(0xFF);
        self.code.push(modrm(3, 0, reg));
    }

    pub fn dec_r64(&mut self, reg: u8) {
        self.code.push(rex(true, false, reg >= 8));
        self.code.push(0xFF);
        self.code.push(modrm(3, 1, reg));
    }

    pub fn setcc_r64(&mut self, cc: u8, reg: u8) {
        self.xor_r64_r64(reg, reg);
        if reg >= 8 {
            self.code.push(0x41); // REX.B (byte op, no REX.W)
        }
        self.code.push(0x0F);
        self.code.push(0x90 + cc);
        self.code.push(modrm(3, 0, reg));
    }

    pub fn movzx_r64_r32(&mut self, dst: u8, src: u8) {
        self.code.push(rex(true, src >= 8, dst >= 8));
        self.code.push(0x0F);
        self.code.push(0xB7);
        self.code.push(modrm(3, src, dst));
    }

    /// `movzx dst64, byte [base + disp]` (unsigned byte load; used for
    /// string bytes / index-into-str).
    pub fn movzx_r64_load_byte(&mut self, dst: u8, base: u8, disp: i32) {
        self.code.push(rex(true, dst >= 8, base >= 8));
        self.code.push(0x0F);
        self.code.push(0xB6);
        let tail: Vec<u8>;
        let mode: u8;
        if disp == 0 && (base & 7) != 5 {
            mode = 0;
            tail = Vec::new();
        } else if (-128..=127).contains(&disp) {
            mode = 1;
            tail = vec![disp as i8 as u8];
        } else {
            mode = 2;
            tail = disp.to_le_bytes().to_vec();
        }
        if (base & 7) == 4 {
            self.code.push(modrm(mode, dst, base));
            self.code.push(0x24); // SIB: [rsp]/[r12]
        } else {
            self.code.push(modrm(mode, dst, base));
        }
        self.code.extend_from_slice(&tail);
    }

    // -- byte stores through a pointer register (itoa scratch) --
    pub fn store_byte_r64(&mut self, ptr: u8, src8: u8) {
        if (ptr & 7) == 4 {
            self.set_err("byte store through rsp/r12 needs a SIB byte".to_string());
            return;
        }
        self.code.push(rex(false, src8 >= 8, ptr >= 8));
        self.code.push(0x88);
        // mod=00 rm=101 is RIP-relative, so [rbp]/[r13] need mod=01
        // with a zero disp8 (same quirk `mem` already handles).
        if (ptr & 7) == 5 {
            self.code.push(modrm(1, src8, ptr));
            self.code.push(0);
        } else {
            self.code.push(modrm(0, src8, ptr));
        }
    }

    pub fn store_byte_imm(&mut self, ptr: u8, value: u8) {
        if (ptr & 7) == 4 {
            self.set_err("byte store through rsp/r12 needs a SIB byte".to_string());
            return;
        }
        self.code.push(rex(false, false, ptr >= 8));
        self.code.push(0xC6);
        if (ptr & 7) == 5 {
            self.code.push(modrm(1, 0, ptr));
            self.code.push(0);
        } else {
            self.code.push(modrm(0, 0, ptr));
        }
        self.code.push(value);
    }

    // -- control flow --
    pub fn jmp(&mut self, name: &str) {
        self.code.push(0xE9);
        self.rel32(name);
    }

    pub fn call(&mut self, name: &str) {
        self.code.push(0xE8);
        self.rel32(name);
    }

    pub fn jcc(&mut self, cc: u8, name: &str) {
        self.code.push(0x0F);
        self.code.push(0x80 + cc);
        self.rel32(name);
    }

    pub fn ret(&mut self) {
        self.code.push(0xC3);
    }

    pub fn leave(&mut self) {
        self.code.push(0xC9);
    }

    pub fn syscall(&mut self) {
        self.code.extend_from_slice(&[0x0F, 0x05]);
    }

    pub fn nop(&mut self) {
        self.code.push(0x90);
    }
}

impl Default for Assembler {
    fn default() -> Self {
        Self::new()
    }
}

/// Inner errors from the assembler are compiler bugs / label
/// bookkeeping, never user input; keep the type visible for tests.
pub type AsmError = CompileError;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn answer_42_encodings() {
        // Same program as tools/elf_emitter.py's documented example:
        // _start: call answer; mov rdi, rax; mov rax, 60; syscall
        // answer: mov rax, 42; ret
        let mut a = Assembler::new();
        a.label("_start");
        a.call("answer");
        a.mov_r64_r64(RDI, RAX);
        a.mov_r64_imm(RAX, 60);
        a.syscall();
        a.label("answer");
        a.mov_r64_imm(RAX, 42);
        a.ret();
        let code = a.finish().unwrap();
        // call rel32 (5) + mov rdi,rax (48 89 c7) + mov rax,60
        // (48 c7 c0 3c 00 00 00) + syscall (0f 05) = 17 bytes, then
        // answer: mov rax,42 (48 c7 c0 2a..) + ret.
        assert_eq!(&code[0..5], &[0xE8, 12, 0, 0, 0]);
        assert_eq!(&code[5..8], &[0x48, 0x89, 0xC7]);
        assert_eq!(code.len(), 17 + 8);
    }

    #[test]
    fn undefined_label_is_error() {
        let mut a = Assembler::new();
        a.jmp("nowhere");
        assert!(a.finish().is_err());
    }
}
