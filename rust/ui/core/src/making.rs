//! Making a project: the folders on his computers that no project holds yet, the name its own folder gets, the rule a chosen
//! folder makes, and the colour it starts with.

use std::collections::HashMap;

use serde::{Deserialize, Serialize};

use crate::lists::Project;
use crate::words::unmarked;

/// A folder of a computer that no project holds.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Folder {
    /// Below the computer's working folder.
    pub path: String,
    pub name: String,
    /// Its own name, where the repository in it has another.
    pub folder: String,
    #[serde(default)]
    pub repository: Option<String>,
    /// Agents reach it already.
    #[serde(default = "yes")]
    pub open: bool,
}

fn yes() -> bool {
    true
}

/// One of his computers and its folders (`GET /v1/workspaces/{w}/projects/folders`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct PcFolders {
    pub machine_id: String,
    pub name: String,
    #[serde(default)]
    pub os: Option<String>,
    /// `listed`, or why its folders are not: `unanswered`, `agents_off`, `outdated`, `reconnecting`, `offline`.
    pub state: String,
    #[serde(default)]
    pub last_seen: Option<chrono::DateTime<chrono::Utc>>,
    /// The folders agents start in.
    #[serde(default)]
    pub roots: Vec<String>,
    #[serde(default)]
    pub folders: Vec<Folder>,
}

impl PcFolders {
    pub fn listed(&self) -> bool {
        self.state == "listed"
    }

    pub fn windows(&self) -> bool {
        self.os.as_deref().is_some_and(|os| os.trim().eq_ignore_ascii_case("windows"))
    }
}

/// A folder a past conversation of his ran in, which no project holds (`GET …/projects/suggestions`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Suggested {
    pub path: String,
}

/// Where a project stands on one computer (`GET …/projects/{id}/placements`).
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Placement {
    pub machine_id: String,
    pub name: String,
    #[serde(default)]
    pub os: Option<String>,
    #[serde(default)]
    pub online: bool,
    #[serde(default)]
    pub folder: Option<String>,
    #[serde(default)]
    pub folders: Vec<String>,
    /// `ready`, `no_folder`, `agents_off`, `no_programs`, `signed_out`, `outdated`, `offline`.
    pub state: String,
    #[serde(default)]
    pub reason: String,
}

impl Placement {
    pub fn made(&self) -> bool {
        self.state == "ready" || self.folder.is_some()
    }

    /// Every folder of the project there, the first the one agents start in.
    pub fn held(&self) -> Vec<&str> {
        if self.folders.is_empty() { self.folder.as_deref().into_iter().collect() } else { self.folders.iter().map(String::as_str).collect() }
    }
}

/// What puts a run in a project, whole: written back as it was read.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize, Serialize)]
pub struct Tie {
    pub kind: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub path: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub id: Option<String>,
}

/// The accents he picks among for a project: the ones that stay apart on a small dot.
pub const COLOURS: [&str; 6] = ["red", "pink", "magenta", "blue", "teal", "green"];

/// The colour a new project starts with: the first none of them wears.
pub fn colour(projects: &[Project]) -> &'static str {
    COLOURS.into_iter().find(|colour| !projects.iter().any(|project| project.colour.as_deref() == Some(colour))).unwrap_or(COLOURS[0])
}

/// Whether a project of his has this name, case and outer spaces aside.
pub fn taken(name: &str, projects: &[Project]) -> bool {
    let name = name.trim().to_lowercase();
    projects.iter().any(|project| project.name.trim().to_lowercase() == name)
}

/// The folder a project of this name gets, as its server names it.
pub fn folder_of(name: &str) -> String {
    const RESERVED: [&str; 6] = ["con", "prn", "aux", "nul", "conin$", "conout$"];
    let mut slug = String::new();
    for letter in name.chars().map(unmarked) {
        match letter {
            letter if letter.is_ascii_alphanumeric() || matches!(letter, '.' | '_' | '-') => slug.push(letter),
            // Letters no plain one stands for say nothing; anything else parts two words.
            letter if letter.is_alphabetic() => {}
            _ if slug.ends_with('-') => {}
            _ => slug.push('-'),
        }
    }
    let slug: String = slug.trim_matches(['-', '.', '_']).chars().take(64).collect();
    let slug = slug.trim_end_matches(['-', '.']).to_owned();
    let device = slug.split('.').next().unwrap_or_default().to_ascii_lowercase();
    let port = ["com", "lpt"].iter().any(|port| device.strip_prefix(port).is_some_and(|rest| rest.len() == 1 && rest.chars().all(|letter| letter.is_ascii_digit())));
    if slug.is_empty() || port || RESERVED.contains(&device.as_str()) { "projet".into() } else { slug }
}

/// Where a new project's folder is made on a computer, as its person reads it.
pub fn made_at(folder: &str, windows: bool) -> String {
    if windows { format!(r"%USERPROFILE%\.galaius\projects\{folder}") } else { format!("~/.galaius/projects/{folder}") }
}

fn on_windows(path: &str) -> bool {
    let bytes = path.as_bytes();
    path.starts_with(r"\\") || bytes.len() > 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':' && matches!(bytes[2], b'/' | b'\\')
}

/// Whether `path` says where it is by itself, on any system.
pub fn whole(path: &str) -> bool {
    path.starts_with('/') || on_windows(path)
}

fn names(path: &str) -> Vec<&str> {
    path.split(['/', '\\']).filter(|name| !name.is_empty()).collect()
}

/// The rule a folder chosen on a computer makes. A computer names its folders below the one it was connected from, which it
/// never says; a whole path of his (`known`) that ends in one of its agent folders (`roots`) tells it, the most told wins.
/// Untold, the folder stays named as the computer names it.
pub fn rule(known: &[&str], roots: &[String], folder: &str) -> String {
    let mut told: HashMap<(bool, bool, Vec<String>), (usize, Vec<&str>)> = HashMap::new();
    let mut order = Vec::new();
    for path in known.iter().copied().filter(|path| whole(path)) {
        let (windows, parts) = (on_windows(path), names(path));
        for root in roots {
            let tail = names(root);
            let Some(cut) = parts.len().checked_sub(tail.len()).filter(|cut| *cut > 0 && !tail.is_empty()) else { continue };
            let same = parts[cut..].iter().zip(&tail).all(|(one, other)| if windows { one.eq_ignore_ascii_case(other) } else { one == other });
            if same {
                let key = (windows, path.starts_with(r"\\"), parts[..cut].iter().map(|part| if windows { part.to_lowercase() } else { (*part).to_owned() }).collect::<Vec<_>>());
                told.entry(key.clone()).or_insert_with(|| {
                    order.push(key);
                    (0, parts[..cut].to_vec())
                }).0 += 1;
            }
        }
    }
    let most = told.values().map(|(count, _)| *count).max();
    let Some((key, (_, home))) = order.iter().filter_map(|key| told.get_key_value(key)).find(|(_, (count, _))| Some(*count) == most) else { return folder.to_owned() };
    let (windows, share) = (key.0, key.1);
    let whole: Vec<&str> = home.iter().copied().chain(names(folder)).collect();
    match (windows, share) {
        (true, true) => format!(r"\\{}", whole.join(r"\")),
        (true, false) => whole.join(r"\"),
        _ => format!("/{}", whole.join("/")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_project_s_folder_is_named_as_its_server_names_it() {
        let named = [("My project", "My-project"), ("Café & Thé", "Cafe-The"), ("  ..a.. ", "a"), ("", "projet"), ("CON", "projet"), ("com1.txt", "projet"), ("日本", "projet"), ("a_b-c.d", "a_b-c.d")];
        for (name, folder) in named {
            assert_eq!(folder_of(name), folder, "{name}");
        }
        assert_eq!(folder_of(&"x".repeat(80)).len(), 64);
        assert_eq!(made_at("a", true), r"%USERPROFILE%\.galaius\projects\a");
    }

    #[test]
    fn a_chosen_folder_is_named_whole_where_his_other_folders_say_where_it_is() {
        let roots = ["app".to_owned(), "lib/tools".to_owned()];
        assert_eq!(rule(&["/data/sam/work/app", "/data/sam/work/lib/tools", "/else/app"], &roots, "graph"), "/data/sam/work/graph");
        assert_eq!(rule(&[r"D:\work\App"], &roots, "site/one"), r"D:\work\site\one");
        assert_eq!(rule(&["app", "/app", "/data/other"], &roots, "graph"), "graph");
        assert_eq!(rule(&[], &roots, "graph"), "graph");
    }

    #[test]
    fn a_new_project_takes_a_colour_and_a_name_none_has() {
        let project = |name: &str, colour: &str| serde_json::from_value::<Project>(serde_json::json!({ "id": name, "name": name, "colour": colour })).unwrap();
        let projects = [project("Site", "red"), project("Shop", "magenta")];
        assert_eq!((colour(&projects), colour(&[]), taken(" site ", &projects), taken("Sit", &projects)), ("pink", "red", true, false));
    }
}
