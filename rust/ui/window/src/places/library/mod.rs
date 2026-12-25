//! His library: his agents and their teams, one agent's page, one team's, the prompts and one prompt's.

use std::collections::HashMap;

use galaius_ui_core::client::{encode, uuid, Body};
use galaius_ui_core::community::Published;
use galaius_ui_core::graph::{AtOnce, Graph};
use galaius_ui_core::library::{tokens, Agent, Asked, Installed, Item as Listed, Jobs, Page as Found, Prompt, PromptKey, Size, Sort, Source};
use galaius_ui_core::teams::{levels_once, Changed, Level, Team, Tool};
use gpui_kit::assets::IconName;
use galaius_ui_core::making::Placement;
use serde_json::{json, Value};

use super::actions::ACTIONS;
use super::community::{entry_page, COMMUNITY};
use super::teams::{self, card, card_line, cards, logo, making, press, press_then, reached, Book, Holds, Row, TeamWords as _, PAUSE, TEAM};
use super::workflows::WORKFLOWS;
use super::{page_of, roster};
use crate::sheet::{finds, Act, After, Errand, Face, Field, Item, Key, Line, On, Over, Page, Part, Place, Question, Read, Shape, Word, Writing};
use crate::words::{fill, Language, Words as _};

mod agent;
mod prompt;

pub const PROMPTS: &str = "#prompts";
pub const AGENTS: &str = "#prompts/agents";
const AGENT: &str = "#agents/";
const FIND_PROMPT: &str = "find-prompt";
const FIND_AGENT: &str = "find-agent";
/// How wide a prompt's card is.
const CARD: f32 = 280.0;

galaius_ui_core::words! {
    trait Says {
        prompts: "Prompts", "Prompts";
        lib_actions: "Actions", "Actions";
        lib_workflows: "Workflows", "Workflows";
        lib_community: "Communauté", "Community";
        mine: "Les miens {}", "Mine {}";
        company: "Entreprise {}", "Company {}";
        official: "Officiels {}", "Official {}";
        create_prompt: "Créer un prompt", "Create prompt";
        prompt_name: "Nom", "Name";
        prompt_words: "Instructions", "Instructions";
        prompt_hint: "Ce que vos agents doivent suivre", "What your agents must follow";
        save_prompt: "Créer le prompt", "Create the prompt";
        find_prompt: "Rechercher dans tous les prompts", "Search every prompt";
        popular: "Populaires", "Popular";
        recent: "Récents", "Recent";
        here_by_name: "A–Z", "A–Z";
        longest: "Les plus longs", "Longest";
        no_prompt: "Aucun prompt pour l’instant.", "No prompts yet.";
        no_match: "Aucun prompt ne correspond à cette recherche.", "No prompt matches this search.";
        show_next: "Afficher la suite", "Show more";
        one_agent: "{} agent", "{} agent";
        some_agents: "{} agents", "{} agents";
        here_nobody: "Aucun agent ne l’utilise", "No agent uses it";
        instructions_of: "Instructions de {}", "{} instructions";
        in_tokens: "{} jetons", "{} tokens";
        used_by: "Utilisé par", "Used by";
        here_edit: "Modifier", "Edit";
        create_agent: "Créer un agent", "Create an agent";
        blank: "Un agent vide", "A blank agent";
        blank_means: "Vous écrivez ses instructions vous-même.", "You write its instructions yourself.";
        find_job: "Rechercher un métier", "Search a job";
        ready_made: "Prêt à l’emploi · {}", "Ready-made · {}";
        already: "Déjà dans vos agents · {}", "Already in your agents · {}";
        no_job: "Aucun métier ne porte ce nom.", "No job has this name.";
        no_agents: "Aucun agent pour l’instant.", "No agents yet.";
        run: "Lancer", "Run";
        here_conversations: "Voir ses conversations", "See its conversations";
        edit_instructions: "Modifier ses instructions", "Edit instructions";
        always: "Toujours", "Always";
        when_needed: "Lu au besoin", "Read when needed";
        own_words: "Ses instructions", "Its instructions";
        works_with: "Travaille pour", "Works for";
        works_under: "Travaillent pour lui", "Work for it";
        model: "Modèle", "Model";
        any_model: "Choisi à chaque lancement", "Chosen at each launch";
        choose_model: "Choisir le modèle", "Choose the model";
        platform: "Galaius", "Galaius";
        no_agent_there: "Cet agent n’existe plus.", "This agent no longer exists.";
        rename: "Enregistrer le nom", "Save the name";
        is_called: "L’équipe s’appelle {}.", "The team is called {}.";
        works_on: "Travaille sur", "Works on";
        add_agent: "Ajouter un agent", "Add an agent";
        joined: "{} est dans l’équipe.", "{} is in the team.";
        left: "{} n’est plus dans l’équipe.", "{} is off the team.";
        uses: "{} utilise {}.", "{} uses {}.";
        uses_no_more: "{} n’utilise plus {}.", "{} no longer uses {}.";
        changed_for: "Changé pour {}.", "Changed for {}.";
        take_out: "Retirer de l’équipe", "Take out of the team";
        delete_team: "Supprimer l’équipe", "Delete the team";
        delete_ask: "Supprimer {} ?", "Delete {}?";
        delete_means: "Elle quitte tous ses projets. Ses agents restent dans la Bibliothèque.", "It leaves all its projects. Its agents stay in the Library.";
        is_deleted: "{} est supprimée.", "{} is deleted.";
        keep_it: "Annuler", "Cancel";
        team_gone: "Cette équipe n’existe plus.", "This team no longer exists.";
    }
}

#[derive(Default)]
pub struct Library {
    book: Book,
    asked: Option<Asked>,
    pages: HashMap<String, Found>,
    /// The question whose answer is on screen while the next one is on its way.
    shown: Option<String>,
    /// The pages he asked for after the first.
    more: usize,
    prompts: HashMap<PromptKey, Prompt>,
    sizes: HashMap<String, Size>,
    jobs: Option<Jobs>,
    graph: Option<Graph>,
    /// His prompts that are public.
    published: Option<Vec<Published>>,
    /// The newest run of an agent, by its id (None: it never ran).
    last: HashMap<String, Option<String>>,
    models: Option<Vec<Value>>,
    /// Where a run is started: its project, the computer (None: any), and what is happening to it.
    run_in: Option<String>,
    run_on: Option<String>,
    places: HashMap<String, Vec<Placement>>,
    starting: Option<String>,
    /// How many of the agent he writes work at once.
    at_once: AtOnce,
}

impl Holds for Library {
    fn book(&self) -> &Book {
        &self.book
    }

    fn book_mut(&mut self) -> &mut Book {
        &mut self.book
    }
}

/// Which page of the library an address is.
#[derive(Debug, PartialEq)]
enum At {
    Prompts,
    Prompt(PromptKey),
    Agents,
    Agent(String),
    /// A new one, blank.
    Blank,
    Team(String),
}

fn at(address: &str) -> Option<At> {
    let said = |name| galaius_ui_core::client::said_of(address, name);
    let page = page_of(address);
    let page = if page.starts_with(AGENT) { page.trim_end_matches(agent::MODEL) } else { page };
    let id = |of: &str| page.strip_prefix(of).filter(|id| !id.is_empty() && !id.contains('/')).map(str::to_owned);
    match page_of(address) {
        PROMPTS if said("open").is_some() => None,
        page if page == format!("{AGENT}new") => Some(At::Blank),
        PROMPTS => Some(said("prompt").and_then(|key| PromptKey::of(&key)).map_or(At::Prompts, At::Prompt)),
        AGENTS | "#prompts/teams" => Some(At::Agents),
        _ => id(TEAM).map(At::Team).or_else(|| id(AGENT).map(At::Agent)),
    }
}

pub fn agent_page(id: &str) -> String {
    format!("{AGENT}{}", encode(id))
}

impl Library {
    fn asked(&self, sought: &str) -> Asked {
        let held = self.asked.clone().unwrap_or(Asked { sources: vec![Source::Mine, Source::Company], ..Asked::default() });
        Asked { sought: sought.to_owned(), ..held }
    }

    /// The pages of `query`, as far as they are read, then the question of the next one.
    fn chain(&self, asked: &Asked, first: String) -> (Vec<&Found>, Option<String>) {
        let (mut pages, mut next) = (Vec::new(), Some(first));
        while let Some(page) = next.as_ref().and_then(|query| self.pages.get(query)) {
            pages.push(page);
            next = page.next.as_deref().map(|after| asked.query(Some(after)));
        }
        (pages, next)
    }

    /// Where the run he starts goes: the project he chose, else his first.
    fn project_to_run(&self) -> Option<&String> {
        self.run_in.as_ref().or(self.book.projects.first().map(|project| &project.id))
    }
}

/// The library's parts, in order.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Shelf {
    Agents,
    Prompts,
    Actions,
    Workflows,
    Community,
}

/// Where the library's parts are, the one he is in lit: beside the page, over it on a phone.
pub fn parts<D: 'static>(on: &On<D>, page: &mut Page<D>, lit: Shelf) {
    let language = on.language;
    page.face = Face::Icon(IconName::LibraryBig);
    let all = [
        (Shelf::Agents, language.agents(), AGENTS, IconName::Bot),
        (Shelf::Prompts, language.prompts(), PROMPTS, IconName::FileText),
        (Shelf::Actions, language.lib_actions(), ACTIONS, IconName::Zap),
        (Shelf::Workflows, language.lib_workflows(), WORKFLOWS, IconName::Workflow),
        (Shelf::Community, language.lib_community(), COMMUNITY, IconName::Globe),
    ];
    if on.narrow {
        page.tabs = all.into_iter().map(|(shelf, words, address, icon)| Key::new(words, Act::go(address)).icon(icon).lit(shelf == lit)).collect();
        return;
    }
    let items = all.into_iter().map(|(shelf, words, address, icon)| Item::Line(Line { face: Face::Icon(icon), title: words.into(), lit: shelf == lit, act: Act::go(address), ..Line::default() }));
    page.aside = Some(Part { items: items.collect(), ..Part::default() });
}

pub fn above<D: 'static>(language: Language) -> Key<D> {
    Key::new(language.library(), Act::go(AGENTS))
}

// ---- prompts ------------------------------------------------------------------------------------------------------

fn prompts(on: &On<Library>, page: &mut Page<Library>) {
    let (data, language) = (on.data, on.language);
    let asked = data.asked(on.field(FIND_PROMPT));
    let first = asked.query(None);
    // What was on screen stays there until the next answer is.
    let first = if data.pages.contains_key(&first) { first } else { data.shown.clone().unwrap_or(first) };
    let (found, next) = data.chain(&asked, first);
    page.keys.push(Key::new(language.create_prompt(), Act::go(format!("{PROMPTS}?new=1"))).icon(IconName::Plus).strong());
    let count = |source| found.first().map(|page| page.of(source)).unwrap_or_default();
    let sources = [(Source::Mine, language.mine()), (Source::Company, language.company()), (Source::Official, language.official())];
    let chips = sources.into_iter().filter(|(source, _)| *source != Source::Company || count(*source) > 0).map(|(source, words)| {
        let mut next = asked.clone();
        match next.sources.iter().position(|one| *one == source) {
            Some(held) => drop(next.sources.remove(held)),
            None => next.sources.push(source),
        }
        // Nothing chosen is all of his, never the whole community.
        if next.sources.is_empty() {
            next.sources = vec![Source::Mine, Source::Company];
        }
        Key::new(if found.is_empty() { fill(words, "").trim_end().to_owned() } else { fill(words, count(source)) }, Act::set(move |data: &mut Library| (data.asked, data.more) = (Some(next.clone()), 0))).lit(asked.sources.contains(&source))
    });
    let chips = chips.chain([Key::new(language.lib_community(), Act::go(COMMUNITY)).icon(IconName::Globe)]).collect();
    // How many is said once it is read.
    let total = found.first().map(|page| page.total);
    let sorts = Sort::ALL.into_iter().zip([(language.popular(), IconName::Star), (language.recent(), IconName::RefreshCw), (language.here_by_name(), IconName::ArrowDownUp), (language.longest(), IconName::ScrollText)]).map(|(sort, (words, icon))| {
        let next = Asked { sort, ..asked.clone() };
        Key::new(words, Act::set(move |data: &mut Library| (data.asked, data.more) = (Some(next.clone()), 0))).icon(icon).small().lit(asked.sort == sort)
    });
    let search = Item::Field(Field { writing: Writing::Search, wide: 640.0, ..Field::new(FIND_PROMPT, "", language.find_prompt()) });
    page.parts.push(Part { title: language.prompts().into(), count: total, keys: sorts.collect(), items: vec![Item::Choice(String::new(), chips), search], shape: Shape::Plain, ..Part::default() });
    let items: Vec<_> = found.iter().flat_map(|page| &page.items).map(|item| prompt_card(item, &data.book, language)).collect();
    let empty = !found.is_empty() && items.is_empty();
    let hint = if !empty { "" } else if asked.sought.is_empty() { language.no_prompt() } else { language.no_match() };
    page.parts.push(Part { items, shape: Shape::Cards(CARD), hint: hint.into(), waits: found.is_empty() && !on.errors.keys().any(|key| key.starts_with("prompts|")), ..Part::default() });
    if next.is_some() && !found.is_empty() {
        let shown = found.len();
        let going = data.more >= shown;
        page.parts.push(Part { items: vec![Item::Keys(vec![Key::new(language.show_next(), Act::set(move |data: &mut Library| data.more = shown)).off(going)])], shape: Shape::Plain, ..Part::default() });
    }
    if on.said("new").is_some() {
        page.over = Some(write(on));
    }
}

/// What a prompt is called: an agent's own text by the agent, when only a program named it.
fn called(key: Option<&PromptKey>, name: &str, book: &Book, language: Language) -> String {
    let Some(key) = key else { return name.to_owned() };
    let agent = || book.agents.iter().flatten().find(|agent| !agent.trial() && agent.prompt.as_ref().is_some_and(|own| own.key == *key));
    match (key.called(name), agent()) {
        (said, Some(agent)) if said != name.trim() => fill(language.instructions_of(), agent.called(language)),
        (said, _) => said,
    }
}

fn prompt_card(item: &Listed, book: &Book, language: Language) -> Item<Library> {
    let users = item.used_by.len();
    let users = if users > 0 { language.counted(users, language.one_agent(), language.some_agents()) } else { String::new() };
    let act = match &item.community_id {
        Some(id) => Act::go(entry_page(id)),
        None => item.address().map_or(Act::Rest, Act::Go),
    };
    Item::Line(Line { title: called(item.key.as_ref(), &item.name, book, language), words: vec![Word::quiet(fill(language.in_tokens(), tokens(item.tokens, language))), Word::quiet(users)], act, ..Line::default() })
}

fn write(on: &On<Library>) -> Over<Library> {
    let language = on.language;
    let (name, words) = (on.field("prompt-name").to_owned(), on.field("prompt-words").to_owned());
    let ready = !name.is_empty() && !words.is_empty();
    let send = Act::send("make-prompt", move |errand: Errand<Library>| {
        // Its address is its own: the name can be said again by another.
        let slug = format!("instruction-{}", uuid().chars().take(8).collect::<String>());
        let body = json!({ "key": { "namespace": "paradigms", "slug": slug }, "name": errand.field("prompt-name"), "content": errand.field("prompt-words") });
        let made = errand.reads.write::<Prompt>(&["prompts"], Body::Json(body));
        Box::pin(async move { made.await.map(|made| After::act(Act::go(made.key.address())).clears(&["prompt-name", "prompt-words"])) })
    });
    Over {
        title: language.create_prompt().into(),
        items: vec![
            Item::Field(Field { wide: 640.0, ..Field::new("prompt-name", language.prompt_name(), "") }),
            Item::Field(Field { writing: Writing::Text, wide: 640.0, ..Field::new("prompt-words", language.prompt_words(), language.prompt_hint()) }),
        ],
        keys: vec![Key::new(language.save_prompt(), send).strong().off(!ready)],
        close: Act::go(PROMPTS),
        waits: false,
    }
}

// ---- agents -------------------------------------------------------------------------------------------------------

fn agent_tile(on: &On<Library>, agent: &Agent) -> Item<Library> {
    let (face, title) = on.data.book.face(&agent.id, &agent.name, agent.main(), on.language);
    let uses = on.data.book.listed.iter().flat_map(|listed| &listed.agents).find(|uses| uses.id == agent.id);
    Item::Line(Line { face, title, marks: uses.into_iter().flat_map(|uses| &uses.connectors).map(logo).collect(), act: Act::go(agent_page(&agent.id)), ..Line::default() })
}

fn agents(on: &On<Library>, page: &mut Page<Library>) {
    let (data, language) = (on.data, on.language);
    page.keys.push(Key::new(language.create_agent(), Act::go(format!("{AGENTS}?new=1"))).icon(IconName::Plus).strong());
    page.parts.extend(teams::said(on));
    let listed = data.book.listed.as_ref();
    let own: Vec<_> = listed.iter().flat_map(|listed| &listed.teams).map(|team| card(on, team, Act::go(format!("{TEAM}{}", encode(&team.id))), false)).collect();
    let starts = teams::starts(on, None, |id| Some(format!("{TEAM}{id}")));
    let none = listed.is_some() && own.is_empty() && starts.is_empty();
    let create = Key::new(language.create_team(), teams::begin(None)).icon(IconName::Plus);
    page.parts.push(Part { keys: vec![create], waits: listed.is_none() && !on.errors.contains_key("teams"), hint: if none { language.no_team().into() } else { String::new() }, ..cards(language.teams(), own) });
    if !starts.is_empty() {
        page.parts.push(cards(language.start_from(), starts));
    }
    let sought = on.field(FIND_AGENT);
    let mut all: Vec<(String, &Agent)> = data.book.agents.iter().flatten().map(|agent| (agent.called(language), agent)).collect();
    all.sort_by_key(|(name, agent)| (!agent.main(), galaius_ui_core::words::plain(name)));
    let count = all.iter().filter(|(_, agent)| !agent.trial()).count();
    let found: Vec<_> = all.iter().filter(|(name, agent)| if sought.is_empty() { !agent.trial() } else { finds(sought, &[name, &agent.name, agent.role_key.as_deref().unwrap_or_default()]) }).map(|(_, agent)| agent_tile(on, agent)).collect();
    let search = Item::Field(Field { writing: Writing::Search, wide: 640.0, ..Field::new(FIND_AGENT, "", language.find_agent()) });
    let known = data.book.agents.is_some();
    page.parts.push(Part { title: language.agents().into(), count: known.then_some(count), items: vec![search], shape: Shape::Plain, ..Part::default() });
    let hint = if !known || !found.is_empty() { "" } else if all.is_empty() { language.no_agents() } else { language.no_agent() };
    page.parts.push(Part { items: found, shape: Shape::Tiles, hint: hint.into(), waits: !known && !on.errors.contains_key("agents"), ..Part::default() });
    page.over = if on.said("new").is_some() { Some(add(on)) } else { making(on) };
}

/// Another agent: a blank one, or one written for a job.
fn add(on: &On<Library>) -> Over<Library> {
    let (data, language, sought) = (on.data, on.language, on.field("find-job"));
    let mut items = vec![Item::Field(Field { writing: Writing::Search, wide: 640.0, ..Field::new("find-job", "", language.find_job()) })];
    if finds(sought, &[language.blank(), language.blank_means()]) {
        items.push(Item::Line(Line { face: Face::Icon(IconName::Plus), title: language.blank().into(), words: vec![Word::quiet(language.blank_means())], act: Act::go(format!("{AGENT}new")), ..Line::default() }));
    }
    for (job, one) in data.jobs.iter().flat_map(Jobs::offered).filter(|(job, one)| finds(sought, &[job.name(language), one.name(language), one.says(language)])) {
        let (role, tag) = (one.role_key.clone(), language.tag());
        let (words, act) = match &one.agent_id {
            Some(id) => (language.already(), Act::go(agent_page(id))),
            None => (language.ready_made(), Act::send(format!("add|{role}"), move |errand: Errand<Library>| {
                let added = errand.reads.write::<Installed>(&["org", "jobs", "catalog", "install"], Body::Json(json!({ "role_keys": [role], "locale": tag })));
                Box::pin(async move { added.await.map(|added| After::act(Act::go(added.installed.first().map_or(AGENTS.to_owned(), |one| agent_page(&one.agent_id))))) })
            })),
        };
        items.push(Item::Line(Line { face: Face::Role(one.role_key.clone(), one.name(language).to_owned()), title: one.name(language).into(), words: vec![Word::quiet(fill(words, job.name(language))), Word::quiet(one.says(language))], act, ..Line::default() }));
    }
    if items.len() == 1 && data.jobs.is_some() {
        items.push(Item::Words(Word::quiet(language.no_job())));
    }
    Over { title: language.create_agent().into(), items, close: Act::go(AGENTS), waits: data.jobs.is_none() && !on.errors.contains_key("jobs"), ..Over::default() }
}

// ---- one team -----------------------------------------------------------------------------------------------------

/// The team with one more or one less of something it is made of.
fn turned<'a>(held: impl Iterator<Item = &'a str>, id: &str, had: bool) -> Vec<String> {
    let kept = held.filter(|one| *one != id).map(str::to_owned);
    kept.chain((!had).then(|| id.to_owned())).collect()
}

fn edit(key: String, team: &Team, change: serde_json::Value, words: String, language: Language) -> Act<Library> {
    press(key, language, &["teams", &team.id], Body::Put(change), move |changed: &Changed| reached(&words, changed, language))
}

fn team(on: &On<Library>, id: &str, page: &mut Page<Library>) {
    let (data, language) = (on.data, on.language);
    page.above = vec![above(language), Key::new(language.teams(), Act::go(AGENTS))];
    let listed = data.book.listed.as_ref();
    let Some(team) = listed.and_then(|listed| listed.teams.iter().find(|team| team.id == id)) else {
        page.title = language.a_team().into();
        page.parts.extend(teams::said(on));
        page.parts.push(Part { waits: listed.is_none() && !on.errors.contains_key("teams"), hint: if listed.is_some() { language.team_gone().into() } else { String::new() }, ..Part::default() });
        return;
    };
    (page.face, page.title) = (Face::Icon(IconName::Users), team.name.clone());
    if let Some(member) = on.said("agent").and_then(|id| team.agents.iter().find(|agent| agent.id == id)) {
        let (face, name) = data.book.face(&member.id, &member.name, member.main, language);
        page.above.push(Key::new(team.name.clone(), Act::go(format!("{TEAM}{id}"))));
        (page.face, page.title) = (face, name.clone());
        page.parts.extend(teams::said(on));
        return member_page(on, team, &member.id, member.main, &name, page);
    }
    let question = Question { title: fill(language.delete_ask(), &team.name), words: vec![language.delete_means().into()], yes: language.delete_team().into(), no: language.keep_it().into(), danger: true };
    let gone = fill(language.is_deleted(), &team.name);
    let delete = match press_then("delete-team", language, &["teams", &team.id], Body::Delete, move |_| gone.clone(), Some(AGENTS.into())) {
        Act::Send(deed) => Act::asked(deed, question),
        other => other,
    };
    page.keys.push(Key::new(language.delete_team(), delete).icon(IconName::Trash).small().danger());
    page.parts.extend(teams::said(on));

    let field = format!("team-title|{}", team.id);
    let written = on.fields.get(&field).map_or(team.name.as_str(), |words| words.trim()).to_owned();
    let save = edit("name".into(), team, json!({ "name": written }), fill(language.is_called(), &written), language);
    let changed = !written.is_empty() && written != team.name;
    let mut naming = vec![Item::Field(Field { first: team.name.clone(), enter: if changed { save.clone() } else { Act::Rest }, ..Field::new(field, language.team_name(), "") })];
    if changed {
        naming.push(Item::Keys(vec![Key::new(language.rename(), save).strong()]));
    }
    page.parts.push(Part { items: naming, shape: Shape::Plain, ..Part::default() });

    // The ones a team can open, then those it holds that are signed out now.
    let known = data.book.tools.iter().map(|one| &one.tool);
    let away = team.connectors.iter().filter(|tool| data.book.tools.iter().all(|one| one.tool.id != tool.id));
    let tools: Vec<&Tool> = known.chain(away).collect();
    let tool = |tool: &&Tool| {
        let had = team.has(&tool.id);
        let next = turned(team.connectors.iter().map(|one| one.id.as_str()), &tool.id, had);
        let words = fill(&fill(if had { language.uses_no_more() } else { language.uses() }, &team.name), &tool.name);
        Key::new(tool.name.clone(), edit(format!("connector|{}", tool.id), team, json!({ "connectors": next }), words, language)).lit(had)
    };
    if !tools.is_empty() {
        page.parts.push(Part { title: language.connectors().into(), items: vec![Item::Choice(String::new(), tools.iter().map(tool).collect())], shape: Shape::Plain, ..Part::default() });
    }
    let works = data.book.projects.iter().map(|project| {
        let on = team.works_on(&project.id);
        let (name, project_name) = (team.name.clone(), project.name.clone());
        let words = move |changed: &Changed| match &changed.replaced {
            _ if on => fill(&fill(language.off_project(), &name), &project_name),
            Some(replaced) => fill(&fill(&fill(language.replaces(), &name), &replaced.name), &project_name),
            None => fill(&fill(language.works_on_now(), &name), &project_name),
        };
        Key::new(project.name.clone(), press(format!("team|{}", project.id), language, &["projects", &project.id, "team"], Body::Put(json!({ "team": (!on).then_some(&team.id) })), words)).lit(on)
    });
    page.parts.push(Part { title: language.works_on().into(), items: vec![Item::Choice(String::new(), works.collect())], shape: Shape::Plain, ..Part::default() });

    let tiles = team.agents.iter().map(|agent| {
        let (face, title) = data.book.face(&agent.id, &agent.name, agent.main, language);
        let marks = team.connectors.iter().filter(|tool| team.answer(&agent.id, &tool.id).used).map(logo).collect();
        Item::Line(Line { face, title, marks, act: Act::go(format!("{TEAM}{}?agent={}", team.id, encode(&agent.id))), ..Line::default() })
    });
    let add = teams::plus(language.add_agent(), Act::go(format!("{TEAM}{}?add=1", team.id)));
    page.parts.push(Part { title: language.agents().into(), count: Some(team.agents.len()), items: std::iter::once(add).chain(tiles).collect(), shape: Shape::Tiles, ..Part::default() });
    if on.said("add").is_some() {
        let had = |id: &str| team.agents.iter().any(|agent| agent.id == id);
        let items = teams::picks(on, "team-pick", had, |agent, name| {
            let next = turned(team.agents.iter().filter(|one| !one.main).map(|one| one.id.as_str()), &agent.id, had(&agent.id));
            edit(format!("agent|{}", agent.id), team, json!({ "agents": next }), fill(if had(&agent.id) { language.left() } else { language.joined() }, name), language)
        });
        page.over = Some(Over { title: language.add_agent().into(), items, close: Act::go(format!("{TEAM}{}", team.id)), waits: data.book.agents.is_none(), ..Over::default() });
    }
}

/// What one agent of a team may do with each of its connectors, in every project the team works on.
fn member_page(on: &On<Library>, team: &Team, id: &str, main: bool, name: &str, page: &mut Page<Library>) {
    let (data, language) = (on.data, on.language);
    let line = |tool: &Tool| {
        let answer = team.answer(id, &tool.id);
        let rows = data.book.tools.iter().find(|one| one.tool.id == tool.id).map(|one| one.within(&answer.levels)).unwrap_or_default();
        let say = |key: String, used: bool, change: Option<(&str, Level)>, words: String| {
            let body = json!({ "agent": id, "connector": tool.id, "used": used, "levels": levels_once(&rows, change) });
            press(key, language, &["teams", &team.id, "answers"], Body::Put(body), move |changed: &Changed| reached(&words, changed, language))
        };
        let turned = fill(&fill(if answer.used { language.uses_no_more() } else { language.uses() }, name), &tool.name);
        let turn = say(format!("use|{}", tool.id), !answer.used, None, turned);
        let under = teams::action_rows(&rows, language, |_| language.off_everywhere(), |kind, level| say(format!("level|{}|{kind}", tool.id), true, Some((kind, level)), fill(language.changed_for(), name)));
        card_line(Row { tool, used: answer.used, turn, under }, language)
    };
    let items: Vec<_> = team.connectors.iter().map(line).collect();
    page.parts.push(Part { title: language.connectors().into(), items: if items.is_empty() { teams::no_connector(language) } else { items }, ..Part::default() });
    if !main {
        let next = turned(team.agents.iter().filter(|one| !one.main).map(|one| one.id.as_str()), id, true);
        let words = fill(language.left(), name);
        let out = press_then("take-out", language, &["teams", &team.id], Body::Put(json!({ "agents": next })), move |changed: &Changed| reached(&words, changed, language), Some(format!("{TEAM}{}", team.id)));
        page.parts.push(Part { items: vec![Item::Keys(vec![Key::new(language.take_out(), out)])], shape: Shape::Plain, ..Part::default() });
    }
}

impl Place for Library {
    type Data = Self;

    fn left(data: &mut Self) {
        data.book.left();
    }

    fn draws(address: &str) -> bool {
        at(address).is_some()
    }

    fn reads(on: &On<Self>) -> Vec<Read<Self>> {
        let mut all = teams::reads();
        let Some(at) = at(on.address) else { return all };
        match at {
            At::Prompts => {
                let asked = on.data.asked(on.field(FIND_PROMPT));
                let (read, next) = on.data.chain(&asked, asked.query(None));
                let reach = |query: String, first: bool| {
                    let (key, held, sought) = (format!("prompts|{query}"), query.clone(), first && !asked.sought.is_empty());
                    let ask = move |reads: crate::view::HisReads| -> galaius_ui_core::platform::Pending<Result<Found, galaius_ui_core::client::Error>> {
                        let query = query.clone();
                        Box::pin(async move {
                            if sought {
                                reads.rest(PAUSE).await;
                            }
                            reads.get(&["library"], &format!("?{query}")).await
                        })
                    };
                    Read::of(key, ask, move |data: &mut Library, page: Found| {
                        if first {
                            data.shown = Some(held.clone());
                        }
                        data.pages.insert(held.clone(), page);
                    })
                };
                // The first page is read again each time he comes; the next ones as he asks for them.
                all.push(reach(asked.query(None), true));
                all.extend(next.filter(|_| !read.is_empty() && read.len() <= on.data.more).map(|query| reach(query, false)));
            }
            At::Prompt(key) => {
                let asked = key.clone();
                all.push(roster::read(|data: &mut Library, graph| data.graph = Some(graph)));
                all.push(Read::maybe("published", |reads| reads.get(&["community", "published"], ""), |data: &mut Library, published: Vec<Published>| data.published = Some(published)));
                let sought = Asked { sought: String::new(), sources: vec![Source::Mine, Source::Company], ..Asked::default() };
                all.push(Read::of(format!("prompt|{}", key.said()), move |reads| reads.get(&["prompts", &asked.namespace, &asked.slug], ""), move |data: &mut Library, prompt: Prompt| drop(data.prompts.insert(key.clone(), prompt))));
                // Who uses it and its size are the list's to say.
                if on.data.pages.is_empty() {
                    let (query, held) = (sought.query(None), sought.query(None));
                    all.push(Read::of("prompts|listed", move |reads| reads.get(&["library"], &format!("?{query}")), move |data: &mut Library, page: Found| drop(data.pages.insert(held.clone(), page))));
                }
            }
            At::Agents if on.said("new").is_some() => all.push(Read::of("jobs", |reads| reads.get(&["org", "jobs", "catalog"], ""), |data: &mut Library, jobs: Jobs| data.jobs = Some(jobs))),
            At::Agent(id) => {
                all.push(roster::read(|data: &mut Library, graph| data.graph = Some(graph)));
                let (asked, held) = (id.clone(), id.clone());
                all.push(Read::maybe(format!("last|{id}"), move |reads| reads.get(&["agents", &asked, "models"], ""), move |data: &mut Library, said: Value| {
                    let run = said["last_launch"]["run_id"].as_str().map(str::to_owned);
                    data.last.insert(held.clone(), run);
                }));
                if page_of(on.address).ends_with(agent::MODEL) {
                    all.push(Read::of("models", |reads| reads.get(&["models"], ""), |data: &mut Library, models: Vec<Value>| data.models = Some(models)));
                }
                if let Some(project) = on.data.project_to_run().filter(|_| on.said("run").is_some()) {
                    let (asked, held) = (project.clone(), project.clone());
                    all.push(Read::of(format!("places|{project}"), move |reads| reads.get(&["projects", &asked, "placements"], ""), move |data: &mut Library, places: Vec<Placement>| drop(data.places.insert(held.clone(), places))));
                }
                let (asked, held) = (id.clone(), id.clone());
                all.push(Read::of(format!("size|{id}"), move |reads| reads.get(&["agents", &asked, "system-prompt"], ""), move |data: &mut Library, size: Size| drop(data.sizes.insert(held.clone(), size))));
            }
            At::Agents | At::Blank | At::Team(_) => {}
        }
        all
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let mut page = Page::default();
        let Some(at) = at(on.address) else { return page };
        parts(on, &mut page, if matches!(at, At::Prompts | At::Prompt(_)) { Shelf::Prompts } else { Shelf::Agents });
        match at {
            At::Prompts => {
                page.title = on.language.prompts().into();
                prompts(on, &mut page);
            }
            At::Prompt(key) => prompt::page(on, &key, &mut page),
            At::Agents => {
                page.title = on.language.agents().into();
                agents(on, &mut page);
            }
            At::Agent(id) => agent::page(on, &id, &mut page),
            At::Blank => agent::blank(on, &mut page),
            At::Team(id) => team(on, &id, &mut page),
        }
        page
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_address_is_one_page_and_the_others_are_the_platforms() {
        let key = PromptKey { namespace: "agents".into(), slug: "one".into() };
        assert_eq!(at(&key.address()), Some(At::Prompt(key)));
        assert_eq!([at("#prompts"), at("#prompts?new=1"), at("#prompts/teams"), at("#prompts/teams/t?agent=a"), at("#agents/a")], [Some(At::Prompts), Some(At::Prompts), Some(At::Agents), Some(At::Team("t".into())), Some(At::Agent("a".into()))]);
        assert_eq!([at("#agents/new?under=a"), at("#agents/a/model"), at("#agents/a?run=1")], [Some(At::Blank), Some(At::Agent("a".into())), Some(At::Agent("a".into()))]);
        for web in ["#prompts/community", "#prompts?open=community:9", "#agents", "#agents/a/b", "#tools"] {
            assert_eq!(at(web), None, "{web}");
        }
    }

    #[test]
    fn one_thing_is_taken_or_left_at_a_time() {
        assert_eq!((turned(["a", "b"].into_iter(), "b", true), turned(["a"].into_iter(), "b", false)), (vec!["a".to_owned()], vec!["a".to_owned(), "b".to_owned()]));
    }
}
