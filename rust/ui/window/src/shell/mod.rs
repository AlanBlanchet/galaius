//! What stands around the window and differs by where it runs: the program's log and its icon. A computer (`native`) and a
//! browser tab (`web`) implement it; `Here` is the one this program is built for.

use std::sync::Arc;

#[cfg(not(target_family = "wasm"))]
mod native;
#[cfg(target_family = "wasm")]
mod web;

#[cfg(not(target_family = "wasm"))]
pub use native::Desktop as Here;
#[cfg(target_family = "wasm")]
pub use web::Tab as Here;

pub trait Shell {
    /// Before anything is drawn: where the program's words and failures go.
    fn begin();

    /// The window's icon, straight (not premultiplied) RGBA. None where the page has its own.
    fn icon() -> Option<Arc<image::RgbaImage>> {
        None
    }
}
