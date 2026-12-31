//! `galaius-paint SERVER WORKSPACE RUN [WIDTH HEIGHT]`: one conversation in a window of its own, read, answered and followed
//! as in the app, to look at it. `GALAIUS_THEME` says its colours.

use std::rc::Rc;

use galaius_paint::talking::{letters, Gives, Talking};
use galaius_screen::conversation::{Conversation, Facts};
use galaius_ui_core::platform::{Here, Pending, Platform as _};
use galaius_ui_core::tokens::Theme;
use gpui_kit::prelude::*;
use gpui_kit::*;

struct Alone;

impl Gives for Alone {
    fn goes(&self, address: &str, _: &mut Window, _: &mut App) {
        println!("goes {address}");
    }
    fn picks(&self, cx: &mut App) -> Pending<Vec<(String, Vec<u8>)>> {
        let asked = cx.prompt_for_paths(PathPromptOptions { files: true, directories: false, multiple: true, prompt: None });
        Box::pin(async move {
            let paths = asked.await.ok().and_then(Result::ok).flatten().unwrap_or_default();
            paths.into_iter().filter_map(|path| Some((path.file_name()?.to_string_lossy().into_owned(), std::fs::read(&path).ok()?))).collect()
        })
    }
    fn gone(&self, _: &mut Window, cx: &mut App) {
        println!("gone");
        cx.quit();
    }
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let said: Vec<String> = std::env::args().skip(1).collect();
    let [_, workspace, run, size @ ..] = said.as_slice() else { return Err("galaius-paint SERVER WORKSPACE RUN [WIDTH HEIGHT]".into()) };
    let side = |at: usize, otherwise: f32| size.get(at).map_or(Ok(otherwise), |side| side.parse());
    let (wide, high) = (side(0, 1440.0)?, side(1, 900.0)?);
    let here = Here::default();
    let dark = here.theme() == Theme::Dark;
    let facts = Facts { root: here.server().origin().to_owned(), workspace: workspace.clone(), run: run.clone(), clock: chrono::Local::now().offset().local_minus_utc() / 60, works: true, ..Facts::default() };
    application().with_assets(assets::Assets).run(move |cx: &mut App| {
        gpui_kit::init(cx);
        if let Err(error) = cx.text_system().add_fonts(letters()) {
            eprintln!("letters not read: {error}");
        }
        let options = WindowOptions { window_bounds: Some(WindowBounds::Windowed(Bounds { origin: Point::default(), size: gpui_kit::size(px(wide), px(high)) })), ..WindowOptions::default() };
        let opened = gpui_kit::open_window(options, cx, move |window, cx| cx.new(|cx| Talking::new(Conversation { facts, ..Conversation::default() }, here, None, Rc::new(Alone), dark, window, cx)));
        cx.spawn(async move |cx| {
            if let Err(error) = opened.await {
                eprintln!("the window did not open: {error}");
                cx.update(|cx| cx.quit());
            }
        })
        .detach();
    });
    Ok(())
}
