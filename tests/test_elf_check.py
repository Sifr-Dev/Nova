"""elf_check tests: tiny generated ELFs, stdlib unittest only.

Run:  python3 -m unittest tests.test_elf_check
  or: python3 -m unittest discover -s tests
"""
import hashlib
import importlib.util
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "elf_check.py"

_spec = importlib.util.spec_from_file_location("elf_check", TOOL)
elf_check = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = elf_check  # dataclasses need the registered module
_spec.loader.exec_module(elf_check)

BASE = 0x400000
ET_EXEC, ET_DYN = 2, 3
PT_LOAD, PT_DYNAMIC, PT_INTERP, PT_NOTE, PT_GNU_STACK = 1, 2, 3, 4, 0x6474E551
PF_R, PF_W, PF_X = 4, 2, 1
# exit(42) syscall stub
CODE = b"\xb8\x3c\x00\x00\x00\xbf\x2a\x00\x00\x00\x0f\x05"


def _note(name=b"GNU\x00", ntype=3, desc=b"\x11" * 20):
    def pad4(b):
        return b + b"\x00" * (-len(b) % 4)
    return struct.pack("<III", len(name), len(desc), ntype) + pad4(name) + pad4(desc)


def build_elf(*, e_type=ET_EXEC, machine=62, ei_class=2, ei_data=1, osabi=0,
              abi=0, base=BASE, load_flags=PF_R | PF_X, load_align=0x1000,
              header_gap=0, pad_fill=0, load_after_gap=False, trailer=b"",
              trailer_type=None, entry=None, with_null_section=False,
              trailing=b""):
    """Minimal direct ELF: ELF header + phdr(s) [+ zero gap] + code [+ trailer].

    By default one PT_LOAD at offset 0 / vaddr `base` covers the header,
    phdrs, code and trailer. `load_after_gap` instead starts the LOAD at
    the code, leaving the gap as (uncovered) padding.
    """
    types = [PT_LOAD]
    if trailer_type is not None:
        types.append(trailer_type)
    phnum = len(types)
    phdr_end = 64 + 56 * phnum
    code_off = phdr_end + header_gap
    content_end = code_off + len(CODE) + len(trailer)

    if load_after_gap:
        load_off, load_vaddr = code_off, base + code_off
        load_filesz = content_end - code_off
    else:
        load_off, load_vaddr = 0, base
        load_filesz = content_end
    if entry is None:
        entry = load_vaddr + (code_off - load_off)

    ident = bytearray(16)
    ident[:4] = b"\x7fELF"
    ident[4], ident[5], ident[6], ident[7], ident[8] = ei_class, ei_data, 1, osabi, abi
    shoff = content_end if with_null_section else 0
    ehdr = struct.pack(
        "<16sHHIQQQIHHHHHH", bytes(ident), e_type, machine, 1, entry, 64,
        shoff, 0, 64, 56, phnum, 64 if with_null_section else 0,
        1 if with_null_section else 0, 0)

    phdrs = b""
    for t in types:
        if t == PT_LOAD:
            phdrs += struct.pack("<IIQQQQQQ", t, load_flags, load_off,
                                 load_vaddr, load_vaddr, load_filesz,
                                 load_filesz, load_align)
        elif t == PT_GNU_STACK:
            phdrs += struct.pack("<IIQQQQQQ", t, PF_R | PF_W, 0, 0, 0, 0, 0, 16)
        else:  # segment over the trailer (interp / dynamic / note)
            toff = code_off + len(CODE)
            phdrs += struct.pack("<IIQQQQQQ", t, PF_R, toff, base + toff,
                                 base + toff, len(trailer), len(trailer),
                                 4 if t == PT_NOTE else 1)

    elf = ehdr + phdrs + bytes([pad_fill]) * header_gap + CODE + trailer
    if with_null_section:
        elf += b"\x00" * 64  # one null section header
    return elf + trailing


def mutate(data: bytes, offset: int, fmt: str, value) -> bytes:
    b = bytearray(data)
    struct.pack_into(fmt, b, offset, value)
    return bytes(b)


# field offsets in the generated layout
E_TYPE, E_MACHINE, E_ENTRY, E_FLAGS = 16, 18, 24, 48
PHDR0 = 64
P_TYPE, P_FLAGS, P_VADDR, P_PADDR, P_FILESZ, P_MEMSZ, P_ALIGN = (
    PHDR0 + 0, PHDR0 + 4, PHDR0 + 16, PHDR0 + 24, PHDR0 + 32, PHDR0 + 40,
    PHDR0 + 48)


def codes(data, strict=False):
    return elf_check.validate_bytes(data, strict=strict).codes()


class TestValidProfiles(unittest.TestCase):
    def test_tiny_generated_elf_passes_default_and_strict(self):
        data = build_elf()
        for strict in (False, True):
            r = elf_check.validate_bytes(data, strict=strict)
            self.assertTrue(r.ok, r.issues)
            self.assertEqual(r.entry, BASE + 64 + 56)
            self.assertEqual(len(r.loads), 1)
            self.assertEqual(r.sha256, hashlib.sha256(data).hexdigest())
            self.assertEqual(r.issues, [])

    def test_zero_header_gap_layout_passes(self):
        data = build_elf(header_gap=32, load_after_gap=True, load_align=1)
        r = elf_check.validate_bytes(data)
        self.assertTrue(r.ok, r.issues)

    def test_gnu_stack_tolerated(self):
        data = build_elf(trailer_type=PT_GNU_STACK)
        for strict in (False, True):
            r = elf_check.validate_bytes(data, strict=strict)
            self.assertTrue(r.ok, (strict, r.issues))

    def test_sections_warn_by_default_fail_strict(self):
        data = build_elf(with_null_section=True)
        r = elf_check.validate_bytes(data)
        self.assertTrue(r.ok, r.issues)
        self.assertIn("W021", r.codes())
        r = elf_check.validate_bytes(data, strict=True)
        self.assertFalse(r.ok)
        self.assertIn("E021", r.codes())

    def test_osabi_warns_by_default_fails_strict(self):
        data = build_elf(osabi=3)  # ELFOSABI_GNU
        self.assertTrue(elf_check.validate_bytes(data).ok)
        self.assertIn("W005", codes(data))
        self.assertFalse(elf_check.validate_bytes(data, strict=True).ok)
        self.assertIn("E005", codes(data, strict=True))


class TestHardViolations(unittest.TestCase):
    def assert_code(self, data, code, strict=False):
        r = elf_check.validate_bytes(data, strict=strict)
        self.assertFalse(r.ok, f"expected failure {code}: {r.issues}")
        self.assertIn(code, r.codes(), r.issues)

    def test_not_elf_and_truncated(self):
        self.assert_code(b"hello world, not an elf", "E002")
        self.assert_code(build_elf()[:40], "E001")
        self.assert_code(b"\x7fELF", "E001")

    def test_wrong_class_and_data(self):
        self.assert_code(build_elf(ei_class=1), "E003")   # ELF32
        self.assert_code(build_elf(ei_data=2), "E004")   # big-endian

    def test_et_dyn_and_wrong_machine(self):
        self.assert_code(build_elf(e_type=ET_DYN), "E006")
        self.assert_code(mutate(build_elf(), E_MACHINE, "<H", 0x28), "E007")

    def test_nonzero_ident_padding(self):
        self.assert_code(mutate(build_elf(), 9, "<B", 1), "E005")

    def test_wrong_base(self):
        data = build_elf(base=0x200000)
        self.assert_code(data, "E016")
        # a LOAD below 0x400000 is caught even if the rest is consistent
        self.assert_code(mutate(build_elf(), P_VADDR, "<Q", 0x10000), "E016")

    def test_interp_and_dynamic_segments(self):
        self.assert_code(build_elf(trailer=b"/lib64/ld-linux.so.2\x00",
                                   trailer_type=PT_INTERP), "E013")
        self.assert_code(build_elf(trailer=b"\x00" * 16,
                                   trailer_type=PT_DYNAMIC), "E014")

    def test_build_id_note(self):
        data = build_elf(trailer=_note(), trailer_type=PT_NOTE)
        self.assert_code(data, "E015")
        self.assert_code(data, "E015", strict=True)

    def test_entry_outside_exec_load(self):
        data = mutate(build_elf(), E_ENTRY, "<Q", BASE + 0x9000)
        self.assert_code(data, "E017")
        # load without PF_X: entry has nowhere executable to land
        self.assert_code(build_elf(load_flags=PF_R), "E017")

    def test_load_range_and_alignment(self):
        data = mutate(build_elf(), P_MEMSZ, "<Q", 4)  # filesz > memsz
        self.assert_code(data, "E018")
        data = mutate(build_elf(), P_FILESZ, "<Q", 0x99999)
        self.assert_code(data, "E018")  # past EOF
        data = mutate(build_elf(), P_ALIGN, "<Q", 3)  # not a power of two
        self.assert_code(data, "E018")

    def test_nonzero_deterministic_padding(self):
        dirty_gap = build_elf(header_gap=32, pad_fill=0xAB,
                              load_after_gap=True, load_align=1)
        self.assert_code(dirty_gap, "E020")
        dirty_tail = build_elf(trailing=b"\xde\xad")
        self.assert_code(dirty_tail, "E020")
        # ... while zero trailing padding is accepted
        self.assertTrue(elf_check.validate_bytes(
            build_elf(trailing=b"\x00" * 64)).ok)

    def test_strict_only_layout_rules(self):
        data = build_elf()
        bad_paddr = mutate(data, P_PADDR, "<Q", BASE + 0x1000)
        self.assertTrue(elf_check.validate_bytes(bad_paddr).ok)
        self.assert_code(bad_paddr, "E024", strict=True)
        bad_align = mutate(data, P_ALIGN, "<Q", 0x10000)
        self.assert_code(bad_align, "E023", strict=True)
        bad_flags = mutate(data, E_FLAGS, "<I", 1)
        self.assert_code(bad_flags, "E009", strict=True)


class TestRealWorldFixtures(unittest.TestCase):
    def test_system_binary_rejected(self):
        for cand in ("/bin/true", "/usr/bin/true"):
            if Path(cand).exists():
                r = elf_check.validate_path(cand)
                self.assertFalse(r.ok)
                for code in ("E006", "E013", "E014", "E015", "E016"):
                    self.assertIn(code, r.codes(), cand)
                return
        self.skipTest("no /bin/true on this host")

    @unittest.skipUnless(shutil.which("as") and shutil.which("ld"),
                         "as/ld not available")
    def test_ld_generated_tiny_elf(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d, "t.s")
            src.write_text(".globl _start\n_start:\n"
                           " mov $60, %rax\n mov $42, %edi\n syscall\n")
            obj, out = Path(d, "t.o"), Path(d, "t_ld")
            subprocess.run(["as", "-o", str(obj), str(src)], check=True)
            subprocess.run(["ld", "-o", str(out), str(obj)], check=True)
            r = elf_check.validate_path(out)
            self.assertTrue(r.ok, r.issues)  # warnings (sections/note) ok
            self.assertFalse(elf_check.validate_path(out, strict=True).ok)


class TestCli(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(TOOL), *args],
                              capture_output=True, text=True)

    def test_exit_codes_and_json(self):
        with tempfile.TemporaryDirectory() as d:
            good, bad = Path(d, "good"), Path(d, "bad")
            good.write_bytes(build_elf())
            bad.write_bytes(build_elf(e_type=ET_DYN))
            r = self.run_cli(str(good))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("OK", r.stdout)
            self.assertIn(hashlib.sha256(good.read_bytes()).hexdigest(),
                          r.stdout)

            r = self.run_cli(str(bad))
            self.assertEqual(r.returncode, 1)
            self.assertIn("FAIL", r.stdout)
            self.assertIn("E006", r.stdout)

            r = self.run_cli("--json", str(good), str(bad))
            self.assertEqual(r.returncode, 1)
            doc = json.loads(r.stdout)
            self.assertEqual([f["ok"] for f in doc["files"]], [True, False])
            self.assertEqual(doc["files"][0]["e_type"], ET_EXEC)
            self.assertEqual(doc["files"][0]["entry_hex"],
                             hex(BASE + 64 + 56))

            sect = Path(d, "sect")
            sect.write_bytes(build_elf(with_null_section=True))
            self.assertEqual(self.run_cli(str(sect)).returncode, 0)
            self.assertEqual(
                self.run_cli("--strict", str(sect)).returncode, 1)
            self.assertEqual(
                self.run_cli(str(Path(d, "missing"))).returncode, 2)

            r = self.run_cli("-q", str(good))
            self.assertEqual(r.returncode, 0)
            self.assertEqual(r.stdout, "")


if __name__ == "__main__":
    unittest.main()
