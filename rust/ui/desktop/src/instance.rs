//! One app per person: a second start (the menu entry again, a `galaius:` link) hands its word to the one already open
//! and ends. The open app listens on a loopback port and writes it, with a secret, in a file its user alone reads; a
//! start that finds the file tells that port, and takes its place when nothing answers there. The secret never crosses
//! the port: each side proves it holds it (a keyed hash over this exchange's own word), so a file left by an app that
//! ended badly, and whoever listens on its port since, neither stops a start nor learns what opens the app.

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
    let held = Held::over(TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).ok());
    if let (Some(port), Some(path)) = (held.listener.as_ref().and_then(|listener| listener.local_addr().ok()).map(|address| address.port()), &path) {
        let _ = write_private(path, format!("{port}\n{}\n", held.secret).as_bytes());
    }
    Ok(held)
}

/// `secret`'s proof over `said`, in hexadecimal.
fn proof(secret: &str, said: &str) -> String {
    let key = ring::hmac::Key::new(ring::hmac::HMAC_SHA256, secret.as_bytes());
    ring::hmac::sign(&key, said.as_bytes()).as_ref().iter().map(|byte| format!("{byte:02x}")).collect()
}

/// What a start says: this exchange's word, its proof over it and the start's word, then that word.
fn asks(secret: &str, once: &str, word: &str) -> String {
    format!("{once} {} {word}", proof(secret, &format!("start {once} {word}")))
}

/// What the open app answers to the start that said `once`.
fn answer(secret: &str, once: &str) -> String {
    proof(secret, &format!("open {once}"))
}

fn tell(port: u16, secret: &str, word: &str) -> bool {
    let Ok(mut stream) = TcpStream::connect_timeout(&(Ipv4Addr::LOCALHOST, port).into(), Duration::from_millis(500)) else { return false };
    let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
    let once = random(16);
    if writeln!(stream, "{}", asks(secret, &once, &word.replace(['\n', '\r'], ""))).is_err() {
        return false;
    }
    // Only the app answers with the secret's proof: another program that took the port never does.
    let mut said = String::new();
    BufReader::new(std::io::Read::take(stream, 4096)).read_line(&mut said).is_ok() && said.trim() == answer(secret, &once)
}

/// The word of a start's line, when the line proves the secret; with what to answer it.
fn heard(secret: &str, line: &str) -> Option<(String, String)> {
    let mut parts = line.trim_end_matches(['\n', '\r']).splitn(3, ' ');
    let (once, shown, word) = (parts.next()?, parts.next()?, parts.next().unwrap_or(""));
    (!once.is_empty() && shown == proof(secret, &format!("start {once} {word}"))).then(|| (word.trim().to_owned(), answer(secret, once)))
}

impl Held {
    /// The app's side over `listener`, with a secret of its own.
    fn over(listener: Option<TcpListener>) -> Self {
        Self { listener, secret: random(24) }
    }

    /// Each later start's word, as it comes (its own thread; ends with the program).
    pub fn listen(self, told: impl Fn(String) + Send + 'static) {
        let Some(listener) = self.listener else { return };
        std::thread::spawn(move || {
            for stream in listener.incoming().flatten() {
                let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
                let mut line = String::new();
                // One bounded line: whoever else reaches the port is dropped.
                if BufReader::new(std::io::Read::take(&stream, 4096)).read_line(&mut line).is_err() {
                    continue;
                }
                let Some((word, answer)) = heard(&self.secret, &line) else { continue };
                let _ = (&stream).write_all(format!("{answer}\n").as_bytes());
                told(word);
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

#[cfg(test)]
mod tests {
    use super::*;

    fn listening() -> (TcpListener, u16) {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        (listener, port)
    }

    #[test]
    fn a_second_start_hands_its_word_to_the_open_app() {
        let (listener, port) = listening();
        let (said, words) = std::sync::mpsc::channel();
        let held = Held::over(Some(listener));
        let shared = held.secret.clone();
        held.listen(move |word| drop(said.send(word)));
        assert!(tell(port, &shared, "galaius://open#data"));
        assert_eq!(words.recv_timeout(Duration::from_secs(2)).as_deref(), Ok("galaius://open#data"));
        assert!(tell(port, &shared, ""));
        assert_eq!(words.recv_timeout(Duration::from_secs(2)).as_deref(), Ok(""));
        // A start that does not hold the secret opens nothing, and is told nothing.
        assert!(!tell(port, &random(24), "galaius://open#data"));
        assert!(words.recv_timeout(Duration::from_millis(200)).is_err());
    }

    #[test]
    fn whoever_took_a_stale_files_port_does_not_keep_the_app_from_starting() {
        // The file of an app that ended badly names a port another program listens on now: it answers « open », as
        // the app once did, or echoes what it heard. Neither is the secret's proof: this start is the app.
        for echo in [false, true] {
            let (listener, port) = listening();
            std::thread::spawn(move || {
                let (stream, _) = listener.accept().unwrap();
                let mut line = String::new();
                BufReader::new(&stream).read_line(&mut line).unwrap();
                (&stream).write_all(if echo { line.as_bytes() } else { b"open\n" }).unwrap();
            });
            assert!(!tell(port, &random(24), "galaius://open"));
        }
        // What crossed the port does not hold the secret.
        let shared = random(24);
        assert!(!asks(&shared, "once", "word").contains(&shared));
    }
}
