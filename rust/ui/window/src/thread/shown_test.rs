//! `shown`'s tests: which rows the conversation draws, and the smallest change between two versions of them.

use galaius_ui_core::api::{ItemKind, TranscriptItem};

use super::{change, his_nearest, identity, planned, rows, told, within, Folds, Row};

fn line(kind: ItemKind, tool: Option<&str>) -> TranscriptItem {
    TranscriptItem { at: 0.0, kind, text: String::new(), tool: tool.map(str::to_owned), input: String::new(), message_id: None, media: Vec::new(), ..Default::default() }
}

fn drawn(lines: &[TranscriptItem], folds: &Folds) -> Vec<Row> {
    rows(lines, folds, false, |at| at)
}

/// `m` his message, `s` a step, `r` another tool's, `f` the answer, `e` a turn ended on nothing, `c` a check, `n` a notice, any
/// other letter words.
fn turns(kinds: &str) -> Vec<TranscriptItem> {
    let of = |letter| match letter {
        'm' => line(ItemKind::Sent, None),
        's' => line(ItemKind::Step, Some("Bash")),
        'r' => line(ItemKind::Step, Some("Read")),
        'f' => TranscriptItem { text: "answer".into(), ..line(ItemKind::Final, None) },
        'e' => line(ItemKind::Final, None),
        'c' => line(ItemKind::Check, None),
        'n' => line(ItemKind::Notice, None),
        _ => TranscriptItem { text: "words".into(), ..line(ItemKind::Said, None) },
    };
    kinds.chars().map(of).collect()
}

#[test]
fn the_work_under_his_newest_message_is_open_and_his_next_one_folds_it() {
    let one = turns("massrsf");
    let open = [Row::Line(0), Row::Work { first: 1, end: 6, open: true }, Row::Line(1), Row::Steps { first: 2, end: 4 }, Row::Steps { first: 4, end: 5 }, Row::Steps { first: 5, end: 6 }, Row::Line(6)];
    assert_eq!(drawn(&one, &Folds::new()), open);
    // Asked again: the one above is one row, the one under it open.
    let two = turns("massrsfmsa");
    assert_eq!(drawn(&two, &Folds::new()), [Row::Line(0), Row::Work { first: 1, end: 6, open: false }, Row::Line(6), Row::Line(7), Row::Work { first: 8, end: 9, open: true }, Row::Steps { first: 8, end: 9 }, Row::Line(9)]);
    assert_eq!((0..open.len()).filter(|at| within(&open, *at)).collect::<Vec<_>>(), [2, 3, 4, 5]);
    // A press says otherwise, for either.
    assert_eq!(drawn(&two, &Folds::from([(1, true), (8, false)])).len(), 10);
    assert_eq!(drawn(&one, &Folds::from([(1, false)])).len(), 3);
}

#[test]
fn a_turn_without_a_step_has_no_work_and_empty_words_no_row() {
    assert_eq!(drawn(&turns("maaf"), &Folds::new()), [Row::Line(0), Row::Line(1), Row::Line(2), Row::Line(3)]);
    assert!(drawn(&[], &Folds::new()).is_empty());
    let mut empty = turns("msas");
    empty[2].text = "  ".into();
    assert_eq!(drawn(&empty, &Folds::new())[2..], [Row::Steps { first: 1, end: 2 }, Row::Steps { first: 3, end: 4 }]);
}

#[test]
fn a_turn_that_said_nothing_and_a_check_are_no_row_of_their_own() {
    // Two turns without a word are one work; a notice stands between two works, and only the newest is open.
    assert_eq!(drawn(&turns("msesef"), &Folds::from([(1, false)])), [Row::Line(0), Row::Work { first: 1, end: 4, open: false }, Row::Line(5)]);
    assert_eq!(drawn(&turns("msfnse"), &Folds::new()), [Row::Line(0), Row::Work { first: 1, end: 2, open: false }, Row::Line(2), Row::Line(3), Row::Work { first: 4, end: 5, open: true }, Row::Steps { first: 4, end: 5 }]);
    // Answered, sent back, words added: both stand (an answer given again replaces the first before it is drawn, `merge`).
    assert_eq!(drawn(&turns("msfcf"), &Folds::from([(1, false)])), [Row::Line(0), Row::Work { first: 1, end: 2, open: false }, Row::Line(2), Row::Line(4)]);
    assert_eq!(drawn(&turns("mfcf"), &Folds::new()), [Row::Line(0), Row::Line(1), Row::Line(3)]);
    // Nothing said after the check: the answer stays.
    assert_eq!(drawn(&turns("mfc"), &Folds::new())[..2], [Row::Line(0), Row::Line(1)]);
}

#[test]
fn what_a_step_prints_has_its_room_under_the_work_going_on() {
    let last = |kinds: &str, folds: &Folds| rows(&turns(kinds), folds, true, |at| at).pop();
    assert_eq!(last("msa", &Folds::new()), Some(Row::Output { end: 3 }));
    // Answered, folded, or nothing done yet: none.
    assert_eq!(last("msf", &Folds::new()), Some(Row::Line(2)));
    assert_eq!(last("ms", &Folds::from([(1, false)])), Some(Row::Work { first: 1, end: 2, open: false }));
    assert_eq!(last("msfm", &Folds::new()), Some(Row::Line(3)));
}

#[test]
fn the_change_keeps_the_rows_both_versions_start_and_end_with() {
    let ids = |lines: &[TranscriptItem], shift: usize| {
        let key = |at: usize| at + 100 - shift;
        rows(lines, &Folds::new(), false, key).into_iter().map(|row| identity(row, key)).collect::<Vec<_>>()
    };
    let before = ids(&turns("mfms"), 0);
    // A step arriving at the end: its work's head and its own row change, the rows before them are kept.
    assert_eq!(change(&before, &ids(&turns("mfmss"), 0)), Some((3..5, 2)));
    // Words after it: one row added at the end.
    assert_eq!(change(&before, &ids(&turns("mfmsa"), 0)), Some((5..5, 1)));
    // An older page of two lines above (keys shift by 2): every old row kept, two put above.
    assert_eq!(change(&before, &ids(&turns("mfmfms"), 2)), Some((0..0, 2)));
    assert_eq!(change(&before, &before), None);
    assert_eq!(change(&before, &[]), Some((0..5, 0)));
}

#[test]
fn what_is_planned_stands_for_the_head_of_the_newest_work_and_all_after_it_is_its() {
    let lines = turns("msfmsa");
    let mut shown = drawn(&lines, &Folds::new());
    planned(&mut shown, &lines);
    assert_eq!(shown, [Row::Line(0), Row::Work { first: 1, end: 2, open: false }, Row::Line(2), Row::Line(3), Row::Plan { first: 4, end: 5, open: true }, Row::Steps { first: 4, end: 5 }, Row::Line(5)]);
    assert!(within(&shown, 6) && !within(&shown, 2));
    // No step under it yet, and a conversation with no message of his.
    let lines = turns("msfm");
    let mut shown = drawn(&lines, &Folds::new());
    planned(&mut shown, &lines);
    assert_eq!(shown.last(), Some(&Row::Plan { first: 4, end: 4, open: true }));
    let mut none = Vec::new();
    planned(&mut none, &[]);
    assert_eq!(none, [Row::Plan { first: 0, end: 0, open: true }]);
}

#[test]
fn a_news_stands_where_it_was_told_and_never_inside_a_work() {
    let mut lines = turns("mssfm");
    lines.iter_mut().enumerate().for_each(|(at, line)| line.at = at as f64);
    // Told during the work, after everything, and before the first line.
    let news = [(9, -1.0), (7, 1.5), (8, 9.0)];
    let with = |whole| {
        let mut shown = drawn(&lines, &Folds::from([(1, true)]));
        told(&mut shown, &lines, &news, whole);
        shown
    };
    let work = [Row::Line(0), Row::Work { first: 1, end: 3, open: true }, Row::Steps { first: 1, end: 3 }, Row::Told { before: 3, key: 7 }, Row::Line(3), Row::Line(4), Row::Told { before: 5, key: 8 }];
    assert_eq!(with(false), work);
    assert_eq!(with(true), [&[Row::Told { before: 0, key: 9 }], &work[..]].concat());
}

#[test]
fn his_messages_are_gone_through_one_by_one() {
    let lines = turns("msfmsf");
    let rows = drawn(&lines, &Folds::new());
    let last = rows.iter().rposition(|row| *row == Row::Line(3));
    assert_eq!((his_nearest(&rows, &lines, rows.len(), false), his_nearest(&rows, &lines, last.unwrap(), false), his_nearest(&rows, &lines, 0, false)), (last, Some(0), None));
    assert_eq!((his_nearest(&rows, &lines, 0, true), his_nearest(&rows, &lines, last.unwrap(), true), his_nearest(&[], &[], 0, true)), (last, None, None));
}
