//! What the conversation's list draws, row by row: each line, except a run of tool steps, which is one row (« 42 étapes »;
//! visual-critic 7595fe80: 40-60 mono lines in a row read as a log) whose steps show in the drawer beside the stream. Pure,
//! so the list's rows and the smallest change between two of its versions are computed and tested apart from drawing.

use std::ops::Range;

use galaius_ui_core::api::{ItemKind, TranscriptItem};

/// Steps in a row from which they are one row.
pub const GROUP_MIN: usize = 3;

/// One row of the conversation's list; indexes are the lines'.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Row {
    Line(usize),
    /// Steps `lines[first..end]` (with the narration between them), drawn as one row.
    Steps { first: usize, end: usize },
}

/// A row's identity across versions of the list (lines named by their own key, `State::line_key`): the same identity is the
/// same drawing, so its measured height is kept.
pub type Identity = (u8, usize, usize);

/// Lines a group may hold between its steps: the agent's narration of them.
fn narrates(line: &TranscriptItem) -> bool {
    matches!(line.kind, ItemKind::Step | ItemKind::Said | ItemKind::Stated)
}

/// The rows of `lines`. A group runs from
/// a step to the last step of the steps and narration that follow it (his message, an answer or an error ends it); the
/// words after its last step stay rows of their own: the agent's latest words are never folded away.
pub fn rows(lines: &[TranscriptItem]) -> Vec<Row> {
    let mut rows = Vec::with_capacity(lines.len());
    let mut at = 0;
    while at < lines.len() {
        if lines[at].kind == ItemKind::Step {
            let stretch = lines[at..].iter().take_while(|line| narrates(line)).count();
            let steps = lines[at..at + stretch].iter().filter(|line| line.kind == ItemKind::Step).count();
            let end = at + lines[at..at + stretch].iter().rposition(|line| line.kind == ItemKind::Step).map_or(1, |last| last + 1);
            if steps >= GROUP_MIN {
                rows.push(Row::Steps { first: at, end });
                at = end;
                continue;
            }
        }
        rows.push(Row::Line(at));
        at += 1;
    }
    rows
}

/// A group's latest narration (what the agent last said while working), None when it said nothing between its steps.
pub fn latest(lines: &[TranscriptItem]) -> Option<&str> {
    lines.iter().rev().filter(|line| line.kind != ItemKind::Step).find_map(|line| line.text.lines().find(|words| !words.trim().is_empty()).map(str::trim))
}

pub fn identity(row: Row, key: impl Fn(usize) -> usize) -> Identity {
    match row {
        Row::Line(at) => (0, key(at), 0),
        Row::Steps { first, end } => (1, key(first), key(end - 1)),
    }
}

/// The group of `rows` starting at line `first`: its lines' range.
pub fn group(rows: &[Row], first: usize) -> Option<(usize, usize)> {
    rows.iter().find_map(|row| match *row {
        Row::Steps { first: at, end } if at == first => Some((at, end)),
        _ => None,
    })
}

/// The smallest change from `old` to `new`: the rows replaced and how many take their place (None: the same list). The
/// rows both start with and end with are kept, so lines arriving at the end and an older page put above keep every other
/// row as it was.
pub fn change(old: &[Identity], new: &[Identity]) -> Option<(Range<usize>, usize)> {
    if old == new {
        return None;
    }
    let first = old.iter().zip(new).take_while(|(a, b)| a == b).count();
    let room = old.len().min(new.len()) - first;
    let last = old.iter().rev().zip(new.iter().rev()).take(room).take_while(|(a, b)| a == b).count();
    Some((first..old.len() - last, new.len() - first - last))
}

/// A group's words: how many steps (its narration not counted), and its most used tools with their counts (most first, at most three).
pub fn summary(steps: &[TranscriptItem], name: impl Fn(Option<&str>) -> String) -> (usize, String) {
    let mut counted: Vec<(String, usize)> = Vec::new();
    let steps: Vec<&TranscriptItem> = steps.iter().filter(|line| line.kind == ItemKind::Step).collect();
    for step in &steps {
        let tool = name(step.tool.as_deref());
        match counted.iter_mut().find(|(seen, _)| *seen == tool) {
            Some((_, count)) => *count += 1,
            None => counted.push((tool, 1)),
        }
    }
    counted.sort_by(|a, b| b.1.cmp(&a.1));
    let words = counted.iter().take(3).map(|(tool, count)| if *count > 1 { format!("{tool} ×{count}") } else { tool.clone() }).collect::<Vec<_>>().join(" · ");
    (steps.len(), words)
}

#[cfg(test)]
#[path = "shown_test.rs"]
mod tests;
