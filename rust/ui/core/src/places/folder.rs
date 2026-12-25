//! A project's files as a computer of his holds them (`GET …/projects/{id}/files`): one folder, one file, a search by name.
//! A path is one word: a folder's ends with « / », the project's own is empty.

use base64::Engine as _;
use chrono::{DateTime, Utc};
use serde::Deserialize;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Kind {
    Folder,
    #[serde(other)]
    File,
}

/// How a file stands in its repository.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mark {
    Modified,
    Added,
    Deleted,
    Renamed,
    Untracked,
    Conflict,
}

fn mark<'de, D: serde::Deserializer<'de>>(from: D) -> Result<Option<Mark>, D::Error> {
    Ok(match Option::<String>::deserialize(from)?.as_deref() {
        Some("modified") => Some(Mark::Modified),
        Some("added") => Some(Mark::Added),
        Some("deleted") => Some(Mark::Deleted),
        Some("renamed") => Some(Mark::Renamed),
        Some("untracked") => Some(Mark::Untracked),
        Some("conflict") => Some(Mark::Conflict),
        _ => None,
    })
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Entry {
    pub name: String,
    pub kind: Kind,
    #[serde(default)]
    pub size: Option<u64>,
    #[serde(default)]
    pub modified_at: Option<DateTime<Utc>>,
    #[serde(default, deserialize_with = "mark")]
    pub git: Option<Mark>,
    /// Older writings of the same file, the newest first.
    #[serde(default)]
    pub versions: Vec<Entry>,
}

/// The computer it is read on.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct At {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub online: bool,
}

/// One folder.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct FolderView {
    state: String,
    /// Why it shows nothing, in the server's words.
    #[serde(default)]
    pub said: String,
    #[serde(default)]
    pub pc: Option<At>,
    /// Every computer that holds the project.
    #[serde(default)]
    pub pcs: Vec<At>,
    /// The folder on that computer.
    #[serde(default)]
    pub folder: String,
    #[serde(default)]
    pub entries: Vec<Entry>,
    #[serde(default)]
    pub truncated: bool,
    /// How many it holds that are never shown.
    #[serde(default)]
    pub hidden: usize,
    /// Read from the copy the server keeps, its computer off: when it was kept.
    #[serde(default)]
    pub kept_at: Option<DateTime<Utc>>,
}

impl FolderView {
    pub fn ready(&self) -> bool {
        self.state == "ready"
    }

    /// The folder it opens on: the one thing it holds.
    pub fn only(&self) -> Option<&str> {
        match self.entries.as_slice() {
            [one] if self.ready() && one.kind == Kind::Folder => Some(&one.name),
            _ => None,
        }
    }

    pub fn readme(&self) -> Option<&Entry> {
        self.entries.iter().find(|entry| entry.kind == Kind::File && ["readme", "readme.md", "readme.markdown", "readme.txt"].contains(&entry.name.to_lowercase().as_str()))
    }
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Content {
    #[serde(default)]
    pub size: u64,
    #[serde(default)]
    pub modified_at: Option<DateTime<Utc>>,
    #[serde(default, deserialize_with = "mark")]
    pub git: Option<Mark>,
    /// `text`, `image`, `binary`, `too_large`.
    kind: String,
    #[serde(default)]
    text: Option<String>,
    #[serde(default)]
    truncated: bool,
    #[serde(default)]
    offset: u64,
    #[serde(default)]
    end: Option<u64>,
    #[serde(default)]
    data: Option<String>,
}

/// One file.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct FileView {
    state: String,
    #[serde(default)]
    pub said: String,
    #[serde(default)]
    pub pc: Option<At>,
    #[serde(default)]
    pub file: Option<Content>,
    /// What its text is written in, as its server names it.
    #[serde(default)]
    pub language: Option<String>,
    #[serde(default)]
    pub kept_at: Option<DateTime<Utc>>,
}

/// The part of a text that was read.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Text {
    pub words: String,
    /// The bytes of the file it is.
    pub from: u64,
    pub to: u64,
    pub more: bool,
}

impl FileView {
    pub fn ready(&self) -> bool {
        self.state == "ready" && self.file.is_some()
    }

    fn shown(&self, kind: &str) -> Option<&Content> {
        self.file.as_ref().filter(|file| self.ready() && file.kind == kind)
    }

    pub fn text(&self) -> Option<Text> {
        let file = self.shown("text")?;
        let words = file.text.clone()?;
        Some(Text { from: file.offset, to: file.end.unwrap_or(file.offset + words.len() as u64), more: file.truncated, words })
    }

    pub fn picture(&self) -> Option<Vec<u8>> {
        base64::engine::general_purpose::STANDARD.decode(self.shown("image")?.data.as_deref()?).ok()
    }
}

/// What a search by name found.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Found {
    state: String,
    #[serde(default)]
    pub said: String,
    #[serde(default)]
    pub found: Vec<String>,
    /// More files answer than it says.
    #[serde(default)]
    pub truncated: bool,
}

impl Found {
    pub fn ready(&self) -> bool {
        self.state == "ready"
    }
}

pub fn is_folder(path: &str) -> bool {
    path.is_empty() || path.ends_with('/')
}

/// The folder a path lists, without its last « / »: its own, or the one its file is in.
pub fn folder_of(path: &str) -> &str {
    if is_folder(path) { path.trim_end_matches('/') } else { path.rsplit_once('/').map_or("", |(folder, _)| folder) }
}

pub fn name_of(path: &str) -> &str {
    path.trim_end_matches('/').rsplit('/').next().unwrap_or_default()
}

pub fn child(folder: &str, name: &str, kind: Kind) -> String {
    format!("{folder}{}{name}{}", if folder.is_empty() { "" } else { "/" }, if kind == Kind::Folder { "/" } else { "" })
}

/// Each step from the project's folder to `path`: its name, its own path.
pub fn crumbs(path: &str) -> Vec<(&str, String)> {
    let plain = path.trim_end_matches('/');
    let mut at = 0;
    plain
        .split('/')
        .filter(|name| !name.is_empty())
        .map(|name| {
            at += name.len() + 1;
            (name, path.get(..at).unwrap_or(path).to_owned())
        })
        .collect()
}

/// The words of a file as they are read: JSON packed on a line or two is laid out, every token kept as written.
pub fn laid_out(name: &str, words: &str) -> String {
    let json = name.to_lowercase().ends_with(".json") || name.to_lowercase().ends_with(".geojson");
    if !json || words.len() < 120 || words.lines().nth(3).is_some() || serde_json::from_str::<serde::de::IgnoredAny>(words).is_err() {
        return words.to_owned();
    }
    let (mut out, mut depth) = (String::with_capacity(words.len() * 2), 0_usize);
    let mut letters = words.chars().peekable();
    let line = |out: &mut String, depth: usize| {
        out.push('\n');
        out.extend(std::iter::repeat_n("  ", depth));
    };
    while let Some(letter) = letters.next() {
        match letter {
            '"' => {
                out.push('"');
                while let Some(inside) = letters.next() {
                    out.push(inside);
                    match inside {
                        '\\' => out.extend(letters.next()),
                        '"' => break,
                        _ => {}
                    }
                }
            }
            '{' | '[' => {
                out.push(letter);
                while letters.next_if(|next| next.is_whitespace()).is_some() {}
                match letters.next_if(|next| matches!(next, '}' | ']')) {
                    Some(close) => out.push(close),
                    None => {
                        depth += 1;
                        line(&mut out, depth);
                    }
                }
            }
            '}' | ']' => {
                depth = depth.saturating_sub(1);
                line(&mut out, depth);
                out.push(letter);
            }
            ',' => {
                out.push(',');
                line(&mut out, depth);
            }
            ':' => out.push_str(": "),
            letter if letter.is_whitespace() => {}
            letter => out.push(letter),
        }
    }
    out
}
