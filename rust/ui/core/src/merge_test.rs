//! `merge`'s tests: whatever way a run's lines come, each stands once, in the record's order.

use super::{append, prepend, tidy};
use crate::api::{ItemKind, TranscriptItem};

/// The line `id` at its writing `version`.
fn line(id: &str, version: u64, kind: ItemKind, text: &str) -> TranscriptItem {
    TranscriptItem { id: id.into(), version, kind, text: text.into(), ..Default::default() }
}

fn said(id: &str, text: &str) -> TranscriptItem {
    line(id, 1, ItemKind::Said, text)
}

fn again(id: &str, replaces: &str, writing: bool, text: &str) -> TranscriptItem {
    TranscriptItem { replaces: replaces.into(), writing, ..line(id, if writing { 1 } else { 9 }, ItemKind::Said, text) }
}

fn words(lines: &[TranscriptItem]) -> Vec<&str> {
    lines.iter().map(|line| line.text.as_str()).collect()
}

#[test]
fn a_line_written_on_keeps_its_place_and_its_newest_words() {
    let mut held = vec![said("ask", "Go"), said("a", "First"), said("step", "ls")];
    append(&mut held, vec![line("a", 3, ItemKind::Final, "First call of two."), said("b", "Next")]);
    assert_eq!(words(&held), ["Go", "First call of two.", "ls", "Next"]);
    assert_eq!(held[1].kind, ItemKind::Final);
    // An older writing of it, read late, changes nothing.
    append(&mut held, vec![line("a", 2, ItemKind::Said, "First call")]);
    assert_eq!(words(&held), ["Go", "First call of two.", "ls", "Next"]);
    let before = held.clone();
    append(&mut held, Vec::new());
    assert_eq!(held, before);
}

#[test]
fn the_same_words_said_twice_are_two_lines_and_one_line_read_twice_is_one() {
    let mut held = tidy(vec![said("a", "Done."), said("b", "Done."), said("a", "Done.")]);
    assert_eq!(held.len(), 2);
    append(&mut held, vec![said("b", "Done."), said("c", "Done.")]);
    assert_eq!(held.iter().map(|line| line.id.as_str()).collect::<Vec<_>>(), ["a", "b", "c"]);
}

#[test]
fn an_answer_sent_back_stands_until_its_rewrite_is_whole_then_gives_it_its_place() {
    let mut held = vec![said("ask", "How much?"), said("first", "Ten."), said("check", "Shorter")];
    append(&mut held, vec![again("second", "first", true, "Te")]);
    assert_eq!(words(&held), ["How much?", "Ten.", "Shorter"], "being written: unseen");
    append(&mut held, vec![again("second", "first", false, "Ten")]);
    assert_eq!(words(&held), ["How much?", "Shorter", "Ten"]);
    // Sent back once more: the last alone; and the first, read later with an older page, gives way.
    append(&mut held, vec![again("third", "second", false, "10")]);
    assert_eq!(words(&held), ["How much?", "Shorter", "10"]);
    let mut cut = tidy(vec![said("check", "Shorter"), again("second", "first", false, "Ten")]);
    assert_eq!(prepend(&mut cut, vec![said("ask", "How much?"), said("first", "Ten.")]), 1);
    assert_eq!(words(&cut), ["How much?", "Shorter", "Ten"]);
}

#[test]
fn a_page_read_again_or_above_puts_each_line_at_its_place_whatever_the_cut() {
    let record: Vec<TranscriptItem> = (0..12).map(|at| said(&format!("l{at}"), &format!("line {at}"))).collect();
    for cut in 0..=record.len() {
        for shared in 0..=cut {
            let mut held = record[cut..].to_vec();
            let above = prepend(&mut held, record[..cut].iter().chain(&record[cut..(cut + shared).min(record.len())]).cloned().collect());
            assert_eq!((held.as_slice(), above), (record.as_slice(), if cut == record.len() { record.len() } else { cut }), "older page to {cut}, {shared} shared");
            let mut held = record[..cut].to_vec();
            append(&mut held, record[cut - shared..].to_vec());
            assert_eq!(held, record, "read on from {cut}, {shared} read again");
        }
    }
    // The newest page read again whole, his held ones starting later: what it holds above them stands above.
    let mut held = record[6..9].to_vec();
    append(&mut held, record[3..].to_vec());
    assert_eq!(held, record[3..]);
}

#[test]
fn a_page_kept_before_lines_had_names_is_read_whole() {
    let unnamed = |at: f64, text: &str| TranscriptItem { at, kind: ItemKind::Said, text: text.into(), ..Default::default() };
    assert_eq!(words(&tidy(vec![unnamed(1.0, "One"), unnamed(2.0, "Two"), unnamed(2.0, "Two")])), ["One", "Two"]);
}
