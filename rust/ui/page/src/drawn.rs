//! What a server says of a screen, and the page it is.

use galaius_screen::conversation::{Conversation, Facts, Older, Over, Project, Record};
use galaius_ui_core::api::StreamPage;
use galaius_ui_core::read::Read;

use crate::sheet::{page, Answer, Files};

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
}

pub fn draw(asked: &[u8]) -> Result<String, Undrawn> {
    let asked: Asked = serde_json::from_slice(asked)?;
    if asked.screen != "conversation" {
        return Err(Undrawn::Unknown(asked.screen));
    }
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
    let shown = Conversation { facts, items, older, over, ..Conversation::default() };
    Ok(page(&shown, &asked.files, &Answer { nonce: asked.nonce, keep: asked.keep }))
}

#[cfg(test)]
#[path = "drawn_test.rs"]
mod tests;
