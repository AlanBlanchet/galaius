//! A run's lines as a person reads them, however its PC handed them over: words still being written grow one line, an
//! answer said then ended on is said once, a line or block read again (known by its instant and words) is left out
//! (visual-critic 7595fe80 round 3: doubled and cut lines while a run streamed). Pure: tested apart from any read.

use crate::api::{ItemKind, TranscriptItem};

/// The longest block of lines a PC reads back at once after a restart (its log re-read, every line stamped alike).
const REPLAY_MAX: usize = 64;

/// `incoming`, a read past what is held, added to `held`.
pub fn append(held: &mut Vec<TranscriptItem>, incoming: Vec<TranscriptItem>) {
    if incoming.is_empty() {
        return;
    }
    let start = held.len().saturating_sub(1);
    let sent: Vec<(Option<&str>, f64, &str)> = held.iter().filter(|line| line.kind == ItemKind::Sent).map(sent_key).collect();
    let recent = &held[held.len().saturating_sub(REPLAY_MAX)..];
    let fresh: Vec<TranscriptItem> = incoming
        .into_iter()
        .filter(|line| match line.kind {
            // His message: by its id and words, whatever its clock says (a PC stamps lines when it first saw them).
            ItemKind::Sent => !sent.contains(&sent_key(line)),
            // Any other line read again is the same line at the same instant. Never « older than the last one held »: a PC
            // stamps a step a few ms before the words written just ahead of it, and a read ending between them lost it.
            _ => !recent.iter().any(|held| held.at == line.at && same_line(held, line)),
        })
        .collect();
    held.extend(fresh);
    collapse(held, start);
    drop_replays(held, start.saturating_sub(REPLAY_MAX).max(1));
}

/// A whole page read cold: the same rules within it.
pub fn tidy(mut lines: Vec<TranscriptItem>) -> Vec<TranscriptItem> {
    collapse(&mut lines, 0);
    drop_replays(&mut lines, 1);
    lines
}

/// `older`, the page just before what is held, put above it; how many lines it added. A draft at its end whose whole
/// words open what is held (or the answer held after it) is left out: lines held keep their places.
pub fn prepend(held: &mut Vec<TranscriptItem>, older: Vec<TranscriptItem>) -> usize {
    let mut older = tidy(older);
    if let (Some(last), Some(first)) = (older.last(), held.first()) {
        let draft = drafts(last, first);
        let said_then_ended = last.kind == ItemKind::Said && first.kind == ItemKind::Final && last.text == first.text;
        if draft || said_then_ended {
            older.pop();
        }
    }
    let added = older.len();
    held.splice(0..0, older);
    added
}

fn sent_key(line: &TranscriptItem) -> (Option<&str>, f64, &str) {
    match &line.message_id {
        Some(id) => (Some(id.as_str()), 0.0, line.text.as_str()),
        None => (None, line.at, line.text.as_str()),
    }
}

/// `draft` is `line` still being written: the agent's words (said, or a headline) at its instant, `line`'s starting with
/// its own.
fn drafts(draft: &TranscriptItem, line: &TranscriptItem) -> bool {
    let words = |line: &TranscriptItem| matches!(line.kind, ItemKind::Said | ItemKind::Stated);
    words(draft) && words(line) && draft.at == line.at && line.text.starts_with(&draft.text)
}

/// From `from` on: a said line followed by the words it was a draft of is left out (`drafts`); a said line the answer
/// after it repeats is that answer.
fn collapse(lines: &mut Vec<TranscriptItem>, from: usize) {
    let mut at = from + 1;
    while at < lines.len() {
        let (before, line) = (&lines[at - 1], &lines[at]);
        if drafts(before, line) {
            lines.remove(at - 1);
            at = at.max(from + 2) - 1;
            continue;
        }
        // A said line the answer after it opens with is a draft of that answer, cut where a read ended (visual-critic
        // 7c0953a5: « Aucun ` » stayed above the whole answer).
        if before.kind == ItemKind::Said && line.kind == ItemKind::Final && line.text.len() > before.text.len() && line.text.starts_with(&before.text) {
            lines.remove(at - 1);
            at = at.max(from + 2) - 1;
            continue;
        }
        if before.kind == ItemKind::Said && line.kind == ItemKind::Final && before.text == line.text {
            lines[at - 1].kind = ItemKind::Final;
            lines.remove(at);
            continue;
        }
        at += 1;
    }
}

/// Every field a reader sees alike: the same line read twice (two drafts of one answer are two lines).
fn same_line(a: &TranscriptItem, b: &TranscriptItem) -> bool {
    a.kind == b.kind && a.text == b.text && a.tool == b.tool && a.input == b.input
}

/// From `from` on, a block its PC read back: two lines or more stamped at one instant that repeat, word for word, the
/// block just before them, with no message of his between. A live agent never writes several lines at one instant.
fn drop_replays(lines: &mut Vec<TranscriptItem>, from: usize) {
    let mut start = from.max(1);
    while start < lines.len() {
        let mut length = 1;
        while start + length < lines.len() && lines[start + length].at == lines[start].at && length < REPLAY_MAX {
            length += 1;
        }
        let block = start..start + length;
        let replayed = length >= 2
            && start >= length
            && !lines[block.clone()].iter().any(|line| line.kind == ItemKind::Sent)
            && lines[block.clone()].iter().zip(&lines[start - length..start]).all(|(line, before)| same_line(line, before));
        if replayed {
            lines.drain(block);
        } else {
            start += 1;
        }
    }
}

#[cfg(test)]
#[path = "merge_test.rs"]
mod tests;
