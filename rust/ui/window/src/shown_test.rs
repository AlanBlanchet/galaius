//! `shown`'s tests: which rows the conversation draws, and the smallest change between two versions of them.

use std::collections::HashSet;

use galaius_ui_core::api::{ItemKind, TranscriptItem};

use super::{change, identity, latest, rows, summary, Row};

fn line(kind: ItemKind, tool: Option<&str>) -> TranscriptItem {
    TranscriptItem { at: 0.0, kind, text: String::new(), tool: tool.map(str::to_owned), input: String::new() }
}

/// `s` a step, any other letter a said line.
fn stream(kinds: &str) -> Vec<TranscriptItem> {
    kinds.chars().map(|kind| line(if kind == 's' { ItemKind::Step } else { ItemKind::Said }, Some("Bash"))).collect()
}

#[test]
fn three_steps_in_a_row_are_one_row_until_opened() {
    let lines = stream("assssa");
    let closed = rows(&lines, &HashSet::new(), |at| at);
    assert_eq!(closed, [Row::Line(0), Row::Steps { first: 1, end: 5, open: false }, Row::Line(5)]);
    let open = rows(&lines, &HashSet::from([1]), |at| at);
    assert_eq!(open[1], Row::Steps { first: 1, end: 5, open: true });
    assert_eq!(&open[2..6], [Row::Line(1), Row::Line(2), Row::Line(3), Row::Line(4)]);
    // Two steps stay two rows.
    assert_eq!(rows(&stream("ssa"), &HashSet::new(), |at| at), [Row::Line(0), Row::Line(1), Row::Line(2)]);
    assert!(rows(&[], &HashSet::new(), |at| at).is_empty());
}

#[test]
fn a_turn_narrating_between_its_steps_is_one_group_up_to_its_last_step() {
    // A said line before each call: the group spans the calls and their narration, the words after the last call stay.
    let lines = stream("asasasa");
    assert_eq!(rows(&lines, &HashSet::new(), |at| at), [Row::Line(0), Row::Steps { first: 1, end: 6, open: false }, Row::Line(6)]);
    // A message of his or an answer ends it.
    let mut split = stream("sasasa");
    split[2].kind = ItemKind::Final;
    assert_eq!(rows(&split, &HashSet::new(), |at| at).len(), 6);
    // Its words: the latest narration inside it.
    let mut said = stream("sasas");
    said[3].text = "Trente-neuf appels faits".into();
    assert_eq!(latest(&said), Some("Trente-neuf appels faits"));
    assert_eq!(latest(&stream("sss")), None);
}

#[test]
fn the_change_keeps_the_rows_both_versions_start_and_end_with() {
    let ids = |lines: &[TranscriptItem], shift: usize| {
        let key = |at: usize| at + 100 - shift;
        rows(lines, &HashSet::new(), key).into_iter().map(|row| identity(row, key)).collect::<Vec<_>>()
    };
    let before = ids(&stream("asss"), 0);
    // A step arriving at the end: the group grows, the row before it is kept.
    assert_eq!(change(&before, &ids(&stream("assss"), 0)), Some((1..2, 1)));
    // A said line after it: one row added at the end.
    assert_eq!(change(&ids(&stream("assss"), 0), &ids(&stream("assssa"), 0)), Some((2..2, 1)));
    // An older page of two lines above (keys shift by 2): every old row kept, two put above.
    assert_eq!(change(&before, &ids(&stream("aaasss"), 2)), Some((0..0, 2)));
    assert_eq!(change(&before, &before), None);
    assert_eq!(change(&before, &[]), Some((0..2, 0)));
}

#[test]
fn a_groups_words_name_its_most_used_tools() {
    let steps = [line(ItemKind::Step, Some("Bash")), line(ItemKind::Said, None), line(ItemKind::Step, Some("Read")), line(ItemKind::Step, Some("Bash"))];
    assert_eq!(summary(&steps, |tool| tool.unwrap_or("?").to_owned()), (3, "Bash ×2 · Read".to_owned()));
}
