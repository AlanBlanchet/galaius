//! `mcp serve`: this computer's galaius MCP server for one runtime, in front of the Python one (`galaius.server.shared`).  It
//! answers each client's handshake and lists from the announcement the client's relay hands it, drives the client's own browser
//! session (`super::browser`), and connects it to the Python server, started if need be, at the first request that needs it.
//! Who calls is said by the client's hello.  The Python server checks it, given that hello word for word; a browser is opened
//! here only for a caller the same checks let have one (`galaius.mcp.own_browser`), and for nobody they cannot tell.

use std::collections::HashMap;
use std::ffi::OsString;
use std::fs::Permissions;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::io::{BufRead, BufReader, Write};
use std::net::Shutdown;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::sync::mpsc::{channel, Sender};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError, Weak};
use std::time::{Duration, Instant, SystemTime};

use serde::Deserialize;
use serde_json::Value;

use super::browser::own::{Asker, Opening, Own, Sessions, Shown};
use super::relay::{reading, say, Ahead, Endpoint, Event, Line, Relay, Side, HELLO};
use crate::resident::{json as read_json, Resident};
use crate::runtime::left_behind;

/// How long a new connection has to say who calls.
const HELLO_WITHIN: Duration = Duration::from_secs(10);
/// Asks which pages a run's own sessions show here, instead of a hello (`endpoint.SharedEndpoint.shown_beside`).
const SHOWN: &str = "galaius/shown";
/// Between two tries at finding where the active runtime listens.
const FOLLOW_EVERY: Duration = Duration::from_secs(60);
/// A connection's thread holds one relay and no deep call.
const STACK: usize = 256 << 10;

/// `mcp serve SERVER`: `SharedEndpoint.native_of`.
#[derive(Debug, Deserialize)]
pub struct McpServe {
    socket: String,
    /// The Python server behind this one.
    python: Endpoint,
    /// This server's runtime: a client of another one is told of the tools by the Python server, not by its own announcement.
    runtime: PathBuf,
    /// Prints the active runtime's endpoint once its server answers.
    follow: Vec<String>,
    /// Prints what a caller's own browser is opened with, if it may have one here; empty: none is driven here.
    #[serde(default)]
    browser: Vec<String>,
    /// The memory score of a process every run depends on (`Ceiling.keep_shared`); None: the one it was started with.
    score: Option<i32>,
}

/// `SharedServerSettings`, the fields that mean the same here.
#[derive(Debug, Clone, Copy)]
struct Waits {
    idle: Duration,
    outdated: Duration,
    tick: Duration,
}

impl Waits {
    fn read() -> Self {
        let seconds = |name: &str, default: f64| {
            let said = std::env::var(format!("GALAIUS_SHARED_MCP_{name}")).ok().and_then(|value| value.parse().ok());
            Duration::try_from_secs_f64(said.unwrap_or(default)).unwrap_or(Duration::MAX)
        };
        Self { idle: seconds("IDLE_SECONDS", 600.0), outdated: seconds("OUTDATED_SECONDS", 5.0), tick: seconds("TICK_SECONDS", 1.0) }
    }
}

/// What the connections share.
#[derive(Default)]
struct Shared {
    /// Each connection's events, by its number.
    clients: Mutex<HashMap<u64, Sender<Event>>>,
    /// The announcements held, one for all the clients told the same.
    announced: Mutex<HashMap<String, Weak<Ahead>>>,
    shown: Arc<Shown>,
    sessions: Arc<Sessions>,
}

/// The lock's value whatever became of its last holder: each write here is one insert or one removal.
pub fn held<T>(lock: &Mutex<T>) -> MutexGuard<'_, T> {
    lock.lock().unwrap_or_else(PoisonError::into_inner)
}

impl Shared {
    fn announcement(&self, said: &Value) -> Option<Arc<Ahead>> {
        let text = said.to_string();
        let mut announced = held(&self.announced);
        announced.retain(|_, ahead| ahead.strong_count() > 0);
        if let Some(ahead) = announced.get(&text).and_then(Weak::upgrade) {
            return Some(ahead);
        }
        let ahead = Arc::new(serde_json::from_str(&text).ok()?);
        announced.insert(text, Arc::downgrade(&ahead));
        Some(ahead)
    }
}

/// Whether the other end is this user's: said by the kernel, whoever could open the socket.
fn same_user(stream: &UnixStream) -> bool {
    rustix::net::sockopt::socket_peercred(stream).is_ok_and(|peer| peer.uid == rustix::process::getuid())
}

/// The name of a connection's own browser session, as the Python server mints one (`core._mint_session_name`): short, and no
/// other connection's.
fn session_name(number: u64) -> String {
    let mut hasher = DefaultHasher::new();
    (std::process::id(), SystemTime::now(), number).hash(&mut hasher);
    format!("caller-{:08x}", hasher.finish() as u32)
}

impl McpServe {
    /// One connection: its hello, then its relay until the client leaves.
    fn client(&self, stream: UnixStream, number: u64, shared: &Shared) -> std::io::Result<()> {
        stream.set_read_timeout(Some(HELLO_WITHIN))?;
        let mut from = BufReader::new(stream.try_clone()?);
        let mut raw = Vec::new();
        if from.read_until(b'\n', &mut raw)? == 0 {
            return Ok(()); // a look whether this server answers, not a client
        }
        stream.set_read_timeout(None)?;
        let hello = Line::parsed(&raw);
        if hello.method() == Some(SHOWN) {
            let run = hello.body().remove("params").and_then(|params| params["run"].as_str().map(str::to_owned)).unwrap_or_default();
            return writeln!(&stream, "{}", Value::from(shared.shown.of(&run)));
        }
        let Some(Value::Object(mut caller)) = hello.body().remove("params").filter(|_| hello.method() == Some(HELLO)) else {
            return Err(std::io::Error::other(format!("expected {HELLO}")));
        };
        let announced = caller.remove("ahead");
        let own = caller.get("runtime").and_then(Value::as_str).and_then(|runtime| Path::new(runtime).canonicalize().ok());
        let ahead = announced.filter(|_| own.is_some_and(|own| self.runtime.canonicalize().is_ok_and(|ours| ours == own)));
        let ahead = ahead.and_then(|said| shared.announcement(&said));
        let (events, heard) = channel();
        reading(from, events.clone(), Event::Client);
        held(&shared.clients).insert(number, events.clone());
        let own = ahead.as_deref().filter(|_| !self.browser.is_empty() && same_user(&stream)).map(|ahead| {
            let folder = Path::new(&self.socket).parent().unwrap_or(Path::new("/")).into();
            let opening = Opening {
                asks: self.browser.clone(),
                shown: shared.shown.clone(),
                sessions: shared.sessions.clone(),
                folder,
                python: self.python.socket.as_str().into(),
            };
            let asker = Asker { number, name: session_name(number), caller: caller.clone().into(), events: events.clone(), allowed: Mutex::default() };
            Own::new(asker, ahead, opening)
        });
        caller.insert("rests".to_owned(), true.into());
        if let Some(own) = &own {
            caller.insert("session".to_owned(), own.name().into());
        }
        let mut relay = Relay::new(Side::Server, stream, caller.into(), self.python.clone(), ahead, events);
        relay.own = own;
        relay.serve(&heard);
        Ok(())
    }

    /// Where the active runtime's clients connect, once its server answers.
    fn followed(&self) -> Option<Endpoint> {
        let [program, arguments @ ..] = self.follow.as_slice() else { return None };
        let said = Command::new(program).args(arguments).stdin(Stdio::null()).stderr(Stdio::inherit()).output().ok()?;
        serde_json::from_slice(&said.stdout).ok()
    }

    /// The listener, and its socket's file. Bound beside, then named in one step (as `SharedServer.listen`): another server's socket is
    /// replaced with no moment when a client finds none, nor two servers starting together each taking the other's.
    fn bound(&self) -> std::io::Result<(UnixListener, u64)> {
        self.python.private_folder()?;
        let beside = Path::new(&self.socket).with_file_name(format!(".{}", std::process::id())); // shorter than its name: a path has a length limit
        let _ = std::fs::remove_file(&beside);
        let listener = UnixListener::bind(&beside)?;
        std::fs::set_permissions(&beside, Permissions::from_mode(0o600))?;
        let bound = std::fs::metadata(&beside)?.ino();
        std::fs::rename(&beside, &self.socket)?;
        Ok((listener, bound))
    }

    fn listen(self: Arc<Self>) -> std::io::Result<()> {
        let (waits, shared) = (Waits::read(), Arc::new(Shared::default()));
        let (listener, bound) = self.bound()?;
        say(&format!("native MCP server listening on {}", self.socket));
        let (server, clients) = (self.clone(), shared.clone());
        std::thread::spawn(move || {
            for (number, stream) in (0u64..).zip(listener.incoming()) {
                let (server, clients) = (server.clone(), clients.clone());
                let Ok(stream) = stream else { continue };
                let serving = std::thread::Builder::new().stack_size(STACK).spawn(move || {
                    let left = stream.try_clone();
                    if let Err(error) = server.client(stream, number, &clients) {
                        say(&format!("a client connection ended: {error}"));
                    }
                    held(&clients.clients).remove(&number);
                    if let Ok(left) = left {
                        let _ = left.shutdown(Shutdown::Both); // its reader holds it open otherwise
                    }
                });
                if let Err(error) = serving {
                    say(&format!("a client could not be served: {error}"));
                }
            }
        });
        let (mut busy, mut asked, mut next) = (Instant::now(), None::<Instant>, None);
        loop {
            std::thread::sleep(waits.tick);
            let ours = std::fs::metadata(&self.socket).is_ok_and(|now| now.ino() == bound);
            let outdated = left_behind(&self.runtime);
            if held(&shared.clients).is_empty() {
                if busy.elapsed() > if outdated || !ours { waits.outdated } else { waits.idle } {
                    if ours {
                        let _ = std::fs::remove_file(&self.socket);
                    }
                    return Ok(());
                }
                continue;
            }
            busy = Instant::now();
            if !outdated {
                (asked, next) = (None, None);
                continue;
            }
            if next.is_none() && asked.is_none_or(|asked| asked.elapsed() > FOLLOW_EVERY) {
                next = self.followed();
                asked = Some(Instant::now());
            }
            if let Some(next) = &next {
                for client in held(&shared.clients).values() {
                    let _ = client.send(Event::Move(Endpoint::clone(next)));
                }
            }
        }
    }
}

impl Resident for McpServe {
    const CALL: [&'static str; 2] = ["mcp", "serve"];
    const TAKES: &'static str = "SERVER";

    fn read(words: &[OsString]) -> Result<Self, String> {
        let [server] = words else { return Err(Self::usage()) };
        read_json(server, "server")
    }

    fn run(self) -> ExitCode {
        if let Some(score) = self.score {
            let own = std::fs::read_to_string("/proc/self/oom_score_adj").ok().and_then(|own| own.trim().parse::<i32>().ok());
            if own.is_some_and(|own| own > score) {
                let _ = std::fs::write("/proc/self/oom_score_adj", score.to_string());
            }
        }
        match Arc::new(self).listen() {
            Ok(()) => ExitCode::SUCCESS,
            Err(error) => {
                say(&error.to_string());
                ExitCode::FAILURE
            }
        }
    }
}
