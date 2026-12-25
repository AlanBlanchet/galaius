//! A new project: from its name alone, its folder made on a computer of his, or from a folder already there.

use std::collections::HashMap;
use std::time::Duration;

use galaius_ui_core::client::{encode, Body, Error};
use galaius_ui_core::lists::{Named, Project};
use galaius_ui_core::making::{self, Folder, PcFolders, Placement, Suggested};
use galaius_ui_core::pcs::{names, parts, Identity, Inside, Level};
use galaius_ui_core::platform::Pending;
use gpui_kit::assets::IconName;
use serde_json::json;

use super::{page_of, CHAT, PROJECTS};
use crate::sheet::{finds, Act, After, Errand, Face, Field, Item, Key, Line, On, Over, Page, Part, Place, Read, Shape, Tone, Word, Writing};
use crate::view::{ago, HisReads};
use crate::words::{fill, Language, Words as _};

/// The page that makes a project.
pub const NEW: &str = "#chat?new=1";
/// The names of the fields: his new project's, the one of the folder he chose, the folder he looks for.
const NAME: &str = "name";
const FOLDER: &str = "folder-name";
const FIND: &str = "find-folder";
/// From this many folders on, a field finds one by its name; a computer's folders agents do not reach yet fold after these.
const FIND_FROM: usize = 9;
const FOLDED: usize = 24;
/// How long the folder of a new project is waited for before it opens, and how often it is looked at.
const MADE_WITHIN: usize = 20;
const LOOK: Duration = Duration::from_secs(1);

galaius_ui_core::words! {
    trait Says {
        projects: "Projets", "Projects";
        scratch: "Partir de zéro", "Start from scratch";
        makes_there: "Galaius crée son dossier sur le PC choisi : {}", "Galaius makes its folder on the PC you choose: {}";
        makes_later: "Créé avec son nom seul ; Galaius crée son dossier au premier lancement sur un PC.", "Made with its name alone; Galaius makes its folder at its first launch on a PC.";
        its_name: "<nom>", "<name>";
        project_name: "Nom du projet", "Project name";
        name_hint: "Son nom", "Its name";
        which: "Sur quel PC", "On which PC";
        create: "Créer le projet", "Create the project";
        creating: "Création…", "Creating…";
        no_name: "Donnez un nom au projet.", "Give the project a name.";
        taken: "Vous avez déjà un projet de ce nom.", "You already have a project with this name.";
        half: "Le projet est créé, mais son dossier n’a pas pu être créé sur {}.", "The project is made, but its folder could not be made on {}.";
        open_project: "Ouvrir le projet", "Open the project";
        folders: "Vos dossiers", "Your folders";
        from_folder: "Ou partez d’un dossier déjà sur vos PC : le projet prend son nom.", "Or start from a folder already on your PCs: the project takes its name.";
        find: "Chercher un dossier", "Find a folder";
        refresh: "Actualiser", "Refresh";
        repository: "dépôt git", "git repository";
        folder_named: "dossier {}", "folder {}";
        opened_then: "ouvert aux agents à la création du projet", "opened to agents when the project is made";
        up_one: "Remonter", "Up one folder";
        nothing_in_it: "Aucun dossier dedans.", "No folder inside.";
        take_folder: "Prendre « {} »", "Take “{}”";
        another: "Autre dossier sur {}…", "Another folder on {}…";
        none_there: "Tous les dossiers ouverts aux agents ici sont déjà dans un projet.", "Every folder open to agents here is already in a project.";
        no_such_folder: "Aucun dossier de ce PC ne porte ce nom.", "No folder of this PC has that name.";
        outdated: "Mettez à jour Galaius sur ce PC pour voir ses dossiers ici.", "Update Galaius on this PC to see its folders here.";
        agents_off: "Les agents sont coupés sur ce PC : activez-les depuis sa page pour voir ses dossiers.", "Agents are off on this PC: turn them on from its page to see its folders.";
        unanswered: "Il ne répond pas. Actualisez dans un instant.", "It is not answering. Refresh in a moment.";
        coming_back: "Il s’est coupé et se reconnecte tout seul : ses dossiers s’affichent ici dès son retour.", "It dropped and reconnects by itself: its folders show here as soon as it is back.";
        offline: "Leurs dossiers s’affichent ici quand ils sont connectés.", "Their folders show here once they are connected.";
        is_connected: "connecté", "connected";
        seen: "hors ligne · vu {}", "offline · last seen {}";
        never_seen: "pas encore connecté", "not connected yet";
        no_pc: "Aucun PC n’est encore relié à votre compte.", "No PC is connected to your account yet.";
        add_pc: "Ajouter un PC", "Add a PC";
    }
}

#[derive(Default)]
pub struct Making {
    pcs: Option<Vec<PcFolders>>,
    identities: Vec<Identity>,
    projects: Vec<Project>,
    /// The whole paths his past conversations name.
    known: Vec<String>,
    /// The computer his project starts on, when he chose one.
    pc: Option<String>,
    /// The folder pressed: on which computer, where.
    chosen: Option<(String, String)>,
    /// Where he looks for another folder: on which computer, where in it.
    looking: Option<(String, String)>,
    /// What is in each folder he looked into.
    inside: HashMap<(String, String), Vec<String>>,
    /// The folders he found that way, by computer.
    found: Vec<(String, Folder)>,
    /// What the computer says while it makes the folder.
    said: Option<String>,
    /// Made, its folder not: the project, the computer, why.
    half: Option<(Named, String, String)>,
}

impl Making {
    /// Its name, numbered where another of his computers has the same.
    fn named(&self, pc: &PcFolders) -> String {
        let all = self.pcs.iter().flatten().map(|pc| (pc.machine_id.as_str(), pc.name.as_str()));
        names(all, &self.identities).remove(&pc.machine_id).unwrap_or_else(|| pc.name.clone())
    }
}

fn go_on(project: Named) -> After<Making> {
    After { put: Some(Box::new(|data| *data = Making::default())), act: Act::Project(project), clears: vec![NAME.into(), FOLDER.into()], ..After::default() }
}

/// The empty folder of `project` made on `machine`, followed until it is there; refused: the project stays, and why is said.
fn folder(errand: Errand<Making>, project: Named, machine: String) -> Pending<Result<After<Making>, Error>> {
    Box::pin(async move {
        let reads = errand.reads.clone();
        let asked = reads.write::<Placement>(&["projects", &project.id, "machines", &machine, "create"], Body::Json(json!({ "choice": "empty", "repository": null, "source_id": null }))).await;
        match asked {
            Ok(row) => errand.tell(move |data| data.said = Some(row.reason)),
            Err(error) => {
                let why = match error {
                    Error::Refused(refusal) => refusal.said.unwrap_or_default(),
                    _ => String::new(),
                };
                return Ok(After::put(move |data: &mut Making| data.half = Some((project, machine, why))));
            }
        }
        for _ in 0..MADE_WITHIN {
            let rows = reads.get::<Vec<Placement>>(&["projects", &project.id, "placements"], "").await.unwrap_or_default();
            if let Some(row) = rows.into_iter().find(|row| row.machine_id == machine) {
                let made = row.made();
                errand.tell(move |data| data.said = Some(row.reason));
                if made {
                    break;
                }
            }
            reads.rest(LOOK).await;
        }
        Ok(go_on(project))
    })
}

fn create(name: String, colour: &'static str, rules: serde_json::Value, errand: &Errand<Making>) -> Pending<Result<Named, Error>> {
    errand.reads.write(&["projects"], Body::Json(json!({ "name": name, "colour": colour, "rules": rules })))
}

fn problem(name: &str, projects: &[Project], language: Language) -> &'static str {
    if name.is_empty() { language.no_name() } else if making::taken(name, projects) { language.taken() } else { "" }
}

/// Why a computer lists no folder.
fn silent(pc: &PcFolders, language: Language) -> &'static str {
    match pc.state.as_str() {
        "listed" => language.none_there(),
        "outdated" => language.outdated(),
        "agents_off" => language.agents_off(),
        "reconnecting" => language.coming_back(),
        _ => language.unanswered(),
    }
}

/// His project's name and the computer it starts on.
fn scratch(on: &On<Making>) -> Part<Making> {
    let (data, language) = (on.data, on.language);
    let name = on.field(NAME).to_owned();
    let ready: Vec<&PcFolders> = data.pcs.iter().flatten().filter(|pc| pc.listed()).collect();
    let pc = ready.iter().find(|pc| Some(&pc.machine_id) == data.pc.as_ref()).or(ready.first()).copied();
    let hint = match pc {
        Some(pc) => {
            let folder = if name.is_empty() { language.its_name().to_owned() } else { making::folder_of(&name) };
            fill(language.makes_there(), making::made_at(&folder, pc.windows()))
        }
        None => language.makes_later().to_owned(),
    };
    let mut items = Vec::new();
    if let Some((project, machine, why)) = &data.half {
        let named = data.pcs.iter().flatten().find(|pc| pc.machine_id == *machine).map(|pc| data.named(pc)).unwrap_or_default();
        let (again, machine) = (project.clone(), machine.clone());
        items.push(Item::Words(Word::of(Tone::Asks, format!("{} {why}", fill(language.half(), named)))));
        items.push(Item::Keys(vec![
            Key::new(language.retry(), Act::send("half", move |errand| folder(errand, again.clone(), machine.clone()))).strong(),
            Key::new(language.open_project(), Act::Project(project.clone())),
            Key::new(language.settings(), Act::go(format!("#chat?project={}&settings=1", encode(&project.id)))),
        ]));
        return Part { title: language.scratch().into(), hint, items, shape: Shape::Plain, ..Part::default() };
    }
    let (making, wrong) = (on.going("scratch"), problem(&name, &data.projects, language));
    let (colour, on_pc) = (making::colour(&data.projects), pc.map(|pc| pc.machine_id.clone()));
    let make = if wrong.is_empty() {
        Act::send("scratch", move |errand| {
            let (made, on_pc) = (create(errand.field(NAME), colour, json!([]), &errand), on_pc.clone());
            Box::pin(async move {
                let project = made.await?;
                match on_pc {
                    Some(machine) => folder(errand, project, machine).await,
                    None => Ok(go_on(project)),
                }
            })
        })
    } else {
        Act::Rest
    };
    items.push(Item::Field(Field { problem: if name.is_empty() || making { String::new() } else { wrong.into() }, enter: make.clone(), ..Field::new(NAME, language.project_name(), language.name_hint()) }));
    if let Some(pc) = pc {
        let chips = ready.iter().map(|one| {
            let id = one.machine_id.clone();
            Key::new(data.named(one), Act::set(move |data: &mut Making| data.pc = Some(id.clone()))).lit(one.machine_id == pc.machine_id)
        });
        items.push(Item::Choice(language.which().into(), chips.collect()));
    }
    items.push(Item::Keys(vec![Key::new(if making { language.creating() } else { language.create() }, make).strong().off(!wrong.is_empty())]));
    items.extend(data.said.iter().filter(|_| making).map(|said| Item::Words(Word::quiet(said.clone()))));
    Part { title: language.scratch().into(), hint, items, shape: Shape::Plain, ..Part::default() }
}

/// One folder; pressed, the project it makes: its name, and the key that makes it.
fn line(pc: &PcFolders, at: &Folder, on: &On<Making>) -> Line<Making> {
    let (data, language) = (on.data, on.language);
    let facts = [
        at.repository.as_ref().map(|_| language.repository().to_owned()),
        (at.folder != at.name).then(|| fill(language.folder_named(), &at.folder)),
        (!at.open).then(|| language.opened_then().to_owned()),
    ];
    let words = facts.into_iter().flatten().collect::<Vec<_>>().join(" · ");
    let key = (pc.machine_id.clone(), at.path.clone());
    let lit = data.chosen.as_ref() == Some(&key);
    let mut under = Vec::new();
    if lit {
        let field = format!("{FOLDER}|{}|{}", key.0, key.1);
        let (name, making) = (on.fields.get(&field).map_or(at.name.as_str(), |name| name.trim()).to_owned(), on.going("from-folder"));
        let wrong = problem(&name, &data.projects, language);
        let known: Vec<&str> = data.projects.iter().flat_map(|project| project.rules.iter().filter_map(|rule| rule.path.as_deref())).chain(data.known.iter().map(String::as_str)).collect();
        let (colour, rule) = (making::colour(&data.projects), making::rule(&known, &pc.roots, &at.path));
        let (named, machine, closed) = (name.clone(), pc.machine_id.clone(), (!at.open).then(|| at.path.clone()));
        let make = Act::send("from-folder", move |errand| {
            let (named, rule, machine, closed) = (named.clone(), rule.clone(), machine.clone(), closed.clone());
            Box::pin(async move {
                // Opened to agents first: the project would start on a folder none of them reaches.
                if let Some(path) = closed {
                    errand.reads.set_folder(&machine, &path, Some(Level::Edit)).await?;
                }
                create(named, colour, json!([{ "kind": "folder", "path": rule }]), &errand).await.map(go_on)
            })
        });
        let make = if wrong.is_empty() { make } else { Act::Rest };
        under.push(Item::Field(Field { first: at.name.clone(), problem: if making { String::new() } else { wrong.into() }, enter: make.clone(), ..Field::new(field, language.project_name(), language.name_hint()) }));
        under.push(Item::Keys(vec![Key::new(if making { language.creating() } else { language.create() }, make).strong().off(!wrong.is_empty())]));
    }
    let act = Act::set(move |data: &mut Making| data.chosen = if data.chosen.as_ref() == Some(&key) { None } else { Some(key.clone()) });
    Line { face: Face::Icon(IconName::Folder), title: at.name.clone(), words: vec![Word::quiet(words)], act, lit, under, ..Line::default() }
}

fn look(machine: &str, at: String) -> Act<Making> {
    let machine = machine.to_owned();
    Act::set(move |data: &mut Making| data.looking = Some((machine.clone(), at.clone())))
}

/// The folders of a computer, one inside the other, until he takes one.
fn looking(on: &On<Making>, pc: &PcFolders, at: &str) -> Over<Making> {
    let (data, language, machine) = (on.data, on.language, &pc.machine_id);
    let trail = [data.named(pc)].into_iter().chain(parts(at).into_iter().map(str::to_owned)).collect::<Vec<_>>().join(" › ");
    let mut items = vec![Item::Words(Word::quiet(trail))];
    if !at.is_empty() {
        items.push(Item::Keys(vec![Key::new(language.up_one(), look(machine, at.rsplit_once('/').map_or(String::new(), |(up, _)| up.to_owned()))).icon(IconName::ArrowLeft)]));
    }
    let inside = data.inside.get(&(machine.clone(), at.to_owned()));
    let field = format!("{FIND}|{machine}|{at}");
    let sought = on.field(&field).to_owned();
    items.push(Item::Field(Field { writing: Writing::Search, wide: 640.0, ..Field::new(field, "", language.find()) }));
    items.extend(inside.into_iter().flatten().filter(|one| finds(&sought, &[one])).map(|one| {
        let path = if at.is_empty() { one.clone() } else { format!("{at}/{one}") };
        Item::Line(Line { face: Face::Icon(IconName::Folder), title: one.clone(), act: look(machine, path), ..Line::default() })
    }));
    if inside.is_some_and(Vec::is_empty) {
        items.push(Item::Words(Word::quiet(language.nothing_in_it())));
    }
    let name = parts(at).last().copied().unwrap_or_default().to_owned();
    let (key, words) = ((machine.clone(), at.to_owned()), fill(language.take_folder(), &name));
    let open = pc.roots.iter().any(|root| at == root || at.starts_with(&format!("{}/", root.trim_end_matches('/'))));
    let folder = Folder { path: at.to_owned(), name: name.clone(), folder: name, repository: None, open };
    let take = Act::set(move |data: &mut Making| {
        let listed = data.pcs.iter().flatten().filter(|pc| pc.machine_id == key.0).flat_map(|pc| &pc.folders).any(|one| one.path == key.1);
        if !listed && !data.found.contains(&(key.0.clone(), folder.clone())) {
            data.found.push((key.0.clone(), folder.clone()));
        }
        (data.chosen, data.looking) = (Some(key.clone()), None);
    });
    let failed = on.errors.keys().any(|key| key.starts_with("inside|"));
    Over { title: fill(language.another(), data.named(pc)), items, keys: (!at.is_empty()).then(|| Key::new(words, take).strong()).into_iter().collect(), close: Act::set(|data: &mut Making| data.looking = None), waits: inside.is_none() && !failed }
}

impl Place for Making {
    type Data = Self;

    fn draws(address: &str) -> bool {
        page_of(address) == CHAT && galaius_ui_core::client::said_of(address, "new").is_some()
    }

    fn reads(on: &On<Self>) -> Vec<Read<Self>> {
        let looked = on.data.looking.iter().map(|(machine, at)| {
            let (key, id) = ((machine.clone(), at.clone()), machine.clone());
            let query = format!("?path={}", encode(at));
            Read::of(format!("inside|{machine}|{at}"), move |reads: HisReads| reads.get(&["machines", &id, "places", "browse"], &query), move |data: &mut Self, inside: Inside| drop(data.inside.insert(key.clone(), inside.folders())))
        });
        // One that is on its way back is looked for again soon.
        let back = on.data.pcs.iter().flatten().any(|pc| pc.state == "reconnecting");
        let all = vec![
            Read::of("folders", |reads| reads.get(&["projects", "folders"], ""), |data: &mut Self, pcs| data.pcs = Some(pcs)).every(if back { 5 } else { 15 }),
            Read::of("identities", |reads| reads.get(&["machines", "identities"], ""), |data: &mut Self, all| data.identities = all),
            Read::of("projects", |reads| reads.get(&["projects"], ""), |data: &mut Self, projects| data.projects = projects),
            Read::of("suggestions", |reads| reads.get(&["projects", "suggestions"], ""), |data: &mut Self, known: Vec<Suggested>| data.known = known.into_iter().map(|one| one.path).collect()),
        ];
        all.into_iter().chain(looked).collect()
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let (data, language) = (on.data, on.language);
        let over = data.looking.as_ref().and_then(|(machine, at)| data.pcs.iter().flatten().find(|pc| pc.machine_id == *machine).map(|pc| looking(on, pc, at)));
        let mut parts = vec![scratch(on)];
        let pcs: Vec<&PcFolders> = data.pcs.iter().flatten().collect();
        let many = pcs.iter().map(|pc| pc.folders.len()).sum::<usize>() >= FIND_FROM;
        let mut items = Vec::new();
        if many {
            items.push(Item::Field(Field { writing: Writing::Search, wide: 360.0, ..Field::new(FIND, "", language.find()) }));
        }
        if data.pcs.is_some() && pcs.is_empty() {
            items.push(Item::Words(Word::quiet(language.no_pc())));
            items.push(Item::Keys(vec![Key::new(language.add_pc(), Act::go(super::pcs::ADD)).icon(IconName::Plus)]));
        }
        parts.push(Part { title: language.folders().into(), hint: language.from_folder().into(), items, shape: Shape::Plain, waits: data.pcs.is_none() && !on.errors.contains_key("folders"), ..Part::default() });
        let sought = if many { on.field(FIND) } else { "" };
        for pc in pcs.iter().filter(|pc| pc.state != "offline") {
            let taken = data.found.iter().filter(|(machine, _)| *machine == pc.machine_id).map(|(_, at)| at);
            let found: Vec<&Folder> = taken.chain(&pc.folders).filter(|at| finds(sought, &[&at.name, &at.folder])).collect();
            let mut items: Vec<Item<Self>> = found.iter().map(|at| Item::Line(line(pc, at, on))).collect();
            if items.is_empty() {
                items.push(Item::Words(Word::quiet(if sought.is_empty() || pc.folders.is_empty() { silent(pc, language) } else { language.no_such_folder() })));
            }
            let other = pc.listed().then(|| Key::new(fill(language.another(), data.named(pc)), look(&pc.machine_id, String::new())).icon(IconName::Folder));
            let (keys, below) = other.into_iter().partition(|_| !on.narrow);
            items.extend(Some(below).filter(|below: &Vec<_>| !below.is_empty()).map(Item::Keys));
            parts.push(Part { icon: Some(IconName::Monitor), title: data.named(pc), count: pc.listed().then_some(pc.folders.len()), keys, items, first: if sought.is_empty() { FOLDED } else { 0 }, ..Part::default() });
        }
        let away: Vec<Item<Self>> = pcs
            .iter()
            .filter(|pc| pc.state == "offline")
            .map(|pc| {
                let seen = pc.last_seen.map_or_else(|| language.never_seen().to_owned(), |at| fill(language.seen(), ago(at, on.now, language)));
                Item::Line(Line { face: Face::Icon(IconName::Monitor), title: data.named(pc), aside: vec![Word::quiet(seen)], ..Line::default() })
            })
            .collect();
        if !away.is_empty() {
            parts.push(Part { hint: language.offline().into(), items: away, first: 3, ..Part::default() });
        }
        Page { above: vec![Key::new(language.projects(), Act::go(PROJECTS))], title: language.new_project().into(), parts, over, ..Page::default() }
    }
}
