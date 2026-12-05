//! The window signs in through the browser (RFC 8252): it listens on a loopback port, opens the server's consent page in
//! the system browser, receives a one-time code on that port, and trades it with its PKCE verifier (RFC 7636, S256) for a
//! session of the person who allowed it. Nothing secret crosses the browser but that code, useless without the verifier.

use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::time::{Duration, Instant};

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use sha2::{Digest, Sha256};

use crate::api::WindowSession;
use crate::client::{Error, Server, Session};
use crate::tokens::{Theme, Tokens};

/// How long the window waits for the browser's answer.
pub const PATIENCE: Duration = Duration::from_secs(10 * 60);

/// One sign-in's secrets: the PKCE verifier (kept here) and the `state` the browser must bring back.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Pkce {
    pub verifier: String,
    pub state: String,
}

impl Pkce {
    pub fn new() -> Self {
        Self { verifier: random(32), state: random(24) }
    }

    /// The challenge the server seals: base64url(sha256(verifier)).
    pub fn challenge(&self) -> String {
        URL_SAFE_NO_PAD.encode(Sha256::digest(self.verifier.as_bytes()))
    }

    /// The page the browser opens; `theme`: the window's, so its consent card is drawn in the same one; the installed
    /// desktop app says so (`app=desktop`): the browser that allows it then offers « Open desktop app ».
    pub fn page(&self, server: &Server, port: u16, theme: Theme) -> String {
        let app = if installed_app() { "&app=desktop" } else { "" };
        // The window speaks French: its consent card too, whatever the browser's language.
        format!("{}/v1/auth/window?port={port}&state={}&challenge={}&theme={}&lang=fr{app}", server.as_str(), self.state, self.challenge(), theme.name())
    }
}

impl Default for Pkce {
    fn default() -> Self {
        Self::new()
    }
}

/// Whether this program is the installed desktop app (`galaius-desktop`, as its .deb and Windows installer name it), not a
/// window `galaius window` started.
pub fn installed_app() -> bool {
    std::env::current_exe().ok().is_some_and(|path| path.file_stem().is_some_and(|stem| stem == "galaius-desktop"))
}

/// `bytes` random bytes as base64url: a sign-in's secrets, a message's idempotency key.
pub fn random(bytes: usize) -> String {
    let mut buffer = vec![0u8; bytes];
    getrandom::fill(&mut buffer).expect("the system's random source");
    URL_SAFE_NO_PAD.encode(buffer)
}

/// What the browser brought to the port: the code, when its `state` is this sign-in's.
pub fn code_of(request_line: &str, state: &str) -> Option<String> {
    let target = request_line.strip_prefix("GET ")?.split(' ').next()?;
    let query = target.strip_prefix("/?")?;
    let mut code = None;
    let mut matched = false;
    for (key, value) in form_urlencoded::parse(query.as_bytes()) {
        match key.as_ref() {
            "code" => code = Some(value.into_owned()),
            "state" => matched = value == state,
            _ => {}
        }
    }
    code.filter(|_| matched)
}

const DONE: &str = "Galaius est ouvert dans sa fenêtre. Vous pouvez fermer cet onglet.";
const REFUSED: &str = "La fenêtre Galaius n’a pas pu se connecter : elle dit pourquoi et propose de réessayer.";

/// The tab's last words, in the window's theme and tokens: a dark window is never followed by a white tab, nor a light one
/// by a black tab.
fn page(words: &str, theme: Theme) -> String {
    let tokens = Tokens::built_in();
    let token = |group: &str, key: &str| tokens.text(theme, group, key).unwrap_or("inherit").to_owned();
    format!(
        "<!doctype html><html data-theme={}><meta charset=utf-8><meta name=color-scheme content={}><title>Galaius</title><style>body{{font:16px {},system-ui,sans-serif;display:grid;place-items:center;min-height:90vh;margin:0;background:{};color:{}}}</style><p>{words}</p>",
        theme.name(),
        theme.name(),
        token("typography", "body-font-family"),
        token("surface", "page"),
        token("color", "neutral-text"),
    )
}

fn answer(stream: &mut TcpStream, status: &str, body: &str) {
    let _ = write!(stream, "HTTP/1.1 {status}\r\ncontent-type: text/html; charset=utf-8\r\ncache-control: no-store\r\ncontent-length: {}\r\nconnection: close\r\n\r\n{body}", body.len());
}

/// The whole sign-in: `open` shows the page (the system browser), drawn in the window's `theme`; the session is saved for
/// the next start.
pub fn sign_in(server: &Server, theme: Theme, open: impl FnOnce(&str) -> std::io::Result<()>) -> Result<Session, Error> {
    let listener = TcpListener::bind(("127.0.0.1", 0)).map_err(|error| Error::Network(error.to_string()))?;
    let port = listener.local_addr().map_err(|error| Error::Network(error.to_string()))?.port();
    let pkce = Pkce::new();
    open(&pkce.page(server, port, theme)).map_err(|error| Error::Network(format!("the browser did not open: {error}")))?;
    listener.set_nonblocking(true).map_err(|error| Error::Network(error.to_string()))?;
    let deadline = Instant::now() + PATIENCE;
    let (mut stream, code) = loop {
        if Instant::now() > deadline {
            return Err(Error::Network("the browser never came back".into()));
        }
        let mut stream = match listener.accept() {
            Ok((stream, _)) => stream,
            Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                std::thread::sleep(Duration::from_millis(100));
                continue;
            }
            Err(error) => return Err(Error::Network(error.to_string())),
        };
        let _ = stream.set_nonblocking(false);
        let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
        let mut line = String::new();
        // One request line, bounded: whoever else reaches the port is answered, never held on.
        let _ = BufReader::new((&stream).take(8192)).read_line(&mut line);
        match code_of(line.trim_end(), &pkce.state) {
            Some(code) => break (stream, code),
            // Anything else (a favicon, a stray visit, another sign-in's state) is answered and waited past.
            None => answer(&mut stream, "404 Not Found", ""),
        }
    };
    // The tab is answered once the code is traded: it says what the window will say.
    let granted = exchange(server, &code, &pkce.verifier);
    match &granted {
        Ok(_) => answer(&mut stream, "200 OK", &page(DONE, theme)),
        Err(_) => answer(&mut stream, "200 OK", &page(REFUSED, theme)),
    }
    let granted = granted?;
    let session = Session { server: server.clone(), cookie: granted.cookie, token: granted.token, csrf_token: granted.csrf_token, expires_at: granted.session_expires_at };
    let _ = session.save();
    Ok(session)
}

fn exchange(server: &Server, code: &str, verifier: &str) -> Result<WindowSession, Error> {
    let body = format!("{{\"code\":{},\"verifier\":{}}}", serde_json::Value::from(code), serde_json::Value::from(verifier));
    Ok(ureq::post(&format!("{}/v1/auth/window/token", server.as_str())).header("content-type", "application/json").send(body.as_bytes())?.body_mut().read_json()?)
}

/// The session kept from an earlier start, else a new sign-in.
pub fn session(server: &Server, theme: Theme, open: impl FnOnce(&str) -> std::io::Result<()>) -> Result<Session, Error> {
    match Session::load(server) {
        Some(session) => Ok(session),
        None => sign_in(server, theme, open),
    }
}

/// The system browser on `url`.
pub fn open_browser(url: &str) -> std::io::Result<()> {
    let program = if cfg!(target_os = "macos") { "open" } else if cfg!(windows) { "explorer" } else { "xdg-open" };
    std::process::Command::new(program).arg(url).stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null()).spawn().map(drop)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_challenge_is_rfc_7636_s256() {
        // RFC 7636 appendix B.
        let pkce = Pkce { verifier: "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk".into(), state: "s".into() };
        assert_eq!(pkce.challenge(), "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
        let fresh = Pkce::new();
        assert_eq!((fresh.verifier.len(), fresh.state.len(), fresh.challenge().len()), (43, 32, 43));
        assert_ne!(fresh, Pkce::new());
    }

    #[test]
    fn only_this_sign_ins_state_gives_the_code() {
        let line = "GET /?code=abc%2Bd&state=S1 HTTP/1.1";
        assert_eq!(code_of(line, "S1").as_deref(), Some("abc+d"));
        assert_eq!(code_of(line, "S2"), None);
        assert_eq!(code_of("GET /favicon.ico HTTP/1.1", "S1"), None);
        assert_eq!(code_of("POST /?code=a&state=S1 HTTP/1.1", "S1"), None);
        assert_eq!(code_of("GET /?state=S1 HTTP/1.1", "S1"), None);
    }

    #[test]
    fn the_page_carries_port_state_challenge_and_the_windows_theme() {
        let pkce = Pkce::new();
        let page = pkce.page(&Server::from("https://galaius.example"), 41234, Theme::Dark);
        assert!(page.starts_with("https://galaius.example/v1/auth/window?port=41234&state="));
        assert!(page.ends_with(&format!("&challenge={}&theme=dark&lang=fr", pkce.challenge())));
    }

    #[test]
    fn the_last_tab_is_drawn_in_the_windows_theme() {
        let tokens = Tokens::built_in();
        for theme in [Theme::Dark, Theme::Light] {
            let tab = page(DONE, theme);
            assert!(tab.contains(&format!("background:{}", tokens.text(theme, "surface", "page").unwrap())), "{tab}");
            assert!(tab.contains(&format!("data-theme={}", theme.name())) && !tab.contains("prefers-color-scheme"));
        }
    }
}
