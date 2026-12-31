//! Where a galaius UI runs, as traits: how it reaches its server (`Transport`), what it keeps between two starts
//! (`Store`), how it waits (`Clock`) and how its person comes in (`Platform`). Two platforms implement them, a computer
//! (`native`) and a browser tab (`web`); `Here` is the one this program is built for, named here and nowhere else.

use std::io;
use std::time::Duration;

use futures_util::future::LocalBoxFuture;
use serde::de::DeserializeOwned;
use serde::Serialize;

use crate::client::{Error, Server, Session};
use crate::tokens::Theme;
use crate::words::Language;

#[cfg(all(not(target_family = "wasm"), feature = "calls"))]
mod native;
#[cfg(not(target_family = "wasm"))]
pub mod saved;
#[cfg(target_family = "wasm")]
mod web;
#[cfg(target_family = "wasm")]
pub use web::KEPT_PAGES;


#[cfg(not(target_family = "wasm"))]
pub use crate::host::app as opener;
#[cfg(all(not(target_family = "wasm"), feature = "calls"))]
pub use native::{send_now, Native as Here};
#[cfg(target_family = "wasm")]
pub use web::{opener, Web as Here};

/// What a platform answers later, awaited on the drawing thread.
pub type Pending<T> = LocalBoxFuture<'static, T>;

/// One HTTP call: a read, or a write.
#[derive(Debug, Clone, Default)]
pub struct Call {
    pub url: String,
    pub headers: Vec<(&'static str, String)>,
    /// A write's method and bytes; None: it is a GET.
    pub write: Option<(&'static str, Vec<u8>)>,
}

/// An answer the server accepted (any other status is an `Error`).
#[derive(Debug, Clone, Default)]
pub struct Reply {
    pub status: u16,
    pub body: Vec<u8>,
    /// The cookies it set, `name=value` each; None where the browser keeps them to itself.
    pub cookies: Option<Vec<String>>,
    /// The version it says this answer is: asked again with it, the same answer comes back as « unchanged » (`UNCHANGED`).
    pub version: Option<String>,
}

/// The status of an answer that is still the version the call named.
pub const UNCHANGED: u16 = 304;

impl Reply {
    /// The answer when the server did what was asked, else why it did not.
    pub fn taken(self) -> Result<Self, Error> {
        if (200..300).contains(&self.status) { Ok(self) } else { Err(Error::refusal(self.status, &self.body)) }
    }

    pub fn json<T: DeserializeOwned>(&self) -> Result<T, Error> {
        // Nothing said reads as nothing.
        let body = if self.body.is_empty() { b"null" } else { self.body.as_slice() };
        serde_json::from_slice(body).map_err(|why| Error::Unreadable(why.to_string()))
    }
}

/// Where the theme he chose is kept.
const THEME_KEY: &str = "window/theme";

/// How calls reach the server.
pub trait Transport: Clone + 'static {
    /// `call` sent now (not when first awaited: two calls asked together run together), its answer turned into `T` by
    /// `read` where its bytes arrive, off the drawing thread where there is another one.
    fn call<T: Send + 'static>(&self, call: Call, read: impl FnOnce(Reply) -> Result<T, Error> + Send + 'static) -> Pending<Result<T, Error>>;
}

/// What is kept between two starts, by key (`window/<server>.json`).
pub trait Store: Clone + Send + Sync + 'static {
    fn read(&self, key: &str) -> Option<Vec<u8>>;
    fn write(&self, key: &str, bytes: &[u8]) -> io::Result<()>;
    fn remove(&self, key: &str);
    /// Every key under `folder` (`x/`) written at least `older` ago, forgotten.
    fn clear(&self, folder: &str, older: Duration);
}

/// A thing kept once per server: where it goes, and how it is read back, written and forgotten.
pub trait Kept: Serialize + DeserializeOwned {
    /// The end of its key, after the server's name.
    const SUFFIX: &'static str;

    fn key(server: &Server) -> String {
        format!("window/{}{}", server.file_name(), Self::SUFFIX)
    }

    fn load(store: &impl Store, server: &Server) -> Option<Self> {
        serde_json::from_slice(&store.read(&Self::key(server))?).ok()
    }

    fn save(&self, store: &impl Store, server: &Server) -> io::Result<()> {
        store.write(&Self::key(server), &serde_json::to_vec(self).map_err(io::Error::other)?)
    }

    fn forget(store: &impl Store, server: &Server) {
        store.remove(&Self::key(server));
    }
}

/// How a program waits without holding its drawing thread. The UI's own timer implements it (GPUI's runs on both platforms).
pub trait Clock: Clone + 'static {
    fn rest(&self, time: Duration) -> Pending<()>;
}

/// A place a galaius UI runs in.
pub trait Platform: Transport + Store + Default {
    /// The server this place opens.
    fn server(&self) -> Server;

    /// A word its person or its page set for this start (`theme`, `bench`).
    fn setting(&self, name: &str) -> Option<String>;

    /// Since the program (or the page) started.
    fn since_start(&self) -> Duration;

    /// The session a start goes on with, if any.
    fn session(&self, server: &Server) -> Option<Session> {
        Session::load(self, server).filter(Session::lives)
    }

    /// Whether this program keeps the session itself: renews it before it ends, forgets it once it is over. Two that renew
    /// one session end it for both (the server takes the second for a stolen copy).
    fn keeps_session(&self) -> bool {
        true
    }

    /// A new session of the person who allows it. `shown` is told the page that asks them.
    fn sign_in(&self, server: &Server, theme: Theme, shown: impl Fn(&str) + Send + 'static) -> Pending<Result<Session, Error>>;

    /// `url` in the person's browser.
    fn open(&self, url: &str);

    /// `bytes` as a file of his named `name`, where his downloads go. Its failure, in words for a log.
    fn hand(&self, name: &str, bytes: Vec<u8>) -> Result<(), Error>;

    /// The language spoken until its person's is known.
    fn language(&self) -> Language;

    /// The theme this start is drawn in: the one set for it, else the one he chose here, else light.
    fn theme(&self) -> Theme {
        self.setting("theme").or_else(|| self.theme_kept()).and_then(|name| Theme::named(name.trim())).unwrap_or(Theme::Light)
    }

    fn theme_kept(&self) -> Option<String> {
        String::from_utf8(self.read(THEME_KEY)?).ok()
    }

    /// The theme he chooses, for the next starts.
    fn keep_theme(&self, theme: Theme) {
        let _ = self.write(THEME_KEY, theme.name().as_bytes());
    }
}
