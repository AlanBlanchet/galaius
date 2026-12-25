//! One MCP client's side of this computer's galaius MCP server (`galaius.mcp_relay` says the protocol).  It keeps the
//! client's session for as long as the client lives, across servers, and answers it from the announcement while none serves.
//! `mcp relay` is one client's own process: a server is woken as it connects.  Within `mcp serve` (`super::serve`) the Python
//! server is woken by the first request the announcement does not answer, and left once it says it holds nothing of the client's.

use std::collections::{BTreeMap, HashSet};
use std::ffi::OsString;
use std::fs::File;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::io::{self, BufRead, BufReader, Write};
use std::net::Shutdown;
use std::os::unix::fs::{DirBuilderExt, MetadataExt};
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::process::{Child, Command, ExitCode, Stdio};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::Arc;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::value::RawValue;
use serde_json::{json, Map, Value};

use super::browser::own::{Own, Taken, Told, TAKEN};
use crate::process::leading;
use crate::resident::{json as read_json, Resident};

pub const HELLO: &str = "galaius/hello";
/// This connection moves to the endpoint in its params.
const SWITCH: &str = "galaius/switch";
/// This connection held nothing for a while: it ends, and another is asked for when something needs one.
const REST: &str = "galaius/rest";
/// How long a starting server has to listen.
const START: Duration = Duration::from_secs(60);
/// Connections lost within `CRASH_WINDOW` that end the relay.
const CRASH_LIMIT: usize = 3;
const CRASH_WINDOW: Duration = Duration::from_secs(600);

/// `mcp_relay.Endpoint`: where a runtime's server listens and how it is started.
#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct Endpoint {
    pub socket: String,
    start: Vec<String>,
    log: String,
    ahead: Option<String>,
    /// The variables a server it starts keeps, a trailing `*` naming a prefix; an older server names none.
    #[serde(default)]
    keeps: Vec<String>,
    /// Its server is the native one (`super::serve`), which answers a client from the announcement its hello carries.
    #[serde(default)]
    native: bool,
    /// The Python server a native one stands in front of: a client goes on there once the native one broke off or did not answer.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    behind: Option<Box<Endpoint>>,
}

/// `folder` is this user's own, mode 0700, not a link: another user's could listen in its place and read every caller's
/// environment.
pub fn private(folder: &Path) -> io::Result<()> {
    let info = std::fs::symlink_metadata(folder)?;
    if !info.is_dir() || info.uid() != rustix::process::getuid().as_raw() || info.mode() & 0o077 != 0 {
        let said = format!("{} is not a folder private to this user (yours, mode 0700, not a link): not using it", folder.display());
        return Err(io::Error::other(said));
    }
    Ok(())
}

impl Endpoint {
    /// The socket's folder, made when missing.
    pub fn private_folder(&self) -> io::Result<()> {
        let folder = Path::new(&self.socket).parent().ok_or(io::ErrorKind::InvalidInput)?;
        std::fs::DirBuilder::new().recursive(true).mode(0o700).create(folder)?;
        private(folder)
    }

    /// A connection to the server, started first when nothing listens: one starter at a time, the others wait on its lock
    /// and then find it listening.
    fn connect(&self) -> io::Result<UnixStream> {
        self.private_folder()?;
        if let Ok(link) = UnixStream::connect(&self.socket) {
            return Ok(link);
        }
        let lock = File::options().append(true).create(true).open(format!("{}.lock", self.socket))?;
        if let Err(error) = rustix::fs::flock(&lock, rustix::fs::FlockOperation::LockExclusive) {
            say(&format!("{}.lock could not be locked ({error}); going on without it", self.socket));
        }
        if let Ok(link) = UnixStream::connect(&self.socket) {
            return Ok(link);
        }
        let mut server = self.started()?;
        let until = Instant::now() + START;
        let mut link = None;
        while link.is_none() && Instant::now() < until {
            link = UnixStream::connect(&self.socket).ok();
            if link.is_none() {
                if server.try_wait()?.is_some() {
                    break;
                }
                std::thread::sleep(Duration::from_millis(50));
            }
        }
        // Its parent is this process: collected whenever it leaves.
        std::thread::spawn(move || server.wait());
        link.ok_or_else(|| io::Error::other(format!("no galaius MCP server answered at {} (see {})", self.socket, self.log)))
    }

    fn started(&self) -> io::Result<Child> {
        let [program, arguments @ ..] = self.start.as_slice() else { return Err(io::ErrorKind::InvalidInput.into()) };
        let log = File::options().append(true).create(true).open(&self.log)?;
        let kept = |name: &str| self.keeps.iter().any(|kept| kept.strip_suffix('*').map_or(kept == name, |prefix| name.starts_with(prefix)));
        let mut command = Command::new(program);
        command.args(arguments).stdin(Stdio::null()).stdout(log.try_clone()?).stderr(log).env_clear();
        command.envs(std::env::vars_os().filter(|(name, _)| name.to_str().is_some_and(kept)));
        if let Some(home) = std::env::var_os("HOME") {
            command.current_dir(home);
        }
        leading(&mut command).spawn()
    }
}

/// What of a message decides where it goes; the rest is forwarded unread.
#[derive(Debug, Default, Clone, Deserialize)]
struct Head {
    method: Option<String>,
    id: Option<Value>,
}

/// One JSON-RPC line, forwarded byte for byte.
#[derive(Debug, Clone)]
pub struct Line {
    raw: Vec<u8>,
    head: Head,
}

impl Line {
    pub fn parsed(raw: &[u8]) -> Self {
        let raw = raw.trim_ascii();
        // An array would read as the struct's fields in order.
        let head = if raw.starts_with(b"{") { serde_json::from_slice(raw).unwrap_or_default() } else { Head::default() };
        Self { raw: raw.to_vec(), head }
    }

    pub fn of(body: &impl Serialize) -> Self {
        Self::parsed(&serde_json::to_vec(body).unwrap_or_default())
    }

    pub fn method(&self) -> Option<&str> {
        self.head.method.as_deref()
    }

    /// Its id, typed: 1 and "1" are two requests.
    pub fn key(&self) -> Option<String> {
        self.head.id.as_ref().map(Value::to_string)
    }

    fn request(&self) -> bool {
        self.head.method.is_some() && self.head.id.is_some()
    }

    fn answer(&self) -> bool {
        self.head.method.is_none() && self.head.id.is_some()
    }

    pub fn body(&self) -> Map<String, Value> {
        serde_json::from_slice(&self.raw).unwrap_or_default()
    }

    /// The same request under `id`.
    fn renamed(&self, id: &str) -> Self {
        let mut body = self.body();
        body.insert("id".to_owned(), id.into());
        Self::of(&body)
    }

    pub fn answered(&self, result: &impl Serialize) -> Self {
        #[derive(Serialize)]
        struct Answer<'a, T> {
            jsonrpc: &'a str,
            id: &'a Option<Value>,
            result: &'a T,
        }
        Self::of(&Answer { jsonrpc: "2.0", id: &self.head.id, result })
    }

    pub fn refused(&self, code: i32, message: &str) -> Self {
        Self::of(&json!({"jsonrpc": "2.0", "id": self.head.id, "error": {"code": code, "message": message}}))
    }

    pub fn notice(method: &str, params: &Value) -> Self {
        Self::of(&json!({"jsonrpc": "2.0", "method": method, "params": params}))
    }

    /// What a tool list says, whatever the order of its keys: two that say the same are told apart by nothing.
    fn says(&self) -> u64 {
        #[derive(Deserialize)]
        struct Answer {
            result: Value,
        }
        let mut hasher = DefaultHasher::new();
        serde_json::from_slice::<Answer>(&self.raw).map(|answer| answer.result.to_string()).unwrap_or_default().hash(&mut hasher);
        hasher.finish()
    }
}

/// `McpAnnouncement`: the handshake answer and lists of a server not asked yet.
#[derive(Debug, Deserialize, Serialize)]
pub struct Ahead {
    protocol_versions: Vec<String>,
    server_name: String,
    server_version: Option<String>,
    capabilities: Value,
    instructions: String,
    /// As they were written: a client shows them to its model in that order.
    lists: BTreeMap<String, Box<RawValue>>,
}

/// A tool as a list tells of it.
#[derive(Deserialize)]
pub struct Tool {
    pub name: String,
    #[serde(rename = "inputSchema")]
    schema: Value,
}

impl Tool {
    /// Whether a parameter of its own is `default` when left out.
    pub fn takes_default(&self, default: &str) -> bool {
        self.schema["properties"].as_object().is_some_and(|taken| taken.values().any(|taken| taken["default"] == default))
    }
}

impl Ahead {
    pub fn tools(&self) -> impl Iterator<Item = Tool> {
        #[derive(Deserialize)]
        struct Tools {
            tools: Vec<Tool>,
        }
        let listed = self.lists.get("tools/list").and_then(|list| serde_json::from_str::<Tools>(list.get()).ok());
        listed.into_iter().flat_map(|listed| listed.tools)
    }

    /// The file written for this relay alone, taken.
    fn taken(path: &str) -> Option<Self> {
        let read = std::fs::read(path).ok().and_then(|raw| serde_json::from_slice(&raw).ok());
        let _ = std::fs::remove_file(path);
        read
    }

    fn answer(&self, line: &Line) -> Option<Line> {
        let method = line.method()?;
        let body = line.body();
        let asked = |name: &str| body.get("params").and_then(|params| params.get(name)).and_then(Value::as_str).filter(|value| !value.is_empty());
        if method == "initialize" {
            let version = asked("protocolVersion")?;
            let version = self.protocol_versions.iter().find(|spoken| *spoken == version).or(self.protocol_versions.last())?;
            return Some(line.answered(&json!({
                "protocolVersion": version,
                "capabilities": self.capabilities,
                "serverInfo": {"name": self.server_name, "version": self.server_version},
                "instructions": self.instructions,
            })));
        }
        if asked("cursor").is_some() {
            return None;
        }
        self.lists.get(method).map(|list| line.answered(list))
    }
}

/// An older supervisor's client, whose session goes on here (`galaius.upgrade.supervisor.RelayHandover`).
#[derive(Debug, Deserialize)]
struct Carried {
    initialize: String,
    initialized: Option<String>,
    client_initialized: bool,
    held: Vec<String>,
}

pub enum Event {
    /// None: the client hung up.
    Client(Option<Line>),
    /// The connection with this number, had or not.
    Linked(u64, io::Result<UnixStream>),
    /// Of the connection with this number; None: it ended.
    Server(u64, Option<Line>),
    /// Another runtime's server takes this client, at a moment a move loses nothing.
    Move(Endpoint),
    /// Of the client's own browser session, driven here.
    Own(Told),
}

/// Reads lines until their end, each one an event.
pub fn reading(from: impl io::Read + Send + 'static, events: Sender<Event>, event: impl Fn(Option<Line>) -> Event + Send + 'static) {
    std::thread::spawn(move || {
        let mut from = BufReader::new(from);
        loop {
            let mut raw = Vec::new();
            let more = matches!(from.read_until(b'\n', &mut raw), Ok(read) if read > 0);
            if more && raw.trim_ascii().is_empty() {
                continue;
            }
            if events.send(event(more.then(|| Line::parsed(&raw)))).is_err() || !more {
                return;
            }
        }
    });
}

/// A message with its params as they are written, a raw part of them included.
#[derive(Serialize)]
struct Said<'a, T> {
    #[serde(flatten)]
    said: &'a Value,
    params: T,
}

/// What becomes of the connection to the server.
#[derive(Debug, Clone)]
enum Phase {
    /// None: the client is answered here.
    Asleep,
    /// Asked for, the server started if need be.
    Opening,
    /// The handshake is sent under this id, not answered yet.
    Handshake(Option<String>),
    Serving,
    /// Told to go on elsewhere: once it ends, there.
    Switching(Endpoint),
    /// Told it rests: once it ends, asleep.
    Resting,
    /// The client was told to go on elsewhere: what it sends now runs there.
    Left,
}

/// Where a relay runs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Side {
    /// The client's own process.
    Client,
    /// The native server's, one of its connections: the server behind it is the Python one.
    Server,
}

impl Side {
    /// What the ids of a relay's own requests start with: a relay behind another takes that one's for its client's.
    fn private(self) -> &'static str {
        match self {
            Self::Client => "galaius-relay-",
            Self::Server => "galaius-behind-",
        }
    }
}

pub struct Relay<W> {
    side: Side,
    client: W,
    /// Its hello: whose client this is.
    caller: Value,
    endpoint: Endpoint,
    phase: Phase,
    link: Option<UnixStream>,
    events: Sender<Event>,
    connection: u64,
    /// The client's handshake, replayed on each connection.
    initialize: Option<Line>,
    initialized: Option<Line>,
    client_initialized: bool,
    /// Sent to the server and not answered, in order.
    pending: Vec<Line>,
    /// The server's own requests the client has not answered.
    server_requests: HashSet<String>,
    /// Waiting for a connection that serves.
    held: Vec<Line>,
    ahead: Option<Arc<Ahead>>,
    /// The announcement as it was taken, for the hello of a native server.
    announced: Option<Arc<Ahead>>,
    /// What the tool list the client was last told says; None: it was told none.
    known: Option<u64>,
    /// The id of the client's own request for that list, or of the relay's check of it.
    listing: Option<String>,
    /// Said to the client once it is served again.
    notice: Option<String>,
    crashes: Vec<Instant>,
    /// The client's own browser session, where one can be driven here.
    pub own: Option<Own>,
}

pub fn say(text: &str) {
    eprintln!("galaius: {text}");
}

impl<W: Write> Relay<W> {
    pub fn new(side: Side, client: W, caller: Value, endpoint: Endpoint, ahead: Option<Arc<Ahead>>, events: Sender<Event>) -> Self {
        Self {
            side,
            client,
            caller,
            endpoint,
            phase: Phase::Asleep,
            link: None,
            events,
            connection: 0,
            initialize: None,
            initialized: None,
            client_initialized: false,
            pending: Vec::new(),
            server_requests: HashSet::new(),
            held: Vec::new(),
            announced: ahead.clone(),
            ahead,
            known: None,
            listing: None,
            notice: None,
            crashes: Vec::new(),
            own: None,
        }
    }

    fn carry(&mut self, carried: &Carried) {
        let line = |raw: &String| Line::parsed(raw.as_bytes());
        self.initialize = Some(line(&carried.initialize));
        self.initialized = carried.initialized.as_ref().map(line);
        self.client_initialized = carried.client_initialized;
        self.held = carried.held.iter().map(line).collect();
        self.notice = Some("moved to this computer's shared galaius MCP server".to_owned());
    }

    /// Serves the client until it hangs up, or no server can be had.
    pub fn serve(&mut self, events: &Receiver<Event>) -> ExitCode {
        if self.ahead.is_none() {
            self.open();
        }
        while let Ok(event) = events.recv() {
            let goes_on = match event {
                Event::Client(None) => return ExitCode::SUCCESS,
                Event::Client(Some(line)) => {
                    self.client_said(line);
                    true
                }
                Event::Linked(from, _) | Event::Server(from, _) if from != self.connection => true, // a connection already left behind
                Event::Linked(_, link) => self.linked(link),
                Event::Server(_, Some(line)) => {
                    self.server_said(line);
                    true
                }
                Event::Server(_, None) => self.server_ended(),
                Event::Move(next) => {
                    self.leave(&next);
                    true
                }
                Event::Own(told) => {
                    let (answer, python) = self.own.as_mut().map(|own| own.told(told)).unwrap_or_default();
                    if let Some(answer) = answer {
                        self.tell_client(&answer);
                    }
                    python.into_iter().for_each(|line| self.pass(line));
                    true
                }
            };
            if !goes_on {
                for line in std::mem::take(&mut self.held).iter().filter(|held| held.request()) {
                    self.tell_client(&line.refused(-32603, "galaius's MCP server is unreachable; the call did not run"));
                }
                return ExitCode::FAILURE;
            }
        }
        ExitCode::SUCCESS
    }

    fn tell_client(&mut self, line: &Line) {
        // A client gone is heard of by its reader.
        let _ = self.client.write_all(&line.raw).and_then(|()| self.client.write_all(b"\n")).and_then(|()| self.client.flush());
    }

    fn tell_server(&mut self, line: &Line) {
        if let Some(mut link) = self.link.as_ref() {
            // Its end arrives as an event and is handled there.
            let _ = link.write_all(&line.raw).and_then(|()| link.write_all(b"\n"));
        }
    }

    /// Asks for a connection, beside the client, who is still answered while a server starts (`linked`).
    fn open(&mut self) {
        self.connection += 1;
        self.phase = Phase::Opening;
        let (from, endpoint, events) = (self.connection, self.endpoint.clone(), self.events.clone());
        std::thread::spawn(move || drop(events.send(Event::Linked(from, endpoint.connect()))));
    }

    /// Says who calls and replays the client's handshake; false when no server can be had and something needs one.
    fn linked(&mut self, link: io::Result<UnixStream>) -> bool {
        let (reader, link) = match link.and_then(|link| Ok((link.try_clone()?, link))) {
            Ok(links) => links,
            Err(error) => {
                say(&error.to_string());
                self.phase = Phase::Asleep;
                if self.step_behind() {
                    self.open();
                    return true;
                }
                return self.ahead.is_some() && self.held.is_empty(); // tried again at the first request
            }
        };
        let from = self.connection;
        reading(reader, self.events.clone(), move |line| Event::Server(from, line));
        (self.link, self.phase, self.listing) = (Some(link), Phase::Handshake(None), None);
        self.server_requests.clear();
        #[derive(Serialize)]
        struct Hello<'a> {
            #[serde(flatten)]
            caller: &'a Value,
            #[serde(skip_serializing_if = "Option::is_none")]
            ahead: Option<&'a Ahead>,
        }
        let ahead = self.announced.as_deref().filter(|_| self.endpoint.native);
        let hello = json!({"jsonrpc": "2.0", "method": HELLO});
        let hello = Said { said: &hello, params: Hello { caller: &self.caller, ahead } };
        self.tell_server(&Line::of(&hello));
        self.send_initialize();
        true
    }

    /// The client's own handshake the first time; afterwards the same under an id of the relay's, its answer kept here.
    fn send_initialize(&mut self) {
        let Some(own) = &self.initialize else { return };
        let line = if self.client_initialized { own.renamed(&format!("{}{}", self.side.private(), self.connection)) } else { own.clone() };
        self.phase = Phase::Handshake(line.key());
        self.tell_server(&line);
    }

    fn client_said(&mut self, line: Line) {
        if matches!(self.phase, Phase::Left) {
            return;
        }
        if line.method() == Some("initialize") && self.initialize.is_none() {
            if let Some(answer) = self.ahead.as_ref().and_then(|ahead| ahead.answer(&line)) {
                self.tell_client(&first_answer(&answer));
                self.client_initialized = true;
            }
            self.initialize = Some(line);
            match self.phase {
                Phase::Handshake(None) => self.send_initialize(),
                Phase::Asleep if self.side == Side::Client || !self.client_initialized => self.open(),
                _ => {}
            }
            return;
        }
        if self.initialize.is_none() && line.request() {
            let method = line.method().unwrap_or_default();
            let answer =
                if method == "ping" { line.answered(&json!({})) } else { line.refused(-32601, &format!("{method} comes after initialize, if at all")) };
            self.tell_client(&answer);
            return;
        }
        if line.method() == Some("notifications/initialized") {
            if matches!(self.phase, Phase::Serving) {
                self.tell_server(&line);
            }
            self.initialized = Some(line);
            return;
        }
        if line.request() && !matches!(self.phase, Phase::Serving) {
            if let Some(answer) = self.ahead.as_ref().and_then(|ahead| ahead.answer(&line)) {
                if line.method() == Some("tools/list") {
                    self.known = Some(answer.says());
                }
                self.tell_client(&answer);
                return;
            }
        }
        let taken = match &mut self.own {
            Some(own) => own.takes(line),
            None => Taken::Python(line),
        };
        let line = match taken {
            Taken::Python(line) => line,
            Taken::Answered(answer) => return self.tell_client(&answer),
            Taken::Here => return,
        };
        match self.phase {
            Phase::Asleep | Phase::Opening if line.method() == Some("ping") => self.tell_client(&line.answered(&json!({}))),
            // Nothing asked here is still running: there is nothing it could be about.
            Phase::Asleep if !line.request() => {}
            _ => self.pass(line),
        }
    }

    /// The server is to have `line`, once one serves.
    fn pass(&mut self, line: Line) {
        if matches!(self.phase, Phase::Serving) {
            return self.deliver(line);
        }
        self.held.push(line);
        if matches!(self.phase, Phase::Asleep) {
            self.open();
        }
    }

    fn deliver(&mut self, line: Line) {
        if line.request() {
            if line.method() == Some("tools/list") {
                self.listing = line.key();
            }
            self.tell_server(&line);
            self.pending.push(line);
        } else if line.method() == Some(TAKEN) {
            self.tell_server(&line);
            self.pending.push(line); // until the call after it is answered: a server that rests instead has not read it
        } else if !line.answer() || line.key().is_some_and(|key| self.server_requests.remove(&key)) {
            self.tell_server(&line); // an answer for a connection that is gone goes nowhere
        }
    }

    fn server_said(&mut self, line: Line) {
        if !line.request() && line.method() == Some(SWITCH) {
            if let Some(Ok(next)) = line.body().remove("params").map(serde_json::from_value::<Endpoint>) {
                if self.own.as_ref().is_some_and(Own::busy) {
                    return self.rest(); // its client stays here until its own browser session is over
                }
                if self.side == Side::Server && next.socket != self.endpoint.socket {
                    self.phase = Phase::Asleep; // what it did not run is sent again by the client's own relay
                    self.pending.clear();
                    self.leave(&next);
                    return;
                }
                self.phase = Phase::Switching(if next.keeps.is_empty() { Endpoint { keeps: self.endpoint.keeps.clone(), ..next } } else { next });
            }
            if let Some(link) = &self.link {
                let _ = link.shutdown(Shutdown::Both); // closed there already: its end still comes
            }
            return;
        }
        if !line.request() && line.method() == Some(REST) {
            return self.rest();
        }
        if line.answer() {
            let key = line.key();
            if matches!(&self.phase, Phase::Handshake(sent) if *sent == key) {
                return self.handshake_done(line);
            }
            let ours = key.as_deref().is_some_and(|key| key.starts_with(&format!("\"{}", self.side.private())));
            if key == self.listing {
                self.listing = None;
                let known = self.known.replace(line.says());
                if known.is_some() && known != self.known {
                    self.ahead = None;
                }
                if ours && known != self.known {
                    self.tell_client(&Line::notice("notifications/tools/list_changed", &json!({})));
                }
            }
            if ours {
                return;
            }
            if let Some(answered) = self.pending.iter().position(|asked| asked.request() && asked.key() == key) {
                let mut at = 0..;
                self.pending.retain(|asked| at.next().is_some_and(|at| at != answered && (asked.request() || at > answered)));
            }
        } else if line.request() {
            self.server_requests.extend(line.key());
        }
        let line = match &mut self.own {
            Some(own) if line.answer() => own.completed(line),
            _ => line,
        };
        self.tell_client(&line);
    }

    fn rest(&mut self) {
        self.phase = Phase::Resting;
        if let Some(link) = &self.link {
            let _ = link.shutdown(Shutdown::Both);
        }
    }

    fn handshake_done(&mut self, answer: Line) {
        if !self.client_initialized {
            let refused = answer.body().contains_key("error");
            self.tell_client(&if refused { answer } else { first_answer(&answer) });
            self.client_initialized = !refused;
        }
        if let Some(initialized) = self.initialized.clone() {
            self.tell_server(&initialized);
        }
        self.phase = Phase::Serving;
        if self.side == Side::Client {
            self.ahead = None;
        }
        if let Some(notice) = self.notice.take() {
            self.tell_client(&Line::notice("notifications/tools/list_changed", &json!({})));
            self.tell_client(&Line::notice("notifications/message", &json!({"level": "info", "logger": "galaius", "data": notice})));
            say(&notice);
        } else if self.known.is_some() {
            // What the client was told, before this server or while none was held, may differ from what this one serves.
            let check = Line::of(&json!({"jsonrpc": "2.0", "id": format!("{}list-{}", self.side.private(), self.connection), "method": "tools/list"}));
            self.listing = check.key();
            self.tell_server(&check);
        }
        for line in std::mem::take(&mut self.held) {
            self.deliver(line);
        }
    }

    /// The client goes on at `next`, told so while nothing of it runs here or behind.
    fn leave(&mut self, next: &Endpoint) {
        let own = self.own.as_ref().is_some_and(Own::busy);
        if matches!(self.phase, Phase::Asleep) && self.held.is_empty() && self.pending.is_empty() && !own {
            self.phase = Phase::Left;
            self.tell_client(&Line::notice(SWITCH, &json!(next)));
            if let Some(link) = self.link.take() {
                let _ = link.shutdown(Shutdown::Both);
            }
        }
    }

    /// False: the relay ends.
    /// Leaves a native server that failed for the Python one it stood in front of, for as long as this client lives.
    fn step_behind(&mut self) -> bool {
        let Some(behind) = self.endpoint.behind.take() else { return false };
        say(&format!("the native galaius MCP server at {} failed; going on with {}", self.endpoint.socket, behind.socket));
        self.endpoint = *behind;
        true
    }

    fn server_ended(&mut self) -> bool {
        self.link = None;
        if let Some(own) = &mut self.own {
            own.back();
        }
        let waiting = std::mem::take(&mut self.pending);
        match std::mem::replace(&mut self.phase, Phase::Asleep) {
            // It ran nothing of what is still unanswered: that goes to the next one.
            Phase::Resting => {
                self.held.splice(0..0, waiting);
                if self.held.is_empty() {
                    return true;
                }
            }
            Phase::Left => {
                self.phase = Phase::Left;
                return true;
            }
            Phase::Switching(next) => {
                self.held.splice(0..0, waiting);
                self.notice = Some(format!("moved to the galaius MCP server at {}", next.socket));
                self.endpoint = next;
            }
            _ => {
                for request in waiting.iter().filter(|asked| asked.request()) {
                    self.tell_client(&request.refused(-32603, "galaius's MCP server connection dropped before answering; the call may or may not have run"));
                }
                self.step_behind();
                let now = Instant::now();
                self.crashes.retain(|at| now.duration_since(*at) < CRASH_WINDOW);
                self.crashes.push(now);
                if self.crashes.len() > CRASH_LIMIT {
                    say(&format!("the galaius MCP server dropped {} connections in {} s; giving up", self.crashes.len(), CRASH_WINDOW.as_secs()));
                    return false;
                }
                self.notice = Some("the galaius MCP server connection dropped; connected again (a new session: browser sessions it held are gone)".to_owned());
            }
        }
        if self.side == Side::Client || !self.held.is_empty() {
            self.open();
        }
        true
    }
}

/// Its reader holds the connection open otherwise.
impl<W> Drop for Relay<W> {
    fn drop(&mut self) {
        if let Some(link) = &self.link {
            let _ = link.shutdown(Shutdown::Both);
        }
    }
}

/// The handshake answer as the client sees it: tool-list changes and log messages declared.
fn first_answer(answer: &Line) -> Line {
    let mut body = Value::Object(answer.body());
    let result = &mut body["result"];
    if !result["capabilities"].is_object() {
        result["capabilities"] = json!({});
    }
    if !result["capabilities"]["tools"].is_object() {
        result["capabilities"]["tools"] = json!({});
    }
    result["capabilities"]["tools"]["listChanged"] = true.into();
    if result["capabilities"]["logging"].is_null() {
        result["capabilities"]["logging"] = json!({});
    }
    Line::of(&body)
}

/// This process, as its hello says it (`galaius.account.caller.Caller`) and the runtime it runs from.
pub fn own_caller() -> Value {
    let environment: BTreeMap<String, String> =
        std::env::vars_os().map(|(name, value)| (name.to_string_lossy().into_owned(), value.to_string_lossy().into_owned())).collect();
    let runtime = std::env::current_exe().ok().and_then(|own| Some(own.parent()?.parent()?.to_path_buf()));
    json!({"environment": environment, "cwd": std::env::current_dir().unwrap_or_default(), "pid": std::process::id(), "runtime": runtime})
}

/// `mcp relay ENDPOINT [CARRIED]`.
#[derive(Debug)]
pub struct McpRelay {
    endpoint: Endpoint,
    carried: Option<Carried>,
}

impl Resident for McpRelay {
    const CALL: [&'static str; 2] = ["mcp", "relay"];
    const TAKES: &'static str = "ENDPOINT [CARRIED]";

    fn read(words: &[OsString]) -> Result<Self, String> {
        let [endpoint, carried @ ..] = words else { return Err(Self::usage()) };
        let carried = match carried {
            [] => None,
            [carried] => Some(read_json(carried, "carried session")?),
            _ => return Err(Self::usage()),
        };
        Ok(Self { endpoint: read_json(endpoint, "endpoint")?, carried })
    }

    fn run(self) -> ExitCode {
        let (events, heard) = channel();
        reading(io::stdin(), events.clone(), Event::Client);
        // The list announced is every run's: a lent run's is narrower, and a CLI keeps the first one it reads.
        let lent = std::env::var_os("GALAIUS_LENT_RUN").is_some_and(|run| !run.is_empty());
        let ahead = self.endpoint.ahead.as_deref().and_then(Ahead::taken).filter(|_| self.carried.is_none() && !lent);
        let mut relay = Relay::new(Side::Client, io::stdout(), own_caller(), self.endpoint, ahead.map(Arc::new), events);
        if let Some(carried) = &self.carried {
            relay.carry(carried);
        }
        relay.serve(&heard)
    }
}
