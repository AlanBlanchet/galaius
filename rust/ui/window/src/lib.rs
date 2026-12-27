//! galaius drawn on the GPU (GPUI): one window, built for a computer or for a browser tab. `run` is the whole program:
//! `galaius-window` is it alone; the installed app starts itself again as it (`galaius_ui_core::host`).

mod aboard;
mod about;
mod bench;
mod away;
mod board;
mod feed;
mod kept;
mod files;
mod launch;
mod look;
mod opened;
#[cfg(not(target_family = "wasm"))]
mod place;
mod places;
mod project;
mod projects;
mod rail;
mod reader;
mod sheet;
mod shell;
mod thread;
mod tour;
mod view;
mod voice;
mod waits;
mod words;

use galaius_ui_core::platform::{self, Platform};
use gpui_kit::*;

use crate::look::{brand, kit, ring, theme};
use crate::shell::Shell;
#[cfg(not(target_family = "wasm"))]
use crate::shell::stand::{opens_on, settle};
use crate::thread::{kinds, output, room, shown, step, texts, viewer};

/// Opens the window and draws until it closes.
pub fn run() -> std::process::ExitCode {
    let here = platform::Here::default();
    if !shell::Here::begin() {
        return std::process::ExitCode::FAILURE;
    }
    let worn = brand::Worn::first(&here, &here.server());
    let theme = match worn.theme(here.theme()) {
        Ok(theme) => theme,
        Err(missing) => {
            log::error!("{missing}");
            return std::process::ExitCode::FAILURE;
        }
    };
    let bench = here.setting("window_bench").map(|out| bench::Bench::new(out.into()));
    application().with_assets(brand::Icons).run(move |cx: &mut App| {
        gpui_kit::init(cx);
        brand::load_faces(cx);
        theme.apply(cx);
        warm_faces(&theme, cx);
        view::bind_keys(cx);
        let bounds = Bounds::centered(None, size(px(1440.0), px(900.0)), cx);
        let options = WindowOptions {
            window_bounds: Some(opens_on().unwrap_or(WindowBounds::Windowed(bounds))),
            titlebar: Some(TitlebarOptions { title: Some("Galaius".into()), ..Default::default() }),
            app_id: Some("galaius".into()),
            // The platform's mark on its tile, for the taskbar and the window switcher (visual-critic 3b65b9a3 #15).
            icon: shell::Here::icon(),
            // As narrow as a phone.
            window_min_size: Some(size(px(360.0), px(480.0))),
            ..Default::default()
        };
        let opened = gpui_kit::open_window(options, cx, move |window, cx| {
            settle(window);
            cx.new(|cx| view::Galaius::new(window, cx, here, worn, theme, bench))
        });
        cx.spawn(async move |cx| {
            if let Err(error) = opened.await {
                log::error!("the window did not open: {error}");
                shell::Here::undrawn();
                cx.update(|cx| cx.quit());
            }
        })
        .detach();
        cx.on_window_closed(|cx, _| {
            if cx.windows().is_empty() {
                cx.quit();
            }
        })
        .detach();
        cx.activate(true);
    });
    std::process::ExitCode::SUCCESS
}

/// A browser's tab stands where the browser has it.
#[cfg(target_family = "wasm")]
fn opens_on() -> Option<WindowBounds> {
    None
}

#[cfg(target_family = "wasm")]
fn settle(_: &Window) {}

/// Every weight drawn, looked up beside the drawing: the text system opens each font of the computer (there can be a
/// thousand) the first time it meets one, which would hold a frame of his scroll. The first ones are the first drawn.
pub(crate) fn warm_faces(theme: &theme::Theme, cx: &App) {
    let text = cx.text_system().clone();
    let families = [&theme.body_font, &theme.heading_font, &theme.code_font].map(|family| font(SharedString::from(family.clone())));
    let weights = [FontWeight::NORMAL, FontWeight::BOLD, FontWeight::SEMIBOLD, FontWeight::MEDIUM];
    cx.background_executor()
        .spawn(async move {
            for weight in weights {
                for family in &families {
                    // One at a time: the drawing waits for one at most.
                    text.prewarm_fonts(&[Font { weight, ..family.clone() }]);
                }
            }
        })
        .detach();
}
