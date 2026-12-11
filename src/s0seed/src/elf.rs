//! Direct strict-profile ELF64 wrapping.
//!
//! Rust port of `tools/elf_emitter.py::_wrap` / `emit_code`: base
//! `0x400000`, `e_phoff == 64`, one page-aligned (`p_align == 0x1000`)
//! R+X `PT_LOAD` covering the whole file, one non-exec `PT_GNU_STACK`,
//! no sections, no notes, no `PT_INTERP`/`PT_DYNAMIC`, zero padding
//! (the layout is immediately followed by code; there are no gaps).
//! This satisfies `tools/elf_check.py --strict` (BOOTSTRAP SS7 BS-E).
//!
//! `emit_code_checked` additionally self-checks the produced bytes
//! against those invariants before returning them (BS-E10 duty: an
//! emitter must publish nothing on self-check failure).

use crate::{codegen_error, Result};

pub const BASE: u64 = 0x400000;
const EHDR_SIZE: u64 = 64;
const PHDR_SIZE: u64 = 56;
const PHNUM: u16 = 2;
const ET_EXEC: u16 = 2;
const EM_X86_64: u16 = 62;
const PT_LOAD: u32 = 1;
const PT_GNU_STACK: u32 = 0x6474_E551;
const PF_X: u32 = 1;
const PF_W: u32 = 2;
const PF_R: u32 = 4;

fn w16(out: &mut Vec<u8>, v: u16) {
    out.extend_from_slice(&v.to_le_bytes());
}
fn w32(out: &mut Vec<u8>, v: u32) {
    out.extend_from_slice(&v.to_le_bytes());
}
fn w64(out: &mut Vec<u8>, v: u64) {
    out.extend_from_slice(&v.to_le_bytes());
}

/// Wrap raw code (+ trailing data) in the strict ELF layout.
/// Entry is at offset `entry_offset` within `code` (0 for S0 output).
pub fn wrap(code: &[u8], entry_offset: usize) -> Result<Vec<u8>> {
    if code.is_empty() {
        return Err(codegen_error("cannot emit an empty program"));
    }
    if entry_offset >= code.len() {
        return Err(codegen_error(format!(
            "entry_offset {entry_offset} outside code"
        )));
    }
    let code_off = EHDR_SIZE + PHNUM as u64 * PHDR_SIZE;
    let entry = BASE + code_off + entry_offset as u64;
    let total = code_off + code.len() as u64;

    let mut out = Vec::with_capacity(total as usize);
    // e_ident
    out.extend_from_slice(&[0x7F, b'E', b'L', b'F', 2, 1, 1, 0, 0]);
    out.extend_from_slice(&[0u8; 7]);
    // rest of ehdr
    w16(&mut out, ET_EXEC);
    w16(&mut out, EM_X86_64);
    w32(&mut out, 1); // e_version
    w64(&mut out, entry);
    w64(&mut out, EHDR_SIZE); // e_phoff == 64
    w64(&mut out, 0); // e_shoff
    w32(&mut out, 0); // e_flags
    w16(&mut out, EHDR_SIZE as u16);
    w16(&mut out, PHDR_SIZE as u16);
    w16(&mut out, PHNUM);
    w16(&mut out, 0); // e_shentsize
    w16(&mut out, 0); // e_shnum
    w16(&mut out, 0); // e_shstrndx
    debug_assert_eq!(out.len(), EHDR_SIZE as usize);
    // phdr[0]: PT_LOAD R+X whole file
    w32(&mut out, PT_LOAD);
    w32(&mut out, PF_R | PF_X);
    w64(&mut out, 0);
    w64(&mut out, BASE);
    w64(&mut out, BASE);
    w64(&mut out, total);
    w64(&mut out, total);
    w64(&mut out, 0x1000);
    // phdr[1]: PT_GNU_STACK RW, empty
    w32(&mut out, PT_GNU_STACK);
    w32(&mut out, PF_R | PF_W);
    w64(&mut out, 0);
    w64(&mut out, 0);
    w64(&mut out, 0);
    w64(&mut out, 0);
    w64(&mut out, 0);
    w64(&mut out, 16);
    debug_assert_eq!(out.len(), EHDR_SIZE as usize + 2 * PHDR_SIZE as usize);
    out.extend_from_slice(code);
    Ok(out)
}

fn r16(b: &[u8], off: usize) -> u16 {
    u16::from_le_bytes([b[off], b[off + 1]])
}
fn r32(b: &[u8], off: usize) -> u32 {
    u32::from_le_bytes([b[off], b[off + 1], b[off + 2], b[off + 3]])
}
fn r64(b: &[u8], off: usize) -> u64 {
    let mut a = [0u8; 8];
    a.copy_from_slice(&b[off..off + 8]);
    u64::from_le_bytes(a)
}

/// Minimal strict-profile self-check (BS-E1..BS-E9 invariants of the
/// layout `wrap` emits). This is a self-check of our own fixed
/// layout, not a general ELF validator; external validation with
/// `tools/elf_check.py --strict` remains the normative gate.
pub fn validate_strict(bytes: &[u8]) -> Result<()> {
    fn bad(msg: &str) -> crate::CompileError {
        codegen_error(format!("ELF self-check failed (BS-E10): {msg}"))
    }
    if bytes.len() < 176 {
        return Err(bad("file shorter than ehdr + 2 phdrs"));
    }
    if &bytes[0..4] != b"\x7fELF" {
        return Err(bad("bad magic"));
    }
    if bytes[4] != 2 || bytes[5] != 1 || bytes[6] != 1 || bytes[7] != 0 || bytes[8] != 0 {
        return Err(bad("EI_CLASS/EI_DATA/EI_VERSION/EI_OSABI/EI_ABIVERSION"));
    }
    if bytes[9..16].iter().any(|&x| x != 0) {
        return Err(bad("nonzero EI_PAD"));
    }
    if r16(bytes, 16) != ET_EXEC || r16(bytes, 18) != EM_X86_64 || r32(bytes, 20) != 1 {
        return Err(bad("e_type/e_machine/e_version"));
    }
    let entry = r64(bytes, 24);
    if r64(bytes, 32) != EHDR_SIZE || r64(bytes, 40) != 0 || r32(bytes, 48) != 0 {
        return Err(bad("e_phoff/e_shoff/e_flags"));
    }
    if r16(bytes, 52) != 64 || r16(bytes, 54) != 56 || r16(bytes, 56) != PHNUM {
        return Err(bad("e_ehsize/e_phentsize/e_phnum"));
    }
    if r16(bytes, 58) != 0 || r16(bytes, 60) != 0 || r16(bytes, 62) != 0 {
        return Err(bad("section header fields must be zero"));
    }
    // phdr[0] at 64
    if r32(bytes, 64) != PT_LOAD || r32(bytes, 68) != PF_R | PF_X {
        return Err(bad("phdr[0] must be PT_LOAD R+X"));
    }
    if r64(bytes, 72) != 0 || r64(bytes, 80) != BASE || r64(bytes, 88) != BASE {
        return Err(bad("phdr[0] offset/vaddr/paddr"));
    }
    let total = bytes.len() as u64;
    if r64(bytes, 96) != total || r64(bytes, 104) != total || r64(bytes, 112) != 0x1000 {
        return Err(bad("phdr[0] filesz/memsz/align"));
    }
    if entry <= BASE + 176 - 1 || entry >= BASE + total {
        return Err(bad("entry point outside executable PT_LOAD"));
    }
    // phdr[1] at 120: PT_GNU_STACK RW, empty
    if r32(bytes, 120) != PT_GNU_STACK || r32(bytes, 124) != PF_R | PF_W {
        return Err(bad("phdr[1] must be PT_GNU_STACK RW"));
    }
    if r64(bytes, 128) != 0
        || r64(bytes, 136) != 0
        || r64(bytes, 144) != 0
        || r64(bytes, 152) != 0
        || r64(bytes, 160) != 0
    {
        return Err(bad("PT_GNU_STACK fields must be zero"));
    }
    Ok(())
}

/// Wrap + self-check; publishes nothing (returns `Err`) on failure.
pub fn emit_code_checked(code: &[u8]) -> Result<Vec<u8>> {
    let bytes = wrap(code, 0)?;
    validate_strict(&bytes)?;
    Ok(bytes)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wrap_passes_self_check_and_is_deterministic() {
        let code = [0xB8u8, 60, 0, 0, 0, 0xBF, 0, 0, 0, 0, 0x0F, 0x05];
        let a = emit_code_checked(&code).unwrap();
        let b = emit_code_checked(&code).unwrap();
        assert_eq!(a, b);
        assert_eq!(&a[0..4], b"\x7fELF");
        assert_eq!(r64(&a, 24), BASE + 176);
        validate_strict(&a).unwrap();
    }

    #[test]
    fn self_check_rejects_mutation() {
        let mut a = emit_code_checked(&[0x90]).unwrap();
        a[16] = 3; // e_type -> ET_REL
        assert!(validate_strict(&a).is_err());
    }
}
