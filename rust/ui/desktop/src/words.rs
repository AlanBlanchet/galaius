//! The app's own words, each written once in both languages. The app speaks the platform's language: the page says the
//! one it drew in (the browser's, as on the site), kept for the next start; before any page, the system's.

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

    /// As an address or a file names it.
    pub fn tag(self) -> &'static str {
        match self {
            Self::French => "fr",
            Self::English => "en",
        }
    }
}

/// Each of the app's words: its name, then French, then English.
macro_rules! words {
    ($($name:ident: $french:literal, $english:literal;)*) => {
        impl Language {
            $(pub fn $name(self) -> &'static str {
                match self {
                    Self::French => $french,
                    Self::English => $english,
                }
            })*

            /// Every word, in this language (the tests read them all).
            #[cfg(test)]
            fn all(self) -> Vec<(&'static str, &'static str)> {
                vec![$((stringify!($name), self.$name())),*]
            }
        }
    };
}

words! {
    sign_in_title: "Connexion à Galaius", "Sign in to Galaius";
    sign_in_words: "Autorisez cette fenêtre dans la page Galaius ouverte dans votre navigateur.", "Allow this window in the Galaius page opened in your browser.";
    reopen: "Rouvrir la page", "Open the page again";
    copy: "Copier le lien", "Copy the link";
    by_password: "Se connecter avec un mot de passe", "Sign in with a password";
    failed_title: "Connexion impossible", "Sign-in failed";
    retry: "Réessayer", "Try again";
    no_answer_title: "Galaius ne répond pas", "Galaius is not answering";
    no_answer_words: "Vérifiez votre connexion à Internet. Un nouvel essai se fait tout seul dans quelques secondes.", "Check your Internet connection. Another try starts by itself in a few seconds.";
    no_browser: "Le navigateur n’a pas répondu, ou Galaius n’est pas joignable. Vérifiez votre connexion puis réessayez.", "The browser did not answer, or Galaius cannot be reached. Check your connection, then try again.";
    refused: "Galaius a refusé cette connexion. Réessayez depuis cette fenêtre.", "Galaius refused this sign-in. Try again from this window.";
    unreadable: "Galaius a répondu d’une façon que cette version ne comprend pas. Réessayez dans un instant.", "Galaius answered in a way this version does not understand. Try again in a moment.";
    downloaded: "Téléchargement terminé", "Download finished";
    open_app: "Ouvrir Galaius", "Open Galaius";
    quit: "Quitter", "Quit";
    open: "Ouvrir", "Open";
    updated_title: "Mise à jour installée", "Update installed";
    updated_words: "Elle s’ouvre au prochain démarrage de Galaius.", "It opens the next time Galaius starts.";
    update_elsewhere_title: "Mise à jour à installer depuis le navigateur", "Update to install from the browser";
    update_elsewhere_words: "Ouvrez Galaius dans votre navigateur : sa touche « Mettre à jour l’app de bureau » l’installe.", "Open Galaius in your browser: its “Update desktop app” key installs it.";
}

#[cfg(test)]
mod tests {
    use super::*;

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
    fn every_word_exists_in_both_languages_and_differs() {
        let (french, english) = (Language::French.all(), Language::English.all());
        assert!(french.len() >= 20 && french.len() == english.len());
        for ((name, one), (_, other)) in french.iter().zip(&english) {
            assert!(!one.trim().is_empty() && !other.trim().is_empty() && one != other, "{name}");
        }
    }
}
