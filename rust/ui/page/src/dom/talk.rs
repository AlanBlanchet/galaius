//! The program of a conversation's page.

use galaius_screen::conversation::{Conversation, Facts, Over};
use galaius_screen::talk::Talk;
use galaius_ui_core::platform::Here;
use wasm_bindgen::prelude::*;

use super::{by_id, clock, listen, named, Page};

#[wasm_bindgen(start)]
pub fn start() {
    let Some((page, scroll)) = Page::here().zip(by_id("scroll")) else { return };
    let facts = Facts { clock: clock(), ..page.facts() };
    let talk = Talk::new(Here, page.tab(true), Conversation { facts, over: Over::of(&named()), ..Conversation::default() });
    let (pressed, typed, moved, back) = (talk.clone(), talk.clone(), talk.clone(), talk.clone());
    page.listens(move |press| pressed.pressed(press), move || typed.typed());
    listen(&scroll, "scroll", move |_| moved.moved());
    if let Some(window) = web_sys::window() {
        listen(&window, "popstate", move |_| back.stands(Over::of(&named()), true));
    }
    talk.begins(None);
}
