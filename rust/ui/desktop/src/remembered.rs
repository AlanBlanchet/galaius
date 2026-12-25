//! What the app remembers of him between starts, one word per file in its own folder: the theme and the language the
//! platform last drew in, the screens he chose.

use std::path::PathBuf;

use galaius_ui_core::tokens::Theme;

use crate::words::Language;

/// Where the app keeps what is its own: the web view's copy, his place, what it remembers.
pub fn data_folder() -> Option<PathBuf> {
    Some(dirs::data_dir()?.join("galaius").join("desktop"))
}

pub trait Remembered: Copy + PartialEq {
    /// Its file in the app's folder.
    const FILE: &'static str;

    /// `word` as this file or a page writes it; None: nothing was ever said.
    fn of(word: Option<&str>) -> Self;

    fn word(self) -> &'static str;

    /// As the last start left it.
    fn recalled() -> Self {
        Self::of(data_folder().and_then(|folder| std::fs::read_to_string(folder.join(Self::FILE)).ok()).as_deref().map(str::trim))
    }

    /// `said` from now on, written down when it is new.
    fn becomes(&mut self, said: Self) {
        if *self != said {
            *self = said;
            if let Some(folder) = data_folder() {
                let _ = std::fs::write(folder.join(Self::FILE), said.word());
            }
        }
    }
}

impl Remembered for Theme {
    const FILE: &'static str = "theme";

    fn of(word: Option<&str>) -> Self {
        if word == Some(Self::Dark.name()) { Self::Dark } else { Self::Light }
    }

    fn word(self) -> &'static str {
        self.name()
    }
}

/// The platform's own, as its last page said it; before any page, the system's.
impl Remembered for Language {
    const FILE: &'static str = "language";

    fn of(word: Option<&str>) -> Self {
        word.filter(|tag| !tag.trim().is_empty()).map_or_else(Self::system, Self::of)
    }

    fn word(self) -> &'static str {
        self.tag()
    }
}

/// Which screens the app shows him.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Screens {
    /// The platform's page, in the system's web view.
    Web,
    /// The same platform drawn by this program, in a window of its own.
    Rust,
}

impl Remembered for Screens {
    const FILE: &'static str = "screens";

    fn of(word: Option<&str>) -> Self {
        if word == Some(Self::Rust.word()) { Self::Rust } else { Self::Web }
    }

    fn word(self) -> &'static str {
        match self {
            Self::Web => "web",
            Self::Rust => "rust",
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_choice_reads_back_as_written_and_nothing_said_is_the_web_page() {
        fn back<T: Remembered + std::fmt::Debug>(every: &[T]) {
            for one in every {
                assert_eq!(T::of(Some(one.word())), *one);
            }
        }
        back(&[Screens::Web, Screens::Rust]);
        back(&[Theme::Dark, Theme::Light]);
        back(&[Language::French, Language::English]);
        assert_eq!((Screens::of(None), Screens::of(Some("other"))), (Screens::Web, Screens::Web));
    }
}
