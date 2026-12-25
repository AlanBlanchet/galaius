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
    /// A news told before line `before`, by its own key.
    Told { before: usize, key: usize },
    /// Under a work going on, whose last line is before line `end`: what its step at work prints, in room of one height.
    Output { end: usize },
}

impl Row {
    /// The lines it draws.
    pub fn lines(self) -> Range<usize> {
        match self {
            Self::Line(at) => at..at + 1,
            Self::Work { first, end, .. } | Self::Steps { first, end } | Self::Plan { first, end, .. } => first..end,
            Self::Output { end } | Self::Voice { end } | Self::Told { before: end, .. } => end..end,
        }
    }
}

/// A row's identity across versions of the list (lines named by their own key, `State::line_key`): the same identity is the
/// same drawing, so its measured height is kept.
pub type Identity = (u8, usize, usize);

/// The works he opened or folded himself, by their first line's key.
pub type Folds = HashMap<usize, bool>;

/// Whether line `at` belongs to a work: its steps and the agent's words about them, its checks, the end of a turn it said
/// nothing in, and an answer a check sent back (the one after it takes its place).
fn works(lines: &[TranscriptItem], at: usize) -> bool {
    let line = &lines[at];
    matches!(line.kind, ItemKind::Step | ItemKind::Said | ItemKind::Stated | ItemKind::Check) || line.silent() || sent_back(lines, at)
}

/// Whether line `at` is an answer an end-of-turn check sent back, said again after it.
fn sent_back(lines: &[TranscriptItem], at: usize) -> bool {
    let answers = |line: &TranscriptItem| matches!(line.kind, ItemKind::Said | ItemKind::Final) && !line.silent();
    let mut after = lines[at + 1..].iter().skip_while(|line| line.silent());
    answers(&lines[at]) && after.next().is_some_and(|line| line.kind == ItemKind::Check) && after.take_while(|line| line.kind != ItemKind::Sent).any(answers)
}

/// Whether a line of a work has anything to show: words of nothing are no row.
fn says(line: &TranscriptItem) -> bool {
    matches!(line.kind, ItemKind::Step | ItemKind::Check) || !line.silent() && (!line.text.trim().is_empty() || !line.media.is_empty())
}

/// The rows of `lines`. A work runs from the first line after his message (or an answer) to the last step before the next
/// one; the words after its last step are rows of their own: the agent's latest words are never folded away. The newest
/// work, under his newest message, is open by itself, any other folded, unless he said otherwise (`folds`). `going`: its agent is at
/// work, and what it prints has its room under the work it is in.
pub fn rows(lines: &[TranscriptItem], folds: &Folds, going: bool, key: impl Fn(usize) -> usize) -> Vec<Row> {
    let mut rows = Vec::with_capacity(lines.len());
    let newest = lines.iter().rposition(|line| line.kind == ItemKind::Sent).unwrap_or(0);
    let latest = lines.iter().rposition(|line| line.kind == ItemKind::Step);
    let mut at = 0;
    while at < lines.len() {
        let stretch = (at..lines.len()).take_while(|at| works(lines, *at)).count();
        let work = &lines[at..at + stretch];
        let last = work.iter().rposition(|line| matches!(line.kind, ItemKind::Step | ItemKind::Check)).filter(|_| work.iter().any(|line| line.kind == ItemKind::Step));
        let Some(last) = last else {
            // No step: its words are the answer itself.
            let end = at + stretch.max(1);
            rows.extend((at..end).filter(|at| stretch == 0 || lines[*at].kind != ItemKind::Check && !sent_back(lines, *at) && says(&lines[*at])).map(Row::Line));
            at = end;
            continue;
        };
        let end = at + last + 1;
        let open = folds.get(&key(at)).copied().unwrap_or(at >= newest && latest.is_some_and(|latest| latest < end));
        rows.push(Row::Work { first: at, end, open });
        if open {
            rows.extend(inside(lines, at..end));
        }
        at = end;
        // The words after its last step, up to the answer.
        while at < lines.len() && works(lines, at) {
            rows.extend(says(&lines[at]).then_some(Row::Line(at)));
            at += 1;
        }
    }
    let last = rows.iter().rev().find_map(|row| if let Row::Work { end, open, .. } = *row { Some((end, open)) } else { None });
    if last.is_some_and(|(end, open)| going && open && (end..lines.len()).all(|at| works(lines, at))) {
        rows.push(Row::Output { end: lines.len() });
    }
    rows
}

/// `rows` with each news (its key and when it was told, the oldest first) where it was told: between two rows, and after the
/// work it was told in. One told before the first line stands above it once nothing older is left to read (`whole`).
pub fn told(rows: &mut Vec<Row>, lines: &[TranscriptItem], news: &[(usize, f64)], whole: bool) {
    for &(key, at) in news {
        if !whole && lines.first().is_none_or(|first| at < first.at) {
            continue;
        }
        // The first row he reads after it that is no part of a work begun before it.
        let mut inside = 0;
        let place = rows.iter().position(|row| {
            let Range { start, end } = row.lines();
            let part = start < inside;
            if let Row::Work { end, .. } = row {
                inside = *end;
            }
            start < end && !part && lines[start].at > at
        });
        let place = place.unwrap_or(rows.len());
        let before = rows.get(place).map_or(lines.len(), |row| row.lines().start);
        rows.insert(place, Row::Told { before, key });
    }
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
        Row::Told { key, .. } => (7, key, 0),
    }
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

/// The row of his nearest message before row `at`, or after it.
pub fn his_nearest(rows: &[Row], lines: &[TranscriptItem], at: usize, after: bool) -> Option<usize> {
    let his = |row: &usize| matches!(rows[*row], Row::Line(line) if lines.get(line).is_some_and(|line| line.kind == ItemKind::Sent));
    if after { (at + 1..rows.len()).find(his) } else { (0..at.min(rows.len())).rev().find(his) }
}

#[cfg(test)]
#[path = "shown_test.rs"]
mod tests;
