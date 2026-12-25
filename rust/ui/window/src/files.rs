//! The pictures and files of a conversation: the ones its lines show, read when they are drawn, and the ones he gives with
//! his next message, sent to the server as soon as they are given.

use std::sync::Arc;

use galaius_ui_core::api::{Attached, Media, MediaKind, Upload};
use galaius_ui_core::client::Error;
use galaius_ui_core::platform::Platform;
use gpui_kit::assets::IconName;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::board::Tone;
use crate::kit::Drawn;
use crate::shell::{self, Given, Shell};
use crate::view::{error_words, Galaius, Screen};
use crate::words::{fill, Language, Words as _};

/// The largest a picture is drawn in the stream, and the place kept for one still being read.
const PICTURE: (f32, f32) = (480.0, 320.0);
const PLACE: f32 = 120.0;

/// A picture of the stream, as it stands.
pub enum Picture {
    Reading,
    Shown(Arc<Image>),
    /// Its bytes did not come, or are no picture this window draws.
    Missing,
}

/// A file he gave, on its way or on the server.
pub struct Attachment {
    /// Its place among all he gave: its answer finds it, whatever he took away meanwhile.
    id: usize,
    pub name: String,
    size: u64,
    pub sent: Option<Result<Attached, Error>>,
}

/// The format of a picture's bytes, by their first ones.
fn format(bytes: &[u8]) -> Option<ImageFormat> {
    match bytes {
        [0x89, b'P', b'N', b'G', ..] => Some(ImageFormat::Png),
        [0xff, 0xd8, ..] => Some(ImageFormat::Jpeg),
        [b'G', b'I', b'F', b'8', ..] => Some(ImageFormat::Gif),
        [b'R', b'I', b'F', b'F', _, _, _, _, b'W', b'E', b'B', b'P', ..] => Some(ImageFormat::Webp),
        [b'<', ..] => Some(ImageFormat::Svg),
        _ => None,
    }
}

/// How a picture's file name ends (`png`, `svg`).
fn extension(format: ImageFormat) -> &'static str {
    format.mime_type().split('/').nth(1).and_then(|kind| kind.split('+').next()).unwrap_or("png")
}

/// A size in words: `812 B`, `4.2 MB`.
fn size_words(bytes: u64, language: Language) -> String {
    let (value, unit) = match bytes {
        0..=999 => return format!("{bytes} {}", language.bytes()),
        1_000..=999_999 => (bytes as f64 / 1e3, language.kilobytes()),
        1_000_000..=999_999_999 => (bytes as f64 / 1e6, language.megabytes()),
        _ => (bytes as f64 / 1e9, language.gigabytes()),
    };
    if value < 10.0 { format!("{value:.1} {unit}") } else { format!("{value:.0} {unit}") }
}

impl Galaius {
    /// The pictures of line `line` asked for, the first time it is drawn.
    pub fn read_pictures(&mut self, line: usize, cx: &mut Context<Self>) {
        let Some(item) = self.state.lines.get(line).filter(|item| !item.media.is_empty()).cloned() else { return };
        let (Some(reads), Some(run)) = (self.reads.clone(), self.state.selected.clone()) else { return };
        for media in item.media.iter().filter(|media| media.kind == MediaKind::Image) {
            if self.pictures.contains_key(&media.name) {
                continue;
            }
            self.pictures.insert(media.name.clone(), Picture::Reading);
            let (name, run, asked) = (media.name.clone(), run.clone(), reads.ask(media.bytes(&run)));
            cx.spawn(async move |view, cx| {
                let bytes = asked.await.unwrap_or_default();
                let picture = format(&bytes).map_or(Picture::Missing, |format| Picture::Shown(Arc::new(Image::from_bytes(format, bytes))));
                let _ = view.update(cx, |view, cx| {
                    if view.state.selected.as_deref() != Some(&*run) {
                        return;
                    }
                    view.pictures.insert(name, picture);
                    // Its row takes its height.
                    view.lines.remeasure_items(0..view.lines.item_count());
                    cx.notify();
                });
            })
            .detach();
        }
    }

    /// What `media` shows: its pictures, then its files as keys that hand them over.
    pub fn media<'a>(&self, media: impl Iterator<Item = &'a Media> + Clone, cx: &mut Context<Self>) -> Option<Div> {
        media.clone().next()?;
        let size = self.theme.size;
        let (pictures, files): (Vec<&Media>, Vec<&Media>) = media.partition(|media| media.kind == MediaKind::Image && !matches!(self.pictures.get(&media.name), Some(Picture::Missing)));
        Some(
            div()
                .flex()
                .flex_col()
                .gap(size.s8)
                .children(pictures.into_iter().map(|media| match self.pictures.get(&media.name) {
                    Some(Picture::Shown(picture)) => img(picture.clone()).max_w(px(PICTURE.0)).max_h(px(PICTURE.1)).object_fit(ObjectFit::ScaleDown).rounded(size.radius_container).into_any_element(),
                    _ => div().w(px(PLACE * 1.6)).h(px(PLACE)).rounded(size.radius_container).bg(self.theme.colour.raised).into_any_element(),
                }))
                .when(!files.is_empty(), |shown| shown.child(div().flex().flex_wrap().gap(size.s8).children(files.into_iter().map(|media| self.file(media, cx))))),
        )
    }

    /// A file of the stream: pressed, it goes to his downloads and opens.
    fn file(&self, media: &Media, cx: &mut Context<Self>) -> Stateful<Div> {
        let pressed = media.clone();
        self.chip(SharedString::from(format!("file-{}", media.name)), &media.label, media.size)
            .cursor_pointer()
            .on_click(cx.listener(move |view, _: &ClickEvent, _, cx| {
                cx.stop_propagation();
                view.hand_over(&pressed, cx);
            }))
    }

    fn hand_over(&mut self, media: &Media, cx: &mut Context<Self>) {
        let (Some(reads), Some(run)) = (self.reads.clone(), self.state.selected.clone()) else { return };
        let (here, name, asked) = (self.here, media.label.clone(), reads.ask(media.bytes(&run)));
        cx.spawn(async move |view, cx| {
            let handed = match asked.await {
                Ok(bytes) => here.hand(&name, bytes),
                Err(error) => Err(error),
            };
            if let Err(error) = handed {
                log::warn!("a file was not handed over: {error}");
                let _ = view.update(cx, |view, cx| {
                    view.said = Some((Tone::Bad, fill(view.language.file_not_read(), &name)));
                    cx.notify();
                });
            }
        })
        .detach();
    }

    /// A file's name and size on a small card.
    fn chip(&self, id: impl Into<ElementId>, name: &str, bytes: Option<u64>) -> Stateful<Div> {
        let (size, colour) = (self.theme.size, self.theme.colour);
        div()
            .id(id)
            .max_w(px(320.0))
            .h(px(36.0))
            .px(size.s12)
            .flex()
            .items_center()
            .gap(size.s8)
            .rounded(size.radius_control)
            .bg(colour.raised)
            .border_1()
            .border_color(colour.border_weak)
            .hover(move |style| style.bg(colour.hover))
            .child(self.icon(IconName::File, 16.0, colour.info))
            .child(div().min_w_0().truncate().text_color(colour.text_strong).child(name.to_owned()))
            .children(bytes.map(|bytes| div().flex_none().text_size(size.caption).text_color(colour.text_weak).child(size_words(bytes, self.language))))
    }

    /// He picks files for his next message.
    pub fn pick_files(&mut self, cx: &mut Context<Self>) {
        let picked = shell::Here::pick(cx);
        self.give(picked, cx);
    }

    /// The files dropped on the window, for his next message.
    pub fn drop_files(&mut self, dropped: &ExternalPaths, cx: &mut Context<Self>) {
        let read = shell::Here::dropped(dropped.paths().to_vec(), cx);
        self.give(read, cx);
    }

    /// What the clipboard holds that is no words: a picture, copied files. Whether there was any.
    pub fn paste(&mut self, item: &ClipboardItem, cx: &mut Context<Self>) -> bool {
        if item.entries().iter().any(|entry| matches!(entry, ClipboardEntry::String(words) if !words.text().trim().is_empty())) {
            return false;
        }
        for entry in item.entries() {
            match entry {
                ClipboardEntry::Image(picture) => {
                    let name = format!("{}.{}", self.language.pasted(), extension(picture.format));
                    self.attach(Given { name, bytes: picture.bytes.clone() }, cx);
                }
                ClipboardEntry::ExternalPaths(paths) => self.drop_files(paths, cx),
                ClipboardEntry::String(_) => {}
            }
        }
        item.entries().iter().any(|entry| !matches!(entry, ClipboardEntry::String(_)))
    }

    /// The files the page itself hears of (a browser's drops and pastes), attached as they come.
    pub fn hear_files(cx: &mut Context<Self>) {
        let Some(arriving) = shell::Here::arriving() else { return };
        cx.spawn(async move |view, cx| {
            while let Ok(file) = arriving.recv().await {
                if view.update(cx, |view, cx| view.take_files(vec![file], cx)).is_err() {
                    return;
                }
            }
        })
        .detach();
    }

    /// Files for his next message, wherever in the window he let them go: the conversation shows, with its box.
    fn take_files(&mut self, files: Vec<Given>, cx: &mut Context<Self>) {
        let writes = self.state.selected.is_some() || self.state.project.is_some();
        if files.is_empty() || !writes {
            return;
        }
        self.show(Screen::Conversations, cx);
        files.into_iter().for_each(|file| self.attach(file, cx));
    }

    fn give(&mut self, given: galaius_ui_core::platform::Pending<Vec<Given>>, cx: &mut Context<Self>) {
        cx.spawn(async move |view, cx| {
            let given = given.await;
            let _ = view.update(cx, |view, cx| view.take_files(given, cx));
        })
        .detach();
    }

    /// `file` on its way to the server now: his press on « Send » has nothing left to carry.
    fn attach(&mut self, file: Given, cx: &mut Context<Self>) {
        let Some(reads) = self.reads.clone() else { return };
        self.given += 1;
        // Another message than the one refused.
        self.refused = None;
        let id = self.given;
        self.attached.push(Attachment { id, name: file.name.clone(), size: file.bytes.len() as u64, sent: None });
        let sent = reads.ask(Upload { workspace: reads.workspace().to_owned(), name: file.name, bytes: file.bytes });
        cx.spawn(async move |view, cx| {
            let sent = sent.await;
            let _ = view.update(cx, |view, cx| {
                if let Some(attachment) = view.attached.iter_mut().find(|attachment| attachment.id == id) {
                    attachment.sent = Some(sent);
                }
                cx.notify();
            });
        })
        .detach();
        cx.notify();
    }

    /// The files of his next message, over its box: each with a way to take it away, one that did not leave saying why.
    pub fn attachments(&self, cx: &mut Context<Self>) -> Option<Div> {
        let (size, colour) = (self.theme.size, self.theme.colour);
        (!self.attached.is_empty()).then(|| {
            div().flex().flex_wrap().gap(size.s8).children(self.attached.iter().map(|attachment| {
                let id = attachment.id;
                let state = match &attachment.sent {
                    None => Some((colour.text_weak, self.language.sending().to_owned())),
                    Some(Ok(_)) => None,
                    Some(Err(why)) => Some((colour.danger, error_words(why, false, self.language))),
                };
                self.chip(("attached", id), &attachment.name, Some(attachment.size))
                    .children(state.map(|(tint, words)| div().flex_none().max_w(px(160.0)).truncate().text_size(size.caption).text_color(tint).child(words)))
                    .child(div().id(("detach", id)).flex_none().px(size.s4).cursor_pointer().rounded(size.radius_control).hover(move |style| style.bg(colour.hover)).child(self.icon(IconName::Close, 14.0, colour.text_weak)).on_click(cx.listener(
                        move |view, _: &ClickEvent, _, cx| {
                            view.attached.retain(|attachment| attachment.id != id);
                            view.refused = None;
                            cx.notify();
                        },
                    )))
            }))
        })
    }

    /// The key that adds files, beside the box.
    pub fn attach_key(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let colour = self.theme.colour;
        self.button("attach", "", false).px(px(12.0)).child(self.icon(IconName::Paperclip, 18.0, colour.text)).on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.pick_files(cx)))
    }

    /// The files on the server, as his message names them.
    pub fn files_sent(&self) -> Vec<Attached> {
        self.attached.iter().filter_map(|attachment| attachment.sent.clone()?.ok()).collect()
    }

    /// Whether every file he gave is on the server: his message may name them.
    pub fn files_ready(&self) -> bool {
        self.attached.iter().all(|attachment| matches!(attachment.sent, Some(Ok(_))))
    }
}

#[cfg(test)]
mod tests {
    use super::{format, size_words, Language};
    use gpui_kit::ImageFormat;

    #[test]
    fn a_picture_is_known_by_its_first_bytes_and_a_size_reads_as_words() {
        assert_eq!(format(b"\x89PNG\r\n"), Some(ImageFormat::Png));
        assert_eq!(format(b"RIFF1234WEBPVP8 "), Some(ImageFormat::Webp));
        assert_eq!([ImageFormat::Png, ImageFormat::Svg].map(super::extension), ["png", "svg"]);
        assert_eq!((format(b"%PDF-1.7"), format(b"")), (None, None));
        assert_eq!([12, 4_200, 48_000, 104_857_600].map(|bytes| size_words(bytes, Language::English)), ["12 B", "4.2 KB", "48 KB", "105 MB"]);
    }
}
