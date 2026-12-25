//! Who works on a project: his team on it, what each agent may use there, and where each connector reaches.

use galaius_ui_core::client::{encode, uuid, Body};
use galaius_ui_core::lists::Named;
use galaius_ui_core::teams::{levels_once, Changed, Held, Here, Level, Like, Reach as There};
use gpui_kit::assets::IconName;
use serde_json::{json, Value};

use super::teams::{self, action_rows, card, card_line, cards, folder_choice, logo, making, press, press_then, sheet_of, Book, Holds, Reach, Row, TeamWords as _};
use super::{page_of, CHAT};
use crate::sheet::{Act, Face, Item, Key, Line, On, Over, Page, Part, Place, Read, Shape, Tone, Word};
use crate::words::{fill, Language, Words as _};

/// « All agents » where an agent's id goes.
const ALL: &str = "all";

galaius_ui_core::words! {
    trait Says {
        teams_of_his: "Vos équipes", "Your teams";
        everyone: "Tous les agents", "All agents";
        agents_here: "Agents ici", "Agents here";
        team_off: "Retirer l’équipe", "Take the team off";
        save_team: "Enregistrer comme équipe", "Save as team";
        nobody_yet: "Choisissez une équipe, ou ajoutez un agent.", "Choose a team, or add an agent.";
        works_here_now: "{} travaille ici.", "{} works here now.";
        off_this: "{} n’est plus sur ce projet.", "{} is off this project.";
        replaces_here: "{} remplace {} ici.", "{} replaces {} here.";
        uses_here: "{} utilise {} ici.", "{} uses {} here.";
        no_more_here: "{} n’utilise plus {} ici.", "{} no longer uses {} here.";
        changed_here: "Changé pour {}, ici seulement.", "Changed for {}, here only.";
        changed_all: "Changé pour tous les agents de {}.", "Changed for every agent of {}.";
        limited_to: "Limité à {} ici.", "Limited to {} here.";
        open_here: "{} est ouvert ici.", "{} is open here.";
        works_in: "{} travaille dans {}.", "{} works in {}.";
        works_in_all: "{} travaille dans le dossier du projet.", "{} works in the project’s folder.";
        for_all: "Pour tous les agents de ce projet", "For all this project’s agents";
        take_off: "Retirer de ce projet", "Take off this project";
        folder: "Dossier", "Folder";
        outside: "Il est hors du dossier du projet ({}) : il n’ouvre rien.", "It is outside the project’s folder ({}): it opens nothing.";
    }
}

#[derive(Default)]
pub struct Crew {
    book: Book,
}

impl Holds for Crew {
    fn book(&self) -> &Book {
        &self.book
    }

    fn book_mut(&mut self) -> &mut Book {
        &mut self.book
    }
}

/// Where he is in the sheet: the project's, then what it is open on.
struct Spot {
    project: String,
    agent: Option<String>,
}

impl Spot {
    fn of(on: &On<Crew>) -> Option<Self> {
        let agent = on.said("team").filter(|agent| !agent.is_empty() && agent != "1");
        on.said("project").map(|project| Self { project, agent })
    }

    /// The sheet with one more thing open.
    fn with(&self, name: &str, value: &str) -> String {
        format!("{}&{name}={}", sheet_of(&self.project, self.agent.as_deref()), encode(value))
    }

    fn here(&self) -> String {
        sheet_of(&self.project, self.agent.as_deref())
    }
}

/// Where a connector reaches there, in a few letters.
fn reach_words(here: &Here, one: &There, language: Language) -> Word {
    match &one.folder {
        _ if !one.folders => Word::quiet(one.account.clone().unwrap_or_default()),
        Some(folder) => Word::quiet(folder.name.clone()),
        None if here.whole(one) => Word::quiet(fill(language.whole(), &one.name)),
        None => Word::of(Tone::Asks, language.choose_folder()),
    }
}

fn overview(on: &On<Crew>, spot: &Spot, here: &Here, page: &mut Page<Crew>) {
    let (book, language) = (&on.data.book, on.language);
    let project = &here.project;
    let own = book.listed.iter().flat_map(|listed| &listed.teams).map(|team| {
        let lit = here.team.as_ref().is_some_and(|held| held.id == team.id);
        let name = team.name.clone();
        let words = move |changed: &Changed| match &changed.replaced {
            Some(replaced) => fill(&fill(language.replaces_here(), &name), &replaced.name),
            None => fill(language.works_here_now(), &name),
        };
        let act = if lit { Act::Rest } else { press(format!("team|{}", team.id), language, &["projects", &project.id, "team"], Body::Put(json!({ "team": team.id })), words) };
        card(on, team, act, lit)
    });
    let mut items: Vec<_> = own.collect();
    items.extend(teams::starts(on, Some(&project.id), |_| None));
    let mut keys = Vec::new();
    if let Some(team) = &here.team {
        let words = fill(language.off_this(), &team.name);
        keys.push(Key::new(language.team_off(), press("team-off", language, &["projects", &project.id, "team"], Body::Put(json!({ "team": Value::Null })), move |_| words.clone())));
    } else if here.staffed() {
        keys.push(Key::new(language.save_team(), press("save-team", language, &["projects", &project.id, "team"], Body::Json(json!({ "id": uuid(), "name": Value::Null })), move |_| language.saved_same().into())));
    }
    keys.push(Key::new(language.new_team(), teams::begin(Some(project.clone()))).icon(IconName::Plus));
    let hint = if !here.staffed() { language.nobody_yet() } else { "" };
    page.parts.push(Part { keys, hint: hint.into(), waits: book.listed.is_none() && !on.errors.contains_key("teams"), ..cards(language.teams_of_his(), items) });

    let play = here.in_play();
    if !play.is_empty() {
        let line = |one: &&There| {
            let page = format!("#connectors/{}", encode(one.id.split_once(':').map_or(one.id.as_str(), |(_, id)| id)));
            let connect = (!one.connected).then(|| Key::new(language.connect_it(), Act::go(page)));
            Item::Line(Line { face: logo(one), title: one.name.clone(), words: vec![reach_words(here, one, language)], keys: connect.into_iter().collect(), act: Act::go(spot.with("connector", &one.id)), ..Line::default() })
        };
        page.parts.push(cards(language.connectors(), play.iter().map(line).collect()));
    }
    let marks = |uses: &[Held]| uses.iter().filter(|held| held.used).filter_map(|held| here.connectors.iter().find(|one| one.id == held.connector)).map(|one| logo(one)).collect::<Vec<_>>();
    let mut tiles = vec![teams::plus(language.agent(), Act::go(spot.with("add", "1")))];
    if let Some(all) = &here.all_agents {
        tiles.push(Item::Line(Line { face: Face::Icon(IconName::Users), title: language.everyone().into(), marks: marks(&all.uses), act: Act::go(sheet_of(&project.id, Some(ALL))), ..Line::default() }));
    }
    tiles.extend(here.agents.iter().map(|agent| {
        let (face, title) = book.face(&agent.id, &agent.name, agent.main, language);
        Item::Line(Line { face, title, marks: marks(&agent.uses), act: Act::go(sheet_of(&project.id, Some(&agent.id))), ..Line::default() })
    }));
    page.parts.push(Part { title: language.agents().into(), items: tiles, shape: Shape::Tiles, ..Part::default() });
    page.over = if on.said("add").is_some() { Some(add(on, spot, here)) } else { making(on) };
}

fn add(on: &On<Crew>, spot: &Spot, here: &Here) -> Over<Crew> {
    let (book, language) = (&on.data.book, on.language);
    let is_here = |id: &str| here.agents.iter().any(|agent| agent.id == id);
    let mut items = teams::picks(on, "team-pick", is_here, |agent, name| {
        let there = is_here(&agent.id);
        let words = fill(if there { language.off_this() } else { language.works_here_now() }, name);
        press(format!("agent|{}", agent.id), language, &["projects", &here.project.id, "team", "agents"], Body::Put(json!({ "agent": agent.id, "here": !there })), move |_| words.clone())
    });
    // The main agent works on every project, and all of them may be given something at once: their cards alone say what.
    let main = book.agents.iter().flatten().find(|agent| agent.main() && !is_here(&agent.id)).map(|agent| (book.face(&agent.id, &agent.name, true, language), agent.id.as_str()));
    let everyone = ((Face::Icon(IconName::Users), language.everyone().to_owned()), ALL);
    let cards = main.into_iter().chain([everyone]).map(|((face, title), id)| Item::Line(Line { face, title, act: Act::go(sheet_of(&spot.project, Some(id))), ..Line::default() }));
    items.splice(1..1, cards);
    Over { title: language.agents_here().into(), items, close: Act::go(spot.here()), waits: book.agents.is_none(), ..Over::default() }
}

fn one_agent(on: &On<Crew>, spot: &Spot, here: &Here, id: &str, page: &mut Page<Crew>) {
    let (book, language, project) = (&on.data.book, on.language, &here.project);
    let all = id == ALL;
    let there = here.agents.iter().find(|agent| agent.id == id);
    let known = book.agents.iter().flatten().find(|agent| agent.id == id);
    let main = there.map(|agent| agent.main).or(known.map(|agent| agent.main())).unwrap_or_default();
    let (face, name) = if all { (Face::Icon(IconName::Users), language.everyone().to_owned()) } else { book.face(id, there.map(|agent| agent.name.as_str()).or(known.map(|agent| agent.name.as_str())).unwrap_or_default(), main, language) };
    let uses: &[Held] = if all { here.all_agents.as_ref().map_or(&[], |all| &all.uses) } else { there.map_or(&[], |agent| &agent.uses) };
    (page.face, page.title) = (face, name.clone());
    let line = |one: &There| {
        let held = Held::of(uses, &one.id);
        let used = held.is_some_and(|held| held.used);
        let rows = held.and_then(|held| held.kinds.as_ref()).unwrap_or(&one.kinds);
        let own = held.and_then(|held| held.folder.as_ref());
        let set = |key: String, used: bool, change: Option<(&str, Level)>, words: String| {
            let body = json!({ "agent": (!all).then_some(id), "connector": one.id, "used": used, "folder": own.map(|folder| &folder.id), "levels": levels_once(rows, change) });
            press(key, language, &["projects", &project.id, "team", "answers"], Body::Put(body), move |_| words.clone())
        };
        let words = fill(&fill(if used { language.no_more_here() } else { language.uses_here() }, &name), &one.name);
        let above = |row: &galaius_ui_core::teams::ActionRow| if one.kinds.iter().find(|kind| kind.kind == row.kind).is_some_and(|kind| kind.choices.len() == 1) { language.off_everywhere() } else { language.off_here() };
        let mut under = action_rows(rows, language, above, |kind, level| set(format!("level|{}|{kind}", one.id), true, Some((kind, level)), fill(language.changed_here(), &name)));
        if one.folders {
            let folder = own.or(one.folder.as_ref()).map(|folder| folder.name.clone());
            let reaches = one.whole || held.is_some_and(|held| held.used && held.reaches);
            let said = folder.unwrap_or_else(|| if reaches { fill(language.whole(), &one.name) } else { language.choose_folder().into() });
            // Its own folder is inside the project's: that one first.
            let to = spot.with(if one.chosen { "folder" } else { "connector" }, &one.id);
            under.push(Item::Line(Line { face: Face::Icon(IconName::Folder), title: language.folder().into(), words: vec![Word::quiet(said)], act: Act::go(to), ..Line::default() }));
            if held.and_then(|held| held.why.as_deref()) == Some("outside_folder") {
                under.push(Item::Words(Word::of(Tone::Bad, fill(language.outside(), one.folder.as_ref().map(|folder| folder.name.as_str()).unwrap_or_default()))));
            }
        }
        let turn = set(format!("use|{}", one.id), !used, None, words);
        card_line(Row { tool: one, used, turn, under }, language)
    };
    let items: Vec<_> = here.connectors.iter().map(line).collect();
    page.parts.push(Part { title: language.connectors().into(), items: if items.is_empty() { teams::no_connector(language) } else { items }, ..Part::default() });
    if !all && !main && there.is_some() {
        let words = fill(language.off_this(), &name);
        let off = press_then("take-off", language, &["projects", &project.id, "team", "agents"], Body::Put(json!({ "agent": id, "here": false })), move |_| words.clone(), Some(sheet_of(&project.id, None)));
        page.parts.push(Part { items: vec![Item::Keys(vec![Key::new(language.take_off(), off)])], shape: Shape::Plain, ..Part::default() });
    }
    // One agent's own folder, inside the project's.
    let Some(one) = on.said("folder").and_then(|id| here.connectors.iter().find(|one| one.id == id)) else { return };
    let own = Held::of(uses, &one.id);
    let rows = own.and_then(|held| held.kinds.as_ref()).unwrap_or(&one.kinds);
    let back = spot.here();
    let choose = |folder: Option<&Named>| {
        let body = json!({ "agent": (!all).then_some(id), "connector": one.id, "used": true, "folder": folder.map(|folder| &folder.id), "levels": levels_once(rows, None) });
        let words = folder.map_or_else(|| fill(language.works_in_all(), &name), |folder| fill(&fill(language.works_in(), &name), &folder.name));
        press_then(format!("folder|{}", folder.map(|folder| folder.id.as_str()).unwrap_or_default()), language, &["projects", &project.id, "team", "answers"], Body::Put(body), move |_| words.clone(), Some(back.clone()))
    };
    let chosen = own.and_then(|held| held.folder.as_ref());
    let reach = Reach { connector: &one.id, within: one.folder.as_ref().map(|folder| folder.id.as_str()), chosen, like: None, whole: fill(language.whole(), one.folder.as_ref().map_or(&one.name, |folder| &folder.name)), is_whole: chosen.is_none() };
    page.over = Some(Over { title: format!("{name} · {}", one.name), items: folder_choice(on, &reach, choose), close: Act::go(spot.here()), ..Over::default() });
}

/// Where one connector reaches for the whole project, and what may be done there.
fn connector(on: &On<Crew>, spot: &Spot, here: &Here, one: &There) -> Over<Crew> {
    let (book, language, project) = (&on.data.book, on.language, &here.project);
    let whole = here.whole(one);
    let limit = |key: String, folder: Option<&str>, whole: bool, change: Option<(&str, Level)>, words: String, to: Option<String>| {
        let body = json!({ "connector": one.id, "folder": folder, "whole": whole, "levels": levels_once(&one.kinds, change) });
        press_then(key, language, &["projects", &project.id, "team", "connectors"], Body::Put(body), move |_| words.clone(), to)
    };
    let whole_words = fill(language.whole(), &one.name);
    let mut items = Vec::new();
    if one.folders {
        let like = book.folders.like.get(&like_key(&project.id, &one.id)).and_then(|like| like.folder.as_ref());
        let choose = |folder: Option<&Named>| {
            let words = folder.map_or_else(|| fill(language.open_here(), &whole_words), |folder| fill(language.limited_to(), &folder.name));
            limit(format!("folder|{}", folder.map(|folder| folder.id.as_str()).unwrap_or_default()), folder.map(|folder| folder.id.as_str()), folder.is_none(), None, words, Some(spot.here()))
        };
        let reach = Reach { connector: &one.id, within: None, chosen: one.folder.as_ref(), like, whole: whole_words.clone(), is_whole: whole };
        items.extend(folder_choice(on, &reach, choose));
    }
    if !one.kinds.is_empty() {
        items.push(Item::Head(language.for_all().into()));
        items.extend(action_rows(&one.kinds, language, |_| language.off_everywhere(), |kind, level| limit(format!("level|{}|{kind}", one.id), one.folder.as_ref().map(|folder| folder.id.as_str()), whole, Some((kind, level)), fill(language.changed_all(), &project.name), None)));
    }
    Over { title: one.name.clone(), items, close: Act::go(spot.here()), ..Over::default() }
}

fn like_key(project: &str, connector: &str) -> String {
    format!("{project}|{connector}")
}

impl Place for Crew {
    type Data = Self;

    fn left(data: &mut Self) {
        data.book.left();
    }

    fn draws(address: &str) -> bool {
        let said = |name| galaius_ui_core::client::said_of(address, name);
        page_of(address) == CHAT && said("team").is_some() && said("project").is_some_and(|project| !project.is_empty() && project != "*")
    }

    fn reads(on: &On<Self>) -> Vec<Read<Self>> {
        let mut all = teams::reads();
        let Some(spot) = Spot::of(on) else { return all };
        all.push(teams::read_here(&spot.project));
        let looked = on.said("connector").or_else(|| on.said("folder"));
        let Some(one) = looked.and_then(|id| on.data.book.here.get(&spot.project)?.connectors.iter().find(|one| one.id == id && one.folders)) else { return all };
        let within = one.folder.as_ref().filter(|_| on.said("folder").is_some()).map(|folder| folder.id.as_str());
        all.push(teams::read_folders(on, &one.id, within));
        if within.is_none() && one.folder.is_none() {
            let (project, connector, held) = (spot.project.clone(), one.id.clone(), like_key(&spot.project, &one.id));
            all.push(Read::maybe(format!("like|{held}"), move |reads| reads.get(&["projects", &project, "team", "folder"], &format!("?connector={}", encode(&connector))), move |data: &mut Crew, like: Like| drop(data.book.folders.like.insert(held.clone(), like))));
        }
        all
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let (book, language) = (&on.data.book, on.language);
        let Some(spot) = Spot::of(on) else { return Page::default() };
        let here = book.here.get(&spot.project);
        let name = here.map(|here| here.project.name.clone()).or_else(|| book.projects.iter().find(|project| project.id == spot.project).map(|project| project.name.clone())).unwrap_or_default();
        let mut page = Page { above: vec![Key::new(name.clone(), Act::Project(Named { id: spot.project.clone(), name }))], title: language.a_team().into(), tabs: super::pages_of(&spot.project, on.address, language), ..Page::default() };
        let Some(here) = here else {
            let failed = on.errors.keys().any(|key| key.starts_with("here|"));
            page.parts.push(Part { waits: !failed, ..Part::default() });
            return page;
        };
        page.parts.extend(teams::said(on));
        match &spot.agent {
            Some(id) => {
                page.above.push(Key::new(language.a_team(), Act::go(sheet_of(&spot.project, None))));
                one_agent(on, &spot, here, id, &mut page);
            }
            None => overview(on, &spot, here, &mut page),
        }
        if let Some(one) = on.said("connector").and_then(|id| here.connectors.iter().find(|one| one.id == id)) {
            page.over = Some(connector(on, &spot, here, one));
        }
        page
    }
}
