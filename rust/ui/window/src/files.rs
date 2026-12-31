//! The pictures and files of a conversation: the ones its lines show, read when they are drawn, and the ones he gives with
//! his next message, sent to the server as soon as they are given.

use std::sync::Arc;

use galaius_ui_core::api::{Attached, Media, MediaKind, Upload};
use gpui_kit::assets::IconName;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::board::Tone;
use crate::kit::{Drawn, Pressed as _};
use crate::reader::{Closed, File, Over, With};
use crate::shell::{self, Coming, Left, Shell};
use crate::view::{error_words, Galaius, Screen, Words as Said};
use crate::words::{fill, Language, Words as _};

/// The largest a picture is drawn in the stream, and the place kept for one still being read.
const PICTURE: (f32, f32) = (480.0, 320.0);
const PLACE: f32 = 120.0;

/// A picture of the stream, as it stands.
pub enum Picture {
    Reading,
    Shown(Arc<RenderImage>),
    /// Its bytes did not come, or are no picture this window draws.
    Missing,
}

impl Left {
    /// Why the file `name` was left out, in his words.
    pub fn said(self, name: &str, language: Language) -> String {
        let why = match self {
            Self::Folder => language.file_is_folder(),
            Self::Large => language.file_too_large(),
            Self::Unread => language.file_not_read(),
        };
        fill(why, name)
    }
}

/// A file he gave, on its way or on the server.
pub struct Attachment {
    /// Its place among all he gave: its answer finds it, whatever he took away meanwhile.
    id: usize,
    pub name: String,
    /// None: its bytes are still being read.
    size: Option<u64>,
    /// On the server, or why it is not.
    pub sent: Option<Result<Attached, String>>,
}

/// The format of a picture's bytes, by their first ones.
pub(crate) fn format(bytes: &[u8]) -> Option<ImageFormat> {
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
pub(crate) fn size_words(bytes: u64, language: Language) -> String {
    let (value, unit) = match bytes {
        0..=999 => return format!("{bytes} {}", language.bytes()),
        1_000..=999_999 => (bytes as f64 / 1e3, language.kilobytes()),
        1_000_000..=999_999_999 => (bytes as f64 / 1e6, language.megabytes()),
        _ => (bytes as f64 / 1e9, language.gigabytes()),
    };
    if value < 10.0 { format!("{value:.1} {unit}") } else { format!("{value:.0} {unit}") }
}

/// `picture` at its own size, or as large as its room lets it, its shape kept.
fn drawn(picture: &Arc<RenderImage>) -> Img {
    let own = picture.size(0).map(|side| side.0.max(1) as f32);
    let (width, height) = fitted(own.width, own.height);
    img(picture.clone()).flex_none().max_w_full().w(px(width)).h(px(height)).object_fit(ObjectFit::ScaleDown)
}

fn fitted(width: f32, height: f32) -> (f32, f32) {
    let share = (PICTURE.0 / width).min(PICTURE.1 / height).min(1.0);
    (width * share, height * share)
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
                // Made ready beside the drawing: its row takes its height at once.
                let Ok((drawer, beside)) = view.update(cx, |_, cx| (cx.svg_renderer(), cx.background_executor().clone())) else { return };
                let ready = beside.spawn(async move { format(&bytes).and_then(|format| Image::from_bytes(format, bytes).to_image_data(drawer).ok()) });
                let picture = ready.await.map_or(Picture::Missing, Picture::Shown);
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

    /// What `media` shows: its pictures, then its files; pressed, either is read over the page.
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
                    Some(Picture::Shown(picture)) => self.reads_on_press(div().id(SharedString::from(format!("picture-{}", media.name))).flex(), media, cx).child(drawn(picture).rounded(size.radius_container)).into_any_element(),
                    _ => div().w(px(PLACE * 1.6)).h(px(PLACE)).rounded(size.radius_container).bg(self.theme.colour.raised).into_any_element(),
                }))
                .when(!files.is_empty(), |shown| shown.child(div().flex().flex_wrap().gap(size.s8).children(files.into_iter().map(|media| self.file(media, cx))))),
        )
    }

    fn file(&self, media: &Media, cx: &mut Context<Self>) -> Stateful<Div> {
        self.reads_on_press(self.chip(SharedString::from(format!("file-{}", media.name)), &media.label, media.size), media, cx)
    }

    /// `element`, which opens `media` over the page.
    fn reads_on_press(&self, element: Stateful<Div>, media: &Media, cx: &mut Context<Self>) -> Stateful<Div> {
        let pressed = media.clone();
        element.on_press(cx.listener(move |view, _: &ClickEvent, window, cx| {
            cx.stop_propagation();
            let Some(run) = view.state.selected.clone() else { return };
            view.read_file(File { name: pressed.label.clone(), bytes: pressed.bytes(&run), size: pressed.size, at: None, drawn: None }, window, cx);
        }))
    }

    /// `file` over the page, until he closes it.
    pub(crate) fn read_file(&mut self, file: File, window: &mut Window, cx: &mut Context<Self>) {
        let Some(reads) = self.reads.clone() else { return };
        let with = With { here: self.here, theme: self.theme.clone(), language: self.language, reads };
        let over = cx.new(|cx| Over::new(file, with, window, cx));
        cx.subscribe(&over, |view, _, _: &Closed, cx| {
            view.file = None;
            cx.notify();
        })
        .detach();
        self.file = Some(over);
        cx.notify();
    }

    /// A file's name and size on a small card.
    fn chip(&self, id: impl Into<ElementId>, name: &str, bytes: Option<u64>) -> Stateful<Div> {
        let (size, colour) = (self.theme.size, self.theme.colour);
        div()
            .id(id)
            .max_w(px(420.0))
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
        cx.spawn(async move |view, cx| {
            let picked = picked.await;
            let _ = view.update(cx, |view, cx| view.take_files(picked, cx));
        })
        .detach();
    }

    /// The files dropped on the window, for his next message.
    pub fn drop_files(&mut self, dropped: &ExternalPaths, cx: &mut Context<Self>) {
        self.held = false;
        let dropped = shell::Here::dropped(dropped.paths().to_vec(), cx);
        self.take_files(dropped, cx);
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
                    self.attach(Coming { name, bytes: Box::pin(std::future::ready(Ok(picture.bytes.clone()))) }, cx);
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
    fn take_files(&mut self, files: Vec<Coming>, cx: &mut Context<Self>) {
        if files.is_empty() {
            return;
        }
        self.show(Screen::Chat, cx);
        if self.talking().is_some() {
            return self.hands(files, cx);
        }
        // Nothing stays over the box they go to, nor what an earlier press came to. An answer he began waits for him there.
        self.laid = self.read.take().filter(|read| read.read(cx).begun(cx));
        (self.file, self.viewer, self.said, self.choosing) = (None, None, None, false);
        files.into_iter().for_each(|file| self.attach(file, cx));
    }

    /// While he holds files over the window: the whole of it says it takes them, and does, over a menu, a file he reads or
    /// any card that keeps the pointer for itself.
    pub fn held_files(&mut self, cx: &mut Context<Self>) -> Option<Deferred> {
        // Taken out of the window again: nothing is held any more.
        self.held &= cx.has_active_drag();
        let (size, colour) = (self.theme.size, self.theme.colour);
        self.held.then(|| {
            let let_go = cx.listener(|view, dropped: &ExternalPaths, _, cx| view.drop_files(dropped, cx));
            let ground = Rgba { a: 0.12, ..colour.primary };
            let page = div().absolute().inset_0().occlude().on_drop(let_go).p(px(4.0)).bg(ground).child(
                div().size_full().flex().items_center().justify_center().rounded(px(16.0)).border_2().border_dashed().border_color(colour.primary).child(
                    div()
                        .flex()
                        .items_center()
                        .gap(size.s8)
                        .px(px(16.0))
                        .py(px(12.0))
                        .rounded(size.radius_control)
                        .bg(colour.primary)
                        .text_color(colour.on_primary)
                        .child(self.icon(IconName::Paperclip, 20.0, colour.on_primary))
                        .child(self.language.let_go()),
                ),
            );
            // Over every menu and the tour: they are drawn after the page, up to 3.
            deferred(page).with_priority(4)
        })
    }

    /// The file `id`, named `name`, cannot go into his message: it leaves the box, which says why. Several say each theirs.
    fn leave_out(&mut self, id: usize, name: &str, why: Left) {
        self.attached.retain(|attachment| attachment.id != id);
        let words = why.said(name, self.language);
        let before = self.said.take().filter(|(tone, _)| *tone == Tone::Bad);
        self.said = Some((Tone::Bad, before.map_or(words.clone(), |(_, before)| format!("{before} {words}"))));
    }

    /// `file` over the box at once and on its way to the server: his press on « Send » has nothing left to carry.
    fn attach(&mut self, file: Coming, cx: &mut Context<Self>) {
        let Some(reads) = self.reads.clone() else { return };
        self.given += 1;
        // Another message than the one refused.
        self.refused = None;
        let id = self.given;
        self.attached.push(Attachment { id, name: file.name.clone(), size: None, sent: None });
        cx.spawn(async move |view, cx| {
            let bytes = file.bytes.await;
            // Taken away meanwhile: it is not sent.
            let bytes = view.update(cx, |view, cx| {
                cx.notify();
                let attachment = view.attached.iter_mut().find(|attachment| attachment.id == id)?;
                match bytes {
                    Ok(bytes) => {
                        attachment.size = Some(bytes.len() as u64);
                        Some(bytes)
                    }
                    Err(why) => {
                        view.leave_out(id, &file.name, why);
                        None
                    }
                }
            });
            let Ok(Some(bytes)) = bytes else { return };
            let sent = reads.ask(Upload { workspace: reads.workspace().to_owned(), name: file.name, bytes }).await;
            let _ = view.update(cx, |view, cx| {
                let language = view.language;
                if let Some(attachment) = view.attached.iter_mut().find(|attachment| attachment.id == id) {
                    attachment.sent = Some(sent.map_err(|why| error_words(&why, false, language)));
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
            // Why one did not leave, whole, under them: beside its name it left the name no room.
            let left = self.attached.iter().filter_map(|attachment| Some(format!("{}{}", fill(self.language.not_joined(), &attachment.name), attachment.sent.as_ref()?.as_ref().err()?)));
            let left: Vec<_> = left.map(|why| div().text_size(size.caption).line_height(size.caption_line).text_color(colour.danger).child(why)).collect();
            let chips = div().flex().flex_wrap().gap(size.s8).children(self.attached.iter().map(|attachment| {
                let id = attachment.id;
                let (going, whole) = (attachment.sent.is_none(), attachment.name.clone());
                let chip = self.chip(("attached", id), &attachment.name, attachment.size.filter(|_| !going)).tooltip(move |_, cx| cx.new(|_| Said(whole.clone(), px(0.0))).into());
                chip.when(matches!(attachment.sent, Some(Err(_))), |chip| chip.border_color(colour.danger))
                    .when(going, |chip| chip.child(div().flex_none().text_size(size.caption).text_color(colour.text_weak).child(self.language.sending())))
                    .child(div().id(("detach", id)).flex_none().px(size.s4).rounded(size.radius_control).hover(move |style| style.bg(colour.hover)).child(self.icon(IconName::Close, 14.0, colour.text_weak)).on_press(cx.listener(
                        move |view, _: &ClickEvent, _, cx| {
                            view.attached.retain(|attachment| attachment.id != id);
                            view.refused = None;
                            cx.notify();
                        },
                    )))
            }));
            div().flex().flex_col().gap(size.s4).child(chips).children(left)
        })
    }

    /// The key that adds files, beside the box.
    pub fn attach_key(&self, cx: &mut Context<Self>) -> impl IntoElement {
        self.glyph_of("attach", IconName::Paperclip, 16.0, self.theme.colour.text_strong, self.language.attach()).on_press(cx.listener(|view, _: &ClickEvent, _, cx| view.pick_files(cx)))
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
    fn a_picture_keeps_its_shape_in_its_room_and_is_never_drawn_larger_than_it_is() {
        assert_eq!([(960.0, 160.0), (100.0, 640.0), (40.0, 30.0)].map(|(width, height)| super::fitted(width, height)), [(480.0, 80.0), (50.0, 320.0), (40.0, 30.0)]);
    }

    #[test]
    fn a_picture_is_known_by_its_first_bytes_and_a_size_reads_as_words() {
        assert_eq!(format(b"\x89PNG\r\n"), Some(ImageFormat::Png));
        assert_eq!(format(b"RIFF1234WEBPVP8 "), Some(ImageFormat::Webp));
        assert_eq!([ImageFormat::Png, ImageFormat::Svg].map(super::extension), ["png", "svg"]);
        assert_eq!((format(b"%PDF-1.7"), format(b"")), (None, None));
        assert_eq!([12, 4_200, 48_000, 104_857_600].map(|bytes| size_words(bytes, Language::English)), ["12 B", "4.2 KB", "48 KB", "105 MB"]);
    }
}
