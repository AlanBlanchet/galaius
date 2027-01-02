use galaius_ui_core::api::{ItemKind, Media, MediaKind, Stage, TranscriptItem};
use galaius_ui_core::stream::Update;

use super::{hour, rows, Conversation, Crew, Facts, Joined, Over, Part, Project, Row};
use crate::look::Look;
use crate::node::{block, words, Block, Node, Press, Role};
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
    assert_eq!(block(Look::Plain).key("k").with(words("é")).with(block(Look::Plain)).mark(), 17258606242092967761);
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
    for press in [Press::Work("a b".into()), Press::Again("k".into()), Press::Copy("k".into()), Press::Older, Press::Send, Press::Agents, Press::More, Press::Shut, Press::Reread, Press::Attach, Press::Detach("k".into()), Press::Own("k".into()), Press::See("1.2".into()), Press::Last, Press::Before, Press::Stop, Press::Speak, Press::StopAll, Press::GoOn, Press::Retract("k".into()), Press::Line("1.2".into()), Press::Code("0 a b".into()), Press::Answer("k".into(), "a b".into())] {
        assert_eq!(Press::of(&press.word()), Some(press));
    }
    assert_eq!(Press::of("else"), None);
}

/// Every word shown by `blocks`.
fn said(blocks: &[Block]) -> String {
    format!("{blocks:?}")
}

#[test]
fn an_error_is_how_a_turn_ended_or_part_of_the_work_it_went_on_with() {
    use ItemKind::{Error, Final, Notice, Sent, Step};
    let ended = [line(Sent, "ask"), line(Step, "a"), line(Error, "boom"), line(Sent, "again")];
    assert_eq!(rows(&ended), [Row::Mine(0), Row::Work(1, 2), Row::Failed(2), Row::Mine(3)]);
    assert_eq!(rows(&ended[..3]), rows(&ended)[..3]);
    let went_on = [line(Sent, "ask"), line(Error, "boom"), line(Notice, "resumed"), line(Final, "answer")];
    assert_eq!(rows(&went_on), [Row::Mine(0), Row::Work(1, 3), Row::Answer(3)]);
    // The same error told twice is said once, and its silent end hides nothing.
    assert_eq!(rows(&[line(Error, "boom"), line(Error, "boom"), line(Final, "")]), [Row::Work(0, 1), Row::Failed(1)]);
}

#[test]
fn a_conversation_that_stopped_goes_on_by_a_press_only_where_it_can() {
    use ItemKind::{Error, Final, Sent};
    let shown = |items: Vec<TranscriptItem>, facts: Facts| Conversation { items, facts, ..Conversation::default() };
    let key = |shown: &Conversation| shown.part(Part::Rows).last().and_then(|row| row.key.clone()).is_some_and(|key| key == "end");
    let boom = || vec![line(Sent, "ask"), line(Error, "request timed out")];
    assert!(key(&shown(boom(), Facts::default())));
    assert!(key(&shown(vec![line(Sent, "ask")], Facts { cut: true, ..Facts::default() })));
    for facts in [Facts { works: true, ..Facts::default() }, Facts { read_only: true, ..Facts::default() }, Facts { run: "session:x".into(), ..Facts::default() }] {
        assert!(!key(&shown(boom(), facts)));
    }
    assert!(!key(&shown(vec![line(Error, "Prompt is too long")], Facts::default())));
    assert!(!key(&shown(vec![line(Error, "boom"), line(Final, "answer")], Facts::default())));
}

#[test]
fn a_code_and_a_quote_are_copied_as_they_were_written() {
    let text = "Run\n\n```sh\na  b\u{a0}c\n  d\n```\n\n- in a list:\n\n  > Hello **you**,\n  >\n  > bye\n\n    code";
    let mut item = line(ItemKind::Final, "x");
    (item.id, item.text) = ("row 1".into(), text.into());
    let mut shown = Conversation { items: vec![item], ..Conversation::default() };
    let copied = |shown: &Conversation, key: &str| shown.words(&Press::Code(key.into()));
    assert_eq!((copied(&shown, "0 row 1").as_deref(), copied(&shown, "1 row 1").as_deref()), (Some("a  b c\n  d"), Some("Hello you,\n\nbye")));
    assert_eq!((copied(&shown, "9 row 1"), copied(&shown, "0 row 2"), copied(&shown, "row")), (None, None, None));
    // Its key says it did, and no other one.
    let plain = said(&shown.part(Part::Rows));
    assert!(plain.contains("Code(\"0 row 1\")") && plain.contains("Code(\"1 row 1\")") && !plain.contains("Sign(Done"));
    shown.copied = Some(Press::Code("1 row 1".into()));
    assert_eq!(said(&shown.part(Part::Rows)).matches("Sign(Done").count(), 1);
}

#[test]
fn what_is_written_under_him_is_said_and_everything_stops_only_once_asked() {
    let more = |id: &str| Update::More { run: "r".into(), messages: Vec::new(), lines: vec![TranscriptItem { id: id.into(), text: id.into(), kind: ItemKind::Final, ..TranscriptItem::default() }] };
    let mut shown = Conversation { items: vec![line(ItemKind::Final, "one")], ..Conversation::default() };
    shown.hears(more("two"));
    assert!(!shown.new_below, "he reads the end");
    shown.far = true;
    shown.hears(Update::More { run: "r".into(), messages: Vec::new(), lines: Vec::new() });
    assert!(!shown.new_below);
    shown.hears(more("three"));
    assert!(shown.new_below && said(&shown.part(Part::Keys)).contains("BoxKeyNew"));
    shown.stopping = Some(3);
    let asked = said(&shown.part(Part::Joined));
    assert!(asked.contains("StopAll") && asked.contains("3 agents"));
}

#[test]
fn a_message_says_where_it_stands_until_his_agent_has_it() {
    let stage = |id: &str, state: &str, waits: &str| Stage { id: id.into(), state: state.into(), waits: Some(waits.into()), text: Some(format!("words of {id}")), at: 50.0, action: Some("send".into()), ..Stage::default() };
    let more = |messages: Vec<Stage>, lines: Vec<TranscriptItem>| Update::More { run: "r".into(), lines, messages };
    let mut shown = Conversation::default();
    shown.sends("words of a", "a".into(), 50.0);
    let says = |shown: &Conversation, words: &str| said(&shown.part(Part::Rows)).contains(words);
    assert!(says(&shown, "Envoi") && !says(&shown, "Retract"));
    // One sent elsewhere is there too, once; what else was asked of the run is no message.
    shown.hears(more(vec![stage("a", "queued", "full"), stage("b", "queued", "offline"), Stage { action: Some("stop".into()), ..stage("c", "queued", "") }], vec![]));
    assert_eq!(shown.part(Part::Rows).len(), 2);
    assert!(says(&shown, "occupé") && says(&shown, "rallumé") && says(&shown, "Retract(\"b\")"));
    shown.hears(more(vec![stage("b", "received", ""), stage("a", "withdrawn", "")], vec![]));
    assert!(says(&shown, "pas encore lu") && says(&shown, "Retiré") && !says(&shown, "Retract(\"a\")"));
    // Read, it is a line of its record.
    shown.hears(more(vec![stage("b", "read", "")], vec![TranscriptItem { id: "l".into(), kind: ItemKind::Sent, at: 51.0, text: "words of b".into(), message_id: Some("b".into()), ..TranscriptItem::default() }]));
    assert_eq!(shown.part(Part::Rows).iter().map(|row| row.key.clone().unwrap_or_default()).collect::<Vec<_>>(), ["a", "l"], "one taken back stays where he wrote it");
    // It hides nothing of what he can do next.
    shown.hears(more(vec![], vec![TranscriptItem { id: "z".into(), kind: ItemKind::Error, at: 52.0, text: "request timed out".into(), ..TranscriptItem::default() }]));
    assert!(says(&shown, "GoOn"));
    // One the server let go of leaves again as another; one it never answered, as the same.
    shown.hears(more(vec![stage("d", "failed", "")], vec![]));
    assert!(!says(&shown, "Again(\"d\")"), "an old one is not brought back");
    shown.stands(Stage { at: 60.0, ..stage("e", "failed", "") });
    assert_eq!(shown.again("e", "f".into()).map(|mine| (mine.key, mine.text)), Some(("f".into(), "words of e".into())));
    shown.leaves("f", true);
    assert_eq!(shown.again("f", "g".into()).map(|mine| mine.key), Some("f".into()));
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
    let more = |id: &str, text: &str, at: f64, message: Option<&str>| Update::More { run: "r".into(), messages: Vec::new(), lines: vec![TranscriptItem { id: id.into(), kind: ItemKind::Sent, text: text.into(), at, message_id: message.map(Into::into), ..TranscriptItem::default() }] };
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
    let items = vec![at(1.0, Sent, "first", ""), at(2.0, Step, "not his", "Bash"), at(5.1, Final, "said in the second he asks in", ""), at(5.4, Sent, "ask", ""), at(6.0, Step, "looks", "mcp__x__Grep"), at(7.0, Step, "calls one", "Agent"), at(8.0, Said, "on the way", ""), at(9.0, Final, "answer", ""), at(10.0, Sent, "next", "")];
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

#[test]
fn what_was_made_stands_under_its_answer_once_over_and_a_picture_under_its_step() {
    let media = |kind: MediaKind, label: &str| Media { name: format!("n{}", label.len()), label: label.into(), kind, src: String::new(), size: None };
    let at = |kind: ItemKind, id: &str, at: f64, media: Vec<Media>| TranscriptItem { id: id.into(), kind, at, text: id.into(), tool: Some("Bash".into()), media, ..TranscriptItem::default() };
    let mut shown = Conversation {
        items: vec![
            at(ItemKind::Sent, "m1", 1.0, vec![]),
            at(ItemKind::Step, "s1", 2.0, vec![media(MediaKind::File, "a.pdf"), media(MediaKind::Image, "one")]),
            at(ItemKind::Step, "s2", 2.4, vec![media(MediaKind::Image, "two"), media(MediaKind::File, "a.pdf")]),
            at(ItemKind::Final, "f1", 3.0, vec![]),
            at(ItemKind::Sent, "m2", 4.0, vec![]),
            at(ItemKind::Step, "s3", 5.0, vec![media(MediaKind::File, "b.pdf")]),
        ],
        ..Conversation::default()
    };
    let keys = |shown: &Conversation, part: Part| shown.part(part).iter().filter_map(|row| row.key.clone()).collect::<Vec<_>>();
    let rows = keys(&shown, Part::Rows);
    let place = |id: &str| rows.iter().position(|key| key == id);
    assert!(place("f1") < place("made-m1") && place("made-m1") < place("m2") && place("made-m2").is_some(), "{rows:?}");
    assert_eq!(said(&shown.part(Part::Rows)).matches("a.pdf").count(), 1, "one written twice is one file");
    shown.facts.works = true;
    assert!(!keys(&shown, Part::Rows).contains(&"made-m2".to_owned()), "not while it is being made");
    // Each picture has a place of its own, even two of one second.
    shown.over = Over::Work(1);
    assert_eq!(keys(&shown, Part::Over).iter().filter(|key| key.starts_with("shows-")).count(), 2);
    let work = said(&shown.part(Part::Over));
    assert!(work.contains("See(\"2.1\")") && work.contains("See(\"2.2\")"));
    shown.over = Over::Picture(2, 2);
    assert!(said(&shown.part(Part::Over)).contains("two"));
}
