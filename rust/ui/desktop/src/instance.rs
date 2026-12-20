//! One app per person: a second start (the menu entry again, a `galaius:` link) hands its word to the one already open
//! and ends. The open app listens on a loopback port and writes it, with a secret, in a file its user alone reads; a
//! start that finds the file tells that port, and takes its place when nothing answers there.

use std::io::{BufRead, BufReader, Write};
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::path::PathBuf;
use std::time::Duration;

use galaius_ui_core::client::{config_dir, write_private};
use galaius_ui_core::signin::random;

fn file() -> Option<PathBuf> {
    Some(config_dir()?.join("window").join("desktop.open"))
}

/// The open app's side: its listener, and the secret a start must say.
pub struct Held {
    listener: Option<TcpListener>,
    secret: String,
}

/// This start is the app (`Ok`), or its word went to the app already open (`Err`).
pub fn hold(word: &str) -> Result<Held, ()> {
    let path = file();
    if let Some((port, secret)) = path.as_ref().and_then(|path| std::fs::read_to_string(path).ok()).and_then(|written| {
        let mut lines = written.lines();
        Some((lines.next()?.parse::<u16>().ok()?, lines.next()?.to_owned()))
    }) {
        if tell(port, &secret, word) {
            return Err(());
        }
    }
    // No file, or nobody behind it: this start is the app. With no port to listen on it still opens, alone.
    let held = Held { listener: TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).ok(), secret: random(24) };
    if let (Some(port), Some(path)) = (held.listener.as_ref().and_then(|listener| listener.local_addr().ok()).map(|address| address.port()), &path) {
        let _ = write_private(path, format!("{port}\n{}\n", held.secret).as_bytes());
    }
    Ok(held)
}

fn tell(port: u16, secret: &str, word: &str) -> bool {
    let Ok(mut stream) = TcpStream::connect_timeout(&(Ipv4Addr::LOCALHOST, port).into(), Duration::from_millis(500)) else { return false };
    let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
    if writeln!(stream, "{secret} {}", word.replace(['\n', '\r'], "")).is_err() {
        return false;
    }
    // Only the app answers « open »: another program that took the port never does.
    let mut answer = String::new();
    BufReader::new(stream).read_line(&mut answer).is_ok() && answer.trim() == "open"
}

impl Held {
    /// Each later start's word, as it comes (its own thread; ends with the program).
    pub fn listen(self, heard: impl Fn(String) + Send + 'static) {
        let Some(listener) = self.listener else { return };
        std::thread::spawn(move || {
            for stream in listener.incoming().flatten() {
                let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
                let mut line = String::new();
                // One bounded line: whoever else reaches the port is dropped.
                if BufReader::new(std::io::Read::take(&stream, 4096)).read_line(&mut line).is_err() {
                    continue;
                }
                let Some(word) = line.trim_end().strip_prefix(self.secret.as_str()) else { continue };
                let _ = (&stream).write_all(b"open\n");
                heard(word.trim().to_owned());
            }
        });
    }
}

/// The file gone when the app ends: the next start asks nobody.
pub fn release() {
    if let Some(path) = file() {
        let _ = std::fs::remove_file(path);
    }
}
