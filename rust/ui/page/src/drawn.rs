//! What a server says of a screen, and the page it is.

use galaius_screen::conversation::{self, Conversation, Facts, Older, Over, Part, Project, Record};
use galaius_screen::look::Look;
use galaius_screen::places::told::{Cards, Line, Replies, Row};
use galaius_screen::places::{List, Places, Spot};
use galaius_ui_core::api::{ItemKind, Stage, StreamPage, TranscriptItem};
use galaius_ui_core::lists::WaitingPage;
use galaius_ui_core::read::Read;
use web_time::{SystemTime, UNIX_EPOCH};

use crate::html;
use crate::sheet::{page, Answer, Drawn, Files};

#[derive(Debug, thiserror::Error)]
pub enum Undrawn {
    #[error("the question is not read: {0}")]
    Unread(#[from] serde_json::Error),
    #[error("no screen is named {0:?}")]
    Unknown(String),
}

/// The question, version 1: a field it does not know is left, one that is missing is empty.
#[derive(Default, Read)]
#[serde(default)]
struct Asked {
    screen: String,
    root: String,
    workspace: String,
    /// The conversation its address names.
    run: String,
    lang: String,
    clock: i32,
    files: Files,
    nonce: String,
    keep: String,
    today: String,
    project: Option<Project>,
    /// The second of the request whose work is opened over it.
    work: Option<f64>,
    page: Option<StreamPage>,
    /// Its record: read as far as it can be, a page never waits on it.
    row: serde_json::Value,
    /// A list of a project: the conversation he came from, what is open over it, and each of its reads.
    c: String,
    card: String,
    board: Option<Cards>,
    waits: Option<WaitingPage>,
    projects: Option<Vec<Line>>,
    rows: Option<Vec<Row>>,
    replies: Option<Replies>,
}

pub fn draw(asked: &[u8]) -> Result<String, Undrawn> {
    let asked: Asked = serde_json::from_slice(asked)?;
    match asked.screen.as_str() {
        "conversation" => Ok(conversation(asked)),
        "lines" => Ok(lines(asked)),
        "board" => Ok(list(asked, List::Board)),
        "waits" => Ok(list(asked, List::Waits)),
        "projects" => Ok(list(asked, List::Projects)),
        _ => Err(Undrawn::Unknown(asked.screen)),
    }
}

/// The conversation `asked` tells of, with the files and the answer it names.
fn told(asked: Asked) -> (Conversation, Files, Answer) {
    let part = asked.page.as_ref().map(|page| page.run_id.clone()).filter(|run| !run.is_empty());
    let mut facts = Facts {
        root: asked.root,
        today: asked.today,
        workspace: asked.workspace,
        run: part.unwrap_or_else(|| asked.run.clone()),
        address: asked.run,
        english: asked.lang == "en",
        clock: asked.clock,
        project: asked.project,
        ..Facts::default()
    };
    if let Ok(row) = serde_json::from_value::<Record>(asked.row) {
        facts.knows(row);
    }
    let (items, older) = asked.page.map_or_else(Default::default, |page| {
        let older = if page.events.older().is_some() { Older::More } else { Older::Whole };
        (page.events.lines(true), older)
    });
    let over = asked.work.map_or(Over::Nothing, |at| Over::Work(at as i64));
    (Conversation { facts, items, older, over, ..Conversation::default() }, asked.files, Answer { nonce: asked.nonce, keep: asked.keep })
}

fn conversation(asked: Asked) -> String {
    let (shown, files, answer) = told(asked);
    let facts = &shown.facts;
    page(&Drawn {
        english: facts.english, root: &facts.root, today: &facts.today, title: &facts.title, facts: serde_json::to_string(facts).unwrap_or_default(), rows: Look::Rows,
        up: true, still: false, part: &|part: Part| shown.part(part), dock: Some(shown.dock()),
    }, &files, &answer)
}

/// The end of a conversation for a page that is not ours and has no program yet: the last message he sent and what came
/// after it, written as this conversation's rows (`html::lines`), with the sheet of those rows alone. A conversation at
/// work is read as a window of its newest lines, often all after his message: it then comes from what the server holds of
/// his messages, first. None of his anywhere: the last answer that says something, and what followed. Neither: nothing is
/// written, never a line of work alone.
fn lines(asked: Asked) -> String {
    let his = asked.page.as_ref().and_then(|page| {
        let sent = |one: &&Stage| one.action.as_deref().is_none_or(|action| action == "send") && one.state != "failed" && one.withdrawal.as_deref().is_none_or(str::is_empty);
        page.events.messages.iter().filter(sent).filter(|one| one.text.as_deref().is_some_and(|text| !text.trim().is_empty())).max_by(|one, other| one.at.total_cmp(&other.at)).cloned()
    });
    let (mut shown, files, _) = told(asked);
    let mine = shown.items.iter().rposition(|item| item.kind == ItemKind::Sent);
    // The message the server holds is the one read, or an older one: the lines read say his last.
    let read = |item: &TranscriptItem, his: &Stage| item.message_id.as_deref() == Some(his.id.as_str()) || item.at >= his.at - 5.0;
    let from = match (mine, his) {
        (Some(from), Some(his)) if read(&shown.items[from], &his) => from,
        (Some(from), None) => from,
        (_, Some(his)) => {
            shown.items.retain(|item| item.at >= his.at);
            shown.items.insert(0, TranscriptItem { id: his.id.clone(), at: his.at, kind: ItemKind::Sent, text: his.text.unwrap_or_default(), message_id: Some(his.id), ..TranscriptItem::default() });
            0
        }
        (None, None) => match conversation::rows(&shown.items).iter().rev().find_map(|row| if let conversation::Row::Answer(at) = row { Some(*at) } else { None }) {
            Some(from) => from,
            None => return String::new(),
        },
    };
    shown.items.drain(..from);
    (shown.older, shown.over) = (Older::Whole, Over::Nothing);
    let rows = shown.part(Part::Rows);
    if rows.is_empty() {
        return String::new();
    }
    let mut out = format!("<style data-lines-sheet>{}</style><section data-lines", crate::sheet::lines(&rows));
    html::attribute(&mut out, "data-run", &shown.facts.address);
    html::attribute(&mut out, "data-version", &files.version);
    out.push_str(" inert>");
    out.push_str(&html::lines(&rows));
    out + "</section>"
}

fn list(asked: Asked, list: List) -> String {
    let spot = Spot { list, root: asked.root, today: asked.today, workspace: asked.workspace, project: asked.project, from: asked.c, english: asked.lang == "en", clock: asked.clock, lines: asked.projects.clone().unwrap_or_default(), held: false };
    let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64();
    let mut shown = Places { spot, now, open: Some(asked.card).filter(|card| !card.is_empty()), ..Places::default() };
    (shown.projects, shown.rows) = (asked.projects, asked.rows);
    shown.cards = asked.board.map(|board| board.asks);
    if let Some(waits) = asked.waits {
        shown.waits(waits.into());
    }
    if let Some(replies) = asked.replies {
        (shown.replies, shown.dealt) = (replies.replies, replies.dealt);
    }
    let (spot, title) = (&shown.spot, shown.title());
    page(&Drawn {
        english: spot.english, root: &spot.root, today: &spot.today, title: &title, facts: serde_json::to_string(spot).unwrap_or_default(), rows: shown.rows(),
        up: false, still: shown.still(), part: &|part: Part| shown.part(part), dock: None,
    }, &asked.files, &Answer { nonce: asked.nonce, keep: asked.keep })
}

#[cfg(test)]
#[path = "drawn_test.rs"]
mod tests;
