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
    run_source_with_args(src, &[])
}

/// Compile `src`, run it with argv = [exe_path] + `args` (raw OS
/// strings, so invalid-UTF-8 arguments can be passed), return
/// (stdout, exit code). argv[0] is the temp exe path exactly as
/// the kernel reports it.
#[cfg(all(unix, target_arch = "x86_64"))]
fn run_source_with_args(src: &str, args: &[&std::ffi::OsStr]) -> (Vec<u8>, i32) {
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
        match std::process::Command::new(&exe).args(args).output() {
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
    // Byte-string literals are a distinct `Bytes` value (see
    // `bytes_match_expected`): `len` counts bytes, indexing
    // yields u8, and there is no Display (asserted there).
    assert_run(
        "fn main() { let s: Bytes = b\"raw\"; print(len(s)); print(s[0]); }",
        b"3\n114\n",
        0,
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn interpolation_matches_oracle() {
    // Oracle-pinned (first10/05-string-interpolation -> "hello Nova!\n",
    // verified against `python3 -m oracle`): the exact fixture uses
    // `text.push_str("!")`, a method call outside this seed, so the
    // mirror here concatenates the same suffix with `+` instead.
    assert_run(
        "fn main() -> Result<Unit, str> !{alloc, IoWrite} { \
         let name = \"Nova\"; let text: String = \"hello {name}\"; \
         print(text + \"!\"); Ok(()) }",
        b"hello Nova!\n",
        0,
    );
    // Display holes: i64 exprs, Bool, str, char, unsigned widths.
    assert_run(
        "fn main() { let n: i64 = 3; let b: Bool = true; let s = \"hi\"; \
         let c: char = 'z'; let u: u8 = 200; \
         print(\"{n + 4}|{b}|{s}|{c}|{u}|{0 - 5}|{-7}\"); }",
        b"7|true|hi|z|200|-5|-7\n",
        0,
    );
    // Holes evaluate strictly left-to-right (oracle TX-INTERP):
    // trace(1) prints before trace(2), both before the result.
    assert_run(
        "fn trace(x: i64) -> i64 { print(x); return x; } \
         fn main() { print(\"{trace(1)}-{trace(2)}\"); }",
        b"1\n2\n1-2\n",
        0,
    );
    // `{{`/`}}` are literal braces; a hole-free string stays plain.
    assert_run(
        "fn main() { print(\"{{}}\"); print(\"{{x}}\"); let x: i64 = 9; print(\"{{{x}}}\"); }",
        b"{}\n{x}\n{9}\n",
        0,
    );
    // Nested interpolation (a string with its own hole inside a
    // hole) and char literals inside holes.
    assert_run(
        "fn main() { let x = \"a\"; print(\"outer {\"inner {x}\"} {'!'} {'}'}\"); }",
        b"outer inner a ! }\n",
        0,
    );
    // Extreme values format through the same unsigned-division
    // path as `print` (oracle-pinned): `i64::MIN` and `u64::MAX`.
    assert_run(
        "fn main() { print(\"{-9223372036854775808}\"); \
         print(\"{u64(18446744073709551615)}\"); }",
        b"-9223372036854775808\n18446744073709551615\n",
        0,
    );
    // Holes over field access, calls, and block-less expressions
    // with braces in nested string literals only.
    assert_run(
        "struct P { x: i64 } fn dbl(n: i64) -> i64 { return n * 2; } \
         fn main() { let p: P = P { x: 21 }; print(\"x={p.x} d={dbl(p.x)}\"); }",
        b"x=21 d=42\n",
        0,
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn chars_match_oracle_and_expected() {
    // Oracle-pinned core (verified via `python3 -m oracle`): char
    // literals print unquoted, char comparisons by scalar, and
    // chars interpolate with Display. (The oracle represents char
    // as a 1-codepoint str, so `char == str` holds there; this
    // seed's TX-CHAR distinct type rejects that mix — see the
    // rejection test — a documented divergence.)
    assert_run("fn main() { print('x'); }", b"x\n", 0);
    assert_run(
        "fn main() { let c: char = 'a'; print(c); print(c == 'a'); \
         print(c != 'b'); print(c < 'b'); print(c <= 'a'); print(c > 'A'); print(c >= 'b'); }",
        b"a\ntrue\ntrue\ntrue\ntrue\ntrue\nfalse\n",
        0,
    );
    // Multi-byte scalars print their UTF-8 bytes; escapes decode.
    assert_run(
        "fn main() { print('é'); print('😀'); print('\\u{41}'); print('\\x42'); }",
        "é\n😀\nA\nB\n".as_bytes(),
        0,
    );
    // `'\n'` prints a newline (then print's own newline): oracle-pinned.
    assert_run(
        "fn main() { print('\\n'); print(\"end\"); }",
        b"\n\nend\n",
        0,
    );
    // char in interpolation, params/returns, arrays, struct fields,
    // and match patterns.
    assert_run(
        "struct S { c: char } fn shout(c: char) -> char { return c; } \
         fn main() { let s: S = S { c: 'q' }; let a: Array[char] = ['a', 'b']; \
         print(shout(s.c)); print(a[1]); print(\"c={a[0]}\"); \
         match s.c { 'q' => print(1), _ => print(0) } \
         match a[0] { 'a' | 'b' => print(2), _ => print(3) } }",
        b"q\nb\nc=a\n1\n2\n",
        0,
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn bytes_match_expected() {
    // No oracle coverage (the O0 oracle has no `b"..."` spelling);
    // pinned from GRAMMAR SS2.3 + text.md TX-OWN/TX-SLICE/TX-DISP:
    // `b"..."` is a distinct Bytes, `len` counts bytes, indexing
    // yields u8, slicing yields Bytes, equality is by contents,
    // and Bytes has no Display (print/holes rejected below).
    assert_run(
        "fn main() { let b: Bytes = b\"hi\"; print(len(b)); print(b[0]); \
         print(b[1]); print(b[0] == u8(104)); print(b == b\"hi\"); print(b != b\"ho\"); }",
        b"2\n104\n105\ntrue\ntrue\ntrue\n",
        0,
    );
    // `\xNN` escapes are raw bytes; raw multi-byte chars contribute
    // their UTF-8 bytes (documented lenient extension).
    assert_run(
        "fn main() { let b: Bytes = b\"\\x41\\xff\"; print(len(b)); print(b[0]); print(b[1]); \
         let u: Bytes = b\"é\"; print(len(u)); }",
        b"2\n65\n255\n2\n",
        0,
    );
    // Bytes slicing copies bytes (no scalar-boundary check).
    assert_run(
        "fn main() { let b: Bytes = b\"hello\"; let s: Bytes = b[1..3]; \
         print(len(s)); print(s[0]); print(s[1]); print(b[..2][1]); }",
        b"2\n101\n108\n101\n",
        0,
    );
    // A u8 index result does width-checked u8 arithmetic.
    assert_run(
        "fn main() { let b: Bytes = b\"A\"; print(b[0] + 1); print(i64(b[0])); }",
        b"66\n65\n",
        0,
    );
    assert_run("fn main() { let b: Bytes = b\"\\xff\"; print(b[0] + 1); }", b"", 101);
    // Checked indexing: OOB traps 101.
    assert_run("fn main() { let b: Bytes = b\"hi\"; print(b[2]); }", b"", 101);
    assert_run("fn main() { let b: Bytes = b\"hi\"; print(b[0 - 1]); }", b"", 101);
}

#[test]
fn interpolation_char_bytes_reject_outside_subset() {
    let cases: &[&str] = &[
        // Interpolation holes need Display (TX-DISP/TX-INTERP).
        "fn main() { let a: Array[i64] = [1]; print(\"{a}\"); }", // Array hole
        "fn main() { print(\"{()}\"); }", // Unit hole
        "fn main() { let b: Bytes = b\"x\"; print(\"{b}\"); }", // Bytes hole
        "struct P { x: i64 } fn main() { let p: P = P { x: 1 }; print(\"{p}\"); }", // struct hole
        "fn main() { print(\"{}\"); }", // empty hole
        "fn main() { print(\"a}b\"); }", // lone `}`
        "fn main() { print(\"{1\"); }", // unterminated hole
        "fn main() { let n: i64 = 1; print(\"{n:05}\"); }", // format specifier
        "fn main() { let n: i64 = 1; print(\"{n + }\"); }", // bad hole expr
        // char is distinct from str/i64 (no oracle conflation here).
        "fn main() { print('a' == \"a\"); }", // char vs str
        "fn main() { print('a' == 97); }", // char vs i64
        "fn main() { print('a' + 1); }", // char arithmetic
        "fn main() { let c: char = 97; print(c); }", // int assigned to char
        "fn main() { let s: str = 'a'; print(s); }", // char assigned to str
        "fn main() { print(len('a')); }", // len(char) (TX-CHAR)
        "fn main() { let mut c: char = 'a'; c += 'b'; }", // compound char assign
        "fn main() { print(!'a'); }", // `!` on char
        "fn main() { print(''); }", // empty char literal
        "fn main() { print('ab'); }", // multi-scalar char literal
        "fn main() { let c: char = 'a'; match c { 'a' => print(1) } }", // non-exhaustive char match
        "fn main() { match 'a' { \"a\" => print(1), _ => print(0) } }", // str pattern on char
        // Bytes is distinct from str and has no Display (TX-DISP).
        "fn main() { print(b\"hi\"); }", // print Bytes
        "fn main() { let s: str = b\"hi\"; print(s); }", // Bytes assigned to str
        "fn main() { let b: Bytes = \"hi\"; print(len(b)); }", // str assigned to Bytes
        "fn main() { print(b\"a\" == \"a\"); }", // Bytes vs str compare
        "fn main() { print(b\"a\" < b\"b\"); }", // Bytes ordering
        "fn main() { let mut b: Bytes = b\"hi\"; b[0] = 65; }", // Bytes index assign
        "fn main() { let b: Bytes[2] = b\"hi\"; print(len(b)); }", // sized Bytes[N]
        "fn main() { let x = match b\"a\" { \"a\" => 1, _ => 0 }; print(x); }", // str pattern on Bytes
    ];
    for src in cases {
        assert!(compile_source(src).is_err(), "must reject: {src}");
    }
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn bump_alloc_intrinsic() {
    // Narrowed runtime surface (no oracle coverage): bump_alloc
    // returns 8-aligned, strictly increasing, never-freed arena
    // pointers; exhaustion and negative sizes trap 101. Arena is
    // a 16 MiB reservation (minus the 16 bytes parked at its base
    // for argc/argv): a 1_000_000-byte request now succeeds where
    // the old 256 KiB arena trapped, and a single request larger
    // than the whole arena must still trap.
    assert_run(
        "fn main() { let a: i64 = bump_alloc(24); let b: i64 = bump_alloc(16); \
         print(b - a); print(a % 8); print(b > a); }",
        b"24\n0\ntrue\n",
        0,
    );
    assert_run(
        "fn main() { let p: i64 = bump_alloc(1000000); \
         print(p > 0); print(p % 8); }",
        b"true\n0\n",
        0,
    );
    assert_run("fn main() { print(bump_alloc(20000000)); }", b"", 101);
    assert_run("fn main() { print(bump_alloc(0 - 1)); }", b"", 101);
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn file_write_and_read_intrinsics() {
    // No oracle coverage (oracle has no file surface); pinned from
    // this seed's documented intrinsic contract (README.md):
    // write_file truncates/creates 0644 and returns byte count,
    // read_file returns whole content capped at 4194304 bytes
    // (4 MiB), any IO failure traps 101.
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
    // Cap boundary: exactly 4194304 bytes reads fine; 4194305 traps.
    // (Parity: the same boundary through an S1-emitted program is
    // pinned in tests/test_s1_readfile_parity.py.)
    {
        let exact = vec![b'a'; 4_194_304];
        let src = "fn main() { print(len(read_file(\"big.txt\"))); }";
        let (out, code, dir) = run_in_tempdir(src, &[("big.txt", exact.as_slice())]);
        assert_eq!(out, b"4194304\n");
        assert_eq!(code, 0);
        let _ = std::fs::remove_dir_all(&dir);
        let over = vec![b'a'; 4_194_305];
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
fn read_file_exact_charge_and_large_arena_totals() {
    // read_file charges its exact rounded size (len + 16 aligned)
    // and the entry arena is 16 MiB. Regression coverage for the
    // old regime (256 KiB arena + fixed 65545-byte charge per
    // read), under which every case below except the empty file
    // trapped 101 on arena exhaustion.
    //
    // Several files in one process totalling > 256 KiB of content
    // (5 x 60000 = 300000 bytes; each under the 4194304 read cap).
    {
        let chunk = vec![b'a'; 60_000];
        let src = "fn main() { let a = read_file(\"f1.txt\"); let b = read_file(\"f2.txt\"); let c = read_file(\"f3.txt\"); let d = read_file(\"f4.txt\"); let e = read_file(\"f5.txt\"); print(len(a) + len(b) + len(c) + len(d) + len(e)); print(len(a)); }";
        let (out, code, dir) = run_in_tempdir(
            src,
            &[
                ("f1.txt", chunk.as_slice()),
                ("f2.txt", chunk.as_slice()),
                ("f3.txt", chunk.as_slice()),
                ("f4.txt", chunk.as_slice()),
                ("f5.txt", chunk.as_slice()),
            ],
        );
        assert_eq!(out, b"300000\n60000\n");
        assert_eq!(code, 0);
        let _ = std::fs::remove_dir_all(&dir);
    }
    // Repeated small reads: 1000 x 200 bytes at the exact charge
    // (216 bytes/read) is ~216 KiB total, but at the old fixed
    // 65545-byte charge it would be ~65 MB and exhaust even the
    // 16 MiB arena.
    {
        let small = vec![b'x'; 200];
        let src = "fn main() { let mut total: i64 = 0; let mut i: i64 = 0; while i < 1000 { let s: str = read_file(\"small.txt\"); total = total + len(s); i += 1; } print(total); }";
        let (out, code, dir) = run_in_tempdir(src, &[("small.txt", small.as_slice())]);
        assert_eq!(out, b"200000\n");
        assert_eq!(code, 0);
        let _ = std::fs::remove_dir_all(&dir);
    }
    // Exact allocation up front, not just net of a max buffer:
    // leave only 4096 arena bytes spare (16 MiB - 16 parked argv
    // bytes - this bump_alloc), then a 200-byte read_file whose
    // exact charge is 216 bytes must still succeed (a fixed
    // 65545-byte charge would trap).
    {
        let small = vec![b'x'; 200];
        let src = "fn main() { let p: i64 = bump_alloc(16773104); print(p > 0); print(len(read_file(\"small.txt\"))); }";
        let (out, code, dir) = run_in_tempdir(src, &[("small.txt", small.as_slice())]);
        assert_eq!(out, b"true\n200\n");
        assert_eq!(code, 0);
        let _ = std::fs::remove_dir_all(&dir);
    }
    // Empty file: zero-size reports take the fallback path and
    // still produce an empty str.
    {
        let src = "fn main() { print(len(read_file(\"empty.txt\"))); print(read_file(\"empty.txt\") == \"\"); }";
        let (out, code, dir) = run_in_tempdir(src, &[("empty.txt", b"")]);
        assert_eq!(out, b"0\ntrue\n");
        assert_eq!(code, 0);
        let _ = std::fs::remove_dir_all(&dir);
    }
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn argv_intrinsics() {
    use std::ffi::OsStr;
    use std::os::unix::ffi::OsStrExt;

    // BUILTIN-IO SS3.0 (BIO-ARGV*): argv_len() is the OS argument
    // count (argv[0] = program path included); argv_get(i) is a
    // checked accessor returning Result<Str, ArgvError> where
    // out-of-range and invalid-UTF-8 are Err values, never traps.
    let src = "fn main() { \
        print(argv_len()); \
        match argv_get(1) { .Ok(s) => print(s), .Err(_) => print(\"e1\") } \
        match argv_get(2) { .Ok(s) => print(s), .Err(_) => print(\"e2\") } \
        match argv_get(0) { .Ok(s) => print(len(s) > 0), .Err(_) => print(false) } \
        }";
    assert_eq!(
        run_source_with_args(src, &[OsStr::new("hello-arg"), OsStr::new("second")]),
        (b"3\nhello-arg\nsecond\ntrue\n".to_vec(), 0)
    );
    // No arguments: argc is 1 (argv[0] only), argv_get(1) is OOB.
    assert_eq!(
        run_source_with_args(src, &[]),
        (b"1\ne1\ne2\ntrue\n".to_vec(), 0)
    );

    // OOB payloads carry (index attempted, argv_len), for both a
    // too-large and a negative index; neither traps (exit 0).
    let oob_src = "fn main() { \
        match argv_get(99) { .Ok(_) => print(0), .Err(.OutOfBounds(i, n)) => print(i), .Err(.InvalidUtf8(_)) => print(0 - 1) } \
        match argv_get(99) { .Ok(_) => print(0), .Err(.OutOfBounds(i, n)) => print(n), .Err(.InvalidUtf8(_)) => print(0 - 1) } \
        match argv_get(0 - 7) { .Ok(_) => print(0), .Err(.OutOfBounds(i, n)) => print(i), .Err(.InvalidUtf8(_)) => print(0 - 1) } \
        }";
    assert_eq!(
        run_source_with_args(oob_src, &[OsStr::new("x"), OsStr::new("y")]),
        (b"99\n3\n-7\n".to_vec(), 0)
    );

    // Invalid UTF-8 in an accessed argument is Err(.InvalidUtf8(i)),
    // exit 0; valid multi-byte UTF-8 passes through byte-exact.
    let utf8_src = "fn main() { \
        match argv_get(1) { .Ok(s) => print(s), .Err(.OutOfBounds(i, n)) => print(0 - n), .Err(.InvalidUtf8(i)) => print(i) } \
        match argv_get(2) { .Ok(s) => print(s), .Err(.OutOfBounds(i, n)) => print(0 - n), .Err(.InvalidUtf8(i)) => print(0 - i) } \
        }";
    assert_eq!(
        run_source_with_args(
            utf8_src,
            &[OsStr::from_bytes(b"caf\xc3\xa9"), OsStr::from_bytes(b"\xff\xfe")],
        ),
        (b"caf\xc3\xa9\n-2\n".to_vec(), 0)
    );
    // Truncated 3-byte sequence and a UTF-16 surrogate encoding
    // are both invalid UTF-8.
    assert_eq!(
        run_source_with_args(
            utf8_src,
            &[OsStr::from_bytes(b"\xe2\x82"), OsStr::from_bytes(b"\xed\xa0\x80")],
        ),
        (b"1\n-2\n".to_vec(), 0)
    );
    // Laziness: an invalid argument that is never accessed does
    // not error (BIO-ARGV2 first-accessed index only).
    assert_eq!(
        run_source_with_args(
            "fn main() { print(argv_len()); \
             match argv_get(0) { .Ok(_) => print(1), .Err(_) => print(0) } }",
            &[OsStr::from_bytes(b"\xff")],
        ),
        (b"2\n1\n".to_vec(), 0)
    );

    // Annotation + `?` propagation with the spec's exact
    // signatures (`Result<Str, ArgvError>`, pure `!{}`), builtin
    // ArgvError constructors, and a user-declared
    // `enum ArgvError` at the exact BUILTIN-IO SS1 shape.
    let prop_src = "fn first() -> Result<Str, ArgvError> !{} { \
        let s = argv_get(1)?; Ok(s) } \
        fn main() { \
        match first() { .Ok(s) => print(s), .Err(.OutOfBounds(i, n)) => print(i), .Err(.InvalidUtf8(i)) => print(0 - i) } \
        let e: ArgvError = .OutOfBounds(5, 2); \
        match e { .OutOfBounds(i, n) => print(i + n), .InvalidUtf8(i) => print(0 - i) } \
        }";
    assert_eq!(
        run_source_with_args(prop_src, &[OsStr::new("yo")]),
        (b"yo\n7\n".to_vec(), 0)
    );
    assert_eq!(
        run_source_with_args(prop_src, &[]),
        (b"1\n7\n".to_vec(), 0)
    );
    let declared_src = "pub enum ArgvError { .OutOfBounds(i64, i64), .InvalidUtf8(i64) } \
        fn main() { \
        match argv_get(3) { .Ok(_) => print(0), .Err(.OutOfBounds(i, n)) => print(i + n), .Err(.InvalidUtf8(i)) => print(0 - i) } \
        let e: ArgvError = .InvalidUtf8(4); \
        match e { .OutOfBounds(i, n) => print(0), .InvalidUtf8(i) => print(i) } \
        }";
    assert_eq!(
        run_source_with_args(declared_src, &[OsStr::new("a")]),
        (b"5\n4\n".to_vec(), 0)
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn argv_intrinsics_rejected() {
    // Reserved names, arity, and index type are compile errors.
    for src in [
        "fn argv_len() -> i64 { 1 } fn main() { }",
        "fn argv_get(i: i64) -> i64 { i } fn main() { }",
        "fn main() { print(argv_len(1)); }",
        "fn main() { print(argv_get()); }",
        "fn main() { print(argv_get(\"x\")); }",
        // A user `enum ArgvError` at any other shape would
        // miscompile the runtime tags: rejected fail-closed.
        "enum ArgvError { .InvalidUtf8(i64), .OutOfBounds(i64, i64) } fn main() { }",
        "enum ArgvError { .OutOfBounds(i64) } fn main() { }",
        "fn main() { let e: ArgvError = .OutOfBounds(\"s\", 2); }",
    ] {
        assert!(compile_source(src).is_err(), "must reject: {src}");
    }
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

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn first10_enum_option_result_match_oracle() {
    // Oracle-pinned: examples/first10 02-enum-match -> "12\n75\n",
    // 09-option-match -> "42\n-1\n", 01-result-propagation -> "42\n"
    // (verified against `python3 -m oracle` and the `.out` files).
    // Local copies live in examples/; when the repo's first10 files
    // are present we also compile those exact sources and compare
    // stdout byte-for-byte with the pinned `.out` files.
    for (local, first10, expected) in [
        ("enum_match.nova", "02-enum-match", b"12\n75\n".as_slice()),
        (
            "option_match.nova",
            "09-option-match",
            b"42\n-1\n".as_slice(),
        ),
        ("result.nova", "01-result-propagation", b"42\n".as_slice()),
    ] {
        assert_run(&example(local), expected, 0);
        let f10 = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../../examples/first10")
            .join(format!("{first10}.nova"));
        if f10.exists() {
            assert_eq!(
                std::fs::read_to_string(&f10).unwrap(),
                example(local),
                "local example {local} must mirror first10 {first10}"
            );
            let out = std::fs::read(
                f10.with_extension("out"),
            )
            .unwrap();
            assert_run(&example(local), &out, 0);
        }
    }
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn enums_and_match_expected() {
    // Unit + payload variants, struct variant, nested ctor pattern.
    assert_run(
        "enum Cmd { .Inc(i64), .Get } \
         fn apply(c: Cmd) -> i64 { match c { .Inc(n) => n, .Get => 0 } } \
         enum E { .Move { dx: i64, dy: i64 }, .Stay } \
         fn go(e: E) -> i64 { match e { .Move { dx, dy } => dx + dy, .Stay => 0 } } \
         enum W { .Wrap(Cmd), .Empty } \
         fn wval(w: W) -> i64 { match w { .Wrap(.Inc(n)) => n, .Wrap(.Get) => -1, .Empty => -2 } } \
         fn main() { print(apply(.Get)); print(go(.Move { dx: 1, dy: 2 })); \
         print(apply(.Inc(6))); print(wval(.Wrap(.Inc(9)))); print(wval(.Empty)); }",
        b"0\n3\n6\n9\n-2\n",
        0,
    );
    // `when` guards fall through to later arms; literal/Bool/str
    // patterns; arm alternatives; `@` binds the whole scrutinee.
    assert_run(
        "enum S { .A(i64), .B(i64), .C } \
         fn f(s: S) -> i64 { match s { \
             x @ .A(n) when n > 10 => match x { .A(m) => m, .B(_) => 0, .C => 0 }, \
             .A(n) | .B(n) => n * 10, \
             .C => -1 } } \
         fn g(x: i64) -> i64 { match x { -1 => 100, 0 => 200, n when n > 5 => n, _ => 0 } } \
         fn main() { print(f(.A(20))); print(f(.A(2))); print(f(.B(3))); print(f(.C)); \
         print(g(0 - 1)); print(g(9)); print(g(3)); }",
        b"20\n20\n30\n-1\n100\n9\n0\n",
        0,
    );
    // Scrutinee is evaluated exactly once.
    assert_run(
        "fn trace(x: i64) -> i64 { print(x); return x; } \
         fn main() { match trace(3) { 1 => print(10), n when n > 0 => print(n), _ => print(30) } }",
        b"3\n3\n",
        0,
    );
    // Recursive enum (Cons/Nil), payloads of str/Array types.
    assert_run(
        "enum L { .Cons(i64, L), .Nil } \
         fn sum(l: L) -> i64 { match l { .Cons(v, rest) => v + sum(rest), .Nil => 0 } } \
         enum M { .Text(str), .Nums(Array[i64]), .Empty } \
         fn mlen(m: M) -> i64 { match m { .Text(s) => len(s), .Nums(a) => len(a), .Empty => 0 - 1 } } \
         fn main() { print(sum(.Cons(1, .Cons(2, .Cons(3, .Nil))))); \
         print(mlen(.Text(\"abcd\"))); print(mlen(.Nums([7, 8]))); print(mlen(.Empty)); }",
        b"6\n4\n2\n-1\n",
        0,
    );
    // Match as a `let` value and as a block tail; Bool exhaustiveness.
    assert_run(
        "fn main() { let x: i64 = match true { true => 1, false => 2 }; \
         let y = match x { 1 => \"one\", _ => \"other\" }; print(y); }",
        b"one\n",
        0,
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn result_fail_and_try_expected() {
    // `fail` in a helper becomes Err(..) at the fn boundary; the
    // caller matches it (oracle-pinned shapes from first10/01).
    assert_run(
        "fn classify(x: i64) -> Result<i64, str> { match x { 0 => fail \"zero\", n => Ok(n) } } \
         fn checked(x: i64) -> Result<i64, str> { if x < 0 { fail \"negative\"; } Ok(x + 1) } \
         fn main() { match classify(0) { .Ok(_) => print(1), .Err(e) => print(e) } \
         match classify(7) { .Ok(v) => print(v), .Err(_) => print(-2) } \
         match checked(41) { .Ok(v) => print(v), .Err(_) => print(-3) } }",
        b"zero\n7\n42\n",
        0,
    );
    // `?` on Err unwinds to the enclosing Result fn as Err(e)
    // (identity From); the caller observes it via match.
    assert_run(
        "fn inner(x: i64) -> Result<i64, str> { let y = Err(\"neg\")?; Ok(y + x) } \
         fn outer(x: i64) -> Result<i64, str> { let y = inner(x)?; Ok(y * 2) } \
         fn main() { match outer(3) { .Ok(v) => print(v), .Err(e) => print(e) } }",
        b"neg\n",
        0,
    );
    // `?` success path, dotted builtin ctors, nested Result in Option.
    assert_run(
        "fn ok(v: i64) -> Result<i64, str> { return .Ok(v); } \
         fn get() -> Result<i64, str> { let y = ok(20)?; Ok(y + 1) } \
         fn main() { match get() { .Ok(v) => print(v), .Err(e) => print(e) } \
         match .Some(.Ok(5)) { .Some(.Ok(v)) => print(v), .Some(.Err(_)) => print(-1), .None => print(-2) } }",
        b"21\n5\n",
        0,
    );
    // main -> Result<T, E>: Ok(v) exits with v; Err(..) exits 1
    // (Python `src/codegen/compiler.py` parity: tag 0 -> payload,
    // nonzero tag -> exit 1; distinct from the 101 trap stub).
    assert_run(
        "fn main() -> Result<i64, str> { return Err(\"boom\"); }",
        b"",
        1,
    );
    assert_run(
        "fn main() -> Result<i64, str> { fail \"boom\"; }",
        b"",
        1,
    );
    assert_run(
        "fn main() -> Result<i64, str> { let y = Err(\"boom\")?; Ok(y) }",
        b"",
        1,
    );
    assert_run(
        "fn main() -> Result<i64, str> { Ok(7) }",
        b"",
        7,
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn integer_widths_match_expected() {
    // Boundary values of every width print their mathematical
    // value; canonical 8-byte slots (sign/zero-extended) mean
    // `i64`'s printer serves signed widths and an unsigned path
    // serves `u64` (bit 63 set). Decimal and hex `u64::MAX`.
    assert_run(
        "fn main() { \
         let a: i8 = -128; print(a); let b: i8 = 127; print(b); \
         let c: u8 = 255; print(c); \
         let d: i16 = -32768; print(d); let e: u16 = 65535; print(e); \
         let f: i32 = -2147483648; print(f); let g: u32 = 4294967295; print(g); \
         let h: u64 = 18446744073709551615; print(h); \
         let h2: u64 = 0xffffffffffffffff; print(h2); \
         let h3: u64 = 9223372036854775808; print(h3); }",
        b"-128\n127\n255\n-32768\n65535\n-2147483648\n4294967295\n\
          18446744073709551615\n18446744073709551615\n9223372036854775808\n",
        0,
    );
    // Truncating division/remainder signs per signedness;
    // literal operands adapt to the typed operand's width.
    assert_run(
        "fn main() { let e: i16 = -7; print(e / 2); print(e % 2); \
         let u: u8 = 7; print(u / 2); print(u % 2); \
         let v: i8 = 0 - 1; print(v); print(v < 1); \
         let w: u8 = 255; let z: u8 = 0; print(w > z); }",
        b"-3\n-1\n3\n1\n-1\ntrue\ntrue\n",
        0,
    );
    // Checked conversions succeed in range; `u64` arithmetic
    // crosses `i64::MAX` without trapping.
    assert_run(
        "fn main() { print(u64(9223372036854775807) + 1); \
         print(u8(200) + 55); print(i64(u8(3))); print(i32(u16(70000 - 65535))); \
         let big: u64 = 18446744073709551615; print(big > u64(0)); \
         print(u64(5) / u64(2)); print(u64(5) % u64(2)); }",
        b"9223372036854775808\n255\n3\n4465\ntrue\n2\n1\n",
        0,
    );
    // Widths in struct fields, array elements, enum payloads,
    // parameters/returns (canonicalised at every producer).
    assert_run(
        "struct S { f: u8, g: i8 } \
         fn inc(x: u8) -> u8 { return x + 1; } \
         enum E { .V(u8), .N } \
         fn main() { let mut s: S = S { f: 254, g: 0 - 1 }; s.f += 1; \
         print(s.f); print(s.g); print(inc(u8(41))); \
         let a: Array[u8] = [200, 55]; print(i64(a[0]) + i64(a[1])); \
         match .V(255) { .V(v) => print(v), .N => print(0) } }",
        b"255\n-1\n42\n255\n255\n",
        0,
    );
    // Default typing is unchanged: unannotated literals are `i64`.
    assert_run(
        "fn main() { let x = 9223372036854775807; print(x); print(0 - 5); }",
        b"9223372036854775807\n-5\n",
        0,
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn integer_widths_trap_101() {
    // Overflow/div0/MIN/-1 per width: trap 101, never wrap.
    for src in [
        "fn main() { let x: i8 = 127; print(x + 1); }",
        "fn main() { let x: u8 = 255; print(x + 1); }",
        "fn main() { let x: u8 = 0; print(x - 1); }",
        "fn main() { let x: i16 = -32768; print(x / -1); }",
        "fn main() { let x: i8 = -128; print(-x); }",
        "fn main() { let x: u8 = 5; print(-x); }",
        "fn main() { let x: u32 = 4294967295; print(x * 2); }",
        "fn main() { let x: u64 = 18446744073709551615; print(x + 1); }",
        "fn main() { let x: u64 = 18446744073709551615; print(x * 2); }",
        "fn main() { let x: u64 = 0; print(x - 1); }",
        "fn main() { let a: u8 = 5; let b: u8 = 0; print(a / b); }",
        "fn main() { let a: i32 = 5; let b: i32 = 0; print(a % b); }",
        "struct S { f: u8 } fn main() { let mut s: S = S { f: 255 }; s.f += 1; print(s.f); }",
        "fn inc(x: u8) -> u8 { return x + 1; } fn main() { print(inc(u8(255))); }",
    ] {
        assert_run(src, b"", 101);
    }
    // Conversion calls are runtime checks (NOT compile errors):
    // a compiled program traps 101 when the value is out of range.
    for src in [
        "fn main() { print(u8(256)); }",
        "fn main() { print(u8(0 - 1)); }",
        "fn main() { print(i8(128)); }",
        "fn main() { print(u64(0 - 1)); }",
        "fn main() { let x: u64 = 18446744073709551615; print(i32(x)); }",
        "fn main() { print(u8(200 + 56)); }",
    ] {
        assert_run(src, b"", 101);
    }
}

#[test]
fn integer_widths_reject_mismatches() {
    // Literal range failures and mixed widths are COMPILE errors
    // (contrast `u8(256)` above, which compiles and traps).
    let cases: &[&str] = &[
        "fn main() { let x: i8 = 128; }",
        "fn main() { let x: u8 = -1; }",
        "fn main() { let x: u128 = 1; }",
        "struct S { f: i128 } fn main() { }",
        "fn f(x: i128) -> i64 { return 0; } fn main() { }",
        "fn main() { let a: i32 = 1; let b: i64 = 2; print(a + b); }",
        "fn main() { let mut a: u8 = 1; let b: i64 = 2; a = b; }",
        "fn main() { let a: u8 = 1; print(a + 256); }",
        "fn main() { let x = 18446744073709551615; }",
        "fn main() { print(18446744073709551615); }",
        "fn f() -> u8 { return 256; } fn main() { print(f()); }",
        "fn f(x: u8) -> u8 { return x; } fn main() { print(f(256)); }",
        "fn main() { let x: u8 = \"hi\"; }",
        "fn main() { print(u8(\"hi\")); }",
        "fn main() { let x: u8 = Bool(1); }",
    ];
    for src in cases {
        assert!(compile_source(src).is_err(), "must reject: {src}");
    }
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn for_loops_match_expected() {
    // Arrays: sum/max-style accumulation, empty array, slice and
    // call-returned iterables (evaluated once, length cached).
    assert_run(&example("for_defer_widths.nova"), b"10\n200\n55\n2\n1\n3\n999\n", 0);
    assert_run(
        "fn make() -> Array[i64] { return [3, 4]; } \
         fn main() { let mut s: i64 = 0; for v in make() { s += v; } print(s); \
         for v in make()[1..2] { print(v); } \
         let e: Array[i64] = []; for v in e { print(v); } print(9); }",
        b"7\n4\n9\n",
        0,
    );
    // Ranges: `lo..hi` sums 0..4; empty forms iterate zero times;
    // `..=` includes both ends, incl. the `i64::MAX`/`u64` maxima
    // (termination before incrementing past the max).
    assert_run(
        "fn main() { let mut s: i64 = 0; for i in 0..5 { s += i; } print(s); \
         for i in 5..5 { print(i); } for i in 5..=4 { print(i); } \
         for i in 5..=5 { print(i); } for i in 0..=0 { print(i); } print(1); }",
        b"10\n5\n0\n1\n",
        0,
    );
    assert_run(
        "fn main() { for i in 9223372036854775805..=9223372036854775807 { print(i); } }",
        b"9223372036854775805\n9223372036854775806\n9223372036854775807\n",
        0,
    );
    assert_run(
        "fn main() { let lo: u8 = 253; let hi: u8 = 255; \
         for i in lo..=hi { print(i); } \
         let ulo: u64 = 18446744073709551614; let uhi: u64 = 18446744073709551615; \
         for i in ulo..=uhi { print(i); } }",
        b"253\n254\n255\n18446744073709551614\n18446744073709551615\n",
        0,
    );
    // break/continue (continue steps the counter/index), nested
    // loops break only the inner one, loop-var shadow + restore.
    assert_run(
        "fn main() { for i in 0..5 { if i == 2 { continue; } print(i); } \
         for a in 0..3 { for b in 0..5 { if b == 2 { break; } print(a * 10 + b); } } \
         let x: i64 = 99; for x in 0..2 { print(x); } print(x); }",
        b"0\n1\n3\n4\n0\n1\n10\n11\n20\n21\n0\n1\n99\n",
        0,
    );
    // Element mutations through the array alias are visible to
    // later iterations (fresh element loads; cached length).
    assert_run(
        "fn main() { let mut a: Array[i64] = [1, 2, 3]; \
         for v in a { print(v); a[2] = 99; } }",
        b"1\n2\n99\n",
        0,
    );
    // `print` inside the loop body after many lets (frame/scratch
    // accounting pin), and recursion through a `for` in a callee.
    assert_run(
        "fn sumto(n: i64) -> i64 { if n == 0 { return 0; } let mut s: i64 = 0; \
         for i in 1..=n { s += i; } return s + sumto(n - 1); } \
         fn main() { let a: i64 = 1; let b: i64 = 2; let c: i64 = 3; let d: i64 = 4; \
         let e: i64 = 5; let f: i64 = 6; let g: i64 = 7; let h: i64 = 8; \
         for i in 0..3 { print(i + a + h); } \
         print(b + c + d + e + f + g); print(sumto(4)); }",
        b"9\n10\n11\n27\n20\n",
        0,
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn defer_matches_expected() {
    // LIFO per block frame on fallthrough; inner frames first.
    assert_run(
        "fn main() { defer print(1); { defer print(2); defer { print(3); } print(4); } print(0); }",
        b"4\n3\n2\n0\n1\n",
        0,
    );
    // Capture is by place, not value: mutation after registration
    // is observed; assignment through a capture writes the slot.
    assert_run(
        "fn main() { let mut x: i64 = 1; defer print(x); x = 42; print(0); }",
        b"0\n42\n",
        0,
    );
    assert_run(
        "fn main() { let mut x: i64 = 1; { defer { x = 2; } } print(x); }",
        b"2\n",
        0,
    );
    // Return: defers run innermost-first; the return value is
    // sealed before defers run (their mutation cannot change it).
    assert_run(
        "fn f() -> i64 { defer print(1); { defer print(2); { defer print(3); return 0; } } } \
         fn main() { print(f()); print(9); }",
        b"3\n2\n1\n0\n9\n",
        0,
    );
    assert_run(
        "fn f() -> i64 { let mut x: i64 = 5; defer { x = 99; print(x); } return x; } \
         fn main() { print(f()); }",
        b"99\n5\n",
        0,
    );
    // break/continue run the iteration frame's defers; `continue`
    // in `while` re-evaluates the condition, in `for` increments.
    assert_run(
        "fn main() { let mut i: i64 = 0; while i < 3 { defer print(i); i += 1; continue; } print(99); }",
        b"1\n2\n3\n99\n",
        0,
    );
    assert_run(
        "fn main() { for i in 0..3 { defer print(i); } print(9); \
         let mut j: i64 = 0; while j < 5 { defer print(1); break; } print(2); }",
        b"0\n1\n2\n9\n1\n2\n",
        0,
    );
    // A defer in a taken `if` branch runs at that block's exit;
    // an untaken branch registers nothing.
    assert_run(
        "fn main() { if true { defer print(1); print(2); } else { defer print(8); } print(3); }",
        b"2\n1\n3\n",
        0,
    );
    // `?`/`fail` fn-boundary exits run pending defers (sealed Err).
    assert_run(
        "fn inner() -> Result<i64, str> { defer print(7); let y = Err(\"e\")?; Ok(y) } \
         fn main() { match inner() { .Ok(_) => print(0), .Err(e) => print(e) } }",
        b"7\ne\n",
        0,
    );
    assert_run(
        "fn inner() -> Result<i64, str> { defer print(8); fail \"bad\"; } \
         fn main() { match inner() { .Ok(_) => print(0), .Err(e) => print(e) } }",
        b"8\nbad\n",
        0,
    );
    // Defer-block locals are scoped to the body; loops wholly
    // inside a defer body may break/continue.
    assert_run(
        "fn main() { defer { let y: i64 = 5; print(y); \
         let mut j: i64 = 0; while j < 3 { if j == 1 { break; } print(j); j += 1; } } print(9); }",
        b"9\n5\n0\n",
        0,
    );
    // Narrowed divergence (documented): a trap exits 101 WITHOUT
    // running pending defers (no trap unwinding in this seed).
    assert_run(
        "fn main() { defer print(1); print(1 / 0); }",
        b"",
        101,
    );
}

#[test]
fn for_and_defer_reject_outside_subset() {
    let cases: &[&str] = &[
        "fn main() { for i in 5 { print(i); } }", // non-iterable
        "fn main() { for c in \"hi\" { print(c); } }", // str iterable
        "fn main() { for i in 0..3 { i = 9; } }", // assign loop var
        "fn main() { for i in 0.. { print(i); } }", // omitted bound
        "fn main() { let x = 0..3; }", // range as a value
        "fn main() -> i64 { defer { return 1; } return 0; }", // return in defer
        "fn main() { defer { break; } }", // break out of defer
        "fn f() -> Result<i64, str> { defer { let y = Err(\"x\")?; } Ok(0) } fn main() { }", // ? in defer
        "fn f() -> Result<i64, str> { defer fail \"x\"; Ok(0) } fn main() { }", // fail in defer
        "fn main() { defer print(z); let z: i64 = 1; }", // capture before binding
    ];
    for src in cases {
        assert!(compile_source(src).is_err(), "must reject: {src}");
    }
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
        "fn main() { let x: i128 = 1; }",            // integer widths beyond u64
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
        "fn main() { let x = match 1 { 1 => 2 }; }", // non-exhaustive i64 match (no catch-all)
        "enum S { .A(i64), .B } fn main() { let x = match .A(1) { .A(n) => n }; }", // non-exhaustive enum match
        "enum S { .A(i64), .B } fn f(s: S) -> i64 { match s { .A(n) when n > 0 => n, .B => 0 } } fn main() { }", // guarded-only variant does not count as coverage
        "enum S { .A(i64), .B } fn main() { let x = match .A(1) { .A(n) => n, .C => 0 }; }", // unknown variant pattern
        "enum S { .A(i64) } fn main() { let s = .A(1, 2); }", // ctor arity
        "enum S { .A(i64) } fn main() { let s = .A(1); let x = match s { .A(a, b) => a, _ => 0 }; }", // pattern arity
        "enum S { .P(i64, i64), .Q } fn main() { let x = match .P(1, 2) { .P(a, a) => a, _ => 0 }; }", // duplicate binding
        "fn main() { let y = Some(1)?; }",     // `?` does not apply to Option
        "fn main() { let y = 1?; }",           // `?` on non-Result
        "fn main() { fail \"x\"; }",           // fail outside Result-returning fn
        "fn f() -> Result<i64, str> { let x: i64 = Err(1)?; Ok(x) } fn main() { }", // ? err-type mismatch (identity From only)
        "fn main() { let x: Option<i64> = Some(1); print(x); }", // print aggregate (Option)
        "enum S { .A(i64), .B } fn main() { print(.A(1)); }", // print aggregate (enum)
        "fn main() -> Result<i64, str> { return Ok(true); }", // return-type mismatch: Ok payload Bool vs Result<i64, _>",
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

// ---------------------------------------------------------------------
// Effect enforcement (GRAMMAR SS3.2): when a fn writes `!{...}` its
// inferred effects must be a subset of the declared set; an omitted
// clause is unchecked (checker `has_effect_set=False` parity).

fn effect_error(src: &str) -> String {
    compile_source(src).unwrap_err().to_string()
}

#[test]
fn effects_pure_print_rejected_annotated_and_omitted_pass() {
    let msg = effect_error("fn main() !{} { print(1); }");
    assert!(msg.contains("IoWrite"), "{msg}");
    assert!(msg.contains("main"), "{msg}");
    // A granular atom outside the old seed whitelist is in the
    // closed set now; over-declaration remains permitted.
    assert!(compile_source("fn main() !{IoWrite, ThreadSpawn} { print(1); }").is_ok());
    // Omitted clause: inferred but unchecked.
    assert!(compile_source("fn main() { print(1); }").is_ok());
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn effects_annotated_print_runs() {
    assert_run("fn main() !{IoWrite} { print(42); }", b"42\n", 0);
    assert_run("fn main() { print(42); }", b"42\n", 0);
}

#[test]
fn effects_helper_transitive_rejected() {
    // Annotated helper: its declared IoWrite charges the pure caller.
    let msg =
        effect_error("fn helper() !{IoWrite} { print(7); } fn main() !{} { helper(); }");
    assert!(msg.contains("IoWrite"), "{msg}");
    assert!(msg.contains("main"), "{msg}");
    // Unannotated helper: its inferred IoWrite still propagates.
    let msg = effect_error("fn helper() { print(7); } fn main() !{} { helper(); }");
    assert!(msg.contains("IoWrite"), "{msg}");
    assert!(msg.contains("main"), "{msg}");
    // An annotated caller that declares the atom passes.
    assert!(
        compile_source("fn helper() { print(7); } fn main() !{IoWrite} { helper(); }").is_ok()
    );
}

#[test]
fn effects_builtin_alloc_fs_and_panic_charges() {
    let msg = effect_error("fn main() -> i64 !{} { let p = bump_alloc(8); return 0; }");
    assert!(msg.contains("alloc") && msg.contains("main"), "{msg}");
    assert!(
        compile_source("fn main() -> i64 !{alloc} { let p = bump_alloc(8); return 0; }").is_ok()
    );

    let msg = effect_error("fn main() !{} { let s = read_file(\"x\"); }");
    assert!(msg.contains("FsRead") && msg.contains("alloc"), "{msg}");
    let msg = effect_error("fn main() !{} { let n = write_file(\"x\", \"y\"); }");
    assert!(msg.contains("FsWrite") && msg.contains("alloc"), "{msg}");
    assert!(compile_source("fn main() !{FsRead, alloc} { let s = read_file(\"x\"); }").is_ok());

    // An explicit panic call charges `panic` ...
    let msg = effect_error("fn main() !{} { panic(1); }");
    assert!(msg.contains("panic"), "{msg}");
    // ... but implicit trap paths do not (DLOG-FREEZE Q8): division,
    // indexing and conversions trap ambiently, so a pure fn using
    // them compiles without declaring `panic`.
    assert!(
        compile_source(
            "fn f(a: Array[i64]) -> i64 !{} { let u: u8 = u8(a[0]); return a[0] / a[1]; } \
             fn main() { print(f([8, 2])); }"
        )
        .is_ok()
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn effects_missing_atom_cli_exit2() {
    static N: AtomicUsize = AtomicUsize::new(9000);
    let dir = std::env::temp_dir().join(format!(
        "s0seed-e2e-effects-{}-{}",
        std::process::id(),
        N.fetch_add(1, Ordering::SeqCst)
    ));
    std::fs::create_dir_all(&dir).unwrap();
    let src = dir.join("main.nova");
    std::fs::write(&src, "fn main() !{} { print(1); }\n").unwrap();
    let out_path = dir.join("prog");
    let bin = env!("CARGO_BIN_EXE_s0seed");
    let out = std::process::Command::new(bin)
        .arg(&src)
        .arg("-o")
        .arg(&out_path)
        .output()
        .unwrap();
    assert_eq!(out.status.code(), Some(2));
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(
        stderr.contains("IoWrite") && stderr.contains("main"),
        "{stderr}"
    );
    assert!(!out_path.exists(), "no output may be published on error");
    let _ = std::fs::remove_dir_all(&dir);
}

// ---------------------------------------------------------------------
// Multi-file compilation (one translation unit): `compile_sources`
// / the CLI merge sorted files, `pub` exports across modules, and
// private cross-module references are SV205 codegen errors.

fn source_file(module: &str, source: &str) -> s0seed::SourceFile {
    s0seed::SourceFile::new(module, source)
}

#[cfg(all(unix, target_arch = "x86_64"))]
fn run_sources(files: &[s0seed::SourceFile]) -> (Vec<u8>, i32) {
    use std::os::unix::fs::PermissionsExt;
    static N: AtomicUsize = AtomicUsize::new(5000);
    let bytes = s0seed::compile_sources(files).unwrap();
    s0seed::elf::validate_strict(&bytes).unwrap();
    let dir = std::env::temp_dir().join(format!(
        "s0seed-e2e-multi-{}-{}",
        std::process::id(),
        N.fetch_add(1, Ordering::SeqCst)
    ));
    std::fs::create_dir_all(&dir).unwrap();
    let exe = dir.join("prog");
    std::fs::write(&exe, &bytes).unwrap();
    std::fs::set_permissions(&exe, std::fs::Permissions::from_mode(0o755)).unwrap();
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
#[test]
fn multi_file_two_file_program_pub_helper() {
    // Helper in another file: `pub fn` called bare (after
    // `use helper;`), qualified (`helper::add_one`), and a `pub`
    // struct used bare and qualified across files. The helper's
    // own private fn is used inside the helper (forward reference
    // within the file), and listing order is reversed on purpose:
    // the unit is sorted by module before merging.
    let helper = source_file(
        "helper",
        "pub struct Point { x: i64, y: i64 } \
         pub fn sum_point(p: Point) -> i64 { return p.x + p.y; } \
         pub fn add_one(x: i64) -> i64 { return x + 1; } \
         pub fn twice_secret() -> i64 { return secret() * 2; } \
         fn secret() -> i64 { return 99; }",
    );
    let main = source_file(
        "main",
        "use helper; \
         fn main() { \
             print(add_one(41)); \
             print(helper::add_one(1)); \
             print(helper.add_one(2)); \
             print(twice_secret()); \
             let p: Point = Point { x: 3, y: 4 }; \
             print(sum_point(p)); \
             let q: helper::Point = helper::Point { x: 10, y: 5 }; \
             print(sum_point(q)); \
         }",
    );
    let (out, code) = run_sources(&[main, helper]);
    assert_eq!(out, b"42\n2\n3\n198\n7\n15\n");
    assert_eq!(code, 0);
    // Single-file sources still accept (and ignore the module of)
    // `pub` declarations in the same file.
    assert_run(
        "pub fn one() -> i64 { return 1; } fn main() { print(one()); }",
        b"1\n",
        0,
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn multi_file_forward_refs_and_nested_module() {
    // Forward references across files: `main` < `util.math` in
    // sorted order, so the callee's file is merged *after* the
    // caller; mutual recursion spans the two files.
    let math = source_file(
        "util.math",
        "pub fn triple(x: i64) -> i64 { return x * 3; } \
         pub fn is_odd(n: i64) -> Bool { if n == 0 { return false; } return is_even(n - 1); }",
    );
    let main = source_file(
        "main",
        "use util.math; \
         pub fn is_even(n: i64) -> Bool { if n == 0 { return true; } return is_odd(n - 1); } \
         fn main() { \
             print(triple(14)); \
             print(util::math::triple(2)); \
             print(math::triple(3)); \
             print(is_even(10)); \
             print(is_odd(7)); \
         }",
    );
    let (out, code) = run_sources(&[main, math]);
    assert_eq!(out, b"42\n6\n9\ntrue\ntrue\n");
    assert_eq!(code, 0);
}

#[test]
fn multi_file_private_rejected_sv205() {
    let helper = "pub fn add_one(x: i64) -> i64 { return x + 1; } \
                  fn secret() -> i64 { return 99; } \
                  struct Hidden { x: i64 } \
                  enum Priv { .A(i64), .B }";
    let cases: &[(&str, &str)] = &[
        // (main source, item the SV205 error must name)
        ("fn main() { print(secret()); }", "secret"),
        ("fn main() { print(helper::secret()); }", "secret"),
        ("use helper::secret; fn main() { print(1); }", "secret"),
        (
            "fn main() { let h: Hidden = Hidden { x: 1 }; print(h.x); }",
            "Hidden",
        ),
        (
            "fn main() { let h: helper::Hidden = helper::Hidden { x: 1 }; print(h.x); }",
            "Hidden",
        ),
        ("fn main() { let v = .A(1); print(1); }", "Priv"),
    ];
    for (main_src, item) in cases {
        let err = s0seed::compile_sources(&[
            source_file("helper", helper),
            source_file("main", main_src),
        ])
        .unwrap_err();
        let msg = err.to_string();
        assert!(
            msg.contains("SV205") && msg.contains(item),
            "private case {main_src:?} must be an SV205 error naming {item}: {msg}"
        );
        assert!(msg.starts_with("codegen error:"), "must be codegen error: {msg}");
    }
    // Unknown `use` targets are rejected too (module and item).
    for (main_src, needle) in [
        ("use nosuch; fn main() { print(1); }", "nosuch"),
        ("use helper::nosuch; fn main() { print(1); }", "nosuch"),
        ("use helper::secret::deep; fn main() { print(1); }", "secret"),
    ] {
        let err = s0seed::compile_sources(&[
            source_file("helper", helper),
            source_file("main", main_src),
        ])
        .unwrap_err();
        let msg = err.to_string();
        assert!(
            msg.contains("SV205") && msg.contains(needle),
            "bad-use case {main_src:?} must name {needle}: {msg}"
        );
    }
    // A single-file `use` of a module that is not in the unit fails.
    assert!(compile_source("use helper; fn main() { print(1); }").is_err());
}

#[test]
fn multi_file_duplicate_decl_rejected() {
    // Duplicate fn across files.
    let err = s0seed::compile_sources(&[
        source_file("helper", "pub fn dup(x: i64) -> i64 { return x; }"),
        source_file(
            "main",
            "fn dup(x: i64) -> i64 { return x + 1; } fn main() { print(dup(1)); }",
        ),
    ])
    .unwrap_err();
    let msg = err.to_string();
    assert!(
        msg.contains("duplicate fn `dup`") && msg.contains("helper") && msg.contains("main"),
        "duplicate fn must be named with modules: {msg}"
    );
    // Duplicate struct across files.
    let err = s0seed::compile_sources(&[
        source_file("helper", "pub struct P { x: i64 }"),
        source_file(
            "main",
            "struct P { y: i64 } fn main() { let p: P = P { y: 1 }; print(p.y); }",
        ),
    ])
    .unwrap_err();
    assert!(
        err.to_string().contains("duplicate struct `P`"),
        "duplicate struct must be named: {err}"
    );
    // Duplicate enum across files.
    let err = s0seed::compile_sources(&[
        source_file("helper", "pub enum E { .A }"),
        source_file("main", "enum E { .B } fn main() { print(1); }"),
    ])
    .unwrap_err();
    assert!(
        err.to_string().contains("duplicate enum `E`"),
        "duplicate enum must be named: {err}"
    );
    // Duplicate module names in the file list are rejected.
    let err = s0seed::compile_sources(&[
        source_file("same", "fn main() { print(1); }"),
        source_file("same", "fn other() { print(2); }"),
    ])
    .unwrap_err();
    assert!(
        err.to_string().contains("duplicate module `same`"),
        "duplicate module must be named: {err}"
    );
}

#[test]
fn module_path_mapping_src_layout() {
    let paths: Vec<PathBuf> = [
        "src/main.nova",
        "src/util/math.nova",
        "src/helper.nova",
        "src/my-util.nova",
    ]
    .iter()
    .map(PathBuf::from)
    .collect();
    assert_eq!(
        s0seed::modules_for_paths(&paths).unwrap(),
        vec![
            "main".to_string(),
            "util.math".to_string(),
            "helper".to_string(),
            "my_util".to_string()
        ]
    );
    // Absolute paths share the same relative mapping.
    let abs: Vec<PathBuf> = ["/tmp/proj/src/main.nova", "/tmp/proj/src/a/b.nova"]
        .iter()
        .map(PathBuf::from)
        .collect();
    assert_eq!(
        s0seed::modules_for_paths(&abs).unwrap(),
        vec!["main".to_string(), "a.b".to_string()]
    );
    // A single file's module is its stem.
    assert_eq!(
        s0seed::modules_for_paths(&[PathBuf::from("hello.nova")]).unwrap(),
        vec!["hello".to_string()]
    );
}

#[cfg(all(unix, target_arch = "x86_64"))]
#[test]
fn multi_file_cli_sorted_inputs() {
    use std::os::unix::fs::PermissionsExt;
    static N: AtomicUsize = AtomicUsize::new(7000);
    let dir = std::env::temp_dir().join(format!(
        "s0seed-e2e-cli-{}-{}",
        std::process::id(),
        N.fetch_add(1, Ordering::SeqCst)
    ));
    let src = dir.join("src");
    std::fs::create_dir_all(&src).unwrap();
    std::fs::write(
        src.join("helper.nova"),
        "pub fn add_one(x: i64) -> i64 { return x + 1; }\n",
    )
    .unwrap();
    std::fs::write(
        src.join("main.nova"),
        "use helper;\nfn main() { print(add_one(41)); print(helper::add_one(0)); }\n",
    )
    .unwrap();
    let bin = env!("CARGO_BIN_EXE_s0seed");
    let prog1 = dir.join("prog1");
    let prog2 = dir.join("prog2");
    // Reverse-sorted argv order first, then sorted: the CLI sorts
    // the explicit file list, so both listings compile (to
    // byte-identical artifacts).
    for (prog, first, second) in [
        (&prog1, src.join("main.nova"), src.join("helper.nova")),
        (&prog2, src.join("helper.nova"), src.join("main.nova")),
    ] {
        let out = std::process::Command::new(bin)
            .arg(&first)
            .arg(&second)
            .arg("-o")
            .arg(prog)
            .output()
            .unwrap();
        assert!(
            out.status.success(),
            "CLI multi-file compile failed: {}",
            String::from_utf8_lossy(&out.stderr)
        );
    }
    let bytes1 = std::fs::read(&prog1).unwrap();
    let bytes2 = std::fs::read(&prog2).unwrap();
    assert_eq!(bytes1, bytes2, "shuffled argv must not change the artifact");
    s0seed::elf::validate_strict(&bytes1).unwrap();
    std::fs::set_permissions(&prog1, std::fs::Permissions::from_mode(0o755)).unwrap();
    let out = std::process::Command::new(&prog1).output().unwrap();
    assert_eq!(out.stdout, b"42\n1\n");
    assert_eq!(out.status.code(), Some(0));
    // A duplicate input path is a usage error (exit 2).
    let out = std::process::Command::new(bin)
        .arg(src.join("main.nova"))
        .arg(src.join("main.nova"))
        .arg("-o")
        .arg(dir.join("prog3"))
        .output()
        .unwrap();
    assert_eq!(out.status.code(), Some(2));
    let _ = std::fs::remove_dir_all(&dir);
}
