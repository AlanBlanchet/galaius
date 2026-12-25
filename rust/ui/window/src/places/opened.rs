//! Who opened his data: every use of his places and services, by him and by his agents.

use std::collections::HashMap;

use galaius_ui_core::library::Agent;
use galaius_ui_core::lists::Named;
use galaius_ui_core::uses::{lines, Sent, Use};
use gpui_kit::assets::IconName;
use serde::Deserialize;

use super::CONNECTORS;
use crate::files::size_words;
use crate::sheet::{Act, Face, Item, Key, Line, On, Page, Part, Place, Read, Word};
use crate::view::ago;
use crate::words::{Language, Words as _};

pub const OPENED: &str = "#connectors?opened=1";

galaius_ui_core::words! {
    trait Says {
        never_kept: "Le contenu lui-même n’est jamais gardé.", "The content itself is never kept.";
        what_is_kept: "Rien de vos fichiers ni de vos e-mails n’est copié ici. Chaque dossier, e-mail et fichier est chargé à l’ouverture, affiché, puis oublié. Gardé : votre jeton de connexion (chiffré) et la liste de ce qui a été ouvert, par qui et quand — jamais le contenu.", "Nothing from your files or mail is copied here. Each folder, message and file is fetched when you open it, shown, then dropped. Kept: your sign-in token (encrypted) and a list of what was opened, by whom and when — never the content.";
        nothing: "Rien d’ouvert pour l’instant.", "Nothing opened yet.";
        himself: "Vous", "You";
        removed: "Service retiré depuis", "Service removed since";
        one_file: "{} fichier", "{} file";
        some_files: "{} fichiers", "{} files";
    }
}

/// His places, as their server lists them.
#[derive(Debug, Default, Deserialize)]
pub(super) struct Places {
    #[serde(default)]
    pub(super) sources: Vec<Named>,
}

#[derive(Default)]
pub struct Opened {
    uses: Option<Vec<Use>>,
    /// The names of his places and services, by id.
    places: HashMap<String, String>,
    agents: Vec<Agent>,
}

/// What was sent, named: one file on the line, several under it.
fn sent(items: &[Sent], language: Language) -> (Option<Word>, Vec<Item<Opened>>) {
    let named = |one: &Sent| if one.times > 1 { format!("{} ×{}", one.name, one.times) } else { one.name.clone() };
    match items {
        [] => (None, Vec::new()),
        [one] => (Some(Word::quiet(named(one))), Vec::new()),
        several => {
            let count = language.counted(several.len(), language.one_file(), language.some_files());
            let size: u64 = several.iter().map(|one| one.size * one.times.max(1) as u64).sum();
            let words = if size > 0 { format!("{count}, {}", size_words(size, language)) } else { count };
            (Some(Word::quiet(words)), several.iter().map(|one| Item::Words(Word::quiet(named(one)))).collect())
        }
    }
}

impl Place for Opened {
    type Data = Self;

    fn draws(address: &str) -> bool {
        address == OPENED
    }

    fn reads(_on: &On<Self>) -> Vec<Read<Self>> {
        let named = |data: &mut Self, all: Vec<Named>| data.places.extend(all.into_iter().map(|one| (one.id, one.name)));
        vec![
            Read::of("uses", |reads| reads.get(&["data", "access-log"], "?names=1"), |data: &mut Self, uses| data.uses = Some(uses)),
            Read::maybe("places", |reads| reads.get(&["data", "sources"], ""), move |data: &mut Self, all: Places| named(data, all.sources)),
            Read::maybe("services", |reads| reads.get(&["mcp-servers"], ""), named),
            Read::maybe("agents", |reads| reads.get(&["agents"], ""), |data: &mut Self, agents| data.agents = agents),
        ]
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let language = on.language;
        let agents = on.data.agents.iter().map(|one| (one.id.clone(), one.called(language))).collect();
        let items: Vec<_> = on
            .data
            .uses
            .iter()
            .flat_map(|uses| lines(uses, &on.data.places, &agents, language))
            .map(|line| {
                let (more, under) = sent(&line.items, language);
                let what = if line.times > 1 && line.items.is_empty() { format!("{} ×{}", line.told.what, line.times) } else { line.told.what };
                let face = if line.told.who.is_some() { IconName::Bot } else { IconName::UserRound };
                Item::Line(Line {
                    face: Face::Icon(face),
                    title: format!("{} {what}", line.told.who.as_deref().unwrap_or(language.himself())),
                    words: [Word::quiet(line.told.place.as_deref().unwrap_or(language.removed()))].into_iter().chain(more).collect(),
                    aside: vec![Word::quiet(ago(line.last, on.now, language))],
                    under,
                    ..Line::default()
                })
            })
            .collect();
        let none = on.data.uses.is_some() && items.is_empty();
        let items = if none { vec![Item::Words(Word::quiet(language.nothing()))] } else { items };
        Page {
            above: vec![Key::new(language.connectors(), Act::go(CONNECTORS))],
            face: Face::Icon(IconName::ShieldCheck),
            title: language.who_opened().into(),
            note: vec![Word::quiet(language.never_kept())],
            parts: vec![Part { about: language.what_is_kept().into(), waits: on.data.uses.is_none() && !on.errors.contains_key("uses"), items, ..Part::default() }],
            ..Page::default()
        }
    }
}
