//! Who opened his data: each use of a place or a service of his, told once with how many times it was.

use std::collections::HashMap;

use chrono::{DateTime, Utc};
use serde::Deserialize;

use crate::words::Language;

/// One use, its content never told.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Use {
    pub at: DateTime<Utc>,
    pub source_id: String,
    pub action: String,
    /// The item, or the tool of a service.
    #[serde(default)]
    pub node_id: Option<String>,
    #[serde(default)]
    pub node_name: Option<String>,
    /// None: himself.
    #[serde(default)]
    pub agent_id: Option<String>,
    /// What was sent or moved.
    #[serde(default)]
    pub items: Vec<Sent>,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Sent {
    pub name: String,
    #[serde(default)]
    pub size: u64,
    #[serde(default)]
    pub times: usize,
}

/// A use as a line: who, what, and at which service.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct Told {
    /// None: himself.
    pub who: Option<String>,
    pub what: String,
    /// None: a service removed since.
    pub place: Option<String>,
}

/// The uses that read alike, once.
#[derive(Debug, Clone, PartialEq)]
pub struct Line {
    pub told: Told,
    pub times: usize,
    pub last: DateTime<Utc>,
    pub items: Vec<Sent>,
    /// It wrote or sent something.
    wrote: bool,
}

/// A service's tool logs its use under this and the service's id.
const SERVICE: &str = "mcp:";
/// The platform itself, where its own tools stand.
const OWN: &str = "Galaius";
const OWN_ID: &str = "galaius";
/// The uses that only read, shown at most: what wrote or sent is always said.
const READS: usize = 30;

/// Two sayings: French, English.
type Both = (&'static str, &'static str);

/// What each use did: of an item without its name, then with it.
const DONE: [(&str, Both, Option<Both>); 8] = [
    ("list", ("a ouvert un dossier", "opened a folder"), Some(("a ouvert le dossier", "opened the folder"))),
    ("search", ("a fait une recherche", "searched"), None),
    ("preview", ("a lu un élément qui n’est plus disponible", "read an item no longer available"), Some(("a lu", "read"))),
    ("send", ("a lancé l’envoi de fichiers", "started sending files"), Some(("a lancé l’envoi de fichiers vers le dossier", "started sending files to the folder"))),
    ("move", ("a lancé le déplacement de fichiers", "started moving files"), Some(("a lancé le déplacement de fichiers vers le dossier", "started moving files to the folder"))),
    ("write", ("a enregistré un élément", "saved an item"), Some(("a enregistré", "saved"))),
    ("trash", ("a mis à la corbeille", "put in the trash"), Some(("a mis à la corbeille :", "put in the trash:"))),
    ("replace", ("a mis à jour", "updated"), Some(("a mis à jour", "updated"))),
];

/// What the platform's own tools did.
const TOOLS: [(&str, Both); 15] = [
    ("draft_save", ("a préparé un brouillon", "prepared a draft")),
    ("draft_drop", ("a retiré un brouillon", "dropped a draft")),
    ("connector_ask", ("a demandé un connecteur", "asked you for a connector")),
    ("service_list", ("a listé vos services", "listed your services")),
    ("service_connect", ("a demandé de connecter un service", "asked you to connect a service")),
    ("service_setup", ("a rendu compte de l’installation d’un service", "reported on setting up a service")),
    ("note_save", ("a enregistré une note", "saved a note")),
    ("note_list", ("a lu la liste des notes", "read the list of notes")),
    ("note_rename", ("a renommé une note", "renamed a note")),
    ("note_delete", ("a supprimé une note", "deleted a note")),
    ("signature_ask", ("a demandé une signature", "asked for a signature")),
    ("list_workflows", ("a listé vos workflows", "listed your workflows")),
    ("run_workflow", ("a lancé un workflow", "started a workflow")),
    ("list_runs", ("a listé les exécutions d’un workflow", "listed a workflow’s runs")),
    ("read_run", ("a lu une exécution d’un workflow", "read a workflow run")),
];

/// `id` as words: « makeFolder », « make_folder » → « Make folder ».
fn plain(id: &str) -> String {
    let mut words = String::new();
    for letter in id.chars() {
        if matches!(letter, '_' | '-' | '.') {
            words.push(' ');
        } else {
            if letter.is_uppercase() && words.ends_with(char::is_lowercase) {
                words.push(' ');
            }
            words.extend(letter.to_lowercase());
        }
    }
    let words = words.split_whitespace().collect::<Vec<_>>().join(" ");
    let mut letters = words.chars();
    letters.next().map_or_else(|| id.to_owned(), |first| first.to_uppercase().chain(letters).collect())
}

impl Use {
    /// `places` and `agents`: their names by id.
    pub fn told(&self, places: &HashMap<String, String>, agents: &HashMap<String, String>, language: Language) -> Told {
        let say = |(french, english): Both| if language == Language::French { french } else { english };
        let service = self.source_id.strip_prefix(SERVICE).filter(|_| self.action == "call");
        let mut place = places.get(service.unwrap_or(&self.source_id)).cloned();
        let what = if service.is_some() {
            let tool = self.node_id.as_deref();
            let own = tool.filter(|_| place.is_none()).and_then(|tool| TOOLS.iter().find(|(name, _)| *name == tool));
            if own.is_some() || service == Some(OWN_ID) {
                place = Some(OWN.into());
            }
            match (own, tool) {
                (Some((_, done)), _) => say(*done).to_owned(),
                (None, Some(tool)) => say(("a utilisé « {} »", "used “{}”")).replace("{}", &plain(tool)),
                (None, None) => say(("a utilisé un outil", "used a tool")).to_owned(),
            }
        } else {
            let gone = !self.items.is_empty() && matches!(self.action.as_str(), "trash" | "replace");
            let item = self.node_name.as_ref().filter(|_| !gone);
            // The first folder of a place has the place's own name.
            let top = item.is_some() && item == place.as_ref();
            let done = DONE.iter().find(|(action, ..)| *action == self.action);
            match (done, item) {
                _ if top && self.action == "list" => say(("a ouvert la liste des dossiers", "opened its list of folders")).to_owned(),
                (Some((_, _, Some(named))), Some(item)) if !top => format!("{} {item}", say(*named)),
                (Some((_, done, _)), _) => say(*done).to_owned(),
                // A newer server's word is still said.
                (None, _) => say(("a utilisé ce service", "used it")).to_owned(),
            }
        };
        let who = self.agent_id.as_ref().map(|id| agents.get(id).cloned().unwrap_or_else(|| say(("Un agent", "An agent")).to_owned()));
        let what = if who.is_none() && language == Language::French { what.strip_prefix("a ").map_or(what.clone(), |rest| format!("avez {rest}")) } else { what };
        Told { who, what, place }
    }
}

/// `uses` (the newest first) as they are read: the ones that say the same told once.
pub fn lines(uses: &[Use], places: &HashMap<String, String>, agents: &HashMap<String, String>, language: Language) -> Vec<Line> {
    let (mut lines, mut at): (Vec<Line>, HashMap<Told, usize>) = (Vec::new(), HashMap::new());
    for one in uses {
        let told = one.told(places, agents, language);
        let place = *at.entry(told.clone()).or_insert(lines.len());
        if place == lines.len() {
            lines.push(Line { told, times: 0, last: one.at, items: Vec::new(), wrote: false });
        }
        let line = &mut lines[place];
        line.times += 1;
        line.wrote |= !one.items.is_empty() || one.action == "write";
        for sent in &one.items {
            match line.items.iter_mut().find(|held| held.name == sent.name && held.size == sent.size) {
                Some(held) => held.times += sent.times,
                None => line.items.push(sent.clone()),
            }
        }
    }
    let mut reads = 0;
    lines.retain(|line| {
        reads += usize::from(!line.wrote);
        line.wrote || reads <= READS
    });
    lines
}

#[cfg(test)]
mod tests {
    use super::*;

    fn used(action: &str, source: &str, node: Option<&str>, name: Option<&str>, agent: Option<&str>) -> Use {
        Use { at: Utc::now(), source_id: source.into(), action: action.into(), node_id: node.map(Into::into), node_name: name.map(Into::into), agent_id: agent.map(Into::into), items: Vec::new() }
    }

    #[test]
    fn each_use_says_who_did_what_and_where_in_his_language() {
        let (places, agents) = (HashMap::from([("d".to_owned(), "Drive".to_owned())]), HashMap::from([("a".to_owned(), "Builder".to_owned())]));
        let said = |one: Use, language| {
            let told = one.told(&places, &agents, language);
            (told.who.unwrap_or_default(), told.what, told.place.unwrap_or_default())
        };
        let cases = [
            (used("preview", "d", None, Some("Plan"), None), Language::French, ("", "avez lu Plan", "Drive")),
            (used("list", "d", None, Some("Drive"), Some("a")), Language::English, ("Builder", "opened its list of folders", "Drive")),
            (used("call", "mcp:gone", Some("note_save"), None, Some("b")), Language::English, ("An agent", "saved a note", "Galaius")),
            (used("call", "mcp:gone", Some("makeFolder"), None, Some("a")), Language::English, ("Builder", "used “Make folder”", "")),
            (used("new-word", "d", None, None, Some("a")), Language::English, ("Builder", "used it", "Drive")),
        ];
        for (one, language, (who, what, place)) in cases {
            assert_eq!(said(one, language), (who.to_owned(), what.to_owned(), place.to_owned()));
        }
    }

    #[test]
    fn the_same_use_is_told_once_and_what_was_sent_is_never_left_out() {
        let sent = Use { items: vec![Sent { name: "a.pdf".into(), size: 2, times: 1 }], ..used("send", "d", None, None, None) };
        let mut uses: Vec<_> = (0..40).map(|at| used("preview", "d", None, Some(&at.to_string()), None)).collect();
        uses.extend([uses[0].clone(), sent.clone(), sent]);
        let lines = lines(&uses, &HashMap::new(), &HashMap::new(), Language::English);
        assert_eq!((lines.len(), lines[0].times, lines[READS].times, lines[READS].items[0].times), (READS + 1, 2, 2, 2));
    }
}
