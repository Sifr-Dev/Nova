//! End-to-end tests: compile Nova source with the S0 seed, check
//! the strict ELF header invariants, run the binary (Linux x86-64),
//! and compare stdout/exit code with the O0 oracle
//! (`src/oracle/examples/hello.nova` -> "hello\n"/0,
//! `src/oracle/examples/fib.nova` -> "55\n"/0; verified against
//! `python3 -m oracle` before pinning these expectations here).
//!
//! Oracle coverage note for the widened features: the O0 oracle
//! covers `str` variables, `str + str`, `str == str` and `print`
//! Display (verified against `python3 -m oracle` before pinning),
//! so those expectations are oracle-pinned. Structs, arrays,
//! `len()`, slicing, `bump_alloc` and file intrinsics are NOT
//! executed by the O0 oracle; their expectations are pinned from
//! GRAMMAR SS5 / BOOTSTRAP SS3 semantics (byte-length `len`, trap
//! 101 on OOB / IO failure, left-to-right evaluation) and from
//! this seed's documented narrowed representation (README.md).
//!
//! Run tests that execute the ELF are `#[cfg(all(unix, target_arch =
//! "x86_64"))]`; header-only tests run anywhere.

use s0seed::compile_source;
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};

fn example(name: &str) -> String {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("examples")
        .join(name);
    std::fs::read_to_string(path).unwrap()
}

#[cfg(all(unix, target_arch = "x86_64"))]
fn run_source(src: &str) -> (Vec<u8>, i32) {
    use std::os::unix::fs::PermissionsExt;
    static N: AtomicUsize = AtomicUsize::new(0);
    let dir = std::env::temp_dir().join(format!(
        "s0seed-e2e-{}-{}",
        std::process::id(),
        N.fetch_add(1, Ordering::SeqCst)
    ));
    std::fs::create_dir_all(&dir).unwrap();
    let exe = dir.join("prog");
    std::fs::write(&exe, compile_source(src).unwrap()).unwrap();
    std::fs::set_permissions(&exe, std::fs::Permissions::from_mode(0o755)).unwrap();
    // Parallel test threads can transiently see ETXTBSY (26) when
    // racing the write-close on some filesystems; retry briefly.
    let mut last_err = None;
    let mut out_opt = None;
    for _ in 0..100 {
        match std::process::Command::new(&exe).output() {
            Ok(o) => {
                out_opt = Some(o);
                break;
            }
            Err(e) if e.raw_os_error() == Some(26) => {
                last_err = Some(e);
                std::thread::sleep(std::time::Duration::from_millis(10));
            }
            Err(e) => panic!("run compiled program: {e}"),
        }
    }
    let out = out_opt.unwrap_or_else(|| panic!("run compiled program: {last_err:?}"));
    let _ = std::fs::remove_dir_all(&dir);
    (out.stdout, out.status.code().unwrap_or(-1))
}

#[cfg(all(unix, target_arch = "x86_64"))]
fn assert_run(src: &str, stdout: &[u8], code: i32) {
    let (got_out, got_code) = run_source(src);
    assert_eq!(got_out, stdout, "stdout for {src:?}");
    assert_eq!(got_code, code, "exit code for {src:?}");
}

/// Compile `src` into a fresh temp dir, seed `seed_files` (relative
/// names) into it, run the program with the temp dir as cwd, and
/// return (stdout, exit code, dir). Caller reads files out of
/// `dir` and removes it. Used by the file-intrinsic tests, where
/// the source embeds an absolute path inside the temp dir.
#[cfg(all(unix, target_arch = "x86_64"))]
fn run_in_tempdir(src: &str, seed_files: &[(&str, &[u8])]) -> (Vec<u8>, i32, PathBuf) {
    use std::os::unix::fs::PermissionsExt;
    static N: AtomicUsize = AtomicUsize::new(1000);
    let dir = std::env::temp_dir().join(format!(
        "s0seed-e2e-file-{}-{}",
        std::process::id(),
        N.fetch_add(1, Ordering::SeqCst)
    ));
    std::fs::create_dir_all(&dir).unwrap();
    for (name, bytes) in seed_files {
        std::fs::write(dir.join(name), bytes).unwrap();
    }
    let exe = dir.join("prog");
    std::fs::write(&exe, compile_source(src).unwrap()).unwrap();
    std::fs::set_permissions(&exe, std::fs::Permissions::from_mode(0o755)).unwrap();
    let mut last_err = None;
    let mut out_opt = None;
    for _ in 0..100 {
        match std::process::Command::new(&exe)
            .current_dir(&dir)
            .output()
        {
            Ok(o) => {
                out_opt = Some(o);
                break;
            }
            Err(e) if e.raw_os_error() == Some(26) => {
                last_err = Some(e);
                std::thread::sleep(std::time::Duration::from_millis(10));
            }
            Err(e) => panic!("run compiled program: {e}"),
        }
    }
    let out = out_opt.unwrap_or_else(|| panic!("run compiled program: {last_err:?}"));
    (out.stdout, out.status.code().unwrap_or(-1), dir)
}

#[test]
fn elf_header_and_determinism() {
    let a = compile_source(&example("fib.nova")).unwrap();
    let b = compile_source(&example("fib.nova")).unwrap();
    assert_eq!(a, b, "compilation must be deterministic");
    assert_eq!(&a[0..4], b"\x7fELF");
    assert_eq!(a[4], 2, "ELFCLASS64");
    assert_eq!(a[5], 1, "ELFDATA2LSB");
    let u16_at = |off: usize| u16::from_le_bytes([a[off], a[off + 1]]);
    let u64_at = |off: usize| {
        let mut buf = [0u8; 8];
        buf.copy_from_slice(&a[off..off + 8]);
        u64::from_le_bytes(buf)
    };
    assert_eq!(u16_at(16), 2, "ET_EXEC");
    assert_eq!(u16_at(18), 62, "EM_X86_64");
    assert_eq!(u64_at(32), 64, "e_phoff immediately after ehdr");
    assert_eq!(u16_at(56), 2, "two phdrs: PT_LOAD + PT_GNU_STACK");
    assert_eq!(u64_at(40), 0, "no sections (e_shoff)");
    assert_eq!(u64_at(80), 0x400000, "PT_LOAD vaddr == base");
    assert_eq!(u64_at(112), 0x1000, "PT_LOAD p_align");
    let entry = u64_at(24);
    assert!(entry >= 0x400000 + 176 && entry < 0x400000 + a.len() as u64);
    s0seed::elf::validate_strict(&a).unwrap();
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn hello_matches_oracle() {
    assert_run(&example("hello.nova"), b"hello\n", 0);
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn fib_matches_oracle() {
    assert_run(&example("fib.nova"), b"55\n", 0);
    assert_run(
        &example("fib.nova").replace("fib(10)", "fib(15)"),
        b"610\n",
        0,
    );
    assert_run(&example("fib.nova").replace("fib(10)", "fib(0)"), b"0\n", 0);
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn while_bool_and_arithmetic() {
    assert_run(
        "fn main() { let mut s: i64 = 0; let mut i: i64 = 1; \
         while i <= 10 { s = s + i; i += 1; } print(s); }",
        b"55\n",
        0,
    );
    assert_run(
        "fn main() { print(3 - 10); print(6 * 7); print(17 % 5); print(17 / 5); }",
        b"-7\n42\n2\n3\n",
        0,
    );
    // Oracle Display for Bool: true/false, also for comparisons.
    assert_run(
        "fn main() { print(true); print(1 < 2); let b: Bool = false; print(b); print(!b); }",
        b"true\ntrue\nfalse\ntrue\n",
        0,
    );
    // Short-circuit: right side (div by zero) must not evaluate.
    assert_run(
        "fn main() { print(false && (1 / 0 == 0)); print(true || (1 / 0 == 0)); }",
        b"false\ntrue\n",
        0,
    );
    assert_run(
        "fn main() { print(0); print(0 - 5); print(-9223372036854775807 - 1); print(-9223372036854775808); }",
        b"0\n-5\n-9223372036854775808\n-9223372036854775808\n",
        0,
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn checked_arithmetic_traps_101() {
    assert_run(
        "fn main() { print(\"before\"); let x: i64 = 1 / 0; print(x); }",
        b"before\n",
        101,
    );
    assert_run(
        "fn main() { let x: i64 = 9223372036854775807; print(x + 1); }",
        b"",
        101,
    );
    assert_run(
        "fn main() { let x: i64 = -9223372036854775807 - 1; print(x / -1); }",
        b"",
        101,
    );
    assert_run(
        "fn main() { let x: i64 = -9223372036854775807 - 1; print(-x); }",
        b"",
        101,
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn return_code_and_if_expression() {
    assert_run(
        "fn main() -> i64 { print(\"bye\"); return 3; }",
        b"bye\n",
        3,
    );
    assert_run(
        "fn add(a: i64, b: i64) -> i64 { return a + b; } \
         fn main() { let x: i64 = if add(1, 2) == 3 { 10 } else { 20 }; \
         print(add(x, add(1, 2))); }",
        b"13\n",
        0,
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn structs_match_expected() {
    // Oracle does not execute structs; expectations pinned from
    // GRAMMAR SS3.4/SS5 field semantics + left-to-right literals.
    assert_run(&example("structs.nova"), b"3\n7\n8\n34\n", 0);
    // Return-by-value, shorthand field init, nested struct field.
    assert_run(
        "struct Inner { v: i64 } struct Outer { inner: Inner, w: i64 } \
         fn make(v: i64) -> Outer { return Outer { inner: Inner { v }, w: v + 1 }; } \
         fn main() { let o: Outer = make(10); print(o.inner.v); print(o.w); }",
        b"10\n11\n",
        0,
    );
    // Documented narrowed aliasing: assignment copies the record
    // pointer, so mutation through one binding is visible via the
    // other (NOT GRAMMAR value-copy semantics).
    assert_run(
        "struct P { x: i64 } fn main() { let mut a: P = P { x: 1 }; \
         let mut b: P = a; b.x = 9; print(a.x); }",
        b"9\n",
        0,
    );
    // Compound field assignment is checked (overflow traps 101).
    assert_run(
        "struct P { x: i64 } fn main() { let mut p: P = P { x: 9223372036854775807 }; \
         p.x += 1; print(p.x); }",
        b"",
        101,
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn arrays_match_expected() {
    // Oracle does not execute arrays; expectations pinned from
    // GRAMMAR SS5 list literals + checked-index trap discipline.
    assert_run(&example("arrays.nova"), b"3\n60\n139\n2\n99\n", 0);
    assert_run(
        "fn main() { let a: Array[i64] = []; print(len(a)); \
         let b: Array[Bool] = [true, false, true]; print(b[0]); print(b[2]); \
         let s: Array[str] = [\"x\", \"yy\"]; print(s[1]); }",
        b"0\ntrue\ntrue\nyy\n",
        0,
    );
    // Slices are fresh copies.
    assert_run(
        "fn main() { let mut a: Array[i64] = [5, 6, 7, 8]; let mut b: Array[i64] = a[1..3]; \
         b[0] = 60; print(a[1]); print(b[0]); }",
        b"6\n60\n",
        0,
    );
    // Checked indexing: == len, far OOB, and negative all trap 101.
    for idx in ["2", "100", "0 - 1"] {
        assert_run(
            &format!(
                "fn main() {{ let a: Array[i64, 2] = [1, 2]; print(a[{idx}]); }}"
            ),
            b"",
            101,
        );
    }
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn strings_match_oracle_and_expected() {
    // Oracle-pinned core (verified via `python3 -m oracle`):
    // str var print, str+str concat, str==str Display.
    assert_run(&example("strings.nova"), b"hi\nhiab\n2\ntrue\n105\nh\n", 0);
    assert_run(
        "fn main() { let s = \"hi\"; print(s); print(s + \"ab\"); print(s == \"hi\"); }",
        b"hi\nhiab\ntrue\n",
        0,
    );
    // Byte-length `len` (TX-LEN): 'é' is 2 UTF-8 bytes, so 6 total.
    // Byte-index slice [1..3] keeps both é bytes. (From spec, not
    // the oracle: the oracle has no `len()`/slicing surface.)
    assert_run(
        "fn main() { let s: str = \"héllo\"; print(len(s)); print(s[1..3]); print(s[..3]); }",
        "6\né\nhé\n".as_bytes(),
        0,
    );
    // Open slices, empty slice, index-by-variable, String alias.
    assert_run(
        "fn main() { let s: String = \"hello\"; let i: i64 = 1; \
         print(s[i..i + 2]); print(s[2..]); print(len(s[3..3])); }",
        b"el\nllo\n0\n",
        0,
    );
    // Slicing through a multi-byte scalar traps 101 (TX-SLICE).
    assert_run(
        "fn main() { let s: str = \"héllo\"; print(s[1..2]); }",
        b"",
        101,
    );
    // Slice OOB traps 101.
    assert_run(
        "fn main() { let s: str = \"hi\"; print(s[1..9]); }",
        b"",
        101,
    );
    // Byte-string literal lexes to a str value in this subset.
    assert_run(
        "fn main() { let s: str = b\"raw\"; print(s); print(len(s)); }",
        b"raw\n3\n",
        0,
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn bump_alloc_intrinsic() {
    // Narrowed runtime surface (no oracle coverage): bump_alloc
    // returns 8-aligned, strictly increasing, never-freed arena
    // pointers; exhaustion and negative sizes trap 101. Arena is
    // 256 KiB, so a single 1_000_000-byte request must trap.
    assert_run(
        "fn main() { let a: i64 = bump_alloc(24); let b: i64 = bump_alloc(16); \
         print(b - a); print(a % 8); print(b > a); }",
        b"24\n0\ntrue\n",
        0,
    );
    assert_run("fn main() { print(bump_alloc(1000000)); }", b"", 101);
    assert_run("fn main() { print(bump_alloc(0 - 1)); }", b"", 101);
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn file_write_and_read_intrinsics() {
    // No oracle coverage (oracle has no file surface); pinned from
    // this seed's documented intrinsic contract (README.md):
    // write_file truncates/creates 0644 and returns byte count,
    // read_file returns whole content capped at 65536 bytes, any
    // IO failure traps 101.
    // write_file: returns bytes written; file content is exact.
    {
        // Program runs with cwd = temp dir, so relative paths land
        // in the per-test temp dir.
        let src = "fn main() { print(write_file(\"out.txt\", \"hello file\")); }";
        let (out, code, dir) = run_in_tempdir(src, &[]);
        assert_eq!(out, b"10\n");
        assert_eq!(code, 0);
        assert_eq!(std::fs::read(dir.join("out.txt")).unwrap(), b"hello file");
        let _ = std::fs::remove_dir_all(&dir);
    }
    // read_file: seeded content prints verbatim (+ print newline).
    {
        let src = "fn main() { print(read_file(\"in.txt\")); print(len(read_file(\"in.txt\"))); }";
        let (out, code, dir) = run_in_tempdir(src, &[("in.txt", b"abc\n123")]);
        assert_eq!(out, b"abc\n123\n7\n");
        assert_eq!(code, 0);
        let _ = std::fs::remove_dir_all(&dir);
    }
    // Round-trip within one program; write truncates prior content.
    {
        let src = "fn main() { print(write_file(\"rt.txt\", \"xyz-123\")); \
                   print(read_file(\"rt.txt\")); }";
        let (out, code, dir) = run_in_tempdir(src, &[("rt.txt", b"much longer old content")]);
        assert_eq!(out, b"7\nxyz-123\n");
        assert_eq!(code, 0);
        assert_eq!(std::fs::read(dir.join("rt.txt")).unwrap(), b"xyz-123");
        let _ = std::fs::remove_dir_all(&dir);
    }
    // Cap boundary: exactly 65536 bytes reads fine; 65537 traps.
    {
        let exact = vec![b'a'; 65_536];
        let src = "fn main() { print(len(read_file(\"big.txt\"))); }";
        let (out, code, dir) = run_in_tempdir(src, &[("big.txt", exact.as_slice())]);
        assert_eq!(out, b"65536\n");
        assert_eq!(code, 0);
        let _ = std::fs::remove_dir_all(&dir);
        let over = vec![b'a'; 65_537];
        let (out, code, dir) = run_in_tempdir(src, &[("big.txt", over.as_slice())]);
        assert_eq!(out, b"");
        assert_eq!(code, 101);
        let _ = std::fs::remove_dir_all(&dir);
    }
    // Missing input traps 101 with no stdout.
    assert_run(
        "fn main() { print(read_file(\"s0seed-no-such-file.txt\")); }",
        b"",
        101,
    );
    // Unwritable path (parent dir does not exist) traps 101.
    assert_run(
        "fn main() { print(write_file(\"s0seed-no-such-dir/out.txt\", \"x\")); }",
        b"",
        101,
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn combined_struct_array_str() {
    assert_run(
        "struct Bag { items: Array[i64, 2], label: str } \
         fn main() { let bag: Bag = Bag { items: [7, 8], label: \"bag\" }; \
         print(bag.label); print(bag.items[1]); print(len(bag.items)); \
         print(bag.label + \"!\"); }",
        b"bag\n8\n2\nbag!\n",
        0,
    );
}

#[test]
fn rejects_outside_subset() {
    // Every rejection must be an error (fail-closed), never a
    // silently miscompiled program.
    let cases: &[&str] = &[
        "fn other() { }",                            // no main
        "fn main() { } fn main() { }",               // duplicate main
        "fn main(x: i64) -> i64 { return x; }",      // main params
        "fn main() { foo(); }",                      // undefined fn
        "fn main() { print(missing); }",             // undeclared var
        "fn main() { let x: i64 = 1; x = 2; }",      // immutable assign
        "fn main() { break; }",                      // break outside loop
        "fn main() { let x: i32 = 1; }",             // non-i64/Bool type
        "fn main() { let x: Bool = 1; }",            // annotation mismatch
        "struct P { x: i64 } fn main() { let p: P = P { y: 1 }; }", // unknown field
        "struct P { x: i64, y: i64 } fn main() { let p: P = P { x: 1 }; }", // missing field
        "struct P { x: i64 } fn main() { let p: P = P { x: 1, x: 2 }; }", // duplicate field
        "struct P { x: i64 } struct P { y: i64 } fn main() { }", // duplicate struct
        "fn main() { let a: Array[i64, 3] = [1, 2]; }", // Array length annotation mismatch
        "fn main() { let a: Array[i64] = [1, true]; }", // heterogeneous array literal
        "fn main() { let a: Array[i64] = [1, 2]; print(a); }", // print aggregate
        "fn main() { let x: i64 = 5; print(x.y); }", // field on i64
        "fn main() { let x: i64 = 5; print(x[0]); }", // index on i64
        "fn main() { let mut s: str = \"hi\"; s[0] = 65; }", // assign to string index
        "fn main() { print(len(3)); }",           // len of i64
        "fn len(a: i64) -> i64 { return a; } fn main() { }", // reserved builtin name
        "fn main() { let mut p: i64 = 1; p.x = 2; }", // field assign on i64
        "fn main() { let s: str = \"hi\"; print(s < \"x\"); }", // string ordering
        "fn main() { for i in 0..3 { } }",           // for / ranges: outside subset
        "fn main() { let x = match 1 { _ => 2 }; }", // match: outside subset
        "fn main() { print(1.5); }",                 // floats: outside subset
        "fn main() { let mut x: i64 = 1; while x < 2 { x += 1.5; } }",
        "fn f(a: i64) -> i64 { return a; } fn main() { print(f(1, 2)); }", // arity
        "fn main() -> i64 { return \"x\"; }",                              // string value
        "fn main() { let x: i64 = print(1); }",                            // print as value
        "fn main() !{Fly} { }",                                            // unknown effect atom
    ];
    for src in cases {
        assert!(compile_source(src).is_err(), "must reject: {src}");
    }
}
