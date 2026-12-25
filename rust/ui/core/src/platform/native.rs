//! A computer: every call on one line to its server, files readable by their user alone, the sign-in through the system browser.

use std::io;
use std::path::{Path, PathBuf};
use std::sync::{LazyLock, OnceLock};
use std::time::{Duration, Instant, SystemTime};

use futures_channel::oneshot;
use futures_util::FutureExt;

use super::{Call, Pending, Platform, Reply, Store, Transport};
use crate::client::{config_dir, write_private, Error, Server, Session, CALL_LIMIT};
use crate::{host, signin};
use crate::tokens::Theme;
use crate::words::Language;

/// The largest answer read.
const ANSWER_LIMIT: usize = 64 << 20;
/// How long a connection may take to stand.
const CONNECT_LIMIT: Duration = Duration::from_secs(20);
/// The bytes on their way at once, to one answer and to all: on a far server the smaller default holds an answer back.
const WINDOW: u32 = 4 << 20;
/// A silent line is asked whether it still stands this often, and is given up after `GONE`: a computer that slept, or
/// changed network, reads on a new one.
const PULSE: Duration = Duration::from_secs(15);
const GONE: Duration = Duration::from_secs(20);

static STARTED: OnceLock<Instant> = OnceLock::new();

/// The line to the server. One connection carries every call (HTTP/2) and stays open: on a slow line each new one costs
/// three round trips before its first byte.
struct Line {
    calls: reqwest::Client,
    runtime: tokio::runtime::Runtime,
}

static LINE: LazyLock<Line> = LazyLock::new(|| Line {
    calls: reqwest::Client::builder()
        .timeout(CALL_LIMIT)
        .connect_timeout(CONNECT_LIMIT)
        .pool_idle_timeout(None)
        .http2_initial_stream_window_size(WINDOW)
        .http2_initial_connection_window_size(WINDOW)
        .http2_keep_alive_interval(PULSE)
        .http2_keep_alive_timeout(GONE)
        .http2_keep_alive_while_idle(true)
        .build()
        .expect("the program's own certificates"),
    runtime: tokio::runtime::Builder::new_multi_thread().worker_threads(2).thread_name("calls").enable_all().build().expect("threads for the calls"),
});

#[derive(Debug, Clone, Copy)]
pub struct Native;

impl Default for Native {
    fn default() -> Self {
        STARTED.get_or_init(Instant::now);
        Self
    }
}

impl From<reqwest::Error> for Error {
    fn from(error: reqwest::Error) -> Self {
        // The cause is under the call's own words (« error sending request »).
        let mut why: &dyn std::error::Error = &error;
        while let Some(under) = why.source() {
            why = under;
        }
        Self::Network(why.to_string())
    }
}

/// `work` on a thread of its own, its result awaited. Its thread ends with it, whether or not anyone still waits.
fn aside<T: Send + 'static>(work: impl FnOnce() -> Result<T, Error> + Send + 'static) -> Pending<Result<T, Error>> {
    let (done, answer) = oneshot::channel();
    std::thread::spawn(move || done.send(work()));
    ended(answer)
}

fn ended<T: Send + 'static>(answer: oneshot::Receiver<Result<T, Error>>) -> Pending<Result<T, Error>> {
    async move { answer.await.unwrap_or_else(|_| Err(Error::Network("the call ended without an answer".into()))) }.boxed_local()
}

async fn send(call: Call) -> Result<Reply, Error> {
    let method = call.write.as_ref().map_or("GET", |(method, _)| method);
    let mut request = LINE.calls.request(reqwest::Method::from_bytes(method.as_bytes()).map_err(|why| Error::Network(why.to_string()))?, &call.url);
    for (name, value) in call.headers {
        request = request.header(name, value);
    }
    if let Some((_, bytes)) = call.write {
        request = request.body(bytes);
    }
    let mut answer = request.send().await?;
    let said = |name: &str| answer.headers().get_all(name).iter().filter_map(|value| Some(value.to_str().ok()?.to_owned())).collect::<Vec<_>>();
    let cookies = said("set-cookie").iter().filter_map(|value| Some(value.split(';').next()?.to_owned())).collect();
    let (status, version) = (answer.status().as_u16(), said("etag").pop());
    let mut body = Vec::new();
    while let Some(part) = answer.chunk().await? {
        if body.len() + part.len() > ANSWER_LIMIT {
            return Err(Error::Unreadable("an answer past the largest one read".into()));
        }
        body.extend_from_slice(&part);
    }
    Ok(Reply { status, body, cookies: Some(cookies), version })
}

/// The same awaited on this thread: what is asked beside the drawing.
pub fn send_now(call: Call) -> Result<Reply, Error> {
    LINE.runtime.block_on(send(call))
}

/// A read nobody waits for any more: it ends, and leaves the line to the others.
struct Awaited(tokio::task::AbortHandle);

impl Drop for Awaited {
    fn drop(&mut self) {
        self.0.abort();
    }
}

/// `folder` there, and open to its user alone: the names in it are his too.
fn his_alone(folder: &std::path::Path) -> io::Result<()> {
    std::fs::create_dir_all(folder)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if std::fs::metadata(folder)?.permissions().mode() & 0o077 != 0 {
            std::fs::set_permissions(folder, PermissionsExt::from_mode(0o700))?;
        }
    }
    Ok(())
}

impl Transport for Native {
    fn call<T: Send + 'static>(&self, call: Call, read: impl FnOnce(Reply) -> Result<T, Error> + Send + 'static) -> Pending<Result<T, Error>> {
        let (done, answer) = oneshot::channel();
        // A write goes on to its end.
        let reads = call.write.is_none();
        let going = LINE.runtime.spawn(async move { drop(done.send(send(call).await.and_then(read))) });
        let awaited = reads.then(|| Awaited(going.abort_handle()));
        async move {
            let answer = ended(answer).await;
            drop(awaited);
            answer
        }
        .boxed_local()
    }
}

impl Store for Native {
    fn read(&self, key: &str) -> Option<Vec<u8>> {
        std::fs::read(path(key)?).ok()
    }

    fn write(&self, key: &str, bytes: &[u8]) -> io::Result<()> {
        let path = path(key).ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "no settings folder"))?;
        path.parent().map_or(Ok(()), his_alone)?;
        write_private(&path, bytes)
    }

    fn remove(&self, key: &str) {
        let _ = path(key).map(std::fs::remove_file);
    }

    fn clear(&self, folder: &str, older: Duration) {
        let Some(files) = path(folder).and_then(|folder| std::fs::read_dir(folder).ok()) else { return };
        let now = SystemTime::now();
        for file in files.flatten() {
            let age = file.metadata().and_then(|about| about.modified()).ok().and_then(|at| now.duration_since(at).ok()).unwrap_or_default();
            if age >= older {
                let _ = std::fs::remove_file(file.path());
            }
        }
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

    #[cfg(unix)]
    #[test]
    fn what_is_kept_is_in_a_folder_of_his_alone() {
        use std::os::unix::fs::PermissionsExt;
        let folder = std::env::temp_dir().join(format!("galaius-alone-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        std::fs::set_permissions(&folder, PermissionsExt::from_mode(0o775)).unwrap();
        for folder in [folder.clone(), folder.join("a.kept")] {
            his_alone(&folder).unwrap();
            assert_eq!(std::fs::metadata(&folder).unwrap().permissions().mode() & 0o777, 0o700);
        }
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn a_status_becomes_signed_out_or_refused() {
        assert_eq!(Error::refusal(401, b""), Error::SignedOut);
        assert_eq!(Error::refusal(404, b"{\"code\":\"not_found\"}"), Error::Refused(Refusal { code: "not_found".into(), ..404.into() }));
        assert_eq!(Error::refusal(409, br#"{"detail":{"code":"pc_refused","said":"This computer is full."}}"#), Error::Refused(Refusal { status: 409, code: "pc_refused".into(), said: Some("This computer is full.".into()) }));
    }
}
