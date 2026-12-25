//! `galaius-window [SERVER]`: galaius drawn on the GPU (GPUI), in a window of its own or, built for the browser, in a tab
//! of the server that serves it. SERVER defaults to the one this computer signed in to
//! (`galaius login`), else the build's (`Server::built_in`): the installed desktop app opens from its menu entry with no
//! word. `GALAIUS_THEME=light` draws the light theme; `GALAIUS_WINDOW_BENCH=<file>` measures frame times.
// Opened from the Start menu, the program shows its window alone: no console beside it (its log then goes nowhere).
#![cfg_attr(windows, windows_subsystem = "windows")]

mod bench;
mod board;
mod brand;
mod files;
mod kit;
mod launch;
mod meter;
mod opened;
mod room;
mod shell;
mod shown;
mod step;
mod theme;
mod view;
mod words;

use galaius_ui_core::platform::{self, Platform};
use galaius_ui_core::tokens::Tokens;
use gpui_kit::*;

use crate::shell::Shell;

fn main() -> std::process::ExitCode {
    let here = platform::Here::default();
    if !shell::Here::begin() {
        return std::process::ExitCode::FAILURE;
    }
    let theme = match theme::Theme::read(&Tokens::built_in(), here.theme()) {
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
        view::bind_keys(cx);
        let bounds = Bounds::centered(None, size(px(1280.0), px(800.0)), cx);
        let options = WindowOptions {
            window_bounds: Some(WindowBounds::Windowed(bounds)),
            titlebar: Some(TitlebarOptions { title: Some("Galaius".into()), ..Default::default() }),
            app_id: Some("galaius".into()),
            // The platform's mark on its tile, for the taskbar and the window switcher (visual-critic 3b65b9a3 #15).
            icon: shell::Here::icon(),
            // Below this the conversation pane has no room for a line (visual-critic 3b65b9a3 #2).
            window_min_size: Some(size(px(720.0), px(480.0))),
            ..Default::default()
        };
        let opened = gpui_kit::open_window(options, cx, move |window, cx| cx.new(|cx| view::Galaius::new(window, cx, here, theme, bench)));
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
