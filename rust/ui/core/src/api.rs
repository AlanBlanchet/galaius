//! The /v1 answers a galaius UI reads, as their wire shapes (galaius-core's `Bootstrap`, `TranscriptItem`; the
//! conversation list and stream windows). Only the fields a view draws are modelled; every other field is passed over,
//! and a word this client does not know yet reads as `Other` instead of failing the whole answer.

use std::collections::BTreeMap;

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

use crate::client::{encode, Ask, Body, Error, Server, FIRST_PAGE, HOLD_SECONDS, LIST_PAGE};
use crate::platform::Reply;

#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
pub struct Account {
    pub account_id: String,
    pub email: String,
    #[serde(default)]
    pub display_name: Option<String>,
    /// The language they read Galaius in.
    #[serde(default)]
    pub locale: Option<String>,
}

impl Account {
    /// Their name, else their address.
    pub fn name(&self) -> &str {
        self.display_name.as_deref().unwrap_or(&self.email)
    }
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Workspace {
    pub workspace_id: String,
    pub name: String,
}

/// `GET /v1/bootstrap`.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Bootstrap {
    pub account: Account,
    pub workspaces: Vec<Workspace>,
    pub current_workspace_id: String,
    pub csrf_token: String,
    #[serde(deserialize_with = "instant")]
    pub session_expires_at: DateTime<Utc>,
}

/// galaius-core `RunState`: how every reader says where a run stands.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum RunState {
    Working,
    Waiting,
    Done,
    Failed,
    Stopped,
    Lost,
    #[serde(other)]
    Other,
}

impl RunState {
    pub fn ended(self) -> bool {
        matches!(self, Self::Done | Self::Failed | Self::Stopped | Self::Lost)
    }
}

/// One row of `GET /v1/workspaces/{w}/project-conversations`.
#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
pub struct Conversation {
    pub run_id: String,
    pub title: String,
    pub state: RunState,
    pub started_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
    #[serde(default)]
    pub last: String,
    #[serde(default)]
    pub last_at: Option<DateTime<Utc>>,
    #[serde(default)]
    pub machine_name: Option<String>,
    /// The PC it ran on (a PC conversation): its stream is read there when the by-id read no longer finds it.
    #[serde(default)]
    pub machine_id: Option<String>,
    /// The PC its runs are on now.
    #[serde(default)]
    pub host_id: Option<String>,
    /// Its PC was removed from galaius (its lines are read nowhere now), or is not connected.
    #[serde(default)]
    pub pc_removed: bool,
    #[serde(default)]
    pub pc_off: bool,
    #[serde(default)]
    pub agents: Option<u32>,
    /// The program it runs (`claude`, `codex`).
    #[serde(default)]
    pub provider: Option<String>,
    /// Why it ended, when it says (`usage_limit`, `capped`, `stopped`…): a row says that, never the vendor's status line.
    #[serde(default)]
    pub ended_why: Option<String>,
    /// The projects it is in, by id.
    #[serde(default)]
    pub projects: Vec<String>,
    /// An agent started it, not a person.
    #[serde(default)]
    pub by_agents: bool,
    /// He may read it, not write in it.
    #[serde(default)]
    pub read_only: bool,
    /// The runs it went on through, the newest by its id.
    #[serde(default)]
    pub parts: Vec<Part>,
    #[serde(default)]
    pub latest: Option<String>,
    /// The runs at work under it.
    #[serde(default)]
    pub at_work: Vec<String>,
}

/// One of the runs a conversation went on through.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize, Serialize)]
pub struct Part {
    pub run_id: String,
}

impl Conversation {
    /// `run`, which another screen names `title`: all that is known of it until its row is read.
    pub fn named(run: String, title: String) -> Self {
        let now = Utc::now();
        Self {
            run_id: run,
            title,
            state: RunState::Other,
            started_at: now,
            updated_at: now,
            last: String::new(),
            last_at: None,
            machine_name: None,
            machine_id: None,
            host_id: None,
            pc_removed: false,
            pc_off: false,
            agents: None,
            provider: None,
            ended_why: None,
            projects: Vec::new(),
            by_agents: false,
            read_only: false,
            parts: Vec::new(),
            latest: None,
            at_work: Vec::new(),
        }
    }

    /// The run it is read and written in: the last it went on through.
    pub fn open_as(&self) -> &str {
        self.latest.as_deref().unwrap_or(&self.run_id)
    }

    /// Whether `run` is it, or one of the runs it went on through.
    pub fn is(&self, run: &str) -> bool {
        self.run_id == run || self.latest.as_deref() == Some(run) || self.parts.iter().any(|part| part.run_id == run)
    }

    /// When it last moved: its last line, else its record.
    pub fn moved_at(&self) -> DateTime<Utc> {
        self.last_at.unwrap_or(self.updated_at)
    }
}

/// galaius-core `TranscriptItem` kinds.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum ItemKind {
    Said,
    Final,
    Stated,
    Step,
    Sent,
    Check,
    Error,
    Compacted,
    /// A message its machinery sent, not a person: a task's end, a resume (`TranscriptItem::plain`).
    Notice,
    #[default]
    #[serde(other)]
    Other,
}

/// Who writes to a conversation without being a person nor an agent, and what a background task's end opens with
/// (« task-notice:completed »).
const MACHINERY: [&str; 9] = ["cut-resume", "folder-restored", "hand-over", "limit-resume", "login-resume", "message-expiry", "placed-elsewhere", "silence-watch", "spawn-line"];
pub const TASK_NOTICE: &str = "task-notice:";
/// The words of « Resume », sent as his.
pub const RESUMED: &str = "Resumed after your run was cut (";
/// What an agent with nothing to say ends its turn on.
const NO_REPLY: [&str; 3] = ["[no reply]", "No response requested.", "No response requested"];

/// galaius-core `TranscriptItem`: one line of a run as a person reads it.
#[derive(Debug, Clone, Default, PartialEq, Deserialize, Serialize)]
pub struct TranscriptItem {
    /// The line's name, given by the server from the run's record: the same whichever read hands it over (`merge`).
    #[serde(default)]
    pub id: String,
    /// Which writing of the line it is: the highest is the newest.
    #[serde(default, skip_serializing_if = "unset")]
    pub version: u64,
    /// The first line that gave this answer, which an end-of-turn check sent back: this one takes its place.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub replaces: String,
    /// Its words are still being written.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub writing: bool,
    pub at: f64,
    pub kind: ItemKind,
    pub text: String,
    #[serde(default)]
    pub tool: Option<String>,
    #[serde(default)]
    pub input: String,
    /// His message's own id (a `sent` line): the same message read again is known by it, whatever its clock says.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub message_id: Option<String>,
    /// The pictures and files it shows, sends or made.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub media: Vec<Media>,
}

fn unset(version: &u64) -> bool {
    *version == 0
}

impl TranscriptItem {
    /// It under a name: its own, or, from a server (or a page kept) that names none, what it is made of.
    pub(crate) fn named(mut self) -> Self {
        if self.id.is_empty() {
            self.id = format!("{:?}:{:x}:{}:{}:{}", self.kind, self.at.to_bits(), self.tool.as_deref().unwrap_or_default(), self.input, self.text);
        }
        self
    }

    /// Whether a person wrote it into the run: a sender said is another agent, or the machinery.
    pub fn by_person(&self) -> bool {
        self.kind == ItemKind::Sent && (self.input.is_empty() || self.input == "operator")
    }

    /// It as a person reads it: « sent » is what someone wrote to him or he wrote; the machinery's messages are notices, another
    /// agent's a step of the work.
    fn plain(mut self) -> Self {
        if self.kind != ItemKind::Sent {
            // The mark of a turn that asks nothing more, left under its words: the words alone.
            if let Some((words, last)) = self.text.trim_end().rsplit_once('\n').filter(|(words, _)| !words.trim().is_empty()) {
                if matches!(self.kind, ItemKind::Said | ItemKind::Stated | ItemKind::Final) && NO_REPLY.iter().any(|none| none.eq_ignore_ascii_case(last.trim())) {
                    self.text = words.trim_end().to_owned();
                }
            }
            return self;
        }
        if self.input.starts_with(TASK_NOTICE) || MACHINERY.contains(&self.input.as_str()) || self.text.trim_start().starts_with(RESUMED) {
            self.kind = ItemKind::Notice;
        } else if !self.by_person() {
            self.kind = ItemKind::Step;
            self.tool = Some("received".into());
            self.media.clear();
        }
        self
    }

    /// The end of a turn its agent said nothing in.
    pub fn silent(&self) -> bool {
        let said = self.text.trim();
        matches!(self.kind, ItemKind::Said | ItemKind::Stated | ItemKind::Final) && self.media.is_empty() && (said.is_empty() || NO_REPLY.iter().any(|none| none.eq_ignore_ascii_case(said)))
    }

    /// Whether its words are drawn as a document.
    pub fn reads(&self) -> bool {
        matches!(self.kind, ItemKind::Sent | ItemKind::Final | ItemKind::Said | ItemKind::Stated | ItemKind::Error)
    }
}

/// galaius-core `TranscriptMedia`: a picture or a file of a line, and where its bytes are read.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize, Serialize)]
pub struct Media {
    /// Its key among the run's.
    pub name: String,
    /// Its name as it is shown.
    pub label: String,
    #[serde(default)]
    pub kind: MediaKind,
    /// The address that serves it; "" for the server's own copy of the run.
    #[serde(default)]
    pub src: String,
    #[serde(default)]
    pub size: Option<u64>,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum MediaKind {
    #[default]
    Image,
    #[serde(other)]
    File,
}

impl Media {
    /// What asks for its bytes, as `run` shows it.
    pub fn bytes(&self, run: &str) -> Bytes {
        Bytes::at(if self.src.is_empty() { format!("/agent-runs/{}/media/{}", encode(run), encode(&self.name)) } else { self.src.trim_start_matches("/v1").to_owned() })
    }
}

/// The bytes at an address under `/v1`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Bytes(String, bool);

impl Bytes {
    pub fn at(path: String) -> Self {
        Self(path, false)
    }

    /// The same, small and drawn at every start: kept.
    pub fn kept(path: String) -> Self {
        Self(path, true)
    }

    /// The same by its whole address; None: `server` does not hold it.
    pub fn of(address: &str, server: &Server) -> Option<Self> {
        let place = address.strip_prefix(server.origin()).unwrap_or(address);
        place.strip_prefix("/v1").filter(|path| path.starts_with('/')).map(|path| Self::at(path.to_owned()))
    }
}

impl Ask for Bytes {
    type Answer = Vec<u8>;

    fn path(&self) -> String {
        self.0.clone()
    }

    fn keeps(&self) -> bool {
        self.1
    }

    fn read(reply: Reply) -> Result<Vec<u8>, Error> {
        Ok(reply.body)
    }
}

/// The most one file may weigh, as the platform's page says it (`FILE_BYTES`, core/attach/attachFiles.ts).
pub const FILE_BYTES: u64 = 100 * 1024 * 1024;

/// A file he gives, on its way to the server (`PUT …/files`): a message then names it by its key.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Upload {
    pub workspace: String,
    pub name: String,
    pub bytes: Vec<u8>,
}

/// A file the server keeps, as a message names it.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize, Serialize)]
pub struct Attached {
    pub key: String,
    pub name: String,
}

impl Ask for Upload {
    type Answer = Attached;

    fn path(&self) -> String {
        format!("/workspaces/{}/files?name={}", encode(&self.workspace), encode(&self.name))
    }

    fn body(&self) -> Option<Body> {
        Some(Body::File(self.bytes.clone()))
    }
}

/// What he said, to be written down.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Transcribe {
    pub workspace: String,
    pub sound: Vec<u8>,
    /// Sent again, it is the same use, paid once.
    pub key: String,
}

/// What was written down of it, and what that cost (None: not known).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Said {
    pub text: String,
    #[serde(default)]
    pub seconds: Option<f64>,
    #[serde(default)]
    pub cost_usd: Option<f64>,
}

impl Ask for Transcribe {
    type Answer = Said;

    fn path(&self) -> String {
        format!("/workspaces/{}/transcriptions", encode(&self.workspace))
    }

    fn body(&self) -> Option<Body> {
        Some(Body::Sound(self.sound.clone()))
    }

    fn key(&self) -> Option<&str> {
        Some(&self.key)
    }
}

/// Whether the server can write down what he says now, with whom, and why it cannot.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Hears {
    pub ready: bool,
    #[serde(default)]
    pub provider_name: Option<String>,
    #[serde(default)]
    pub reason: Option<String>,
}

/// A window of a run's stream: a PC's, or the mirror's (whose cold read says its lines as `transcript`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct StreamWindow {
    #[serde(default)]
    pub cursor: Option<i64>,
    #[serde(default)]
    pub items: Vec<TranscriptItem>,
    #[serde(default)]
    pub transcript: Vec<TranscriptItem>,
    #[serde(default)]
    pub seen: Option<String>,
    /// A cold read from inside a long run: the byte its first line starts at, the older page just before it (a PC says
    /// `before`, the mirror `transcript_before`); absent: the run's start is in the window.
    #[serde(default)]
    pub before: Option<i64>,
    #[serde(default)]
    pub transcript_before: Option<i64>,
}

impl StreamWindow {
    /// Where its older lines are asked from (None: it holds the run's start).
    pub fn older(&self) -> Option<i64> {
        self.before.or(self.transcript_before)
    }

    /// Its lines: a cold mirror read says them as `transcript`, every other read as `items`.
    /// `opens`: a cold read; the message a run opens on is what it was asked, whoever asked.
    pub fn lines(self, opens: bool) -> Vec<TranscriptItem> {
        let begins = opens && self.older().is_none();
        let lines = if self.items.is_empty() { self.transcript } else { self.items };
        plain(lines, begins)
    }
}

/// `lines` as a person reads them; `begins`: they hold the run's start.
fn plain(lines: Vec<TranscriptItem>, begins: bool) -> Vec<TranscriptItem> {
    let opening = lines.iter().position(|line| line.kind != ItemKind::Other).filter(|at| begins && !lines[*at].input.starts_with(TASK_NOTICE));
    lines.into_iter().enumerate().map(|(at, line)| if Some(at) == opening { line } else { line.plain() }).collect()
}

/// `GET …/{run}/transcript?before=`: the lines just older than a byte, oldest first, and the byte to ask next (None: the
/// run's start).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct TranscriptPage {
    #[serde(default)]
    pub items: Vec<TranscriptItem>,
    #[serde(default)]
    pub before: Option<i64>,
}

impl TranscriptPage {
    pub fn lines(self) -> Vec<TranscriptItem> {
        plain(self.items, self.before.is_none())
    }
}

/// `GET …/project-conversations/count`: how many rows the list holds in all (its search the same).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
pub struct ConversationCount {
    pub count: u64,
}

/// `GET /v1/workspaces/{w}/project-conversations/{run}/events?page=`: the first window, and the channel that answered it
/// (`machine_id`: one of his PCs; null: the server's mirror).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct StreamPage {
    /// The run it is the page of: a conversation goes on through several.
    #[serde(default)]
    pub run_id: String,
    #[serde(default)]
    pub machine_id: Option<String>,
    pub events: StreamWindow,
}

/// Where a run's stream is read on after its first window.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Channel {
    Pc(String),
    Mirror,
}

impl From<Option<String>> for Channel {
    fn from(machine: Option<String>) -> Self {
        machine.map_or(Self::Mirror, Self::Pc)
    }
}

impl Channel {
    /// Where `run` is read and written to on it.
    fn path(&self, workspace: &str, run: &str) -> String {
        match self {
            Self::Pc(machine) => format!("/workspaces/{}/machines/{}/agents/{}", encode(workspace), encode(machine), encode(run)),
            Self::Mirror => format!("/agent-runs/{}", encode(run)),
        }
    }
}

/// Steps asked in one read of a run's record.
const FACTS: usize = 500;

/// What a run's record says of one of its steps: how it went (None: still at work), and its size.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct StepFact {
    pub at: f64,
    pub kind: String,
    pub tool: Option<String>,
    pub ok: Option<bool>,
    /// A step that never ran: a rule or its person said no.
    pub refused: bool,
    pub lines: Option<u64>,
    pub added: Option<u64>,
    pub removed: Option<u64>,
}

/// A step as its run's page reads it: with the texts it was given and returned.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct StepRead {
    /// Its number in its run.
    #[serde(default)]
    pub index: usize,
    pub at: f64,
    pub kind: String,
    #[serde(default)]
    pub tool: Option<String>,
    /// None: still at work.
    #[serde(default)]
    pub ok: Option<bool>,
    #[serde(default)]
    pub input: Option<StepText>,
    #[serde(default)]
    pub output: Option<StepText>,
    /// What it did, in words.
    #[serde(default)]
    pub title: String,
    /// The run it started.
    #[serde(default)]
    pub child_run_id: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize)]
pub struct StepText {
    pub text: String,
    /// Longer than said here.
    #[serde(default)]
    pub clipped: bool,
}

/// A stretch of a run's steps.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct StepsRead {
    #[serde(default)]
    pub steps: Vec<StepRead>,
}

/// The questions a UI asks: each a struct of what it needs, its path and the type of its answer. `@kept`: its last answer
/// is kept (`Ask::keeps`); with a field in brackets, only while that one says nothing.
macro_rules! asks {
    (@keeps $ask:ident) => { false };
    (@keeps $ask:ident kept) => { true };
    (@keeps $ask:ident kept $unless:ident) => { $ask.$unless.is_none() };
    ($($(#[$doc:meta])* $(@$kept:ident $(($unless:ident))?)? $name:ident { $($field:ident: $type:ty),* $(,)? } -> $answer:ty = |$ask:ident| $path:expr;)*) => {$(
        $(#[$doc])*
        #[derive(Debug, Clone, PartialEq)]
        pub struct $name { $(pub $field: $type),* }

        impl Ask for $name {
            type Answer = $answer;

            fn path(&self) -> String {
                let $ask = self;
                $path
            }

            fn keeps(&self) -> bool {
                let _ask = self;
                asks!(@keeps _ask $($kept $($unless)?)?)
            }
        }
    )*};
}

/// `GET /v1/bootstrap`: who signed in.
#[derive(Debug, Clone, Copy)]
pub struct Boot;

impl Ask for Boot {
    type Answer = Bootstrap;

    fn path(&self) -> String {
        "/bootstrap".into()
    }
}

/// What he asked in a conversation, and where it stands.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Request {
    pub words: String,
    /// `answered`, `working`, `not_sent`; None: unanswered.
    #[serde(default)]
    pub state: Option<String>,
    pub entry: Entry,
}

/// Where a message stands in its conversation.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Entry {
    pub run: String,
    pub at: f64,
}

/// A page of his requests, the newest last; `next`: where the page before it starts.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct RequestPage {
    pub items: Vec<Request>,
    #[serde(default)]
    pub next: Option<String>,
}

/// How one line of what is planned stands.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Standing {
    Todo,
    Doing,
    Waiting,
    Done,
    Ended,
    Stopped,
    #[serde(other)]
    Other,
}

/// One line of what is planned for his newest request.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Planned {
    pub words: String,
    pub state: Standing,
    /// What it waits for, and the wait as its agent said it.
    #[serde(default)]
    pub waits_on: String,
    #[serde(default)]
    pub caption: String,
    /// When its state began.
    #[serde(default, deserialize_with = "moment")]
    pub since: Option<f64>,
    /// Who does it, and the conversation it is done in.
    #[serde(default)]
    pub who: String,
    #[serde(default)]
    pub run: Option<String>,
}

/// What works on his newest request.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Turn {
    /// The seconds it was worked on, true at the request's `worked_as_of`.
    #[serde(default)]
    pub clock_s: Option<f64>,
    #[serde(default)]
    pub request: Option<Worked>,
    #[serde(default)]
    pub lines: Vec<Planned>,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Worked {
    pub entry: Entry,
    #[serde(default, deserialize_with = "moment")]
    pub worked_as_of: Option<f64>,
    /// Someone acts on it now: the seconds go on.
    #[serde(default)]
    pub acting: Option<bool>,
}

impl Turn {
    /// The seconds it was worked on at `now`; None until some are.
    pub fn worked(&self, now: f64) -> Option<f64> {
        let (seconds, request) = (self.clock_s?, self.request.as_ref()?);
        let acting = request.acting.unwrap_or(false);
        let gone = request.worked_as_of.filter(|_| acting).map_or(0.0, |at| (now - at).max(0.0));
        (acting || seconds >= 1.0).then_some(seconds + gone)
    }
}

/// An agent at work on a computer.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Worker {
    pub run_id: String,
    pub name: String,
    #[serde(default)]
    pub role: Option<String>,
    #[serde(default)]
    pub task: Option<String>,
    #[serde(default)]
    pub state: Option<RunState>,
    #[serde(default)]
    pub status: Option<RunState>,
    #[serde(default, deserialize_with = "moment")]
    pub started_at: Option<f64>,
    #[serde(default, deserialize_with = "moment")]
    pub last_at: Option<f64>,
    /// Its role in his words.
    #[serde(default)]
    pub label: Option<String>,
    #[serde(default, rename = "use")]
    pub uses: Option<Uses>,
}

impl Worker {
    /// Where it stands, as whoever told of it says.
    pub fn stands(&self) -> Option<RunState> {
        self.state.or(self.status)
    }

    /// What it is, in his words: « App engineer ».
    pub fn called(&self) -> String {
        let role = self.role.as_deref().unwrap_or(&self.name);
        self.label.clone().filter(|label| !label.trim().is_empty()).unwrap_or_else(|| {
            let words = role.replace(['-', '_'], " ");
            let mut letters = words.chars();
            letters.next().map(|first| first.to_uppercase().chain(letters).collect()).unwrap_or_default()
        })
    }

    /// What it does, without the file its order is written in (« … — /home/… »).
    pub fn does(&self) -> &str {
        let said = self.task.as_deref().unwrap_or(if self.role.is_some() && self.role.as_ref() != Some(&self.name) { &self.name } else { "" });
        said.split_once(" — /").map_or(said, |(said, _)| said)
    }
}

/// A date as the server writes it (« 2026-12-31T01:45:00.5Z », « …+01:00 »), read by its digits: a page carries no other reader of
/// dates for the one it needs.
pub(crate) fn instant<'de, D: serde::Deserializer<'de>>(read: D) -> Result<DateTime<Utc>, D::Error> {
    let said = String::deserialize(read)?;
    written(&said).ok_or_else(|| serde::de::Error::custom("not a date"))
}

fn written(said: &str) -> Option<DateTime<Utc>> {
    // « +262142-12-31 »: a year of more than four digits (the last date there is) carries its sign.
    let (year, said) = match said.strip_prefix('+') {
        Some(long) => long.split_at_checked(long.find('-')?)?,
        None => said.split_at_checked(4)?,
    };
    let year = Some(year).filter(|year| year.bytes().all(|one| one.is_ascii_digit()))?.parse().ok()?;
    let number = |from: usize, to: usize| said.get(from..to).filter(|digits| digits.bytes().all(|one| one.is_ascii_digit()))?.parse::<u32>().ok();
    let marks = said.as_bytes();
    if marks.len() < 16 || (marks[0], marks[3], marks[9], marks[12]) != (b'-', b'-', b':', b':') || !matches!(marks[6], b'T' | b't' | b' ') {
        return None;
    }
    let day = chrono::NaiveDate::from_ymd_opt(year, number(1, 3)?, number(4, 6)?)?;
    let rest = said.get(15..)?;
    let zone = rest.trim_start_matches(|one: char| one == '.' || one.is_ascii_digit());
    let digits = rest[..rest.len() - zone.len()].trim_start_matches('.');
    let nanos = digits.bytes().chain(std::iter::repeat(b'0')).take(9).fold(0, |held, digit| held * 10 + u32::from(digit - b'0'));
    let at = day.and_hms_nano_opt(number(7, 9)?, number(10, 12)?, number(13, 15)?, nanos)?.and_utc();
    let ahead = match (zone, zone.as_bytes()) {
        ("Z" | "z", _) => 0,
        (_, [sign @ (b'+' | b'-'), _, _, b':', _, _]) => {
            let from = said.len() - 5;
            let minutes = i64::from(number(from, from + 2)? * 60 + number(from + 3, from + 5)?);
            if *sign == b'+' { minutes } else { -minutes }
        }
        _ => return None,
    };
    at.checked_sub_signed(chrono::Duration::try_minutes(ahead)?)
}

/// A moment, in seconds since 1970 or as a date.
fn moment<'de, D: serde::Deserializer<'de>>(read: D) -> Result<Option<f64>, D::Error> {
    #[derive(Deserialize)]
    #[serde(untagged)]
    enum Moment {
        Seconds(f64),
        Date(DateTime<Utc>),
    }
    Ok(Option::<Moment>::deserialize(read)?.map(|moment| match moment {
        Moment::Seconds(seconds) => seconds,
        Moment::Date(date) => date.timestamp_millis() as f64 / 1000.0,
    }))
}

/// Which pictures his organisations and people have (`kind` → id → the picture's digest).
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Images {
    #[serde(default)]
    workspace: BTreeMap<String, String>,
    #[serde(default)]
    account: BTreeMap<String, String>,
}

impl Images {
    /// The logo of organisation `id`.
    pub fn logo(&self, id: &str) -> Option<Bytes> {
        Self::at("workspace", id, LOGO_EDGE, self.workspace.get(id)?)
    }

    /// Every one of them, by the id of whose it is: his organisations' first.
    pub fn every(&self) -> Vec<(String, Bytes)> {
        self.workspace.keys().map(|id| (id, self.logo(id))).chain(self.account.keys().map(|id| (id, self.photo(id)))).filter_map(|(id, picture)| Some((id.clone(), picture?))).collect()
    }

    /// The photo of person `id`.
    pub fn photo(&self, id: &str) -> Option<Bytes> {
        Self::at("account", id, PHOTO_EDGE, self.account.get(id)?)
    }

    fn at(kind: &str, id: &str, edge: u32, digest: &str) -> Option<Bytes> {
        Some(Bytes::kept(format!("/images/{kind}/{}/{edge}?v={}", encode(id), encode(digest))))
    }
}

/// The size they are read at (px): the server keeps 64 and 192 alone.
const LOGO_EDGE: u32 = 192;
const PHOTO_EDGE: u32 = 192;
/// The requests of one page.
const REQUESTS: u32 = 4;

asks! {
    /// Which pictures there are.
    @kept AllImages {} -> Images = |_ask| "/images".to_owned();
    /// What he asked in `run`, `before` a page's `next` (None: the newest).
    @kept(before) Requests { workspace: String, run: String, before: Option<String> } -> RequestPage
        = |ask| {
            let before = ask.before.as_deref().map(|before| format!("&before={}", encode(before))).unwrap_or_default();
            format!("/workspaces/{}/project-conversations/{}/requests?limit={REQUESTS}{before}", encode(&ask.workspace), encode(&ask.run))
        };
    /// What the agents of `run` told him, read or not, the newest first.
    @kept Told { workspace: String, run: String } -> crate::lists::WaitingPage = |ask| format!("/workspaces/{}/project-conversations/{}/news", encode(&ask.workspace), encode(&ask.run));
    /// The ways into his chats.
    @kept ChannelsAsked {} -> crate::lists::Channels = |_ask| "/account/channels".to_owned();
    /// Whether what he says can be written down.
    @kept HearsAsked { workspace: String } -> Hears = |ask| format!("/workspaces/{}/transcriptions/ready", encode(&ask.workspace));
    /// What works on the newest request of `run`.
    @kept TurnAsked { workspace: String, run: String } -> Turn
        = |ask| format!("/workspaces/{}/project-conversations/{}/turn", encode(&ask.workspace), encode(&ask.run));
    /// The agents `runs` on one computer.
    Workers { workspace: String, machine: String, runs: Vec<String> } -> Vec<Worker>
        = |ask| format!("/workspaces/{}/machines/{}/agents?{}", encode(&ask.workspace), encode(&ask.machine), ask.runs.iter().map(|run| format!("run={}", encode(run))).collect::<Vec<_>>().join("&"));
    /// Every agent a conversation started, as the server keeps them: where its PC does not say.
    @kept Crew { workspace: String, run: String } -> Vec<Worker>
        = |ask| format!("/workspaces/{}/project-conversations/{}/agents", encode(&ask.workspace), encode(&ask.run));
    /// His computers, for one project.
    @kept Placements { workspace: String, project: String } -> Vec<Placement>
        = |ask| format!("/workspaces/{}/projects/{}/placements", encode(&ask.workspace), encode(&ask.project));
    /// Who works on a project.
    @kept Team { workspace: String, project: String } -> ProjectTeam
        = |ask| format!("/workspaces/{}/projects/{}/team", encode(&ask.workspace), encode(&ask.project));
    /// What the next turn of `run` runs on.
    @kept RunsOnAsked { workspace: String, machine: String, run: String } -> RunsOn
        = |ask| format!("{}/choice", Channel::Pc(ask.machine.clone()).path(&ask.workspace, &ask.run));
    /// His conversations as his « Tous » list says them, latest activity first: the page at or past `before` (the last
    /// row's `updated_at`; None: the top), only the ones holding every word of `query` (the server searches every one), of
    /// one `project` or of all.
    @kept(before) Listing { workspace: String, project: Option<String>, query: String, before: Option<DateTime<Utc>> } -> Vec<Conversation>
        = |ask| format!("{}?{}", list_path(&ask.workspace, ask.project.as_deref()), list_query(&ask.query, ask.before, Some(LIST_PAGE)));
    /// How many rows that list holds in all.
    @kept Counting { workspace: String, project: Option<String>, query: String } -> ConversationCount
        = |ask| format!("{}/count?{}", list_path(&ask.workspace, ask.project.as_deref()), list_query(&ask.query, None, None));
    /// A conversation's newest page, found by its id.
    @kept FirstPage { workspace: String, run: String } -> StreamPage
        = |ask| format!("/workspaces/{}/project-conversations/{}/events?page={FIRST_PAGE}", encode(&ask.workspace), encode(&ask.run));
    /// The same on its PC's own route, for a run the by-id read no longer finds.
    OldPage { workspace: String, machine: String, run: String } -> StreamWindow
        = |ask| format!("{}/events?wait=0", Channel::Pc(ask.machine.clone()).path(&ask.workspace, &ask.run));
    /// The lines past `cursor`, the server holding the read until there are some (or `HOLD_SECONDS`).
    Next { workspace: String, channel: Channel, run: String, cursor: i64, seen: Option<String> } -> StreamWindow
        = |ask| {
            let seen = ask.seen.as_deref().filter(|seen| !seen.is_empty()).map(|seen| format!("&seen={}", encode(seen))).unwrap_or_default();
            format!("{}/events?cursor={}&wait={HOLD_SECONDS}{seen}", ask.channel.path(&ask.workspace, &ask.run), ask.cursor)
        };
    /// How the steps of `run` since `since` went and their sizes, without their texts.
    StepFacts { workspace: String, run: String, since: f64 } -> Vec<StepFact>
        = |ask| format!("/workspaces/{}/agent-runs/{}/steps?since={}&limit={FACTS}", encode(&ask.workspace), encode(&ask.run), ask.since);
    /// The first `limit` steps of `run` since `since`, with their texts.
    LatestSteps { workspace: String, run: String, since: f64, limit: usize } -> StepsRead
        = |ask| format!("/workspaces/{}/agent-runs/{}?since={}&limit={}", encode(&ask.workspace), encode(&ask.run), ask.since, ask.limit);
    /// The conversation `run` belongs to: its own row, or the one it was started in.
    @kept Whose { workspace: String, run: String } -> Conversation
        = |ask| format!("{}/{}", list_path(&ask.workspace, None), encode(&ask.run));
    /// All that is known of `run`, with `limit` of its steps from number `from` on.
    @kept RunWhole { workspace: String, run: String, from: usize, limit: usize } -> crate::runs::Run
        = |ask| format!("/workspaces/{}/agent-runs/{}?from={}&limit={}", encode(&ask.workspace), encode(&ask.run), ask.from, ask.limit);
    /// Step `index` of `run`, its texts whole.
    WholeStep { workspace: String, run: String, index: usize } -> StepRead
        = |ask| format!("/workspaces/{}/agent-runs/{}/steps/{}", encode(&ask.workspace), encode(&ask.run), ask.index);
    /// Where a start the server holds stands.
    HeldLaunch { workspace: String, project: String, launch: String } -> Launched
        = |ask| format!("/workspaces/{}/projects/{}/launches/{}", encode(&ask.workspace), encode(&ask.project), encode(&ask.launch));
    /// The lines of `run` just older than byte `before` (its cold window's `older`, then each page's own), on the channel
    /// that answered its first window.
    Before { workspace: String, channel: Channel, run: String, before: i64 } -> TranscriptPage
        = |ask| {
            let size = if ask.channel == Channel::Mirror { format!("&limit={FIRST_PAGE}") } else { String::new() };
            format!("{}/transcript?before={}{size}", ask.channel.path(&ask.workspace, &ask.run), ask.before)
        };
}

/// A message the server kept (202): whether it `waits` for something (« offline »: its computer to be back).
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize)]
pub struct Kept {
    #[serde(default)]
    pub waits: String,
}

/// His message to `run` on the channel its stream is read on: the server keeps it and the run's stream then shows it.
#[derive(Debug, Clone, PartialEq)]
pub struct Message {
    pub workspace: String,
    pub channel: Channel,
    pub run: String,
    pub text: String,
    pub files: Vec<Attached>,
    pub key: String,
}

impl Ask for Message {
    type Answer = Kept;

    fn path(&self) -> String {
        format!("{}/messages", self.channel.path(&self.workspace, &self.run))
    }

    fn body(&self) -> Option<Body> {
        let mut said = serde_json::json!({ "text": self.text });
        // Left out when none: an older server refuses a field it does not know.
        if !self.files.is_empty() {
            said["files"] = serde_json::json!(self.files);
        }
        Some(Body::Json(said))
    }

    fn key(&self) -> Option<&str> {
        Some(&self.key)
    }
}

/// A conversation started in one of his projects with his first words; `request` makes a repeated press start it once.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Launch {
    pub workspace: String,
    pub project: String,
    pub text: String,
    pub files: Vec<Attached>,
    /// The agent it starts with (None: the main one).
    pub agent: Option<String>,
    pub request: String,
    /// The computer he picked (None: the best one), and the conversation that moves there with these words.
    pub machine: Option<String>,
    pub moves: Option<String>,
}

impl Ask for Launch {
    type Answer = Launched;

    fn path(&self) -> String {
        list_path(&self.workspace, Some(&self.project))
    }

    fn body(&self) -> Option<Body> {
        let mut said = serde_json::json!({ "text": self.text, "request_id": self.request });
        if !self.files.is_empty() {
            said["files"] = serde_json::json!(self.files);
        }
        for (field, value) in [("agent_id", &self.agent), ("machine_id", &self.machine), ("moves", &self.moves)] {
            if let Some(value) = value {
                said[field] = serde_json::json!(value);
            }
        }
        Some(Body::Json(said))
    }
}

/// His message to a conversation his editor holds, gone on with in a copy of it on its computer.
#[derive(Debug, Clone, PartialEq)]
pub struct Continue {
    pub workspace: String,
    pub machine: String,
    pub session: String,
    /// The conversation he wrote it in.
    pub from: String,
    pub text: String,
    pub files: Vec<Attached>,
    pub request: String,
}

impl Ask for Continue {
    type Answer = Launched;

    fn path(&self) -> String {
        format!("/workspaces/{}/machines/{}/agents/editor-sessions/{}/continue", encode(&self.workspace), encode(&self.machine), encode(&self.session))
    }

    fn body(&self) -> Option<Body> {
        let mut said = serde_json::json!({ "text": self.text, "from_run": self.from, "request_id": self.request });
        if !self.files.is_empty() {
            said["files"] = serde_json::json!(self.files);
        }
        Some(Body::Json(said))
    }
}

/// Whether a conversation of a project can start on a computer now.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Placed {
    Ready,
    NoFolder,
    AgentsOff,
    NoPrograms,
    SignedOut,
    Outdated,
    Offline,
    #[serde(other)]
    Other,
}

/// One of his computers, for a project.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Placement {
    pub machine_id: String,
    pub name: String,
    pub online: bool,
    pub state: Placed,
    /// The one a new conversation starts on by itself.
    #[serde(default)]
    pub best: bool,
    #[serde(default)]
    pub reason: String,
}

/// What an agent runs with, as its bill reads it.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Uses {
    /// `subscription`, `local`, `metered_api`.
    #[serde(default)]
    pub charge: String,
    #[serde(default)]
    pub charge_words: String,
    #[serde(default)]
    pub charge_words_fr: String,
}

/// How a start went: its run, or the launch the server holds until it can start (its project put on a computer first).
#[derive(Debug, Clone, PartialEq, Default, Deserialize)]
pub struct Launched {
    #[serde(default)]
    pub run_id: Option<String>,
    #[serde(default)]
    pub launch_id: Option<String>,
    #[serde(default)]
    pub state: String,
    /// What is happening to a held one, in his words.
    #[serde(default)]
    pub said: Option<String>,
    /// The message his editor's conversation keeps, read at its next step.
    #[serde(default)]
    pub kept_message: Option<String>,
}

impl Launched {
    /// Whether a held start in `state` will never run.
    pub fn over(state: &str) -> bool {
        state == "failed"
    }
}

/// A conversation deleted.
#[derive(Debug, Clone, PartialEq)]
pub struct Forget {
    pub workspace: String,
    pub run: String,
}

impl Ask for Forget {
    type Answer = ();

    fn path(&self) -> String {
        format!("/workspaces/{}/project-conversations/{}", encode(&self.workspace), encode(&self.run))
    }

    fn body(&self) -> Option<Body> {
        Some(Body::Delete)
    }

    fn read(_: Reply) -> Result<(), Error> {
        Ok(())
    }
}

/// How hard an agent may think, the least first.
pub const EFFORTS: [&str; 6] = ["minimal", "low", "medium", "high", "xhigh", "max"];

/// What a conversation's next turn runs on.
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize)]
pub struct RunsOn {
    #[serde(default)]
    pub provider: Option<String>,
    /// The subscription's name, and the address of the account.
    #[serde(default)]
    pub label: Option<String>,
    #[serde(default)]
    pub account: String,
    /// One of `EFFORTS`; None: its role's.
    #[serde(default)]
    pub effort: Option<String>,
    #[serde(default)]
    pub next_model: Option<String>,
}

/// The effort of a conversation's next turns, as he sets it.
#[derive(Debug, Clone, PartialEq)]
pub struct Effort {
    pub workspace: String,
    pub machine: String,
    pub run: String,
    pub level: String,
}

impl Ask for Effort {
    type Answer = RunsOn;

    fn path(&self) -> String {
        format!("{}/effort", Channel::Pc(self.machine.clone()).path(&self.workspace, &self.run))
    }

    fn body(&self) -> Option<Body> {
        Some(Body::Put(serde_json::json!({ "effort": self.level })))
    }
}

/// A model's id as a name: « claude-opus-5-5 » → « Opus 5.5 ».
pub fn model_name(id: &str) -> String {
    let own = id.rsplit('/').next().unwrap_or(id);
    let own = own.strip_prefix("claude-").unwrap_or(own);
    let figures = |part: &str| part.chars().all(|letter| letter.is_ascii_digit());
    let mut words: Vec<String> = Vec::new();
    // A date of eight figures says nothing to him.
    for part in own.split('-').filter(|part| !part.is_empty() && !(part.len() == 8 && figures(part))) {
        match words.last_mut() {
            Some(last) if figures(part) && last.chars().all(|letter| letter.is_ascii_digit() || letter == '.') => *last = format!("{last}.{part}"),
            _ if part.contains(|letter: char| "aeiouyAEIOUY".contains(letter)) => words.push(part[..1].to_uppercase() + &part[1..]),
            _ => words.push(part.to_uppercase()),
        }
    }
    if words.is_empty() { id.to_owned() } else { words.join(" ") }
}

/// An agent of a project's team.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Teammate {
    pub id: String,
    pub name: String,
    /// The one he talks to.
    #[serde(default)]
    pub main: bool,
}

/// Who works on a project.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct ProjectTeam {
    #[serde(default)]
    pub agents: Vec<Teammate>,
}

/// An agent at work told to stop.
#[derive(Debug, Clone, PartialEq)]
pub struct Stop {
    pub workspace: String,
    pub channel: Channel,
    pub run: String,
}

impl Ask for Stop {
    type Answer = ();

    fn path(&self) -> String {
        format!("{}/stop", self.channel.path(&self.workspace, &self.run))
    }

    fn body(&self) -> Option<Body> {
        Some(Body::Empty)
    }

    fn read(_: Reply) -> Result<(), Error> {
        Ok(())
    }
}

/// Where a workspace's conversations are listed: all of them, or one project's.
fn list_path(workspace: &str, project: Option<&str>) -> String {
    match project {
        Some(project) => format!("/workspaces/{}/projects/{}/conversations", encode(workspace), encode(project)),
        None => format!("/workspaces/{}/project-conversations", encode(workspace)),
    }
}

/// The search that finds the conversations his agents started.
pub const BY_AGENTS: &str = "by:agents";

/// A list read's query: its words, its page's cursor, its size. A word `by:…` says whose conversations.
fn list_query(query: &str, before: Option<DateTime<Utc>>, limit: Option<u32>) -> String {
    let before = before.map(|before| before.to_rfc3339_opts(chrono::SecondsFormat::Micros, true));
    let (by, words): (Vec<&str>, Vec<&str>) = query.trim().split(' ').partition(|word| word.starts_with("by:"));
    let (by, words) = (by.first().map(|by| format!("by={}", encode(&by[3..]))), Some(words.join(" ")).filter(|words| !words.is_empty()));
    let parts = [limit.map(|limit| format!("limit={limit}")), before.map(|before| format!("before={}", encode(&before))), words.map(|words| format!("q={}", encode(&words))), by];
    parts.into_iter().flatten().collect::<Vec<_>>().join("&")
}

/// `POST /v1/auth/window/token`.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct WindowSession {
    pub token: String,
    pub cookie: String,
    pub csrf_token: String,
    pub session_expires_at: DateTime<Utc>,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn words_sent_to_a_computer_name_it_only_when_he_picked_it() {
        let launch = Launch { workspace: "w".into(), project: "p".into(), text: "go".into(), request: "r".into(), ..Launch::default() };
        let said = |launch: &Launch| match launch.body() {
            Some(Body::Json(said)) => said,
            other => panic!("{other:?}"),
        };
        assert_eq!(said(&launch), serde_json::json!({ "text": "go", "request_id": "r" }));
        let moved = Launch { machine: Some("m".into()), moves: Some("run".into()), ..launch };
        assert_eq!(said(&moved), serde_json::json!({ "text": "go", "request_id": "r", "machine_id": "m", "moves": "run" }));
        let copy = Continue { workspace: "w".into(), machine: "m".into(), session: "s".into(), from: "session:s@1".into(), text: "go".into(), files: Vec::new(), request: "r".into() };
        assert_eq!(copy.path(), "/workspaces/w/machines/m/agents/editor-sessions/s/continue");
    }

    #[test]
    fn a_worker_reads_alike_from_its_computer_and_from_the_server() {
        let read = |row: serde_json::Value| serde_json::from_value::<Worker>(row).unwrap();
        let there = read(serde_json::json!({"run_id": "r", "name": "app-engineer", "role": "app-engineer", "status": "running", "state": "working", "task": "Draw it", "started_at": 1.5, "last_at": null}));
        let kept = read(serde_json::json!({"run_id": "r", "name": "Draw it", "role": "app-engineer", "label": "App engineer", "status": "working", "started_at": "1970-01-01T00:00:01.500Z"}));
        for worker in [there, kept] {
            assert_eq!((worker.called().as_str(), worker.does(), worker.stands(), worker.started_at), ("App engineer", "Draw it", Some(RunState::Working), Some(1.5)));
        }
    }

    #[test]
    fn a_list_read_carries_its_words_cursor_and_size() {
        use chrono::TimeZone;
        let at = Utc.with_ymd_and_hms(2026, 12, 2, 4, 10, 0).unwrap() + chrono::Duration::microseconds(5);
        assert_eq!(list_query("", None, Some(200)), "limit=200");
        assert_eq!(list_query("  déploie  logs ", Some(at), Some(200)), "limit=200&before=2026-12-02T04%3A10%3A00.000005Z&q=d%C3%A9ploie++logs");
        assert_eq!(list_query("x", None, None), "q=x");
        assert_eq!((list_query(BY_AGENTS, None, None).as_str(), list_query("by:agents x y", None, None).as_str()), ("by=agents", "q=x+y&by=agents"));
        let counting = |project: Option<&str>| Counting { workspace: "w".into(), project: project.map(str::to_owned), query: "x".into() }.path();
        assert_eq!((counting(None).as_str(), counting(Some("p")).as_str()), ("/workspaces/w/project-conversations/count?q=x", "/workspaces/w/projects/p/conversations/count?q=x"));
    }

    #[test]
    fn a_model_is_named_as_he_knows_it() {
        assert_eq!(["claude-opus-5-5", "anthropic/claude-haiku-4-5-20251001", "gpt-5.2-codex", "codex"].map(model_name), ["Opus 5.5", "Haiku 4.5", "GPT 5.2 Codex", "Codex"]);
    }

    #[test]
    fn a_question_is_asked_on_the_channel_its_conversation_answered_on() {
        let next = |channel| Next { workspace: "w".into(), channel, run: "r".into(), cursor: 7, seen: Some("a b".into()) }.path();
        assert_eq!(next(Channel::Pc("m".into())), "/workspaces/w/machines/m/agents/r/events?cursor=7&wait=25&seen=a+b");
        assert_eq!(next(Channel::Mirror), "/agent-runs/r/events?cursor=7&wait=25&seen=a+b");
        let sent = Message { workspace: "w".into(), channel: Channel::Mirror, run: "r".into(), text: "ok".into(), files: Vec::new(), key: "k".into() };
        assert_eq!((sent.path().as_str(), sent.body(), sent.key()), ("/agent-runs/r/messages", Some(Body::Json(serde_json::json!({"text": "ok"}))), Some("k")));
        let with = Message { files: vec![Attached { key: "a.pdf".into(), name: "A b.pdf".into() }], ..sent };
        assert_eq!(with.body(), Some(Body::Json(serde_json::json!({"text": "ok", "files": [{"key": "a.pdf", "name": "A b.pdf"}]}))));
        assert_eq!(Upload { workspace: "w".into(), name: "A b.pdf".into(), bytes: vec![1] }.path(), "/workspaces/w/files?name=A+b.pdf");
    }

    #[test]
    fn a_lines_picture_is_read_at_its_address_or_in_the_servers_copy_of_its_run() {
        let line: TranscriptItem = serde_json::from_value(serde_json::json!({"at": 1.0, "kind": "step", "text": "", "media": [
            {"name": "k.png", "label": "shot.png", "kind": "image", "src": "/v1/workspaces/w/x/media/k.png"}, {"name": "k.pdf", "label": "Plan.pdf", "kind": "file", "size": 12}]})).unwrap();
        assert_eq!((line.media[0].bytes("r").path().as_str(), line.media[1].bytes("r").path().as_str()), ("/workspaces/w/x/media/k.png", "/agent-runs/r/media/k.pdf"));
        assert_eq!((line.media[0].kind, line.media[1].kind), (MediaKind::Image, MediaKind::File));
    }

    #[test]
    fn a_conversation_row_reads_with_unknown_fields_and_a_new_state_word() {
        let row: Conversation = serde_json::from_value(serde_json::json!({
            "run_id": "r1", "kind": "pc", "title": "T", "status": "working", "state": "paused-later", "started_at": "2026-12-01T10:00:00Z",
            "updated_at": "2026-12-01T10:05:00+00:00", "projects": [], "author": null, "agents": 3
        }))
        .unwrap();
        assert_eq!(row.state, RunState::Other);
        assert_eq!(row.moved_at().to_rfc3339(), "2026-12-01T10:05:00+00:00");
        assert_eq!(row.agents, Some(3));
    }

    #[test]
    fn a_cold_mirror_window_reads_its_transcript_and_a_pc_window_its_items() {
        let item = serde_json::json!({"at": 1.0, "kind": "said", "text": "hello"});
        let mirror: StreamPage = serde_json::from_value(serde_json::json!({"machine_id": null, "held_at": null,
            "events": {"run_id": "r", "cursor": 10, "transcript": [item], "items": [], "messages": [], "seen": ""}})).unwrap();
        assert_eq!(Channel::from(mirror.machine_id.clone()), Channel::Mirror);
        assert_eq!(mirror.events.lines(true).len(), 1);
        let pc: StreamPage = serde_json::from_value(serde_json::json!({"machine_id": "m1", "held_at": null,
            "events": {"run_id": "r", "cursor": 3, "truncated": false, "items": [item, {"at": 2.0, "kind": "step", "text": "", "tool": "Bash", "input": "ls"}]}})).unwrap();
        assert_eq!(Channel::from(pc.machine_id.clone()), Channel::Pc("m1".into()));
        let lines = pc.events.lines(true);
        assert_eq!((lines.len(), lines[1].kind, lines[1].tool.as_deref()), (2, ItemKind::Step, Some("Bash")));
    }

    #[test]
    fn a_long_runs_cold_read_says_where_its_older_lines_start_on_either_channel() {
        let pc: StreamWindow = serde_json::from_value(serde_json::json!({"cursor": 247371, "truncated": true, "items": [], "before": 198505})).unwrap();
        let mirror: StreamWindow = serde_json::from_value(serde_json::json!({"cursor": 9, "transcript": [], "transcript_before": 4096})).unwrap();
        let whole: StreamWindow = serde_json::from_value(serde_json::json!({"cursor": 9, "items": [], "before": null})).unwrap();
        assert_eq!((pc.older(), mirror.older(), whole.older()), (Some(198505), Some(4096), None));
        let page: TranscriptPage = serde_json::from_value(serde_json::json!({"items": [{"at": 1.0, "kind": "said", "text": "Appel 25"}], "before": 100346, "selections": {}})).unwrap();
        assert_eq!((page.items.len(), page.before), (1, Some(100346)));
        let first: TranscriptPage = serde_json::from_value(serde_json::json!({"items": [], "before": null})).unwrap();
        assert_eq!(first.before, None);
    }

    #[test]
    fn only_what_a_person_wrote_is_said_as_his() {
        let sent = |input: &str, text: &str| serde_json::json!({"at": 1.0, "kind": "sent", "text": text, "input": input});
        let read = |opens: bool, items: Vec<serde_json::Value>| {
            let window: StreamWindow = serde_json::from_value(serde_json::json!({"cursor": 1, "items": items})).unwrap();
            window.lines(opens).iter().map(|line| line.kind).collect::<Vec<_>>()
        };
        use ItemKind::{Notice, Sent, Step};
        let all = || vec![sent("7ca744be", "Build it"), sent("operator", "Go"), sent("", "Go on"), sent("task-notice:completed", "Wait for the build"), sent("limit-resume", "…"), sent("operator", "Resumed after your run was cut (usage limit). Check"), sent("session:41b6", "Done")];
        // What a run was asked first stays its request, whoever asked; any later one of an agent is a step of the work.
        assert_eq!(read(true, all()), [Sent, Sent, Sent, Notice, Notice, Notice, Step]);
        assert_eq!(read(false, all()), [Step, Sent, Sent, Notice, Notice, Notice, Step]);
        let ended = |text: &str| TranscriptItem { at: 1.0, kind: ItemKind::Final, text: text.into(), tool: None, input: String::new(), message_id: None, media: vec![], ..Default::default() };
        assert_eq!(["", " [no reply]\n", "No.", "[no reply] but"].map(|text| ended(text).silent()), [true, true, false, false]);
        assert_eq!(["Sent.\n\n[no reply]\n", "One.\nTwo.", "[no reply]"].map(|text| ended(text).plain().text), ["Sent.", "One.\nTwo.", "[no reply]"]);
    }

    #[test]
    fn a_date_reads_as_the_library_reads_it_and_what_is_none_is_refused() {
        for said in ["2026-12-31T01:45:00Z", "2099-01-01T00:00:00.123456Z", "2026-02-28T23:59:59.5+01:30", "2024-02-29T00:00:00-05:00", "2026-12-31 01:45:00.000000001Z", "+262142-12-31T23:59:59.999999999Z", "+12026-01-02T03:04:05Z"] {
            assert_eq!(super::written(said), said.parse::<DateTime<Utc>>().ok(), "{said}");
        }
        for none in ["", "2026-12-31", "2026-12-31T01:45:00", "2026-02-30T00:00:00Z", "2026-12-31T25:00:00Z", "2026-12-31T01:45:00é", "20é6-12-31T01:45:00Z", "2026-12-31T01:45:00+0100", "+-12-31T01:45:00Z", "+99999999999-12-31T01:45:00Z", "+2026"] {
            assert_eq!(super::written(none), None, "{none}");
        }
    }

    #[test]
    fn a_worker_is_said_in_words() {
        let worker = |label: &str, name: &str| -> Worker { serde_json::from_value(serde_json::json!({"run_id": "r", "role": "backend-engineer", "label": label, "name": name})).unwrap() };
        assert_eq!((worker("", "Fix it — /tmp/orders/fix.md").called().as_str(), worker("", "Fix it — /tmp/orders/fix.md").does()), ("Backend engineer", "Fix it"));
        assert_eq!((worker("API engineer", "Fix it").called().as_str(), worker("", "Fix it — all of it").does()), ("API engineer", "Fix it — all of it"));
    }
}
