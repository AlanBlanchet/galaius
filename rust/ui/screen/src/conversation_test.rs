use galaius_ui_core::api::{ItemKind, TranscriptItem};
use galaius_ui_core::stream::Update;

use super::{hour, rows, Conversation, Crew, Facts, Joined, Over, Part, Project, Row};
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
    let mut shown = Conversation { items: vec![line(ItemKind::Final, "one"), line(ItemKind::Final, "two")], ..Conversation::default() };
    let first: Vec<u64> = shown.part(Part::Rows).iter().map(|row| row.mark()).collect();
    shown.items[1].text.push('!');
    let then: Vec<u64> = shown.part(Part::Rows).iter().map(|row| row.mark()).collect();
    assert_eq!((first[0] == then[0], first[1] == then[1]), (true, false));
}

#[test]
fn an_older_page_above_renames_and_redraws_no_row() {
    use ItemKind::{Final, Said, Sent, Step};
    let all = [line(Sent, "ask"), line(Step, "a"), line(Said, "b"), line(Step, "c"), line(Final, "answer"), line(Step, "d")];
    let rows = |items: &[TranscriptItem]| Conversation { items: items.to_vec(), ..Conversation::default() }.part(Part::Rows);
    let whole = rows(&all);
    for cut in 1..all.len() {
        let part = rows(&all[cut..]);
        assert_eq!(part[..], whole[whole.len() - part.len()..], "cut before line {cut}");
    }
}

/// A 64-bit server writes the number, a 32-bit browser compares it: it is written here.
#[test]
fn what_a_row_shows_has_the_same_number_on_every_computer() {
    assert_eq!(block(Look::Plain).key("k").with(words("é")).with(block(Look::Plain)).mark(), 5224713850616601169);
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
    let said = |text: &str| prose::read(text, false).iter().map(|node| format!("{node:?}")).collect::<String>();
    assert!(said("caf&eacute; &rarr;&#8364; &AMP; &Rarr;").contains("café →€ & ↠"));
    assert!(said("&NotANameAnyoneWrites; &amp").contains("&NotANameAnyoneWrites; &amp"), "an unknown name stays the words it is");
    assert!(said("[Été]\n\n[ÉTÉ]: https://x.y").contains("https://x.y"), "a label is found whatever its capitals");
}

#[test]
fn a_press_is_found_again_by_its_word() {
    for press in [Press::Work("a b".into()), Press::Again("k".into()), Press::Copy("k".into()), Press::Older, Press::Send, Press::Agents, Press::More, Press::Shut, Press::Reread, Press::Attach, Press::Detach("k".into()), Press::Own("k".into()), Press::See("1.2".into()), Press::Last, Press::Before, Press::Stop, Press::Speak, Press::Answer("k".into(), "a b".into())] {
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
    let mut shown = Conversation { ..Conversation::default() };
    assert_eq!(shown.sends("  \n", "k0".into(), 10.0), None);
    let mine = shown.sends(" hello ", "k1".into(), 10.0).unwrap();
    assert_eq!((mine.text.as_str(), shown.part(Part::Rows).len()), ("hello", 1));
    let more = |id: &str, text: &str, at: f64, message: Option<&str>| Update::More { run: "r".into(), lines: vec![TranscriptItem { id: id.into(), kind: ItemKind::Sent, text: text.into(), at, message_id: message.map(Into::into), ..TranscriptItem::default() }] };
    // The same words, said earlier, are another message.
    shown.hears(more("old", "hello", 1.0, None));
    assert_eq!(shown.leaving.len(), 1);
    assert!(shown.leaves("k1", true).unwrap().failed && !shown.leaves("k1", false).unwrap().failed);
    shown.hears(more("s1", "hello", 11.0, Some("k1")));
    assert_eq!((shown.leaving.len(), shown.part(Part::Rows).len()), (0, 2));
}

#[test]
fn only_the_last_work_of_an_agent_at_work_goes_on() {
    use ItemKind::{Final, Step};
    let shown = Conversation { facts: Facts { works: true, ..Facts::default() }, items: vec![line(Step, "a"), line(Final, "b"), line(Step, "c")], ..Conversation::default() };
    let said: Vec<bool> = shown.part(Part::Rows).iter().map(|row| format!("{row:?}").contains("Working")).collect();
    assert_eq!(said, [false, false, true]);
    assert!(!format!("{:?}", Conversation { facts: Facts::default(), ..shown }.part(Part::Rows)).contains("Working"));
}

#[test]
fn what_stands_over_it_is_named_in_the_address_as_the_page_before_names_it() {
    for over in [Over::Nothing, Over::Work(1_798_642_023), Over::Agents, Over::More] {
        assert_eq!(Over::of(&over.word()), over);
    }
    assert_eq!((Over::of("?w=x&work=1798642023.622"), Over::of("work=no"), Over::of("tz=a")), (Over::Work(1_798_642_023), Over::Nothing, Over::Nothing));
}

#[test]
fn the_work_of_a_request_holds_its_steps_alone_and_no_agent() {
    use ItemKind::{Final, Said, Sent, Step};
    let at = |at: f64, kind, text: &str, tool: &str| TranscriptItem { at, tool: Some(tool.into()), ..line(kind, text) };
    let items = vec![at(1.0, Sent, "first", ""), at(2.0, Step, "not his", "Bash"), at(5.0, Sent, "ask", ""), at(6.0, Step, "looks", "mcp__x__Grep"), at(7.0, Step, "calls one", "Agent"), at(8.0, Said, "on the way", ""), at(9.0, Final, "answer", ""), at(10.0, Sent, "next", "")];
    let mut shown = Conversation { items, ..Conversation::default() };
    let work = |shown: &Conversation| shown.part(Part::Rows).into_iter().filter_map(|row| row.key.filter(|key| key.starts_with("work"))).collect::<Vec<_>>();
    let key = work(&shown).pop().unwrap();
    shown.over = Over::Work(shown.asked(&key).unwrap());
    assert_eq!(shown.over, Over::Work(5));
    let keys: Vec<_> = shown.part(Part::Over).into_iter().filter_map(|block| block.key).collect();
    assert_eq!(keys, ["title", "asked", "step-looks", "step-on the way", "step-answer"]);
    // Asked before what is read: the steps read are shown, and none is a sentence, never an empty page.
    shown.over = Over::Work(99);
    assert_eq!(shown.part(Part::Over).len(), 2);
}

/// Every word pressed does something: it has a press of its own, or an address below the app's.
#[test]
fn no_press_of_any_part_is_dead_and_every_address_is_the_apps() {
    let media: Vec<galaius_ui_core::api::Media> = serde_json::from_str(r#"[{"name":"k.png","label":"a","kind":"image"},{"name":"k","label":"b.pdf","kind":"file","size":1200,"src":"https://elsewhere.example/x"}]"#).unwrap();
    let crew = serde_json::from_str(r#"[{"run_id":"r","name":"me"},{"run_id":"a\"x","name":"task","role":"maker","label":"Maker","label_fr":"Fabricant","status":"done"}]"#).unwrap();
    let facts = Facts { root: "/app".into(), today: "/app/#chat?project=p&run=r".into(), run: "r".into(), project: Some(Project { id: "p&x".into(), name: "P".into() }), at_work: 2, works: true, ..Facts::default() };
    let mut shown = Conversation { facts, crew: Crew::Read(crew), items: vec![TranscriptItem { media, ..line(ItemKind::Final, "f") }], ..Conversation::default() };
    shown.joined.push(Joined { key: "j".into(), name: "n".into(), held: None, failed: false });
    let (mut addresses, at) = (Vec::new(), shown.items[0].at as i64);
    fn names(block: &crate::node::Block, seen: &mut Vec<String>) {
        seen.extend(block.key.clone());
        block.kids.iter().for_each(|kid| if let Node::Block(kid) = kid { names(kid, seen) });
    }
    fn walk(block: &crate::node::Block, seen: &mut Vec<String>) {
        seen.extend(block.goes.clone());
        assert!(block.goes.is_none() || block.press.is_none(), "{block:?}");
        block.kids.iter().for_each(|kid| if let Node::Block(kid) = kid { walk(kid, seen) });
    }
    for over in [Over::Nothing, Over::Agents, Over::More, Over::Picture(at, 0)] {
        shown.over = over;
        for part in [Part::Head, Part::Rows, Part::Over, Part::Joined, Part::Bar, Part::Keys, Part::Mic] {
            shown.part(part).iter().for_each(|block| walk(block, &mut addresses));
        }
        let mut named = Vec::new();
        for part in [Part::Head, Part::Rows, Part::Over, Part::Joined, Part::Bar] {
            shown.part(part).iter().for_each(|block| names(block, &mut named));
        }
        names(&shown.dock(), &mut named);
        let once: std::collections::HashSet<_> = named.iter().collect();
        assert_eq!(once.len(), named.len(), "two pieces of one name, and a painter redraws the wrong one: {named:?}");
        for block in shown.part(Part::Bar) {
            assert!(block.press.is_some() || block.goes.is_some(), "{block:?}");
        }
    }
    assert!(addresses.iter().all(|address| address.starts_with("/app/") && !address.contains(['"', '<'])), "{addresses:?}");
    assert!(addresses.contains(&"/app/#chat?project=p&run=r&agent=ax".into()) && addresses.contains(&"/app/#chat?project=*&meet=1".into()), "{addresses:?}");
    assert_eq!(Over::of(&format!("?{}", Over::Picture(at, 0).word())), Over::Picture(at, 0));
    assert!(format!("{:?}", { shown.over = Over::Agents; shown.part(Part::Over) }).contains("Fabricant"));
}

#[test]
fn a_file_still_on_its_way_holds_the_message_back() {
    let mut shown = Conversation::default();
    shown.joined.push(Joined { key: "j".into(), name: "n".into(), held: None, failed: false });
    assert_eq!(shown.sends("words", "k".into(), 1.0), None);
    shown.joined[0].held = Some(serde_json::from_str(r#"{"key":"f","name":"n"}"#).unwrap());
    let mine = shown.sends("", "k".into(), 1.0).unwrap();
    assert_eq!((mine.files.len(), shown.joined.len()), (1, 0));
}
