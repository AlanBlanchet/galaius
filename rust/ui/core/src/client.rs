//! The /v1 client a galaius UI reads through: one signed-in session, every question a type of its own (`Ask`, in `api`)
//! that names its path and its answer.

use std::fs;
use std::io;
use std::path::PathBuf;
use std::time::Duration;

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use chrono::{DateTime, Utc};
use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};

use crate::api::{Bootstrap, FirstPage, OldPage, StreamPage};
use crate::platform::{Call, Kept, Pending, Platform, Reply, Store};
use crate::state::Snapshot;
use crate::tokens::Theme;
use crate::words::Language;

/// How long the server holds a stream read for news (s; it caps the hold at 25).
pub const HOLD_SECONDS: u32 = 25;
/// The longest a call waits for its answer: a held read answers within `HOLD_SECONDS`; past that the line is gone.
pub const CALL_LIMIT: Duration = Duration::from_secs(HOLD_SECONDS as u64 + 15);
/// The newest lines a conversation opens on, and the lines of each older page read as he scrolls up.
pub const FIRST_PAGE: u32 = 150;
/// The rows of one list page (the server's most).
pub const LIST_PAGE: u32 = 200;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Error {
    /// The session is over (or never was): sign in again.
    SignedOut,
    /// The server said no.
    Refused(Refusal),
    /// No answer (offline, timed out).
    Network(String),
    /// An answer this client cannot read.
    Unreadable(String),
}

/// The server's no: its status, the name it gives the reason (« machine_offline »; empty: none), and the sentence it wrote
/// for him, when it wrote one.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Refusal {
    pub status: u16,
    pub code: String,
    pub said: Option<String>,
}

impl From<u16> for Refusal {
    fn from(status: u16) -> Self {
        Self { status, ..Self::default() }
    }
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::SignedOut => f.write_str("signed out"),
            Self::Refused(Refusal { status, code, said }) => write!(f, "the server answered {status} {code} {}", said.as_deref().unwrap_or_default()),
            Self::Network(why) => write!(f, "no answer from the server ({why})"),
            Self::Unreadable(why) => write!(f, "an answer this window cannot read ({why})"),
        }
    }
}

impl std::error::Error for Error {}

impl Error {
    /// What the server answered instead: its status, its `code`, and its sentence for him (`said`, else `message`), each
    /// where the answer says it (at its top, or under `detail`).
    pub fn refusal(status: u16, body: &[u8]) -> Self {
        let answer: serde_json::Value = serde_json::from_slice(body).unwrap_or_default();
        let word = |names: &[&str]| {
            let found = [&answer, &answer["detail"]].into_iter().flat_map(|from| names.iter().map(move |name| &from[*name]));
            found.filter_map(|word| word.as_str()).find(|word| !word.trim().is_empty()).map(str::to_owned)
        };
        match status {
            401 => Self::SignedOut,
            status => Self::Refused(Refusal { status, code: word(&["code"]).unwrap_or_default(), said: word(&["said", "message"]) }),
        }
    }

    /// The status the server answered.
    pub fn status(&self) -> Option<u16> {
        match self {
            Self::Refused(refusal) => Some(refusal.status),
            Self::SignedOut => Some(401),
            Self::Network(_) | Self::Unreadable(_) => None,
        }
    }
}

/// A server address as written (`https://host`, `http://127.0.0.1:8817`), without its trailing slash.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Server(String);

impl Server {
    pub fn as_str(&self) -> &str {
        &self.0
    }

    /// `scheme://host[:port]`: what the server checks a write's `Origin` against.
    pub fn origin(&self) -> &str {
        let after_scheme = self.0.find("://").map_or(0, |at| at + 3);
        self.0[after_scheme..].find('/').map_or(&self.0, |end| &self.0[..after_scheme + end])
    }

    /// The page at `place`: an address of its own, or one of this server's (`/x`, `#x`).
    pub fn page(&self, place: &str) -> String {
        match place.chars().next() {
            Some('/') => format!("{}{place}", self.origin()),
            Some('#') => format!("{}/{place}", self.0),
            _ => place.to_owned(),
        }
    }

    /// The host part, as a file name.
    pub fn file_name(&self) -> String {
        self.origin().split("://").nth(1).unwrap_or("server").replace([':', '/'], "_")
    }

    /// The server a computer opens when it was never signed in to one: the build's `GALAIUS_ADDRESS`, else the public one.
    pub fn built_in() -> Self {
        Self::from(option_env!("GALAIUS_ADDRESS").unwrap_or("https://galaius.ai"))
    }

    /// The server this computer signed in to (`galaius login`, its installer), else None.
    pub fn remembered() -> Option<Self> {
        let written = fs::read_to_string(config_dir()?.join("login-server")).ok()?;
        written.lines().next().map(Self::from).filter(|server| !server.0.is_empty())
    }
}

impl<T: AsRef<str>> From<T> for Server {
    fn from(address: T) -> Self {
        Self(address.as_ref().trim().trim_end_matches('/').to_owned())
    }
}

/// galaius's own settings folder (`~/.config/galaius` on Linux), shared with the CLI.
pub fn config_dir() -> Option<PathBuf> {
    Some(dirs::config_dir()?.join("galaius"))
}

/// A session of his on `server`: what every request carries back (`cookie`=`token`), and what its renewal needs.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Session {
    pub server: Server,
    pub cookie: String,
    pub token: String,
    pub csrf_token: String,
    pub expires_at: DateTime<Utc>,
}

impl Session {
    /// The session of a page `server` served: its cookie stays with the browser, the rest comes with the first read.
    pub fn of_page(server: &Server) -> Self {
        Self { server: server.clone(), cookie: String::new(), token: String::new(), csrf_token: String::new(), expires_at: DateTime::<Utc>::MAX_UTC }
    }

    pub fn lives(&self) -> bool {
        self.expires_at > Utc::now()
    }

    /// The session gone, and what the window showed with it: the next person signing in sees none of it.
    pub fn end(store: &impl Store, server: &Server) {
        Self::forget(store, server);
        Snapshot::forget(store, server);
    }
}

impl Kept for Session {
    const SUFFIX: &'static str = ".json";
}

/// `bytes` as the file at `path`, readable by its user alone, whole or not at all (written beside it, then renamed).
pub fn write_private(path: &std::path::Path, bytes: &[u8]) -> io::Result<()> {
    let folder = path.parent().ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "no folder"))?;
    fs::create_dir_all(folder)?;
    let staged = folder.join(format!(".{}.{}", path.file_name().and_then(|name| name.to_str()).unwrap_or("file"), std::process::id()));
    let mut options = fs::OpenOptions::new();
    options.write(true).create(true).truncate(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    let mut file = options.open(&staged)?;
    // A file made before (or by another program) is narrowed too: the mode above only applies at creation.
    #[cfg(unix)]
    file.set_permissions(std::os::unix::fs::PermissionsExt::from_mode(0o600))?;
    io::Write::write_all(&mut file, bytes)?;
    fs::rename(staged, path)
}

#[derive(Debug, Deserialize)]
struct Renewal {
    csrf_token: String,
    session_expires_at: DateTime<Utc>,
}

/// What a write carries.
#[derive(Debug, Clone, PartialEq)]
pub enum Body {
    /// Posted.
    Json(serde_json::Value),
    /// Put: it takes the place of what was there.
    Put(serde_json::Value),
    /// A file's own bytes, put as they are.
    File(Vec<u8>),
    /// Posted with nothing to say.
    Empty,
}

impl Body {
    /// Its method, its type, its bytes.
    fn sent(self) -> (&'static str, Option<&'static str>, Vec<u8>) {
        match self {
            Self::Json(value) => ("POST", Some("application/json"), value.to_string().into_bytes()),
            Self::Put(value) => ("PUT", Some("application/json"), value.to_string().into_bytes()),
            Self::File(bytes) => ("PUT", Some("application/octet-stream"), bytes),
            Self::Empty => ("POST", None, Vec::new()),
        }
    }
}

/// One question to the server: where it is asked, and the type of its answer. A read by default; one with a `body` is a
/// write.
pub trait Ask {
    type Answer: DeserializeOwned + Send + 'static;

    /// Its address under `/v1`.
    fn path(&self) -> String;

    fn body(&self) -> Option<Body> {
        None
    }

    /// What makes a write tried again the same write, never a second one.
    fn key(&self) -> Option<&str> {
        None
    }

    /// Its answer read from the reply.
    fn read(reply: Reply) -> Result<Self::Answer, Error> {
        reply.json()
    }
}

/// The /v1 client of one session, on the platform it is asked from.
#[derive(Clone)]
pub struct Client<P> {
    platform: P,
    session: Session,
    /// What the server words its answers in.
    language: Language,
}

impl<P: Platform> Client<P> {
    /// Signed in: the session kept from an earlier start, else (or when `again`) a new one, and what the server says of its
    /// person.
    pub async fn enter(platform: P, server: Server, theme: Theme, again: bool, shown: impl Fn(&str) + Send + 'static) -> Result<(Self, Bootstrap), Error> {
        if again {
            Session::end(&platform, &server);
        }
        if let Some(session) = platform.session(&server) {
            let mut client = Self { language: platform.language(), platform: platform.clone(), session };
            match client.open().await {
                Err(Error::SignedOut) => Session::end(&platform, &server),
                opened => return opened.map(|bootstrap| (client, bootstrap)),
            }
        }
        let session = platform.sign_in(&server, theme, shown).await?;
        let mut client = Self { language: platform.language(), platform, session };
        let bootstrap = client.open().await?;
        Ok((client, bootstrap))
    }

    /// Who signed in, their session renewed when it ends within the hour.
    async fn open(&mut self) -> Result<Bootstrap, Error> {
        let bootstrap = self.ask(crate::api::Boot).await?;
        self.session.csrf_token.clone_from(&bootstrap.csrf_token);
        self.session.expires_at = bootstrap.session_expires_at;
        self.language = bootstrap.account.locale.as_deref().map_or(self.language, Language::of);
        if self.session.expires_at - Utc::now() < chrono::Duration::hours(1) {
            self.renew().await?;
        }
        Ok(bootstrap)
    }

    /// `ask`'s answer; asked now, whenever it is awaited.
    pub fn ask<A: Ask + 'static>(&self, ask: A) -> Pending<Result<A::Answer, Error>> {
        self.platform.call(self.call(&ask.path(), ask.body(), ask.key()), |reply| A::read(reply.taken()?))
    }

    fn call(&self, path: &str, body: Option<Body>, key: Option<&str>) -> Call {
        let session = &self.session;
        let mut headers = vec![("accept", "application/json".to_owned()), ("accept-language", self.language.tag().to_owned()), ("cookie", format!("{}={}", session.cookie, session.token))];
        let write = body.map(Body::sent);
        if let Some((_, kind, _)) = &write {
            headers.extend([("x-csrf-token", session.csrf_token.clone()), ("origin", session.server.origin().to_owned())]);
            headers.extend(kind.map(|kind| ("content-type", kind.to_owned())));
        }
        headers.extend(key.map(|key| ("idempotency-key", key.to_owned())));
        Call { url: format!("{}/v1{path}", session.server.as_str()), headers, write: write.map(|(method, _, bytes)| (method, bytes)) }
    }

    /// A conversation's newest page, and the channel it is read on through. The by-id read finds a PC run only while its
    /// PC still lists it (or the server keeps a copy); an older one is read on its PC's own route, as the platform's page
    /// reads it (visual-critic 7595fe80: 8 of 17 older conversations opened empty on that 404).
    pub async fn first_page(self, workspace: String, run: String, machine: Option<String>) -> Result<StreamPage, Error> {
        match (self.ask(FirstPage { workspace: workspace.clone(), run: run.clone() }).await, machine) {
            (Err(error), Some(machine)) if error.status() == Some(404) => {
                let events = self.ask(OldPage { workspace, machine: machine.clone(), run }).await?;
                Ok(StreamPage { machine_id: Some(machine), events })
            }
            (read, _) => read,
        }
    }

    /// Its session traded for a successor before it ends (`POST /v1/auth/session/renew`), kept for the next start.
    async fn renew(&mut self) -> Result<(), Error> {
        let (renewal, cookies) = self.platform.call(self.call("/auth/session/renew", Some(Body::Empty), None), |reply| reply.taken().and_then(|reply| Ok((reply.json::<Renewal>()?, reply.cookies)))).await?;
        if let Some(cookies) = cookies {
            let named = format!("{}=", self.session.cookie);
            self.session.token = cookies.iter().find_map(|cookie| cookie.strip_prefix(&named)).ok_or_else(|| Error::Unreadable("a renewal without its cookie".into()))?.to_owned();
        }
        (self.session.csrf_token, self.session.expires_at) = (renewal.csrf_token, renewal.session_expires_at);
        let _ = self.session.save(&self.platform, &self.session.server);
        Ok(())
    }
}

/// `bytes` random bytes as base64url: a sign-in's secrets, a message's idempotency key.
pub fn random(bytes: usize) -> String {
    let mut buffer = vec![0u8; bytes];
    getrandom::fill(&mut buffer).expect("the system's random source");
    URL_SAFE_NO_PAD.encode(buffer)
}

/// A random identifier in the shape servers call a UUID (version 4).
pub fn uuid() -> String {
    let mut bytes = [0u8; 16];
    getrandom::fill(&mut bytes).expect("the system's random source");
    (bytes[6], bytes[8]) = (bytes[6] & 0x0f | 0x40, bytes[8] & 0x3f | 0x80);
    let hex: String = bytes.iter().map(|byte| format!("{byte:02x}")).collect();
    [&hex[..8], &hex[8..12], &hex[12..16], &hex[16..20], &hex[20..]].join("-")
}

pub(crate) fn encode(value: &str) -> String {
    form_urlencoded::byte_serialize(value.as_bytes()).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_server_says_its_origin_and_file_name() {
        let public = Server::from("https://galaius.example/plateform/");
        assert_eq!((public.as_str(), public.origin(), public.file_name().as_str()), ("https://galaius.example/plateform", "https://galaius.example", "galaius.example"));
        let local = Server::from("http://127.0.0.1:8817");
        assert_eq!(["/x?y", "#connectors/z", "https://example.com/a"].map(|place| public.page(place)), ["https://galaius.example/x?y", "https://galaius.example/plateform/#connectors/z", "https://example.com/a"]);
        assert_eq!((local.origin(), local.file_name().as_str()), ("http://127.0.0.1:8817", "127.0.0.1_8817"));
    }
}
