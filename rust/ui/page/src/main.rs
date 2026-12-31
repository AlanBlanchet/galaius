//! `galaius-page draw`: what a server knows of a screen (JSON on the standard input) as the page it sends. It reads no file and
//! no network.

#[cfg(not(target_family = "wasm"))]
fn main() -> Result<(), Box<dyn std::error::Error>> {
    use std::io::Write as _;

    let mut asked = Vec::new();
    std::io::Read::read_to_end(&mut std::io::stdin().lock(), &mut asked)?;
    std::io::stdout().lock().write_all(galaius_page::drawn::draw(&asked)?.as_bytes())?;
    Ok(())
}

#[cfg(target_family = "wasm")]
fn main() {}
