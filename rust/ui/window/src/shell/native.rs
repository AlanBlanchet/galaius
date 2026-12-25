//! A computer's window: its log on stderr, and its icon (the mark on its light tile, readable on any taskbar).

use std::path::PathBuf;
use std::sync::Arc;

use galaius_ui_core::platform::{Here, Pending, Platform};
use gpui_kit::{App, PathPromptOptions};

use super::{Given, Shell};

const ICON: &[u8] = include_bytes!("../../brand/icon.svg");
/// The icon's side in px: what window managers scale from.
const ICON_SIDE: u32 = 128;

/// The window's log on stderr: its own words, the warnings and errors of every part, and the renderer's on the GPU it
/// picked (visual-critic 6d12db26: the log never named it).
struct Said;

impl log::Log for Said {
    fn enabled(&self, metadata: &log::Metadata) -> bool {
        let named = ["galaius", "gpui_renderer_wgpu"].iter().any(|part| metadata.target().starts_with(part));
        metadata.level() <= if named { log::Level::Info } else { log::Level::Warn }
    }

    fn log(&self, record: &log::Record) {
        if self.enabled(record.metadata()) {
            eprintln!("galaius-window: {} ms [{} {}] {}", Here::default().since_start().as_millis(), record.level(), record.target(), record.args());
        }
    }

    fn flush(&self) {}
}

/// The files at `paths`; a folder, or one that does not read, is left out and logged.
fn read(paths: Vec<PathBuf>) -> Vec<Given> {
    let given = |path: PathBuf| match std::fs::read(&path) {
        Ok(bytes) => Some(Given { name: path.file_name()?.to_string_lossy().into_owned(), bytes }),
        Err(why) => {
            log::warn!("{} not read: {why}", path.display());
            None
        }
    };
    paths.into_iter().filter_map(given).collect()
}

/// Nothing plays in a program's own window.
pub enum Playing {}

impl Playing {
    pub fn draw(&self, _: &gpui_kit::ScrollHandle) -> gpui_kit::AnyElement {
        match *self {}
    }
}

pub struct Desktop;

impl Shell for Desktop {
    fn begin() -> bool {
        if log::set_logger(&Said).is_ok() {
            log::set_max_level(log::LevelFilter::Info);
        }
        true
    }

    fn pick(cx: &App) -> Pending<Vec<Given>> {
        let asked = cx.prompt_for_paths(PathPromptOptions { files: true, directories: false, multiple: true, prompt: None });
        let executor = cx.background_executor().clone();
        Box::pin(async move {
            let paths = match asked.await {
                Ok(Ok(paths)) => paths.unwrap_or_default(),
                Ok(Err(why)) => {
                    log::warn!("no file chooser: {why}");
                    Vec::new()
                }
                Err(_) => Vec::new(),
            };
            executor.spawn(async move { read(paths) }).await
        })
    }

    fn dropped(paths: Vec<PathBuf>, cx: &App) -> Pending<Vec<Given>> {
        Box::pin(cx.background_executor().spawn(async move { read(paths) }))
    }

    fn icon() -> Option<Arc<image::RgbaImage>> {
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
}

#[cfg(test)]
#[path = "native_test.rs"]
mod tests;
