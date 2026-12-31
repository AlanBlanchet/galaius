//! What a galaius view shows, changed only by `State::apply`: whoever draws it (the GPU window, a web canvas later) reads
//! it and sends it events, never edits it.

use std::collections::VecDeque;
use std::hash::{DefaultHasher, Hash, Hasher};

use chrono::{DateTime, Utc};
use serde::Serialize;

use crate::api::{Account, Bootstrap, Channel, Conversation, ItemKind, RunState, TranscriptItem, TranscriptPage};
use crate::client::{Error, Server, Session, LIST_PAGE};
use crate::lists::Named;
use crate::merge;
use crate::platform::{Kept, Store};
use crate::stream::Update;
use crate::read::Read;

/// The conversations opened lately whose lines are kept: opened again, they show at once while the stream is read.
const HELD: usize = 16;
/// The ones a start shows before any read (the snapshot on disk), and the lines kept of each.
const SNAPSHOT_HELD: usize = 4;
const SNAPSHOT_LINES: usize = 200;

#[derive(Debug, Clone, PartialEq)]
pub enum Phase {
    /// A kept session is being checked: the window draws itself (its rows to come), never a sign-in card.
    Starting,
    /// Waiting for the browser's answer.
    SigningIn,
    /// Signed in: the list and the conversation show.
    Ready,
    /// Signed in nowhere, and why.
    Failed(Error),
}

/// The followed conversation's stream as last heard.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Live {
    Opening,
    Following,
    Retrying(Error),
    Stopped(Error),
}

/// Where the open conversation's older lines stand.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum History {
    /// Its first line is shown.
    Whole,
    /// More above, from this byte.
    From(i64),
    /// That page is being read.
    Reading(i64),
    /// Its read failed (he can ask again).
    Failed(i64, Error),
}

impl History {
    fn of(older: Option<i64>) -> Self {
        older.map_or(Self::Whole, Self::From)
    }
}

/// A conversation's lines as last shown.
#[derive(Debug, Clone, PartialEq, Serialize, Read)]
pub struct Held {
    pub run: String,
    pub lines: Vec<TranscriptItem>,
    pub older: Option<i64>,
}

/// What a start shows before its first read: the list and the conversations last open, as the window last drew them.
#[derive(Debug, Clone, PartialEq, Serialize, Read)]
pub struct Snapshot {
    pub account: Option<Account>,
    pub workspace: Option<String>,
    pub conversations: Vec<Conversation>,
    pub total: Option<u64>,
    pub selected: Option<String>,
    pub held: Vec<Held>,
    /// The session it was shown with (`Session::mark`): the only one it is shown to before its server says whose it is.
    #[serde(default)]
    pub session: Option<String>,
}

impl Snapshot {
    /// What stands at once for `session`: only what was shown with that very one. A web page beside this program may have
    /// put another account's in its place.
    pub fn of_session(store: &impl Store, server: &Server, session: &Session) -> Option<Self> {
        let mark = session.mark()?;
        Self::load(store, server).filter(|shown| shown.session.as_deref() == Some(mark.as_str()))
    }

    /// What stands once the server has said who he is.
    pub fn of_person(store: &impl Store, server: &Server, who: &Bootstrap) -> Option<Self> {
        Self::load(store, server).filter(|shown| shown.workspace.as_deref() == Some(who.current_workspace_id.as_str()) && shown.account.as_ref().is_some_and(|account| account.account_id == who.account.account_id))
    }
}

/// Kept beside the session it was shown with (readable by its user alone), so it is never shown under another settings
/// folder's session, and goes with it (`Session::end`).
impl Kept for Snapshot {
    const SUFFIX: &'static str = ".shown.json";
}

/// What the server found for a search's words.
#[derive(Debug, Clone, PartialEq)]
pub struct Found {
    pub query: String,
    pub rows: Vec<Conversation>,
    pub total: Option<u64>,
    /// No row is under the ones read.
    pub end: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub struct State {
    pub phase: Phase,
    pub account: Option<Account>,
    pub workspace: Option<String>,
    /// His list as read so far: its top page (read again and again) and the pages under it read as he scrolls.
    pub conversations: Vec<Conversation>,
    /// The project he is in: the open conversation's, or the one his next conversation starts in.
    pub project: Option<Named>,
    /// The open conversation when no list row says it (opened from another screen): its name, as that screen says it.
    pub visiting: Option<Conversation>,
    /// The conversation the open run works in, when what is open is an agent's work: the page stays that conversation's.
    pub under: Option<Conversation>,
    /// How many tasks his agents started (`/count?by=agents`).
    pub total: Option<u64>,
    /// The list's last page is read.
    pub list_end: bool,
    /// A page under the read ones is being read.
    pub reading_more: bool,
    /// The search's words, and the server's answer for them (every conversation searched, not only the read ones).
    pub query: String,
    pub found: Option<Found>,
    pub selected: Option<String>,
    pub lines: Vec<TranscriptItem>,
    pub live: Live,
    pub history: History,
    /// The channel the open conversation is read on, once its first window answered.
    pub channel: Option<Channel>,
    /// Lines put above the first ones it opened on.
    pub prepended: usize,
    /// The conversations opened lately (newest first), the open one excepted.
    pub held: VecDeque<Held>,
    /// The list's last read failure, shown beside it while the rows it had stay.
    pub list_error: Option<Error>,
    /// While he points at the list, a new read keeps the rows where they are (new ones on top) instead of re-sorting
    /// them under the pointer.
    pub hold_order: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Event {
    SignedIn(Bootstrap),
    SignInFailed(Error),
    /// The list's top page.
    Listed(Result<Vec<Conversation>, Error>),
    /// The page under the read ones.
    ListedMore { query: String, page: Result<Vec<Conversation>, Error> },
    Counted(u64),
    /// The server's rows for a search's words, then their count (read beside them: the rows never wait for it).
    Found { query: String, rows: Result<Vec<Conversation>, Error>, total: Option<u64> },
    FoundTotal { query: String, total: u64 },
    Selected(String),
    Stream(Update),
    /// An older page of `run`.
    Older { run: String, page: Result<TranscriptPage, Error> },
}

/// What the view must start after an event (the state never runs anything itself).
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Effect {
    None,
    /// Read the list's top page and its count (now, and on from there); whoever runs it also follows this run, when it says one.
    List { follow: Option<String> },
    /// Read the page past this row's time.
    ListMore { query: String, before: DateTime<Utc> },
    /// Ask the server for these words.
    Search(String),
    /// Follow this run (any follower of another one ends).
    Follow(String),
    /// Read the lines of `run` older than `before`.
    Older { run: String, channel: Channel, before: i64 },
    /// The session is gone: sign in again.
    SignIn,
}

/// The place an effect's reads run in: a new one there ends the one before it.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Lane {
    List,
    Follow,
    Search,
    /// Reads that run beside every other one.
    Beside,
}

impl Effect {
    pub fn lane(&self) -> Lane {
        match self {
            Self::List { .. } => Lane::List,
            Self::Follow(_) => Lane::Follow,
            Self::Search(_) => Lane::Search,
            Self::None | Self::SignIn | Self::ListMore { .. } | Self::Older { .. } => Lane::Beside,
        }
    }
}

impl Default for State {
    fn default() -> Self {
        Self {
            phase: Phase::SigningIn,
            account: None,
            workspace: None,
            conversations: Vec::new(),
            project: None,
            visiting: None,
            under: None,
            total: None,
            list_end: false,
            reading_more: false,
            query: String::new(),
            found: None,
            selected: None,
            lines: Vec::new(),
            live: Live::Opening,
            history: History::Whole,
            channel: None,
            prepended: 0,
            held: VecDeque::new(),
            list_error: None,
            hold_order: false,
        }
    }
}

/// How much later than the list's last word on a run a line of its stream must be to say more than it.
const LINE_SLACK: chrono::Duration = chrono::Duration::seconds(2);
/// How long a line may be ahead of the list, which is read every few seconds.
const STREAM_AHEAD: chrono::Duration = chrono::Duration::seconds(90);

fn key_of(line: &TranscriptItem) -> usize {
    let mut name = DefaultHasher::new();
    (if line.replaces.is_empty() { &line.id } else { &line.replaces }).hash(&mut name);
    name.finish() as usize
}

impl State {
    /// A start with a kept session: what the window showed last time, at once (its reads refresh it), else its frame alone.
    pub fn starting(snapshot: Option<Snapshot>) -> Self {
        let mut state = Self { phase: Phase::Starting, ..Self::default() };
        let Some(snapshot) = snapshot else { return state };
        state.phase = Phase::Ready;
        state.account = snapshot.account;
        state.workspace = snapshot.workspace;
        state.conversations = snapshot.conversations;
        state.total = snapshot.total;
        state.held = snapshot.held.into_iter().take(HELD).collect();
        if let Some(run) = snapshot.selected {
            state.open(run);
        }
        state
    }

    /// What a next start shows first.
    pub fn snapshot(&self) -> Snapshot {
        let open = self.selected.clone().map(|run| Held { run, lines: tail(&self.lines), older: self.older_byte() });
        let held = open.into_iter().chain(self.held.iter().map(|held| Held { lines: tail(&held.lines), ..held.clone() })).take(SNAPSHOT_HELD).collect();
        Snapshot {
            account: self.account.clone(),
            workspace: self.workspace.clone(),
            conversations: self.conversations.iter().take(LIST_PAGE as usize).cloned().collect(),
            total: self.total,
            selected: self.selected.clone(),
            held,
            session: None,
        }
    }

    /// His list as an earlier start left it, nothing being shown yet.
    pub fn recall(&mut self, snapshot: Snapshot) {
        (self.account, self.workspace) = (snapshot.account, snapshot.workspace);
        (self.conversations, self.total) = (snapshot.conversations, snapshot.total);
        self.held = snapshot.held.into_iter().take(HELD).collect();
    }

    /// `run` opened from another screen, which names it `title`.
    pub fn visit(&mut self, run: String, title: String) -> Event {
        if self.conversation(&run).is_none() {
            self.visiting = Some(Conversation::named(run.clone(), title));
        }
        Event::Selected(run)
    }

    /// The work of an agent of the open page, named `title`, opened within it.
    pub fn visit_agent(&mut self, run: String, title: String) -> Event {
        let page = self.page().cloned();
        let opened = self.visit(run.clone(), title);
        // One with a row of its own is a conversation.
        if self.visiting.as_ref().is_some_and(|agent| agent.run_id == run) {
            self.under = page.filter(|page| !page.is(&run));
        }
        opened
    }

    /// What the server says of the open run no list row names: `whose` conversation it is part of, and what it is `itself`.
    pub fn placed(&mut self, run: &str, whose: Conversation, itself: Option<Conversation>) {
        if self.selected.as_deref() != Some(run) {
            return;
        }
        if whose.is(run) {
            (self.visiting, self.under) = (Some(whose), None);
        } else {
            self.visiting = itself.or_else(|| self.visiting.take());
            self.under = Some(whose);
        }
    }

    /// The conversation whose page is open: the open one, or the one the open agent works in.
    pub fn page(&self) -> Option<&Conversation> {
        match &self.under {
            Some(under) => Some(self.conversations.iter().find(|row| row.run_id == under.run_id).unwrap_or(under)),
            None => self.selected_conversation(),
        }
    }

    pub fn apply(&mut self, event: Event) -> Effect {
        match event {
            Event::SignedIn(bootstrap) => {
                self.phase = Phase::Ready;
                let same = self.account.as_ref().is_some_and(|account| account.account_id == bootstrap.account.account_id);
                if !same || self.workspace.as_deref() != Some(bootstrap.current_workspace_id.as_str()) {
                    // What another account was shown, or another workspace's list, is not his here.
                    self.conversations.clear();
                    self.total = None;
                    self.held.clear();
                    self.selected = None;
                    self.lines.clear();
                }
                self.workspace = Some(bootstrap.current_workspace_id);
                self.account = Some(bootstrap.account);
                // The conversation a snapshot showed is read again from here: its kept lines stay until its stream answers.
                Effect::List { follow: self.selected.clone().filter(|_| self.live == Live::Opening) }
            }
            Event::SignInFailed(error) => {
                self.phase = Phase::Failed(error);
                Effect::None
            }
            Event::Listed(Err(Error::SignedOut))
            | Event::ListedMore { page: Err(Error::SignedOut), .. }
            | Event::Older { page: Err(Error::SignedOut), .. }
            | Event::Stream(Update::Failed { error: Error::SignedOut, .. }) => {
                self.phase = Phase::SigningIn;
                Effect::SignIn
            }
            Event::Listed(Err(error)) => {
                self.list_error = Some(error);
                Effect::None
            }
            Event::Listed(Ok(top)) => {
                self.list_error = None;
                let full = top.len() >= LIST_PAGE as usize;
                // The rows under the top page stay (they were read further down); a row the top page holds is the top page's.
                let oldest = top.iter().map(Conversation::moved_at).min();
                let under: Vec<Conversation> = self
                    .conversations
                    .iter()
                    .filter(|kept| !top.iter().any(|row| row.run_id == kept.run_id) && oldest.is_some_and(|oldest| kept.moved_at() <= oldest))
                    .cloned()
                    .collect();
                if !full {
                    self.list_end = true;
                }
                let mut rows = top;
                rows.sort_by_key(|conversation| std::cmp::Reverse(conversation.moved_at()));
                // A top page that is not full is the whole list: what it lacks is gone.
                if full {
                    rows.extend(under);
                }
                self.place(rows);
                self.leave_gone();
                Effect::None
            }
            Event::ListedMore { query, page } => {
                self.reading_more = false;
                let (rows, end) = match &mut self.found {
                    _ if query.trim().is_empty() => (&mut self.conversations, &mut self.list_end),
                    Some(found) if found.query == query => (&mut found.rows, &mut found.end),
                    // Of a search he left.
                    _ => return Effect::None,
                };
                match page {
                    Ok(page) => {
                        *end = page.len() < LIST_PAGE as usize;
                        let fresh: Vec<Conversation> = page.into_iter().filter(|row| !rows.iter().any(|kept| kept.run_id == row.run_id)).collect();
                        // A page of rows already held moved nothing: its end is the list's.
                        *end |= fresh.is_empty();
                        rows.extend(fresh);
                    }
                    Err(error) => self.list_error = Some(error),
                }
                Effect::None
            }
            Event::Counted(total) => {
                self.total = Some(total);
                Effect::None
            }
            Event::Found { query, rows, total } => {
                if query == self.query {
                    match rows {
                        Ok(rows) => self.found = Some(Found { query, end: rows.len() < LIST_PAGE as usize, rows, total }),
                        Err(error) => self.list_error = Some(error),
                    }
                }
                Effect::None
            }
            Event::FoundTotal { query, total } => {
                if let Some(found) = self.found.as_mut().filter(|found| found.query == query) {
                    found.total = Some(total);
                }
                Effect::None
            }
            Event::Selected(run) => {
                let run = self.conversation(&run).map_or(run.clone(), |row| row.open_as().to_owned());
                if self.selected.as_deref() == Some(run.as_str()) {
                    return Effect::None;
                }
                self.open(run.clone());
                Effect::Follow(run)
            }
            Event::Stream(update) => {
                let about = match &update {
                    Update::Opened { run, .. } | Update::Kept { run, .. } | Update::More { run, .. } | Update::Failed { run, .. } => run,
                };
                if self.selected.as_deref() != Some(about.as_str()) {
                    return Effect::None; // a follower of a conversation he left
                }
                match update {
                    Update::Opened { lines, channel, older, .. } => {
                        self.lines = merge::tidy(lines);
                        self.history = History::of(older);
                        self.channel = Some(channel);
                        self.prepended = 0;
                        self.live = Live::Following;
                    }
                    // What stands was read in this start, or is the same: never older lines over newer ones.
                    Update::Kept { lines, .. } => {
                        if self.lines.is_empty() && self.live == Live::Opening {
                            self.lines = merge::tidy(lines);
                        }
                    }
                    Update::More { lines, .. } => {
                        merge::append(&mut self.lines, lines);
                        self.live = Live::Following;
                    }
                    Update::Failed { error, retry: Some(_), .. } => self.live = Live::Retrying(error),
                    Update::Failed { error, retry: None, .. } => {
                        self.live = Live::Stopped(error);
                        self.leave_gone();
                    }
                }
                Effect::None
            }
            Event::Older { run, page } => {
                let History::Reading(before) = self.history else { return Effect::None };
                if self.selected.as_deref() != Some(run.as_str()) {
                    return Effect::None;
                }
                match page {
                    Ok(page) => {
                        let before = page.before;
                        self.prepended += merge::prepend(&mut self.lines, page.lines());
                        self.history = History::of(before);
                    }
                    Err(error) => self.history = History::Failed(before, error),
                }
                Effect::None
            }
        }
    }

    /// He reads near the top of the open conversation: its older page, when there is one and none is read now. A page that
    /// failed is not read again by his scrolling, which asks on every turn of the wheel: only by his press.
    pub fn want_older(&mut self) -> Effect {
        match self.history {
            History::From(before) => self.read_older(before),
            History::Whole | History::Reading(_) | History::Failed(..) => Effect::None,
        }
    }

    /// He asks again for the older page that failed.
    pub fn ask_older_again(&mut self) -> Effect {
        match self.history {
            History::Failed(before, _) => self.read_older(before),
            History::Whole | History::Reading(_) | History::From(_) => Effect::None,
        }
    }

    fn read_older(&mut self, before: i64) -> Effect {
        let (Some(run), Some(channel)) = (self.selected.clone(), self.channel.clone()) else { return Effect::None };
        self.history = History::Reading(before);
        Effect::Older { run, channel, before }
    }

    /// He reads near the end of the list, or of what a search found: its next page, when there is one and none is read now.
    pub fn want_more(&mut self) -> Effect {
        let (rows, end) = match &self.found {
            _ if self.query.trim().is_empty() => (&self.conversations, self.list_end),
            Some(found) if found.query == self.query => (&found.rows, found.end),
            _ => return Effect::None,
        };
        if end || self.reading_more {
            return Effect::None;
        }
        match rows.last() {
            Some(last) => {
                let before = last.moved_at();
                self.reading_more = true;
                Effect::ListMore { query: self.query.clone(), before }
            }
            None => Effect::None,
        }
    }

    /// The search's words changed: the rows read so far that hold them show at once, the server's answer when it comes.
    pub fn search(&mut self, query: &str) -> Effect {
        if query == self.query {
            return Effect::None;
        }
        self.query = query.to_owned();
        if query.trim().is_empty() {
            self.found = None;
            return Effect::None;
        }
        Effect::Search(query.to_owned())
    }

    /// The rows the list shows: every one read, or under a search the server's rows for its words (until they come, the
    /// read rows holding every word).
    pub fn shown(&self) -> Vec<&Conversation> {
        if self.query.trim().is_empty() {
            return self.conversations.iter().collect();
        }
        match &self.found {
            Some(found) if found.query == self.query => found.rows.iter().collect(),
            _ => self.matching(&self.query).into_iter().map(|index| &self.conversations[index]).collect(),
        }
    }

    /// A search's words are asked and the server has not answered them yet.
    pub fn searching(&self) -> bool {
        !self.query.trim().is_empty() && !matches!(&self.found, Some(found) if found.query == self.query)
    }

    /// How many rows the server counts for the search's words.
    pub fn shown_total(&self) -> Option<u64> {
        match &self.found {
            Some(found) if found.query == self.query => found.total,
            _ => None,
        }
    }

    /// The conversations every word of `query` is found in (its title or last line, any case), in list order: their
    /// indexes. An empty query keeps every one.
    pub fn matching(&self, query: &str) -> Vec<usize> {
        let words: Vec<String> = query.split_whitespace().map(folded).collect();
        (0..self.conversations.len())
            .filter(|&index| {
                let row = &self.conversations[index];
                let said = folded(&format!("{}\n{}", row.title, row.last));
                words.iter().all(|word| said.contains(word.as_str()))
            })
            .collect()
    }

    /// The conversation `step` rows below (or above) the open one among `shown`, the first when none is open.
    pub fn neighbour(&self, shown: &[&Conversation], step: isize) -> Option<String> {
        let at = self.selected.as_deref().and_then(|run| shown.iter().position(|row| row.is(run)));
        let next = match at {
            Some(at) => (at as isize + step).clamp(0, shown.len() as isize - 1) as usize,
            None => 0,
        };
        shown.get(next).map(|row| row.run_id.clone())
    }

    /// The row of `run`, read in the list, found by a search or named by the screen it was opened from.
    pub fn conversation(&self, run: &str) -> Option<&Conversation> {
        let found = self.found.iter().flat_map(|found| found.rows.iter());
        let known = self.conversations.iter().chain(found).chain(&self.visiting);
        known.clone().find(|row| row.run_id == run).or_else(|| known.clone().find(|row| row.is(run)))
    }

    pub fn selected_conversation(&self) -> Option<&Conversation> {
        self.conversation(self.selected.as_deref()?)
    }

    /// Where `row` stands: as the list says, but the open one's own stream when it is ahead of the list (the list tells a
    /// run taken up again seconds after its first line is here). A line older than `STREAM_AHEAD` is ahead of nothing: the
    /// list was read since.
    pub fn state_of(&self, row: &Conversation, now: DateTime<Utc>) -> RunState {
        let newest = self.lines.last().filter(|_| self.selected.as_deref().is_some_and(|open| row.is(open)));
        let Some((line, at)) = newest.and_then(|line| Some((line, DateTime::<Utc>::from_timestamp_millis((line.at * 1000.0) as i64)?))) else { return row.state };
        if at <= row.updated_at + LINE_SLACK || now - at > STREAM_AHEAD {
            return row.state;
        }
        match line.kind {
            ItemKind::Final => RunState::Done,
            ItemKind::Said | ItemKind::Stated | ItemKind::Step => RunState::Working,
            _ => row.state,
        }
    }

    /// Where the open conversation stands.
    pub fn open_state(&self, now: DateTime<Utc>) -> Option<RunState> {
        self.selected_conversation().map(|row| self.state_of(row, now))
    }

    /// A line's own key for the view, made of its name: whatever is read above it or takes another's place, a line never
    /// gets another one's drawing state. An answer given again has the key of the one it replaces.
    pub fn line_key(&self, index: usize) -> usize {
        self.lines.get(index).map_or(usize::MAX, key_of)
    }

    /// Where the line under `key` stands now.
    pub fn line_of(&self, key: usize) -> Option<usize> {
        self.lines.iter().rposition(|line| key_of(line) == key)
    }

    fn older_byte(&self) -> Option<i64> {
        match self.history {
            History::Whole => None,
            History::From(before) | History::Reading(before) | History::Failed(before, _) => Some(before),
        }
    }

    /// `run` is deleted: no list shows it.
    pub fn forget(&mut self, run: &str) {
        let kept = |row: &Conversation| row.run_id != run;
        self.conversations.retain(kept);
        if let Some(found) = &mut self.found {
            found.rows.retain(kept);
        }
    }

    /// The open conversation left for none: its lines kept for when he comes back.
    pub fn leave(&mut self) {
        self.under = None;
        if let Some(left) = self.selected.take() {
            let lines = std::mem::take(&mut self.lines);
            if !lines.is_empty() {
                self.held.retain(|held| held.run != left);
                self.held.push_front(Held { run: left, lines, older: self.older_byte() });
                self.held.truncate(HELD);
            }
        }
        (self.lines, self.history, self.channel, self.prepended) = (Vec::new(), History::Whole, None, 0);
    }

    /// The open conversation left when the server no longer has it and no list names it: there is nothing to show of it.
    fn leave_gone(&mut self) {
        let gone = matches!(&self.live, Live::Stopped(error) if matches!(error.status(), Some(404 | 410)));
        if gone && self.selected_conversation().is_none() {
            self.lines.clear();
            self.leave();
        }
    }

    /// `run` opened: its kept lines at once (the stream reads it again), the open one kept in their place.
    fn open(&mut self, run: String) {
        let under = self.under.take().filter(|_| self.visiting.as_ref().is_some_and(|agent| agent.run_id == run));
        self.leave();
        self.under = under;
        let kept = self.held.iter().position(|held| held.run == run).and_then(|at| self.held.remove(at));
        (self.lines, self.history) = kept.map_or((Vec::new(), History::Whole), |held| (held.lines, History::of(held.older)));
        self.selected = Some(run);
        self.live = Live::Opening;
    }

    /// `rows` as the list, its order kept under his pointer (new ones first, the kept ones where they were).
    fn place(&mut self, mut rows: Vec<Conversation>) {
        if self.hold_order {
            let place = |run: &str| self.conversations.iter().position(|kept| kept.run_id == run);
            rows.sort_by_key(|conversation| place(&conversation.run_id).map_or(0, |at| at + 1));
        }
        self.conversations = rows;
    }
}

/// The last lines of a conversation, as a snapshot keeps them.
fn tail(lines: &[TranscriptItem]) -> Vec<TranscriptItem> {
    lines[lines.len().saturating_sub(SNAPSHOT_LINES)..].to_vec()
}

/// Words as search compares them: lower case, accents dropped (« Déploiement » is found by « deploiement »).
pub fn folded(words: &str) -> String {
    words
        .to_lowercase()
        .chars()
        .map(|letter| match letter {
            'à' | 'â' | 'ä' | 'á' | 'ã' => 'a',
            'é' | 'è' | 'ê' | 'ë' => 'e',
            'î' | 'ï' | 'í' | 'ì' => 'i',
            'ô' | 'ö' | 'ó' | 'ò' | 'õ' => 'o',
            'ù' | 'û' | 'ü' | 'ú' => 'u',
            'ç' => 'c',
            'ÿ' => 'y',
            'ñ' => 'n',
            other => other,
        })
        .collect::<String>()
        .replace('œ', "oe")
        .replace('æ', "ae")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::api::ItemKind;
    use chrono::{TimeZone, Utc};

    fn row(run: &str, state: RunState, minute: u32) -> Conversation {
        let at = Utc.with_ymd_and_hms(2026, 12, 1, 10, minute, 0).unwrap();
        Conversation { state, started_at: at, updated_at: at, ..Conversation::named(run.into(), run.into()) }
    }

    fn line(text: &str) -> TranscriptItem {
        TranscriptItem { id: text.into(), kind: ItemKind::Said, text: text.into(), ..Default::default() }
    }

    fn texts(state: &State) -> Vec<&str> {
        state.lines.iter().map(|item| item.text.as_str()).collect()
    }

    fn opened(run: &str, lines: &[&str], older: Option<i64>) -> Event {
        Event::Stream(Update::Opened { run: run.into(), messages: Vec::new(), lines: lines.iter().map(|text| line(text)).collect(), channel: Channel::Pc("m".into()), older })
    }

    fn ids(rows: &[&Conversation]) -> Vec<String> {
        rows.iter().map(|row| row.run_id.clone()).collect()
    }

    #[test]
    fn a_conversation_opens_on_the_lines_kept_of_it_and_they_never_replace_newer_ones() {
        let kept = |run: &str| Event::Stream(Update::Kept { run: run.into(), lines: vec![line("before")] });
        let mut state = State::default();
        state.apply(Event::Listed(Ok(vec![row("a", RunState::Done, 1)])));
        state.apply(Event::Selected("a".into()));
        state.apply(kept("b"));
        assert!(texts(&state).is_empty());
        state.apply(kept("a"));
        // Still being opened: nothing is sent to it, nor read above, until the server answered.
        assert_eq!(state.want_older(), Effect::None);
        assert_eq!((texts(&state), &state.live, state.channel.is_none()), (vec!["before"], &Live::Opening, true));
        state.apply(opened("a", &["now"], None));
        state.apply(kept("a"));
        assert_eq!(texts(&state), ["now"]);
    }

    #[test]
    fn a_conversation_that_went_on_opens_where_it_went_on() {
        let mut state = State::default();
        state.visiting = Some(Conversation { latest: Some("now".into()), ..Conversation::named("first".into(), "Shop".into()) });
        assert!(matches!(state.apply(Event::Selected("first".into())), Effect::Follow(run) if run == "now"));
        assert_eq!(state.selected_conversation().map(|open| open.run_id.as_str()), Some("first"));
    }

    #[test]
    fn a_list_reads_newest_first_and_opens_nothing_by_itself() {
        let mut state = State::default();
        let effect = state.apply(Event::Listed(Ok(vec![row("old-working", RunState::Working, 1), row("new-done", RunState::Done, 9)])));
        assert_eq!((effect, state.conversations[0].run_id.as_str(), state.selected.is_none()), (Effect::None, "new-done", true));
    }

    #[test]
    fn search_keeps_rows_holding_every_word_and_the_arrows_walk_them() {
        let mut state = State::default();
        let mut deploy = row("a", RunState::Done, 3);
        deploy.title = "Déploie la release".into();
        let mut logs = row("b", RunState::Done, 2);
        logs.last = "Lu les LOGS du serveur".into();
        state.apply(Event::Listed(Ok(vec![deploy, logs, row("c", RunState::Done, 1)])));
        assert_eq!(state.matching(""), [0, 1, 2]);
        assert_eq!(state.matching("logs SERVEUR"), [1]);
        assert_eq!(state.matching("déploie logs"), Vec::<usize>::new());
        assert_eq!(state.matching("DEPLOIE"), [0]);
        state.apply(Event::Selected("a".into()));
        let all = state.shown();
        assert_eq!(state.selected.as_deref(), Some("a"));
        assert_eq!(state.neighbour(&all, 1).as_deref(), Some("b"));
        assert_eq!(state.neighbour(&all, -1).as_deref(), Some("a"));
        assert_eq!(state.neighbour(&all, 9).as_deref(), Some("c"));
        assert_eq!(state.neighbour(&[], 1), None);
    }

    #[test]
    fn a_search_shows_the_read_rows_at_once_then_the_servers_rows_for_its_words_only() {
        let mut state = State::default();
        let mut logs = row("b", RunState::Done, 2);
        logs.last = "les logs".into();
        state.apply(Event::Listed(Ok(vec![row("a", RunState::Done, 3), logs])));
        assert_eq!(state.search("logs"), Effect::Search("logs".into()));
        assert_eq!(ids(&state.shown()), ["b"]);
        assert_eq!((state.shown_total(), state.searching()), (None, true));
        // A late answer for words he changed since is not his.
        state.apply(Event::Found { query: "log".into(), rows: Ok(vec![row("stale", RunState::Done, 1)]), total: Some(1) });
        assert_eq!(ids(&state.shown()), ["b"]);
        state.apply(Event::Found { query: "logs".into(), rows: Ok(vec![row("far-down", RunState::Done, 1), row("b", RunState::Done, 2)]), total: None });
        assert_eq!((ids(&state.shown()), state.shown_total(), state.searching()), (vec!["far-down".to_owned(), "b".into()], None, false));
        state.apply(Event::FoundTotal { query: "log".into(), total: 99 }); // another search's count
        state.apply(Event::FoundTotal { query: "logs".into(), total: 7 });
        assert_eq!(state.shown_total(), Some(7));
        // A row only the search found opens and names itself.
        state.apply(Event::Selected("far-down".into()));
        assert_eq!(state.selected_conversation().map(|row| row.run_id.as_str()), Some("far-down"));
        assert_eq!(state.want_more(), Effect::None); // every row it finds is read
        assert_eq!(state.search(""), Effect::None);
        assert_eq!((ids(&state.shown()), state.found.is_none()), (vec!["a".to_owned(), "b".into()], true));
    }

    #[test]
    fn what_a_search_finds_is_read_page_by_page_too() {
        let mut state = State::default();
        state.search("logs");
        let found: Vec<Conversation> = (0..LIST_PAGE).map(|at| row(&format!("f{at}"), RunState::Done, 59 - at / 60)).collect();
        let last = found.last().unwrap().clone();
        state.apply(Event::Found { query: "logs".into(), rows: Ok(found), total: None });
        assert_eq!(state.want_more(), Effect::ListMore { query: "logs".into(), before: last.moved_at() });
        state.apply(Event::ListedMore { query: "logs".into(), page: Ok(vec![last, row("under", RunState::Done, 1)]) });
        assert_eq!((state.shown().len(), state.want_more(), state.conversations.len()), (LIST_PAGE as usize + 1, Effect::None, 0));
        // A page of words he left changes nothing.
        state.apply(Event::ListedMore { query: "log".into(), page: Ok(vec![row("late", RunState::Done, 1)]) });
        assert_eq!(state.shown().len(), LIST_PAGE as usize + 1);
    }

    #[test]
    fn the_whole_list_is_read_page_by_page_and_its_top_read_again_keeps_the_pages_under_it() {
        let mut state = State::default();
        let top: Vec<Conversation> = (0..LIST_PAGE).map(|at| row(&format!("t{at}"), RunState::Done, 59 - (at % 60))).collect();
        state.apply(Event::Listed(Ok(top.clone())));
        state.apply(Event::Counted(517));
        assert!(!state.list_end);
        let Effect::ListMore { before, .. } = state.want_more() else { panic!("a next page") };
        assert_eq!(before, state.conversations.last().unwrap().moved_at());
        assert_eq!(state.want_more(), Effect::None); // one page at a time
        // The next page repeats the rows at its cursor (the server's page holds them): dropped.
        let mut under = vec![state.conversations.last().unwrap().clone()];
        under.extend((0..3).map(|at| row(&format!("u{at}"), RunState::Done, 0)));
        state.apply(Event::ListedMore { query: String::new(), page: Ok(under) });
        assert_eq!((state.conversations.len(), state.list_end, state.total), (LIST_PAGE as usize + 3, true, Some(517)));
        // The top read again: one row moved up, the rows under it stay.
        let mut moved = top;
        moved[0] = row("new", RunState::Working, 59);
        state.apply(Event::Listed(Ok(moved)));
        assert_eq!(state.conversations.len(), LIST_PAGE as usize + 3);
        assert!(state.conversations.iter().any(|row| row.run_id == "u2") && !state.conversations.iter().any(|row| row.run_id == "t0"));
    }

    #[test]
    fn a_held_list_keeps_its_rows_in_place_and_puts_new_ones_first() {
        let mut state = State::default();
        state.apply(Event::Listed(Ok(vec![row("a", RunState::Done, 3), row("b", RunState::Done, 2)])));
        state.hold_order = true;
        state.apply(Event::Listed(Ok(vec![row("a", RunState::Done, 3), row("b", RunState::Working, 9), row("new", RunState::Working, 8)])));
        assert_eq!(state.conversations.iter().map(|row| row.run_id.as_str()).collect::<Vec<_>>(), ["new", "a", "b"]);
        assert_eq!(state.conversations[2].state, RunState::Working); // its news is taken, its place kept
        state.hold_order = false;
        state.apply(Event::Listed(Ok(vec![row("a", RunState::Done, 3), row("b", RunState::Working, 9), row("new", RunState::Working, 8)])));
        assert_eq!(state.conversations[0].run_id, "b");
    }

    #[test]
    fn an_agents_work_opens_within_the_page_of_its_conversation() {
        let named = |run: &str| Conversation::named(run.into(), run.into());
        let mut state = State { conversations: vec![named("main"), named("other")], ..State::default() };
        let open = |state: &State| (state.selected.clone().unwrap_or_default(), state.page().map(|page| page.run_id.clone()).unwrap_or_default());
        state.apply(Event::Selected("main".into()));
        let opened = state.visit_agent("agent".into(), "Builder".into());
        state.apply(opened);
        assert_eq!(open(&state), ("agent".into(), "main".into()));
        // One agent to the next, then back to the conversation, which is its own page.
        let opened = state.visit_agent("second".into(), "Tester".into());
        state.apply(opened);
        assert_eq!(open(&state), ("second".into(), "main".into()));
        state.apply(Event::Selected("main".into()));
        assert_eq!((open(&state), state.under.is_none()), (("main".into(), "main".into()), true));
        // Opened from elsewhere: the server says whose it is; an answer about one he left changes nothing.
        let opened = state.visit("third".into(), "Third".into());
        state.apply(opened);
        assert_eq!(open(&state), ("third".into(), "third".into()));
        state.placed("second", named("main"), None);
        state.placed("third", named("other"), Some(Conversation { state: RunState::Done, ..named("third") }));
        assert_eq!((open(&state), state.selected_conversation().map(|row| row.state)), (("third".into(), "other".into()), Some(RunState::Done)));
        state.leave();
        assert!(state.page().is_none());
    }

    #[test]
    fn the_open_conversations_stream_says_its_state_while_the_list_is_behind() {
        let mut state = State::default();
        state.apply(Event::Listed(Ok(vec![row("a", RunState::Done, 3), row("b", RunState::Done, 2)])));
        state.apply(Event::Selected("a".into()));
        let ended = state.conversations[0].updated_at;
        let line = |kind, after: i64| TranscriptItem { at: (ended.timestamp() + after) as f64, kind, text: "x".into(), tool: None, input: String::new(), message_id: None, media: Vec::new(), ..Default::default() };
        let mut said = |kind, after, now: i64| {
            state.lines = vec![line(kind, after)];
            state.open_state(ended + chrono::Duration::seconds(now)).unwrap()
        };
        assert_eq!(said(ItemKind::Step, 10, 12), RunState::Working);
        assert_eq!(said(ItemKind::Final, 10, 12), RunState::Done);
        // Its own last lines, an old line, and his message change nothing.
        assert_eq!((said(ItemKind::Step, 1, 2), said(ItemKind::Step, 10, 600), said(ItemKind::Sent, 10, 12)), (RunState::Done, RunState::Done, RunState::Done));
        assert_eq!(state.state_of(&state.conversations[1], ended + chrono::Duration::seconds(12)), RunState::Done);
    }

    #[test]
    fn a_conversation_opened_from_another_screen_is_named_as_it_says_until_its_row_is_read() {
        let mut state = State::default();
        let opened = state.visit("far".into(), "A question".into());
        assert_eq!((state.apply(opened), state.selected_conversation().map(|row| row.title.as_str())), (Effect::Follow("far".into()), Some("A question")));
        state.apply(Event::Listed(Ok(vec![row("far", RunState::Done, 1)])));
        assert_eq!(state.selected_conversation().map(|row| row.title.as_str()), Some("far"));
    }

    #[test]
    fn an_empty_list_opens_nothing() {
        let mut state = State::default();
        assert_eq!(state.apply(Event::Listed(Ok(vec![]))), Effect::None);
        assert_eq!((state.selected.clone(), state.list_end, state.want_more()), (None, true, Effect::None));
    }

    #[test]
    fn stream_lines_of_a_left_conversation_are_dropped() {
        let mut state = State::default();
        state.apply(Event::Selected("a".into()));
        state.apply(opened("a", &["1"], None));
        assert_eq!(state.apply(Event::Selected("b".into())), Effect::Follow("b".into()));
        state.apply(Event::Stream(Update::More { run: "a".into(), messages: Vec::new(), lines: vec![line("late")] }));
        assert!(state.lines.is_empty());
        state.apply(opened("b", &["b1"], None));
        state.apply(Event::Stream(Update::More { run: "b".into(), messages: Vec::new(), lines: vec![line("b2")] }));
        assert_eq!(texts(&state), ["b1", "b2"]);
        assert_eq!(state.apply(Event::Selected("b".into())), Effect::None);
    }

    #[test]
    fn a_conversation_opened_again_shows_its_kept_lines_at_once_then_its_stream() {
        let mut state = State::default();
        state.apply(Event::Selected("a".into()));
        state.apply(opened("a", &["a1", "a2"], Some(400)));
        state.apply(Event::Selected("b".into()));
        assert!(state.lines.is_empty() && state.live == Live::Opening);
        assert_eq!(state.apply(Event::Selected("a".into())), Effect::Follow("a".into()));
        assert_eq!((texts(&state), state.history.clone(), state.live.clone()), (vec!["a1", "a2"], History::From(400), Live::Opening));
        assert_eq!(state.want_older(), Effect::None); // no channel until its stream answers
        state.apply(opened("a", &["a2", "a3"], Some(500)));
        assert_eq!(texts(&state), ["a2", "a3"]);
        assert_eq!(state.held.len(), 0); // "b" had no lines: nothing kept
    }

    #[test]
    fn older_pages_go_above_until_the_conversations_first_line() {
        let mut state = State::default();
        state.apply(Event::Selected("a".into()));
        state.apply(opened("a", &["51", "52"], Some(900)));
        let key = state.line_key(0);
        assert_eq!(state.want_older(), Effect::Older { run: "a".into(), channel: Channel::Pc("m".into()), before: 900 });
        assert_eq!(state.want_older(), Effect::None); // one read at a time
        state.apply(Event::Older { run: "a".into(), page: Ok(TranscriptPage { items: vec![line("25"), line("50")], before: Some(100) }) });
        assert_eq!((texts(&state), state.history.clone()), (vec!["25", "50", "51", "52"], History::From(100)));
        assert_eq!((state.line_key(2), state.line_of(key)), (key, Some(2))); // « 51 » keeps its key
        state.want_older();
        state.apply(Event::Older { run: "a".into(), page: Err(Error::Network("reset".into())) });
        assert!(matches!(state.history, History::Failed(100, _)));
        assert_eq!(state.want_older(), Effect::None); // his scrolling does not ask for it again
        assert!(matches!(state.ask_older_again(), Effect::Older { before: 100, .. })); // his press does
        state.apply(Event::Older { run: "a".into(), page: Ok(TranscriptPage { items: vec![line("1")], before: None }) });
        assert_eq!((state.lines.len(), state.history.clone(), state.want_older()), (5, History::Whole, Effect::None));
        // A page of a conversation he left is dropped.
        state.apply(Event::Selected("b".into()));
        state.apply(opened("b", &["x"], Some(7)));
        state.want_older();
        state.apply(Event::Older { run: "a".into(), page: Ok(TranscriptPage { items: vec![line("stale")], before: None }) });
        assert_eq!(texts(&state), ["x"]);
    }

    #[test]
    fn a_start_shows_the_last_snapshot_at_once_and_reads_it_again() {
        let mut first = State::default();
        first.apply(Event::Listed(Ok(vec![row("a", RunState::Working, 3), row("b", RunState::Done, 2)])));
        first.apply(Event::Selected("a".into()));
        first.apply(opened("a", &["hello"], Some(42)));
        let snapshot: Snapshot = serde_json::from_str(&serde_json::to_string(&first.snapshot()).unwrap()).unwrap();
        let mut state = State::starting(Some(snapshot));
        assert_eq!((state.phase.clone(), state.conversations.len(), texts(&state), state.history.clone()), (Phase::Ready, 2, vec!["hello"], History::From(42)));
        assert_eq!(state.live, Live::Opening);
        let account = |id: &str| Account { account_id: id.into(), email: "x@example.com".into(), display_name: None, locale: None };
        let bootstrap = |workspace: &str| Bootstrap {
            account: account("x"),
            workspaces: vec![],
            current_workspace_id: workspace.into(),
            csrf_token: String::new(),
            session_expires_at: Utc::now(),
        };
        (state.workspace, state.account) = (Some("w".into()), Some(account("x")));
        assert_eq!(state.apply(Event::SignedIn(bootstrap("w"))), Effect::List { follow: Some("a".into()) });
        assert_eq!((state.selected.as_deref(), texts(&state)), (Some("a"), vec!["hello"]));
        // Another workspace's snapshot is not shown as this one's list, nor another account's in the same one.
        for (workspace, id) in [("elsewhere", "x"), ("w", "y")] {
            let mut other = State::starting(Some(first.snapshot()));
            (other.workspace, other.account) = (Some("w".into()), Some(account(id)));
            other.apply(Event::SignedIn(bootstrap(workspace)));
            assert!(other.conversations.is_empty() && other.selected.is_none() && other.lines.is_empty());
        }
        assert_eq!(State::starting(None).phase, Phase::Starting);
    }

    #[test]
    fn a_start_shows_the_last_snapshot_to_the_session_it_was_shown_with_alone() {
        #[derive(Clone, Default)]
        struct One(std::sync::Arc<std::sync::Mutex<Vec<u8>>>);
        impl Store for One {
            fn read(&self, _: &str) -> Option<Vec<u8>> {
                Some(self.0.lock().unwrap().clone())
            }
            fn write(&self, _: &str, bytes: &[u8]) -> std::io::Result<()> {
                *self.0.lock().unwrap() = bytes.into();
                Ok(())
            }
            fn remove(&self, _: &str) {}
            fn clear(&self, _: &str, _: std::time::Duration) {}
        }
        let (store, server) = (One::default(), Server::from("https://galaius.example"));
        let with = |token: &str| Session { token: token.into(), ..Session::of_page(&server) };
        let account = |id: &str| Account { account_id: id.into(), email: "x@example.com".into(), display_name: None, locale: None };
        let who = |id: &str| Bootstrap { account: account(id), workspaces: vec![], current_workspace_id: "w".into(), csrf_token: String::new(), session_expires_at: Utc::now() };
        let shown = |session: Option<String>| Snapshot { session, account: Some(account("me")), workspace: Some("w".into()), ..State::default().snapshot() };
        shown(with("one").mark()).save(&store, &server).unwrap();
        assert!(!String::from_utf8(store.0.lock().unwrap().clone()).unwrap().contains("one"), "the session itself is not written");
        // Renewed or another account's, a session tells by itself of no one: the server's word is waited for.
        assert_eq!(["one", "two", ""].map(|token| Snapshot::of_session(&store, &server, &with(token)).is_some()), [true, false, false]);
        assert_eq!(["me", "you"].map(|id| Snapshot::of_person(&store, &server, &who(id)).is_some()), [true, false]);
        // One written before sessions were told apart, and one shown with none.
        shown(None).save(&store, &server).unwrap();
        assert!(Snapshot::of_session(&store, &server, &with("")).is_none());
    }

    #[test]
    fn a_lost_session_asks_for_a_sign_in_and_a_failed_list_keeps_its_rows() {
        let mut state = State::default();
        state.apply(Event::Listed(Ok(vec![row("a", RunState::Done, 1)])));
        assert_eq!(state.apply(Event::Listed(Err(Error::Refused(502.into())))), Effect::None);
        assert_eq!((state.conversations.len(), state.list_error.is_some()), (1, true));
        assert_eq!(state.apply(Event::Listed(Err(Error::SignedOut))), Effect::SignIn);
        assert_eq!(state.phase, Phase::SigningIn);
    }

    #[test]
    fn a_retrying_then_stopped_stream_says_so() {
        let mut state = State::default();
        state.apply(Event::Selected("a".into()));
        state.apply(Event::Stream(Update::Failed { run: "a".into(), error: Error::Network("x".into()), retry: Some(std::time::Duration::from_secs(1)) }));
        assert!(matches!(state.live, Live::Retrying(_)));
        state.apply(Event::Stream(Update::Failed { run: "a".into(), error: Error::Refused(403.into()), retry: None }));
        assert!(matches!(state.live, Live::Stopped(_)));
    }

    #[test]
    fn a_conversation_the_server_no_longer_has_is_left_once_no_list_names_it() {
        let gone = || Event::Stream(Update::Failed { run: "a".into(), error: Error::Refused(404.into()), retry: None });
        let mut state = State::default();
        state.apply(Event::Listed(Ok(vec![row("a", RunState::Done, 1)])));
        state.apply(Event::Selected("a".into()));
        state.apply(gone());
        assert_eq!(state.selected.as_deref(), Some("a"));
        state.apply(Event::Listed(Ok(vec![])));
        assert_eq!((state.selected.clone(), state.held.len()), (None, 0));

        state.apply(Event::Selected("a".into()));
        state.apply(gone());
        assert_eq!(state.selected, None);
    }
}
