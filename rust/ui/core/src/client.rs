//! The /v1 client a galaius UI reads through: one signed-in session, blocking calls (each UI runs them off its drawing
//! thread), every answer typed (`api`).

use std::fs;
use std::io;
use std::path::PathBuf;
use std::time::Duration;

use chrono::{DateTime, Utc};
use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};

use crate::api::{Bootstrap, Channel, Conversation, StreamPage, StreamWindow};

/// How long the server holds a stream read for news (s; it caps the hold at 25).
pub const HOLD_SECONDS: u32 = 25;
/// The newest lines a conversation opens on.
pub const FIRST_PAGE: u32 = 150;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Error {
    /// The session is over (or never was): sign in again.
    SignedOut,
    /// The server answered this status.
    Refused(u16),
    /// No answer (offline, timed out).
    Network(String),
    /// An answer this client cannot read.
    Unreadable(String),
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::SignedOut => f.write_str("signed out"),
            Self::Refused(status) => write!(f, "the server answered {status}"),
            Self::Network(why) => write!(f, "no answer from the server ({why})"),
            Self::Unreadable(why) => write!(f, "an answer this window cannot read ({why})"),
        }
    }
}

impl std::error::Error for Error {}

impl From<ureq::Error> for Error {
    fn from(error: ureq::Error) -> Self {
        match error {
            ureq::Error::StatusCode(401) => Self::SignedOut,
            ureq::Error::StatusCode(status) => Self::Refused(status),
            ureq::Error::Json(why) => Self::Unreadable(why.to_string()),
            other => Self::Network(other.to_string()),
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

    /// The host part, as a file name.
    pub fn file_name(&self) -> String {
        self.origin().split("://").nth(1).unwrap_or("server").replace([':', '/'], "_")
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
    /// Where this computer keeps the window's session of `server` (readable by its user alone).
    pub fn path(server: &Server) -> Option<PathBuf> {
        Some(config_dir()?.join("window").join(format!("{}.json", server.file_name())))
    }

    pub fn load(server: &Server) -> Option<Self> {
        let session: Self = serde_json::from_slice(&fs::read(Self::path(server)?).ok()?).ok()?;
        (session.expires_at > Utc::now()).then_some(session)
    }

    pub fn save(&self) -> io::Result<()> {
        let path = Self::path(&self.server).ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "no settings folder"))?;
        let folder = path.parent().expect("a file in a folder");
        fs::create_dir_all(folder)?;
        let mut options = fs::OpenOptions::new();
        options.write(true).create(true).truncate(true);
        #[cfg(unix)]
        std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
        let mut file = options.open(&path)?;
        // A file made before (or by another program) is narrowed too: the mode above only applies at creation.
        #[cfg(unix)]
        file.set_permissions(std::os::unix::fs::PermissionsExt::from_mode(0o600))?;
        io::Write::write_all(&mut file, &serde_json::to_vec(self).map_err(io::Error::other)?)
    }

    pub fn forget(server: &Server) {
        if let Some(path) = Self::path(server) {
            let _ = fs::remove_file(path);
        }
    }
}

#[derive(Debug, Deserialize)]
struct Renewal {
    csrf_token: String,
    session_expires_at: DateTime<Utc>,
}

/// The /v1 client of one session.
#[derive(Clone)]
pub struct Client {
    agent: ureq::Agent,
    session: Session,
}

impl Client {
    pub fn new(session: Session) -> Self {
        // A held stream read answers within `HOLD_SECONDS`; past that the line is gone.
        let agent = ureq::Agent::config_builder().timeout_global(Some(Duration::from_secs(u64::from(HOLD_SECONDS) + 15))).build().into();
        Self { agent, session }
    }

    pub fn session(&self) -> &Session {
        &self.session
    }

    fn url(&self, path: &str) -> String {
        format!("{}/v1{path}", self.session.server.as_str())
    }

    fn cookie(&self) -> String {
        format!("{}={}", self.session.cookie, self.session.token)
    }

    pub fn get<T: DeserializeOwned>(&self, path: &str) -> Result<T, Error> {
        let mut answer = self.agent.get(&self.url(path)).header("cookie", &self.cookie()).header("accept", "application/json").call()?;
        Ok(answer.body_mut().with_config().limit(64 << 20).read_json()?)
    }

    pub fn bootstrap(&self) -> Result<Bootstrap, Error> {
        self.get("/bootstrap")
    }

    /// His conversations, newest first, as his « Tous » list says them.
    pub fn conversations(&self, workspace: &str, limit: u32) -> Result<Vec<Conversation>, Error> {
        self.get(&format!("/workspaces/{}/project-conversations?limit={limit}", encode(workspace)))
    }

    /// A conversation's newest page, and the channel it is read on through.
    pub fn stream_page(&self, workspace: &str, run: &str) -> Result<StreamPage, Error> {
        self.get(&format!("/workspaces/{}/project-conversations/{}/events?page={FIRST_PAGE}", encode(workspace), encode(run)))
    }

    /// The lines past `cursor`, the server holding the read until there are some (or `HOLD_SECONDS`).
    pub fn stream_after(&self, workspace: &str, channel: &Channel, run: &str, cursor: i64, seen: Option<&str>) -> Result<StreamWindow, Error> {
        let mut query = format!("cursor={cursor}&wait={HOLD_SECONDS}");
        if let Some(seen) = seen.filter(|seen| !seen.is_empty()) {
            query += &format!("&seen={}", encode(seen));
        }
        let path = match channel {
            Channel::Pc(machine) => format!("/workspaces/{}/machines/{}/agents/{}/events?{query}", encode(workspace), encode(machine), encode(run)),
            Channel::Mirror => format!("/agent-runs/{}/events?{query}", encode(run)),
        };
        self.get(&path)
    }

    /// Its session traded for a successor before it ends (`POST /v1/auth/session/renew`), kept on disk.
    pub fn renew(&mut self) -> Result<(), Error> {
        let mut answer = self
            .agent
            .post(&self.url("/auth/session/renew"))
            .header("cookie", &self.cookie())
            .header("x-csrf-token", &self.session.csrf_token)
            .header("origin", self.session.server.origin())
            .send_empty()?;
        let token = answer
            .headers()
            .get_all("set-cookie")
            .iter()
            .filter_map(|value| value.to_str().ok())
            .find_map(|value| value.split(';').next()?.strip_prefix(&format!("{}=", self.session.cookie)).map(str::to_owned))
            .ok_or_else(|| Error::Unreadable("a renewal without its cookie".into()))?;
        let renewal: Renewal = answer.body_mut().read_json()?;
        self.session = Session { token, csrf_token: renewal.csrf_token, expires_at: renewal.session_expires_at, ..self.session.clone() };
        let _ = self.session.save();
        Ok(())
    }

    /// Renewed when it ends within the hour.
    pub fn renew_if_due(&mut self) -> Result<(), Error> {
        if self.session.expires_at - Utc::now() < chrono::Duration::hours(1) { self.renew() } else { Ok(()) }
    }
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
        assert_eq!((local.origin(), local.file_name().as_str()), ("http://127.0.0.1:8817", "127.0.0.1_8817"));
    }

    #[test]
    fn a_status_becomes_signed_out_or_refused() {
        assert_eq!(Error::from(ureq::Error::StatusCode(401)), Error::SignedOut);
        assert_eq!(Error::from(ureq::Error::StatusCode(404)), Error::Refused(404));
    }
}
