//! What stands around the window and differs by where it runs: the program's log, its icon, the files he gives. A computer (`native`) and a
//! browser tab (`web`) implement it; `Here` is the one this program is built for.

use std::path::PathBuf;
use std::sync::Arc;

use galaius_ui_core::platform::Pending;
use gpui_kit::App;

#[cfg(not(target_family = "wasm"))]
mod native;
#[cfg(target_family = "wasm")]
mod web;

#[cfg(not(target_family = "wasm"))]
pub use native::Desktop as Here;
#[cfg(target_family = "wasm")]
pub use web::Tab as Here;

/// A file he gives, read.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Given {
    pub name: String,
    pub bytes: Vec<u8>,
}

pub trait Shell {
    /// Before anything is drawn: where the program's words and failures go.
    fn begin();

    /// The files he picks in the system's own chooser (none when he closes it).
    fn pick(cx: &App) -> Pending<Vec<Given>>;

    /// The files dropped on the window, read. A browser gives a page no path: nothing there.
    fn dropped(_: Vec<PathBuf>, _: &App) -> Pending<Vec<Given>> {
        Box::pin(std::future::ready(Vec::new()))
    }

    /// The window's icon, straight (not premultiplied) RGBA. None where the page has its own.
    fn icon() -> Option<Arc<image::RgbaImage>> {
        None
    }
}
