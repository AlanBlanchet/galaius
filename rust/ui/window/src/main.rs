//! `galaius-window [SERVER]`: galaius drawn on the GPU (GPUI). SERVER defaults to the one this computer signed in to
//! (`galaius login`). `GALAIUS_THEME=light` draws the light theme; `GALAIUS_WINDOW_BENCH=<file>` measures frame times.

mod brand;
mod meter;
mod theme;
mod view;

use galaius_ui_core::client::Server;
use galaius_ui_core::tokens::{Theme as Mode, Tokens};
use gpui_kit::*;

fn main() -> std::process::ExitCode {
    let Some(server) = std::env::args().nth(1).map(Server::from).or_else(Server::remembered) else {
        eprintln!("galaius-window: which Galaius server? Sign this computer in first (galaius login), or pass its address.");
        return std::process::ExitCode::from(2);
    };
    let mode = if std::env::var("GALAIUS_THEME").as_deref() == Ok("light") { Mode::Light } else { Mode::Dark };
    let theme = match theme::Theme::read(&Tokens::built_in(), mode) {
        Ok(theme) => theme,
        Err(missing) => {
            eprintln!("galaius-window: {missing}");
            return std::process::ExitCode::FAILURE;
        }
    };
    let bench = std::env::var_os("GALAIUS_WINDOW_BENCH").map(|out| view::Bench::new(out.into()));
    application().with_assets(gpui_kit::assets::Assets).run(move |cx: &mut App| {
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
            icon: brand::icon(),
            // Below this the conversation pane has no room for a line (visual-critic 3b65b9a3 #2).
            window_min_size: Some(size(px(720.0), px(480.0))),
            ..Default::default()
        };
        let opened = gpui_kit::open_window(options, cx, |window, cx| cx.new(|cx| view::Galaius::new(window, cx, server, theme, bench)));
        if let Err(error) = opened {
            eprintln!("galaius-window: the window did not open: {error}");
            cx.quit();
            return;
        }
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
