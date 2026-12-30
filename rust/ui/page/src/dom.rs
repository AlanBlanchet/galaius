//! The page taken over in the browser: what the server drew is kept, only a row that shows something else is drawn again.
//! What the screen does is its own (`galaius_screen::talk`); here is only what a browser does for any of them.

use std::time::Duration;

use futures_util::FutureExt as _;
use galaius_screen::conversation::Conversation;
use galaius_screen::node::{Block, Press};
use galaius_screen::talk::{Place, Talk};
use galaius_ui_core::platform::{Clock, Here, Pending};
use wasm_bindgen::prelude::*;
use wasm_bindgen_futures::{spawn_local, JsFuture};
use web_sys::{Document, Element, Event, HtmlTextAreaElement, KeyboardEvent, Storage};

/// This near its first row (px), it is near its top.
const AHEAD: i32 = 2400;
/// Nearer its end than this (px), he reads the end.
const END: i32 = 24;

fn document() -> Option<Document> {
    web_sys::window()?.document()
}

fn by_id(id: &str) -> Option<Element> {
    document()?.get_element_by_id(id)
}

fn field() -> Option<HtmlTextAreaElement> {
    document()?.query_selector("textarea").ok().flatten()?.dyn_into().ok()
}

fn storage() -> Option<Storage> {
    web_sys::window()?.local_storage().ok().flatten()
}

/// The browser's clock.
#[derive(Clone)]
struct Timer;

impl Clock for Timer {
    fn rest(&self, time: Duration) -> Pending<()> {
        let rung = js_sys::Promise::new(&mut |ring, _| {
            let _ = web_sys::window().map(|window| window.set_timeout_with_callback_and_timeout_and_arguments_0(&ring, time.as_millis() as i32));
        });
        async move { drop(JsFuture::from(rung).await) }.boxed_local()
    }
}

/// The rows of the page made those described, in their order: one that shows the same is not touched, so what he selected
/// and the focus stay.
fn settle(held: &Element, rows: &[Block]) {
    let mut next = held.first_element_child();
    for row in rows {
        let key = row.key.as_deref().unwrap_or_default();
        // A row gone: those between the last one settled and this one.
        while let Some(old) = next.clone().filter(|old| old.id() != key && !rows.iter().any(|one| one.key.as_deref() == Some(&old.id()))) {
            next = old.next_element_sibling();
            old.remove();
        }
        match next.clone().filter(|old| old.id() == key) {
            Some(old) => {
                next = old.next_element_sibling();
                if old.get_attribute("data-v").as_deref() != Some(&crate::html::shown(row)) {
                    old.set_outer_html(&crate::html::rows(std::slice::from_ref(row)));
                }
            }
            None => {
                let new = crate::html::rows(std::slice::from_ref(row));
                let _ = match &next {
                    Some(before) => before.insert_adjacent_html("beforebegin", &new),
                    None => held.insert_adjacent_html("beforeend", &new),
                };
            }
        }
    }
    while let Some(old) = next {
        next = old.next_element_sibling();
        old.remove();
    }
}

struct Tab;

impl Place for Tab {
    type Clock = Timer;

    fn clock(&self) -> Timer {
        Timer
    }

    fn now(&self) -> f64 {
        js_sys::Date::now() / 1000.0
    }

    fn runs(&self, work: Pending<()>) {
        spawn_local(work);
    }

    /// The scroll is counted from its end, so it stays at its end, and older rows above move nothing; above its end, what is
    /// under his eyes is held against what comes below.
    fn draws(&self, rows: &[Block]) {
        let Some((held, scroll)) = by_id("rows").zip(by_id("scroll")) else { return };
        let top = scroll.get_bounding_client_rect().top();
        let read = (scroll.scroll_top() < -END).then(|| (0..held.children().length()).filter_map(|at| held.children().item(at)).find(|row| row.get_bounding_client_rect().bottom() > top)).flatten();
        let (key, stood) = read.map(|row| (row.id(), row.get_bounding_client_rect().top())).unwrap_or_default();
        settle(&held, rows);
        if let Some(row) = by_id(&key) {
            let moved = row.get_bounding_client_rect().top() - stood;
            if moved.abs() >= 1.0 {
                scroll.set_scroll_top(scroll.scroll_top() + moved.round() as i32);
            }
        }
    }

    /// It opens at its end: what is above has a negative place.
    fn near_top(&self) -> bool {
        by_id("scroll").is_some_and(|scroll| scroll.scroll_height() - scroll.client_height() + scroll.scroll_top() < AHEAD)
    }

    fn to_end(&self) {
        let _ = by_id("scroll").map(|scroll| scroll.set_scroll_top(0));
    }

    fn copies(&self, words: &str) {
        let _ = web_sys::window().map(|window| window.navigator().clipboard().write_text(words));
    }

    fn written(&self) -> String {
        field().map(|field| field.value()).unwrap_or_default()
    }

    fn writes(&self, words: &str) {
        let _ = field().map(|field| field.set_value(words));
    }

    fn kept(&self, name: &str) -> Option<String> {
        storage()?.get_item(name).ok().flatten()
    }

    fn keeps(&self, name: &str, words: Option<&str>) {
        let _ = storage().map(|kept| match words {
            Some(words) => kept.set_item(name, words),
            None => kept.remove_item(name),
        });
    }
}

fn listen(on: &Element, what: &str, heard: impl Fn(Event) + 'static) {
    let heard = Closure::<dyn Fn(Event)>::new(heard);
    let _ = on.add_event_listener_with_callback(what, heard.as_ref().unchecked_ref());
    // It listens as long as the page lives.
    heard.forget();
}

#[wasm_bindgen(start)]
pub fn start() {
    let Some((screen, scroll)) = by_id("screen").zip(by_id("scroll")) else { return };
    let fact = |name: &str| screen.get_attribute(name).unwrap_or_default();
    let shown = Conversation { title: fact("data-title"), agent: fact("data-agent"), clock: fact("data-clock").parse().unwrap_or_default(), works: fact("data-works") == "true", ..Conversation::default() };
    let talk = Talk::new(Here, Tab, fact("data-workspace"), fact("data-run"), shown);
    let pressed = talk.clone();
    listen(&screen, "click", move |event| {
        let word = event.target().and_then(|on| on.dyn_into::<Element>().ok()).and_then(|on| on.closest("[data-p]").ok().flatten()).and_then(|on| on.get_attribute("data-p"));
        if let Some(press) = word.as_deref().and_then(Press::of) {
            pressed.pressed(&press);
        }
    });
    let moved = talk.clone();
    listen(&scroll, "scroll", move |_| moved.moved());
    if let Some(field) = field() {
        let (typed, sent) = (talk.clone(), talk.clone());
        listen(&field, "input", move |_| typed.typed());
        // Enter sends, Shift and Enter makes a line; Enter while a letter is being composed is that letter's.
        listen(&field, "keydown", move |event| {
            let Some(key) = event.dyn_ref::<KeyboardEvent>().filter(|key| key.key() == "Enter" && !key.shift_key() && !key.is_composing()) else { return };
            key.prevent_default();
            sent.pressed(&Press::Send);
        });
    }
    talk.begins();
}
