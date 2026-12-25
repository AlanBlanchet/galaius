//! The look a UI wears: its colours, faces, corners and mark, as the server gives them (`GET /v1/identity`). It is laid over
//! the layout's own tokens (`tokens.toml`), so another look is another file and no code. The one built in is what a first
//! start wears before a server says its own.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::client::{encode, Ask, Error};
use crate::platform::{Kept, Reply};
use crate::tokens::{Group, Theme};

const BUILT_IN: &str = include_str!("../../identity/identity.json");

/// The files of a look's mark, on light grounds and on dark ones.
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize, Serialize)]
pub struct Mark {
    pub light: String,
    pub dark: String,
}

impl Mark {
    pub fn on(&self, theme: Theme) -> &str {
        if theme == Theme::Dark { &self.dark } else { &self.light }
    }
}

#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
pub struct Look {
    pub id: String,
    /// The files of its letters, one per weight.
    #[serde(default)]
    pub faces: Vec<String>,
    #[serde(default)]
    pub mark: Mark,
    /// The picture of each agent's role: the strokes of an SVG, 24 units a side.
    #[serde(default)]
    pub roles: BTreeMap<String, String>,
    /// The file of each service's own mark, by its key: read when it is drawn.
    #[serde(default)]
    pub logos: BTreeMap<String, String>,
    pub tokens: BTreeMap<String, Group>,
}

impl Look {
    pub fn built_in() -> Self {
        serde_json::from_str(BUILT_IN).expect("identity.json is checked by its test")
    }

    /// The files it is drawn with.
    pub fn files(&self) -> impl Iterator<Item = &String> {
        self.faces.iter().chain([&self.mark.light, &self.mark.dark]).filter(|name| !name.is_empty())
    }
}

/// Worn from the next start's first frame.
impl Kept for Look {
    const SUFFIX: &'static str = ".look.json";
}

/// The look the server wears now.
#[derive(Debug, Clone, Copy)]
pub struct Wears;

impl Ask for Wears {
    type Answer = Look;

    fn path(&self) -> String {
        "/identity".into()
    }

    fn keeps(&self) -> bool {
        true
    }
}

/// A file its look names.
#[derive(Debug, Clone)]
pub struct Part(pub String);

impl Ask for Part {
    type Answer = Vec<u8>;

    fn path(&self) -> String {
        format!("/identity/{}", encode(&self.0))
    }

    fn keeps(&self) -> bool {
        true
    }

    fn read(reply: Reply) -> Result<Vec<u8>, Error> {
        Ok(reply.body)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tokens::Tokens;

    #[test]
    fn a_look_is_laid_over_the_layout_and_what_it_leaves_out_stays() {
        let look: Look = serde_json::from_value(serde_json::json!({"id": "other", "mark": {"light": "a.svg", "dark": "b.svg"}, "tokens": {
            "color": {"dark": {"primary-text": "#010203"}}, "typography": {"body-font-family": "Other Face"}, "radius": {"2": 0}, "shade": {"deep": 3}}})).unwrap();
        let (built_in, worn) = (Tokens::built_in(), Tokens::built_in().wearing(&look));
        assert_eq!(worn.rgb(Theme::Dark, "color", "primary-text").unwrap(), 0x01_0203);
        assert_eq!(worn.rgb(Theme::Light, "color", "primary-text"), built_in.rgb(Theme::Light, "color", "primary-text"));
        assert_eq!(worn.text(Theme::Light, "typography", "body-font-family").unwrap(), "Other Face");
        assert_eq!((worn.number(Theme::Light, "radius", "2").unwrap(), worn.number(Theme::Light, "radius", "3").unwrap(), worn.number(Theme::Light, "shade", "deep").unwrap()), (0.0, 12.0, 3.0));
        assert_eq!(worn.number(Theme::Light, "space", "2"), built_in.number(Theme::Light, "space", "2"));
        assert_eq!((look.mark.on(Theme::Dark), look.files().count()), ("b.svg", 2));
    }

    #[test]
    fn the_built_in_look_names_the_files_built_in() {
        let folder = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../identity");
        for file in Look::built_in().files() {
            assert!(folder.join(file).is_file(), "{file}");
        }
    }
}
