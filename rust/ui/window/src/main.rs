//! `galaius-window [SERVER]`: galaius drawn on the GPU (GPUI). SERVER defaults to the one this computer signed in to
//! (`galaius login`), else the build's (`Server::built_in`): the installed desktop app opens from its menu entry with no
//! word. `GALAIUS_THEME=light` draws the light theme; `GALAIUS_WINDOW_BENCH=<file>` measures frame times.
// Opened from the Start menu, the program shows its window alone: no console beside it (its log then goes nowhere).
#![cfg_attr(windows, windows_subsystem = "windows")]

mod brand;
mod meter;
mod room;
mod shown;
mod step;
mod theme;
mod view;

use galaius_ui_core::client::Server;
use galaius_ui_core::tokens::{Theme as Mode, Tokens};
use gpui_kit::*;

/// The window's log on stderr: warnings and errors of every part, and the renderer's own words on the GPU it picked
/// (visual-critic 6d12db26: the log never named it).
struct Said;

impl log::Log for Said {
    fn enabled(&self, metadata: &log::Metadata) -> bool {
        metadata.level() <= log::Level::Warn || (metadata.level() <= log::Level::Info && metadata.target().starts_with("gpui_wgpu"))
    }

    fn log(&self, record: &log::Record) {
        if self.enabled(record.metadata()) {
            let since = STARTED.get().map_or(0, |started| started.elapsed().as_millis());
            eprintln!("galaius-window: {since} ms [{} {}] {}", record.level(), record.target(), record.args());
        }
    }

    fn flush(&self) {}
}

/// When the program started: its first frame says how long the window took to show.
pub static STARTED: std::sync::OnceLock<std::time::Instant> = std::sync::OnceLock::new();

fn main() -> std::process::ExitCode {
    STARTED.get_or_init(std::time::Instant::now);
    if log::set_logger(&Said).is_ok() {
        log::set_max_level(log::LevelFilter::Info);
    }
    // A `galaius:` link (the web app's « Open desktop app ») reaches the program as its first word: it opens as from its menu.
    let named = std::env::args().nth(1).filter(|word| !word.starts_with("galaius:"));
    let server = named.map(Server::from).or_else(Server::remembered).unwrap_or_else(Server::built_in);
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
