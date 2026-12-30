use galaius_screen::conversation::Conversation;
use galaius_screen::look::Look;
use galaius_screen::node::{block, words, Press};
use galaius_ui_core::api::{ItemKind, TranscriptItem};

use super::{rows, shown, write_block};
use crate::sheet::{css, page, Facts, Files};

fn said(kind: ItemKind, id: &str, text: &str) -> TranscriptItem {
    TranscriptItem { id: id.into(), kind, text: text.into(), ..TranscriptItem::default() }
}

#[test]
fn nothing_written_by_a_person_or_an_agent_becomes_an_element() {
    let bad = "<img src=x onerror=alert(1)> [a](https://x.y/\"onclick=\"z) `</span><script>`";
    let shown = Conversation { title: bad.into(), agent: bad.into(), items: vec![said(ItemKind::Sent, "\"><script>", bad), said(ItemKind::Final, "f", bad)], ..Conversation::default() };
    let whole = page(&shown, &Facts { run: "\"><script>".into(), ..Facts::default() }, &Files::default());
    assert!(!whole.contains("<img") && !whole.contains("<script") && !whole.contains("\"onclick=\""), "{whole}");
}

#[test]
fn a_press_is_a_key_and_a_row_carries_its_mark() {
    let row = block(Look::Row).key("k").with(block(Look::Work).press(Press::Work("k".into())).with(words("a & b")));
    let written = rows(std::slice::from_ref(&row));
    assert_eq!(written, format!("<div class=l{} id=\"k\" data-v=\"{}\"><button class=l{} data-p=\"work k\"><span>a &amp; b</span></button></div>", Look::Row as usize, shown(&row), Look::Work as usize));
    let mut bare = String::new();
    write_block(&mut bare, &block(Look::Plain), false);
    assert_eq!(bare, "<div></div>");
}

#[test]
fn every_look_is_in_the_style_sheet_once_per_width() {
    let sheet = css();
    for look in Look::ALL.iter().filter(|look| **look != Look::Plain) {
        assert!(sheet.contains(&format!(".l{}{{", *look as usize)), "{look:?}");
    }
    assert_eq!(sheet.matches('{').count(), sheet.matches('}').count());
}
