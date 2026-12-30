//! What stands around the window and differs by where it runs: the program's log, its icon, the files he gives. A computer (`native`) and a
//! browser tab (`web`) implement it; `Here` is the one this program is built for.

use std::path::PathBuf;
use std::sync::Arc;

use galaius_ui_core::platform::Pending;
use gpui_kit::{App, Context, Window};

#[cfg(not(target_family = "wasm"))]
mod native;
#[cfg(not(target_family = "wasm"))]
pub mod stand;
#[cfg(target_family = "wasm")]
mod web;

#[cfg(not(target_family = "wasm"))]
pub use native::Desktop as Here;
#[cfg(target_family = "wasm")]
pub use web::Tab as Here;

#[cfg(not(target_family = "wasm"))]
pub use native::Playing;
#[cfg(target_family = "wasm")]
pub use web::Playing;

/// A file he gives: named at once, while its bytes are read, or why it cannot go into his message.
pub struct Coming {
    pub name: String,
    pub bytes: Pending<Result<Vec<u8>, Left>>,
}

/// Why a file he gave is left out of his message.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Left {
    /// A browser does not tell a page that what it was given is one: there it is a file that does not read.
    #[cfg_attr(target_family = "wasm", expect(dead_code))]
    Folder,
    Large,
    Unread,
}

pub trait Shell {
    /// Before anything is drawn: where the program's words and failures go. False: this place cannot draw the window, and
    /// its person was told.
    fn begin() -> bool;

    /// Each place the window comes to rest on, told to the app that opened it.
    fn stands<T: 'static>(_: &mut Window, _: &mut Context<T>) {}

    /// The window did not open: its person told, where nothing else would say it.
    fn undrawn() {}

    /// The files he picks in the system's own chooser (none when he closes it).
    fn pick(cx: &App) -> Pending<Vec<Coming>>;

    /// The files dropped on the window. A browser gives a page no path: its files come through `arriving`.
    fn dropped(_: Vec<PathBuf>, _: &App) -> Vec<Coming> {
        Vec::new()
    }

    /// The files he drops or pastes that the window's own events do not carry, as they come. None: they carry them all.
    fn arriving() -> Option<async_channel::Receiver<Coming>> {
        None
    }

    /// Whether a sound and a film play in the window (`play`): else his computer's own player has them.
    fn plays() -> bool {
        false
    }

    /// The player of the sound, or the film, `bytes` are; None: it cannot be made.
    fn play(_name: &str, _bytes: Vec<u8>, _film: bool) -> Option<Playing> {
        None
    }

    /// The window's icon, straight (not premultiplied) RGBA. None where the page has its own.
    fn icon() -> Option<Arc<image::RgbaImage>> {
        None
    }
}
