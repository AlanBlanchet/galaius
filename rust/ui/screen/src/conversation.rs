//! A conversation: his messages, one line for the work each asked, the answers; and what he opens over it: that work step by
//! step, its agents, what is seldom asked.

use galaius_ui_core::api::{Attached, ItemKind, Media, MediaKind, RunState, TranscriptItem};
use galaius_ui_core::client::Ask as _;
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
    /// Where the app stands on its server: « » or « /plateform ».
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

impl Facts {
    pub fn knows(&mut self, row: Record) {
        self.at_work = row.at_work.iter().filter(|run| **run != self.run).count();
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
}

impl Over {
    /// As the address names it, after the conversation's own.
    pub fn word(self) -> String {
        match self {
            Self::Nothing => String::new(),
            Self::Work(at) => format!("work={at}"),
            Self::Agents => "agents=1".into(),
            Self::More => "more=1".into(),
        }
    }

    /// What `query` (with or without its « ? ») names.
    pub fn of(query: &str) -> Self {
        query.trim_start_matches('?').split('&').find_map(|pair| match pair.split_once('=')? {
            ("work", at) => at.split('.').next()?.parse().ok().map(Self::Work),
            ("agents", _) => Some(Self::Agents),
            ("more", _) => Some(Self::More),
            _ => None,
        }).unwrap_or_default()
    }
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
}

impl Part {
    pub fn name(self) -> &'static str {
        match self {
            Self::Head => "head",
            Self::Rows => "rows",
            Self::Over => "over",
            Self::Joined => "joined",
            Self::Bar => "bar",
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

    /// The pictures, then the files of a line.
    fn shelf(&self, media: &[Media]) -> Option<Node> {
        let address = |one: &Media| format!("{}/v1{}", self.facts.root, one.bytes(&self.facts.run).path());
        let tile = |one: &Media| match one.kind {
            MediaKind::Image => block(Look::PictureKey).goes(address(one)).with(Node::Picture(Picture { look: Look::Picture, address: address(one), name: one.label.clone() })),
            MediaKind::File => block(Look::FileKey)
                .goes(address(one))
                .with(Node::Sign(Sign::File, Look::KeySign))
                .with(block(Look::FileName).with(words(&one.label)))
                .all(one.size.map(|size| block(Look::FileSize).with(words(weight(size, self.language()))).into())),
        };
        (!media.is_empty()).then(|| block(Look::Shelf).all(media.iter().map(|one| tile(one).into())).into())
    }

    fn mine(&self, key: &str, text: &str, beside: Option<Node>, under: Block) -> Block {
        let bubble = (!text.trim().is_empty()).then(|| block(Look::Bubble).all(prose::read(text, true)).into());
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
                self.mine(&item.id, &item.text, self.shelf(&item.media), block(Look::When).with(words(hour(item.at, self.facts.clock))))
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
                    .with(block(Look::Answer).all(prose::read(&item.text, false)).all(self.shelf(&item.media)))
            }
        }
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
        above.into_iter().chain(rows(&self.items).into_iter().map(|row| self.row(row))).chain(self.leaving.iter().map(|mine| self.leaving(mine))).chain(away).collect()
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
                ItemKind::Said | ItemKind::Final => Some(block(Look::Said).key(format!("step-{}", item.id)).all(prose::read(&item.text, false)).all(self.shelf(&item.media))),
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
        self.joined.iter().map(one).collect()
    }

    /// `part` as it stands: its blocks, each with a key.
    pub fn part(&self, part: Part) -> Vec<Block> {
        match part {
            Part::Head => vec![self.head()],
            Part::Rows => self.rows(),
            Part::Over => self.over(),
            Part::Joined => self.joining(),
            Part::Bar => self.bar(),
        }
    }

    /// The box he writes in.
    pub fn dock(&self) -> Block {
        let language = self.language();
        if self.facts.read_only {
            return block(Look::Quiet).with(words(language.read_only()));
        }
        block(Look::Box)
            .with(block(Look::AttachKey).press(Press::Attach).named(language.attach()).with(Node::Sign(Sign::Attach, Look::SendSign)))
            .with(Node::Field(Field { look: Look::Field, hint: language.ask().replace("{}", MAIN) }))
            .with(block(Look::SendKey).press(Press::Send).named(language.send()).with(Node::Sign(Sign::Send, Look::SendSign)))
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
