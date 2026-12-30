//! A computer's window: its log on stderr, and its icon (the mark on its light tile, readable on any taskbar).

use std::path::{Path, PathBuf};
use std::sync::mpsc::{channel, Sender};
use std::sync::Arc;

use galaius_ui_core::api::FILE_BYTES;
use galaius_ui_core::host;
use galaius_ui_core::platform::{Here, Pending, Platform};
use gpui_kit::{App, BackgroundExecutor, Context, PathPromptOptions, Window};

use super::{Coming, Left, Shell};

const ICON: &[u8] = include_bytes!("../../brand/icon.svg");
/// The icon's side in px: what window managers scale from.
const ICON_SIDE: u32 = 128;

/// The window's log on stderr: its own words, the warnings and errors of every part, and the renderer's on the GPU it
/// picked (visual-critic 6d12db26: the log never named it). Written by a thread of its own: a busy disk held the drawing thread
/// up to 1.6 s for one line.
struct Said(Sender<String>);

impl Said {
    fn begin() -> Result<(), log::SetLoggerError> {
        let (say, said) = channel::<String>();
        std::thread::spawn(move || said.iter().for_each(|line| eprintln!("{line}")));
        log::set_boxed_logger(Box::new(Self(say)))
    }
}

impl log::Log for Said {
    fn enabled(&self, metadata: &log::Metadata) -> bool {
        let named = ["galaius", "gpui_renderer_wgpu"].iter().any(|part| metadata.target().starts_with(part));
        metadata.level() <= if named { log::Level::Info } else { log::Level::Warn }
    }

    fn log(&self, record: &log::Record) {
        if self.enabled(record.metadata()) {
            let _ = self.0.send(format!("galaius-window: {} ms [{} {}] {}", Here::default().since_start().as_millis(), record.level(), record.target(), record.args()));
        }
    }

    fn flush(&self) {}
}

/// What the file at `path` holds, or why it is left out.
fn content(path: &Path) -> Result<Vec<u8>, Left> {
    let unread = |why| {
        log::warn!("{} not read: {why}", path.display());
        Left::Unread
    };
    let about = std::fs::metadata(path).map_err(unread)?;
    if about.is_dir() {
        return Err(Left::Folder);
    }
    if about.len() > FILE_BYTES {
        return Err(Left::Large);
    }
    // A pipe or a device never ends: a plain file alone is read.
    if !about.is_file() {
        return Err(Left::Unread);
    }
    std::fs::read(path).map_err(unread)
}

/// The files at `paths`, each read off the drawing thread.
fn coming(paths: Vec<PathBuf>, executor: &BackgroundExecutor) -> Vec<Coming> {
    let one = |path: PathBuf| {
        let name = path.file_name().unwrap_or(path.as_os_str()).to_string_lossy().into_owned();
        Coming { name, bytes: Box::pin(executor.spawn(async move { content(&path) })) }
    };
    paths.into_iter().map(one).collect()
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
        if Said::begin().is_ok() {
            log::set_max_level(log::LevelFilter::Info);
        }
        true
    }

    fn stands<T: 'static>(window: &mut Window, cx: &mut Context<T>) {
        host::app().into_iter().for_each(|app| super::stand::say(app, window, cx));
    }

    fn pick(cx: &App) -> Pending<Vec<Coming>> {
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
            coming(paths, &executor)
        })
    }

    fn dropped(paths: Vec<PathBuf>, cx: &App) -> Vec<Coming> {
        coming(paths, cx.background_executor())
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
