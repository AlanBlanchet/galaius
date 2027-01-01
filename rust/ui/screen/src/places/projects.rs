//! His projects, one line each: what waits on him there, who works, where; a press opens the conversation of the project.

use std::cmp::Reverse;

use galaius_ui_core::api::RunState;
use galaius_ui_core::client::encode;
use galaius_ui_core::places::roster;

use super::told::{seconds, Line, Row};
use super::Places;
use crate::frame::Key;
use crate::look::{Colour, Look};
use crate::node::{block, words, Block, Node, Press, Role};
use crate::sign::Sign;
use crate::when::day_of;
use crate::words::{Language, Words as _};

/// What is open over the list: the conversations of no project.
const LOOSE: &str = "loose";

/// How a conversation stands, in a word: a limit it stopped on before that it stopped.
fn stands(row: &Row, language: Language) -> &'static str {
    match (row.stands(), row.ended_why.as_deref()) {
        (Some(RunState::Working), _) => language.doing(),
        (Some(RunState::Waiting), _) => language.waits_agents(),
        (_, Some("usage_limit")) => language.limit(),
        (_, Some("capped")) => language.capped(),
        (Some(RunState::Done), _) => language.finished(),
        (Some(RunState::Failed), _) => language.broke(),
        (Some(RunState::Stopped | RunState::Lost), _) => language.interrupted(),
        _ => "",
    }
}

fn counted(count: usize, one: &str, many: &str) -> String {
    if count == 1 { one } else { many }.replace("{}", &count.to_string())
}

impl Places {
    /// The conversation `project` opens on: one that went on through several runs and takes his words before any other, then
    /// the one that moved last. What agents started is no conversation of his.
    fn main(&self, project: &str) -> Option<&Row> {
        self.rows.iter().flatten().filter(|row| !row.by_agents && row.projects.iter().any(|id| id == project)).max_by_key(|row| (!row.parts.is_empty(), !row.read_only, row.updated_at))
    }

    /// The conversation each project opens on, as far as they are read.
    pub fn opens_on(&self) -> Vec<(String, String)> {
        self.projects.iter().flatten().filter_map(|line| Some((line.id.clone(), self.main(&line.id)?.run_id.clone()))).collect()
    }

    fn loose(&self) -> impl Iterator<Item = &Row> {
        self.rows.iter().flatten().filter(|row| !row.by_agents && row.projects.is_empty())
    }

    /// The conversations of no project are open over his projects.
    pub(super) fn loose_open(&self) -> bool {
        self.open.as_deref() == Some(LOOSE)
    }

    fn calls(&self, project: Option<&str>) -> usize {
        self.waits.iter().flatten().filter(|one| !one.read && one.what != "news" && one.project.as_ref().map(|project| project.id.as_str()) == project).count()
    }

    /// Under a name: how much waits on him, who works and where, else how it stands.
    fn note(&self, calls: usize, row: Option<&Row>) -> Block {
        let language = self.language();
        let mut note = block(Look::LineNote);
        if calls > 0 {
            note = note.with(block(Look::LineCalls).with(words(counted(calls, language.one_call(), language.many_calls()))));
        }
        let Some(row) = row else { return note };
        let works = matches!(row.stands(), Some(RunState::Working | RunState::Waiting));
        if works && calls == 0 {
            if row.agents > 1 {
                note = note.with(Node::Sign(Sign::Agent, Look::LineSign)).with(block(Look::LineStrong).with(words(language.many_tasks().replace("{}", &row.agents.to_string()))));
            }
            if let Some(pc) = &row.machine_name {
                note = note.with(Node::Sign(Sign::Pc, Look::LineSign)).with(block(Look::LinePc).with(words(pc.as_str())));
            }
        }
        if works || calls == 0 { note.with(words(stands(row, language))) } else { note }
    }

    fn row(&self, key: String, tile: Option<Block>, name: &str, moved: Option<f64>, note: Block) -> Block {
        let when = moved.map(|at| block(Look::LineNote).with(words(self.clock().ago(at))).into());
        let head = block(Look::LineHead).with(block(Look::LineName).with(words(name))).all(when);
        block(Look::LineKey).key(key).all(tile.map(Node::from)).with(block(Look::LineWords).with(head).with(note))
    }

    fn project(&self, line: &Line, letters: String) -> Block {
        let (main, language) = (self.main(&line.id), self.language());
        let calls = self.calls(Some(&line.id));
        let note = match (main, calls) {
            // Its conversation is further than what is read: its date alone.
            (None, 0) if line.last_activity_at.is_some() => block(Look::LineNote),
            (None, 0) => block(Look::LineNote).with(words(language.nothing_asked())),
            _ => self.note(calls, main),
        };
        let tile = block(Look::Tile).tint(line.colour.as_deref().and_then(Colour::accent)).with(words(letters));
        let before = || self.opened_on.iter().find(|(project, _)| *project == line.id).map(|(_, run)| run);
        let run = main.map(|row| &row.run_id).or_else(before);
        let goes = run.map_or_else(|| format!("{}/#chat?project={}", self.spot.root, encode(&line.id)), |run| self.spot.conversation(run));
        self.row(format!("project-{}", line.id), Some(tile), &line.name, self.moved(line, main), note).goes(goes)
    }

    fn moved(&self, line: &Line, main: Option<&Row>) -> Option<f64> {
        main.and_then(Row::moved).max(line.last_activity_at).map(seconds)
    }

    /// Those that moved on the latest day first, by name within a day: his agents write in several at once, and an order by
    /// the minute would be another one at every read.
    pub(super) fn projects(&self) -> Vec<Block> {
        let language = self.language();
        let Some(lines) = &self.projects else { return Vec::new() };
        let mut letters = roster::letters(lines.iter().map(|line| (line.id.as_str(), line.name.as_str())));
        let mut sorted: Vec<((Reverse<Option<i64>>, String), &Line)> = Vec::new();
        for line in lines {
            let rank = (Reverse(self.moved(line, self.main(&line.id)).map(|at| day_of(at, self.spot.clock))), line.name.to_lowercase());
            let at = sorted.partition_point(|(held, _)| *held <= rank);
            sorted.insert(at, (rank, line));
        }
        let mut rows: Vec<Block> = sorted.into_iter().map(|(_, line)| self.project(line, letters.remove(line.id.as_str()).unwrap_or_default())).collect();
        let (loose, calls) = (self.loose().count(), self.calls(None));
        if loose + calls > 0 {
            let note = if calls > 0 { self.note(calls, None) } else { block(Look::LineNote).with(words(counted(loose, language.one_conversation(), language.many_conversations()))) };
            let tile = block(Look::TileBare).with(Node::Sign(Sign::Folder, Look::SmallSign));
            rows.push(self.row("loose".into(), Some(tile), language.no_project(), None, note).press(Press::Open(LOOSE.into())).with(Node::Sign(Sign::More, Look::MoreSign)));
        }
        rows
    }

    pub(super) fn loose_rows(&self) -> Vec<Block> {
        let language = self.language();
        let title = block(Look::OverTitle).role(Role::Heading(2)).key("title").with(words(language.no_project()));
        let row = |row: &Row| self.row(format!("run-{}", row.run_id), None, &row.title, row.moved().map(seconds), self.note(0, Some(row))).goes(self.spot.conversation(&row.run_id));
        std::iter::once(title).chain(self.loose().map(row)).collect()
    }

    /// The line at the top: whose list it is, the places of the app unless what holds it draws them, and the keys that make,
    /// list and find, each on the page that does it.
    pub(super) fn projects_head(&self) -> Block {
        let language = self.language();
        let key = |sign: Sign, name: &'static str, more: &str| block(Look::ListKeyBare).goes(format!("{}{more}", self.spot.projects_today())).named(name).with(Node::Sign(sign, Look::KeySign)).into();
        block(Look::Head)
            .key("line")
            .with(block(Look::ListTitle).role(Role::Heading(1)).with(words(language.projects_all())))
            .all(self.apps().into_iter().filter(|_| !self.spot.held).map(|key| Block { look: if key.lit { Look::HeadKeyLit } else { Look::HeadKey }, ..key.on }.with(Node::Sign(key.sign, Look::KeySign)).with(words(key.says)).into()))
            .all([key(Sign::Plus, language.new_project(), "&new=1"), key(Sign::Agent, language.by_agents(), "&by=agents"), key(Sign::Search, language.search(), "")])
    }

    /// The places of the app; what is open over the list is one press from leaving.
    pub(super) fn apps(&self) -> [Key; 5] {
        let (root, language) = (&self.spot.root, self.language());
        let to = |sign: Sign, says: &'static str, at: &str| Key { sign, says, count: 0, lit: false, on: Block::default().goes(format!("{root}/{at}")) };
        let home = if self.over() { Key { sign: Sign::Back, says: language.back(), count: 0, lit: false, on: self.back() } } else { to(Sign::Home, language.home(), "#home") };
        let chat = Key { lit: true, on: if self.over() { self.back() } else { Block::default().goes(self.spot.projects()) }, ..to(Sign::Chat, "Chat", "") };
        [home, chat, to(Sign::Library, language.library(), "#prompts/agents"), to(Sign::Pc, "PC", "#data"), to(Sign::Account, language.me(), "#account")]
    }

    /// Where he asks something new: on the page that starts it.
    pub(super) fn asks_new(&self) -> Block {
        let line = block(Look::BoxLine).with(block(Look::BoxHint).with(words(self.language().ask().replace("{}", crate::conversation::MAIN)))).with(block(Look::SendKey).with(Node::Sign(Sign::Send, Look::SendSign)));
        block(Look::Box).key("asks").goes(self.spot.projects_today()).with(line)
    }
}
