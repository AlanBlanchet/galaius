//! A file he reads, wherever the server keeps it: a document's pages, a picture, a table, words. One view for a news, a
//! conversation and a project's files; what holds it scrolls it.

use std::cell::Cell;
use std::rc::Rc;

use chrono::{DateTime, Utc};
use galaius_ui_core::api::Bytes;
use galaius_ui_core::client::Error;
use galaius_ui_core::file::{ending, rows, Body as Office, Drawing, Shown};
use galaius_ui_core::platform::Here;
use gpui_kit::assets::IconName;
use gpui_kit::component::text::TextView;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::files::{format, size_words};
use crate::kept;
use crate::kit::{Drawn, Pressed as _};
use crate::shell::{Here as Shell, Playing, Shell as _};
use crate::theme::Theme;
use crate::view::{faithful, HisReads};
use crate::words::{Language, Words as _};

mod over;
mod long;
mod pages;
mod says;
mod table;

pub use long::pinned;
pub use over::{Closed, Over};
use pages::{Page, Pages, Unread};
use says::Says as _;
use table::Table;

/// The lines of a text drawn at once, and more on a press.
pub const LINES: usize = 600;
/// The kit draws a vector picture with this many pixels for each of its own.
const VECTOR: f32 = 2.0;
/// How wide a document's page is at most.
const PAPER: f32 = 840.0;
/// A text is read this far: the rest is in the file he downloads.
const TEXT: usize = 1024 * 1024;

/// A file, and what asks for its bytes.
#[derive(Debug, Clone, PartialEq)]
pub struct File {
    pub name: String,
    pub bytes: Bytes,
    pub size: Option<u64>,
    /// When it was last written, where that is known: written since, it is another file to read.
    pub at: Option<DateTime<Utc>>,
    /// What asks for it as the server draws it: an office file of a project.
    pub drawn: Option<Bytes>,
}

/// What reads it, and how it is drawn.
#[derive(Clone)]
pub struct With {
    pub here: Here,
    pub theme: Theme,
    pub language: Language,
    pub reads: HisReads,
}

enum Body {
    Reading,
    /// Why it is not here; whether asking again may bring it.
    Missing(SharedString, bool),
    /// Nothing here draws it: how much it weighs.
    Facts(Option<u64>),
    Pages(Entity<Pages>),
    Table(Table),
    /// A workbook's sheets by name, each with whether it holds more, and the one he is on.
    Book(Vec<(String, Table, bool)>, usize),
    /// A document of the server's drawing, and whether the file holds more.
    Document(SharedString, bool),
    /// A sound or a film in its player, or what this computer plays it with.
    Plays(Option<Playing>),
    /// Words, whether they are a document's, whether the file holds more, and the lines drawn.
    Words { words: String, prose: bool, cut: bool, lines: usize },
}

/// A press he made on it whose answer is not there yet, or was no.
enum Saving {
    Rest,
    Going,
    Refused(&'static str),
}

pub struct Reader {
    with: With,
    file: File,
    body: Body,
    saving: Saving,
    /// What scrolls it, and how much of its top other keys take.
    scroll: ScrollHandle,
    under: Rc<Cell<f32>>,
    reading: Task<()>,
}

impl Drawn for Reader {
    fn theme(&self) -> &Theme {
        &self.with.theme
    }
}

/// Why a file did not come, and whether asking again may bring it.
fn why(error: &Error, language: Language) -> (&'static str, bool) {
    match error.status() {
        Some(404) => (language.not_kept(), false),
        Some(403) => (language.not_his(), false),
        Some(_) => (language.pc_off(), true),
        None => (language.server_silent(), true),
    }
}

/// The icon of a file, by its name.
pub fn icon(name: &str) -> IconName {
    match (Shown::of(name), ending(name).as_str()) {
        (Shown::Picture, _) | (_, "heic" | "tif" | "tiff" | "psd") => IconName::Image,
        (Shown::Table(_), _) | (_, "xlsx" | "xlsm" | "xls" | "parquet" | "db" | "sqlite") => IconName::Database,
        (Shown::Prose | Shown::Pdf | Shown::Office, _) | (_, "txt" | "log") => IconName::FileText,
        (_, "zip" | "gz" | "tar" | "7z") => IconName::Archive,
        _ => IconName::File,
    }
}

/// `words` as a block of code: its fence longer than any they hold.
pub fn fenced(words: &str, language: &str) -> String {
    let held = words.split(|letter| letter != '`').map(str::len).max().unwrap_or_default();
    let fence = "`".repeat(held.max(2) + 1);
    format!("{fence}{language}\n{words}\n{fence}")
}

/// The first `lines` lines of `words`, and whether there are more.
pub fn first_lines(words: &str, lines: usize) -> (&str, bool) {
    words.match_indices('\n').nth(lines.saturating_sub(1)).map_or((words, false), |(end, _)| (&words[..end], end + 1 < words.len()))
}

impl Reader {
    pub fn new(file: File, with: With, scroll: ScrollHandle, under: Rc<Cell<f32>>, window: &mut Window, cx: &mut Context<Self>) -> Self {
        let mut reader = Self { with, file, body: Body::Reading, saving: Saving::Rest, scroll, under, reading: Task::ready(()) };
        reader.read(window, cx);
        reader
    }

    pub fn file(&self) -> &File {
        &self.file
    }

    pub fn dress(&mut self, theme: Theme, language: Language, cx: &mut Context<Self>) {
        (self.with.theme, self.with.language) = (theme, language);
        if let Body::Pages(pages) = &self.body {
            pages.update(cx, |pages, _| pages.dress(self.with.theme.clone(), language));
        }
        cx.notify();
    }

    fn read(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let shown = Shown::of(&self.file.name);
        let film = matches!(shown, Shown::Sound | Shown::Video);
        if film && !Shell::plays() {
            self.body = Body::Plays(None);
            return cx.notify();
        }
        let asked = match &self.file.drawn {
            Some(drawn) => drawn.clone(),
            None if shown.anywhere() => self.file.bytes.clone(),
            None => {
                self.body = Body::Facts(self.file.size);
                return cx.notify();
            }
        };
        self.body = Body::Reading;
        let asked = self.with.reads.ask(asked);
        self.reading = cx.spawn_in(window, async move |reader, cx| {
            let answer = asked.await;
            let answer = match answer {
                // A picture is decoded beside the window.
                Ok(bytes) if shown == Shown::Picture => {
                    let (size, picture) = (bytes.len() as u64, format(&bytes).map(|format| Image::from_bytes(format, bytes)));
                    let drawer = cx.update(|_, cx| cx.svg_renderer());
                    let drawn = match picture.zip(drawer.ok()) {
                        Some((picture, drawer)) => cx.background_executor().spawn(async move { picture.to_image_data(drawer).ok().map(Page::picture) }).await,
                        None => None,
                    };
                    Ok((size, drawn, Vec::new()))
                }
                Ok(bytes) => Ok((bytes.len() as u64, None, bytes)),
                Err(error) => Err(error),
            };
            let _ = reader.update_in(cx, |reader, window, cx| {
                reader.body = match answer {
                    Ok((size, drawn, bytes)) => reader.body_of(shown, size, drawn, bytes, window, cx),
                    Err(error) => {
                        let (words, again) = why(&error, reader.with.language);
                        Body::Missing(words.into(), again)
                    }
                };
                cx.notify();
            });
        });
        cx.notify();
    }

    fn body_of(&self, shown: Shown, size: u64, picture: Option<Vec<Page>>, mut bytes: Vec<u8>, window: &mut Window, cx: &mut Context<Self>) -> Body {
        let (theme, language, scroll, under) = (self.with.theme.clone(), self.with.language, self.scroll.clone(), self.under.clone());
        if let Some(picture) = picture {
            return Body::Pages(cx.new(|cx| Pages::picture(picture, if ending(&self.file.name) == "svg" { VECTOR } else { 1.0 }, theme, language, scroll, under, window, cx)));
        }
        if shown == Shown::Pdf {
            let pages = cx.new(|cx| Pages::open(bytes, theme, language, scroll, under, window, cx));
            cx.subscribe(&pages, |reader, _, _: &Unread, cx| {
                reader.body = Body::Missing(reader.with.language.no_pdf().into(), false);
                cx.notify();
            })
            .detach();
            return Body::Pages(pages);
        }
        if shown == Shown::Office {
            return self.drawing(&bytes);
        }
        if matches!(shown, Shown::Sound | Shown::Video) {
            return Body::Plays(Shell::play(&self.file.name, bytes, shown == Shown::Video));
        }
        // A zero byte: no text, whatever its name says.
        if !shown.text() || bytes.iter().take(TEXT).any(|byte| *byte == 0) {
            return Body::Facts(Some(size));
        }
        let cut = bytes.len() > TEXT;
        bytes.truncate(TEXT);
        let words = String::from_utf8(bytes).unwrap_or_else(|why| String::from_utf8_lossy(why.as_bytes()).into_owned());
        match shown {
            Shown::Table(separator) => Body::Table(Table::new(rows(&words, separator))),
            _ => Body::Words { words, prose: shown == Shown::Prose, cut, lines: LINES },
        }
    }

    /// An office file, as its server drew it.
    fn drawing(&self, answer: &[u8]) -> Body {
        let language = self.with.language;
        let Ok(drawing) = serde_json::from_slice::<Drawing>(answer) else { return Body::Missing(language.undrawn().into(), true) };
        match drawing.body {
            Some(Office::Document { html, truncated }) => Body::Document(html.into(), truncated),
            Some(Office::Book { sheets }) if !sheets.is_empty() => Body::Book(sheets.into_iter().map(|sheet| (sheet.name, Table::new(sheet.rows), sheet.truncated)).collect(), 0),
            Some(Office::None { reason }) if reason == "too_large" => Body::Missing(language.too_heavy().into(), false),
            _ if drawing.state != "ready" && !drawing.said.is_empty() => Body::Missing(drawing.said.into(), true),
            _ => Body::Missing(language.undrawn().into(), false),
        }
    }

    /// The file handed to him, whole; `plays`: then opened in his player, as the key he pressed says.
    fn save(&mut self, plays: bool, cx: &mut Context<Self>) {
        if matches!(self.saving, Saving::Going) {
            return;
        }
        self.saving = Saving::Going;
        let (asked, here, name) = (self.with.reads.ask(self.file.bytes.clone()), self.with.here, self.file.name.clone());
        cx.spawn(async move |reader, cx| {
            let handed = match asked.await {
                Ok(bytes) => kept::keep(here, name, bytes, cx).await,
                Err(error) => Err(error),
            };
            if let (true, Ok(Some(held))) = (plays, &handed) {
                held.open();
            }
            let _ = reader.update(cx, |reader, cx| {
                reader.saving = match handed {
                    Ok(_) => Saving::Rest,
                    Err(error) => Saving::Refused(why(&error, reader.with.language).0),
                };
                cx.notify();
            });
        })
        .detach();
        cx.notify();
    }

    /// The key that hands it over; why it could not, beside it.
    pub fn save_key(&self, cx: &mut Context<Self>) -> Div {
        let (size, colour, language) = (self.with.theme.size, self.with.theme.colour, self.with.language);
        let going = matches!(self.saving, Saving::Going);
        let icon = if going { self.turning(16.0, colour.text_strong) } else { self.icon(IconName::Download, 16.0, colour.text_strong).into_any_element() };
        let key = self.button("save", "", false).h(px(36.0)).px(size.s12).flex_none().when(going, |key| key.opacity(0.6)).child(div().mr(size.s8).child(icon)).child(language.download()).on_press(cx.listener(|reader, _: &ClickEvent, _, cx| reader.save(false, cx)));
        div()
            .flex_none()
            .flex()
            .items_center()
            .gap(size.s8)
            .children(match self.saving {
                Saving::Refused(why) => Some(div().text_color(colour.danger).child(why)),
                _ => None,
            })
            .child(key)
    }

    fn quiet(&self, words: impl Into<SharedString>) -> Div {
        div().text_color(self.with.theme.colour.text_weak).child(words.into())
    }
}

impl Render for Reader {
    fn render(&mut self, _: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour, language) = (self.with.theme.size, self.with.theme.colour, self.with.language);
        match &self.body {
            Body::Reading => div().w_full().h(px(208.0)).overflow_hidden().child(self.places(52.0)).into_any_element(),
            Body::Missing(why, again) => div()
                .flex()
                .items_center()
                .gap(size.s12)
                .child(self.icon(IconName::TriangleAlert, 16.0, colour.warning))
                .child(why.clone())
                .when(*again, |line| line.child(self.link("again", language.retry()).on_press(cx.listener(|reader, _: &ClickEvent, window, cx| reader.read(window, cx)))))
                .into_any_element(),
            Body::Facts(weight) => {
                let ending = ending(&self.file.name).to_uppercase();
                let facts = [Some(ending).filter(|ending| !ending.is_empty()), weight.map(|weight| size_words(weight, language))];
                div().flex().flex_col().gap(size.s4).child(div().text_color(colour.text_strong).child(facts.into_iter().flatten().collect::<Vec<_>>().join(" · "))).child(self.quiet(language.not_shown())).into_any_element()
            }
            Body::Pages(pages) => pages.clone().into_any_element(),
            Body::Plays(Some(playing)) => playing.draw(&self.scroll),
            Body::Plays(None) => {
                let key = self.button("play", "", true).h(px(36.0)).px(size.s12).child(self.icon(IconName::Play, 16.0, colour.on_primary).mr(size.s8)).child(language.play()).when(matches!(self.saving, Saving::Going), |key| key.opacity(0.6)).on_press(cx.listener(|reader, _: &ClickEvent, _, cx| reader.save(true, cx)));
                div().flex().flex_wrap().items_center().gap(size.s12).child(key).child(self.quiet(language.played_by())).into_any_element()
            }
            Body::Document(html, more) => {
                let page = div().w_full().max_w(px(PAPER)).mx_auto().p(size.s32).bg(colour.panel).border_1().border_color(colour.border_weak).text_color(colour.text).child(TextView::html("document", html.clone()).selectable(true));
                div().w_full().flex().flex_col().gap(size.s12).child(page).children(more.then(|| self.quiet(language.only_first()))).into_any_element()
            }
            Body::Book(sheets, on) => {
                let tabs = sheets.iter().enumerate().map(|(at, (name, ..))| {
                    let lit = at == *on;
                    self.button(("sheet", at), name.clone(), false).h(px(32.0)).px(size.s12).when(lit, |tab| tab.bg(colour.primary_ground).border_color(colour.primary_border)).on_press(cx.listener(move |reader, _: &ClickEvent, _, cx| {
                        if let Body::Book(_, on) = &mut reader.body {
                            *on = at;
                        }
                        cx.notify();
                    }))
                });
                let (_, table, more) = &sheets[(*on).min(sheets.len() - 1)];
                div()
                    .w_full()
                    .flex()
                    .flex_col()
                    .gap(size.s12)
                    .when(sheets.len() > 1, |book| book.child(div().flex().flex_wrap().gap(size.s8).children(tabs)))
                    .child(table.draw(&self.with.theme, &self.scroll, self.under.get()))
                    .children(more.then(|| self.quiet(language.only_first())))
                    .into_any_element()
            }
            Body::Table(table) => table.draw(&self.with.theme, &self.scroll, self.under.get()).into_any_element(),
            Body::Words { words, prose, cut, lines } => {
                let (shown, more) = first_lines(words, *lines);
                let shown = if *prose { faithful(shown) } else { fenced(shown, "") };
                let more = more.then(|| {
                    div().flex().child(self.button("more", language.see_more(), false).h(px(36.0)).on_press(cx.listener(|reader, _: &ClickEvent, _, cx| {
                        if let Body::Words { lines, .. } = &mut reader.body {
                            *lines += LINES;
                        }
                        cx.notify();
                    })))
                });
                let cut = (*cut && more.is_none()).then(|| self.quiet(language.only_first()));
                div().w_full().flex().flex_col().gap(size.s12).child(div().w_full().min_w_0().text_color(colour.text).child(TextView::markdown("words", shown).selectable(true))).children(more).children(cut).into_any_element()
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{fenced, first_lines};

    #[test]
    fn code_that_holds_a_fence_stays_whole() {
        assert_eq!(fenced("a", "rust"), "```rust\na\n```");
        assert_eq!(fenced("```\nb\n```", ""), "````\n```\nb\n```\n````");
    }

    #[test]
    fn a_long_text_shows_its_first_lines_and_says_there_are_more() {
        assert_eq!([first_lines("a\nb\nc", 2), first_lines("a\nb\n", 2), first_lines("a", 2), first_lines("", 2)], [("a\nb", true), ("a\nb", false), ("a", false), ("", false)]);
    }
}
