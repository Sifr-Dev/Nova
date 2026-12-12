//! CLI `--json` mode tests for `nova-parser` (roadmap step 1).
//! The binary is driven via stdin; deep JSON structure is covered by the
//! unit tests in `src/json_cst.rs` and the Python differential test.

use std::io::Write;
use std::process::{Command, Stdio};

fn run_json(args: &[&str], source: &str) -> (bool, String, String) {
    let mut child = Command::new(env!("CARGO_BIN_EXE_nova-parser"))
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn nova-parser");
    child
        .stdin
        .as_mut()
        .expect("stdin")
        .write_all(source.as_bytes())
        .expect("write stdin");
    let out = child.wait_with_output().expect("wait");
    (
        out.status.success(),
        String::from_utf8_lossy(&out.stdout).into_owned(),
        String::from_utf8_lossy(&out.stderr).into_owned(),
    )
}

#[test]
fn json_mode_before_stdin_dash() {
    let (ok, stdout, stderr) = run_json(
        &["--json", "-"],
        "fn main() -> i64 !{} {\n    let x: i64 = 1;\n    x\n}\n",
    );
    assert!(ok, "stderr: {stderr}");
    assert!(stdout.contains("\"format\": \"nova-cst-json\""), "{stdout}");
    assert!(stdout.contains("\"version\": 1"), "{stdout}");
    assert!(stdout.contains("\"lossless\": true"), "{stdout}");
    assert!(stdout.contains("\"kind\": \"SourceFile\""), "{stdout}");
    assert!(stdout.contains("\"kind\": \"FnDecl\""), "{stdout}");
    assert!(stdout.contains("\"name_text\": \"main\""), "{stdout}");
    assert!(stdout.contains("\"kind\": \"LetStmt\""), "{stdout}");
    assert!(stdout.contains("\"has_effect_set\": true"), "{stdout}");
    // Token text is present (lossless token stream).
    assert!(stdout.contains("\"token_kind\": \"Fn\""), "{stdout}");
}

#[test]
fn json_mode_after_positional_and_without_dash() {
    let (ok2, stdout2, stderr2) = run_json(&["-", "--json"], "fn f() -> i64 { 1 }");
    assert!(ok2, "stderr: {stderr2}");
    assert!(stdout2.contains("\"kind\": \"FnDecl\""), "{stdout2}");
    assert!(stdout2.contains("\"has_effect_set\": false"), "{stdout2}");

    let (ok3, stdout3, stderr3) = run_json(&["--json"], "fn g() { }\n");
    assert!(ok3, "stderr: {stderr3}");
    assert!(stdout3.contains("\"kind\": \"FnDecl\""), "{stdout3}");
}

#[test]
fn json_mode_rejects_parse_errors_with_exit_2() {
    // Missing ';' (SV201) must fail the same way in JSON mode.
    let (ok, stdout, stderr) = run_json(&["--json", "-"], "fn f() { let x = 1 }");
    assert!(!ok);
    assert!(stdout.is_empty(), "no JSON on error: {stdout}");
    assert!(stderr.contains("SV201"), "stderr: {stderr}");
}

#[test]
fn unknown_option_is_exit_2() {
    let (ok, _stdout, stderr) = run_json(&["--bogus"], "");
    assert!(!ok);
    assert!(stderr.contains("unknown option"), "stderr: {stderr}");
}

#[test]
fn debug_mode_unchanged_without_json_flag() {
    let (ok, stdout, stderr) = run_json(&["-"], "fn f() -> i64 { 1 }");
    assert!(ok, "stderr: {stderr}");
    assert!(!stdout.contains("nova-cst-json"), "{stdout}");
    assert!(stdout.contains("FnDecl"), "{stdout}");
}
