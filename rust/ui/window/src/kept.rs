//! A file he saves from this window: where it went, over the page, with what he can do next (open it, see it in its folder,
//! put it elsewhere), or why it did not and where else it can go. One place for all of them, whichever screen gave the file; it
//! moves nothing and stays until he closes it or saves another. The folder and « ask me each time » are the app's own choice
//! (`galaius_ui_core::platform::saved`). A browser tab saves by itself and says so itself.

use galaius_ui_core::client::Error;
use gpui_kit::*;

use galaius_ui_core::platform::Here;

/// `bytes` as a file of his named `name`. None: he has no such file (he chose no place, or it could not be written: the line
/// says why, and holds it for another place).
#[cfg(target_family = "wasm")]
pub async fn keep(here: Here, name: String, bytes: Vec<u8>, _: &mut AsyncApp) -> Result<Option<Held>, Error> {
    use galaius_ui_core::platform::Platform as _;
    here.hand(&name, bytes).map(|()| Some(Held))
}

/// The browser has it.
#[cfg(target_family = "wasm")]
pub struct Held;

#[cfg(target_family = "wasm")]
impl Held {
    pub fn open(&self) {}
}

#[cfg(not(target_family = "wasm"))]
pub use native::{keep, line};

#[cfg(not(target_family = "wasm"))]
mod native {
    use std::path::{Path, PathBuf};
    use std::sync::Arc;
    use std::time::{Duration, Instant};

    use galaius_ui_core::platform::saved::{self, Choice, Why};
    use gpui_kit::assets::IconName;
    use gpui_kit::prelude::*;

    use super::{Error, Here, *};
    use crate::kit::{Drawn, Pressed as _};
    use crate::words::Language;

    /// The same file saved again within this time is the one he has.
    const AGAIN: Duration = Duration::from_secs(60);
    const WIDE: f32 = 432.0;

    /// The file, where it is on his computer.
    pub struct Held(PathBuf);

    impl Held {
        pub fn open(&self) {
            let _ = saved::open(&self.0);
        }
    }

    enum Went {
        To { path: PathBuf, again: bool, unmoved: bool },
        Not { bytes: Arc<Vec<u8>>, why: Why },
    }

    struct Last {
        name: String,
        went: Went,
        at: Instant,
    }

    /// The last file he saved, while its line stands.
    #[derive(Default)]
    struct Saved {
        last: Option<Last>,
        shut: bool,
    }

    impl Global for Saved {}

    fn say(name: &str, went: Went, cx: &mut AsyncApp) {
        cx.update(|cx| {
            *cx.default_global::<Saved>() = Saved { last: Some(Last { name: name.to_owned(), went, at: Instant::now() }), shut: false };
            cx.refresh_windows();
        });
    }

    /// Where he wants it, from `folder`; None: he closed the choice.
    async fn asked(folder: Option<PathBuf>, name: &str, cx: &mut AsyncApp) -> Option<PathBuf> {
        let chosen = cx.update(|cx| cx.prompt_for_new_path(&folder.unwrap_or_default(), Some(name))).await;
        match chosen {
            Ok(Ok(path)) => path,
            Ok(Err(why)) => {
                log::warn!("no window to choose a place: {why}");
                None
            }
            Err(_) => None,
        }
    }

    pub async fn keep(_: Here, name: String, bytes: Vec<u8>, cx: &mut AsyncApp) -> Result<Option<Held>, Error> {
        let (choice, name, bytes) = (Choice::recalled(), saved::plain_name(&name), Arc::new(bytes));
        let to = if choice.ask {
            let Some(to) = asked(choice.start(), &name, cx).await else { return Ok(None) };
            Some(to)
        } else {
            None
        };
        let before = cx.update(|cx| {
            let last = cx.default_global::<Saved>().last.as_ref()?;
            match &last.went {
                Went::To { path, .. } if last.name == name && last.at.elapsed() < AGAIN => Some(path.clone()),
                _ => None,
            }
        });
        let wrote = cx
            .background_executor()
            .spawn({
                let (name, bytes) = (name.clone(), bytes.clone());
                async move {
                    if let Some(to) = to {
                        return put(&to, &bytes).map(|()| (to, false));
                    }
                    if let Some(path) = before.filter(|path| std::fs::read(path).is_ok_and(|held| held == *bytes)) {
                        return Ok((path, true));
                    }
                    choice.folder().and_then(|folder| saved::write(&folder, &name, &bytes)).map(|path| (path, false))
                }
            })
            .await;
        Ok(match wrote {
            Ok((path, again)) => {
                say(&name, Went::To { path: path.clone(), again, unmoved: false }, cx);
                Some(Held(path))
            }
            Err(why) => {
                say(&name, Went::Not { bytes, why }, cx);
                None
            }
        })
    }

    /// `bytes` at the very place he gave: what stood there goes once they are whole beside it.
    fn put(to: &Path, bytes: &[u8]) -> Result<(), Why> {
        let beside = to.with_file_name(format!(".galaius-{}", std::process::id()));
        let done = std::fs::write(&beside, bytes).and_then(|()| std::fs::rename(&beside, to));
        done.map_err(|error| {
            let _ = std::fs::remove_file(&beside);
            Why::of(&error)
        })
    }

    /// « Save elsewhere… »: the file moves there, or is written there at last.
    fn elsewhere(cx: &mut App) {
        let Some(last) = cx.default_global::<Saved>().last.as_ref() else { return };
        let name = last.name.clone();
        let (from, bytes) = match &last.went {
            Went::To { path, .. } => (Some(path.clone()), None),
            Went::Not { bytes, .. } => (None, Some(bytes.clone())),
        };
        cx.spawn(async move |cx| {
            let start = from.as_ref().and_then(|path| path.parent().map(Path::to_owned)).or_else(|| Choice::recalled().start());
            let named = from.as_ref().and_then(|path| path.file_name()).map_or_else(|| name.clone(), |name| name.to_string_lossy().into_owned());
            let Some(to) = asked(start, &named, cx).await else { return };
            let went = cx
                .background_executor()
                .spawn(async move {
                    match (from, bytes) {
                        (Some(from), _) => match saved::moved(&from, &to) {
                            Ok(()) => Went::To { path: to, again: false, unmoved: false },
                            Err(_) => Went::To { path: from, again: false, unmoved: true },
                        },
                        (None, bytes) => {
                            let bytes = bytes.unwrap_or_default();
                            match put(&to, &bytes) {
                                Ok(()) => Went::To { path: to, again: false, unmoved: false },
                                Err(why) => Went::Not { bytes, why },
                            }
                        }
                    }
                })
                .await;
            say(&name, went, cx);
        })
        .detach();
    }

    fn close(cx: &mut App) {
        let saved = cx.default_global::<Saved>();
        saved.shut = true;
        // Bytes with no place are let go; a file that has one is remembered, to know it again.
        if matches!(saved.last, Some(Last { went: Went::Not { .. }, .. })) {
            saved.last = None;
        }
        cx.refresh_windows();
    }

    galaius_ui_core::words! {
        pub trait Says {
            in_downloads: "Enregistré dans Téléchargements", "Saved in Downloads";
            in_folder: "Enregistré dans {}", "Saved in {}";
            again_downloads: "Déjà enregistré dans Téléchargements", "Already saved in Downloads";
            again_folder: "Déjà enregistré dans {}", "Already saved in {}";
            unmoved: "Impossible de le mettre là. Toujours à sa place", "Could not be put there. Still where it was";
            no_folder: "Pas encore enregistré : le dossier manque ou est protégé", "Not saved yet: its folder is missing or locked";
            full: "Non enregistré : le disque est plein", "Not saved: the disk is full";
            open: "Ouvrir", "Open";
            show: "Voir dans le dossier", "Show in folder";
            elsewhere: "Enregistrer ailleurs…", "Save elsewhere…";
            close: "Fermer", "Close";
        }
    }

    /// The line of the last file he saved, over the page, under its head: no key of the page is behind it.
    pub fn line(of: &impl Drawn, language: Language, window: &Window, cx: &App) -> Option<AnyElement> {
        let saved = cx.try_global::<Saved>().filter(|saved| !saved.shut)?;
        let last = saved.last.as_ref()?;
        let (size, colour) = (of.theme().size, of.theme().colour);
        let key = |id: &'static str, words: &'static str, first: bool| of.button(id, words, false).h(px(32.0)).px(size.s12).flex_none().when(!first, |key| key.border_color(gpui_kit::transparent_black()));
        let (well, name, words, path) = match &last.went {
            Went::To { path, again, unmoved } => {
                let folder = path.parent().unwrap_or(path);
                let place = folder.file_name().unwrap_or(folder.as_os_str()).to_string_lossy();
                let words = match (Choice::downloads(folder), again) {
                    _ if *unmoved => language.unmoved().to_owned(),
                    (true, false) => language.in_downloads().to_owned(),
                    (true, true) => language.again_downloads().to_owned(),
                    (false, false) => language.in_folder().replace("{}", &place),
                    (false, true) => language.again_folder().replace("{}", &place),
                };
                (true, path.file_name().unwrap_or_default().to_string_lossy().into_owned(), words, Some(path.clone()))
            }
            Went::Not { why, .. } => (false, last.name.clone(), if *why == Why::Full { language.full() } else { language.no_folder() }.to_owned(), None),
        };
        let opens = path.as_ref().is_some_and(|path| saved::opens(path));
        let (to_open, to_show) = (path.clone(), path.clone());
        let keys = div()
            .flex()
            .flex_wrap()
            .gap(size.s8)
            .children(to_open.filter(|_| opens).map(|path| key("saved-open", language.open(), true).on_press(move |_, _, _| drop(saved::open(&path)))))
            .children(to_show.map(|path| key("saved-show", language.show(), !opens).on_press(move |_, _, _| drop(saved::show(&path)))))
            .child(key("saved-elsewhere", language.elsewhere(), !well).on_press(|_, _, cx| elsewhere(cx)));
        let head = div()
            .flex()
            .items_start()
            .gap(size.s8)
            .child(div().flex_none().pt(px(3.0)).child(of.icon(if well { IconName::Check } else { IconName::TriangleAlert }, 16.0, if well { colour.success } else { colour.danger })))
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .child(div().font_weight(FontWeight::BOLD).text_color(colour.text_strong).child(name))
                    .child(div().text_color(if well { colour.text_weak } else { colour.danger }).child(words)),
            )
            .child(of.glyph("saved-close", IconName::X, language.close()).on_press(|_, _, cx| close(cx)));
        let wide = px(WIDE).min(window.viewport_size().width - size.s32);
        let card = div().id("saved").occlude().keeps_presses().w(wide).p(size.s12).flex().flex_col().gap(size.s8).rounded(size.radius_shell).border_1().border_color(colour.border).shadow_lg().bg(colour.panel).child(head).child(keys);
        Some(div().absolute().top(px(80.0)).right(size.s16).child(card).into_any_element())
    }
}
