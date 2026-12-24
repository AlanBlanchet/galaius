//! A computer: calls on threads of their own, files readable by their user alone, the sign-in through the system browser.

use std::io;
use std::path::PathBuf;
use std::sync::{LazyLock, OnceLock};
use std::time::{Duration, Instant};

use futures_channel::oneshot;
use futures_util::FutureExt;

use super::{Call, Pending, Platform, Reply, Store, Transport};
use crate::client::{config_dir, write_private, Error, Server, Session, CALL_LIMIT};
use crate::signin;
use crate::tokens::Theme;
use crate::words::Language;

/// The largest answer read.
const ANSWER_LIMIT: u64 = 64 << 20;

static AGENT: LazyLock<ureq::Agent> = LazyLock::new(|| ureq::Agent::config_builder().timeout_global(Some(CALL_LIMIT)).build().into());
static STARTED: OnceLock<Instant> = OnceLock::new();

#[derive(Debug, Clone, Copy)]
pub struct Native;

impl Default for Native {
    fn default() -> Self {
        STARTED.get_or_init(Instant::now);
        Self
    }
}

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

/// `work` on a thread of its own, its result awaited. Its thread ends with it, whether or not anyone still waits.
fn aside<T: Send + 'static>(work: impl FnOnce() -> Result<T, Error> + Send + 'static) -> Pending<Result<T, Error>> {
    let (done, answer) = oneshot::channel();
    std::thread::spawn(move || done.send(work()));
    async move { answer.await.unwrap_or_else(|_| Err(Error::Network("the call ended without an answer".into()))) }.boxed_local()
}

fn send(call: Call) -> Result<Reply, Error> {
    let mut request = ureq::http::Request::builder().uri(&call.url).method(if call.body.is_some() { "POST" } else { "GET" });
    for (name, value) in &call.headers {
        request = request.header(*name, value);
    }
    let request = request.body(call.body.unwrap_or_default()).map_err(|error| Error::Network(error.to_string()))?;
    let mut answer = AGENT.run(request)?;
    let cookies = answer.headers().get_all("set-cookie").iter().filter_map(|value| Some(value.to_str().ok()?.split(';').next()?.to_owned())).collect();
    Ok(Reply { body: answer.body_mut().with_config().limit(ANSWER_LIMIT).read_to_vec()?, cookies: Some(cookies) })
}

impl Transport for Native {
    fn call<T: Send + 'static>(&self, call: Call, read: impl FnOnce(Reply) -> Result<T, Error> + Send + 'static) -> Pending<Result<T, Error>> {
        aside(move || send(call).and_then(read))
    }
}

impl Store for Native {
    fn read(&self, key: &str) -> Option<Vec<u8>> {
        std::fs::read(path(key)?).ok()
    }

    fn write(&self, key: &str, bytes: &[u8]) -> io::Result<()> {
        write_private(&path(key).ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "no settings folder"))?, bytes)
    }

    fn remove(&self, key: &str) {
        let _ = path(key).map(std::fs::remove_file);
    }
}

/// Where a key lives: under galaius's settings folder.
fn path(key: &str) -> Option<PathBuf> {
    Some(config_dir()?.join(key))
}

impl Platform for Native {
    /// The one its first word names, else the one this computer signed in to, else the build's.
    fn server(&self) -> Server {
        // A `galaius:` link (the web app's « Open desktop app ») is no address: the app opens as from its menu.
        let named = std::env::args().nth(1).filter(|word| !word.starts_with("galaius:"));
        named.map(Server::from).or_else(Server::remembered).unwrap_or_else(Server::built_in)
    }

    fn setting(&self, name: &str) -> Option<String> {
        std::env::var(format!("GALAIUS_{}", name.to_uppercase())).ok()
    }

    fn since_start(&self) -> Duration {
        STARTED.get().map_or(Duration::ZERO, Instant::elapsed)
    }

    fn sign_in(&self, server: &Server, theme: Theme, shown: impl Fn(&str) + Send + 'static) -> Pending<Result<Session, Error>> {
        let server = server.clone();
        aside(move || {
            signin::sign_in(&server, theme, |url| {
                shown(url);
                signin::open_browser(url)
            })
        })
    }

    fn language(&self) -> Language {
        Language::system()
    }

    fn open(&self, url: &str) {
        let _ = signin::open_browser(url);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_status_becomes_signed_out_or_refused() {
        assert_eq!(Error::from(ureq::Error::StatusCode(401)), Error::SignedOut);
        assert_eq!(Error::from(ureq::Error::StatusCode(404)), Error::Refused(404));
    }
}
