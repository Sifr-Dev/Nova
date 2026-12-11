//! End-to-end tests: compile Nova source with the S0 seed, check
//! the strict ELF header invariants, run the binary (Linux x86-64),
//! and compare stdout/exit code with the O0 oracle
//! (`src/oracle/examples/hello.nova` -> "hello\n"/0,
//! `src/oracle/examples/fib.nova` -> "55\n"/0; verified against
//! `python3 -m oracle` before pinning these expectations here).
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
        "fn main() { let s: str = \"hi\"; }",        // string var/type
        "struct P { x: i64 } fn main() { }",         // declarations other than fn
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
