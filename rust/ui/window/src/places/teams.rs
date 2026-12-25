//! His teams of agents wherever they are drawn (the Library, a team's page, a project's sheet): what is known of them, one
//! press on them, and their pieces. A place that draws them holds a `Book`.

use std::collections::{BTreeSet, HashMap};
use std::time::Duration;

use galaius_ui_core::client::{encode, uuid, Body, Error};
use galaius_ui_core::library::Agent;
use galaius_ui_core::lists::{Named, Project};
use galaius_ui_core::teams::{self, free_name, off_above, places_said, ActionRow, Changed, Givable, Givables, Here, Level, Like, Listed, Node, Nodes, Start, Team, Tool, MAIN};
use gpui_kit::assets::IconName;
use serde_json::{json, Value};

use crate::sheet::{finds, Act, After, Errand, Face, Field, Item, Key, Line, On, Over, Part, Read, Shape, Tone, Word, Writing};
use crate::words::{fill, Language, Words as _};

/// The page of one team, and the sheet of a project's.
pub const TEAM: &str = "#prompts/teams/";
const FIND_FOLDER: &str = "team-folder";
/// How long he stops writing before what he looks for is asked.
pub const PAUSE: Duration = Duration::from_millis(250);

pub fn sheet_of(project: &str, agent: Option<&str>) -> String {
    format!("#chat?project={}&team={}", encode(project), encode(agent.unwrap_or("1")))
}

galaius_ui_core::words! {
    pub trait TeamWords {
        teams: "Équipes", "Teams";
        no_team: "Aucune équipe pour l’instant.", "No team yet.";
        create_team: "Créer une équipe", "Create a team";
        new_team: "Nouvelle équipe", "New team";
        a_team: "Équipe", "Team";
        is_here: "Ici", "Here";
        make_team: "Créer l’équipe", "Make the team";
        pick_one: "Choisissez au moins un agent.", "Pick at least one agent.";
        team_name: "Nom de l’équipe", "Name of the team";
        agents: "Agents", "Agents";
        find_agent: "Rechercher un agent", "Search an agent";
        no_agent: "Aucun agent ne porte ce nom.", "No agent has this name.";
        start_from: "Partir de", "Start from";
        as_before: "Comme avant.", "As before.";
        applied_on: "{} Appliqué sur {}.", "{} Applied on {}.";
        is_made: "{} est faite.", "{} is made.";
        works_here: "{} travaille ici.", "{} works here now.";
        works_on_now: "{} travaille sur {}.", "{} works on {} now.";
        replaces: "{} remplace {} sur {}.", "{} replaces {} on {}.";
        off_project: "{} n’est plus sur {}.", "{} is off {}.";
        saved_same: "Enregistré. L’accès de chaque agent est le même.", "Saved. Every agent’s access is the same.";
        changed_meanwhile: "Cela a changé entre-temps. Rien n’a été annulé.", "It changed meanwhile. Nothing was undone.";
        name_taken: "Une autre équipe porte ce nom.", "Another team has this name.";
        has_team: "Une équipe y travaille déjà. Rien n’a changé.", "A team already works there. Nothing changed.";
        folder_first: "Choisissez d’abord le dossier du projet. Rien n’a changé.", "Choose the project’s folder first. Nothing changed.";
        given_elsewhere: "Il se donne sur la page de l’agent. Rien n’a changé.", "It is given on the agent’s own page. Nothing changed.";
        access_differs: "Pas enregistré : l’accès d’un agent aurait changé.", "Not saved: an agent’s access would have changed.";
        nothing_to_save: "Pas enregistré : aucun agent n’a de connecteur ici.", "Not saved: no agent has a connector here.";
        outside_folder: "Ce dossier est hors du dossier du projet. Rien n’a changé.", "This folder is outside the project’s folder. Nothing changed.";
        no_folder: "Ce dossier n’existe plus. Rien n’a changé.", "This folder is gone. Nothing changed.";
        level_not_offered: "Jamais plus que ce que le connecteur autorise. Rien n’a changé.", "Never more than the connector allows. Nothing changed.";
        too_many: "C’est plus que ce qu’une équipe contient. Rien n’a changé.", "That is more than a team holds. Nothing changed.";
        level_allowed: "Autorisé", "Allowed";
        level_tap: "Vous demande", "Asks you";
        level_off: "Désactivé", "Off";
        off_everywhere: "Désactivé dans tous les projets", "Off in every project";
        off_here: "Désactivé dans ce projet", "Off in this project";
        connect_it: "Connecter", "Connect";
        here_no_connector: "Aucun connecteur n’est encore connecté.", "No connector is connected yet.";
        open_connectors: "Ouvrir Connecteurs", "Open Connectors";
        whole: "Tout {}", "Whole {}";
        choose_folder: "Choisir un dossier", "Choose a folder";
        like_project: "Porte le nom du projet", "Named like the project";
        find_folder: "Rechercher un dossier", "Search a folder";
        no_folder_here: "Aucun dossier ici.", "No folder here.";
        open_inside: "Ouvrir {}", "Open {}";
        reads_now: "Lecture…", "Reading…";
        up: "Revenir au début", "Back to the top";
    }
}

/// What a press did, in one line.
struct Said {
    words: String,
    undo: Option<String>,
    failed: bool,
}

/// A team being made.
#[derive(Clone, Default)]
pub struct Draft {
    id: String,
    name: String,
    agents: BTreeSet<String>,
    connectors: BTreeSet<String>,
    /// Put there once made.
    project: Option<Named>,
}

/// What is known of his teams, his agents and who works where.
#[derive(Default)]
pub struct Book {
    pub listed: Option<Listed>,
    pub agents: Option<Vec<Agent>>,
    pub tools: Vec<Givable>,
    pub projects: Vec<Project>,
    pub here: HashMap<String, Here>,
    pub draft: Option<Draft>,
    said: Option<Said>,
    pub folders: Folders,
}

/// The folders of a connector he looks through.
#[derive(Default)]
pub struct Folders {
    pub like: HashMap<String, Like>,
    nodes: HashMap<String, Vec<Node>>,
    /// The one he is in.
    at: Option<Node>,
}

pub trait Holds: Default + 'static {
    fn book(&self) -> &Book;
    fn book_mut(&mut self) -> &mut Book;
}

fn put<D: Holds, A: 'static>(put: impl Fn(&mut Book, A) + 'static) -> impl Fn(&mut D, A) + 'static {
    move |data, answer| put(data.book_mut(), answer)
}

/// What every place with teams reads.
pub fn reads<D: Holds>() -> Vec<Read<D>> {
    vec![
        Read::of("teams", |reads| reads.get(&["teams"], ""), put(|book, listed: Listed| book.listed = Some(listed))),
        Read::of("agents", |reads| reads.get(&["agents"], ""), put(|book, agents: Vec<Agent>| book.agents = Some(agents))),
        Read::maybe("tools", |reads| reads.get(&["connector-permissions"], ""), put(|book, tools: Givables| book.tools = tools.ready())),
        Read::of("projects", |reads| reads.get(&["projects"], ""), put(|book, projects: Vec<Project>| book.projects = projects)),
    ]
}

/// Who works on `project`.
pub fn read_here<D: Holds>(project: &str) -> Read<D> {
    let (id, at) = (project.to_owned(), project.to_owned());
    Read::of(format!("here|{project}"), move |reads| reads.get(&["projects", &id, "team"], ""), put(move |book, here: Here| drop(book.here.insert(at.clone(), here))))
}

impl Book {
    /// What the last press did is news once.
    pub fn left(&mut self) {
        self.said = None;
    }

    /// An agent as every place names it, with its face.
    pub fn face(&self, id: &str, name: &str, main: bool, language: Language) -> (Face, String) {
        let known = self.agents.iter().flatten().find(|agent| agent.id == id);
        let role = known.and_then(|agent| agent.role_key.clone()).or_else(|| main.then(|| MAIN.to_owned()));
        let called = known.map_or_else(|| teams::called(name, None, role.as_deref(), language), |agent| agent.called(language));
        (Face::Role(role.unwrap_or_else(|| id.to_owned()), called.clone()), called)
    }

    /// What the last press did, said on the page's one line.
    pub fn tell(&mut self, words: String) {
        self.said = Some(Said { words, undo: None, failed: false });
    }

    fn landed(&mut self, changed: Changed, words: String) {
        self.said = Some(Said { words, undo: changed.undo, failed: false });
        self.listed.get_or_insert_default().teams = changed.teams;
        if let Some(here) = changed.project {
            self.here.insert(here.project.id.clone(), here);
        }
    }
}

pub fn logo(tool: &Tool) -> Face {
    Face::Service(tool.service.clone(), tool.name.clone())
}

/// Why the server said no to a change of a team, where it has its own words.
fn refused(code: &str, language: Language) -> Option<&'static str> {
    Some(match code {
        "changed_meanwhile" => language.changed_meanwhile(),
        "name_taken" => language.name_taken(),
        "has_team" => language.has_team(),
        "folder_not_chosen" => language.folder_first(),
        "given_elsewhere" => language.given_elsewhere(),
        "access_differs" => language.access_differs(),
        "nothing_to_save" => language.nothing_to_save(),
        "outside_project_folder" => language.outside_folder(),
        "no_folder" => language.no_folder(),
        "level_not_offered" => language.level_not_offered(),
        "too_many" => language.too_many(),
        _ => return None,
    })
}

/// One change of a team or of who works on a project: what it did is said on the page's one line, with the way to undo it.
pub fn press<D: Holds>(key: impl Into<String>, language: Language, at: &[&str], body: Body, words: impl Fn(&Changed) -> String + 'static) -> Act<D> {
    press_then(key, language, at, body, words, None)
}

/// The same, leading to an address once done.
pub fn press_then<D: Holds>(key: impl Into<String>, language: Language, at: &[&str], body: Body, words: impl Fn(&Changed) -> String + 'static, to: Option<String>) -> Act<D> {
    let at: Vec<String> = at.iter().map(|part| (*part).to_owned()).collect();
    let words = std::rc::Rc::new(words);
    Act::send(key, move |errand: Errand<D>| {
        let sent = errand.reads.write::<Changed>(&at.iter().map(String::as_str).collect::<Vec<_>>(), body.clone());
        let (words, to) = (words.clone(), to.clone());
        Box::pin(async move {
            match sent.await {
                Ok(changed) => {
                    let said = words(&changed);
                    let put = move |data: &mut D| {
                        let book = data.book_mut();
                        book.draft = None;
                        book.landed(changed, said);
                    };
                    Ok(After { act: to.map_or(Act::Rest, Act::Go), ..After::put(put) })
                }
                Err(Error::Refused(refusal)) if refused(&refusal.code, language).is_some() => {
                    let words = refused(&refusal.code, language).unwrap_or_default().to_owned();
                    Ok(After::put(move |data: &mut D| data.book_mut().said = Some(Said { words, undo: None, failed: true })))
                }
                Err(error) => Err(error),
            }
        })
    })
}

/// A team's change, said with the projects it reached.
pub fn reached(words: &str, changed: &Changed, language: Language) -> String {
    let places: Vec<&str> = changed.reached.iter().map(|one| one.name.as_str()).collect();
    if places.is_empty() { words.to_owned() } else { fill(&fill(language.applied_on(), words), places_said(&places, language)) }
}

/// The page's one line on the last press.
pub fn said<D: Holds>(on: &On<D>) -> Option<Part<D>> {
    let said = on.data.book().said.as_ref()?;
    let language = on.language;
    let undo = said.undo.as_ref().map(|change| Key::new(language.undo(), press("undo", language, &["team-changes", change, "undo"], Body::Empty, move |_| language.as_before().into())).icon(IconName::Undo2));
    let line = Line { face: Face::Icon(if said.failed { IconName::TriangleAlert } else { IconName::Check }), title: said.words.clone(), keys: undo.into_iter().collect(), ..Line::default() };
    Some(Part { items: vec![Item::Line(line)], ..Part::default() })
}

/// A team as a card: who is in it, then what it opens and where it works.
pub fn card<D: Holds>(on: &On<D>, team: &Team, act: Act<D>, lit: bool) -> Item<D> {
    let (book, language) = (on.data.book(), on.language);
    let faces = team.agents.iter().map(|agent| book.face(&agent.id, &agent.name, agent.main, language).0);
    let tools: Vec<&str> = team.connectors.iter().map(|tool| tool.name.as_str()).collect();
    let places: Vec<&str> = team.projects.iter().map(|project| project.name.as_str()).collect();
    let words = [tools.join(", "), places_said(&places, language)].into_iter().filter(|words| !words.is_empty()).collect::<Vec<_>>().join(" · ");
    Item::Line(Line { title: team.name.clone(), words: vec![Word::quiet(words)], marks: faces.collect(), act, lit, aside: lit.then(|| Word::framed(Tone::Good, language.is_here())).into_iter().collect(), ..Line::default() })
}

/// What he can start from while he has no team: a project whose agents already hold something becomes one.
pub fn starts<'a, D: Holds>(on: &'a On<D>, but: Option<&'a str>, to: impl Fn(&str) -> Option<String> + 'a) -> Vec<Item<D>> {
    let (book, language) = (on.data.book(), on.language);
    let start = |start: &Start| {
        let id = uuid();
        let act = press_then(format!("start|{}", start.project.id), language, &["projects", &start.project.id, "team"], Body::Json(json!({ "id": id, "name": Value::Null })), move |_| language.saved_same().into(), to(&id));
        let faces = start.agents.iter().map(|agent| book.face(&agent.id, &agent.name, false, language).0);
        Item::Line(Line { title: start.project.name.clone(), marks: faces.collect(), act, ..Line::default() })
    };
    let listed = book.listed.iter().filter(|listed| listed.teams.is_empty());
    listed.flat_map(|listed| &listed.starts).filter(|start| Some(start.project.id.as_str()) != but).map(start).collect()
}

/// A tile that adds something.
pub fn plus<D: Holds>(words: &str, act: Act<D>) -> Item<D> {
    Item::Line(Line { face: Face::Icon(IconName::Plus), title: words.into(), act, ..Line::default() })
}

/// His agents to choose among, the main one apart: found by name, the ones taken lit.
pub fn picks<D: Holds>(on: &On<D>, field: &str, taken: impl Fn(&str) -> bool, act: impl Fn(&Agent, &str) -> Act<D>) -> Vec<Item<D>> {
    let (book, language, sought) = (on.data.book(), on.language, on.field(field));
    let mut items = vec![Item::Field(Field { writing: Writing::Search, wide: 640.0, ..Field::new(field, "", language.find_agent()) })];
    let mut all: Vec<(String, &Agent)> = book.agents.iter().flatten().filter(|agent| !agent.main() && (!agent.trial() || taken(&agent.id))).map(|agent| (agent.called(language), agent)).collect();
    all.sort_by_key(|(name, _)| galaius_ui_core::words::plain(name));
    let found = all.into_iter().filter(|(name, _)| finds(sought, &[name])).map(|(name, agent)| {
        let lit = taken(&agent.id);
        let mark = if lit { IconName::Check } else { IconName::Plus };
        let press = act(agent, &name);
        Item::Line(Line { face: book.face(&agent.id, &agent.name, false, language).0, lit, keys: vec![Key::new(name.clone(), press.clone()).icon(mark).small().lit(lit)], act: press, title: name, ..Line::default() })
    });
    items.extend(found);
    if items.len() == 1 && book.agents.is_some() {
        items.push(Item::Words(Word::quiet(language.no_agent())));
    }
    items
}

/// Begins a team: empty, or for `project`.
pub fn begin<D: Holds>(project: Option<Named>) -> Act<D> {
    Act::set(move |data: &mut D| {
        let name = project.as_ref().map(|project| project.name.clone()).unwrap_or_default();
        data.book_mut().draft = Some(Draft { id: uuid(), name, project: project.clone(), ..Draft::default() });
    })
}

/// The team he is making, over the page.
pub fn making<D: Holds>(on: &On<D>) -> Option<Over<D>> {
    let (book, language) = (on.data.book(), on.language);
    let draft = book.draft.as_ref()?;
    let taken: Vec<&str> = book.listed.iter().flat_map(|listed| &listed.teams).map(|team| team.name.as_str()).collect();
    let first = free_name(if draft.name.is_empty() { language.a_team() } else { &draft.name }, &taken);
    let field = format!("team-name|{}", draft.id);
    let name = if on.fields.contains_key(&field) { on.field(&field).to_owned() } else { first.clone() };
    let toggle = |of: fn(&mut Draft) -> &mut BTreeSet<String>, id: &str| {
        let id = id.to_owned();
        Act::set(move |data: &mut D| {
            let Some(draft) = data.book_mut().draft.as_mut() else { return };
            let chosen = of(draft);
            if !chosen.remove(&id) {
                chosen.insert(id.clone());
            }
        })
    };
    let ready = !name.is_empty() && !draft.agents.is_empty();
    let project = draft.project.clone();
    let body = json!({ "id": draft.id, "name": name, "agents": draft.agents, "connectors": draft.connectors, "project": project.as_ref().map(|project| &project.id) });
    let to = project.is_none().then(|| format!("{TEAM}{}", draft.id));
    let make = press_then("make-team", language, &["teams"], Body::Json(body), move |_| fill(if project.is_some() { language.works_here() } else { language.is_made() }, &name), to);
    let mut items = vec![Item::Field(Field { first, enter: if ready { make.clone() } else { Act::Rest }, wide: 640.0, ..Field::new(field, language.team_name(), "") })];
    if !book.tools.is_empty() {
        items.push(Item::Choice(language.connectors().into(), book.tools.iter().map(|one| Key::new(one.tool.name.clone(), toggle(|draft| &mut draft.connectors, &one.tool.id)).lit(draft.connectors.contains(&one.tool.id))).collect()));
    }
    items.extend(picks(on, "team-pick", |id| draft.agents.contains(id), |agent, _| toggle(|draft| &mut draft.agents, &agent.id)));
    let hint = (!ready).then(|| Key::new(language.pick_one(), Act::Rest).off(true));
    Some(Over {
        title: language.new_team().into(),
        items,
        keys: hint.into_iter().chain([Key::new(language.make_team(), make).strong().off(!ready)]).collect(),
        close: Act::set(|data: &mut D| data.book_mut().draft = None),
        waits: book.agents.is_none(),
    })
}

pub fn level_words(level: Level, language: Language) -> &'static str {
    match level {
        Level::Allowed => language.level_allowed(),
        Level::Tap => language.level_tap(),
        Level::Off => language.level_off(),
    }
}

/// Each kind of action with its level: the ones nothing above refuses to choose among, else what is in force and why.
pub fn action_rows<D: Holds>(rows: &[ActionRow], language: Language, above: impl Fn(&ActionRow) -> &'static str, choose: impl Fn(&str, Level) -> Act<D>) -> Vec<Item<D>> {
    rows.iter()
        .map(|row| {
            let name = row.name(language).to_owned();
            if row.choices.len() > 1 {
                return Item::Choice(name, row.choices.iter().map(|level| Key::new(level_words(*level, language), if *level == row.level { Act::Rest } else { choose(&row.kind, *level) }).lit(*level == row.level)).collect());
            }
            let words = if off_above(row) { above(row) } else { level_words(row.level, language) };
            Item::Line(Line { title: name, aside: vec![Word::quiet(words)], ..Line::default() })
        })
        .collect()
}

/// One connector of an agent's card: on or off, then what it may do with it.
pub struct Row<'a, D> {
    pub tool: &'a Tool,
    pub used: bool,
    pub turn: Act<D>,
    pub under: Vec<Item<D>>,
}

pub fn card_line<D: Holds>(row: Row<D>, language: Language) -> Item<D> {
    let tool = row.tool;
    // Its page is under its own name, whatever kind of connector it is.
    let page = format!("#connectors/{}", encode(tool.id.split_once(':').map_or(tool.id.as_str(), |(_, id)| id)));
    let connect = (!tool.connected).then(|| Key::new(language.connect_it(), Act::go(page)));
    let keys = connect.into_iter().chain([Key::switch("", row.used, row.turn)]).collect();
    Item::Line(Line { face: logo(tool), title: tool.name.clone(), words: vec![Word::quiet(tool.account.clone().unwrap_or_default())], keys, under: if row.used { row.under } else { Vec::new() }, ..Line::default() })
}

pub fn no_connector<D: Holds>(language: Language) -> Vec<Item<D>> {
    vec![Item::Words(Word::quiet(language.here_no_connector())), Item::Keys(vec![Key::new(language.open_connectors(), Act::go("#connectors")).icon(IconName::Plug)])]
}

// ---- where a connector reaches ------------------------------------------------------------------------------------

/// Where he looks for a folder of `connector`: the ones he looks for by name, else the ones in the folder he is in.
fn looks<D: Holds>(on: &On<D>, connector: &str, within: Option<&str>) -> String {
    let at = on.data.book().folders.at.as_ref().map(|node| node.id.as_str()).or(within).unwrap_or_default();
    format!("folders|{connector}|{at}|{}", on.field(FIND_FOLDER))
}

/// The folders he may choose from.
pub fn read_folders<D: Holds>(on: &On<D>, connector: &str, within: Option<&str>) -> Read<D> {
    let (key, sought) = (looks(on, connector, within), on.field(FIND_FOLDER).to_owned());
    let (source, at, held) = (connector.trim_start_matches("account:").to_owned(), key.split('|').nth(2).unwrap_or_default().to_owned(), key.clone());
    let ask = move |reads: crate::view::HisReads| -> galaius_ui_core::platform::Pending<Result<Nodes, Error>> {
        let (source, at, sought) = (source.clone(), at.clone(), sought.clone());
        Box::pin(async move {
            let node = if at.is_empty() { String::new() } else { format!("node={}", encode(&at)) };
            if sought.is_empty() {
                return reads.get(&["data", "sources", &source, "nodes"], &format!("?{node}")).await;
            }
            reads.rest(PAUSE).await;
            reads.get(&["data", "sources", &source, "search"], &format!("?q={}&folders=1&{node}", encode(&sought))).await
        })
    };
    Read::of(key, ask, put(move |book, nodes: Nodes| drop(book.folders.nodes.insert(held.clone(), nodes.items.into_iter().filter(|node| node.container).collect()))))
}

/// Where a connector reaches: the folder chosen, the one named like the project, all of it, or one of its own folders.
pub struct Reach<'a> {
    pub connector: &'a str,
    pub within: Option<&'a str>,
    pub chosen: Option<&'a Named>,
    pub like: Option<&'a Named>,
    pub whole: String,
    pub is_whole: bool,
}

pub fn folder_choice<D: Holds>(on: &On<D>, reach: &Reach, choose: impl Fn(Option<&Named>) -> Act<D>) -> Vec<Item<D>> {
    let (language, folders) = (on.language, &on.data.book().folders);
    let row = |face: IconName, title: &str, words: &str, lit: bool, act: Act<D>| Line { face: Face::Icon(face), title: title.to_owned(), words: vec![Word::quiet(words)], lit, act: if lit { Act::Rest } else { act }, ..Line::default() };
    let mut items = Vec::new();
    match (reach.chosen, reach.like) {
        (Some(chosen), _) => items.push(Item::Line(row(IconName::Folder, &chosen.name, "", true, Act::Rest))),
        (None, Some(like)) => items.push(Item::Line(row(IconName::Folder, &like.name, language.like_project(), false, choose(Some(like))))),
        (None, None) => {}
    }
    items.push(Item::Line(row(IconName::HardDrive, &reach.whole, "", reach.is_whole, choose(None))));
    items.push(Item::Field(Field { writing: Writing::Search, wide: 640.0, ..Field::new(FIND_FOLDER, "", language.find_folder()) }));
    if let Some(at) = &folders.at {
        items.push(Item::Line(Line { act: Act::set(|data: &mut D| data.book_mut().folders.at = None), ..row(IconName::ArrowLeft, &at.name, language.up(), false, Act::Rest) }));
    }
    match folders.nodes.get(&looks(on, reach.connector, reach.within)) {
        Some(nodes) if nodes.is_empty() => items.push(Item::Words(Word::quiet(language.no_folder_here()))),
        Some(nodes) => items.extend(nodes.iter().map(|node| {
            let inside = node.clone();
            let open = Key::new(fill(language.open_inside(), &node.name), Act::set(move |data: &mut D| data.book_mut().folders.at = Some(inside.clone()))).icon(IconName::ChevronRight).small();
            Item::Line(Line { keys: vec![open], ..row(IconName::Folder, &node.name, "", reach.chosen.is_some_and(|chosen| chosen.id == node.id), choose(Some(&Named { id: node.id.clone(), name: node.name.clone() }))) })
        })),
        None => items.push(Item::Words(Word::quiet(language.reads_now()))),
    }
    items
}

/// Teams as cards.
pub fn cards<D>(title: &str, items: Vec<Item<D>>) -> Part<D> {
    Part { title: title.into(), items, shape: Shape::Cards(260.0), ..Part::default() }
}
