//! CLI: `nova-parser <file.nova|->` prints the CST (Debug) for a file
//! (or stdin with `-`/no args). Exit 2 with `CODE line:col: message` on error.

use std::io::Read;

fn main() {
    let arg = std::env::args().nth(1);
    let source = match arg.as_deref() {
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
            println!("{:#?}", file.items);
        }
        Err(e) => {
            eprintln!("{e}");
            std::process::exit(2);
        }
    }
}
