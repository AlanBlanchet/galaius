//! The browser sessions a connection calls, as its relay sees them: which calls are answered here, which ones the Python server
//! answers on that same session, and where each session is.

use std::collections::{HashMap, HashSet};
use std::os::unix::net::UnixStream;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex};
use std::time::Instant;

use serde::Deserialize;
use serde_json::{Map, Value};

use super::session::{reply, Session, Settings};
use super::steps::{Batch, Visit};
use crate::mcp::relay::{say, Ahead, Event, Line};
use crate::mcp::serve::held;

/// The session parameter's default: the caller's own (`core._AUTO_SESSION`), and so the mark of a tool that acts on one.
const AUTO: &str = "auto";
/// A session's thread waits for the driver and holds no deep call.
const STACK: usize = 512 << 10;

/// What the session's thread hears, the driver's words included: one queue, so it can wait for all of them at once.
pub enum Order {
    Run(Arc<Asker>, Line, Work),
    /// This call is the Python server's to answer: it takes the session over first.
    Hand(Arc<Asker>, Line),
    /// The call of this connection under this id is not waited for any more.
    Cancel(u64, String),
    /// Its client left.
    End,
    Driver(u64, Vec<u8>),
    DriverEnded(u64),
}

/// A call this server answers itself.
pub enum Work {
    Run(Batch),
    Visit(Visit),
    Close,
}

/// What the session's thread tells its relay.
pub enum Told {
    /// This call's answer.
    Answer(String, Line),
    /// Who takes a call over: the Python server, first told of the session it takes with it, if one was open.
    Over(Line, Option<Value>),
}

/// The pages each run's own sessions show, for the coordinator that lends one (`core.shown_sites`).
#[derive(Default)]
pub struct Shown(Mutex<HashMap<String, (String, String)>>);

impl Shown {
    /// The session named `session`, of run `run`, shows `url` now.
    pub fn now(&self, session: &str, run: &str, url: &str) {
        held(&self.0).insert(session.to_owned(), (run.to_owned(), url.to_owned()));
    }

    pub fn gone(&self, session: &str) {
        held(&self.0).remove(session);
    }

    pub fn of(&self, run: &str) -> Vec<String> {
        held(&self.0).values().filter(|(shown_by, _)| shown_by == run).map(|(_, url)| url.clone()).collect()
    }
}

/// One connection, as the sessions it calls know it.
pub struct Asker {
    pub number: u64,
    /// Its own session's name.
    pub name: String,
    /// Its hello.
    pub caller: Value,
    pub events: Sender<Event>,
    /// What a browser is opened with for it, once asked and allowed.
    pub allowed: Mutex<Option<Arc<Settings>>>,
}

/// One session of this server's.
struct Here {
    orders: Sender<Order>,
    state: Arc<State>,
}

/// What is told of a session without asking its thread.
pub struct State {
    /// A browser is open in it.
    pub open: AtomicBool,
    pub used: Mutex<Instant>,
}

/// Where each session of this computer's callers is, by name: a connection's own under the name it was given, one a caller names
/// for every caller that names it.
#[derive(Default)]
pub struct Sessions(Mutex<HashMap<String, Place>>);

enum Place {
    Here(Here),
    /// With the Python server, for as long as that one lives.
    There,
}

impl Sessions {
    /// The session named `name` ended here, unless a call reached it meanwhile (`more`).
    pub fn leave(&self, name: &str, mut more: impl FnMut() -> bool) -> bool {
        let mut places = held(&self.0);
        let leaves = !more();
        if leaves {
            places.remove(name);
        }
        leaves
    }

    /// The Python server has it from now on: no call reaches its thread any more.
    pub fn there(&self, name: &str) {
        held(&self.0).insert(name.to_owned(), Place::There);
    }

    /// The names of those here, each with the seconds since it was used, None when no browser is open in it.
    fn here(&self) -> Vec<(String, Option<u64>)> {
        let places = held(&self.0);
        let mut here: Vec<_> = places
            .iter()
            .filter_map(|(name, place)| match place {
                Place::Here(here) => Some((name.clone(), here.state.open.load(Ordering::Acquire).then(|| held(&here.state.used).elapsed().as_secs()))),
                Place::There => None,
            })
            .collect();
        here.sort();
        here
    }

    fn open(&self, name: &str) -> bool {
        matches!(held(&self.0).get(name), Some(Place::Here(here)) if here.state.open.load(Ordering::Acquire))
    }
}

/// What every session of this server is opened with.
#[derive(Clone)]
pub struct Opening {
    /// Prints whether a caller may use a browser here, and with what (`galaius.mcp.own_browser`).
    pub asks: Vec<String>,
    pub shown: Arc<Shown>,
    pub sessions: Arc<Sessions>,
    /// The folder a session taken over is handed through: this user's alone.
    pub folder: Arc<std::path::Path>,
    /// Where the Python server listens.
    pub python: Arc<str>,
}

impl Opening {
    /// Whether the Python server runs: it may hold a session under a name nobody gave here.
    fn python_up(&self) -> bool {
        UnixStream::connect(&*self.python).is_ok()
    }
}

/// The sessions one connection calls: its own, and those it names.
pub struct Own {
    asker: Arc<Asker>,
    /// The tools that act on a session, of those this client was told of; `run_actions` is answered here only when it is one.
    tools: HashSet<String>,
    opening: Opening,
    /// The sessions it called by name.
    named: HashSet<String>,
    /// The ids of the calls no session's thread has answered, each with its session's name.
    asked: HashMap<String, (Line, String)>,
    /// The id of the call the Python server lists its sessions for: those here are added to it.
    listing: Option<String>,
}

#[derive(Deserialize)]
struct Call {
    name: String,
    #[serde(default)]
    arguments: Map<String, Value>,
}

/// What becomes of a line of the client's.
pub enum Taken {
    /// The Python server is to have it.
    Python(Line),
    /// It is answered already.
    Answered(Line),
    /// It is answered later (`Own::told`), if it asks anything.
    Here,
}

/// Where a call goes.
enum Takes {
    /// Into this session, here.
    Here(String, Work),
    /// The Python server's, on this session.
    Session(String),
    /// The Python server's, on none.
    Other,
    List,
}

/// `browser.manager.session_name`'s rule.
fn valid(name: &str) -> bool {
    let plain = |letter: u8| letter.is_ascii_alphanumeric();
    let (Some(first), Some(last)) = (name.bytes().next(), name.bytes().last()) else { return false };
    let device = name.split('.').next().unwrap_or_default().to_ascii_lowercase();
    let port = device.strip_prefix("com").or(device.strip_prefix("lpt")).is_some_and(|port| port.len() == 1 && port.as_bytes()[0].is_ascii_digit());
    name.len() <= 64 && plain(first) && plain(last) && name.bytes().all(|letter| plain(letter) || b"._-".contains(&letter))
        && !(port || ["con", "prn", "aux", "nul"].contains(&device.as_str()))
}

impl Own {
    pub fn new(asker: Asker, told: &Ahead, opening: Opening) -> Self {
        let tools = told.tools().filter(|tool| tool.takes_default(AUTO)).map(|tool| tool.name).collect();
        Self { asker: Arc::new(asker), tools, opening, named: HashSet::new(), asked: HashMap::new(), listing: None }
    }

    pub fn name(&self) -> &str {
        &self.asker.name
    }

    /// Whether a move of the client would lose something here.
    pub fn busy(&self) -> bool {
        !self.asked.is_empty() || self.named.iter().chain([&self.asker.name]).any(|name| self.opening.sessions.open(name))
    }

    /// The connection to the Python server ended, and its client's own session with it.
    pub fn back(&mut self) {
        self.listing = None;
        let mut places = held(&self.opening.sessions.0);
        if matches!(places.get(&self.asker.name), Some(Place::There)) {
            places.remove(&self.asker.name);
        }
    }

    pub fn takes(&mut self, line: Line) -> Taken {
        if line.method() == Some("notifications/cancelled") {
            return self.cancelled(line);
        }
        if line.method() != Some("tools/call") {
            return Taken::Python(line);
        }
        let call = line.body().remove("params").and_then(|params| serde_json::from_value::<Call>(params).ok());
        let (name, work) = match call.map_or(Takes::Other, |call| self.place_of(call)) {
            Takes::Here(name, work) => (name, Some(work)),
            Takes::Session(name) => (name, None),
            Takes::Other => return Taken::Python(line),
            Takes::List => return self.list(line),
        };
        if !self.sent(&name, &line, work) {
            return Taken::Python(line);
        }
        if name != self.asker.name {
            self.named.insert(name.clone());
        }
        self.asked.extend(line.key().map(|key| (key, (line, name))));
        Taken::Here
    }

    fn place_of(&self, call: Call) -> Takes {
        if !self.tools.contains(&call.name) {
            return Takes::Other;
        }
        let mut arguments = call.arguments;
        if arguments.get("target").and_then(Value::as_str).is_some_and(|target| !target.trim().eq_ignore_ascii_case("browser")) {
            return Takes::Other; // a window or a screen
        }
        if call.name == "session" && arguments.get("action").is_some_and(|action| action == "list") {
            return Takes::List;
        }
        let slot = if call.name == "session" { "name" } else { "session" };
        let name = match arguments.remove(slot) {
            None => self.asker.name.clone(),
            Some(Value::String(named)) if named == AUTO => self.asker.name.clone(),
            Some(Value::String(named)) if valid(&named) => named,
            Some(_) => return Takes::Other, // refused there
        };
        let work = match call.name.as_str() {
            "run_actions" => Batch::read(arguments).map(Work::Run),
            "navigate" => Visit::read(arguments).map(Work::Visit),
            "session" if arguments.len() == 1 && arguments["action"] == "close" => Some(Work::Close),
            _ => None,
        };
        match work {
            Some(work) => Takes::Here(name, work),
            None => Takes::Session(name),
        }
    }

    /// The Python server's sessions and those here, in one list; from here alone while that server sleeps.
    fn list(&mut self, line: Line) -> Taken {
        let here = !self.opening.sessions.here().is_empty();
        if here && !self.opening.python_up() {
            let text = self.listed("");
            return Taken::Answered(line.answered(&reply(&text, &[])));
        }
        self.listing = line.key().filter(|_| here);
        Taken::Python(line)
    }

    /// `said`, the Python server's list, with the sessions here in it.
    fn listed(&self, said: &str) -> String {
        let mut lines: Vec<String> = said.lines().filter(|line| *line != "No active sessions.").map(str::to_owned).collect();
        let at = lines.iter().position(|line| !line.starts_with("  ")).unwrap_or(lines.len());
        let here = self.opening.sessions.here().into_iter().map(|(name, idle)| {
            let mine = if name == self.asker.name { " (yours)" } else { "" };
            format!("  {name}{mine} — {}", idle.map_or("no browser open".to_owned(), |idle| format!("idle {idle}s")))
        });
        lines.splice(at..at, here);
        lines.join("\n")
    }

    /// An answer of the Python server's, as the client is to have it.
    pub fn completed(&mut self, answer: Line) -> Line {
        if self.listing.is_none() || answer.key() != self.listing {
            return answer;
        }
        self.listing = None;
        let mut body = answer.body();
        let Some(said) = body.get("result").and_then(|result| result["content"][0]["text"].as_str()).map(|said| self.listed(said)) else { return answer };
        if let Some(result) = body.get_mut("result") {
            result["content"][0]["text"] = said.as_str().into();
            if result["structuredContent"]["result"].is_string() {
                result["structuredContent"]["result"] = said.into();
            }
        }
        Line::of(&body)
    }

    /// The call its client gave up is answered as the Python server does, and stopped.
    fn cancelled(&mut self, line: Line) -> Taken {
        let id = line.body().remove("params").and_then(|mut params| params.get_mut("requestId").map(Value::take)).map(|id| id.to_string());
        let Some((id, (call, name))) = id.and_then(|id| self.asked.remove_entry(&id)) else { return Taken::Python(line) };
        self.cancel(&name, id);
        Taken::Answered(call.refused(0, "Request cancelled"))
    }

    fn cancel(&self, name: &str, id: String) {
        if let Some(Place::Here(here)) = held(&self.opening.sessions.0).get(name) {
            let _ = here.orders.send(Order::Cancel(self.asker.number, id));
        }
    }

    /// Hands `line` to the session `name`, opened here for `work` when nobody has it; False: it is the Python server's.
    fn sent(&self, name: &str, line: &Line, mut work: Option<Work>) -> bool {
        let mine = name == self.asker.name;
        // Asked before the lock, which a connection to a busy server would hold.
        let taken = !mine && !matches!(held(&self.opening.sessions.0).get(name), Some(Place::Here(_))) && self.opening.python_up();
        let mut places = held(&self.opening.sessions.0);
        match places.get(name) {
            Some(Place::Here(here)) => {
                let order = match work.take() {
                    Some(work) => Order::Run(self.asker.clone(), line.clone(), work),
                    None => Order::Hand(self.asker.clone(), line.clone()),
                };
                if here.orders.send(order).is_ok() {
                    return true;
                }
                places.remove(name); // its thread is gone, which only a fault of this program does
            }
            Some(Place::There) if mine || taken => return false,
            Some(Place::There) => _ = places.remove(name), // it left with the server that had it
            None if taken => return false,
            None => {}
        }
        let Some(work) = work.filter(|work| !matches!(work, Work::Close)) else {
            if mine {
                places.insert(name.to_owned(), Place::There);
            }
            return false;
        };
        let state = Arc::new(State { open: AtomicBool::new(false), used: Mutex::new(Instant::now()) });
        let (session, orders) = Session::new(name.to_owned(), self.asker.clone(), self.opening.clone(), state.clone());
        let started = std::thread::Builder::new().name("browser".to_owned()).stack_size(STACK).spawn(move || session.serve());
        if let Err(error) = started {
            say(&format!("no browser session could be served here: {error}"));
            return false;
        }
        let sent = orders.send(Order::Run(self.asker.clone(), line.clone(), work)).is_ok();
        places.insert(name.to_owned(), Place::Here(Here { orders, state }));
        sent
    }

    /// The answer the client waits for, or what the Python server is to have, in order; one given up is nobody's.
    pub fn told(&mut self, told: Told) -> (Option<Line>, Vec<Line>) {
        match told {
            Told::Answer(key, line) => (self.asked.remove(&key).map(|_| line), Vec::new()),
            Told::Over(line, session) => {
                let waited = line.key().is_none_or(|key| self.asked.remove(&key).is_some());
                let session = session.map(|session| Line::notice(TAKEN, &session));
                (None, session.into_iter().chain(waited.then_some(line)).collect())
            }
        }
    }
}

/// The Python server is told of the session it takes over (`galaius.mcp_relay.TAKEN`).
pub const TAKEN: &str = "galaius/browser";

impl Drop for Own {
    fn drop(&mut self) {
        for (id, (_, name)) in std::mem::take(&mut self.asked) {
            self.cancel(&name, id);
        }
        if let Some(Place::Here(here)) = held(&self.opening.sessions.0).remove(&self.asker.name) {
            let _ = here.orders.send(Order::End);
        }
    }
}
