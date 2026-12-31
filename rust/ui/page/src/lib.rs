//! Paints a described screen as page elements: a server writes it out (`html`, `sheet`), so its words show before any program
//! arrives; the same code in the browser then takes the page over (`dom`) without drawing it again.

pub mod html;
#[cfg(not(target_family = "wasm"))]
pub mod drawn;
#[cfg(not(target_family = "wasm"))]
pub mod sheet;

#[cfg(target_family = "wasm")]
mod dom;
