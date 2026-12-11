#!/usr/bin/env python3
"""Validator for the Nova direct ELF profile (SPEC-0001 DLOG Bootstap).

Profile (v0/v1): a hand-emitted, deterministic, static x86-64 Linux
executable. No interpreter, no dynamic linking, no build-id, image base
``0x400000``, and all file padding must be zero so the bytes are a pure
function of the emitted content (fixpoint S1 == S2 == S3 SHA256).

Hard rules (always errors):

  E001 truncated file / header out of bounds      E013 PT_INTERP present
  E002 bad ELF magic                              E014 PT_DYNAMIC present
  E003 EI_CLASS != ELFCLASS64                     E015 GNU build-id note
  E004 EI_DATA != ELFDATA2LSB                     E016 implied base != 0x400000
                                                     (or a LOAD below it)
  E005 EI_VERSION/EI_PAD (ident pad must be 0)    E017 entry not in an
                                                     executable PT_LOAD
  E006 e_type != ET_EXEC                          E018 PT_LOAD range/alignment/
                                                     filesz>memsz/flags invalid
  E007 e_machine != EM_X86_64                     E019 overlapping PT_LOAD
  E008 e_version != EV_CURRENT                       virtual ranges
  E009 e_ehsize != 64                             E020 nonzero padding byte
  E010 program-header table invalid / extended    E021 section headers malformed
       numbering (PN_XNUM) unsupported
  E011 reserved (unused)                          E025/E026 note/other-phdr
  E012 no PT_LOAD segment                            in strict mode (see below)

``--strict`` additionally enforces the canonical direct-emission layout
(each violation is an error; in default mode most are warnings only):
no section headers at all, ``e_phoff == 64``, only PT_LOAD/PT_GNU_STACK
program headers (no PT_NOTE at all), PT_LOAD ``p_align == 0x1000``,
``p_paddr == p_vaddr``, PT_LOADs in ascending vaddr order, zero
``e_flags``, SysV OSABI with zero ABI version, no executable stack.

Default mode deliberately tolerates layouts produced by ``as``/``ld``
(e.g. section headers, a GNU property note) as warnings, while still
rejecting every hard rule above.

Usage:
    python3 tools/elf_check.py [--strict] [--json] [--quiet] FILE...

Exit status: 0 = all files valid, 1 = a profile violation, 2 = I/O error.
Stdlib only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

BASE = 0x400000

ET_EXEC = 2
EM_X86_64 = 62

PT_NULL = 0
PT_LOAD = 1
PT_DYNAMIC = 2
PT_INTERP = 3
PT_NOTE = 4
PT_GNU_STACK = 0x6474E551

PF_X = 1
PF_W = 2
PF_R = 4

SHT_NOTE = 7
SHT_NOBITS = 8

NT_GNU_BUILD_ID = 3

SHN_UNDEF = 0
SHN_XINDEX = 0xFFFF
PN_XNUM = 0xFFFF

_EHDR = struct.Struct("<16sHHIQQQIHHHHHH")   # 64 bytes
_PHDR = struct.Struct("<IIQQQQQQ")           # 56 bytes
_SHDR = struct.Struct("<IIQQQQIIQQ")         # 64 bytes
_NOTE_HDR = struct.Struct("<III")            # 12 bytes

assert _EHDR.size == 64 and _PHDR.size == 56 and _SHDR.size == 64


@dataclass
class Issue:
    severity: str  # "error" | "warning"
    code: str
    message: str

    def to_dict(self) -> dict:
        return {"severity": self.severity, "code": self.code,
                "message": self.message}


@dataclass
class LoadSegment:
    index: int
    offset: int
    vaddr: int
    paddr: int
    filesz: int
    memsz: int
    flags: int
    align: int

    @property
    def flag_str(self) -> str:
        s = "".join(c for bit, c in ((PF_R, "r"), (PF_W, "w"), (PF_X, "x"))
                    if self.flags & bit)
        return s or "-"

    def to_dict(self) -> dict:
        return {"index": self.index, "offset": self.offset,
                "vaddr": self.vaddr, "paddr": self.paddr,
                "filesz": self.filesz, "memsz": self.memsz,
                "flags": self.flags, "flag_str": self.flag_str,
                "align": self.align}


@dataclass
class Report:
    path: str | None
    size: int
    sha256: str
    strict: bool = False
    entry: int | None = None
    e_type: int | None = None
    machine: int | None = None
    loads: list[LoadSegment] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    def codes(self) -> list[str]:
        return [i.code for i in self.issues]

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "ok": self.ok,
            "strict": self.strict,
            "size": self.size,
            "sha256": self.sha256,
            "e_type": self.e_type,
            "machine": self.machine,
            "entry": self.entry,
            "entry_hex": hex(self.entry) if self.entry is not None else None,
            "base": BASE,
            "loads": [ld.to_dict() for ld in self.loads],
            "issues": [i.to_dict() for i in self.issues],
        }


def _align4(n: int) -> int:
    return (n + 3) & ~3


def _is_pow2(n: int) -> bool:
    return n > 0 and (n & (n - 1)) == 0


def _check_notes(data: bytes, start: int, size: int, where: str,
                 report: Report, strict: bool) -> None:
    """Scan one note segment/section for a GNU build-id.

    Any other note is a warning by default, an error under --strict
    (the canonical profile emits no notes at all).
    """
    def flag(msg: str) -> None:
        if strict:
            report.issues.append(Issue("error", "E025", msg))
        else:
            report.issues.append(Issue("warning", "W025", msg))

    end = start + size
    off = start
    seen_any = False
    if size == 0:
        # A PT_NOTE/SHT_NOTE carrying no bytes is still a note segment;
        # the canonical strict profile permits no notes at all.
        flag(f"empty note in {where} at file offset {start:#x}")
        return
    while off + _NOTE_HDR.size <= end:
        namesz, descsz, ntype = _NOTE_HDR.unpack_from(data, off)
        name_start = off + _NOTE_HDR.size
        desc_start = name_start + _align4(namesz)
        next_off = desc_start + _align4(descsz)
        if desc_start > end or next_off > end:
            # A readable GNU build-id name/type is the hard E015 rule
            # even when descsz lies past the end of the segment.
            if name_start + namesz <= end:
                nm = data[name_start:name_start + namesz].rstrip(b"\x00")
                if nm == b"GNU" and ntype == NT_GNU_BUILD_ID:
                    report.issues.append(Issue(
                        "error", "E015",
                        f"GNU build-id note in {where} at file offset "
                        f"{off:#x} (profile forbids build-id; declared "
                        f"descsz exceeds segment)"))
            flag(f"malformed note in {where} at file offset {off:#x}: "
                 f"namesz={namesz} descsz={descsz} exceeds segment")
            return
        name = data[name_start:name_start + namesz].rstrip(b"\x00")
        if name == b"GNU" and ntype == NT_GNU_BUILD_ID:
            report.issues.append(Issue(
                "error", "E015",
                f"GNU build-id note in {where} at file offset {off:#x} "
                f"(profile forbids build-id)"))
        else:
            seen_any = True
            flag(f"note in {where} at file offset {off:#x} "
                 f"(name={name!r} type={ntype})")
        if next_off <= off:  # cannot advance; avoid an infinite loop
            flag(f"malformed note in {where} at file offset {off:#x}: "
                 "zero advance")
            return
        off = next_off
    if off != end:
        # Trailing partial header / pad. Zero bytes are fine only as
        # padding after a well-formed note; a segment too small to hold
        # even one note header is malformed even when all-zero.
        if data[off:end].strip(b"\x00"):
            flag(f"malformed trailing bytes in note {where} "
                 f"at file offset {off:#x}")
        elif seen_any:
            pass  # zero padding after a well-formed note is fine
        else:
            flag(f"malformed note in {where} at file offset {off:#x}: "
                 f"no complete note header within segment")


def validate_bytes(data: bytes, *, strict: bool = False,
                   name: str | None = None) -> Report:
    """Validate raw bytes against the Nova direct ELF profile."""
    report = Report(path=name, size=len(data),
                    sha256=hashlib.sha256(data).hexdigest(), strict=strict)

    def err(code: str, msg: str) -> None:
        report.issues.append(Issue("error", code, msg))

    def warn(code: str, msg: str) -> None:
        report.issues.append(Issue("warning", code, msg))

    def profile(code_no: str, msg: str) -> None:
        """Strict-tier rule: error under --strict, warning otherwise."""
        if strict:
            err("E" + code_no, msg)
        else:
            warn("W" + code_no, msg)

    # --- ELF identification -------------------------------------------
    if len(data) < 16:
        err("E001", f"file too short ({len(data)} bytes) for ELF ident")
        return report
    if data[:4] != b"\x7fELF":
        err("E002", f"bad magic {data[:4]!r}, expected b'\\x7fELF'")
        return report
    ei_class, ei_data, ei_version, ei_osabi, ei_abiversion = data[4:9]
    fatal = False
    if ei_class != 2:
        err("E003", f"EI_CLASS={ei_class}, expected ELFCLASS64 (2)")
        fatal = True  # 32-bit layout differs; do not misparse
    if ei_data != 1:
        err("E004", f"EI_DATA={ei_data}, expected ELFDATA2LSB (1)")
        fatal = True  # profile is little-endian only
    if ei_version != 1:
        err("E005", f"EI_VERSION={ei_version}, expected EV_CURRENT (1)")
    if ei_osabi != 0:
        profile("005", f"EI_OSABI={ei_osabi}, expected ELFOSABI_SYSV (0)")
    if ei_abiversion != 0:
        profile("005", f"EI_ABIVERSION={ei_abiversion}, expected 0")
    if any(data[9:16]):
        err("E005", "nonzero EI_PAD bytes (ident padding must be zero): "
            + data[9:16].hex())
    if fatal:
        return report
    if len(data) < _EHDR.size:
        err("E001", f"file too short ({len(data)} bytes) for ELF64 header")
        return report

    (_ident, e_type, e_machine, e_version, e_entry, e_phoff, e_shoff,
     e_flags, e_ehsize, e_phentsize, e_phnum, e_shentsize, e_shnum,
     e_shstrndx) = _EHDR.unpack_from(data, 0)
    report.e_type = e_type
    report.machine = e_machine
    report.entry = e_entry

    if e_type != ET_EXEC:
        err("E006", f"e_type={e_type}, expected ET_EXEC (2)")
    if e_machine != EM_X86_64:
        err("E007", f"e_machine={e_machine}, expected EM_X86_64 (62)")
    if e_version != 1:
        err("E008", f"e_version={e_version}, expected EV_CURRENT (1)")
    if e_flags != 0:
        profile("009", f"e_flags={e_flags:#x}, expected 0")
    if e_ehsize != _EHDR.size:
        err("E009", f"e_ehsize={e_ehsize}, expected 64")

    # --- program header table ------------------------------------------
    loads: list[LoadSegment] = []
    phdr_end = _EHDR.size
    if e_phnum == 0:
        err("E010", "e_phnum=0: no program headers")
    elif e_phnum == PN_XNUM:
        err("E010", "e_phnum=PN_XNUM: extended phnum unsupported by profile")
    else:
        if e_phentsize != _PHDR.size:
            err("E010", f"e_phentsize={e_phentsize}, expected 56")
        stride = e_phentsize if e_phentsize >= _PHDR.size else _PHDR.size
        phdr_end = e_phoff + e_phnum * stride
        if e_phoff == 0:
            err("E010", "e_phoff=0 with e_phnum>0")
        elif e_phoff % 8:
            err("E010", f"e_phoff={e_phoff} not 8-byte aligned")
        if phdr_end > len(data):
            err("E010", f"program header table [{e_phoff:#x},{phdr_end:#x}) "
                f"extends past end of file ({len(data):#x})")
            return report
        if e_phoff != _EHDR.size:
            profile("022", f"e_phoff={e_phoff}, expected 64 "
                    "(phdrs immediately after ELF header)")

        gnu_stack_count = 0
        for i in range(e_phnum):
            off = e_phoff + i * stride
            (p_type, p_flags, p_offset, p_vaddr, p_paddr, p_filesz,
             p_memsz, p_align) = _PHDR.unpack_from(data, off)
            where = f"phdr[{i}] (PT type={p_type:#x})"
            if p_flags & ~(PF_R | PF_W | PF_X):
                err("E018", f"{where}: invalid segment flags {p_flags:#x}")
            if p_type == PT_LOAD:
                seg = LoadSegment(i, p_offset, p_vaddr, p_paddr, p_filesz,
                                  p_memsz, p_flags, p_align)
                loads.append(seg)
                if p_filesz > p_memsz:
                    err("E018", f"{where}: p_filesz {p_filesz:#x} > "
                        f"p_memsz {p_memsz:#x}")
                if p_offset + p_filesz > len(data):
                    err("E018", f"{where}: file range [{p_offset:#x},"
                        f"{p_offset + p_filesz:#x}) past end of file "
                        f"({len(data):#x})")
                if p_align not in (0, 1) and not _is_pow2(p_align):
                    err("E018", f"{where}: p_align {p_align:#x} not a "
                        "power of two")
                elif p_align > 1 and (p_vaddr - p_offset) % p_align:
                    err("E018", f"{where}: p_vaddr {p_vaddr:#x} and "
                        f"p_offset {p_offset:#x} not congruent modulo "
                        f"p_align {p_align:#x}")
                if p_vaddr + p_memsz > 0xFFFFFFFFFFFFFFFF:
                    err("E018", f"{where}: virtual range wraps past 2^64")
                if p_vaddr < BASE:
                    err("E016", f"{where}: p_vaddr {p_vaddr:#x} below "
                        f"image base {BASE:#x}")
                if p_paddr != p_vaddr:
                    profile("024", f"{where}: p_paddr {p_paddr:#x} != "
                        f"p_vaddr {p_vaddr:#x}")
                if strict and p_align != 0x1000:
                    err("E023", f"{where}: p_align {p_align:#x}, "
                        "expected 0x1000 in canonical profile")
            elif p_type == PT_INTERP:
                err("E013", f"{where}: PT_INTERP present (profile is "
                    "static, no interpreter)")
            elif p_type == PT_DYNAMIC:
                err("E014", f"{where}: PT_DYNAMIC present (profile is "
                    "static, no dynamic linking)")
            elif p_type == PT_NOTE:
                if p_offset + p_filesz > len(data):
                    err("E018", f"{where}: note range past end of file")
                else:
                    _check_notes(data, p_offset, p_filesz, where,
                                 report, strict)
            elif p_type == PT_GNU_STACK:
                if p_flags & PF_X:
                    profile("026", f"{where}: executable stack requested")
                elif p_filesz or p_memsz:
                    profile("026", f"{where}: PT_GNU_STACK with nonzero "
                        "filesz/memsz")
                # canonical profile tolerates a plain RW GNU_STACK
            else:
                profile("026", f"{where}: unexpected program header type "
                    f"{p_type:#x} (canonical profile allows only PT_LOAD "
                    "and PT_GNU_STACK)")

    report.loads = loads

    # --- image base, entry, load ordering/overlap ----------------------
    if not loads:
        err("E012", "no PT_LOAD segment")
    else:
        implied = min(s.vaddr - s.offset for s in loads)
        min_vaddr = min(s.vaddr for s in loads)
        if implied != BASE and min_vaddr != BASE:
            err("E016", f"implied image base {implied:#x} "
                f"(min p_vaddr-p_offset), min p_vaddr {min_vaddr:#x}; "
                f"expected base {BASE:#x}")
        in_order = all(loads[k].vaddr <= loads[k + 1].vaddr
                       for k in range(len(loads) - 1))
        if not in_order:
            profile("024", "PT_LOAD segments not in ascending vaddr order")
        by_vaddr = sorted(loads, key=lambda s: s.vaddr)
        for a, b in zip(by_vaddr, by_vaddr[1:]):
            if a.memsz and b.memsz and b.vaddr < a.vaddr + a.memsz:
                err("E019", f"overlapping PT_LOAD virtual ranges: "
                    f"[{a.vaddr:#x},{a.vaddr + a.memsz:#x}) and "
                    f"[{b.vaddr:#x},{b.vaddr + b.memsz:#x})")
        exec_loads = [s for s in loads if s.flags & PF_X]
        entry_ok = any(s.vaddr <= e_entry < s.vaddr + s.filesz
                       for s in exec_loads)
        if not exec_loads:
            err("E017", "no executable PT_LOAD segment")
        elif not entry_ok:
            err("E017", f"e_entry {e_entry:#x} not inside any executable "
                "PT_LOAD file range")

    # --- section headers (tolerated by default, banned by --strict) ----
    section_ranges: list[tuple[int, int]] = []
    if e_shoff == 0 and e_shnum == 0:
        if e_shentsize not in (0, _SHDR.size):
            profile("021", f"e_shentsize={e_shentsize} with no sections")
        if e_shstrndx != SHN_UNDEF:
            warn("W021", f"e_shstrndx={e_shstrndx} with no sections")
    elif e_shoff == 0 or e_shnum == 0:
        err("E021", f"inconsistent section header fields: e_shoff="
            f"{e_shoff:#x} e_shnum={e_shnum}")
    else:
        if strict:
            err("E021", "section headers present (canonical profile has "
                "e_shoff=e_shnum=0)")
        else:
            warn("W021", f"section headers present (e_shoff={e_shoff:#x}, "
                f"e_shnum={e_shnum}); canonical profile has none")
        if e_shnum == PN_XNUM or e_shstrndx == SHN_XINDEX:
            err("E021", "extended section numbering unsupported by profile")
        if e_shentsize != _SHDR.size:
            err("E021", f"e_shentsize={e_shentsize}, expected 64")
        else:
            sh_end = e_shoff + e_shnum * _SHDR.size
            if sh_end > len(data):
                err("E021", f"section header table [{e_shoff:#x},"
                    f"{sh_end:#x}) past end of file ({len(data):#x})")
            else:
                section_ranges.append((e_shoff, sh_end))
                if e_shstrndx >= e_shnum and e_shstrndx != SHN_UNDEF:
                    warn("W021", f"e_shstrndx={e_shstrndx} out of range "
                        f"(e_shnum={e_shnum})")
                for si in range(e_shnum):
                    (_nm, sh_type, _fl, _addr, sh_offset, sh_size,
                     _link, _info, _al, _es) = _SHDR.unpack_from(
                        data, e_shoff + si * _SHDR.size)
                    if sh_type == SHT_NOBITS:
                        continue
                    if sh_size == 0:
                        continue
                    if sh_offset + sh_size > len(data):
                        err("E021", f"section[{si}] file range "
                            f"[{sh_offset:#x},{sh_offset + sh_size:#x}) "
                            "past end of file")
                        continue
                    section_ranges.append((sh_offset, sh_offset + sh_size))
                    if sh_type == SHT_NOTE:
                        _check_notes(data, sh_offset, sh_size,
                                     f"section[{si}] (SHT_NOTE)",
                                     report, strict)

    # --- deterministic padding -----------------------------------------
    # Every file byte must be accounted for by the ELF header + phdr
    # table, a PT_LOAD file range, or (when sections exist) section
    # contents / the section header table. Any other byte is padding
    # and must be zero.
    covered: list[tuple[int, int]] = [(0, min(phdr_end, len(data)))]
    for s in loads:
        a, b = s.offset, min(s.offset + s.filesz, len(data))
        if b > a:
            covered.append((a, b))
    covered.extend(section_ranges)
    covered.sort()
    merged: list[list[int]] = []
    for a, b in covered:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    gaps: list[tuple[int, int]] = []
    pos = 0
    for a, b in merged:
        if a > pos:
            gaps.append((pos, a))
        pos = max(pos, b)
    if pos < len(data):
        gaps.append((pos, len(data)))
    reported = 0
    for a, b in gaps:
        if data[a:b].strip(b"\x00"):
            err("E020", f"nonzero padding byte(s) in file gap "
                f"[{a:#x},{b:#x}) (deterministic padding must be zero)")
            reported += 1
            if reported >= 32:
                err("E020", "further nonzero padding gaps suppressed")
                break

    return report


def validate_path(path: str | Path, *, strict: bool = False) -> Report:
    p = Path(path)
    return validate_bytes(p.read_bytes(), strict=strict, name=str(p))


def _fmt_report(report: Report) -> str:
    head = (f"{'OK' if report.ok else 'FAIL'} {report.path} "
            f"size={report.size} sha256={report.sha256}")
    if report.entry is not None:
        head += f" entry={report.entry:#x}"
    head += f" loads={len(report.loads)}"
    lines = [head]
    for i in report.issues:
        lines.append(f"  {i.severity.upper():5} {i.code} {i.message}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="elf_check",
        description="Validate ELF files against the Nova direct ELF "
                    "profile (ET_EXEC x86-64, base 0x400000, static, "
                    "deterministic zero padding).")
    ap.add_argument("files", metavar="FILE", nargs="+",
                    help="ELF file(s) to validate")
    ap.add_argument("--strict", action="store_true",
                    help="enforce canonical direct-emission layout "
                         "(no sections/notes, page-aligned loads, ...)")
    ap.add_argument("--json", action="store_true",
                    help="emit a JSON report instead of text")
    ap.add_argument("-q", "--quiet", action="store_true",
                    help="suppress OK lines (failures still printed)")
    args = ap.parse_args(argv)

    reports: list[Report] = []
    io_failed = False
    for f in args.files:
        try:
            reports.append(validate_path(f, strict=args.strict))
        except OSError as exc:
            io_failed = True
            print(f"elf_check: {f}: {exc.strerror or exc}", file=sys.stderr)
            if args.json:
                reports.append(Report(
                    path=f, size=0,
                    sha256=hashlib.sha256(b"").hexdigest(),
                    strict=args.strict,
                    issues=[Issue("error", "EIO",
                                  f"cannot read file: {exc}")]))
    ok = all(r.ok for r in reports) and not io_failed

    if args.json:
        print(json.dumps({"ok": ok, "strict": args.strict,
                          "files": [r.to_dict() for r in reports]},
                         indent=2))
    else:
        for r in reports:
            if args.quiet and r.ok:
                continue
            print(_fmt_report(r))

    if io_failed:
        return 2
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
