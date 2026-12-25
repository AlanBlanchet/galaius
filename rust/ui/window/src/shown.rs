//! What the conversation's list draws, row by row: each line, and the work of each answer (the steps an agent took and what
//! it said between them), folded into one row he opens in place. Open, it is one line per kind of step in a row, with the
//! agent's words between them. Pure, so the list's rows and the smallest change between two of its versions are computed
//! and tested apart from drawing.

use std::collections::HashMap;
use std::ops::Range;

use galaius_ui_core::api::{ItemKind, TranscriptItem};

use crate::kinds;

/// One row of the conversation's list; indexes are the lines'.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Row {
    Line(usize),
    /// The work `lines[first..end]`: its head, its rows under it when it is `open`.
    Work { first: usize, end: usize, open: bool },
    /// Steps `lines[first..end]`, all of one kind, inside an open work.
    Steps { first: usize, end: usize },
    /// What is planned for his newest request, standing for the head of the work `lines[first..end]` under it (empty: no step
    /// yet).
    Plan { first: usize, end: usize, open: bool },
    /// Last while it goes on: what its agent does now.
    Voice { end: usize },
    /// Under a work going on, whose last line is before line `end`: what its step at work prints, in room of one height.
    Output { end: usize },
}

impl Row {
    /// The lines it draws.
    pub fn lines(self) -> Range<usize> {
        match self {
            Self::Line(at) => at..at + 1,
            Self::Work { first, end, .. } | Self::Steps { first, end } | Self::Plan { first, end, .. } => first..end,
            Self::Output { end } | Self::Voice { end } => end..end,
        }
    }
}

/// A row's identity across versions of the list (lines named by their own key, `State::line_key`): the same identity is the
/// same drawing, so its measured height is kept.
pub type Identity = (u8, usize, usize);

/// The works he opened or folded himself, by their first line's key.
pub type Folds = HashMap<usize, bool>;

/// Lines a work holds: its steps and the agent's words about them.
fn works(line: &TranscriptItem) -> bool {
    matches!(line.kind, ItemKind::Step | ItemKind::Said | ItemKind::Stated)
}

/// Whether a line of a work has anything to show: words of nothing are no row.
fn says(line: &TranscriptItem) -> bool {
    line.kind == ItemKind::Step || !line.text.trim().is_empty() || !line.media.is_empty()
}

/// The rows of `lines`. A work runs from the first line after his message (or an answer) to the last step before the next
/// one; the words after its last step are rows of their own: the agent's latest words are never folded away. The work under
/// his newest message is open by itself, any other folded, unless he said otherwise (`folds`). `going`: its agent is at
/// work, and what it prints has its room under the work it is in.
pub fn rows(lines: &[TranscriptItem], folds: &Folds, going: bool, key: impl Fn(usize) -> usize) -> Vec<Row> {
    let mut rows = Vec::with_capacity(lines.len());
    let newest = lines.iter().rposition(|line| line.kind == ItemKind::Sent).unwrap_or(0);
    let mut at = 0;
    while at < lines.len() {
        let stretch = lines[at..].iter().take_while(|line| works(line)).count();
        let Some(last) = lines[at..at + stretch].iter().rposition(|line| line.kind == ItemKind::Step) else {
            // No step: its words are the answer itself.
            let end = at + stretch.max(1);
            rows.extend((at..end).filter(|at| !works(&lines[*at]) || says(&lines[*at])).map(Row::Line));
            at = end;
            continue;
        };
        let end = at + last + 1;
        let open = folds.get(&key(at)).copied().unwrap_or(at >= newest);
        rows.push(Row::Work { first: at, end, open });
        if open {
            rows.extend(inside(lines, at..end));
        }
        at = end;
        // The words after its last step, up to the answer.
        while at < lines.len() && works(&lines[at]) {
            rows.extend(says(&lines[at]).then_some(Row::Line(at)));
            at += 1;
        }
    }
    let last = rows.iter().rev().find_map(|row| if let Row::Work { end, open, .. } = *row { Some((end, open)) } else { None });
    if last.is_some_and(|(end, open)| going && open && lines[end..].iter().all(works)) {
        rows.push(Row::Output { end: lines.len() });
    }
    rows
}

/// `rows` with what is planned over the work under his newest message.
pub fn planned(rows: &mut Vec<Row>, lines: &[TranscriptItem]) {
    let sent = |row: &Row| matches!(*row, Row::Line(at) if lines[at].kind == ItemKind::Sent);
    let after = rows.iter().rposition(sent).map_or(0, |at| at + 1);
    match rows.get(after).copied() {
        Some(Row::Work { first, end, open }) => rows[after] = Row::Plan { first, end, open },
        row => {
            let first = row.map_or(lines.len(), |row| row.lines().start);
            rows.insert(after, Row::Plan { first, end: first, open: true });
        }
    }
}

/// An open work's rows: its words, and its steps of one kind in a row together.
fn inside(lines: &[TranscriptItem], work: Range<usize>) -> Vec<Row> {
    let mut rows: Vec<Row> = Vec::new();
    for at in work.filter(|at| says(&lines[*at])) {
        match rows.last_mut() {
            Some(Row::Steps { end, .. }) if lines[at].kind == ItemKind::Step && kinds::alike(lines[*end - 1].tool.as_deref(), lines[at].tool.as_deref()) && *end == at => *end = at + 1,
            _ if lines[at].kind == ItemKind::Step => rows.push(Row::Steps { first: at, end: at + 1 }),
            _ => rows.push(Row::Line(at)),
        }
    }
    rows
}

/// Whether row `at` of `rows` stands inside an open work; while it goes on, all that follows is its.
pub fn within(rows: &[Row], at: usize) -> bool {
    let head = rows[..at].iter().rev().find_map(|row| match *row {
        Row::Work { end, .. } => Some(end),
        Row::Plan { .. } => Some(usize::MAX),
        _ => None,
    });
    rows.get(at).zip(head).is_some_and(|(row, end)| row.lines().start < end)
}

pub fn identity(row: Row, key: impl Fn(usize) -> usize) -> Identity {
    match row {
        Row::Line(at) => (0, key(at), 0),
        Row::Work { first, end, open } => (1 + u8::from(open), key(first), key(end - 1)),
        Row::Steps { first, end } => (3, key(first), key(end - 1)),
        Row::Output { .. } => (4, 0, 0),
        Row::Plan { .. } => (5, 0, 0),
        Row::Voice { .. } => (6, 0, 0),
    }
}

/// The steps of `rows` starting at line `first`: their lines' range.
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

/// The words of a work: how many steps (its narration not counted), and its most used tools with their counts (most first, at most three).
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
