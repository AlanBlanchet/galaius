//! The window signs in through the browser (RFC 8252): it listens on a loopback port, opens the server's consent page in
//! the system browser, receives a one-time code on that port, and trades it with its PKCE verifier (RFC 7636, S256) for a
//! session of the person who allowed it. The code crosses the browser in a form's body, never in an address (`comeback`).

use std::io::Write;
use std::net::TcpStream;
use std::sync::mpsc;
use std::time::{Duration, Instant};

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use sha2::{Digest, Sha256};

use crate::api::WindowSession;
pub use crate::client::random;
use crate::client::{Error, Server, Session};
use crate::comeback::Door;
use crate::platform::{send_now, Call, Here, Platform};
use crate::tokens::{Theme, Tokens};
use crate::words::Language;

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

    /// The page the browser opens; `theme` and `language`: the window's, so its consent card is drawn as the window is; the installed
    /// desktop app says so (`app=desktop`): the browser that allows it then offers « Open desktop app ». `takes=form`: the port takes the code
    /// in a form.
    pub fn page(&self, server: &Server, port: u16, theme: Theme, language: Language) -> String {
        let app = if installed_app() { "&app=desktop" } else { "" };
        format!("{}/v1/auth/window?port={port}&state={}&challenge={}&takes=form&theme={}&lang={}{app}", server.as_str(), self.state, self.challenge(), theme.name(), language.tag())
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

/// The tab's last words, in the window's theme and tokens: a dark window is never followed by a white tab, nor a light one
/// by a black tab.
pub(crate) fn page(words: &str, theme: Theme) -> String {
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

pub(crate) fn answer(stream: &mut TcpStream, status: &str, body: &str) {
    let _ = write!(stream, "HTTP/1.1 {status}\r\ncontent-type: text/html; charset=utf-8\r\ncache-control: no-store\r\ncontent-length: {}\r\nconnection: close\r\n\r\n{body}", body.len());
}

/// The whole sign-in: `open` shows the page (the system browser), drawn in the window's `theme`; the session is saved for
/// the next start.
pub fn sign_in(server: &Server, theme: Theme, open: impl FnOnce(&str) -> std::io::Result<()>) -> Result<Session, Error> {
    let (pkce, language) = (Pkce::new(), Here::default().language());
    let door = Door::of_sign_in(&pkce.state).map_err(|error| Error::Network(error.to_string()))?;
    open(&pkce.page(server, door.at().port, theme, language)).map_err(|error| Error::Network(format!("the browser did not open: {error}")))?;
    let (tell, came) = mpsc::channel();
    let _waiting = door.wait(theme, language, move |answer| drop(tell.send(answer)));
    let answer = came.recv().map_err(|_| Error::Network("the browser never came back".into()))?;
    let (code, _) = answer.gave.map_err(|_| Error::Network("the browser brought no code".into()))?;
    let granted = exchange(server, &code, &pkce.verifier)?;
    let session = Session { server: server.clone(), cookie: granted.cookie, token: granted.token, csrf_token: granted.csrf_token, expires_at: granted.session_expires_at };
    session.begin(&Here::default(), server);
    Ok(session)
}

fn exchange(server: &Server, code: &str, verifier: &str) -> Result<WindowSession, Error> {
    let body = format!("{{\"code\":{},\"verifier\":{}}}", serde_json::Value::from(code), serde_json::Value::from(verifier));
    let url = format!("{}/v1/auth/window/token", server.as_str());
    send_now(Call { url, headers: vec![("content-type", "application/json".into())], write: Some(("POST", body.into_bytes())) })?.taken()?.json()
}

/// How long the system's opener is waited for: one still there is the browser itself, started by this very opening.
const HANDS_OVER: Duration = Duration::from_secs(8);

/// `url` as Windows' opener takes it whole: it reads a comma as the end of a word. In a web address its code says the same; in a
/// mail one a comma stands between two people, and stays.
fn for_explorer(url: &str) -> String {
    if url.starts_with("http") { url.replace(',', "%2C") } else { url.to_owned() }
}

/// The system's opener, started on `url`.
fn opener(url: &str) -> std::io::Result<std::process::Child> {
    let program = if cfg!(target_os = "macos") { "open" } else if cfg!(windows) { "explorer" } else { "xdg-open" };
    let url = if cfg!(windows) { for_explorer(url) } else { url.to_owned() };
    std::process::Command::new(program).arg(url).stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null()).spawn()
}

/// The system browser on `url`. Its opener is waited for aside: an ended one nobody waits for stays in the system's list.
pub fn open_browser(url: &str) -> std::io::Result<()> {
    let opener = opener(url)?;
    std::thread::spawn(move || ends(opener));
    Ok(())
}

/// The same, and whether it opened, as the opener says it: waited for here, never on a window's own thread.
pub fn browser_opened(url: &str) -> bool {
    let Ok(mut opener) = opener(url) else { return false };
    let limit = Instant::now() + HANDS_OVER;
    loop {
        match opener.try_wait() {
            // Windows' own opener ends on 1 whatever it did.
            Ok(Some(how)) => return cfg!(windows) || how.success(),
            Ok(None) if Instant::now() < limit => std::thread::sleep(Duration::from_millis(20)),
            Ok(None) => {
                std::thread::spawn(move || ends(opener));
                return true;
            }
            Err(_) => return false,
        }
    }
}

fn ends(mut opener: std::process::Child) {
    let _ = opener.wait();
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn windows_opener_takes_a_web_address_whole() {
        assert_eq!(for_explorer("https://a.example/o?scope=x,y&to=/select,/root"), "https://a.example/o?scope=x%2Cy&to=/select%2C/root");
        assert_eq!(for_explorer("https://a.example/o?scope=x%2Cy"), "https://a.example/o?scope=x%2Cy");
        assert_eq!(for_explorer("mailto:one@a.example,two@a.example"), "mailto:one@a.example,two@a.example");
    }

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
    fn the_page_carries_port_state_challenge_and_the_windows_theme() {
        let pkce = Pkce::new();
        let page = pkce.page(&Server::from("https://galaius.example"), 41234, Theme::Dark, Language::English);
        assert!(page.starts_with("https://galaius.example/v1/auth/window?port=41234&state="));
        assert!(page.ends_with(&format!("&challenge={}&takes=form&theme=dark&lang=en", pkce.challenge())));
    }

    #[test]
    fn the_last_tab_is_drawn_in_the_windows_theme() {
        let tokens = Tokens::built_in();
        for theme in [Theme::Dark, Theme::Light] {
            let tab = page("Go back", theme);
            assert!(tab.contains(&format!("background:{}", tokens.text(theme, "surface", "page").unwrap())), "{tab}");
            assert!(tab.contains(&format!("data-theme={}", theme.name())) && !tab.contains("prefers-color-scheme"));
        }
    }
}
