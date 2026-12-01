//! `galaius-tokens css [FILE]`: the web app's CSS custom properties from the design tokens, to FILE or stdout.

use galaius_ui_core::tokens::Tokens;

fn main() -> std::process::ExitCode {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    let css = match Tokens::built_in().css() {
        Ok(css) => css,
        Err(missing) => {
            eprintln!("galaius-tokens: {missing}");
            return std::process::ExitCode::FAILURE;
        }
    };
    match arguments.iter().map(String::as_str).collect::<Vec<_>>().as_slice() {
        ["css"] => print!("{css}"),
        ["css", file] => {
            if let Err(error) = std::fs::write(file, css) {
                eprintln!("galaius-tokens: {file}: {error}");
                return std::process::ExitCode::FAILURE;
            }
        }
        _ => {
            eprintln!("usage: galaius-tokens css [FILE]");
            return std::process::ExitCode::from(2);
        }
    }
    std::process::ExitCode::SUCCESS
}
