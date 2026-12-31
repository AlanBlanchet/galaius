use galaius_screen::conversation::{Conversation, Facts, Project};
use galaius_screen::look::Look;
use galaius_screen::node::{block, words, Press};
use galaius_ui_core::api::{ItemKind, TranscriptItem};

use super::{rows, shown, write_block};
use crate::sheet::{css, page, Answer, Drawn, Files};

fn said(kind: ItemKind, id: &str, text: &str) -> TranscriptItem {
    TranscriptItem { id: id.into(), kind, text: text.into(), ..TranscriptItem::default() }
}

#[test]
fn nothing_written_by_a_person_or_an_agent_becomes_an_element() {
    let bad = "<img src=x onerror=alert(1)> [a](https://x.y/\"onclick=\"z) `</span><script>`";
    let facts = Facts { title: bad.into(), run: "\"><script>".into(), today: bad.into(), root: bad.into(), project: Some(Project { id: bad.into(), name: bad.into() }), ..Facts::default() };
    let shown = Conversation { facts, items: vec![said(ItemKind::Sent, "\"><script>", bad), said(ItemKind::Final, "f", bad)], ..Conversation::default() };
    let facts = &shown.facts;
    let drawn = Drawn { english: false, root: &facts.root, today: &facts.today, title: &facts.title, facts: serde_json::to_string(facts).unwrap(), rows: Look::Rows, up: true, still: false, part: &|part| shown.part(part), dock: Some(shown.dock()) };
    let whole = page(&drawn, &Files { script: bad.into(), letters: bad.into(), ..Files::default() }, &Answer { nonce: "n\"".into(), keep: bad.into() });
    // The page's own two scripts, each with its proof, and nothing else that runs.
    assert_eq!((whole.matches("<script").count(), whole.matches("<script nonce=\"n&quot;\"").count()), (2, 2), "{whole}");
    assert!(!whole.contains("<img") && !whole.contains("\"onclick=\"") && !whole.contains(" style=") && !whole.contains(" onerror=a\""), "{whole}");
}

#[test]
fn a_press_is_a_key_and_a_row_carries_its_mark() {
    let row = block(Look::Row).key("k").with(block(Look::Work).press(Press::Work("k".into())).with(words("a & b")));
    let written = rows(std::slice::from_ref(&row));
    assert_eq!(written, format!("<div class=l{} id=\"r-k\" data-v=\"{}\"><button class=l{} data-p=\"work k\"><span>a &amp; b</span></button></div>", Look::Row as usize, shown(&row), Look::Work as usize));
    let mut bare = String::new();
    write_block(&mut bare, &block(Look::Plain), false);
    assert_eq!(bare, "<div></div>");
}

#[test]
fn every_look_is_in_the_style_sheet_once_per_width() {
    let sheet = css();
    assert!(sheet.contains(":root[data-theme=dark]{color-scheme:dark;--c0:#171024;"));
    for look in Look::ALL.iter().filter(|look| **look != Look::Plain) {
        assert!(sheet.contains(&format!(".l{}{{", *look as usize)), "{look:?}");
    }
    assert_eq!(sheet.matches('{').count(), sheet.matches('}').count());
}

#[test]
fn what_is_named_one_by_one_is_marked_one_by_one() {
    let lane = block(Look::Lane).key("lane").with(block(Look::LaneHead).key("head").with(words("Done"))).with(block(Look::LaneCards).key("cards").with(block(Look::Card).key("a").with(words("one"))));
    let bare = block(Look::Lane).key("bare").with(block(Look::LaneHead).key("head").with(words("Done"))).with(words("loose"));
    assert_eq!((rows([&lane]).matches("data-v").count(), rows([&bare]).matches("data-v").count()), (4, 1));
}
