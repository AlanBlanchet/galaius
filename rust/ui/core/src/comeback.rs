//! A service's sign-in comes back to the window that pressed: it listens on a port of this computer for that one press, and the
//! server's page posts the service's answer there from whichever browser it was given in. What the port hears is worth nothing
//! by itself: the window finishes the sign-in in its own session. The window's own sign-in (`signin`) comes back the same way.

use std::io::{ErrorKind, Read};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use crate::client::random;
use crate::reach::{Answer, At, Fell};
use crate::signin::{answer, page, PATIENCE};
use crate::tokens::Theme;
use crate::words::Language;

/// What one visit to the port may weigh and last, all of it: whoever else reaches the port is let go of, never waited on.
const HEAD: usize = 16 * 1024;
const BODY: usize = 32 * 1024;
const VISIT: Duration = Duration::from_secs(5);
/// The visits read at once; one more lets go of the oldest.
const VISITS: usize = 32;
const TURN: Duration = Duration::from_millis(25);

crate::words! {
    /// The tab's last words.
    trait Words {
        back: "Retournez dans Galaius : la connexion s’y termine. Vous pouvez fermer cet onglet.", "Go back to Galaius: the sign-in ends there. You can close this tab.";
    }
}

/// The port one press waits at.
pub struct Door {
    listener: TcpListener,
    at: At,
    way: Takes,
}

/// How a port takes its answer.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Takes {
    /// In a form's body.
    Form,
    /// So too, or in the address, its `state` being its word: a server from before the form answers the window's own sign-in there.
    FormOrAddress,
}

/// The wait at a port: dropped, the port closes.
pub struct Waiting(Arc<AtomicBool>);

impl Drop for Waiting {
    fn drop(&mut self) {
        self.0.store(true, Ordering::Relaxed);
    }
}

/// What a visit has said so far.
#[derive(Debug, PartialEq, Eq)]
enum Heard {
    /// Not all of it yet.
    Part,
    /// Nothing for the press.
    Stray,
    Answer(Answer),
}

/// `said`, whole or in part, by a visitor of the port `at` names: only what `way` takes, brought to that very address with its word.
fn heard(said: &[u8], at: &At, way: Takes) -> Heard {
    let Some(end) = said.windows(4).position(|four| four == b"\r\n\r\n") else { return if said.len() > HEAD { Heard::Stray } else { Heard::Part } };
    let Ok(head) = std::str::from_utf8(&said[..end]) else { return Heard::Stray };
    let mut lines = head.split("\r\n");
    let asked = lines.next().and_then(|line| line.strip_suffix(" HTTP/1.1").or(line.strip_suffix(" HTTP/1.0")));
    let address = asked.and_then(|asked| asked.strip_prefix("GET /?")).filter(|_| way == Takes::FormOrAddress);
    if end > HEAD || asked != Some("POST /") && address.is_none() {
        return Heard::Stray;
    }
    let (mut host, mut length, mut form) = (None, None, false);
    for (name, value) in lines.filter_map(|line| line.split_once(':')) {
        let value = value.trim();
        match name.to_ascii_lowercase().as_str() {
            // Said twice, it is nobody's browser.
            "host" if host.replace(value).is_some() => return Heard::Stray,
            "content-length" if length.replace(value.parse::<usize>().ok()).is_some() => return Heard::Stray,
            "content-type" => form = value.split(';').next() == Some("application/x-www-form-urlencoded"),
            "transfer-encoding" => return Heard::Stray,
            _ => {}
        }
    }
    if host != Some(format!("127.0.0.1:{}", at.port).as_str()) {
        return Heard::Stray;
    }
    if let Some(address) = address {
        return told(format!("{address}&back={}", at.back).as_bytes(), at).filter(|answer| answer.state == at.back).map_or(Heard::Stray, Heard::Answer);
    }
    let Some(length) = length.flatten().filter(|length| form && *length <= BODY) else { return Heard::Stray };
    match said.get(end + 4..end + 4 + length) {
        Some(body) => told(body, at).map_or(Heard::Stray, Heard::Answer),
        None => Heard::Part,
    }
}

/// The form's fields, when it carries the press's word.
fn told(body: &[u8], at: &At) -> Option<Answer> {
    let (mut back, mut state, mut code, mut iss, mut error) = (None, None, None, None, None);
    for (name, value) in form_urlencoded::parse(body) {
        let place = match name.as_ref() {
            "back" => &mut back,
            "state" => &mut state,
            "code" => &mut code,
            "iss" => &mut iss,
            "error" => &mut error,
            _ => continue,
        };
        if place.replace(value.into_owned()).is_some() {
            return None;
        }
    }
    let gave = match (code, error.as_deref()) {
        (Some(code), None) => Ok((code, iss)),
        (None, Some("denied")) => Err(Fell::Denied),
        (None, Some(_)) => Err(Fell::Failed),
        _ => return None,
    };
    (back.as_deref() == Some(at.back.as_str())).then_some(Answer { state: state?, gave })
}

/// A visit being read.
struct Visit {
    stream: TcpStream,
    said: Vec<u8>,
    since: Instant,
}

impl Visit {
    /// What it has said, read without waiting; a visitor gone, too slow or too long is a stray one.
    fn read(&mut self, at: &At, way: Takes) -> Heard {
        let mut part = [0; 8192];
        loop {
            match self.stream.read(&mut part) {
                Ok(0) => return Heard::Stray,
                Ok(read) => self.said.extend_from_slice(&part[..read]),
                Err(error) if error.kind() == ErrorKind::WouldBlock => return if self.since.elapsed() > VISIT { Heard::Stray } else { Heard::Part },
                Err(error) if error.kind() == ErrorKind::Interrupted => continue,
                Err(_) => return Heard::Stray,
            }
            match heard(&self.said, at, way) {
                Heard::Part => {}
                done => return done,
            }
        }
    }

    fn end(mut self, status: &str, body: &str) {
        let _ = self.stream.set_nonblocking(false);
        let _ = self.stream.set_write_timeout(Some(Duration::from_secs(1)));
        answer(&mut self.stream, status, body);
    }
}

impl Door {
    /// For one press on a service.
    pub fn open() -> std::io::Result<Self> {
        Self::with(random(24), Takes::Form)
    }

    /// For the window's own sign-in, whose word is its `state`.
    pub fn of_sign_in(state: &str) -> std::io::Result<Self> {
        Self::with(state.to_owned(), Takes::FormOrAddress)
    }

    fn with(back: String, way: Takes) -> std::io::Result<Self> {
        let listener = TcpListener::bind(("127.0.0.1", 0))?;
        listener.set_nonblocking(true)?;
        let port = listener.local_addr()?.port();
        Ok(Self { listener, at: At { port, back }, way })
    }

    /// What the press names to the server.
    pub fn at(&self) -> &At {
        &self.at
    }

    /// Waits for the answer, away from the window's own thread: `came` is told it, once; never when the wait is dropped, or longer
    /// than a sign-in lasts. The tab reads the same words whatever came, in the window's theme.
    pub fn wait(self, theme: Theme, language: Language, came: impl FnOnce(Answer) + Send + 'static) -> Waiting {
        let over = Arc::new(AtomicBool::new(false));
        let waiting = Waiting(over.clone());
        std::thread::spawn(move || {
            if let Some(answer) = self.answer(&over, theme, language) {
                came(answer);
            }
        });
        waiting
    }

    fn answer(self, over: &AtomicBool, theme: Theme, language: Language) -> Option<Answer> {
        let (until, mut visits) = (Instant::now() + PATIENCE, Vec::<Visit>::new());
        while !over.load(Ordering::Relaxed) && Instant::now() < until {
            while let Ok((stream, _)) = self.listener.accept() {
                if stream.set_nonblocking(true).is_ok() {
                    if visits.len() == VISITS {
                        visits.remove(0);
                    }
                    visits.push(Visit { stream, said: Vec::new(), since: Instant::now() });
                }
            }
            for mut visit in std::mem::take(&mut visits) {
                match visit.read(&self.at, self.way) {
                    Heard::Part => visits.push(visit),
                    Heard::Stray => visit.end("404 Not Found", ""),
                    Heard::Answer(answer) => {
                        visit.end("200 OK", &page(language.back(), theme));
                        return Some(answer);
                    }
                }
            }
            std::thread::sleep(TURN);
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use std::sync::mpsc;

    fn at() -> At {
        At { port: 41234, back: "B".repeat(32) }
    }

    fn post(host: &str, body: &str) -> String {
        format!("POST / HTTP/1.1\r\nHost: {host}\r\nOrigin: null\r\nContent-Type: application/x-www-form-urlencoded\r\nContent-Length: {}\r\n\r\n{body}", body.len())
    }

    #[test]
    fn only_a_form_posted_to_its_very_address_with_its_word_is_the_answer() {
        let (here, word) = ("127.0.0.1:41234", "B".repeat(32));
        let good = post(here, &format!("back={word}&state=S&code=a%2B%22%3C%2Fscript%3E&iss=https%3A%2F%2Fsign.example"));
        let answer = Answer { state: "S".into(), gave: Ok(("a+\"</script>".into(), Some("https://sign.example".into()))) };
        assert_eq!(heard(good.as_bytes(), &at(), Takes::Form), Heard::Answer(answer));
        for (error, fell) in [("denied", Fell::Denied), ("failed", Fell::Failed), ("other", Fell::Failed)] {
            assert_eq!(heard(post(here, &format!("back={word}&state=S&error={error}")).as_bytes(), &at(), Takes::Form), Heard::Answer(Answer { state: "S".into(), gave: Err(fell) }));
        }
        // Said in pieces: waited for, whichever piece it stops at.
        assert!((0..good.len()).all(|cut| heard(&good.as_bytes()[..cut], &at(), Takes::Form) == Heard::Part));
        let strays = [
            post("localhost:41234", &format!("back={word}&state=S&code=a")),
            post("127.0.0.1:80", &format!("back={word}&state=S&code=a")),
            post(here, "back=other&state=S&code=a"),
            post(here, "state=S&code=a"),
            post(here, &format!("back={word}&code=a")),
            post(here, &format!("back={word}&state=S")),
            post(here, &format!("back={word}&state=S&code=a&code=b")),
            post(here, &format!("back={word}&state=S&code=a")).replace("application/x-www-form-urlencoded", "text/plain"),
            post(here, &format!("back={word}&state=S&code=a")).replace("Origin: null", "Host: evil.example"),
            post(here, &format!("back={word}&state=S&code=a")).replace("Origin: null", "Transfer-Encoding: chunked"),
            format!("GET /?back={word}&state=S&code=a HTTP/1.1\r\nHost: {here}\r\n\r\n"),
            format!("POST / HTTP/1.1\r\nHost: {here}\r\nContent-Type: application/x-www-form-urlencoded\r\nContent-Length: 32769\r\n\r\n"),
            "x".repeat(HEAD + 1),
        ];
        for stray in strays {
            assert_eq!(heard(stray.as_bytes(), &at(), Takes::Form), Heard::Stray, "{stray}");
        }
    }

    #[test]
    fn the_windows_own_sign_in_is_also_taken_from_an_older_servers_address() {
        let (here, word) = ("127.0.0.1:41234", "B".repeat(32));
        let got = |asked: &str, host: &str| heard(format!("{asked} HTTP/1.1\r\nHost: {host}\r\n\r\n").as_bytes(), &at(), Takes::FormOrAddress);
        let code = || Heard::Answer(Answer { state: "B".repeat(32), gave: Ok(("abc+d".into(), None)) });
        assert_eq!(got(&format!("GET /?code=abc%2Bd&state={word}"), here), code());
        assert_eq!(heard(post(here, &format!("back={word}&state={word}&code=abc%2Bd")).as_bytes(), &at(), Takes::FormOrAddress), code());
        for (asked, host) in [(format!("GET /?code=a&state={word}"), "evil.example"), ("GET /?code=a&state=S".into(), here), (format!("GET /?state={word}"), here), ("GET /favicon.ico".into(), here), (format!("POST /?code=a&state={word}"), here)] {
            assert_eq!(got(&asked, host), Heard::Stray, "{asked}");
        }
    }

    fn said(port: u16, words: &str) -> String {
        let mut stream = TcpStream::connect(("127.0.0.1", port)).unwrap();
        stream.write_all(words.as_bytes()).unwrap();
        let mut back = String::new();
        let _ = stream.read_to_string(&mut back);
        back
    }

    #[test]
    fn an_idle_visitor_holds_nobody_and_the_port_closes_behind_the_answer() {
        let door = Door::open().unwrap();
        let At { port, back } = door.at().clone();
        let (told, came) = mpsc::channel();
        let _waiting = door.wait(Theme::Dark, Language::English, move |answer| told.send(answer).unwrap());
        let _idle = TcpStream::connect(("127.0.0.1", port)).unwrap();
        assert!(said(port, "GET /favicon.ico HTTP/1.1\r\n\r\n").starts_with("HTTP/1.1 404"));
        let tab = said(port, &post(&format!("127.0.0.1:{port}"), &format!("back={back}&state=STATE&code=CODE")));
        // The tab repeats nothing it brought, and opens itself to no other page.
        assert!(tab.starts_with("HTTP/1.1 200") && tab.contains("Go back to Galaius") && !tab.to_lowercase().contains("access-control"));
        assert!(!tab.contains("CODE") && !tab.contains("STATE") && !tab.contains(&back));
        assert_eq!(came.recv_timeout(Duration::from_secs(2)).unwrap().gave, Ok(("CODE".into(), None)));
        std::thread::sleep(TURN * 4);
        assert!(TcpStream::connect(("127.0.0.1", port)).is_err());
    }

    #[test]
    fn a_wait_dropped_closes_its_port_and_says_nothing() {
        let door = Door::open().unwrap();
        let port = door.at().port;
        let (told, came) = mpsc::channel::<Answer>();
        drop(door.wait(Theme::Light, Language::French, move |answer| drop(told.send(answer))));
        assert_eq!(came.recv_timeout(Duration::from_secs(2)), Err(mpsc::RecvTimeoutError::Disconnected));
        assert!(TcpStream::connect(("127.0.0.1", port)).is_err());
    }
}
