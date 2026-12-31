//! A conversation: his messages, one line for the work each asked, the answers; and what he opens over it: that work step by
//! step, its agents, what is seldom asked.

use galaius_ui_core::api::{Attached, ItemKind, Media, MediaKind, RunState, TranscriptItem};
use galaius_ui_core::client::Ask as _;
use galaius_ui_core::lists::{Anchor, Choice};
use galaius_ui_core::merge;
use galaius_ui_core::stream::Update;
use serde::{Deserialize, Serialize};

use crate::look::Look;
use crate::node::{block, words, Block, Field, Node, Picture, Press};
use crate::prose;
use crate::sign::Sign;
use crate::words::{Language, Words as _};

/// What is known of it beside its lines. A page carries it from the server to its program.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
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
    /// It is itself at work: it can be told to stop.
    pub runs: bool,
    /// The computer it runs on, and whether that one is off.
    pub pc: String,
    pub pc_off: bool,
    pub read_only: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Project {
    pub id: String,
    pub name: String,
}

/// What its record (`GET …/project-conversations/{run}`) says that this screen shows.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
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
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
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

/// What waits on him (`GET …/for-you`), as far as this screen shows it.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Waits {
    pub items: Vec<Asks>,
}

/// A question an agent put to him.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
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
        self.runs = row.state == Some(RunState::Working);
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
    /// The server holds it until its computer is back.
    pub waits: bool,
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
        }
    }

    /// What `query` (with or without its « ? ») names.
    pub fn of(query: &str) -> Self {
        query.trim_start_matches('?').split('&').find_map(|pair| match pair.split_once('=')? {
            ("work", at) => at.split('.').next()?.parse().ok().map(Self::Work),
            ("picture", place) => place.split_once('.').and_then(|(at, place)| Some(Self::Picture(at.parse().ok()?, place.parse().ok()?))),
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
    pub more_above: bool,
    /// The server does not answer.
    pub away: bool,
}

/// Who answers in a conversation of his.
const MAIN: &str = "Galaius";
/// Agents listed at most.
const LISTED: usize = 60;

/// One row, by the lines it is made of.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Row {
    Mine(usize),
    /// Work done in lines `.0` to `.1` (excluded).
    Work(usize, usize),
    Answer(usize),
}

/// The rows of `items`, in order of time. What an agent did and said on the way is one line of work; ends of turns that say
/// nothing are part of it.
pub fn rows(items: &[TranscriptItem]) -> Vec<Row> {
    let (mut rows, mut work) = (Vec::new(), None);
    for (at, item) in items.iter().enumerate() {
        let row = match item.kind {
            ItemKind::Sent => Row::Mine(at),
            ItemKind::Final | ItemKind::Error if !item.silent() => Row::Answer(at),
            ItemKind::Step | ItemKind::Said | ItemKind::Notice => {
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
        let mine = Leaving { key, text: text.into(), files, at, failed: false, waits: false };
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

    /// The words of the row `key` names, as they were written.
    pub fn words(&self, key: &str) -> Option<&str> {
        self.items.iter().find(|item| item.id == key).map(|item| item.text.as_str())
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
        let all: Vec<(i64, usize, &Media)> = self.items.iter().flat_map(|item| item.media.iter().enumerate().filter(|(_, one)| one.kind == MediaKind::Image).map(|(place, one)| (item.at as i64, place, one))).collect();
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

    /// The pictures, then the files of a line.
    fn shelf(&self, item: &TranscriptItem) -> Option<Node> {
        let media = &item.media;
        let tile = |(place, one): (usize, &Media)| match one.kind {
            MediaKind::Image => block(Look::PictureKey).press(Press::See(format!("{}.{place}", item.at as i64))).with(self.picture(one, Look::Picture)),
            MediaKind::File => block(Look::FileKey)
                .goes(self.bytes(one))
                .with(Node::Sign(Sign::File, Look::KeySign))
                .with(block(Look::FileName).with(words(&one.label)))
                .all(one.size.map(|size| block(Look::FileSize).with(words(weight(size, self.language()))).into())),
        };
        (!media.is_empty()).then(|| block(Look::Shelf).all(media.iter().enumerate().map(|one| tile(one).into())).into())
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
        let under = if mine.failed {
            block(Look::Again).press(Press::Again(mine.key.clone())).with(words(language.sent_not()))
        } else {
            block(Look::When).with(words(if mine.waits { language.waits_pc() } else { language.sending() }))
        };
        let files = (!mine.files.is_empty()).then(|| {
            block(Look::Shelf).all(mine.files.iter().map(|file| block(Look::FileKey).with(Node::Sign(Sign::File, Look::KeySign)).with(block(Look::FileName).with(words(&file.name))).into())).into()
        });
        self.mine(&mine.key, &mine.text, files, under)
    }

    fn row(&self, row: Row) -> Block {
        let language = self.language();
        match row {
            Row::Mine(at) => {
                let item = &self.items[at];
                self.mine(&item.id, &item.text, self.shelf(item), block(Look::When).with(words(hour(item.at, self.facts.clock))))
            }
            Row::Work(_, end) => {
                let key = self.work_key(end);
                let (sign, look, says) = if self.facts.works && end == self.items.len() { (Sign::Working, Look::WorkingSign, language.at_work()) } else { (Sign::Done, Look::WorkSign, language.work_done()) };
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
                            .with(
                                block(Look::CopyKey)
                                    .press(Press::Copy(item.id.clone()))
                                    .with(Node::Sign(Sign::Copy, Look::CopySign))
                                    .with(words(language.copy_answer())),
                            ),
                    )
                    .with(block(Look::Answer).all(prose::read(&item.text, false)).all(self.shelf(item)))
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

    /// The rows in order of time, each question where it was asked: under what led to it, above what he said after.
    fn told(&self) -> Vec<Block> {
        let when = |one: &Asks| one.anchor.as_ref().and_then(|anchor| anchor.at).unwrap_or(f64::MAX);
        let mut asks: Vec<&Asks> = self.asks.iter().collect();
        asks.sort_by(|one, other| when(one).total_cmp(&when(other)));
        let (mut asks, mut told) = (asks.into_iter().peekable(), Vec::new());
        for row in rows(&self.items) {
            let (Row::Mine(at) | Row::Answer(at) | Row::Work(at, _)) = row;
            while let Some(one) = asks.next_if(|one| when(one) < self.items[at].at) {
                told.push(self.asks(one));
            }
            told.push(self.row(row));
        }
        told.extend(asks.map(|one| self.asks(one)));
        told
    }

    /// What stands above its first line, its rows, what is under its last one: each has a key.
    fn rows(&self) -> Vec<Block> {
        let language = self.language();
        let quiet = |key: &str, says: &str| block(Look::Quiet).key(key).with(words(says));
        let above = match self.older {
            Older::Whole => None,
            Older::More => Some(quiet("older", language.older_come())),
            Older::Failed => Some(quiet("older", language.older_failed()).press(Press::Older)),
        };
        let away = self.away.then(|| quiet("away", language.away()));
        above.into_iter().chain(self.told()).chain(self.leaving.iter().map(|mine| self.leaving(mine))).chain(away).collect()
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
        let places = self.places().into_iter().enumerate().map(|(at, (sign, says, count, lit, key))| {
            Block { look: if lit { Look::BarKeyLit } else { Look::BarKey }, ..key }.key(format!("bar-{}", at + 1)).with(block(Look::BarSigns).with(Node::Sign(sign, Look::KeySign)).all(counted(count))).with(words(says))
        });
        std::iter::once(back).chain(places).collect()
    }

    fn over(&self) -> Vec<Block> {
        let language = self.language();
        let title = |says: &str| block(Look::OverTitle).role(crate::node::Role::Heading(2)).key("title").with(words(says));
        let quiet = |says: &str| block(Look::Quiet).key("quiet").with(words(says));
        match self.over {
            Over::Nothing => Vec::new(),
            Over::Work(at) => std::iter::once(title(language.work())).chain(self.work(at)).collect(),
            Over::Picture(at, place) => self.large(at, place),
            Over::More => std::iter::once(title(language.more())).chain(self.more()).collect(),
            Over::Agents => {
                let list = match &self.crew {
                    Crew::Unread => vec![quiet(language.agents_come())],
                    Crew::Failed => vec![quiet(language.agents_failed()).press(Press::Reread)],
                    Crew::Read(crew) => {
                        let mut crew: Vec<&Called> = crew.iter().filter(|one| one.run_id != self.facts.run && one.run_id != self.facts.address && one.role.is_some()).collect();
                        // Those at work, those that wait, then the others: in each, the last to move first.
                        crew.sort_by(|one, other| rank(one.status).cmp(&rank(other.status)).then_with(|| other.last_at.cmp(&one.last_at)));
                        if crew.is_empty() { vec![quiet(language.no_agents())] } else { crew.into_iter().take(LISTED).map(|one| self.agent(one)).collect() }
                    }
                };
                std::iter::once(title(language.agents())).chain(list).collect()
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
        let called = [if language == Language::French { &one.label_fr } else { "" }, &one.label, role].into_iter().find(|name| !name.is_empty()).unwrap_or(&one.name);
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
        let of_project = facts.project.as_ref().map(|_| {
            [(language.meeting(), "&meet=1"), (language.files(), "&files="), (language.team(), "&team=1"), (language.settings(), "&settings=1")].map(|(says, more)| (says, facts.place(more)))
        });
        let line = |(at, (says, address)): (usize, (&str, String))| {
            block(Look::ListKey).key(format!("more-{at}")).goes(address).with(block(Look::ListWords).with(block(Look::ListName).with(words(says)))).with(Node::Sign(Sign::More, Look::MoreSign))
        };
        of_project.into_iter().flatten().chain([(language.usual(), facts.today.clone())]).enumerate().map(line).collect()
    }

    /// The work asked at `at`, step by step. The agents it called stand in their own list, never here.
    fn work(&self, at: i64) -> Vec<Block> {
        let language = self.language();
        let from = self.items.iter().position(|item| item.at as i64 >= at).unwrap_or(self.items.len());
        let asked = self.items.get(from).filter(|item| item.kind == ItemKind::Sent);
        let first = from + usize::from(asked.is_some());
        let end = self.items[first..].iter().position(|item| item.kind == ItemKind::Sent).map_or(self.items.len(), |more| first + more);
        let quote = asked.filter(|item| !item.text.trim().is_empty()).map(|item| block(Look::Asked).key("asked").with(block(Look::AskedWords).with(words(item.text.trim()))));
        let mut steps: Vec<Block> = self.items[first..end]
            .iter()
            .filter(|item| !item.silent())
            .filter_map(|item| match item.kind {
                ItemKind::Step => {
                    let kind = step(item.tool.as_deref().unwrap_or_default(), language)?;
                    let says = item.text.lines().next().unwrap_or_default().trim();
                    let line = if says.is_empty() { kind.to_owned() } else { format!("{kind} · {says}") };
                    Some(block(Look::Step).key(format!("step-{}", item.id)).with(block(Look::StepHour).with(words(hour(item.at, self.facts.clock)))).with(block(Look::StepWords).with(words(line))))
                }
                ItemKind::Said | ItemKind::Final => Some(block(Look::Said).key(format!("step-{}", item.id)).all(prose::read(&item.text, false)).all(self.shelf(item))),
                _ => None,
            })
            .collect();
        if steps.is_empty() {
            steps.push(block(Look::Quiet).key("quiet").with(words(language.no_steps())));
        }
        quote.into_iter().chain(steps).collect()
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
        own.into_iter().chain(voice).chain(self.joined.iter().map(one)).collect()
    }

    /// The box's own line.
    fn keys(&self) -> Vec<Block> {
        let (facts, language) = (&self.facts, self.language());
        let key = |name: &str, on: bool, press: Press, says: &'static str, sign: Sign| {
            let key = block(if on { Look::BoxKey } else { Look::BoxKeyOff }).key(name).named(says).with(Node::Sign(sign, Look::SendSign));
            if on { key.press(press) } else { key }
        };
        let pc = block(Look::BoxPc).key("pc").all((!facts.pc.is_empty()).then(|| block(if facts.pc_off { Look::DotOff } else { Look::Dot }).into())).with(block(Look::BoxPcName).with(words(&facts.pc)));
        [pc, key("last", self.far, Press::Last, language.last_line(), Sign::Last), key("before", self.more_above, Press::Before, language.message_before(), Sign::Before)]
            .into_iter()
            .chain(facts.runs.then(|| block(Look::SendKey).key("stop").press(Press::Stop).named(language.stop()).with(Node::Sign(Sign::Stop, Look::SendSign))))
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
fn weight(size: u64, language: Language) -> String {
    let (kilo, mega) = if language == Language::French { ("ko", "Mo") } else { ("KB", "MB") };
    if size < 1_000_000 { format!("{} {kilo}", size.div_ceil(1000)) } else { format!("{} {mega}", (size + 500_000) / 1_000_000) }
}

/// What a step is, in a word, by its tool; None: a word between agents, told in their own list.
fn step(tool: &str, language: Language) -> Option<&'static str> {
    let call = tool.rsplit("__").next().unwrap_or(tool);
    Some(match call {
        "Agent" | "Task" | "SendMessage" | "message" | "received" | "ListAgents" => return None,
        _ if call.starts_with("agent_") || call.starts_with("agents_") => return None,
        "Bash" | "Shell" | "shell" | "exec_command" | "commandExecution" => language.command(),
        "Read" | "NotebookRead" | "LS" | "read_file" => language.file_read(),
        "Edit" | "MultiEdit" | "NotebookEdit" | "fileChange" | "apply_patch" | "Write" => language.edit(),
        "Grep" | "Glob" => language.looked_up(),
        "WebSearch" | "WebFetch" => language.web(),
        "navigate" | "run_actions" | "get_page_state" | "screenshot" => language.browser(),
        "TodoWrite" | "TaskCreate" | "TaskUpdate" | "TaskList" | "TaskGet" => language.plan(),
        "thinking" => language.thinking(),
        _ => language.tool(),
    })
}

#[cfg(test)]
#[path = "conversation_test.rs"]
mod tests;
