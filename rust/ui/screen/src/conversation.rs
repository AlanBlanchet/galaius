//! A conversation: his messages, one line for the work each asked, the answers; and what he opens over it: that work step by
//! step, its agents, what is seldom asked.

use galaius_ui_core::api::{Attached, ItemKind, Media, MediaKind, RunState, Stage, StepRead, StepText, TranscriptItem};
use galaius_ui_core::client::Ask as _;
use galaius_ui_core::lists::{Anchor, Choice};
use galaius_ui_core::merge;
use galaius_ui_core::stream::Update;
use galaius_ui_core::read::Read;
use serde::Serialize;

use crate::failure;
use crate::look::Look;
use crate::node::{block, words, Block, Field, Node, Picture, Press, Role};
use crate::prose;
use crate::sign::Sign;
use crate::step;
use crate::words::{Language, Words as _};

/// What is known of it beside its lines. A page carries it from the server to its program.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Read)]
#[serde(default)]
pub struct Facts {
    /// Where the app stands on its server: « » or « /app ».
    pub root: String,
    /// The same conversation on the page this one takes the place of.
    pub today: String,
    pub workspace: String,
    /// The run it is read and written in, and the one its address names.
    pub run: String,
    pub address: String,
    pub english: bool,
    /// His clock, in minutes from UTC.
    pub clock: i32,
    pub title: String,
    pub project: Option<Project>,
    /// Its agent is at work, and how many it called are.
    pub works: bool,
    pub at_work: usize,
    /// It stopped before its end: it can be asked to go on.
    pub cut: bool,
    /// The computer it runs on, and whether that one is off.
    pub pc: String,
    pub pc_off: bool,
    pub read_only: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Serialize, Read)]
#[serde(default)]
pub struct Project {
    pub id: String,
    pub name: String,
}

/// What its record (`GET …/project-conversations/{run}`) says that this screen shows.
#[derive(Debug, Clone, Default, PartialEq, Read)]
#[serde(default)]
pub struct Record {
    pub title: String,
    pub state: Option<RunState>,
    pub at_work: Vec<String>,
    pub read_only: bool,
    pub machine_name: Option<String>,
    pub pc_off: bool,
}

/// An agent it called (`GET …/project-conversations/{run}/agents`), as its line says it.
#[derive(Debug, Clone, Default, PartialEq, Read)]
#[serde(default)]
pub struct Called {
    pub run_id: String,
    /// What it is asked.
    pub name: String,
    pub role: Option<String>,
    /// Its role in his words.
    pub label: String,
    pub label_fr: String,
    pub status: Option<RunState>,
    /// When it last moved, as the server writes a date.
    pub last_at: Option<String>,
}

/// A line of its work read whole (`GET …/agent-runs/{run}/step`). `rest`: where what is missing stands.
#[derive(Debug, Clone, Default, PartialEq, Read)]
#[serde(default)]
pub struct Told {
    pub step: Option<StepRead>,
    pub rest: Option<String>,
}

/// The line of the work he opened.
#[derive(Debug, Clone, Default, PartialEq)]
pub enum Opened {
    #[default]
    Unread,
    Failed,
    Read(Told),
}

/// What a stop did not reach (`POST …/project-conversations/{run}/stop`): each run, and why.
#[derive(Debug, Clone, Default, PartialEq, Read)]
#[serde(default)]
pub struct Stopped {
    pub unreachable: serde_json::Value,
}

/// What waits on him (`GET …/for-you`), as far as this screen shows it.
#[derive(Debug, Clone, Default, PartialEq, Read)]
#[serde(default)]
pub struct Waits {
    pub items: Vec<Asks>,
}

/// A question an agent put to him.
#[derive(Debug, Clone, Default, PartialEq, Read)]
#[serde(default)]
pub struct Asks {
    pub id: String,
    pub kind: String,
    pub what: String,
    pub text: String,
    /// What it is about, and why it cannot be decided without him.
    pub about: String,
    pub answers: Vec<Choice>,
    /// The place in `answers` of the one its agent would take.
    pub advised: Option<usize>,
    pub own_words: bool,
    pub anchor: Option<Anchor>,
    /// The conversation it was asked in.
    pub conversation: Option<String>,
    /// Where it is answered: `here`, or on a card or a page of its own.
    pub press: String,
}

/// His answer to a question.
#[derive(Debug, Clone, PartialEq)]
pub struct Answering {
    pub id: String,
    /// What he chose, or wrote.
    pub says: String,
    pub stands: Stands,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Stands {
    Leaves,
    Failed,
    Left,
}

impl Facts {
    pub fn knows(&mut self, row: Record) {
        self.at_work = row.at_work.iter().filter(|run| **run != self.run).count();
        self.cut = matches!(row.state, Some(RunState::Failed | RunState::Stopped | RunState::Lost));
        (self.pc, self.pc_off) = (row.machine_name.unwrap_or_default(), row.pc_off);
        self.works = row.state == Some(RunState::Working) || self.at_work > 0;
        self.title = row.title;
        self.read_only = row.read_only;
    }

    fn language(&self) -> Language {
        if self.english { Language::English } else { Language::French }
    }

    /// Another place of the app: his project's, or all of them.
    fn place(&self, more: &str) -> String {
        let id = self.project.as_ref().map(|project| project.id.as_str()).filter(|id| id.chars().all(|letter| letter.is_ascii_alphanumeric() || letter == '-'));
        format!("{}/#chat?project={}{more}", self.root, id.unwrap_or("*"))
    }
}
/// Where its older lines stand.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Older {
    /// Its first line is shown.
    #[default]
    Whole,
    /// There are more above, or they are being read.
    More,
    /// Their read failed.
    Failed,
}

/// A message of his the record does not hold yet.
#[derive(Debug, Clone, PartialEq)]
pub struct Leaving {
    /// The same however often it is sent.
    pub key: String,
    pub text: String,
    pub files: Vec<Attached>,
    pub at: f64,
    /// It did not leave: he can send it again.
    pub failed: bool,
    /// The server holds it: until its computer is back, or for as long as it says.
    pub waits: bool,
    pub kept: bool,
}

/// A file he joins to the message he writes: on its way to the server, there, or refused.
#[derive(Debug, Clone, PartialEq)]
pub struct Joined {
    pub key: String,
    pub name: String,
    pub held: Option<Attached>,
    pub failed: bool,
}

/// What stands over the conversation.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Over {
    #[default]
    Nothing,
    /// The work asked by his message of that second.
    Work(i64),
    Agents,
    More,
    /// The picture of that place (from 0) in the line of that second.
    Picture(i64, usize),
    /// The line of that place (from 0) among those of that second, whole.
    Line(i64, usize),
}

impl Over {
    /// As the address names it, after the conversation's own.
    pub fn word(self) -> String {
        match self {
            Self::Nothing => String::new(),
            Self::Work(at) => format!("work={at}"),
            Self::Agents => "agents=1".into(),
            Self::More => "more=1".into(),
            Self::Picture(at, place) => format!("picture={at}.{place}"),
            Self::Line(at, place) => format!("line={at}.{place}"),
        }
    }

    /// What `query` (with or without its « ? ») names.
    pub fn of(query: &str) -> Self {
        let place = |said: &str| said.split_once('.').and_then(|(at, place)| Some((at.parse().ok()?, place.parse().ok()?)));
        query.trim_start_matches('?').split('&').find_map(|pair| match pair.split_once('=')? {
            ("work", at) => at.split('.').next()?.parse().ok().map(Self::Work),
            ("picture", said) => place(said).map(|(at, place)| Self::Picture(at, place)),
            ("line", said) => place(said).map(|(at, place)| Self::Line(at, place)),
            ("agents", _) => Some(Self::Agents),
            ("more", _) => Some(Self::More),
            _ => None,
        }).unwrap_or_default()
    }
}

/// His voice, on its way to words.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Voice {
    #[default]
    Quiet,
    Heard,
    Writes,
    /// It was heard and not written: a press writes it again.
    Failed,
    /// This place does not give its microphone.
    Refused,
}

/// The agents it called.
#[derive(Debug, Clone, Default, PartialEq)]
pub enum Crew {
    #[default]
    Unread,
    Failed,
    Read(Vec<Called>),
}

/// The parts of the screen that change by themselves.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Part {
    Head,
    Rows,
    Over,
    Joined,
    Bar,
    /// Inside the box: the keys over where he writes, and the microphone's.
    Keys,
    Mic,
}

impl Part {
    pub fn name(self) -> &'static str {
        match self {
            Self::Head => "head",
            Self::Rows => "rows",
            Self::Over => "over",
            Self::Joined => "joined",
            Self::Bar => "bar",
            // As the page names a block of these keys (`dock`).
            Self::Keys => "r-keys",
            Self::Mic => "r-mic",
        }
    }
}

/// What the screen shows.
#[derive(Debug, Clone, Default)]
pub struct Conversation {
    pub facts: Facts,
    pub leaving: Vec<Leaving>,
    /// Where his messages stand, as the server last said.
    pub stages: Vec<Stage>,
    /// Taken back in vain.
    pub kept_on: Option<String>,
    pub joined: Vec<Joined>,
    pub items: Vec<TranscriptItem>,
    pub older: Older,
    pub over: Over,
    pub crew: Crew,
    /// The questions that wait on him here, those he answered since it is open still among them; his answers; the question
    /// the box answers.
    pub asks: Vec<Asks>,
    pub answers: Vec<Answering>,
    pub own: Option<String>,
    pub voice: Voice,
    /// He reads away from the last line; above what he reads there is something.
    pub far: bool,
    /// The time it is (s), as its place last said.
    pub now: f64,
    pub more_above: bool,
    /// Something was written under what he reads.
    pub new_below: bool,
    pub opened: Opened,
    /// What he copied last, for as long as its key says so: that key's press.
    pub copied: Option<Press>,
    /// He is asked whether everything stops, for this many agents; what the last stop did not reach.
    pub stopping: Option<usize>,
    pub stop_left: bool,
    pub resume: Resume,
    /// The server does not answer.
    pub away: bool,
}

/// The conversation that stopped, asked to go on.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Resume {
    #[default]
    Quiet,
    Asked,
    Failed,
}

/// Who answers in a conversation of his.
const MAIN: &str = "Galaius";
/// What the copy keys of the line he opened name: what was asked, what came back.
const GIVEN: &str = "given";
const RETURNED: &str = "returned";
/// Letters of one side of a step drawn at most; its copy key gives them all.
const DRAWN: usize = 60_000;
/// Agents listed at most.
const LISTED: usize = 60;

/// One row, by the lines it is made of.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Row {
    Mine(usize),
    /// Work done in lines `.0` to `.1` (excluded).
    Work(usize, usize),
    Answer(usize),
    /// A turn that ended on an error.
    Failed(usize),
}

/// Whether the error of line `at` is how its turn ended: nothing was done after it, or he wrote again. One it went on from is
/// part of its work.
fn ended_on(items: &[TranscriptItem], at: usize) -> bool {
    items[at + 1..].iter().find(|item| !item.silent() && !matches!(item.kind, ItemKind::Other | ItemKind::Check | ItemKind::Stated | ItemKind::Compacted)).is_none_or(|next| next.kind == ItemKind::Sent)
}

/// The rows of `items`, in order of time. What an agent did and said on the way is one line of work; ends of turns that say
/// nothing are part of it.
pub fn rows(items: &[TranscriptItem]) -> Vec<Row> {
    let (mut rows, mut work) = (Vec::new(), None);
    for (at, item) in items.iter().enumerate() {
        let row = match item.kind {
            ItemKind::Sent => Row::Mine(at),
            ItemKind::Final if !item.silent() => Row::Answer(at),
            ItemKind::Error if ended_on(items, at) => Row::Failed(at),
            ItemKind::Step | ItemKind::Said | ItemKind::Notice | ItemKind::Error => {
                work.get_or_insert(at);
                continue;
            }
            _ => continue,
        };
        rows.extend(work.take().map(|from| Row::Work(from, at)));
        rows.push(row);
    }
    rows.extend(work.map(|from| Row::Work(from, items.len())));
    rows
}

/// Hour and minute of `at` (s since the epoch) on a clock `minutes` from UTC.
pub fn hour(at: f64, minutes: i32) -> String {
    let day = (at as i64 + i64::from(minutes) * 60).rem_euclid(86_400);
    format!("{:02}:{:02}", day / 3600, day / 60 % 60)
}

impl Conversation {
    /// What its followed stream says next.
    pub fn hears(&mut self, update: Update) {
        let last = |items: &[TranscriptItem]| items.last().map(|item| (item.id.clone(), item.kind));
        let was = last(&self.items);
        if let Update::Opened { messages, .. } | Update::More { messages, .. } = &update {
            messages.iter().for_each(|one| self.stands(one.clone()));
        }
        match update {
            Update::Opened { lines, older, .. } => {
                // The same record read again keeps the older lines read above it.
                let whole = self.items.iter().any(|item| lines.iter().any(|line| line.id == item.id));
                if whole {
                    merge::append(&mut self.items, lines);
                } else {
                    self.older = if older.is_some() { Older::More } else { Older::Whole };
                    self.items = merge::tidy(lines);
                }
            }
            Update::More { lines, .. } => merge::append(&mut self.items, lines),
            Update::Kept { .. } | Update::Failed { .. } => {}
        }
        let now = last(&self.items);
        if now != was {
            self.new_below |= self.far && was.is_some();
            // The answer to « Continue » when it could not: its line says why, the key is back.
            if now.is_some_and(|(_, kind)| kind == ItemKind::Error) {
                self.resume = Resume::Quiet;
            }
        }
        let items = &self.items;
        self.leaving.retain(|mine| !items.iter().rev().any(|item| item.by_person() && (item.message_id.as_deref() == Some(&mine.key) || item.at >= mine.at - 5.0 && item.text.trim() == mine.text.trim())));
    }

    /// The page above, `more` when others stand over it.
    pub fn grows(&mut self, page: Vec<TranscriptItem>, more: bool) {
        merge::prepend(&mut self.items, page);
        self.older = if more { Older::More } else { Older::Whole };
    }

    /// He sends `text`; None when there is nothing to send.
    pub fn sends(&mut self, text: &str, key: String, at: f64) -> Option<Leaving> {
        let text = text.trim();
        // A file still on its way is part of what he sends.
        if text.is_empty() && self.joined.is_empty() || self.joined.iter().any(|one| one.held.is_none()) {
            return None;
        }
        let files = std::mem::take(&mut self.joined).into_iter().filter_map(|one| one.held).collect();
        let mine = Leaving { key, text: text.into(), files, at, failed: false, waits: false, kept: false };
        self.leaving.push(mine.clone());
        Some(mine)
    }

    /// Where a message of his stands now.
    pub fn stands(&mut self, stage: Stage) {
        if stage.action.as_deref().is_some_and(|action| action != "send") {
            return;
        }
        match self.stages.iter_mut().find(|one| one.id == stage.id) {
            Some(one) => *one = stage,
            None => self.stages.push(stage),
        }
    }

    fn stage(&self, key: &str) -> Option<&Stage> {
        self.stages.iter().find(|one| one.id == key)
    }

    /// Those the server holds that neither its record nor this page shows: sent from another device, or before this page opened.
    fn elsewhere(&self) -> impl Iterator<Item = Leaving> + '_ {
        let last = self.items.last().map_or(0.0, |item| item.at);
        self.stages.iter().filter(move |one| match one.state.as_str() {
            "queued" | "received" => true,
            "failed" => one.at > last,
            _ => false,
        } && !self.leaving.iter().any(|mine| mine.key == one.id) && !self.items.iter().any(|item| item.kind == ItemKind::Sent && (item.message_id.as_deref() == Some(&one.id) || item.at >= one.at - 5.0 && Some(item.text.trim()) == one.text.as_deref().map(str::trim)))
        ).map(|one| Leaving { key: one.id.clone(), text: one.text.clone().unwrap_or_default(), files: Vec::new(), at: one.at, failed: false, waits: false, kept: true })
    }

    /// Message `key` leaves once more, under `fresh` where the server let go of the first.
    pub fn again(&mut self, key: &str, fresh: String) -> Option<Leaving> {
        let gone = self.stage(key).is_some_and(|one| one.state == "failed" || one.state == "queued");
        let mut mine = match self.leaving.iter().position(|mine| mine.key == key) {
            Some(at) => self.leaving.remove(at),
            None => self.elsewhere().find(|mine| mine.key == key)?,
        };
        if gone {
            self.stages.retain(|one| one.id != key);
            mine.key = fresh;
        }
        (mine.failed, mine.waits, mine.kept) = (false, false, false);
        self.leaving.push(mine.clone());
        Some(mine)
    }

    /// It did not leave (`failed`), or leaves again.
    pub fn leaves(&mut self, key: &str, failed: bool) -> Option<Leaving> {
        let mine = self.leaving.iter_mut().find(|mine| mine.key == key)?;
        mine.failed = failed;
        Some(mine.clone())
    }

    /// What waits on him, read again: the questions of this conversation, and those he answered here, which say so.
    pub fn waits(&mut self, read: Waits) {
        let bare = |run: &str| run.split('@').next().unwrap_or_default().to_owned();
        let mine = [bare(&self.facts.run), bare(&self.facts.address)];
        let mut asks: Vec<Asks> = read.items.into_iter().filter(|one| one.kind == "question" && one.what != "failure" && one.conversation.as_deref().is_some_and(|run| mine.contains(&bare(run)))).collect();
        let answered = |id: &str| self.answers.iter().any(|mine| mine.id == id && mine.stands != Stands::Failed);
        for old in std::mem::take(&mut self.asks) {
            if answered(&old.id) && !asks.iter().any(|one| one.id == old.id) {
                asks.push(old);
            }
        }
        self.asks = asks;
        if self.own.as_ref().is_some_and(|own| !self.asks.iter().any(|one| one.id == *own)) {
            self.own = None;
        }
    }

    /// He answers question `id`: by the answer of `key`, or by `text`. None: it is not there, or answered already.
    pub fn answers(&mut self, id: &str, key: Option<&str>, text: Option<&str>) -> Option<Answering> {
        let one = self.asks.iter().find(|one| one.id == id)?;
        if self.answers.iter().any(|mine| mine.id == id && mine.stands != Stands::Failed) {
            return None;
        }
        let says = match key {
            Some(key) => one.answers.iter().find(|answer| answer.key == key)?.label.clone(),
            None => text.map(str::trim).filter(|text| !text.is_empty())?.to_owned(),
        };
        let mine = Answering { id: id.into(), says, stands: Stands::Leaves };
        self.answers.retain(|old| old.id != id);
        self.answers.push(mine.clone());
        self.own = None;
        Some(mine)
    }

    pub fn answer_stands(&mut self, id: &str, stands: Stands) {
        self.answers.iter_mut().filter(|mine| mine.id == id).for_each(|mine| mine.stands = stands);
    }

    /// The words a copy key gives: those of the row it names, as they were written, or one side of the line he opened.
    pub fn words(&self, press: &Press) -> Option<String> {
        let of = |key: &str| self.items.iter().find(|item| item.id == key).map(|item| item.text.as_str());
        match press {
            Press::Copy(key) if key == GIVEN || key == RETURNED => {
                if let (Opened::Read(Told { step: Some(step), .. }), Over::Line(..)) = (&self.opened, self.over) {
                    let side = if key == GIVEN { &step.input } else { &step.output };
                    return side.as_ref().map(|side| side.text.clone());
                }
                self.line().and_then(|item| failure::read(&item.text, self.language()).own)
            }
            Press::Copy(key) => of(key).map(str::to_owned),
            Press::Code(key) => {
                let (place, key) = key.split_once(' ')?;
                prose::copied(of(key)?, place.parse().ok()?)
            }
            _ => None,
        }
    }

    /// The line that stands over the conversation, by its place in `items`.
    fn opened(&self) -> Option<usize> {
        let Over::Line(at, place) = self.over else { return None };
        (0..self.items.len()).filter(|one| self.items[*one].at as i64 == at).nth(place)
    }

    pub fn line(&self) -> Option<&TranscriptItem> {
        self.items.get(self.opened()?)
    }

    /// Where line `at` of `items` is opened.
    fn opens(&self, at: usize) -> Press {
        let second = self.items[at].at as i64;
        Press::Line(format!("{second}.{}", self.items[..at].iter().filter(|item| item.at as i64 == second).count()))
    }

    /// One level up from what stands over it: a line of a request's work is opened from that work.
    pub fn under(&self) -> Over {
        let Some(at) = self.opened().filter(|at| self.items[*at].kind != ItemKind::Error || !ended_on(&self.items, *at)) else { return Over::Nothing };
        let asked = self.items[..at].iter().rev().find(|item| item.kind == ItemKind::Sent).unwrap_or(&self.items[0]);
        Over::Work(asked.at as i64)
    }

    /// `text` of the row `of`, each code and quote of it one press from being copied.
    fn prose(&self, text: &str, of: &str) -> Vec<Node> {
        let done = match &self.copied {
            Some(Press::Code(key)) => key.split_once(' ').filter(|(_, key)| *key == of).and_then(|(place, _)| place.parse().ok()),
            _ => None,
        };
        prose::keyed(text, of, self.language().copy_code(), done)
    }

    /// The sign and the word of a copy key: it says when it did.
    fn copy(&self, look: Look, press: Press, says: &'static str) -> Block {
        let done = self.copied.as_ref() == Some(&press);
        block(look).press(press).with(Node::Sign(if done { Sign::Done } else { Sign::Copy }, Look::CopySign)).with(words(if done { self.language().copied() } else { says }))
    }

    fn language(&self) -> Language {
        self.facts.language()
    }

    /// The second the message that asked for the work of row `key` was written; when it stands above what is read, the
    /// work's own first line.
    pub fn asked(&self, key: &str) -> Option<i64> {
        let from = rows(&self.items).into_iter().find_map(|row| match row {
            Row::Work(from, end) if self.work_key(end) == key => Some(from),
            _ => None,
        })?;
        self.items[..from].iter().rev().find(|item| item.kind == ItemKind::Sent).or(self.items.get(from)).map(|item| item.at as i64)
    }

    /// Named by what it led to: an older page above adds to it and never renames it.
    fn work_key(&self, end: usize) -> String {
        format!("work-{}", self.items.get(end).map_or("now", |item| &item.id))
    }

    /// Where a file of it is read.
    fn bytes(&self, one: &Media) -> String {
        format!("{}/v1{}", self.facts.root, one.bytes(&self.facts.run).path())
    }

    fn picture(&self, one: &Media, look: Look) -> Node {
        Node::Picture(Picture { look, address: self.bytes(one), name: one.label.clone() })
    }

    /// A picture seen large, the ones before and after it one press away.
    fn large(&self, at: i64, place: usize) -> Vec<Block> {
        let language = self.language();
        let all: Vec<(i64, usize, &Media)> = self.items.iter().filter(|item| !item.media.is_empty()).flat_map(|item| {
            let first = self.first_place(item);
            item.media.iter().enumerate().filter(|(_, one)| one.kind == MediaKind::Image).map(move |(place, one)| (item.at as i64, first + place, one))
        }).collect();
        let Some(here) = all.iter().position(|one| (one.0, one.1) == (at, place)) else {
            return vec![block(Look::Quiet).key("quiet").with(words(language.older_come()))];
        };
        let to = |one: Option<&(i64, usize, &Media)>, says: &str| one.map(|(at, place, _)| block(Look::OwnKey).press(Press::See(format!("{at}.{place}"))).with(words(says)).into());
        let shown = all[here].2;
        vec![
            block(Look::OverTitle).role(crate::node::Role::Heading(2)).key("title").with(words(&shown.label)),
            block(Look::Plain).key("picture").with(self.picture(shown, Look::Large)),
            block(Look::LargeKeys)
                .key("beside")
                .all(to(here.checked_sub(1).and_then(|before| all.get(before)), language.previous()))
                .all(to(all.get(here + 1), language.next()))
                .with(block(Look::OwnKey).goes(self.bytes(shown)).with(words(language.download()))),
        ]
    }

    /// The place of its first picture among those of its second: an address names a picture by both.
    fn first_place(&self, item: &TranscriptItem) -> usize {
        self.items.iter().filter(|one| one.at as i64 == item.at as i64).take_while(|one| !std::ptr::eq(*one, item)).map(|one| one.media.len()).sum()
    }

    /// What a line shows: its pictures and files.
    fn shelf(&self, item: &TranscriptItem) -> Option<Node> {
        self.shows(item, |_| true)
    }

    fn shows(&self, item: &TranscriptItem, is: impl Fn(&Media) -> bool) -> Option<Node> {
        let first = if item.media.is_empty() { return None } else { self.first_place(item) };
        let tile = |(place, one): (usize, &Media)| match one.kind {
            MediaKind::Image => block(Look::PictureKey).press(Press::See(format!("{}.{}", item.at as i64, first + place))).with(self.picture(one, Look::Picture)),
            MediaKind::File => self.file(one),
        };
        let tiles: Vec<Node> = item.media.iter().enumerate().filter(|(_, one)| is(one)).map(|one| tile(one).into()).collect();
        (!tiles.is_empty()).then(|| block(Look::Shelf).all(tiles).into())
    }

    fn file(&self, one: &Media) -> Block {
        block(Look::FileKey)
            .goes(self.bytes(one))
            .with(Node::Sign(Sign::File, Look::KeySign))
            .with(block(Look::FileName).with(words(file_name(one))))
            .all(one.size.map(|size| block(Look::FileSize).with(words(weight(size, self.language()))).into()))
    }

    /// Whether what was asked at line `at`, or before it, is over: he asked again since, or nothing works.
    fn over_at(&self, at: usize) -> bool {
        !self.facts.works || self.items[at + 1..].iter().any(|item| item.kind == ItemKind::Sent)
    }

    /// The files made for each thing he asked, once it is over: under its last line, each as last written.
    fn made(&self) -> Vec<(f64, Block)> {
        let (mut made, mut from) = (Vec::new(), 0);
        while from < self.items.len() {
            let end = self.items[from + 1..].iter().position(|item| item.kind == ItemKind::Sent).map_or(self.items.len(), |more| from + 1 + more);
            let mut files: Vec<&Media> = Vec::new();
            // Those of a message or an answer stand on it.
            for one in self.items[from..end].iter().filter(|item| item.kind == ItemKind::Step).flat_map(|item| &item.media).filter(|one| one.kind == MediaKind::File) {
                files.retain(|held| file_name(held) != file_name(one));
                files.push(one);
            }
            if !files.is_empty() && self.over_at(end - 1) {
                let key = format!("made-{}", self.items[from].id);
                made.push((self.items[end - 1].at, block(Look::Row).key(key).with(block(Look::Shelf).all(files.into_iter().map(|one| self.file(one).into())))));
            }
            from = end;
        }
        made
    }

    fn mine(&self, key: &str, text: &str, beside: Option<Node>, under: Block) -> Block {
        let said = |node| match node {
            Node::Block(one) if one.look == Look::Paragraph => Node::Block(Block { look: Look::HisWords, ..one }),
            other => other,
        };
        let bubble = (!text.trim().is_empty()).then(|| block(Look::Bubble).all(prose::read(text, true).into_iter().map(said)).into());
        block(Look::Row).key(key).with(block(Look::Mine).all(bubble).all(beside).with(under))
    }

    fn leaving(&self, mine: &Leaving) -> Block {
        let language = self.language();
        let stage = self.stage(&mine.key);
        let waits = stage.and_then(|one| one.waits.as_deref()).filter(|waits| !waits.is_empty());
        let (says, back) = match stage.map(|one| one.state.as_str()) {
            _ if mine.failed => (None, false),
            Some("failed") => (None, false),
            Some("queued") if stage.and_then(|one| one.until).is_some_and(|until| until > 0.0 && until < self.now) => (None, false),
            Some("withdrawn") => (Some(self.taken_back(stage)), false),
            Some("read") => (Some(language.has_it()), false),
            Some("received") if waits.is_none() => (Some(language.not_read()), true),
            _ if waits == Some("full") => (Some(language.waits_full()), true),
            _ if waits.is_some() || mine.waits => (Some(language.waits_pc()), mine.kept || mine.waits),
            Some(_) => (Some(language.saved()), true),
            None if mine.kept => (Some(language.saved()), true),
            None => (Some(language.sending()), false),
        };
        let under = match says {
            None => block(Look::Again).press(Press::Again(mine.key.clone())).with(words(language.sent_not())),
            Some(says) => {
                let says = if self.kept_on.as_ref() == Some(&mine.key) { language.take_back_not() } else { says };
                let back = (back && !self.facts.read_only).then(|| block(Look::Again).press(Press::Retract(mine.key.clone())).with(words(language.take_back())).into());
                block(Look::Under).with(block(Look::When).with(words(says))).all(back)
            }
        };
        let files = (!mine.files.is_empty()).then(|| {
            block(Look::Shelf).all(mine.files.iter().map(|file| block(Look::FileKey).with(Node::Sign(Sign::File, Look::KeySign)).with(block(Look::FileName).with(words(&file.name))).into())).into()
        });
        self.mine(&mine.key, &mine.text, files, under)
    }

    /// He took it back.
    fn withdrawn(&self, mine: &Leaving) -> bool {
        self.stage(&mine.key).is_some_and(|one| one.state == "withdrawn")
    }

    fn taken_back(&self, stage: Option<&Stage>) -> &'static str {
        let later = stage.and_then(|one| one.withdrawal.as_deref()) == Some("pending");
        if later { self.language().back_later() } else { self.language().taken_back() }
    }

    fn row(&self, row: Row) -> Block {
        let language = self.language();
        match row {
            Row::Mine(at) => {
                let item = &self.items[at];
                let stage = item.message_id.as_deref().and_then(|key| self.stage(key));
                let more = match stage.map(|one| one.state.as_str()) {
                    Some("withdrawn") => Some(self.taken_back(stage)),
                    Some("failed") => Some(language.not_sent()),
                    _ => None,
                };
                let when = hour(item.at, self.facts.clock);
                self.mine(&item.id, &item.text, self.shelf(item), block(Look::When).with(words(more.map_or(when.clone(), |more| format!("{when} · {more}")))))
            }
            Row::Work(_, end) => {
                let key = self.work_key(end);
                let (sign, look, says) = match self.items.get(end) {
                    None if self.facts.works => (Sign::Working, Look::WorkingSign, language.at_work()),
                    None if self.facts.cut => (Sign::Failed, Look::BadSign, language.stopped()),
                    Some(item) if item.kind == ItemKind::Error => (Sign::Failed, Look::BadSign, language.stopped()),
                    _ => (Sign::Done, Look::WorkSign, language.work_done()),
                };
                block(Look::Row).key(&key).with(
                    block(Look::Work)
                        .press(Press::Work(key))
                        .with(Node::Sign(sign, look))
                        .with(block(Look::WorkWords).with(words(says)))
                        .with(block(Look::WorkMore).with(words(language.see_work())).with(Node::Sign(Sign::More, Look::MoreSign))),
                )
            }
            Row::Answer(at) => {
                let item = &self.items[at];
                block(Look::Row)
                    .key(&item.id)
                    .with(
                        block(Look::AnswerHead)
                            .with(Node::Sign(Sign::Agent, Look::AnswerFace))
                            .with(block(Look::AnswerName).with(words(MAIN)))
                            .with(self.copy(Look::CopyKey, Press::Copy(item.id.clone()), language.copy_answer())),
                    )
                    .with(block(Look::Answer).all(self.prose(&item.text, &item.id)).all(self.shelf(item)))
            }
            Row::Failed(at) => {
                let item = &self.items[at];
                let said = failure::read(&item.text, language);
                let (sign, look) = if said.limit { (Sign::Waiting, Look::WaitSign) } else { (Sign::Failed, Look::BadSign) };
                let why = said.own.map(|_| block(Look::OwnKey).press(self.opens(at)).with(words(language.why())).into());
                block(Look::Row).key(&item.id).with(block(Look::Failed).with(Node::Sign(sign, look)).with(block(Look::WorkWords).with(words(said.says)))).all(why)
            }
        }
    }

    /// A question's card: its words, its answers one press each, his own words; answered, what he said.
    fn asks(&self, one: &Asks) -> Block {
        let language = self.language();
        let mine = self.answers.iter().find(|mine| mine.id == one.id);
        let mut card = block(Look::Asks)
            .key(format!("asks-{}", one.id))
            .with(block(Look::AsksHead).with(Node::Sign(Sign::Inbox, Look::KeySign)).with(words(language.question())))
            .with(block(Look::AsksWords).all(prose::read(&one.text, false)));
        if let Some(mine) = mine.filter(|mine| mine.stands != Stands::Failed) {
            let (sign, look) = if mine.stands == Stands::Left { (Sign::Done, Look::WorkSign) } else { (Sign::Working, Look::WorkingSign) };
            return card.with(block(Look::Answered).with(Node::Sign(sign, look)).with(block(Look::WorkWords).with(words(language.answered().replace("{}", &mine.says)))));
        }
        if !one.about.trim().is_empty() && one.about.trim() != one.text.trim() {
            card = card.with(block(Look::AsksWhy).all(prose::read(&one.about, false)));
        }
        if mine.is_some() {
            card = card.with(block(Look::Quiet).with(words(language.answer_not())));
        }
        // A mail to read before it leaves, a page of its own: answered there.
        if one.press != "here" || self.facts.read_only {
            return card.with(block(Look::AnswerKey).goes(self.facts.today.clone()).with(block(Look::ListWords).with(block(Look::ListName).with(words(language.answer_there())))).with(Node::Sign(Sign::More, Look::MoreSign)));
        }
        let answer = |(at, answer): (usize, &Choice)| {
            let detail = (!answer.detail.trim().is_empty()).then(|| block(Look::AnswerSays).with(words(answer.detail.trim())).into());
            block(Look::AnswerKey)
                .press(Press::Answer(one.id.clone(), answer.key.clone()))
                .with(block(Look::ListWords).with(block(Look::ListName).with(words(&answer.label))).all(detail))
                .all((one.advised == Some(at)).then(|| block(Look::Advised).with(words(language.advised())).into()))
                .into()
        };
        let own = one.own_words && self.own.as_ref() != Some(&one.id);
        card.all(one.answers.iter().enumerate().map(answer)).all(own.then(|| block(Look::OwnKey).press(Press::Own(one.id.clone())).with(words(language.own_words())).into()))
    }

    /// The rows in order of time, each question where it was asked: under what led to it, above what he said after. So are the
    /// files made for him, and a message he took back, which no record holds.
    fn told(&self) -> Vec<Block> {
        let mut aside: Vec<(f64, Block)> = Vec::new();
        for (at, one) in self.made() {
            place(&mut aside, |held| held.0 <= at, (at, one));
        }
        for one in &self.asks {
            let at = one.anchor.as_ref().and_then(|anchor| anchor.at).unwrap_or(f64::MAX);
            place(&mut aside, |held| held.0 <= at, (at, self.asks(one)));
        }
        for mine in self.leaving.iter().filter(|mine| self.withdrawn(mine)) {
            place(&mut aside, |held| held.0 <= mine.at, (mine.at, self.leaving(mine)));
        }
        let (mut aside, mut told) = (aside.into_iter().peekable(), Vec::new());
        for row in rows(&self.items) {
            let (Row::Mine(at) | Row::Answer(at) | Row::Failed(at) | Row::Work(at, _)) = row;
            while let Some((_, one)) = aside.next_if(|one| one.0 < self.items[at].at) {
                told.push(one);
            }
            told.push(self.row(row));
        }
        for (_, one) in aside {
            told.push(one);
        }
        told
    }

    /// What stands above its first line, its rows, what is under its last one: each has a key.
    fn rows(&self) -> Vec<Block> {
        let language = self.language();
        let quiet = |key: &str, says: &str| block(Look::Quiet).key(key).with(words(says));
        let mut all = self.told();
        match self.older {
            Older::Whole => {}
            Older::More => all.insert(0, quiet("older", language.older_come())),
            Older::Failed => all.insert(0, quiet("older", language.older_failed()).press(Press::Older)),
        }
        for mine in self.elsewhere() {
            all.push(self.leaving(&mine));
        }
        for mine in self.leaving.iter().filter(|mine| !self.withdrawn(mine)) {
            all.push(self.leaving(mine));
        }
        all.extend(self.goes_on());
        all.extend(self.away.then(|| quiet("away", language.away())));
        all
    }

    /// Under a conversation that stopped before its end: the key that makes it go on.
    fn goes_on(&self) -> Option<Block> {
        let language = self.language();
        // One opened in his editor goes on there.
        if self.facts.works || self.facts.read_only || self.leaving.iter().any(|mine| !self.withdrawn(mine)) || self.facts.run.starts_with("session:") {
            return None;
        }
        let failed = self.items.iter().rev().find(|item| !item.silent() && item.kind != ItemKind::Notice).filter(|item| item.kind == ItemKind::Error);
        if failed.is_none() && !self.facts.cut || failed.is_some_and(|item| !failure::read(&item.text, language).again) {
            return None;
        }
        let key = || block(Look::GoOn).press(Press::GoOn).with(words(language.goes_on()));
        Some(match self.resume {
            Resume::Quiet => block(Look::Shelf).key("end").with(key()),
            Resume::Asked => block(Look::Quiet).key("end").with(words(language.goes_asked())),
            Resume::Failed => block(Look::Shelf).key("end").with(block(Look::Quiet).with(words(language.goes_not()))).with(key()),
        })
    }

    /// Whose conversation it is, where it stands, and on a computer the other places.
    fn head(&self) -> Block {
        let (facts, language) = (&self.facts, self.language());
        let name = facts.project.as_ref().map(|project| project.name.as_str()).filter(|name| !name.is_empty()).unwrap_or(&facts.title);
        let state = facts.works.then(|| block(Look::HeadState).with(Node::Sign(Sign::Working, Look::WorkingSign)).with(words(language.at_work())).into());
        let all = format!("{}/#chat?project=*", facts.root);
        block(Look::Head)
            .key("line")
            .with(self.back(Look::HeadBack).named(language.back()).with(Node::Sign(Sign::Back, Look::KeySign)))
            .with(block(Look::HeadName).goes(all).named(language.projects()).with(block(Look::HeadWords).with(words(name))).with(Node::Sign(Sign::Down, Look::SmallSign)))
            .all(state)
            .all(self.places().into_iter().filter(|place| place.0 != Sign::Inbox).map(|(sign, says, count, lit, key)| {
                Block { look: if lit { Look::HeadKeyLit } else { Look::HeadKey }, ..key }.with(Node::Sign(sign, Look::KeySign)).with(words(says)).all(counted(count)).into()
            }))
    }

    /// One level up.
    fn back(&self, look: Look) -> Block {
        if self.over == Over::Nothing { block(look).goes(format!("{}/#chat?project=*", self.facts.root)) } else { block(look).press(Press::Shut) }
    }

    /// The places one press away: sign, word, how many, whether it is the one shown, and what a press does.
    fn places(&self) -> [(Sign, &'static str, usize, bool, Block); 4] {
        let (facts, language) = (&self.facts, self.language());
        let opens = |over: Over, press: Press| Block::default().press(if self.over == over { Press::Shut } else { press });
        [
            (Sign::Agent, language.agents(), facts.at_work, self.over == Over::Agents, opens(Over::Agents, Press::Agents)),
            (Sign::Inbox, language.for_you(), 0, false, Block::default().goes(format!("{}/#chat?project=*&news=1", facts.root))),
            (Sign::Board, language.board(), 0, false, Block::default().goes(format!("{}&board=1", facts.today))),
            (Sign::Dots, language.more(), 0, self.over == Over::More, opens(Over::More, Press::More)),
        ]
    }

    /// The keys at the bottom of a phone, always there.
    fn bar(&self) -> Vec<Block> {
        let back = self.back(Look::BarKey).key("bar-0").with(block(Look::BarSigns).with(Node::Sign(Sign::Back, Look::KeySign))).with(words(self.language().back()));
        let mut bar = vec![back];
        for (at, (sign, says, count, lit, key)) in self.places().into_iter().enumerate() {
            bar.push(Block { look: if lit { Look::BarKeyLit } else { Look::BarKey }, ..key }.key(format!("bar-{}", at + 1)).with(block(Look::BarSigns).with(Node::Sign(sign, Look::KeySign)).all(counted(count))).with(words(says)));
        }
        bar
    }

    fn over(&self) -> Vec<Block> {
        let language = self.language();
        let titled = |says: &str, mut under: Vec<Block>| {
            under.insert(0, block(Look::OverTitle).role(Role::Heading(2)).key("title").with(words(says)));
            under
        };
        let quiet = |says: &str| block(Look::Quiet).key("quiet").with(words(says));
        match self.over {
            Over::Nothing => Vec::new(),
            Over::Work(at) => titled(language.work(), self.work(at)),
            Over::Picture(at, place) => self.large(at, place),
            Over::Line(..) => self.whole(),
            Over::More => titled(language.more(), self.more()),
            Over::Agents => {
                let list = match &self.crew {
                    Crew::Unread => vec![quiet(language.agents_come())],
                    Crew::Failed => vec![quiet(language.agents_failed()).press(Press::Reread)],
                    Crew::Read(crew) => {
                        let mut his: Vec<&Called> = Vec::new();
                        // Those at work, those that wait, then the others: in each, the last to move first.
                        for one in crew.iter().filter(|one| one.run_id != self.facts.run && one.run_id != self.facts.address && one.role.is_some()) {
                            place(&mut his, |held| (rank(held.status), &one.last_at) <= (rank(one.status), &held.last_at), one);
                        }
                        if his.is_empty() { vec![quiet(language.no_agents())] } else { his.into_iter().take(LISTED).map(|one| self.agent(one)).collect() }
                    }
                };
                titled(language.agents(), list)
            }
        }
    }

    fn agent(&self, one: &Called) -> Block {
        let language = self.language();
        let (sign, look, says) = match one.status {
            Some(RunState::Working) => (Sign::Working, Look::WorkingSign, language.at_work()),
            Some(RunState::Waiting) => (Sign::Waiting, Look::WaitSign, language.waiting()),
            Some(RunState::Done) => (Sign::Done, Look::WorkSign, language.ended()),
            _ => (Sign::Failed, Look::BadSign, language.stopped()),
        };
        let role = one.role.as_deref().unwrap_or_default();
        let named = [if language == Language::French { &one.label_fr } else { "" }, &one.label].into_iter().find(|name| !name.is_empty());
        // The one he talks to has one name everywhere.
        let called = if role == "main" { MAIN.to_owned() } else { named.map_or_else(|| in_words(role), str::to_owned) };
        // What it does, without the file its order is written in (« … — /home/… »).
        let does = if one.name == role { "" } else { one.name.split_once(" — /").map_or(one.name.as_str(), |(does, _)| does) };
        let run: String = one.run_id.chars().filter(|letter| letter.is_ascii_alphanumeric() || "-:_".contains(*letter)).collect();
        block(Look::ListKey)
            .key(format!("agent-{run}"))
            .goes(format!("{}&agent={run}", self.facts.today))
            .with(Node::Sign(sign, look))
            .with(block(Look::ListWords).with(block(Look::ListName).with(words(called))).with(block(Look::ListAbout).with(words(match does {
                "" => says.to_owned(),
                does => format!("{says} · {does}"),
            }))))
    }

    /// What is seldom asked, each on the page that has it.
    fn more(&self) -> Vec<Block> {
        let (facts, language) = (&self.facts, self.language());
        let mut places = Vec::new();
        if facts.project.is_some() {
            for (says, more) in [(language.meeting(), "&meet=1"), (language.files(), "&files="), (language.team(), "&team=1"), (language.settings(), "&settings=1")] {
                places.push((says, facts.place(more)));
            }
        }
        places.push((language.usual(), facts.today.clone()));
        let line = |(at, (says, address)): (usize, (&str, String))| {
            block(Look::ListKey).key(format!("more-{at}")).goes(address).with(block(Look::ListWords).with(block(Look::ListName).with(words(says)))).with(Node::Sign(Sign::More, Look::MoreSign))
        };
        places.into_iter().enumerate().map(line).collect()
    }

    /// The work asked at `at`, step by step. The agents it called stand in their own list, never here.
    fn work(&self, at: i64) -> Vec<Block> {
        let language = self.language();
        let from = self.items.iter().position(|item| item.at as i64 >= at).unwrap_or(self.items.len());
        let asked = self.items.get(from).filter(|item| item.kind == ItemKind::Sent);
        let first = from + usize::from(asked.is_some());
        let end = self.items[first..].iter().position(|item| item.kind == ItemKind::Sent).map_or(self.items.len(), |more| first + more);
        let mut all = Vec::new();
        all.extend(asked.filter(|item| !item.text.trim().is_empty()).map(|item| block(Look::Asked).key("asked").with(block(Look::AskedWords).with(words(item.text.trim())))));
        let quoted = all.len();
        let line = |item: &TranscriptItem, at: usize, says: String| {
            block(Look::Step)
                .key(format!("step-{}", item.id))
                .press(self.opens(at))
                .with(block(Look::StepHour).with(words(hour(item.at, self.facts.clock))))
                .with(block(Look::StepWords).with(words(says)))
                .with(Node::Sign(Sign::More, Look::MoreSign))
        };
        for at in first..end {
            let item = &self.items[at];
            // The error it ended on has its own row, under the work.
            if item.silent() || item.kind == ItemKind::Error && ended_on(&self.items, at) {
                continue;
            }
            match item.kind {
                ItemKind::Step => {
                    all.extend(step::said(item, language).map(|(kind, on)| line(item, at, if on.is_empty() { kind } else { format!("{kind} · {on}") })));
                    // Its files stand under the answer once the work is over (`made`).
                    all.extend(self.shows(item, |one| one.kind == MediaKind::Image || !self.over_at(at)).map(|shelf| block(Look::Said).key(format!("shows-{}", item.id)).with(shelf)));
                }
                ItemKind::Error => all.push(line(item, at, failure::read(&item.text, language).says)),
                ItemKind::Said | ItemKind::Final => all.push(block(Look::Said).key(format!("step-{}", item.id)).all(self.prose(&item.text, &item.id)).all(self.shelf(item))),
                _ => {}
            }
        }
        if all.len() == quoted {
            all.push(block(Look::Quiet).key("quiet").with(words(language.no_steps())));
        }
        all
    }

    /// The line he opened, whole: what was asked and what came back; an error, as it was written.
    fn whole(&self) -> Vec<Block> {
        let language = self.language();
        let quiet = |says: &str| block(Look::Quiet).key("quiet").with(words(says));
        let title = |says: String| block(Look::OverTitle).role(Role::Heading(2)).key("title").with(words(says));
        let side = |key: &str, says: &str, text: &str| {
            let drawn = text.char_indices().nth(DRAWN).map_or(text, |(end, _)| &text[..end]);
            let key_of = block(Look::KeptKey).press(Press::Copy(key.into())).named(language.copy_code()).with(Node::Sign(if self.copied == Some(Press::Copy(key.into())) { Sign::Done } else { Sign::Copy }, Look::CopySign));
            [
                block(Look::StepSide).key(format!("{key}-name")).with(words(says)),
                block(Look::Kept).key(key).with(block(Look::KeptCode).role(Role::Code).with(words(drawn))).with(key_of),
            ]
        };
        let Some(item) = self.line() else { return vec![quiet(language.older_come())] };
        if item.kind == ItemKind::Error {
            let said = failure::read(&item.text, language);
            let mut all = vec![title(said.says)];
            if let Some(own) = &said.own {
                all.extend(side(RETURNED, language.returned(), own));
            }
            return all;
        }
        let tool = item.tool.as_deref().unwrap_or_default();
        let (kind, on) = step::said(item, language).unwrap_or_else(|| (language.tool().to_owned(), String::new()));
        let head = title(kind);
        // What it thought is all in its line.
        if tool == "thinking" {
            return vec![head, block(Look::Said).key("words").all(self.prose(&item.text, &item.id))];
        }
        let mut all = vec![head];
        if !on.is_empty() {
            all.push(block(Look::Said).key("about").with(words(on)));
        }
        match &self.opened {
            Opened::Unread => all.push(quiet(language.step_comes())),
            Opened::Failed => all.push(block(Look::Again).key("quiet").press(Press::Reread).with(words(language.step_failed()))),
            Opened::Read(told) => {
                let text = |side: &Option<StepText>| side.as_ref().map(|side| side.text.clone()).filter(|text| !text.trim().is_empty());
                let (given, returned) = told.step.as_ref().map(|step| (text(&step.input), text(&step.output))).unwrap_or_default();
                let missing = match (told.rest.as_deref(), &told.step) {
                    (Some("coming"), _) => Some(language.step_comes()),
                    (Some("away"), _) => Some(language.step_away()),
                    (None | Some("here"), Some(step)) if returned.is_none() => Some(if step.ok.is_none() && self.facts.works { language.at_work() } else { language.step_nothing() }),
                    (_, None) => Some(language.step_none()),
                    _ => None,
                };
                if let Some(text) = given {
                    all.extend(side(GIVEN, language.given(), &text));
                }
                if let Some(text) = returned {
                    all.extend(side(RETURNED, language.returned(), &text));
                }
                all.extend(missing.map(quiet));
            }
        }
        all
    }

    /// The files he joins to what he writes.
    fn joining(&self) -> Vec<Block> {
        let language = self.language();
        let one = |one: &Joined| {
            let about = if one.failed { Some(language.attach_failed()) } else { one.held.is_none().then(|| language.attaching()) };
            block(Look::FileKey)
                .key(format!("joined-{}", one.key))
                .press(Press::Detach(one.key.clone()))
                .named(language.detach())
                .with(Node::Sign(Sign::File, Look::KeySign))
                .with(block(Look::FileName).with(words(&one.name)))
                .all(about.map(|says| block(Look::FileSize).with(words(says)).into()))
                .with(Node::Sign(Sign::Close, Look::SmallSign))
        };
        // The question his words answer, over the box they are written in.
        let own = self.own.as_ref().and_then(|own| self.asks.iter().find(|one| one.id == *own)).map(|asks| {
            block(Look::FileKey)
                .key("own")
                .press(Press::Own(asks.id.clone()))
                .named(language.own_not())
                .with(block(Look::FileSize).with(words(language.answers())))
                .with(block(Look::FileName).with(words(asks.text.lines().next().unwrap_or_default())))
                .with(Node::Sign(Sign::Close, Look::SmallSign))
        });
        let voice = match self.voice {
            Voice::Quiet | Voice::Heard => None,
            Voice::Writes => Some(block(Look::Quiet).key("voice").with(words(language.voice_writes()))),
            Voice::Failed => Some(block(Look::Again).key("voice").press(Press::Speak).with(words(language.voice_failed()))),
            Voice::Refused => Some(block(Look::Quiet).key("voice").with(words(language.voice_refused()))),
        };
        let stop = self.stopping.map(|agents| {
            let says = if agents == 1 { language.stop_one().to_owned() } else { language.stop_many().replace("{}", &agents.to_string()) };
            block(Look::StopAsk)
                .key("stop-ask")
                .with(block(Look::WorkWords).with(words(says)))
                .with(block(Look::StopYes).press(Press::StopAll).with(words(language.stop_yes())))
                .with(block(Look::OwnKey).press(Press::Stop).with(words(language.stop_no())))
        });
        let left = self.stop_left.then(|| block(Look::Quiet).key("stop-left").with(words(language.stop_left())));
        let mut all = Vec::new();
        for more in [stop, left, own, voice] {
            all.extend(more);
        }
        for joined in &self.joined {
            all.push(one(joined));
        }
        all
    }

    /// The box's own line.
    fn keys(&self) -> Vec<Block> {
        let (facts, language) = (&self.facts, self.language());
        let key = |name: &str, on: bool, press: Press, says: &'static str, sign: Sign| {
            let key = block(if on { Look::BoxKey } else { Look::BoxKeyOff }).key(name).named(says).with(Node::Sign(sign, Look::SendSign));
            if on { key.press(press) } else { key }
        };
        let pc = block(Look::BoxPc).key("pc").all((!facts.pc.is_empty()).then(|| block(if facts.pc_off { Look::DotOff } else { Look::Dot }).into())).with(block(Look::BoxPcName).with(words(&facts.pc)));
        let last = if self.far && self.new_below {
            block(Look::BoxKeyNew).key("last").press(Press::Last).with(Node::Sign(Sign::Last, Look::SmallSign)).with(words(language.new_lines()))
        } else {
            key("last", self.far, Press::Last, language.last_line(), Sign::Last)
        };
        [pc, last, key("before", self.more_above, Press::Before, language.message_before(), Sign::Before)]
            .into_iter()
            .chain(facts.works.then(|| block(Look::StopKey).key("stop").press(Press::Stop).named(language.stop()).with(Node::Sign(Sign::Stop, Look::SendSign))))
            .collect()
    }

    fn mic(&self) -> Vec<Block> {
        let (look, says) = if self.voice == Voice::Heard { (Look::BoxKeyLit, self.language().speak_end()) } else { (Look::BoxKey, self.language().speak()) };
        vec![block(look).key("speak").press(Press::Speak).named(says).with(Node::Sign(if self.voice == Voice::Heard { Sign::Stop } else { Sign::Mic }, Look::SendSign))]
    }

    /// The row of his last message above the row `seen`; None: there is none among those read.
    pub fn before(&self, seen: &str) -> Option<&str> {
        let end = self.items.iter().position(|item| item.id == seen).or_else(|| {
            // A line of work is named by the line it led to.
            let of = seen.strip_prefix("work-")?;
            self.items.iter().position(|item| item.id == of)
        }).unwrap_or(self.items.len());
        self.items[..end].iter().rev().find(|item| item.kind == ItemKind::Sent).map(|item| item.id.as_str())
    }

    /// `part` as it stands: its blocks, each with a key.
    pub fn part(&self, part: Part) -> Vec<Block> {
        match part {
            Part::Head => vec![self.head()],
            Part::Rows => self.rows(),
            Part::Over => self.over(),
            Part::Joined => self.joining(),
            Part::Bar => self.bar(),
            Part::Keys if self.facts.read_only => Vec::new(),
            Part::Mic if self.facts.read_only => Vec::new(),
            Part::Keys => self.keys(),
            Part::Mic => self.mic(),
        }
    }

    /// What the box says before he does.
    pub fn hint(&self) -> String {
        self.language().ask().replace("{}", MAIN)
    }

    /// The box he writes in.
    pub fn dock(&self) -> Block {
        let language = self.language();
        if self.facts.read_only {
            return block(Look::Quiet).with(words(language.read_only()));
        }
        let line = block(Look::BoxLine)
            .with(block(Look::AttachKey).press(Press::Attach).named(language.attach()).with(Node::Sign(Sign::Attach, Look::SendSign)))
            .with(Node::Field(Field { look: Look::Field, hint: self.hint() }))
            .with(block(Look::Plain).key("mic").all(self.mic().into_iter().map(Node::from)))
            .with(block(Look::SendKey).press(Press::Send).named(language.send()).with(Node::Sign(Sign::Send, Look::SendSign)));
        block(Look::Box).with(block(Look::BoxKeys).key("keys").all(self.keys().into_iter().map(Node::from))).with(line)
    }
}

fn counted(count: usize) -> Option<Node> {
    (count > 0).then(|| block(Look::Count).with(words(count.to_string())).into())
}

fn rank(stands: Option<RunState>) -> u8 {
    match stands {
        Some(RunState::Working) => 0,
        Some(RunState::Waiting) => 1,
        _ => 2,
    }
}

/// `size` bytes as he reads them.
/// `one` put after those `before` it: these lists are short, and a page carries no sort for them.
fn place<T>(among: &mut Vec<T>, before: impl FnMut(&T) -> bool, one: T) {
    let at = among.partition_point(before);
    among.insert(at, one);
}

fn file_name(one: &Media) -> &str {
    if one.label.is_empty() { &one.name } else { &one.label }
}

/// A role nobody named, in plain words: « app-engineer » → « App engineer ».
fn in_words(role: &str) -> String {
    let plain = role.replace(['-', '_'], " ");
    let mut letters = plain.chars();
    letters.next().map(|first| first.to_uppercase().chain(letters).collect()).unwrap_or_default()
}

fn weight(size: u64, language: Language) -> String {
    let (kilo, mega) = if language == Language::French { ("ko", "Mo") } else { ("KB", "MB") };
    if size < 1_000_000 { format!("{} {kilo}", size.div_ceil(1000)) } else { format!("{} {mega}", (size + 500_000) / 1_000_000) }
}

#[cfg(test)]
#[path = "conversation_test.rs"]
mod tests;
