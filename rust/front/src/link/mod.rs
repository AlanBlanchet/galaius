//! `machine link`: this computer's link to its server, held here for as long as the computer is on, and the Python program that
//! answers what comes over it (`galaius.machine.connection.link.behind`), started here and started again when it dies.
//!
//! Here: the connection and when it is tried again, its beats, a pause, a sleep of the computer.  The worker says where the link
//! goes and with which token (`To`), and everything the server reads or is answered: each message goes through word for word.
//! Between the two, one JSON text per line over the worker's input; a line `{"type": "link", …}` is said between them, never to
//! the server, and one the server says is dropped.
//!
//! A worker that dies with nothing asked of it leaves the connection up; with something asked, the connection ends with it, as
//! that of a link in one process does, so the server asks again at the next one.

mod beats;
mod channel;

use std::collections::{HashSet, VecDeque};
use std::ffi::OsString;
use std::io::{BufRead, BufReader, Read, Write};
use std::os::fd::OwnedFd;
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::process::{Child, Command, ExitCode, Stdio};
use std::sync::mpsc::{channel as events, Receiver, RecvTimeoutError, Sender};
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime};

use rustix::time::{clock_gettime, ClockId};
use serde::{Deserialize, Serialize};
use serde_json::json;
use signal_hook::consts::{SIGINT, SIGTERM};

use crate::mcp::relay::say;
use crate::resident::{json as read_json, Resident};
use beats::Beats;
use channel::{Channel, Heard, Out, Pending, To, Trust};

/// `MachineRunner`'s: between two tries; after the server said it restarts, for how long, and up to a second more at random.
const RECONNECT: [u64; 5] = [1, 2, 5, 10, 20];
const RESTART_RETRY: Duration = Duration::from_secs(2);
const RESTART_WINDOW: Duration = Duration::from_secs(180);
/// Refusals of the token in a row that end the link, and failed tries in a row before its page is told why.
const REFUSALS: u32 = 4;
const TOLD_AFTER: usize = 3;
/// Time spent suspended that means the computer slept: a new connection at once, no wait for a ping to fail.
const SLEPT: Duration = Duration::from_secs(10);
/// Without a word of the worker's for this long, a beat with nothing in it proves the link: at once without a worker.
const BEAT: Duration = Duration::from_secs(3);
const BEAT_LATE: Duration = Duration::from_secs(8);
/// How long a stop, or a worker told that the link is over, may take.
const STOP_WITHIN: Duration = Duration::from_secs(6);
/// The worker's exit codes that end the link, as they end a link in one process: done, refused its settings, leaving for a new release,
/// to be started again as this computer is now set up.
const FINAL: [i32; 4] = [0, 2, 75, 76];
/// Workers in a row that lived less than this before the link gives up.
const SHORT_LIFE: Duration = Duration::from_secs(60);
const SHORT_LIVES: usize = 5;
const TICK: Duration = Duration::from_millis(500);
/// What the server says while no worker listens, at most.
const KEPT: usize = 2000;

/// `machine link LINK`: `galaius.machine.connection.link.behind.NativeLink`.
#[derive(Debug, Deserialize)]
pub struct MachineLink {
    /// The worker's command.
    worker: Vec<String>,
    /// There while the owner paused this computer.
    paused: PathBuf,
    /// Taken away as the link ends in order: left there, it says that it died.
    mark: PathBuf,
    /// The certificates the server's is checked against.
    trust: PathBuf,
    agent: String,
}

impl Resident for MachineLink {
    const CALL: [&'static str; 2] = ["machine", "link"];
    const TAKES: &'static str = "LINK";

    fn read(words: &[OsString]) -> Result<Self, String> {
        let [link] = words else { return Err(Self::usage()) };
        read_json(link, "link")
    }

    fn run(self) -> ExitCode {
        let started = Trust::read(&self.trust, self.agent.clone()).and_then(|trust| Link::new(self, trust).map_err(|error| error.to_string()));
        match started {
            Ok(link) => ExitCode::from(link.serve()),
            Err(why) => {
                eprintln!("ERROR: galaius-front: {why}");
                ExitCode::FAILURE
            }
        }
    }
}

enum Event {
    /// A line of worker `n`'s.
    Worker(u64, String),
    /// Worker `n` closed its end.
    Ended(u64),
    /// News of connection `n`.
    Channel(u64, Heard),
    Stop,
}

struct Worker {
    number: u64,
    child: Child,
    /// Written by a thread of its own: one busy for minutes never holds the link.
    into: Sender<String>,
    since: Instant,
    /// It said where the link goes: from then on it is told of the connection.
    asked: bool,
}

enum Up {
    /// Tried again then, once the worker said where to.
    Down(Instant),
    Opening(Channel),
    Open(Channel),
    Paused,
}

struct Link {
    with: MachineLink,
    trust: Arc<Trust>,
    news: Sender<Event>,
    heard: Receiver<Event>,
    pending: Arc<Pending>,
    /// Names this process to the server for its whole life, whatever becomes of its workers (`galaius.machine.peer.seal.INSTANCE`).
    instance: String,
    worker: Option<Worker>,
    /// Counts the workers, and the connections.
    workers: u64,
    channels: u64,
    /// When the next worker starts, none running; and how many in a row ended early.
    next_worker: Instant,
    short_lives: usize,
    to: Option<To>,
    up: Up,
    beats: Option<Beats>,
    /// The hello of this connection went out: before it nothing else does.
    greeted: bool,
    /// When the last message went out.
    said: Instant,
    failures: usize,
    refusals: u32,
    restarting: Option<Instant>,
    /// The server closed the last connection to restart: its next one is told so to the worker.
    restarted: bool,
    /// Why the last try failed.
    failure: String,
    /// What the server said while no worker listened.
    kept: VecDeque<String>,
    /// What it asked and was not answered yet, by its id.
    asked: HashSet<String>,
    /// Time suspended, as of the last look.
    suspended: Duration,
    /// Stopping until then.
    stopping: Option<Instant>,
    /// The server was told why this link ends.
    left: bool,
}

/// What of a message says which question it is, or answers.
#[derive(Deserialize)]
struct Asked {
    #[serde(rename = "type")]
    kind: String,
    command: Option<Id>,
    query: Option<Id>,
    request: Option<Id>,
    result: Option<Answered>,
}

#[derive(Deserialize)]
struct Id {
    id: String,
}

#[derive(Deserialize)]
struct Answered {
    command_id: Option<String>,
    query_id: Option<String>,
    request_id: Option<String>,
}

/// The worker's own word (`{"type": "link", …}`).
#[derive(Deserialize)]
struct Word {
    to: Option<To>,
    /// The connection it had is over for it: a new one, though this one stands.
    #[serde(default)]
    again: bool,
    ping: Option<u64>,
}

/// What the link says to its worker.
#[derive(Serialize)]
#[serde(tag = "state", rename_all = "lowercase")]
enum Told<'a> {
    /// `greeted`: the server had this computer's hello on it already; `restarted`: it closed the one before to restart.
    Up { greeted: bool, restarted: bool },
    Down { code: u16, why: &'a str },
    Pong { ping: u64 },
    Unreachable { why: &'a str },
    Refused,
}

/// A line between the link and its worker, never the server's: whichever says it writes the type first.
fn between(line: &str) -> bool {
    line.starts_with(r#"{"type": "link""#) || line.starts_with(r#"{"type":"link""#)
}

/// How long this computer has been suspended since it started.
fn suspended() -> Duration {
    let read = |clock| Duration::try_from(clock_gettime(clock)).unwrap_or_default();
    read(ClockId::Boottime).saturating_sub(read(ClockId::Monotonic))
}

impl Link {
    fn new(with: MachineLink, trust: Trust) -> std::io::Result<Self> {
        let (news, heard) = events();
        let (mut woken, waker) = UnixStream::pair()?;
        for signal in [SIGTERM, SIGINT] {
            signal_hook::low_level::pipe::register(signal, waker.try_clone()?)?;
        }
        let told = news.clone();
        std::thread::spawn(move || {
            let _waker = waker;
            while matches!(woken.read(&mut [0; 16]), Ok(1..)) {
                let _ = told.send(Event::Stop);
            }
        });
        let now = Instant::now();
        Ok(Self {
            with,
            trust: Arc::new(trust),
            news,
            heard,
            pending: Arc::default(),
            instance: std::fs::read_to_string("/proc/sys/kernel/random/uuid")?.trim().to_owned(),
            worker: None,
            workers: 0,
            channels: 0,
            next_worker: now,
            short_lives: 0,
            to: None,
            up: Up::Down(now),
            beats: None,
            greeted: false,
            said: now,
            failures: 0,
            refusals: 0,
            restarting: None,
            restarted: false,
            failure: String::new(),
            kept: VecDeque::new(),
            asked: HashSet::new(),
            suspended: suspended(),
            stopping: None,
            left: false,
        })
    }

    /// Until it is stopped, or its worker says it is over; the exit code of the process.
    fn serve(mut self) -> u8 {
        loop {
            let over = match self.heard.recv_timeout(TICK) {
                Ok(Event::Stop) => {
                    self.stop();
                    None
                }
                Ok(Event::Worker(number, line)) => {
                    if self.worker.as_ref().is_some_and(|worker| worker.number == number) {
                        self.worker_said(line);
                    }
                    None
                }
                Ok(Event::Ended(number)) => {
                    if self.worker.as_ref().is_some_and(|worker| worker.number == number) {
                        self.worker_ended()
                    } else {
                        None
                    }
                }
                Ok(Event::Channel(number, heard)) => {
                    if number == self.channels {
                        self.channel_said(heard);
                    }
                    None
                }
                Err(RecvTimeoutError::Timeout) => None,
                Err(RecvTimeoutError::Disconnected) => Some(1),
            };
            if let Some(code) = over.or_else(|| self.look()) {
                return self.end(code);
            }
        }
    }

    /// What time brings; Some: the process ends with that code.
    fn look(&mut self) -> Option<u8> {
        let now = Instant::now();
        if self.stopping.is_some_and(|until| now >= until) {
            return Some(0);
        }
        if self.worker.is_none() && self.stopping.is_none() && now >= self.next_worker {
            if let Err(error) = self.start_worker() {
                say(&format!("the program behind this computer's link could not be started: {error}"));
                return Some(1);
            }
        }
        let was = std::mem::replace(&mut self.suspended, suspended());
        let slept = self.suspended.saturating_sub(was) > SLEPT;
        let paused = self.with.paused.exists();
        match &self.up {
            Up::Paused if !paused => (self.up, self.failures, self.restarting) = (Up::Down(now), 0, None),
            Up::Paused => {}
            _ if paused => {
                say("paused from the tray icon; connecting again once resumed");
                self.drop_connection(1000, "paused");
                self.up = Up::Paused;
            }
            Up::Down(_) if slept => self.up = Up::Down(now),
            Up::Opening(_) | Up::Open(_) if slept => {
                say("this computer slept; connecting again now");
                self.drop_connection(1006, "this computer slept");
                self.up = Up::Down(now);
            }
            Up::Down(due) if now >= *due && self.stopping.is_none() => self.try_again(),
            Up::Open(channel) if self.greeted && now - self.said >= if self.worker.is_some() { BEAT_LATE } else { BEAT } => {
                channel.say(Out::Text(json!({"type": "heartbeat", "peer": {"instance": self.instance}}).to_string()));
                self.said = now;
            }
            _ => {}
        }
        None
    }

    fn try_again(&mut self) {
        let Some(to) = self.to.clone() else { return };
        if self.failures == TOLD_AFTER {
            self.word(&Told::Unreachable { why: &self.failure });
        }
        self.channels += 1;
        let (number, news) = (self.channels, self.news.clone());
        let tell = move |heard| _ = news.send(Event::Channel(number, heard));
        match Channel::open(to, self.trust.clone(), self.pending.clone(), tell) {
            Ok(channel) => self.up = Up::Opening(channel),
            Err(error) => self.failed(error.to_string()),
        }
    }

    /// The last try, or the connection, is over: the next one in a while.
    fn failed(&mut self, why: String) {
        self.failure = why;
        let spread = Duration::from_millis(u64::from(SystemTime::now().duration_since(SystemTime::UNIX_EPOCH).map_or(0, |now| now.subsec_millis())));
        let restarting = self.restarting.is_some_and(|since| since.elapsed() < RESTART_WINDOW);
        let delay = if restarting { RESTART_RETRY + spread } else { Duration::from_secs(RECONNECT[self.failures.min(RECONNECT.len() - 1)]) };
        self.failures += 1;
        say(&format!("{}; connecting again in {:.1} s", self.failure, delay.as_secs_f64()));
        self.up = Up::Down(Instant::now() + delay);
    }

    /// The connection ends here, its end told to the worker.
    fn drop_connection(&mut self, code: u16, why: &str) {
        if let Up::Opening(channel) | Up::Open(channel) = std::mem::replace(&mut self.up, Up::Down(Instant::now())) {
            channel.say(Out::Close(None));
            self.channels += 1; // nothing it still says counts
            self.closed(code, why);
        }
    }

    fn closed(&mut self, code: u16, why: &str) {
        self.beats = None;
        self.greeted = false;
        self.kept.clear();
        self.asked.clear();
        self.word(&Told::Down { code, why });
    }

    /// The token was refused, by an answer or a close; whether the link is over with it.
    fn refused(&mut self, how: &str) -> bool {
        self.refusals += 1;
        if self.refusals < REFUSALS {
            say(&format!("machine token refused ({how}, {} of {REFUSALS}): asking again before stopping", self.refusals));
            return false;
        }
        say(&format!("machine token was revoked or rejected ({how}); connection stopped"));
        self.up = Up::Paused; // no further try
        self.word(&Told::Refused); // it says so to the tray and ends, and this process with it
        self.stopping = Some(Instant::now() + STOP_WITHIN);
        true
    }

    fn channel_said(&mut self, heard: Heard) {
        match heard {
            Heard::Open => {
                let Up::Opening(channel) = std::mem::replace(&mut self.up, Up::Paused) else { return };
                self.up = Up::Open(channel);
                (self.failures, self.refusals, self.restarting, self.greeted, self.said) = (0, 0, None, false, Instant::now());
                say(&format!("connected to {}", self.to.as_ref().map_or("", |to| &to.endpoint)));
                self.tell_up();
            }
            Heard::Text(text) => {
                if between(&text) {
                    return;
                }
                if let Ok(asked) = serde_json::from_str::<Asked>(&text) {
                    let screen = asked.kind.starts_with("screen_").then(|| Id { id: "screen".to_owned() }); // its frames ride this connection
                    self.asked.extend(asked.command.or(asked.query).or(asked.request).or(screen).map(|asked| asked.id));
                }
                if self.worker.as_ref().is_some_and(|worker| worker.asked) {
                    self.tell(&text);
                } else if self.kept.len() < KEPT {
                    self.kept.push_back(text);
                } else {
                    self.drop_connection(1006, "nothing here answers");
                }
            }
            Heard::Pong(number) => self.word(&Told::Pong { ping: number }),
            Heard::Closed { code, why } => {
                self.up = Up::Down(Instant::now());
                self.closed(code, &why);
                if matches!(code, 4401 | 4403) && self.refused(&format!("code {code}")) {
                    return;
                }
                if code == 1012 {
                    self.restarted = true;
                    self.restarting.get_or_insert_with(Instant::now);
                }
                let why = if why.is_empty() { String::new() } else { format!(": {why}") };
                self.failed(format!("the connection closed (code {code}{why})"));
            }
            Heard::Refused(status) => {
                if matches!(status, 401 | 403) && self.refused(&format!("HTTP {status}")) {
                    return;
                }
                if matches!(status, 502..=504) {
                    self.restarting.get_or_insert_with(Instant::now);
                }
                self.failed(format!("the server refused the connection: HTTP {status}"));
            }
            Heard::Unreachable(why) => self.failed(why),
        }
    }

    /// The worker is told of the connection there is, and handed what the server said before it listened.
    fn tell_up(&mut self) {
        if self.worker.as_ref().is_some_and(|worker| worker.asked) && matches!(self.up, Up::Open(_)) {
            let restarted = std::mem::take(&mut self.restarted);
            self.word(&Told::Up { greeted: self.greeted, restarted });
            for text in std::mem::take(&mut self.kept) {
                self.tell(&text);
            }
        }
    }

    fn worker_said(&mut self, line: String) {
        if between(&line) {
            match serde_json::from_str::<Word>(&line) {
                Ok(word) => self.worker_asked(word),
                Err(error) => say(&format!("a word of the program behind this link was not understood: {error}")),
            }
            return;
        }
        let Up::Open(channel) = &self.up else { return }; // its connection is over: it is told so
        let said = serde_json::from_str::<Asked>(&line).ok();
        let hello = said.as_ref().is_some_and(|said| said.kind == "hello");
        if hello == self.greeted {
            return; // said for a connection that ended meanwhile, or a new worker's hello on one already made
        }
        if let Some(said) = said {
            let answered = said.result.and_then(|result| result.command_id.or(result.query_id).or(result.request_id));
            if let Some(id) = answered {
                self.asked.remove(&id);
            }
            if said.kind.starts_with("screen_") {
                self.asked.insert("screen".to_owned());
            }
            self.left |= said.kind == "leaving";
        }
        self.pending.add(line.len());
        channel.say(Out::Text(line));
        self.said = Instant::now();
        if hello {
            self.greeted = true;
            self.beats = self.to.as_ref().and_then(|to| Beats::started(to, &self.trust));
        }
    }

    fn worker_asked(&mut self, word: Word) {
        if let Some(number) = word.ping {
            if let Up::Open(channel) = &self.up {
                channel.say(Out::Ping(number));
            }
        }
        let Some(to) = word.to else { return };
        let moved = self.to.as_ref().is_some_and(|before| *before != to);
        self.to = Some(to);
        if let Some(worker) = &mut self.worker {
            worker.asked = true;
        }
        match self.up {
            Up::Opening(_) | Up::Open(_) if word.again || moved => {
                self.drop_connection(1000, "asked again");
                (self.up, self.failures) = (Up::Down(Instant::now()), 0);
            }
            Up::Open(_) => self.tell_up(),
            Up::Down(_) if moved => self.up = Up::Down(Instant::now()),
            _ => {}
        }
    }

    fn start_worker(&mut self) -> std::io::Result<()> {
        let (mine, its) = UnixStream::pair()?;
        let [program, arguments @ ..] = self.with.worker.as_slice() else { return Err(std::io::Error::other("no command")) };
        let child = Command::new(program)
            .args(arguments)
            .stdin(Stdio::from(OwnedFd::from(its)))
            .env("GALAIUS_MACHINE_LINK", &self.instance)
            .spawn()?;
        self.workers += 1;
        let (number, from, news, pending) = (self.workers, mine.try_clone()?, self.news.clone(), self.pending.clone());
        std::thread::Builder::new().name("worker".to_owned()).spawn(move || {
            for line in BufReader::with_capacity(64 << 10, from).lines().map_while(Result::ok) {
                pending.room();
                if news.send(Event::Worker(number, line)).is_err() {
                    return;
                }
            }
            let _ = news.send(Event::Ended(number));
        })?;
        let (into, lines) = events::<String>();
        std::thread::Builder::new().name("to-worker".to_owned()).spawn(move || {
            let mut mine = mine;
            for line in lines {
                if mine.write_all(line.as_bytes()).is_err() {
                    return;
                }
            }
        })?;
        self.worker = Some(Worker { number, child, into, since: Instant::now(), asked: false });
        Ok(())
    }

    fn word(&self, told: &Told) {
        if let Ok(told) = serde_json::to_string(told) {
            self.tell(&told.replacen('{', r#"{"type":"link","#, 1));
        }
    }

    fn tell(&self, line: &str) {
        if let Some(worker) = &self.worker {
            let _ = worker.into.send(format!("{line}\n")); // its end is on its way otherwise
        }
    }

    /// It is over: Some: the link with it, with that code.
    fn worker_ended(&mut self) -> Option<u8> {
        let mut worker = self.worker.take()?;
        let status = worker.child.wait().ok();
        let code = status.and_then(|status| status.code());
        if self.stopping.is_some() {
            return Some(0);
        }
        if let Some(code) = code.filter(|code| FINAL.contains(code)) {
            return u8::try_from(code).ok();
        }
        let how = status.map_or("an unknown end".to_owned(), |status| status.to_string());
        self.short_lives = if worker.since.elapsed() < SHORT_LIFE { self.short_lives + 1 } else { 0 };
        if self.short_lives >= SHORT_LIVES {
            say(&format!("the program behind this computer's link ended {SHORT_LIVES} times in a row as it started ({how}): this link gives up"));
            return Some(1);
        }
        let delay = Duration::from_secs(if self.short_lives == 0 { 0 } else { RECONNECT[self.short_lives - 1] });
        say(&format!("the program behind this computer's link ended ({how}); started again in {} s", delay.as_secs()));
        self.next_worker = Instant::now() + delay;
        if !self.asked.is_empty() {
            self.drop_connection(1006, "");
        }
        None
    }

    /// Asked to stop: the worker says so to the server and ends, and the link with it.
    fn stop(&mut self) {
        if self.stopping.is_some() {
            return;
        }
        self.stopping = Some(Instant::now() + STOP_WITHIN);
        match &self.worker {
            Some(worker) => {
                let child = rustix::process::Pid::from_child(&worker.child);
                let _ = rustix::process::kill_process(child, rustix::process::Signal::TERM);
            }
            None => self.stopping = Some(Instant::now()),
        }
    }

    /// The end of the process: the connection closed, its worker with it.
    fn end(mut self, code: u8) -> u8 {
        if let Up::Open(channel) = &self.up {
            let leaving = (self.stopping.is_some() && self.greeted && !self.left).then(|| json!({"type": "leaving", "why": "stopping"}).to_string());
            channel.say(Out::Close(leaving));
            let until = Instant::now() + Duration::from_secs(2);
            while let Ok(event) = self.heard.recv_timeout(until.saturating_duration_since(Instant::now())) {
                if matches!(event, Event::Channel(number, Heard::Closed { .. }) if number == self.channels) {
                    break;
                }
            }
        }
        if let Some(mut worker) = self.worker.take() {
            let _ = worker.child.kill();
            let _ = worker.child.wait();
        }
        if FINAL.contains(&code.into()) {
            let _ = std::fs::remove_file(&self.with.mark);
        }
        code
    }
}
