//! A UI's own words, each written once in both languages (`words!`), and the language it speaks: its person's
//! (`Account::locale`), and before they are known the place's own.

/// The language of the app's own words.
#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub enum Language {
    French,
    English,
}

impl Language {
    /// `tag` as a page or the system names a language (`fr-FR`, `fr_FR.UTF-8`): French when it starts so, else English,
    /// the platform's own rule.
    pub fn of(tag: &str) -> Self {
        if tag.trim().to_ascii_lowercase().starts_with("fr") {
            Self::French
        } else {
            Self::English
        }
    }

    /// The system's: the first of `LANGUAGE`, `LC_ALL`, `LC_MESSAGES`, `LANG` that names one.
    pub fn system() -> Self {
        Self::first(["LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"].into_iter().filter_map(|name| std::env::var(name).ok()))
    }

    fn first(named: impl IntoIterator<Item = String>) -> Self {
        named.into_iter().find(|value| !value.trim().is_empty()).map_or(Self::English, |value| Self::of(&value))
    }

    /// The word for `count` things: one, or several.
    pub fn counted(self, count: usize, one: &'static str, several: &'static str) -> String {
        // French counts none as one, English as several.
        let alone = count == 1 || (count == 0 && self == Self::French);
        (if alone { one } else { several }).replace("{}", &count.to_string())
    }

    /// As an address or a file names it.
    pub fn tag(self) -> &'static str {
        match self {
            Self::French => "fr",
            Self::English => "en",
        }
    }
}

/// The letters of Latin that are another with a mark on it, by the one they are without it.
const MARKED: [(&str, char); 8] = [("àâäáãå", 'a'), ("éèêë", 'e'), ("îïíì", 'i'), ("ôöóòõ", 'o'), ("ûüúù", 'u'), ("ç", 'c'), ("ñ", 'n'), ("ýÿ", 'y')];

/// `letter` without its mark.
pub fn unmarked(letter: char) -> char {
    let small = letter.to_lowercase().next().unwrap_or(letter);
    match MARKED.iter().find(|(marked, _)| marked.contains(small)) {
        Some((_, plain)) if small == letter => *plain,
        Some((_, plain)) => plain.to_ascii_uppercase(),
        None => letter,
    }
}

/// `words` as they are looked for: case and accents aside.
pub fn plain(words: &str) -> String {
    words.chars().map(unmarked).flat_map(char::to_lowercase).collect()
}

/// `id` as words: « makeFolder », « make_folder » → « Make folder ».
pub fn spoken(id: &str) -> String {
    let (mut words, mut before) = (String::new(), ' ');
    for letter in id.chars() {
        if letter.is_uppercase() && before.is_lowercase() {
            words.push(' ');
        }
        words.extend(if matches!(letter, '_' | '-' | '.') { ' ' } else { letter }.to_lowercase());
        before = letter;
    }
    let words = words.split_whitespace().collect::<Vec<_>>().join(" ");
    let mut letters = words.chars();
    letters.next().map_or_else(|| id.to_owned(), |first| first.to_uppercase().chain(letters).collect())
}

/// A UI's words as a trait of `Language`: each its name, then French, then English.
#[macro_export]
macro_rules! words {
    ($(#[$doc:meta])* $vis:vis trait $trait:ident { $($name:ident: $french:literal, $english:literal;)* }) => {
        $(#[$doc])*
        $vis trait $trait: Copy {
            $(fn $name(self) -> &'static str;)*

            /// Every word, in this language (the tests read them all).
            #[cfg(test)]
            fn all(self) -> Vec<(&'static str, &'static str)>;
        }

        impl $trait for $crate::words::Language {
            $(fn $name(self) -> &'static str {
                match self {
                    Self::French => $french,
                    Self::English => $english,
                }
            })*

            #[cfg(test)]
            fn all(self) -> Vec<(&'static str, &'static str)> {
                vec![$((stringify!($name), self.$name())),*]
            }
        }

        // By its whole name: a drawing kit brings a `test` of its own.
        #[cfg(test)]
        #[::core::prelude::v1::test]
        fn every_word_exists_in_both_languages() {
            use $crate::words::Language::{English, French};
            for ((name, one), (_, other)) in $trait::all(French).iter().zip(&$trait::all(English)) {
                assert!(!one.trim().is_empty() && !other.trim().is_empty(), "{name}");
                assert_eq!(one.matches("{}").count(), other.matches("{}").count(), "{name}");
            }
        }
    };
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_id_reads_as_words() {
        assert_eq!(["makeFolder", "research-scientist", "readURL", "__"].map(super::spoken), ["Make folder", "Research scientist", "Read url", "__"]);
    }

    #[test]
    fn french_where_the_page_or_the_system_says_so_english_elsewhere() {
        assert_eq!(Language::of("fr-FR"), Language::French);
        assert_eq!(Language::of("fr_FR.UTF-8"), Language::French);
        assert_eq!(Language::of(" FR "), Language::French);
        assert_eq!(Language::of("en-US"), Language::English);
        assert_eq!(Language::of("de"), Language::English);
        assert_eq!(Language::of(""), Language::English);
        // The first variable that names a language decides; an empty one names none.
        assert_eq!(Language::first(["".to_owned(), "fr_FR.UTF-8".to_owned(), "en_US.UTF-8".to_owned()]), Language::French);
        assert_eq!(Language::first(["en_GB:fr".to_owned(), "fr_FR.UTF-8".to_owned()]), Language::English);
        assert_eq!(Language::first([]), Language::English);
    }

    #[test]
    fn words_are_found_whatever_their_case_and_accents() {
        assert_eq!((plain("Écrits Ça"), unmarked('É'), unmarked('ñ'), unmarked('z')), ("ecrits ca".into(), 'E', 'n', 'z'));
    }

    #[test]
    fn none_is_one_in_french_and_several_in_english() {
        let said = |language: Language, count| language.counted(count, "{} step", "{} steps");
        assert_eq!((said(Language::French, 0), said(Language::English, 0), said(Language::English, 1), said(Language::French, 2)), ("0 step".into(), "0 steps".into(), "1 step".into(), "2 steps".into()));
    }
}
