//! Who decides what a run needs (`Decide`): today Python processes (`Deciders`), started when something is asked and gone
//! soon after (`galaius.agents.turns.deciding`).

use std::collections::VecDeque;
use std::ffi::OsString;
use std::io::{self, BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{channel, Receiver, RecvTimeoutError, Sender};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::json;

use crate::rest::Told;
use crate::rules::RULES;
use crate::turn::{Start, Turn};

/// What is asked of a run (`deciding.Ask.kind`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Matter {
    /// What it needs now.
    Look,
    /// The same, its turn ended.
    Ended,
    /// Whether the process it rests in is ended for the message waiting behind it.
    Free,
}

/// `deciding.Ask`.
#[derive(Debug, Clone, Serialize)]
pub struct Ask {
    pub run_id: String,
    pub token: String,
    pub kind: Matter,
    pub turn: Option<Turn>,
    pub code: Option<i32>,
    pub stderr: String,
    pub carry: Vec<String>,
}

/// `deciding.Answer`.
#[derive(Debug, Deserialize)]
pub struct Answer {
    pub run_id: String,
    /// None: it waits for what it waited for.
    pub rest: Option<Told>,
    #[serde(default)]
    pub carry: Vec<String>,
    pub gates: Option<serde_json::Value>,
}

/// One line of a decider's.
#[derive(Debug, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Said {
    Start(Start),
    Answer(Answer),
}

/// What a decider said, and which one: a `Start` waits for `started`.
#[derive(Debug)]
pub struct Heard {
    pub from: u64,
    pub said: Said,
}

pub trait Decide {
    /// `ask` answered some time later (`hear`): once, whatever becomes of the decider it is asked of.
    fn ask(&mut self, ask: Ask);

    /// What is said within `patience`.
    fn hear(&mut self, patience: Duration) -> Option<Heard>;

    /// The pid of the child decider `from` asked to start, or why it did not start.
    fn started(&mut self, from: u64, child: io::Result<i32>);
}

/// One Python decider: it answers one ask at a time.
struct Decider {
    id: u64,
    process: Child,
    asks: ChildStdin,
    /// What it is asked now, and how many times that was lost before.
    asked: Option<(Ask, u32)>,
    idle_since: Instant,
}

impl Decider {
    fn say(&mut self, said: &impl Serialize) -> io::Result<()> {
        let mut line = serde_json::to_vec(said)?;
        line.push(b'\n');
        self.asks.write_all(&line)
    }
}

/// An ask waiting for a decider: not before `at`, `lost` times already lost with the decider it was asked of.
struct Waiting {
    ask: Ask,
    at: Instant,
    lost: u32,
}

pub struct Deciders {
    python: OsString,
    at_work: Vec<Decider>,
    waiting: VecDeque<Waiting>,
    next_id: u64,
    said: Receiver<(u64, Option<String>)>,
    says: Sender<(u64, Option<String>)>,
}

impl Deciders {
    pub fn of(python: OsString) -> Self {
        let (says, said) = channel();
        Self { python, at_work: Vec::new(), waiting: VecDeque::new(), next_id: 0, said, says }
    }

    fn start(&mut self) -> io::Result<Decider> {
        let mut process =
            Command::new(&self.python).args(["-P", "-m", "galaius.agents.agent_queue", "--decide"]).stdin(Stdio::piped()).stdout(Stdio::piped()).spawn()?;
        let (Some(asks), Some(answers)) = (process.stdin.take(), process.stdout.take()) else { return Err(io::ErrorKind::BrokenPipe.into()) };
        self.next_id += 1;
        let (id, says) = (self.next_id, self.says.clone());
        std::thread::spawn(move || {
            for line in BufReader::new(answers).lines() {
                let Ok(line) = line else { break };
                if says.send((id, Some(line))).is_err() {
                    return;
                }
            }
            let _ = says.send((id, None));
        });
        Ok(Decider { id, process, asks, asked: None, idle_since: Instant::now() })
    }

    fn again(&mut self, ask: Ask, lost: u32) {
        let pause = RULES.hub.decider_retry_seconds * f64::from(1_u32 << lost.min(5));
        self.waiting.push_back(Waiting { ask, at: Instant::now() + Duration::from_secs_f64(pause), lost: lost + 1 });
    }

    /// Hands each ask that is due to a decider with nothing asked, starting one while fewer than allowed run; lets go of
    /// those with nothing left to answer.
    fn tend(&mut self) {
        while let Some(due) = self.waiting.iter().position(|waiting| waiting.at <= Instant::now()) {
            let free = match self.at_work.iter().position(|decider| decider.asked.is_none()) {
                Some(free) => free,
                None if self.at_work.len() >= RULES.hub.deciders_max => return,
                None => match self.start() {
                    Ok(decider) => {
                        self.at_work.push(decider);
                        self.at_work.len() - 1
                    }
                    Err(error) => {
                        eprintln!("galaius-front: cannot start {}: {error}", std::path::Path::new(&self.python).display());
                        if let Some(Waiting { ask, lost, .. }) = self.waiting.remove(due) {
                            self.again(ask, lost);
                        }
                        continue;
                    }
                },
            };
            let Some(Waiting { ask, lost, .. }) = self.waiting.remove(due) else { return };
            let decider = &mut self.at_work[free];
            // One that went away meanwhile is heard of by its reader, which gives the ask back.
            let _ = decider.say(&ask);
            decider.asked = Some((ask, lost));
        }
        let idle = Duration::from_secs_f64(RULES.hub.decider_idle_seconds);
        let (kept, done) = self.at_work.drain(..).partition(|decider| decider.asked.is_some() || decider.idle_since.elapsed() < idle);
        self.at_work = kept;
        done.into_iter().for_each(retire);
    }
}

/// Ends a decider: its asks closed, it leaves by itself; collected apart, as that may take a moment.
fn retire(decider: Decider) {
    let Decider { asks, mut process, .. } = decider;
    drop(asks);
    std::thread::spawn(move || process.wait());
}

impl Decide for Deciders {
    fn ask(&mut self, ask: Ask) {
        self.waiting.push_back(Waiting { ask, at: Instant::now(), lost: 0 });
    }

    fn hear(&mut self, patience: Duration) -> Option<Heard> {
        self.tend();
        let (from, line) = match self.said.recv_timeout(patience) {
            Ok(said) => said,
            Err(RecvTimeoutError::Timeout | RecvTimeoutError::Disconnected) => return None,
        };
        let at = self.at_work.iter().position(|decider| decider.id == from)?; // one let go of closing its answers
        let said = line.map(|line| serde_json::from_str::<Said>(&line));
        match said {
            Some(Ok(said)) => {
                if matches!(said, Said::Answer(_)) {
                    let decider = &mut self.at_work[at];
                    (decider.asked, decider.idle_since) = (None, Instant::now());
                }
                Some(Heard { from, said })
            }
            gone => {
                // It went away, or says what this build cannot read: what it was asked is asked again.
                if let Some(Err(error)) = gone {
                    eprintln!("galaius-front: unreadable answer: {error}");
                }
                let mut decider = self.at_work.remove(at);
                if let Some((ask, lost)) = decider.asked.take() {
                    self.again(ask, lost);
                }
                retire(decider);
                None
            }
        }
    }

    fn started(&mut self, from: u64, child: io::Result<i32>) {
        let Some(decider) = self.at_work.iter_mut().find(|decider| decider.id == from) else { return };
        let said = match child {
            Ok(pid) => json!({"pid": pid}),
            Err(error) => json!({"errno": error.raw_os_error().unwrap_or(0), "error": error.to_string()}),
        };
        let _ = decider.say(&said); // one gone is heard of by its reader
    }
}
