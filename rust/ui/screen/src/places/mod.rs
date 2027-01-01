//! The lists of a project: its board, what waits for him; and what he opens there, a request of his or a thing that waits.
//! One read of each kind, shared by the lists that show it.

use std::collections::BTreeMap;

use chrono::{DateTime, Utc};
use galaius_ui_core::client::{decode, encode};
use galaius_ui_core::lists::Waiting;
use galaius_ui_core::read::Read;
use serde::Serialize;

use crate::conversation::{Over, Part, Project};
use crate::frame::{self, Key, Ways};
use crate::look::Look;
use crate::node::{block, words, Block, Field, Node, Press, Role};
use crate::sign::Sign;
use crate::when::Clock;
use crate::words::{Language, Words as _};

mod board;
mod card;
mod projects;
pub mod told;
mod waits;

pub use board::Slot;
use told::{Card, Lane, Line, Reply, Request, Row};

/// The list shown.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Read)]
#[serde(rename_all = "snake_case")]
pub enum List {
    #[default]
    Board,
    /// « Pour vous »: of one project, or of all.
    Waits,
    /// All his projects.
    Projects,
}

/// Where he stands. A page carries it from the server to its program.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Read)]
#[serde(default)]
pub struct Spot {
    pub list: List,
    /// Where the app stands on its server: « » or « /app ».
    pub root: String,
    /// The same list on the page this one takes the place of.
    pub today: String,
    pub workspace: String,
    /// None: every project's.
    pub project: Option<Project>,
    /// The conversation he came from (« »: none).
    pub from: String,
    pub english: bool,
    /// His clock, in minutes from UTC.
    pub clock: i32,
    /// His projects as they were drawn, for the program that takes them over; empty elsewhere.
    pub lines: Vec<Line>,
    /// What holds this screen draws the places of the app itself: a window, at its side.
    pub held: bool,
}

/// An answer or a reply he gave here.
#[derive(Debug, Clone, PartialEq)]
pub struct Given {
    /// The thing that waited, or the request he replied about.
    pub id: String,
    /// The ready answer he took; None: his own words, `says`.
    pub key: Option<String>,
    pub says: String,
    pub stands: Leaves,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Leaves {
    /// It leaves in a moment: he can still take it back.
    Soon,
    Leaves,
    Left,
    Failed,
}

/// The key that takes a thing away, whatever it is.
pub const DELETE: &str = "delete";

/// What the list shows. A read not made yet is None.
#[derive(Debug, Clone, Default)]
pub struct Places {
    pub spot: Spot,
    /// The time it is (s), as its place last said.
    pub now: f64,
    pub cards: Option<Vec<Card>>,
    pub waits: Option<Vec<Waiting>>,
    pub projects: Option<Vec<Line>>,
    /// His conversations; the list of projects stands without them.
    pub rows: Option<Vec<Row>>,
    /// The conversation each project opened on the last time they were read here: its id, by the project's.
    pub opened_on: Vec<(String, String)>,
    pub replies: Vec<Reply>,
    pub dealt: BTreeMap<String, DateTime<Utc>>,
    /// A read this list needs failed, and nothing was read before.
    pub failed: bool,
    /// The id of what is open over the list; the request it is about, read whole.
    pub open: Option<String>,
    pub request: Option<Request>,
    /// The menu of what is seldom asked is open; the times before are shown; he changes the reply that waits.
    pub more: bool,
    pub past: bool,
    pub changes: bool,
    pub given: Vec<Given>,
    /// The columns shown whole, and where each card stood the last time it was read: none moves under him.
    pub whole: Vec<usize>,
    pub stood: [Vec<String>; 4],
}

impl Spot {
    fn language(&self) -> Language {
        if self.english { Language::English } else { Language::French }
    }

    /// Conversation `run`, here.
    fn conversation(&self, run: &str) -> String {
        format!("{}/c/{}", self.root, encode(run))
    }

    /// Another place of its project on the pages this one takes the place of.
    fn place(&self, more: &str) -> String {
        format!("{}/#chat?project={}{more}", self.root, self.project.as_ref().map_or_else(|| "*".to_owned(), |project| encode(&project.id)))
    }

    fn projects(&self) -> String {
        format!("{}/p/all", self.root)
    }

    /// The same list on the page this one takes the place of.
    fn projects_today(&self) -> String {
        format!("{}/#chat?project=*", self.root)
    }

    /// What the address `place` of a list names (« b/{project}?c={run} », « y/all », « p/all »): the list, its project
    /// (None: every project's), the conversation he came from (« »: none). None: no list is there.
    pub fn named(place: &str) -> Option<(List, Option<String>, String)> {
        let (path, query) = place.split_once('?').unwrap_or((place, ""));
        let (at, of) = path.split_once('/')?;
        let list = match (at, of) {
            ("p", "all") => List::Projects,
            ("y", of) if !of.is_empty() => List::Waits,
            ("b", of) if !of.is_empty() && of != "all" => List::Board,
            _ => return None,
        };
        if of.contains('/') {
            return None;
        }
        let from = query.split('&').find_map(|pair| pair.strip_prefix("c=")).map(decode).unwrap_or_default();
        Some((list, Some(decode(of)).filter(|of| of != "all"), from))
    }

    /// `list` from here, of this project where it has one.
    pub fn list(&self, list: List) -> String {
        let (at, of) = match (list, &self.project) {
            (List::Board, Some(project)) => ("b", encode(&project.id)),
            (List::Board, None) | (List::Projects, _) => return self.projects(),
            (List::Waits, _) => ("y", "all".into()),
        };
        let from = if self.from.is_empty() { String::new() } else { format!("?c={}", encode(&self.from)) };
        format!("{}/{at}/{of}{from}", self.root)
    }
}

impl Places {
    fn language(&self) -> Language {
        self.spot.language()
    }

    fn clock(&self) -> Clock {
        Clock { now: self.now, minutes: self.spot.clock, language: self.language() }
    }

    /// Whether what it needs is read.
    pub fn ready(&self) -> bool {
        match self.spot.list {
            List::Board => self.waits.is_some() && self.cards.is_some(),
            List::Waits => self.waits.is_some(),
            List::Projects => self.projects.is_some(),
        }
    }

    /// What waits on him here, what he answered here among it: it says so where it stood.
    pub fn waits(&mut self, read: Vec<Waiting>) {
        let of = self.spot.project.as_ref().map(|project| project.id.as_str());
        let mut now: Vec<Waiting> = Vec::new();
        // The news first, then the newest; what he read comes after all that still waits.
        let rank = |one: &Waiting| (one.read, one.what != "news");
        for one in read.into_iter().filter(|one| of.is_none() || one.project.as_ref().map(|project| project.id.as_str()) == of) {
            let at = now.partition_point(|held| (rank(held), one.created_at) <= (rank(&one), held.created_at));
            now.insert(at, one);
        }
        for (at, old) in self.waits.take().into_iter().flatten().enumerate() {
            match now.iter_mut().find(|one| one.id == old.id) {
                // Read here, or since: it is never news again.
                Some(one) => one.read |= old.read,
                None if self.given(&old.id).is_some() => now.insert(at.min(now.len()), old),
                None => {}
            }
        }
        self.waits = Some(now);
    }

    pub fn given(&self, id: &str) -> Option<&Given> {
        self.given.iter().find(|given| given.id == id && given.stands != Leaves::Failed)
    }

    fn failed(&self, id: &str) -> bool {
        self.given.iter().any(|given| given.id == id && given.stands == Leaves::Failed)
    }

    fn reply(&self, id: &str) -> Option<&Reply> {
        self.replies.iter().find(|reply| reply.ask == id)
    }

    /// The reply to request `id` that waits for his next message.
    pub fn waiting_reply(&self, id: &str) -> Option<&Reply> {
        self.reply(id).filter(|reply| reply.left_at.is_none())
    }

    pub fn item(&self, id: &str) -> Option<&Waiting> {
        self.waits.iter().flatten().find(|one| one.id == id)
    }

    fn card(&self, id: &str) -> Option<&Card> {
        self.cards.iter().flatten().find(|one| one.id == id)
    }

    /// What is open: a thing that waits, or a request of his.
    pub fn opened(&self) -> Option<(Option<&Card>, Option<&Waiting>)> {
        let id = self.open.as_deref()?;
        let item = self.item(id).or_else(|| self.waits.iter().flatten().find(|one| one.ask.as_deref() == Some(id)));
        let card = self.card(id);
        (card.is_some() || item.is_some()).then_some((card, item))
    }

    /// What the box answers: a thing that waits by its id, or a request; None: no box.
    pub fn answers(&self) -> Option<&str> {
        match self.opened()? {
            (_, Some(item)) => (item.own_words && item.target.is_none() && self.given(&item.id).is_none()).then_some(item.id.as_str()),
            (Some(card), None) => (self.waiting_reply(&card.id).is_none() || self.changes).then_some(card.id.as_str()),
            (None, None) => None,
        }
    }

    fn over(&self) -> bool {
        self.more || self.loose_open() || self.opened().is_some()
    }

    fn back(&self) -> Block {
        if self.over() {
            return Block::default().press(Press::Shut);
        }
        Block::default().goes(if self.spot.from.is_empty() { self.spot.projects() } else { self.spot.conversation(&self.spot.from) })
    }

    fn places(&self) -> [Key; 4] {
        let (spot, language) = (&self.spot, self.language());
        let agents = if spot.from.is_empty() { spot.place("") } else { format!("{}?{}", spot.conversation(&spot.from), Over::Agents.word()) };
        // The list he is on is one press from what is open over it.
        let to = |list: List| if spot.list == list && self.over() { Block::default().press(Press::Shut) } else { Block::default().goes(spot.list(list)) };
        let waiting = self.waits.iter().flatten().filter(|one| !one.read && one.what != "news" && self.given(&one.id).is_none()).count();
        [
            Key { sign: Sign::Agent, says: language.agents(), count: 0, lit: false, on: Block::default().goes(agents) },
            Key { sign: Sign::Inbox, says: language.for_you(), count: waiting, lit: spot.list == List::Waits && !self.more, on: to(List::Waits) },
            Key { sign: Sign::Board, says: language.board(), count: 0, lit: spot.list == List::Board && !self.more, on: to(List::Board) },
            Key { sign: Sign::Dots, says: language.more(), count: 0, lit: self.more, on: Block::default().press(if self.more { Press::Shut } else { Press::More }) },
        ]
    }

    pub fn title(&self) -> String {
        let list = match self.spot.list {
            List::Board => self.language().board(),
            List::Waits => self.language().for_you(),
            List::Projects => return self.language().projects_all().to_owned(),
        };
        self.spot.project.as_ref().map_or_else(|| list.to_owned(), |project| format!("{list} · {}", project.name))
    }

    /// What holds its rows.
    pub fn rows(&self) -> Look {
        match self.spot.list {
            List::Board => Look::Board,
            List::Waits => Look::ListRows,
            List::Projects => Look::Lines,
        }
    }

    /// What the box he answers in says before he does.
    pub fn hint(&self) -> &'static str {
        self.language().reply_hint()
    }

    /// Whether the list scrolls inside its own columns, never as a whole.
    pub fn still(&self) -> bool {
        self.spot.list == List::Board
    }

    /// `part` as it stands: its blocks, each with a key.
    pub fn part(&self, part: Part) -> Vec<Block> {
        let language = self.language();
        match part {
            Part::Head if self.spot.list == List::Projects => vec![self.projects_head()],
            Part::Bar if self.spot.list == List::Projects => frame::keys(self.apps(), 0),
            Part::Dock if self.spot.list == List::Projects => vec![self.asks_new()],
            Part::Rows if self.spot.list == List::Projects => if self.ready() { self.projects() } else { vec![self.unread()] },
            Part::Over if self.loose_open() => self.loose_rows(),
            Part::Head => {
                let name = self.spot.project.as_ref().map_or(language.projects_all(), |project| project.name.as_str());
                vec![frame::head(language, name, None, Ways { back: self.back(), projects: self.spot.projects() }, self.places())]
            }
            Part::Bar => frame::bar(language, self.back(), self.places()),
            Part::Rows if !self.ready() => vec![self.titled(), self.unread()],
            Part::Rows if self.spot.list == List::Board => vec![self.titled(), self.board()],
            Part::Rows => std::iter::once(self.titled()).chain(self.waiting()).collect(),
            Part::Over if self.more => {
                let mut rows = vec![block(Look::OverTitle).role(Role::Heading(2)).key("title").with(words(language.more()))];
                rows.extend(frame::more(language, self.spot.project.as_ref().map(|_| |more: &str| self.spot.place(more)), &self.spot.today));
                rows
            }
            Part::Over => match self.opened() {
                Some((card, Some(item))) => self.item_open(card, item),
                Some((Some(card), None)) => self.card_open(card),
                _ => Vec::new(),
            },
            Part::Dock => self.dock(),
            Part::Joined | Part::Keys | Part::Mic => Vec::new(),
        }
    }

    fn titled(&self) -> Block {
        let language = self.language();
        let (says, leaving) = match self.spot.list {
            List::Board => (language.board(), self.cards.iter().flatten().filter(|card| self.waiting_reply(&card.id).is_some()).count()),
            _ => (language.for_you(), 0),
        };
        let leaves = (leaving > 0).then(|| block(Look::BoardLeaves).with(Node::Sign(Sign::Later, Look::SmallSign)).with(words(if leaving == 1 { language.one_leaves().to_owned() } else { language.many_leave().replace("{}", &leaving.to_string()) })).into());
        block(Look::BoardHead).key("title").with(block(Look::BoardTitle).role(Role::Heading(2)).with(words(says))).all(leaves)
    }

    /// The list is not read yet, or its read failed.
    fn unread(&self) -> Block {
        let language = self.language();
        let quiet = |says: &str| block(Look::Quiet).key("unread").with(words(says));
        let (comes, failed) = match self.spot.list {
            List::Board => (language.board_comes(), language.board_failed()),
            List::Waits => (language.for_you_comes(), language.for_you_failed()),
            List::Projects => (language.projects_come(), language.projects_failed()),
        };
        if self.failed { quiet(failed).press(Press::Reread) } else { quiet(comes) }
    }

    /// The box he answers in, and what his words will do.
    fn dock(&self) -> Vec<Block> {
        let language = self.language();
        let Some(id) = self.answers() else { return Vec::new() };
        let request = self.item(id).is_none();
        let says = match (self.failed(id), request) {
            (true, true) => language.reply_not(),
            (true, false) => language.answer_not(),
            (false, true) => language.reply_reads(),
            (false, false) => "",
        };
        let line = block(Look::BoxLine)
            .with(Node::Field(Field { look: Look::Field, hint: self.hint().into() }))
            .with(block(Look::SendKey).press(Press::Send).named(language.send()).with(Node::Sign(Sign::Send, Look::SendSign)));
        let mut dock = vec![block(Look::Box).key(format!("box-{id}")).with(line)];
        if !says.is_empty() {
            dock.insert(0, block(Look::BoxSays).key("says").with(words(says)));
        }
        dock
    }

    /// Where each card stands now is where it stays, as long as the list is open.
    pub fn settles(&mut self) {
        let stood = self.lanes().map(|lane| lane.iter().map(|slot| slot.id().to_owned()).collect());
        self.stood = stood;
    }

    /// He gives an answer to `id`: the ready one of `key`, or his words. None: it is not there, or answered already.
    pub fn gives(&mut self, id: &str, key: Option<&str>, text: Option<&str>) -> Option<Given> {
        if self.given(id).is_some() || (self.item(id).is_none() && self.card(id).is_none()) {
            return None;
        }
        let says = match key {
            Some(DELETE) => self.language().deleted().to_owned(),
            Some(key) => self.item(id)?.answers.iter().find(|answer| answer.key == key)?.label.clone(),
            None => text.map(str::trim).filter(|text| !text.is_empty())?.to_owned(),
        };
        let given = Given { id: id.into(), key: key.map(str::to_owned), says, stands: if key.is_some() { Leaves::Soon } else { Leaves::Leaves } };
        self.given.retain(|old| old.id != id);
        self.given.push(given.clone());
        Some(given)
    }

    pub fn given_stands(&mut self, id: &str, stands: Leaves) {
        self.given.iter_mut().filter(|given| given.id == id).for_each(|given| given.stands = stands);
    }

    /// A sign and words beside it.
    fn line(&self, look: Look, sign: Sign, says: impl Into<String>) -> Block {
        block(look).with(Node::Sign(sign, Look::SmallSign)).with(block(Look::ListWords).with(words(says)))
    }

    /// What became of the thing that waited, in words.
    fn became(&self, given: &Given) -> String {
        if given.key.as_deref() == Some(DELETE) { given.says.clone() } else { self.language().you_answered_this().replace("{}", &given.says) }
    }
}

/// How a request ended.
fn ended(card: &Card, language: Language) -> &'static str {
    use told::Stands;
    match card.state {
        _ if card.dropped => language.set_aside(),
        Stands::Live => language.delivered(),
        Stands::Answered => language.replied(),
        _ if !card.done.is_empty() => language.done(),
        _ => language.closed(),
    }
}

/// The lane of `at`, from 0.
fn lane(at: usize) -> Lane {
    Lane::ALL[at.min(3)]
}

#[cfg(test)]
#[path = "places_test.rs"]
mod tests;
