//! The program of the pages of a project's lists: its board, what waits for him.

use galaius_screen::places::{Places, Spot};
use galaius_screen::visit::Visit;
use galaius_ui_core::client::decode;
use galaius_ui_core::platform::Here;
use wasm_bindgen::prelude::*;

use super::{clock, listen, named, Page};

#[wasm_bindgen(start)]
pub fn start() {
    let Some((page, window)) = Page::here().zip(web_sys::window()) else { return };
    let mut spot = Spot { clock: clock(), ..page.facts() };
    // A page kept on the device was opened from another conversation than this one.
    if let Some(from) = named().trim_start_matches('?').split('&').find_map(|pair| pair.strip_prefix("c=")) {
        spot.from = decode(from);
    }
    let visit = Visit::new(Here, page.tab(false), Places { spot, ..Places::default() });
    let (pressed, typed, back, leaves) = (visit.clone(), visit.clone(), visit.clone(), visit.clone());
    page.listens(move |press| pressed.pressed(press), move || typed.typed());
    listen(&window, "popstate", move |_| back.stands(&named(), true));
    listen(&window, "pagehide", move |_| leaves.leaves());
    visit.stands(&named(), true);
    visit.begins(None);
}
