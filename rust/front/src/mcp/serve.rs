//! `mcp serve`: this computer's galaius MCP server for one runtime, in front of the Python one (`galaius.server.shared`).  It
//! answers each client's handshake and lists from the announcement the client's relay hands it, and connects it to the Python
//! server, started if need be, at the first request that needs it.  Who calls is said by the client's hello and checked by
//! the Python server, which gets that hello word for word: nothing here decides what a caller may do.

use std::collections::HashMap;
use std::ffi::OsString;
use std::fs::Permissions;
use std::io::{BufRead, BufReader};
use std::net::Shutdown;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::sync::mpsc::{channel, Sender};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError, Weak};
use std::time::{Duration, Instant};

use serde::Deserialize;
use serde_json::Value;

use super::relay::{reading, say, Ahead, Endpoint, Event, Line, Relay, Side, HELLO};
use crate::resident::{json as read_json, Resident};
use crate::runtime::left_behind;

/// How long a new connection has to say who calls.
const HELLO_WITHIN: Duration = Duration::from_secs(10);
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
}

/// The lock's value whatever became of its last holder: each write here is one insert or one removal.
fn held<T>(lock: &Mutex<T>) -> MutexGuard<'_, T> {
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
        let Some(Value::Object(mut caller)) = hello.body().remove("params").filter(|_| hello.method() == Some(HELLO)) else {
            return Err(std::io::Error::other(format!("expected {HELLO}")));
        };
        let announced = caller.remove("ahead");
        let own = caller.get("runtime").and_then(Value::as_str).and_then(|runtime| Path::new(runtime).canonicalize().ok());
        let ahead = announced.filter(|_| own.is_some_and(|own| self.runtime.canonicalize().is_ok_and(|ours| ours == own)));
        let ahead = ahead.and_then(|said| shared.announcement(&said));
        caller.insert("rests".to_owned(), true.into());
        let (events, heard) = channel();
        reading(from, events.clone(), Event::Client);
        held(&shared.clients).insert(number, events.clone());
        Relay::new(Side::Server, stream, caller.into(), self.python.clone(), ahead, events).serve(&heard);
        Ok(())
    }

    /// Where the active runtime's clients connect, once its server answers.
    fn followed(&self) -> Option<Endpoint> {
        let [program, arguments @ ..] = self.follow.as_slice() else { return None };
        let said = Command::new(program).args(arguments).stdin(Stdio::null()).stderr(Stdio::inherit()).output().ok()?;
        serde_json::from_slice(&said.stdout).ok()
    }

    fn listen(self: Arc<Self>) -> std::io::Result<()> {
        let (waits, shared) = (Waits::read(), Arc::new(Shared::default()));
        self.python.private_folder()?;
        let _ = std::fs::remove_file(&self.socket);
        let listener = UnixListener::bind(&self.socket)?;
        std::fs::set_permissions(&self.socket, Permissions::from_mode(0o600))?;
        let bound = std::fs::metadata(&self.socket)?.ino();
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
