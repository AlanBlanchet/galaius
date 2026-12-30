use galaius_ui_core::api::{ItemKind, TranscriptItem};
use galaius_ui_core::stream::Update;

use super::{hour, rows, Conversation, Row};
use crate::look::Look;
use crate::node::{block, words, Node, Press, Role};
use crate::prose;

fn line(kind: ItemKind, text: &str) -> TranscriptItem {
    TranscriptItem { id: text.into(), kind, text: text.into(), ..TranscriptItem::default() }
}

#[test]
fn the_work_of_a_request_is_one_line_and_silent_ends_are_part_of_it() {
    use ItemKind::{Final, Notice, Said, Sent, Step};
    let items = [line(Sent, "ask"), line(Step, "a"), line(Said, "on the way"), line(Final, "answer"), line(Notice, "n"), line(Step, "b"), line(Final, ""), line(Notice, "m"), line(Step, "c")];
    assert_eq!(rows(&items), [Row::Mine(0), Row::Work(1, 3), Row::Answer(3), Row::Work(4, 9)]);
    assert_eq!(rows(&[]), []);
    assert_eq!(rows(&items[..1]), [Row::Mine(0)]);
    assert_eq!(rows(&items[1..2]), [Row::Work(0, 1)]);
}

#[test]
fn a_row_shows_the_same_number_until_what_it_shows_changes() {
    let mut shown = Conversation { agent: "Galaius".into(), items: vec![line(ItemKind::Final, "one"), line(ItemKind::Final, "two")], ..Conversation::default() };
    let first: Vec<u64> = shown.rows().iter().map(|row| row.mark()).collect();
    shown.items[1].text.push('!');
    let then: Vec<u64> = shown.rows().iter().map(|row| row.mark()).collect();
    assert_eq!((first[0] == then[0], first[1] == then[1]), (true, false));
}

#[test]
fn an_older_page_above_renames_and_redraws_no_row() {
    use ItemKind::{Final, Said, Sent, Step};
    let all = [line(Sent, "ask"), line(Step, "a"), line(Said, "b"), line(Step, "c"), line(Final, "answer"), line(Step, "d")];
    let rows = |items: &[TranscriptItem]| Conversation { agent: "Galaius".into(), items: items.to_vec(), ..Conversation::default() }.rows();
    let whole = rows(&all);
    for cut in 1..all.len() {
        let part = rows(&all[cut..]);
        assert_eq!(part[..], whole[whole.len() - part.len()..], "cut before line {cut}");
    }
}

/// A 64-bit server writes the number, a 32-bit browser compares it: it is written here.
#[test]
fn what_a_row_shows_has_the_same_number_on_every_computer() {
    assert_eq!(block(Look::Plain).key("k").with(words("é")).with(block(Look::Plain)).mark(), 3900907297172336881);
}

#[test]
fn an_answer_reads_as_blocks_and_html_in_it_is_words() {
    let read = prose::read("# T\n\nA **b** [c](https://x.y) [d](javascript:alert)\n\n- one\n- two\n  - deep\n\n```rust\nlet a;\n```\n\n|h|\n|-|\n|c|\n\n<script>x</script>", false);
    let roles: Vec<Role> = read.iter().filter_map(|node| match node { Node::Block(block) => Some(block.role), _ => None }).collect();
    assert_eq!(roles, [Role::Heading(2), Role::Paragraph, Role::List, Role::Code, Role::Table]);
    let Node::Block(paragraph) = &read[1] else { panic!() };
    let Node::Words(runs) = &paragraph.kids[0] else { panic!() };
    assert_eq!(runs.iter().map(|run| (run.text.as_str(), run.bold, run.link.as_deref())).collect::<Vec<_>>(), [("A ", false, None), ("b", true, None), (" ", false, None), ("c", false, Some("https://x.y")), (" d", false, None)]);
    assert!(matches!(read.last(), Some(Node::Words(runs)) if runs[0].text.contains("<script>")));
    assert!(prose::read("", false).is_empty());
}

#[test]
fn a_press_is_found_again_by_its_word() {
    for press in [Press::Work("a b".into()), Press::Again("k".into()), Press::Copy("k".into()), Press::Older, Press::Send] {
        assert_eq!(Press::of(&press.word()), Some(press));
    }
    assert_eq!(Press::of("else"), None);
}

#[test]
fn an_hour_is_his_clocks() {
    assert_eq!((hour(0.0, 60), hour(0.0, -60), hour(1_798_642_020.0, 60)), ("01:00".into(), "23:00".into(), "15:47".into()));
}

#[test]
fn his_message_is_drawn_once_and_can_be_sent_again() {
    let mut shown = Conversation { agent: "Galaius".into(), ..Conversation::default() };
    assert_eq!(shown.sends("  \n", "k0".into(), 10.0), None);
    let mine = shown.sends(" hello ", "k1".into(), 10.0).unwrap();
    assert_eq!((mine.text.as_str(), shown.rows().len()), ("hello", 1));
    let more = |id: &str, text: &str, at: f64, message: Option<&str>| Update::More { run: "r".into(), lines: vec![TranscriptItem { id: id.into(), kind: ItemKind::Sent, text: text.into(), at, message_id: message.map(Into::into), ..TranscriptItem::default() }] };
    // The same words, said earlier, are another message.
    shown.hears(more("old", "hello", 1.0, None));
    assert_eq!(shown.leaving.len(), 1);
    assert!(shown.leaves("k1", true).unwrap().failed && !shown.leaves("k1", false).unwrap().failed);
    shown.hears(more("s1", "hello", 11.0, Some("k1")));
    assert_eq!((shown.leaving.len(), shown.rows().len()), (0, 2));
}

#[test]
fn only_the_last_work_of_an_agent_at_work_goes_on() {
    use ItemKind::{Final, Step};
    let shown = Conversation { works: true, items: vec![line(Step, "a"), line(Final, "b"), line(Step, "c")], ..Conversation::default() };
    let said: Vec<bool> = shown.rows().iter().map(|row| format!("{row:?}").contains("Working")).collect();
    assert_eq!(said, [false, false, true]);
    assert!(!format!("{:?}", Conversation { works: false, ..shown }.rows()).contains("Working"));
}
