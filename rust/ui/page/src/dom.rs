//! The page taken over in the browser: what the server drew is kept, only a row that shows something else is drawn again.
//! What the screen does is its own (`galaius_screen::talk`); here is only what a browser does for any of them.

use std::time::Duration;

use futures_util::FutureExt as _;
use galaius_screen::conversation::{Conversation, Facts, Over, Part};
use galaius_screen::node::{Block, Press};
use galaius_screen::talk::{Place, Talk};
use galaius_ui_core::platform::{Clock, Here, Pending, KEPT_PAGES};
use wasm_bindgen::prelude::*;
use wasm_bindgen_futures::{spawn_local, JsFuture};
use web_sys::{Document, Element, Event, HtmlElement, HtmlInputElement, HtmlTextAreaElement, KeyboardEvent, Storage};

/// This near its first row (px), it is near its top.
const AHEAD: i32 = 2400;
/// Nearer its end than this (px), he reads the end.
const END: i32 = 24;
/// The room left over a row brought to the top (px).
const LEAD: f64 = 8.0;

fn document() -> Option<Document> {
    web_sys::window()?.document()
}

#[wasm_bindgen]
extern "C" {
    /// The microphone, as `foot.js` holds it: a WAV once `ends` is said.
    #[wasm_bindgen(js_namespace = voice, catch)]
    async fn starts() -> Result<JsValue, JsValue>;
    #[wasm_bindgen(js_namespace = voice)]
    fn ends();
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
/// and the focus stay. The names of those drawn anew.
fn settle(held: &Element, rows: &[Block]) -> Vec<String> {
    let mut anew = Vec::new();
    let mut next = held.first_element_child();
    let names: Vec<String> = rows.iter().map(|row| row.key.as_deref().map(crate::html::id).unwrap_or_default()).collect();
    for (row, name) in rows.iter().zip(&names) {
        // A row gone: those between the last one settled and this one.
        while let Some(old) = next.clone().filter(|old| old.id() != *name && !names.contains(&old.id())) {
            next = old.next_element_sibling();
            old.remove();
        }
        match next.clone().filter(|old| old.id() == *name) {
            Some(old) => {
                next = old.next_element_sibling();
                if old.get_attribute("data-v").as_deref() != Some(&crate::html::shown(row)) {
                    anew.push(name.clone());
                    // The key he is on stays the one he is on.
                    let on = document().and_then(|page| page.active_element()).filter(|on| old.contains(Some(on))).and_then(|on| on.get_attribute("data-p"));
                    old.set_outer_html(&crate::html::rows(std::slice::from_ref(row)));
                    if let Some(keys) = on.as_ref().and_then(|_| by_id(name)?.query_selector_all("[data-p]").ok()) {
                        let same = (0..keys.length()).filter_map(|at| keys.item(at)?.dyn_into::<HtmlElement>().ok()).find(|key| key.get_attribute("data-p") == on);
                        let _ = same.map(|key| key.focus());
                    }
                }
            }
            None => {
                anew.push(name.clone());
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
    anew
}

/// The height of each row of `names`, out of sight or not, said where the browser would guess it: it would move what he reads
/// once it found out.
fn measure(names: &[String]) {
    let rows: Vec<HtmlElement> = names.iter().filter_map(|name| by_id(name)?.dyn_into().ok()).collect();
    let say = |row: &HtmlElement, name: &str, value: &str| drop(row.style().set_property(name, value));
    rows.iter().for_each(|row| say(row, "content-visibility", "visible"));
    // What is guessed is the height inside its own margins.
    let inside = |row: &HtmlElement| {
        let style = web_sys::window().and_then(|window| window.get_computed_style(row).ok().flatten());
        let margin = |side: &str| style.as_ref().and_then(|style| style.get_property_value(side).ok()).and_then(|said| said.split(['.', 'p']).next()?.parse::<i32>().ok()).map_or(0.0, f64::from);
        row.get_bounding_client_rect().height() - margin("padding-top") - margin("padding-bottom")
    };
    let high: Vec<i32> = rows.iter().map(|row| (inside(row) * 100.0).round() as i32).collect();
    for (row, high) in rows.iter().zip(high) {
        say(row, "contain-intrinsic-size", &format!("auto {}.{:02}px", high / 100, high % 100));
        say(row, "content-visibility", "");
    }
}

/// The page as it stands: whose sign-in it is of, and its conversation on the page before this one.
struct Tab {
    keep: String,
    today: String,
}

impl Tab {
    /// Older rows above move nothing; above the end of the conversation, what is under his eyes is held against what comes below.
    fn settles_rows(held: &Element, blocks: &[Block]) {
        let Some(scroll) = by_id("scroll") else { return };
        let top = scroll.get_bounding_client_rect().top();
        let read = (scroll.scroll_top() < -END).then(|| (0..held.children().length()).filter_map(|at| held.children().item(at)).find(|row| row.get_bounding_client_rect().bottom() > top)).flatten();
        let (name, stood) = read.map(|row| (row.id(), row.get_bounding_client_rect().top())).unwrap_or_default();
        let anew = settle(held, blocks);
        if !name.is_empty() {
            measure(&anew);
        }
        if let Some(row) = Some(name).filter(|name| !name.is_empty()).and_then(|name| by_id(&name)) {
            let moved = row.get_bounding_client_rect().top() - stood;
            if moved.abs() >= 1.0 {
                scroll.set_scroll_top(scroll.scroll_top() + moved.round() as i32);
            }
        }
    }

    /// `name` as this sign-in keeps it here; None: it keeps nothing.
    fn name(&self, name: &str) -> Option<String> {
        let (what, whose) = name.split_once(' ')?;
        (!self.keep.is_empty()).then(|| format!("{what} {} {whose}", self.keep))
    }
}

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

    fn draws(&self, part: Part, blocks: &[Block]) {
        let Some(held) = by_id(part.name()) else { return };
        match part {
            Part::Rows => Self::settles_rows(&held, blocks),
            _ => drop(settle(&held, blocks)),
        }
    }

    /// Another entry of the way back; the page itself stays.
    fn stands(&self, over: Over) {
        let Some(window) = web_sys::window() else { return };
        let (location, history) = (window.location(), window.history());
        let kept: Vec<String> = location.search().unwrap_or_default().trim_start_matches('?').split('&').filter(|pair| !pair.is_empty() && Over::of(pair) == Over::Nothing).map(str::to_owned).collect();
        let query = kept.into_iter().chain(Some(over.word()).filter(|word| !word.is_empty())).collect::<Vec<_>>().join("&");
        let address = format!("{}{}{query}", location.pathname().unwrap_or_default(), if query.is_empty() { "" } else { "?" });
        // From one picture to the next, the way back still leaves the pictures.
        let instead = matches!((named(), over), (Over::Picture(..), Over::Picture(..)));
        let _ = history.map(|history| if instead { history.replace_state_with_url(&JsValue::NULL, "", Some(&address)) } else { history.push_state_with_url(&JsValue::NULL, "", Some(&address)) });
        // What stands over the conversation is read from its top.
        let _ = by_id("over").map(|over| over.set_scroll_top(0));
    }

    fn picks(&self) -> Pending<Vec<(String, Vec<u8>)>> {
        let input = document().and_then(|page| page.create_element("input").ok()).and_then(|input| input.dyn_into::<HtmlInputElement>().ok());
        let picked = js_sys::Promise::new(&mut |done, _| {
            let Some(input) = &input else { return };
            input.set_type("file");
            input.set_multiple(true);
            listen(input, "change", move |_| drop(done.call0(&JsValue::NULL)));
            input.click();
        });
        async move {
            let _ = JsFuture::from(picked).await;
            let Some(files) = input.and_then(|input| input.files()) else { return Vec::new() };
            let mut read = Vec::new();
            for file in (0..files.length()).filter_map(|at| files.get(at)) {
                if let Ok(bytes) = JsFuture::from(file.array_buffer()).await {
                    read.push((file.name(), js_sys::Uint8Array::new(&bytes).to_vec()));
                }
            }
            read
        }
        .boxed_local()
    }

    /// The words leave the screen; the page before this one says why.
    fn gone(&self) {
        let _ = by_id("rows").map(|rows| rows.set_inner_html(""));
        let _ = web_sys::window().map(|window| {
            let kept = window.caches().map(|kept| kept.delete(KEPT_PAGES));
            let today = self.today.clone();
            spawn_local(async move {
                if let Ok(kept) = kept {
                    let _ = JsFuture::from(kept).await;
                }
                let _ = window.location().replace(&today);
            });
        });
    }

    /// It opens at its end: what is above has a negative place.
    fn near_top(&self) -> bool {
        by_id("scroll").is_some_and(|scroll| scroll.scroll_height() - scroll.client_height() + scroll.scroll_top() < AHEAD)
    }

    fn to_end(&self) {
        let _ = by_id("scroll").map(|scroll| scroll.set_scroll_top(0));
    }

    fn ends(&self) -> (bool, bool) {
        by_id("scroll").map_or((true, true), |scroll| (scroll.scroll_height() - scroll.client_height() + scroll.scroll_top() < 2, scroll.scroll_top() > -END))
    }

    fn first_seen(&self) -> Option<String> {
        let top = by_id("scroll")?.get_bounding_client_rect().top();
        let rows = by_id("rows")?.children();
        // A row already at the top, to the pixel, is the one he reads.
        (0..rows.length()).filter_map(|at| rows.item(at)).find(|row| row.get_bounding_client_rect().bottom() > top + LEAD).and_then(|row| row.id().strip_prefix("r-").map(str::to_owned))
    }

    fn shows(&self, key: &str) {
        let Some((scroll, row)) = by_id("scroll").zip(by_id(&crate::html::id(key))) else { return };
        // Rows out of sight have no height of their own yet: said once more once they do.
        for _ in 0..2 {
            let by = row.get_bounding_client_rect().top() - scroll.get_bounding_client_rect().top() - LEAD;
            scroll.set_scroll_top(scroll.scroll_top() + by.round() as i32);
        }
    }

    fn hears(&self) -> Pending<Option<Vec<u8>>> {
        async { Some(starts().await.ok()?.dyn_into::<js_sys::Uint8Array>().ok()?.to_vec()) }.boxed_local()
    }

    fn heard(&self) {
        ends();
    }

    fn copies(&self, words: &str) {
        let _ = web_sys::window().map(|window| window.navigator().clipboard().write_text(words));
    }

    fn written(&self) -> String {
        field().map(|field| field.value()).unwrap_or_default()
    }

    fn writes(&self, words: &str) {
        let Some(field) = field() else { return };
        field.set_value(words);
        let _ = Event::new("written").map(|said| field.dispatch_event(&said));
    }

    fn listens(&self) {
        let _ = field().map(|field| field.focus());
    }

    fn kept(&self, name: &str) -> Option<String> {
        storage()?.get_item(&self.name(name)?).ok().flatten()
    }

    fn keeps(&self, name: &str, words: Option<&str>) {
        let _ = storage().zip(self.name(name)).map(|(kept, name)| match words {
            Some(words) => kept.set_item(&name, words),
            None => kept.remove_item(&name),
        });
    }
}

fn listen(on: &web_sys::EventTarget, what: &str, heard: impl Fn(Event) + 'static) {
    let heard = Closure::<dyn Fn(Event)>::new(heard);
    let _ = on.add_event_listener_with_callback(what, heard.as_ref().unchecked_ref());
    // It listens as long as the page lives.
    heard.forget();
}

#[wasm_bindgen(start)]
pub fn start() {
    let Some((screen, scroll)) = by_id("screen").zip(by_id("scroll")) else { return };
    let said = |name: &str| screen.get_attribute(name).unwrap_or_default();
    let mut facts: Facts = serde_json::from_slice(said("data-facts").as_bytes()).unwrap_or_default();
    // The clock of the place he is in.
    facts.clock = -(js_sys::Date::new_0().get_timezone_offset() as i32);
    let tab = Tab { keep: said("data-keep"), today: facts.today.clone() };
    let shown = Conversation { facts, over: named(), ..Conversation::default() };
    let talk = Talk::new(Here, tab, shown);
    let pressed = talk.clone();
    listen(&screen, "click", move |event| {
        let word = event.target().and_then(|on| on.dyn_into::<Element>().ok()).and_then(|on| on.closest("[data-p]").ok().flatten()).and_then(|on| on.get_attribute("data-p"));
        if let Some(press) = word.as_deref().and_then(Press::of) {
            pressed.pressed(&press);
        }
    });
    let moved = talk.clone();
    listen(&scroll, "scroll", move |_| moved.moved());
    if let Some(window) = web_sys::window() {
        let back = talk.clone();
        listen(&window, "popstate", move |_| back.stands(named(), true));
    }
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
    talk.begins(None);
}

/// What the address says stands over the conversation.
fn named() -> Over {
    web_sys::window().and_then(|window| window.location().search().ok()).map_or(Over::Nothing, |query| Over::of(&query))
}
