//! The platform's identity in the window: its faces (OFL, built in, so every computer draws the same letters) and its mark
//! in each theme.

use std::borrow::Cow;
use std::sync::Arc;

use galaius_ui_core::tokens::Theme as Mode;
use gpui_kit::{App, Image, ImageFormat};

/// Files of `window/brand/`, built into the program.
macro_rules! built_in {
    ($($file:literal),* $(,)?) => { [$(include_bytes!(concat!("../brand/", $file)).as_slice()),*] };
}

/// The faces the tokens name (`typography.*-font-family`), each weight the window draws; the last one holds the arrows and
/// signs of the agents' words that these lack (a browser lends the window no face of its own).
const FACES: [&[u8]; 10] = built_in!(
    "fonts/geologica/regular.ttf",
    "fonts/geologica/medium.ttf",
    "fonts/geologica/semibold.ttf",
    "fonts/geologica/bold.ttf",
    "fonts/nunito/regular.ttf",
    "fonts/nunito/semibold.ttf",
    "fonts/nunito/bold.ttf",
    "fonts/nunito/extrabold.ttf",
    "fonts/mono/regular.ttf",
    "fonts/symbols/regular.ttf",
);
/// The mark on light grounds, and on dark ones.
const PICTURES: [&[u8]; 2] = built_in!("mark.svg", "mark-dark.svg");
const MARK: &[u8] = PICTURES[0];
const MARK_DARK: &[u8] = PICTURES[1];

// The icons the window and its components draw, built in: the ones not listed draw nothing.
gpui_kit::assets::icon_assets!(
    pub Icons,
    [Search, ChevronRight, ChevronLeft, ChevronDown, Check, Close, Copy, Eye, EyeOff, File, Minus, Plus, ExternalLink, MessageCircle, Inbox, Folder, Plug, Paperclip, Pause, Square, ArrowDown]
);

/// The faces, given to the text system before anything is drawn. A face it refuses leaves the system's own in its place.
pub fn load_faces(cx: &App) {
    if let Err(error) = cx.text_system().add_fonts(FACES.iter().map(|face| Cow::Borrowed(*face)).collect()) {
        log::warn!("the built-in faces did not load ({error}); the system's are used");
    }
}

/// The mark drawn on `mode`'s grounds.
pub fn mark(mode: Mode) -> Arc<Image> {
    Arc::new(Image::from_bytes(ImageFormat::Svg, if mode == Mode::Dark { MARK_DARK } else { MARK }.to_vec()))
}
