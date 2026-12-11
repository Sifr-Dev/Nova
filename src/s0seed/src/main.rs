//! `s0seed` CLI: `s0seed INPUT.nova [-o OUTPUT]`
//!
//! Mirrors the Python `codegen` CLI conventions: input `-` (or
//! omitted) reads stdin and then `-o` is required; without `-o` the
//! output defaults to the input name minus its `.nova` suffix.
//! Exit codes: 0 compiled (prints `ok: <output>`); 2 usage/IO,
//! parse error, or outside-subset construct (message on stderr, no
//! output published).

use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

fn default_output_path(input: &Path) -> PathBuf {
    let out = if input.extension().is_some() {
        input.with_extension("")
    } else {
        input.to_path_buf()
    };
    if out == input {
        let mut name = input.file_name().unwrap_or_default().to_os_string();
        name.push(".out");
        input.with_file_name(name)
    } else {
        out
    }
}

fn usage(msg: &str) -> u8 {
    eprintln!("s0seed: {msg}");
    eprintln!("usage: s0seed [INPUT.nova | -] [-o OUTPUT]");
    2
}

fn run() -> u8 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut input: Option<String> = None;
    let mut output: Option<String> = None;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "-o" | "--output" => {
                i += 1;
                match args.get(i) {
                    Some(v) => output = Some(v.clone()),
                    None => return usage("-o requires a value"),
                }
            }
            s if s.starts_with("--output=") => {
                output = Some(s["--output=".len()..].to_string());
            }
            "-h" | "--help" => {
                println!("usage: s0seed [INPUT.nova | -] [-o OUTPUT]");
                return 0;
            }
            s => {
                if input.is_some() {
                    return usage("multiple input files given");
                }
                input = Some(s.to_string());
            }
        }
        i += 1;
    }
    let input = input.unwrap_or_else(|| "-".to_string());

    let source = if input == "-" {
        if output.is_none() {
            return usage("-o/--output is required when reading from stdin");
        }
        let mut buf = String::new();
        match std::io::stdin().read_to_string(&mut buf) {
            Ok(_) => buf,
            Err(e) => {
                eprintln!("error: cannot read stdin: {e}");
                return 2;
            }
        }
    } else {
        match std::fs::read_to_string(&input) {
            Ok(s) => s,
            Err(e) => {
                eprintln!("error: cannot read {input}: {e}");
                return 2;
            }
        }
    };

    let bytes = match s0seed::compile_source(&source) {
        Ok(b) => b,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    let out: PathBuf = match &output {
        Some(o) => PathBuf::from(o),
        None => default_output_path(Path::new(&input)),
    };
    if let Err(e) = std::fs::write(&out, &bytes) {
        eprintln!("error: cannot write {}: {e}", out.display());
        return 2;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = std::fs::set_permissions(&out, std::fs::Permissions::from_mode(0o755));
    }
    println!("ok: {}", out.display());
    0
}

fn main() -> ExitCode {
    ExitCode::from(run())
}
