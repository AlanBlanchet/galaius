//! A browser tab: its console, the icon its page names, and the page's own file chooser.

use std::rc::Rc;

use galaius_ui_core::api::FILE_BYTES;
use galaius_ui_core::platform::{Here, Pending, Platform};
use gpui_kit::prelude::*;
use gpui_kit::{canvas, px, AnyElement, App, Pixels, ScrollHandle};
use wasm_bindgen::prelude::{wasm_bindgen, Closure};
use wasm_bindgen::{JsCast, JsValue};
use wasm_bindgen_futures::JsFuture;
use web_sys::{Blob, ClipboardEvent, DragEvent, File, FileList, HtmlCanvasElement, HtmlInputElement, HtmlMediaElement, Url};

use super::{Coming, Left, Shell};
use crate::words::Words as _;

/// How high a sound's player stands, and a film's.
const SOUND: f32 = 54.0;
const FILM: f32 = 480.0;

/// The browser's own player over the place the window keeps for it. It leaves with the last one who holds it.
pub struct Playing {
    player: Rc<Held>,
    film: bool,
}

struct Held {
    player: HtmlMediaElement,
    address: String,
}

impl Drop for Held {
    fn drop(&mut self) {
        let _ = self.player.pause();
        self.player.remove();
        let _ = Url::revoke_object_url(&self.address);
    }
}

impl Playing {
    fn new(name: &str, bytes: &[u8], film: bool) -> Option<Self> {
        let page = page()?;
        let parts = js_sys::Array::of1(&js_sys::Uint8Array::from(bytes));
        let address = Url::create_object_url_with_blob(&Blob::new_with_u8_array_sequence(&parts).ok()?).ok()?;
        let player = page.create_element(if film { "video" } else { "audio" }).ok()?.dyn_into::<HtmlMediaElement>().ok()?;
        player.set_controls(true);
        player.set_src(&address);
        let _ = player.set_attribute("aria-label", name);
        let _ = player.set_attribute("style", "position:fixed;visibility:hidden");
        page.body()?.append_child(&player).ok()?;
        Some(Self { player: Rc::new(Held { player, address }), film })
    }

    /// Its place, cut to what `scroll` shows of it.
    pub fn draw(&self, scroll: &ScrollHandle) -> AnyElement {
        let (held, scroll, film) = (self.player.clone(), scroll.clone(), self.film);
        canvas(
            move |bounds, _, _| {
                let sight = scroll.bounds();
                let cut = |from: Pixels, to: Pixels| f32::from(from - to).max(0.0);
                let style = held.player.style();
                for (name, value) in [("left", bounds.left()), ("top", bounds.top()), ("width", bounds.size.width), ("height", bounds.size.height)] {
                    let _ = style.set_property(name, &format!("{}px", f32::from(value)));
                }
                let _ = style.set_property("clip-path", &format!("inset({}px 0 {}px 0)", cut(sight.top(), bounds.top()), cut(bounds.bottom(), sight.bottom())));
                let _ = style.set_property("visibility", "visible");
            },
            |_, (), _, _| {},
        )
        .w_full()
        .h(px(if film { FILM } else { SOUND }))
        .into_any_element()
    }
}

pub struct Tab;

#[wasm_bindgen(inline_js = "export function onCardLost(lost) {
  const asked = globalThis.GPUAdapter?.prototype, ask = asked?.requestDevice;
  if (ask) asked.requestDevice = async function (...said) {
    const device = await ask.apply(this, said);
    device.lost.then(({ reason }) => { if (reason !== 'destroyed') lost(); });
    return device;
  };
  addEventListener('webglcontextlost', () => lost(), true);
}")]
extern "C" {
    #[wasm_bindgen(js_name = onCardLost)]
    fn on_card_lost(lost: &Closure<dyn Fn()>);
}

/// When the page last began again because its graphics card was gone (ms since the epoch).
const LOST: &str = "galaius:card-lost";
/// Lost again sooner than this, the card does not hold: the page says so instead of beginning again.
const HOLDS: f64 = 60_000.0;

/// The browser takes the graphics card back (its memory full, its driver begun again): nothing is drawn from then on, so the
/// page begins again.
fn watch() {
    let lost = Closure::<dyn Fn()>::new(|| {
        let Some(window) = web_sys::window() else { return };
        let (now, kept) = (js_sys::Date::now(), window.session_storage().ok().flatten());
        let last = kept.as_ref().and_then(|kept| kept.get_item(LOST).ok().flatten()).and_then(|at| at.parse::<f64>().ok());
        if last.is_some_and(|last| now - last < HOLDS) {
            return Tab::undrawn();
        }
        let _ = kept.map(|kept| kept.set_item(LOST, &now.to_string()));
        let _ = window.location().reload();
    });
    on_card_lost(&lost);
    // It listens as long as the page lives.
    lost.forget();
}

/// A file, its bytes as its page reads them.
fn coming(file: File) -> Coming {
    // Asked now: a page reads a file it was given only while the event lasts.
    let bytes = (file.size() <= FILE_BYTES as f64).then(|| JsFuture::from(file.array_buffer()));
    let read = async move { Ok(js_sys::Uint8Array::new(&bytes.ok_or(Left::Large)?.await.map_err(|_| Left::Unread)?).to_vec()) };
    Coming { name: file.name(), bytes: Box::pin(read) }
}

fn page() -> Option<web_sys::Document> {
    web_sys::window()?.document()
}

/// Whether the browser draws with WebGL 2.
fn webgl() -> bool {
    let canvas = page().and_then(|page| page.create_element("canvas").ok()).and_then(|canvas| canvas.dyn_into::<HtmlCanvasElement>().ok());
    canvas.and_then(|canvas| canvas.get_context("webgl2").ok().flatten()).is_some()
}

/// The browser's WebGPU, when it has one.
fn gpu() -> Option<JsValue> {
    let navigator = web_sys::window()?.navigator();
    js_sys::Reflect::get(&navigator, &"gpu".into()).ok().filter(JsValue::is_truthy)
}

/// The ones `files` holds: taken now, a page reads their list only while the event lasts.
fn files(files: Option<FileList>) -> Vec<File> {
    (0..files.as_ref().map_or(0, |files| files.length())).filter_map(|at| files.as_ref()?.item(at)).collect()
}

impl Shell for Tab {
    fn begin() -> bool {
        gpui_kit::platform::web_init();
        if let Some(root) = page().and_then(|page| page.document_element()) {
            let _ = root.set_attribute("lang", Here::default().language().tag());
        }
        watch();
        // WebGPU is asked first: a WebGL surface made only to know whether there is one held the page 3.5 s before its first
        // picture (2026-12-30).
        let Some(gpu) = gpu() else {
            let drawn = webgl();
            if !drawn {
                Self::undrawn();
            }
            return drawn;
        };
        // A browser may name WebGPU and still give no graphics card for it: it says so when asked.
        wasm_bindgen_futures::spawn_local(async move {
            let asked = js_sys::Reflect::get(&gpu, &"requestAdapter".into()).and_then(|ask| ask.dyn_into::<js_sys::Function>()).and_then(|ask| ask.call0(&gpu));
            let given = match asked {
                Ok(asked) => JsFuture::from(js_sys::Promise::resolve(&asked)).await.is_ok_and(|card| card.is_truthy()),
                Err(_) => false,
            };
            if !given && !webgl() {
                Self::undrawn();
            }
        });
        true
    }

    /// The page says why it stays empty, and gives the web page, which draws without graphics.
    fn undrawn() {
        let Some(page) = page() else { return };
        let (Some(body), language) = (page.body(), Here::default().language()) else { return };
        let (Ok(said), Ok(link)) = (page.create_element("p"), page.create_element("a")) else { return };
        said.set_text_content(Some(&format!("{} ", language.no_graphics())));
        link.set_text_content(Some(language.open_web_page()));
        let _ = link.set_attribute("href", "/");
        let _ = said.append_child(&link);
        body.set_inner_html("");
        body.set_class_name("said");
        let _ = body.append_child(&said);
    }

    fn plays() -> bool {
        true
    }

    fn play(name: &str, bytes: Vec<u8>, film: bool) -> Option<Playing> {
        Playing::new(name, &bytes, film)
    }

    fn pick(_: &App) -> Pending<Vec<Coming>> {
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
            files(input.files()).into_iter().map(coming).collect()
        })
    }

    /// Dropped anywhere on the page, or pasted: a paste that carries words is the words'.
    fn arriving() -> Option<async_channel::Receiver<Coming>> {
        let page = web_sys::window()?;
        let (send, arriving) = async_channel::unbounded();
        let take = move |files: Vec<File>| {
            for file in files {
                let _ = send.try_send(coming(file));
            }
        };
        let pasted = take.clone();
        let drop = Closure::<dyn Fn(DragEvent)>::new(move |event: DragEvent| {
            event.prevent_default();
            take(files(event.data_transfer().and_then(|given| given.files())));
        });
        let paste = Closure::<dyn Fn(ClipboardEvent)>::new(move |event: ClipboardEvent| {
            let given = event.clipboard_data();
            if given.as_ref().and_then(|given| given.get_data("text/plain").ok()).is_none_or(|words| words.is_empty()) {
                pasted(files(given.and_then(|given| given.files())));
            }
        });
        for (name, heard) in [("drop", drop.as_ref()), ("paste", paste.as_ref())] {
            let _ = page.add_event_listener_with_callback_and_bool(name, heard.unchecked_ref(), true);
        }
        // They listen as long as the page lives.
        drop.forget();
        paste.forget();
        Some(arriving)
    }
}
