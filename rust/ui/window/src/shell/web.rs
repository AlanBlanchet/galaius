//! A browser tab: its console, the icon its page names, and the page's own file chooser.

use galaius_ui_core::platform::Pending;
use gpui_kit::App;
use wasm_bindgen::prelude::Closure;
use wasm_bindgen::JsCast;
use wasm_bindgen_futures::JsFuture;
use web_sys::{File, HtmlInputElement};

use super::{Given, Shell};

pub struct Tab;

/// A file's bytes, as its page reads them.
async fn read(file: File) -> Option<Given> {
    let bytes = JsFuture::from(file.array_buffer()).await.ok()?;
    Some(Given { name: file.name(), bytes: js_sys::Uint8Array::new(&bytes).to_vec() })
}

impl Shell for Tab {
    fn begin() {
        gpui_kit::platform::web_init();
    }

    fn pick(_: &App) -> Pending<Vec<Given>> {
        let page = web_sys::window().and_then(|window| window.document());
        let Some(input) = page.and_then(|page| page.create_element("input").ok()).and_then(|input| input.dyn_into::<HtmlInputElement>().ok()) else {
            return Box::pin(std::future::ready(Vec::new()));
        };
        input.set_type("file");
        input.set_multiple(true);
        let (chosen, chose) = async_channel::bounded(1);
        // Chosen, or closed: one word either way, and what listens goes with it.
        let done = Closure::<dyn FnMut()>::new(move || {
            let _ = chosen.try_send(());
        });
        for event in ["change", "cancel"] {
            let _ = input.add_event_listener_with_callback(event, done.as_ref().unchecked_ref());
        }
        input.click();
        Box::pin(async move {
            let _ = chose.recv().await;
            drop(done);
            let mut given = Vec::new();
            let files = input.files();
            for at in 0..files.as_ref().map_or(0, |files| files.length()) {
                if let Some(file) = files.as_ref().and_then(|files| files.item(at)) {
                    given.extend(read(file).await);
                }
            }
            given
        })
    }
}
