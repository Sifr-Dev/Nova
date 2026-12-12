//! CLI: `nova-parser [--json] <file.nova|->` prints the CST for a file
//! (or stdin with `-`/no args). Without `--json` the CST items print in
//! Rust Debug form; with `--json` the lossless CST JSON (see
//! [`nova_parser::json_cst`]) is printed instead. Exit 2 with
//! `CODE line:col: message` on error.

use std::io::Read;

fn main() {
    let mut json = false;
    let mut path: Option<String> = None;
    for arg in std::env::args().skip(1) {
        match arg.as_str() {
            "--json" => json = true,
            other if other.starts_with("--") => {
                eprintln!("SV100 1:1: unknown option {other} (usage: nova-parser [--json] [<file.nova>|-])");
                std::process::exit(2);
            }
            other => {
                if path.is_some() {
                    eprintln!("SV100 1:1: unexpected extra argument {other}");
                    std::process::exit(2);
                }
                path = Some(other.to_string());
            }
        }
    }
    let source = match path.as_deref() {
        None | Some("-") => {
            let mut s = String::new();
            if std::io::stdin().read_to_string(&mut s).is_err() {
                eprintln!("SV100 1:1: failed to read stdin");
                std::process::exit(2);
            }
            s
        }
        Some(path) => match std::fs::read_to_string(path) {
            Ok(s) => s,
            Err(e) => {
                eprintln!("SV100 1:1: cannot read {path}: {e}");
                std::process::exit(2);
            }
        },
    };
    match nova_parser::parse(&source) {
        Ok(file) => {
            assert_eq!(file.reconstruct(), source, "lossless round-trip");
            if json {
                print!("{}", nova_parser::to_json(&file));
            } else {
                println!("{:#?}", file.items);
            }
        }
        Err(e) => {
            eprintln!("{e}");
            std::process::exit(2);
        }
    }
}
