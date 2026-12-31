//! A browser tab: calls through `fetch` (the page's own cookie signs them), what is kept lives as long as the tab, and the
//! sign-in is the server's own page.

use std::io;
use std::time::Duration;

use futures_util::FutureExt;
use wasm_bindgen::prelude::Closure;
use wasm_bindgen::{JsCast, JsValue};
use wasm_bindgen_futures::JsFuture;
use web_sys::{AbortSignal, Headers, RequestCredentials, RequestInit, Response, Window};

use super::{Call, Pending, Platform, Reply, Store, Transport};
use crate::client::{Error, Server, Session, CALL_LIMIT};
use crate::host::{Asked, Opener, Said};
use crate::tokens::Theme;
use crate::words::Language;

#[derive(Debug, Clone, Copy, Default)]
pub struct Web;

fn window() -> Window {
    web_sys::window().expect("a browser tab has a window")
}

/// Where the pages a server wrote are kept on the device, for whoever is signed in alone.
pub const KEPT_PAGES: &str = "galaius-pages";

/// What a page the server wrote says of itself.
fn said(name: &str) -> Option<String> {
    window().document()?.query_selector("meta[name=app-base]").ok().flatten()?.get_attribute(name)
}

/// Where the app stands on its server (« » at its top, « /app » below it).
fn base() -> Option<String> {
    said("content")
}

/// A page the server wrote keeps its own copy, for whoever is signed in alone: nothing is kept beside it.
fn storage() -> Option<web_sys::Storage> {
    if base().is_some() { None } else { window().session_storage().ok().flatten() }
}

impl From<JsValue> for Error {
    fn from(why: JsValue) -> Self {
        Self::Network(why.dyn_ref::<js_sys::Error>().map_or_else(|| format!("{why:?}"), |error| String::from(error.message())))
    }
}

/// `call` handed to the browser now. It leaves out the headers it writes itself (`cookie`, `origin`).
fn send(call: Call) -> Result<js_sys::Promise, Error> {
    let headers = Headers::new()?;
    for (name, value) in &call.headers {
        headers.set(name, value)?;
    }
    let request = RequestInit::new();
    request.set_method(call.write.as_ref().map_or("GET", |(method, _)| method));
    request.set_headers(&headers);
    request.set_credentials(RequestCredentials::SameOrigin);
    request.set_signal(Some(&AbortSignal::timeout_with_f64(CALL_LIMIT.as_millis() as f64)));
    if let Some((_, bytes)) = call.write {
        // A small write leaves whole even when its page closes; a browser holds 64 kB of them at once.
        if bytes.len() < 32_768 {
            let _ = js_sys::Reflect::set(&request, &"keepalive".into(), &JsValue::TRUE);
        }
        request.set_body(&js_sys::Uint8Array::from(bytes.as_slice()));
    }
    Ok(window().fetch_with_str_and_init(&call.url, &request))
}

/// One copy for every kind of answer: what is downloaded holds this once.
fn answered(sent: Result<js_sys::Promise, Error>) -> Pending<Result<Reply, Error>> {
    async move {
        let answer: Response = JsFuture::from(sent?).await?.unchecked_into();
        let status = answer.status();
        let body = JsFuture::from(answer.array_buffer()?).await?;
        Ok(Reply { status, body: js_sys::Uint8Array::new(&body).to_vec(), cookies: None, version: answer.headers().get("etag").ok().flatten() })
    }
    .boxed_local()
}

impl Transport for Web {
    fn call<T: Send + 'static>(&self, call: Call, read: impl FnOnce(Reply) -> Result<T, Error> + Send + 'static) -> Pending<Result<T, Error>> {
        answered(send(call)).map(|answer| answer.and_then(read)).boxed_local()
    }
}

impl Store for Web {
    fn read(&self, key: &str) -> Option<Vec<u8>> {
        storage()?.get_item(key).ok().flatten().map(String::into_bytes)
    }

    fn write(&self, key: &str, bytes: &[u8]) -> io::Result<()> {
        let words = std::str::from_utf8(bytes).map_err(io::Error::other)?;
        storage().ok_or(io::ErrorKind::Unsupported)?.set_item(key, words).map_err(|_| io::ErrorKind::StorageFull.into())
    }

    fn remove(&self, key: &str) {
        let _ = storage().map(|storage| storage.remove_item(key));
    }

    /// What is kept here ends with the tab: only « everything » has something to forget.
    fn clear(&self, folder: &str, older: Duration) {
        let Some(storage) = storage().filter(|_| older.is_zero()) else { return };
        let keys: Vec<String> = (0..storage.length().unwrap_or_default()).filter_map(|at| storage.key(at).ok().flatten()).filter(|key| key.starts_with(folder)).collect();
        keys.iter().for_each(|key| drop(storage.remove_item(key)));
    }
}

/// Where every page of the server keeps the theme he chose.
const PAGE_THEME: &str = "galaius:theme";

fn page_storage() -> Option<web_sys::Storage> {
    window().local_storage().ok().flatten()
}

impl Platform for Web {
    fn theme_kept(&self) -> Option<String> {
        page_storage()?.get_item(PAGE_THEME).ok().flatten()
    }

    fn keep_theme(&self, theme: Theme) {
        let _ = page_storage().map(|storage| storage.set_item(PAGE_THEME, theme.name()));
    }

    /// The one that served the page.
    fn server(&self) -> Server {
        Server::from(format!("{}{}", window().location().origin().unwrap_or_default(), base().unwrap_or_default()))
    }

    fn setting(&self, name: &str) -> Option<String> {
        let search = window().location().search().ok()?;
        form_urlencoded::parse(search.trim_start_matches('?').as_bytes()).find(|(key, _)| key == name).map(|(_, value)| value.into_owned())
    }

    fn since_start(&self) -> Duration {
        window().performance().map_or(Duration::ZERO, |clock| Duration::from_secs_f64(clock.now() / 1000.0))
    }

    /// The page's own cookie, which no program reads: whether it holds is the first read's answer.
    fn session(&self, server: &Server) -> Option<Session> {
        Some(Session::of_page(server))
    }

    /// The page gives way to the server's sign-in page, at the place he was; what the device kept for him goes first.
    fn sign_in(&self, server: &Server, _: Theme, shown: impl Fn(&str) + Send + 'static) -> Pending<Result<Session, Error>> {
        let page = said("data-back").filter(|back| !back.is_empty()).unwrap_or_else(|| format!("{}/", server.as_str()));
        shown(&page);
        let kept = window().caches().map(|kept| kept.delete(KEPT_PAGES));
        async move {
            if let Ok(kept) = kept {
                let _ = JsFuture::from(kept).await;
            }
            window().location().replace(&page)?;
            std::future::pending().await
        }
        .boxed_local()
    }

    /// A download of the page's.
    fn hand(&self, name: &str, bytes: Vec<u8>) -> Result<(), Error> {
        let file = web_sys::Blob::new_with_u8_array_sequence(&js_sys::Array::of1(&js_sys::Uint8Array::from(bytes.as_slice())))?;
        let address = web_sys::Url::create_object_url_with_blob(&file)?;
        let link: web_sys::HtmlAnchorElement = window().document().expect("a page").create_element("a")?.unchecked_into();
        link.set_href(&address);
        link.set_download(name);
        link.click();
        web_sys::Url::revoke_object_url(&address)?;
        Ok(())
    }

    /// The browser's, as on the site.
    fn language(&self) -> Language {
        Language::of(&window().navigator().language().unwrap_or_default())
    }

    fn open(&self, url: &str) {
        let _ = window().open_with_url_and_target(url, "_blank");
    }
}

/// The tab's address bar: it names the place he is on after its `#`, and he goes to another by a link, back or forward.
#[derive(Debug)]
pub struct Bar;

/// The tab the window stands in.
pub fn opener() -> Option<&'static Bar> {
    Some(&Bar)
}

impl Bar {
    /// The page's own mark of its first frame.
    const DRAWN: &'static str = "galaius:drawn";

    fn place(&self) -> Option<String> {
        window().location().hash().ok().map(|hash| hash.trim_start_matches('#').to_owned()).filter(|place| !place.is_empty())
    }
}

impl Opener for Bar {
    fn say(&self, said: &Said) {
        match said {
            Said::Drawn => drop(window().performance().map(|clock| clock.mark(Self::DRAWN))),
            // The first place is the page's own: going back leaves the page, not the window.
            Said::At { place } if self.place().as_deref() != Some(place) => {
                let (history, address) = (window().history(), format!("#{place}"));
                let _ = history.map(|history| match self.place() {
                    Some(_) => history.push_state_with_url(&JsValue::NULL, "", Some(&address)),
                    None => history.replace_state_with_url(&JsValue::NULL, "", Some(&address)),
                });
            }
            Said::Elsewhere { place } => drop(window().location().assign(&Server::from(window().location().origin().unwrap_or_default()).page(&format!("#{place}")))),
            _ => {}
        }
    }

    fn attend(&'static self, opened: impl Fn(Option<Asked>) + Send + 'static) {
        opened(Some(Asked::Open { place: self.place() }));
        let moved = Closure::<dyn Fn()>::new(move || opened(Some(Asked::Open { place: self.place() })));
        let _ = window().add_event_listener_with_callback("hashchange", moved.as_ref().unchecked_ref());
        // It listens as long as the page lives.
        moved.forget();
    }
}
