//! The platform's identity in the window: its faces (OFL, built in, so every computer draws the same letters), its mark
//! in each theme, and the window's icon (the mark on its light tile, readable on any taskbar).

use std::borrow::Cow;
use std::sync::Arc;

use galaius_ui_core::tokens::Theme as Mode;
use gpui_kit::{App, Image, ImageFormat};

/// Files of `window/brand/`, built into the program.
macro_rules! built_in {
    ($($file:literal),* $(,)?) => { [$(include_bytes!(concat!("../brand/", $file)).as_slice()),*] };
}

/// The faces the tokens name (`typography.*-font-family`), each weight the window draws.
const FACES: [&[u8]; 9] = built_in!(
    "fonts/Geologica-Regular.ttf",
    "fonts/Geologica-Medium.ttf",
    "fonts/Geologica-SemiBold.ttf",
    "fonts/Geologica-Bold.ttf",
    "fonts/Nunito-Regular.ttf",
    "fonts/Nunito-SemiBold.ttf",
    "fonts/Nunito-Bold.ttf",
    "fonts/Nunito-ExtraBold.ttf",
    "fonts/JetBrainsMono-Regular.ttf",
);
/// The mark on light grounds, on dark ones, and on its own light tile (the icon).
const PICTURES: [&[u8]; 3] = built_in!("mark.svg", "mark-dark.svg", "icon.svg");
const MARK: &[u8] = PICTURES[0];
const MARK_DARK: &[u8] = PICTURES[1];
const ICON: &[u8] = PICTURES[2];
/// The icon's side in px: what window managers scale from.
const ICON_SIDE: u32 = 128;

/// The faces, given to the text system before anything is drawn. A face it refuses leaves the system's own in its place.
pub fn load_faces(cx: &App) {
    if let Err(error) = cx.text_system().add_fonts(FACES.iter().map(|face| Cow::Borrowed(*face)).collect()) {
        eprintln!("galaius-window: the built-in faces did not load ({error}); the system's are used");
    }
}

/// The mark drawn on `mode`'s grounds.
pub fn mark(mode: Mode) -> Arc<Image> {
    Arc::new(Image::from_bytes(ImageFormat::Svg, if mode == Mode::Dark { MARK_DARK } else { MARK }.to_vec()))
}

/// The window's icon, straight (not premultiplied) RGBA as `_NET_WM_ICON` wants it. None if the picture does not draw.
pub fn icon() -> Option<Arc<image::RgbaImage>> {
    use resvg::{tiny_skia, usvg};
    let tree = usvg::Tree::from_data(ICON, &usvg::Options::default()).ok()?;
    let mut pixmap = tiny_skia::Pixmap::new(ICON_SIDE, ICON_SIDE)?;
    let scale = ICON_SIDE as f32 / tree.size().width();
    resvg::render(&tree, tiny_skia::Transform::from_scale(scale, scale), &mut pixmap.as_mut());
    let pixels = pixmap.pixels().iter().flat_map(|pixel| {
        let straight = pixel.demultiply();
        [straight.red(), straight.green(), straight.blue(), straight.alpha()]
    });
    image::RgbaImage::from_raw(ICON_SIDE, ICON_SIDE, pixels.collect()).map(Arc::new)
}

#[cfg(test)]
#[path = "brand_test.rs"]
mod tests;
