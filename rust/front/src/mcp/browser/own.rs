//! One connection's own browser session as its relay sees it: which calls it answers, which ones the Python server answers on that
//! same session, and where the session is.

use std::collections::{HashMap, HashSet};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex};

use serde::Deserialize;
use serde_json::{Map, Value};

use super::session::Session;
use super::steps::{Batch, Visit};
use crate::mcp::relay::{say, Ahead, Event, Line};
use crate::mcp::serve::held;

/// The session parameter's default: the caller's own (`core._AUTO_SESSION`), and so the mark of a tool that acts on one.
const AUTO: &str = "auto";
/// A session's thread waits for the driver and holds no deep call.
const STACK: usize = 512 << 10;

/// What the session's thread hears, the driver's words included: one queue, so it can wait for all of them at once.
pub enum Order {
    Run(Line, Work),
    /// This call is the Python server's to answer: it takes the session over first.
    Hand(Line),
    /// The call under this id is not waited for any more.
    Cancel(String),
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

/// What every session of this server is opened with.
#[derive(Clone)]
pub struct Opening {
    /// Prints whether a caller may use a browser here, and with what (`galaius.mcp.own_browser`).
    pub asks: Vec<String>,
    pub shown: Arc<Shown>,
    /// The folder a session taken over is handed through: this user's alone.
    pub folder: Arc<std::path::Path>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Place {
    /// Here, open or not yet.
    Here,
    /// With the Python server, for as long as this client is connected to it.
    There,
}

pub struct Own {
    /// The session's name, said in every answer.
    name: String,
    caller: Value,
    /// The tools that act on a session, of those this client was told of; `run_actions` is answered here only when it is one.
    tools: HashSet<String>,
    place: Place,
    opening: Opening,
    events: Sender<Event>,
    orders: Option<Sender<Order>>,
    open: Arc<AtomicBool>,
    /// The ids of the calls the session's thread has not answered.
    asked: HashMap<String, Line>,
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
    Here(Work),
    /// The Python server's, on the caller's own session.
    Session,
    /// The Python server's, and nothing to do with that session.
    Other,
}

impl Own {
    pub fn new(name: String, caller: Value, told: &Ahead, opening: Opening, events: Sender<Event>) -> Self {
        let tools = told.tools().filter(|tool| tool.takes_default(AUTO)).map(|tool| tool.name).collect();
        Self { name, caller, tools, place: Place::Here, opening, events, orders: None, open: Arc::default(), asked: HashMap::new() }
    }

    pub fn name(&self) -> &str {
        &self.name
    }

    /// Whether a move of the client would lose something here.
    pub fn busy(&self) -> bool {
        !self.asked.is_empty() || self.open.load(Ordering::Acquire)
    }

    /// The connection to the Python server ended, and the session it held with it.
    pub fn back(&mut self) {
        self.place = Place::Here;
    }

    pub fn takes(&mut self, line: Line) -> Taken {
        if line.method() == Some("notifications/cancelled") {
            return self.cancelled(line);
        }
        if line.method() != Some("tools/call") || self.place == Place::There {
            return Taken::Python(line);
        }
        let call = line.body().remove("params").and_then(|params| serde_json::from_value::<Call>(params).ok());
        let order = match call.map_or(Takes::Session, |call| self.place_of(call)) {
            Takes::Here(work) => Order::Run(line.clone(), work),
            Takes::Session if self.orders.is_some() => Order::Hand(line.clone()),
            Takes::Session => {
                self.place = Place::There;
                return Taken::Python(line);
            }
            Takes::Other => return Taken::Python(line),
        };
        if !self.sent(order) {
            self.place = Place::There;
            return Taken::Python(line);
        }
        self.asked.extend(line.key().map(|key| (key, line)));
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
        let slot = if call.name == "session" { "name" } else { "session" };
        match arguments.remove(slot) {
            None => {}
            Some(Value::String(named)) if named == AUTO || named == self.name => {}
            Some(Value::String(_)) => return Takes::Other,
            Some(_) => return Takes::Session,
        }
        let work = match call.name.as_str() {
            "run_actions" => Batch::read(arguments).map(Work::Run),
            "navigate" => Visit::read(arguments).map(Work::Visit),
            // With none open here, the Python server's list is whole, and takes nothing over.
            "session" if self.orders.is_none() && arguments.get("action").is_none_or(|action| action == "list") => return Takes::Other,
            // Nothing open here says the Python server is the one to know: it lists its own beside.
            "session" if arguments.len() == 1 && arguments["action"] == "close" && self.orders.is_some() => Some(Work::Close),
            _ => None,
        };
        work.map_or(Takes::Session, Takes::Here)
    }

    /// The call its client gave up is answered as the Python server does, and stopped.
    fn cancelled(&mut self, line: Line) -> Taken {
        let id = line.body().remove("params").and_then(|mut params| params.get_mut("requestId").map(Value::take)).map(|id| id.to_string());
        let Some((id, call)) = id.and_then(|id| self.asked.remove_entry(&id)) else { return Taken::Python(line) };
        self.sent(Order::Cancel(id));
        Taken::Answered(call.refused(0, "Request cancelled"))
    }

    /// False: no session can be had here.
    fn sent(&mut self, order: Order) -> bool {
        let orders = match &self.orders {
            Some(orders) => orders,
            None => {
                self.open = Arc::default();
                let (session, orders) = Session::new(self.name.clone(), self.caller.clone(), self.opening.clone(), self.events.clone(), self.open.clone());
                let started = std::thread::Builder::new().name("browser".to_owned()).stack_size(STACK).spawn(move || session.serve());
                if let Err(error) = started {
                    say(&format!("no browser session could be served here: {error}"));
                    return false;
                }
                self.orders.insert(orders)
            }
        };
        orders.send(order).is_ok()
    }

    /// The answer the client waits for, or what the Python server is to have, in order; one given up is nobody's.
    pub fn told(&mut self, told: Told) -> (Option<Line>, Vec<Line>) {
        match told {
            Told::Answer(key, line) => (self.asked.remove(&key).map(|_| line), Vec::new()),
            Told::Over(line, session) => {
                self.place = Place::There;
                self.ended();
                let waited = line.key().is_none_or(|key| self.asked.remove(&key).is_some());
                let session = session.map(|session| Line::notice(TAKEN, &session));
                (None, session.into_iter().chain(waited.then_some(line)).collect())
            }
        }
    }

    /// Nothing more is asked of the session's thread.
    fn ended(&mut self) {
        if let Some(orders) = self.orders.take() {
            let _ = orders.send(Order::End);
        }
    }
}

/// The Python server is told of the session it takes over (`galaius.mcp_relay.TAKEN`).
pub const TAKEN: &str = "galaius/browser";

impl Drop for Own {
    fn drop(&mut self) {
        self.ended();
    }
}
