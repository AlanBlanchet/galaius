//! A computer: calls on threads of their own, files readable by their user alone, the sign-in through the system browser.

use std::io;
use std::path::{Path, PathBuf};
use std::sync::{LazyLock, OnceLock};
use std::time::{Duration, Instant};

use futures_channel::oneshot;
use futures_util::FutureExt;

use super::{Call, Pending, Platform, Reply, Store, Transport};
use crate::client::{config_dir, write_private, Error, Server, Session, CALL_LIMIT};
use crate::{host, signin};
use crate::tokens::Theme;
use crate::words::Language;

/// The largest answer read.
const ANSWER_LIMIT: u64 = 64 << 20;

static AGENT: LazyLock<ureq::Agent> = LazyLock::new(|| ureq::Agent::config_builder().timeout_global(Some(CALL_LIMIT)).http_status_as_error(false).build().into());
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
            ureq::Error::StatusCode(status) => Self::refusal(status, &[]),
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
    let mut request = ureq::http::Request::builder().uri(&call.url).method(call.write.as_ref().map_or("GET", |(method, _)| method));
    for (name, value) in &call.headers {
        request = request.header(*name, value);
    }
    let request = request.body(call.write.map(|(_, bytes)| bytes).unwrap_or_default()).map_err(|error| Error::Network(error.to_string()))?;
    let mut answer = AGENT.run(request)?;
    let cookies = answer.headers().get_all("set-cookie").iter().filter_map(|value| Some(value.to_str().ok()?.split(';').next()?.to_owned())).collect();
    Ok(Reply { status: answer.status().as_u16(), body: answer.body_mut().with_config().limit(ANSWER_LIMIT).read_to_vec()?, cookies: Some(cookies) })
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

/// `name` in `folder`, numbered when a file of that name is there: his is never written over.
fn free_path(folder: &Path, name: &str) -> PathBuf {
    // A name from the server is one file's, never a way out of the folder.
    let name = Path::new(name).file_name().and_then(|name| name.to_str()).unwrap_or("file");
    let (stem, end) = name.rsplit_once('.').filter(|(stem, _)| !stem.is_empty()).map_or((name, String::new()), |(stem, end)| (stem, format!(".{end}")));
    (0..).map(|at| folder.join(if at == 0 { name.to_owned() } else { format!("{stem} ({at}){end}") })).find(|path| !path.exists()).expect("a free number")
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

    fn keeps_session(&self) -> bool {
        host::app().is_none()
    }

    fn sign_in(&self, server: &Server, theme: Theme, shown: impl Fn(&str) + Send + 'static) -> Pending<Result<Session, Error>> {
        let (here, server) = (*self, server.clone());
        // Opened by the app: the app signs him in, and the session it keeps is his.
        if let Some(app) = host::app() {
            let signed = app.sign_in();
            return async move { signed.await.and_then(|()| here.session(&server).ok_or(Error::SignedOut)) }.boxed_local();
        }
        aside(move || {
            signin::sign_in(&server, theme, |url| {
                shown(url);
                signin::open_browser(url)
            })
        })
    }

    fn hand(&self, name: &str, bytes: Vec<u8>) -> Result<(), Error> {
        let folder = dirs::download_dir().or_else(dirs::home_dir).ok_or_else(|| Error::Unreadable("no folder for downloads".into()))?;
        let path = free_path(&folder, name);
        std::fs::create_dir_all(&folder).and_then(|()| std::fs::write(&path, bytes)).map_err(|why| Error::Unreadable(why.to_string()))?;
        signin::open_browser(&path.to_string_lossy()).map_err(|why| Error::Unreadable(why.to_string()))
    }

    fn language(&self) -> Language {
        Language::system()
    }

    fn open(&self, url: &str) {
        // The platform's own page: the app has it, signed in.
        if let Some((app, place)) = host::app().zip(host::place_at(&self.server(), url)) {
            return app.say(&host::Said::Elsewhere { place });
        }
        let _ = signin::open_browser(url);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::client::Refusal;

    #[test]
    fn a_file_handed_over_never_leaves_the_folder_nor_writes_over_his() {
        let folder = std::env::temp_dir().join(format!("galaius-hand-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        assert_eq!(free_path(&folder, "../../etc/passwd"), folder.join("passwd"));
        std::fs::write(folder.join("Plan.pdf"), b"his").unwrap();
        assert_eq!(free_path(&folder, "Plan.pdf"), folder.join("Plan (1).pdf"));
        assert_eq!(free_path(&folder, ".."), folder.join("file"));
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn a_status_becomes_signed_out_or_refused() {
        assert_eq!(Error::refusal(401, b""), Error::SignedOut);
        assert_eq!(Error::refusal(404, b"{\"code\":\"not_found\"}"), Error::Refused(Refusal { code: "not_found".into(), ..404.into() }));
        assert_eq!(Error::refusal(409, br#"{"detail":{"code":"pc_refused","said":"This computer is full."}}"#), Error::Refused(Refusal { status: 409, code: "pc_refused".into(), said: Some("This computer is full.".into()) }));
    }
}
