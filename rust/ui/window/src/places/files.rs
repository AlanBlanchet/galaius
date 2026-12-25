//! A project's files, as a computer of his holds them: a folder's list, a file's words or picture, a search by name.

use std::collections::HashMap;
use std::sync::Arc;
use std::time::Duration;

use galaius_ui_core::api::Bytes;
use galaius_ui_core::client::{encode, said_of};
use galaius_ui_core::folder::{child, crumbs, folder_of, is_folder, laid_out, name_of, At, Entry, FileView, FolderView, Found, Kind, Mark, Text};
use galaius_ui_core::lists::{Named, Project};
use gpui_kit::assets::IconName;
use gpui_kit::Image;

use super::{page_of, CHAT};
use crate::files::{format as picture_format, size_words};
use crate::sheet::{Act, After, Errand, Face, Field, Item, Key, Line, On, Page, Part, Place, Read, Shape, Tone, Word, Writing};
use crate::view::{ago, day};
use crate::words::{fill, Language, Words as _};

const FIND: &str = "find-file";
/// A search asks once he stops typing.
const PAUSE: Duration = Duration::from_millis(250);
/// The lines of a file drawn at once: more on a press.
const LINES: usize = 600;

galaius_ui_core::words! {
    trait Says {
        file_name: "Nom de fichier", "File name";
        read_from: "Lu depuis", "Read from";
        refresh: "Actualiser depuis le PC", "Refresh from the PC";
        missing: "Introuvable : ce chemin n’est pas dans le projet, ou n’est jamais montré.", "Not found: this path is not in the project, or is never shown.";
        empty: "Dossier vide.", "Empty folder.";
        no_file_named: "Aucun nom de fichier ne contient « {} ».", "No file name holds “{}”.";
        more_match: "D’autres fichiers correspondent : tapez plus du nom.", "More files match: type more of the name.";
        more_in: "Ce dossier en contient plus que cette liste n’en montre.", "This folder holds more than this list shows.";
        kept: "Copie gardée par Galaius, {}", "Copy kept by Galaius, {}";
        modified: "modifié", "modified";
        added: "ajouté", "added";
        deleted: "supprimé", "deleted";
        renamed: "renommé", "renamed";
        untracked: "nouveau, hors git", "new, not in git";
        conflict: "en conflit", "in conflict";
        holds_changes: "contient des changements", "holds changes";
        older: "{} versions", "{} versions";
        download: "Télécharger", "Download";
        see_more: "Afficher la suite", "Show more";
        see_there: "Ouvrir sur la page web", "Open on the web page";
        not_words: "Ce fichier ne se lit pas ici.", "This file is not read here.";
    }
}

/// A file as it was read, and how much of it is shown.
struct Opened {
    view: FileView,
    /// Its text so far, laid out.
    words: Option<String>,
    /// Where its next words start; None: they are all here.
    next: Option<u64>,
    lines: usize,
    picture: Option<Arc<Image>>,
}

impl Opened {
    fn of(path: &str, view: FileView) -> Self {
        let text = view.text();
        let next = text.as_ref().filter(|text| text.more).map(|text| text.to);
        let words = text.map(|text| laid_out(name_of(path), &text.words));
        let picture = view.picture().and_then(|bytes| picture_format(&bytes).map(|format| Arc::new(Image::from_bytes(format, bytes))));
        Self { view, words, next, lines: LINES, picture }
    }

    fn more(&mut self, text: Text) {
        self.words.get_or_insert_default().push_str(&text.words);
        self.next = text.more.then_some(text.to);
        self.lines += LINES;
    }
}

#[derive(Default)]
pub struct Files {
    projects: Vec<Project>,
    /// Each folder read, by its computer and its path.
    folders: HashMap<String, FolderView>,
    /// The file he is on, by the same.
    opened: Option<(String, Opened)>,
    found: Option<(String, Found)>,
    /// The files whose older writings he looks at.
    unfolded: Vec<String>,
}

/// Where he is.
struct Spot {
    project: String,
    path: String,
    /// The computer it is read on; None: any that answers.
    pc: Option<String>,
}

impl Spot {
    fn of(on: &On<Files>) -> Option<Self> {
        let mut spot = Self { project: on.said("project")?, path: on.said("files").unwrap_or_default(), pc: on.said("files_pc") };
        // A project that holds one folder and nothing else opens on it.
        if spot.path.is_empty() {
            if let Some(only) = on.data.folders.get(&spot.key("")).and_then(FolderView::only) {
                spot.path = child("", only, Kind::Folder);
            }
        }
        Some(spot)
    }

    fn key(&self, path: &str) -> String {
        format!("{}|{}|{path}", self.project, self.pc.as_deref().unwrap_or_default())
    }

    fn to(&self, path: &str, pc: Option<&str>) -> Act<Files> {
        let pc = pc.map(|pc| format!("&files_pc={}", encode(pc))).unwrap_or_default();
        Act::go(format!("{CHAT}?project={}&files={}{pc}", encode(&self.project), encode(path)))
    }

    fn at(&self, path: &str) -> Act<Files> {
        self.to(path, self.pc.as_deref())
    }

    /// What a read of `path` says; `more`: what else it asks.
    fn asks(&self, path: &str, more: &str) -> String {
        let pc = self.pc.as_ref().map(|pc| format!("&pc={}", encode(pc))).unwrap_or_default();
        format!("?path={}{pc}{more}", encode(path))
    }
}

fn icon(name: &str) -> IconName {
    let kind = name.rsplit_once('.').map(|(_, kind)| kind.to_lowercase()).unwrap_or_default();
    match kind.as_str() {
        "png" | "jpg" | "jpeg" | "gif" | "webp" | "svg" | "bmp" | "ico" | "avif" => IconName::Image,
        "csv" | "tsv" | "xlsx" | "parquet" | "db" | "sqlite" => IconName::Database,
        "md" | "txt" | "pdf" | "docx" | "log" => IconName::FileText,
        "zip" | "gz" | "tar" | "7z" => IconName::Archive,
        _ => IconName::File,
    }
}

fn marked(mark: Option<Mark>, folder: bool, language: Language) -> Word {
    let words = match mark {
        None => return Word::default(),
        Some(_) if folder => return Word::quiet(language.holds_changes()),
        Some(Mark::Modified) => language.modified(),
        Some(Mark::Added) => language.added(),
        Some(Mark::Deleted) => language.deleted(),
        Some(Mark::Renamed) => language.renamed(),
        Some(Mark::Untracked) => language.untracked(),
        Some(Mark::Conflict) => return Word::of(Tone::Bad, language.conflict()),
    };
    Word::of(Tone::Asks, words)
}

fn markdown(name: &str) -> bool {
    [".md", ".markdown", ".mdx"].iter().any(|end| name.to_lowercase().ends_with(end))
}

/// A file's words as it is read: a document, or the lines it is made of.
fn drawn(name: &str, words: &str, lines: usize, language: Option<&str>) -> Item<Files> {
    let end = words.match_indices('\n').nth(lines.saturating_sub(1)).map_or(words.len(), |(at, _)| at);
    let shown = &words[..end];
    if markdown(name) { Item::Prose(shown.to_owned()) } else { Item::Code(shown.to_owned(), language.unwrap_or_default().to_owned()) }
}

fn row(on: &On<Files>, spot: &Spot, folder: &str, entry: &Entry, under: Vec<Item<Files>>) -> Line<Files> {
    let language = on.language;
    let path = child(folder, &entry.name, entry.kind);
    let kind = entry.kind == Kind::Folder;
    let facts = [entry.size.filter(|_| !kind).map(|size| size_words(size, language)), entry.modified_at.map(|at| ago(at, on.now, language))];
    let facts = facts.into_iter().flatten().collect::<Vec<_>>().join(" · ");
    let mut keys = Vec::new();
    if !entry.versions.is_empty() {
        let (at, open) = (path.clone(), on.data.unfolded.contains(&path));
        let press = Act::set(move |data: &mut Files| match data.unfolded.iter().position(|one| *one == at) {
            Some(held) => drop(data.unfolded.remove(held)),
            None => data.unfolded.push(at.clone()),
        });
        keys.push(Key::new(fill(language.older(), entry.versions.len() + 1), press).lit(open));
    }
    Line {
        face: Face::Icon(if kind { IconName::Folder } else { icon(&entry.name) }),
        title: entry.name.clone(),
        aside: vec![marked(entry.git, kind, language), Word::quiet(facts)],
        keys,
        act: spot.at(&path),
        under,
        ..Line::default()
    }
}

fn list(on: &On<Files>, spot: &Spot, folder: &str, view: &FolderView) -> Part<Files> {
    let language = on.language;
    let mut items: Vec<Item<Files>> = view
        .entries
        .iter()
        .map(|entry| {
            let open = on.data.unfolded.contains(&child(folder, &entry.name, entry.kind));
            let older = entry.versions.iter().filter(|_| open).map(|one| Item::Line(row(on, spot, folder, one, Vec::new()))).collect();
            Item::Line(row(on, spot, folder, entry, older))
        })
        .collect();
    if items.is_empty() {
        items.push(Item::Words(Word::quiet(language.empty())));
    }
    items.extend(view.truncated.then(|| Item::Words(Word::quiet(language.more_in()))));
    Part { items, ..Part::default() }
}

fn found(on: &On<Files>, spot: &Spot, sought: &str) -> Part<Files> {
    let language = on.language;
    let Some((_, found)) = on.data.found.as_ref().filter(|(asked, _)| asked == sought) else { return Part { waits: !on.errors.contains_key(&format!("found|{sought}")), ..Part::default() } };
    let mut items: Vec<Item<Files>> = found.found.iter().map(|path| Item::Line(Line { face: Face::Icon(icon(path)), title: name_of(path).into(), words: vec![Word::quiet(folder_of(path))], act: spot.at(path), ..Line::default() })).collect();
    let said = if !found.ready() { found.said.clone() } else if items.is_empty() { fill(language.no_file_named(), sought) } else if found.truncated { language.more_match().into() } else { String::new() };
    items.extend((!said.is_empty()).then(|| Item::Words(Word::quiet(said))));
    Part { items, ..Part::default() }
}

/// The file at `spot`, handed over whole: its bytes, or its words where only those leave the computer.
fn download(spot: &Spot, text: bool) -> Act<Files> {
    let (project, name) = (spot.project.clone(), name_of(&spot.path).to_owned());
    let asks = spot.asks(&spot.path, "&download=1");
    Act::send("download", move |errand: Errand<Files>| {
        let path = errand.reads.under(&["projects", &project, "files", if text { "text" } else { "raw" }]);
        let (asked, name) = (errand.reads.ask(Bytes::at(format!("{path}{asks}"))), name.clone());
        Box::pin(async move { asked.await.map(|bytes| After { hand: Some((name, bytes)), ..After::default() }) })
    })
}

fn file(on: &On<Files>, spot: &Spot, page: &mut Page<Files>) {
    let (language, key) = (on.language, spot.key(&spot.path));
    let Some(opened) = on.data.opened.as_ref().filter(|(at, _)| *at == key).map(|(_, opened)| opened) else {
        return page.parts.push(Part { waits: !on.errors.contains_key(&format!("file|{key}")), ..Part::default() });
    };
    let Some(content) = opened.view.file.as_ref().filter(|_| opened.view.ready()) else {
        return page.parts.push(Part { items: vec![Item::Words(Word::quiet(opened.view.said.clone()))], ..Part::default() });
    };
    let facts = [Some(size_words(content.size, language)), content.modified_at.map(|at| ago(at, on.now, language))];
    page.note = vec![Word::quiet(facts.into_iter().flatten().collect::<Vec<_>>().join(" · ")), marked(content.git, false, language)];
    page.note.extend(opened.view.kept_at.map(|at| Word::of(Tone::Asks, fill(language.kept(), day(at.date_naive(), language)))));
    page.keys.push(Key::new(language.download(), download(spot, opened.words.is_some())).icon(IconName::Download));
    let mut items = Vec::new();
    if let Some(picture) = &opened.picture {
        items.push(Item::Picture(picture.clone()));
    } else if let Some(words) = &opened.words {
        items.push(drawn(&spot.path, words, opened.lines, opened.view.language.as_deref()));
        let more = if words.match_indices('\n').nth(opened.lines.saturating_sub(1)).is_some() {
            Some(Act::set(|data: &mut Files| {
                if let Some((_, opened)) = &mut data.opened {
                    opened.lines += LINES;
                }
            }))
        } else {
            opened.next.map(|from| {
                let (project, asks) = (spot.project.clone(), spot.asks(&spot.path, &format!("&offset={from}")));
                Act::send("more", move |errand: Errand<Files>| {
                    let (asked, key) = (errand.reads.get::<FileView>(&["projects", &project, "files", "content"], &asks), key.clone());
                    Box::pin(async move {
                        let next = asked.await?.text();
                        Ok(After::put(move |data: &mut Files| {
                            if let Some(((_, opened), text)) = data.opened.as_mut().filter(|(at, opened)| *at == key && opened.next == Some(from)).zip(next) {
                                opened.more(text);
                            }
                        }))
                    })
                })
            })
        };
        items.extend(more.map(|more| Item::Keys(vec![Key::new(language.see_more(), more)])));
    } else {
        items.push(Item::Words(Word::quiet(language.not_words())));
        items.push(Item::Keys(vec![Key::new(language.see_there(), Act::web(on.address)).icon(IconName::ExternalLink)]));
    }
    page.parts.push(Part { items, ..Part::default() });
}

impl Place for Files {
    type Data = Self;

    fn draws(address: &str) -> bool {
        page_of(address) == CHAT && said_of(address, "files").is_some() && ["project", "run", "settings", "made"].map(|name| said_of(address, name).is_some()) == [true, false, false, false]
    }

    fn reads(on: &On<Self>) -> Vec<Read<Self>> {
        let Some(spot) = Spot::of(on) else { return Vec::new() };
        let folder = |path: &str| {
            let (key, project, asks) = (spot.key(path), spot.project.clone(), spot.asks(path, ""));
            let at = key.clone();
            Read::of(format!("folder|{key}"), move |reads| reads.get(&["projects", &project, "files"], &asks), move |data: &mut Self, view| drop(data.folders.insert(at.clone(), view)))
        };
        let mut reads = vec![Read::of("projects", |reads| reads.get(&["projects"], ""), |data: &mut Self, projects| data.projects = projects), folder("")];
        let listed = folder_of(&spot.path);
        reads.extend((is_folder(&spot.path) && !listed.is_empty()).then(|| folder(listed)));
        // What is beside a folder's list: its own words.
        let read = if is_folder(&spot.path) { on.data.folders.get(&spot.key(listed)).and_then(FolderView::readme).map(|entry| child(listed, &entry.name, Kind::File)) } else { Some(spot.path.clone()) };
        reads.extend(read.map(|path| {
            let (key, project, asks) = (spot.key(&path), spot.project.clone(), spot.asks(&path, ""));
            let at = key.clone();
            Read::of(format!("file|{key}"), move |reads| reads.get(&["projects", &project, "files", "content"], &asks), move |data: &mut Self, view| {
                // Read again, it is shown as far as he was.
                let fresh = Opened::of(&path, view);
                let same = data.opened.as_ref().is_some_and(|(held, opened)| *held == at && opened.view == fresh.view);
                if !same {
                    data.opened = Some((at.clone(), fresh));
                }
            })
        }));
        let sought = on.field(FIND).to_owned();
        reads.extend((!sought.is_empty() && is_folder(&spot.path)).then(|| {
            let (project, asked) = (spot.project.clone(), sought.clone());
            let pc = spot.pc.as_ref().map(|pc| format!("&pc={}", encode(pc))).unwrap_or_default();
            Read::of(format!("found|{sought}"), move |reads| {
                let (project, query) = (project.clone(), format!("?query={}{pc}", encode(&sought)));
                Box::pin(async move {
                    reads.rest(PAUSE).await;
                    reads.get(&["projects", &project, "files", "find"], &query).await
                })
            }, move |data: &mut Self, found| data.found = Some((asked.clone(), found)))
        }));
        reads
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let (data, language) = (on.data, on.language);
        let Some(spot) = Spot::of(on) else { return Page::default() };
        let named = data.projects.iter().find(|project| project.id == spot.project).map(|project| project.name.clone()).unwrap_or_default();
        let mut above = vec![Key::new(named.clone(), Act::Project(Named { id: spot.project.clone(), name: named }))];
        let mut steps = crumbs(&spot.path);
        let title = steps.pop().map_or_else(|| language.files().to_owned(), |(name, _)| name.to_owned());
        if !spot.path.is_empty() {
            above.push(Key::new(language.files(), spot.at("")));
        }
        above.extend(steps.iter().map(|(name, path)| Key::new(*name, spot.at(path))));
        let root = data.folders.get(&spot.key(""));
        // Everything is read again after a deed.
        let refresh = Key::new(language.refresh(), Act::send("refresh", |_| Box::pin(async { Ok(After::default()) }))).icon(IconName::RefreshCw).small();
        let mut page = Page { above, title, keys: vec![refresh], ..Page::default() };
        let pcs: &[At] = root.map(|root| root.pcs.as_slice()).unwrap_or_default();
        if pcs.len() > 1 {
            let on_now = root.and_then(|root| root.pc.as_ref()).map(|pc| pc.id.as_str());
            let chips = pcs.iter().map(|pc| Key::new(pc.name.clone(), spot.to(&spot.path, Some(&pc.id))).icon(IconName::Monitor).lit(on_now == Some(&pc.id)));
            page.parts.push(Part { items: vec![Item::Choice(language.read_from().into(), chips.collect())], shape: Shape::Plain, ..Part::default() });
        }
        if !is_folder(&spot.path) {
            file(on, &spot, &mut page);
            return page;
        }
        let folder = folder_of(&spot.path);
        let key = spot.key(folder);
        let Some(view) = data.folders.get(&key) else {
            page.parts.push(Part { waits: !on.errors.contains_key(&format!("folder|{key}")), ..Part::default() });
            return page;
        };
        page.note.extend(view.pc.as_ref().map(|pc| Word::quiet(format!("{} · {}", pc.name, view.folder))));
        page.note.extend(view.kept_at.map(|at| Word::of(Tone::Asks, fill(language.kept(), day(at.date_naive(), language)))));
        if !view.ready() {
            page.parts.push(Part { items: vec![Item::Words(Word::quiet(if view.said.is_empty() { language.missing().to_owned() } else { view.said.clone() }))], ..Part::default() });
            return page;
        }
        page.parts.push(Part { items: vec![Item::Field(Field { writing: Writing::Search, wide: 360.0, ..Field::new(FIND, "", language.file_name()) })], shape: Shape::Plain, ..Part::default() });
        let sought = on.field(FIND);
        if !sought.is_empty() {
            page.parts.push(found(on, &spot, sought));
            return page;
        }
        page.parts.push(list(on, &spot, folder, view));
        let readme = view.readme().map(|entry| child(folder, &entry.name, Kind::File));
        if let Some((path, words, opened)) = readme.and_then(|path| data.opened.as_ref().filter(|(at, _)| *at == spot.key(&path)).and_then(|(_, opened)| opened.words.as_ref().map(|words| (path, words, opened)))) {
            page.parts.push(Part { icon: Some(IconName::BookOpen), title: name_of(&path).into(), items: vec![drawn(&path, words, opened.lines, opened.view.language.as_deref())], ..Part::default() });
        }
        page
    }
}
