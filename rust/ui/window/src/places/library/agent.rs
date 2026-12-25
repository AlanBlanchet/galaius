//! One agent: what it is sent, how it works and what he may ask of it; and a new one, blank.

use std::rc::Rc;

use galaius_ui_core::api::{model_name, Launch};
use galaius_ui_core::client::{uuid, Body, Error, Refusal};
use galaius_ui_core::graph::{new_agent, AtOnce, Graph};
use galaius_ui_core::library::{tokens, Agent, Carried, Prompt, PromptKey};
use galaius_ui_core::reads::NoStart;
use gpui_kit::assets::IconName;
use serde_json::{json, Value};

use super::super::roster::{amends, saved, Change};
use super::super::teams::{self, TeamWords as _};
use super::{above, agent_page, agent_tile, Library, Says as _, AGENTS};
use crate::sheet::{finds, Act, After, Errand, Face, Field, Item, Key, Line, On, Over, Page, Part, Shape, Tone, Word, Writing};
use crate::words::{fill, Language};

const NAME: &str = "agent-name";
const WHEN: &str = "agent-when";
const TOLD: &str = "agent-told";
const FIND_MODEL: &str = "find-model";

galaius_ui_core::words! {
    trait AgentWords {
        its_name: "Nom", "Name";
        when_called: "Quand l’appeler", "When to call it";
        when_hint: "Ce qu’il sait faire, et quand le lui demander", "What it can do, and when to ask it";
        told_hint: "Ce qu’il doit faire, et comment", "What it must do, and how";
        only_you: "Vous seul voyez un nouvel agent, tant que vous ne le partagez pas.", "Only you see a new agent until you share it.";
        make_agent: "Créer l’agent", "Create the agent";
        at_once: "Exemplaires en même temps", "Runs at once";
        only_one: "Un seul", "One";
        one_a_project: "Un par projet", "One per project";
        as_many: "Autant que voulu", "As many as needed";
        one_means: "Un seul exemplaire sur le PC prend chaque tâche, à son tour.", "One run on the PC takes every task, in turn.";
        one_a_project_means: "Un exemplaire par projet prend les tâches de ce projet, à leur tour.", "One run per project takes that project’s tasks, in turn.";
        as_many_means: "Chaque tâche lance son propre exemplaire.", "Every task starts its own run.";
        run_it: "Lancer {}", "Run {}";
        run_what: "Que doit faire {} ?", "What should {} do?";
        in_project: "Projet", "Project";
        on_pc: "PC", "PC";
        any_pc: "Auto", "Auto";
        ag_no_project: "Une exécution se fait dans un projet : créez-en un d’abord.", "A run happens in a project: create one first.";
        starts_now: "Démarrage…", "Starting…";
        how_hard: "Réflexion", "Thinking";
        no_model: "Aucun modèle n’est réglé : chaque lancement prend le meilleur des abonnements.", "No model is set up: each launch takes the best one of the subscriptions.";
        find_model: "Rechercher un modèle", "Search a model";
    }
}

/// What a way of working is called, and what it means.
fn ways(way: AtOnce, language: Language) -> (&'static str, &'static str) {
    match way {
        AtOnce::One => (language.only_one(), language.one_means()),
        AtOnce::PerProject => (language.one_a_project(), language.one_a_project_means()),
        AtOnce::Many => (language.as_many(), language.as_many_means()),
    }
}

/// A program an agent runs in, by its own name.
fn runtime(name: &str, language: Language) -> &str {
    match name {
        "platform" => language.platform(),
        "claude_code" => "Claude Code",
        "codex" => "Codex",
        other => other,
    }
}

fn carried(one: &Carried, aside: &str, language: Language) -> Item<Library> {
    let act = one.key.as_ref().map_or(Act::Rest, |key| Act::go(key.address()));
    let words = vec![Word::quiet(aside), Word::of(Tone::Asks, one.reason.clone().unwrap_or_default())];
    Item::Line(Line { title: one.key.as_ref().map_or_else(|| one.name.clone(), |key| key.called(&one.name)), words, aside: vec![Word::quiet(fill(language.in_tokens(), tokens(one.tokens, language)))], act, ..Line::default() })
}

/// One change of an agent, sent under `key`.
fn change(key: impl Into<String>, id: &str, of: impl Fn(&Value) -> Value + 'static, to: Option<String>) -> Act<Library> {
    let change: Rc<Change> = amends(id, move |agent| Ok(of(agent)));
    Act::send(key, move |errand: Errand<Library>| {
        let (reads, change, to) = (errand.reads.clone(), change.clone(), to.clone());
        Box::pin(async move { saved(&reads, &*change).await.map(|()| After::act(to.map_or(Act::Rest, Act::Go))) })
    })
}

pub fn page(on: &On<Library>, id: &str, page: &mut Page<Library>) {
    let (data, language) = (on.data, on.language);
    page.above = vec![above(language)];
    let all = data.book.agents.as_deref().unwrap_or_default();
    let Some(one) = all.iter().find(|agent| agent.id == id) else {
        page.title = language.agents().into();
        let known = data.book.agents.is_some();
        page.parts.push(Part { waits: !known && !on.errors.contains_key("agents"), hint: if known { language.no_agent_there().into() } else { String::new() }, ..Part::default() });
        return;
    };
    let (face, name) = data.book.face(&one.id, &one.name, one.main(), language);
    let there = agent_page(id);
    (page.face, page.title, page.note) = (face, name.clone(), vec![Word::quiet(one.says(language))]);
    let held = data.graph.as_ref().and_then(|graph| graph.agent(id));
    page.keys = vec![Key::new(language.run(), Act::go(format!("{there}?run=1"))).icon(IconName::SquareTerminal).strong()];
    if let Some(run) = data.last.get(id).and_then(Option::as_ref) {
        page.keys.push(Key::new(language.here_conversations(), Act::Conversation(run.clone(), name.clone())).icon(IconName::MessageSquare));
    }
    let own = held.and_then(|agent| serde_json::from_value::<PromptKey>(agent["prompt"]["key"].clone()).ok());
    page.keys.extend(own.map(|key| Key::new(language.edit_instructions(), Act::go(format!("{}&edit=1", key.address()))).icon(IconName::Pencil)));
    page.parts.extend(teams::said(on));
    carries(on, id, page);
    how(on, id, held, page);
    let boss: Vec<_> = one.reports_to.iter().filter_map(|boss| all.iter().find(|agent| agent.id == *boss)).map(|agent| agent_tile(on, agent)).collect();
    let under: Vec<_> = all.iter().filter(|agent| agent.reports_to.as_deref() == Some(id)).map(|agent| agent_tile(on, agent)).collect();
    for (title, items) in [(language.works_with(), boss), (language.works_under(), under)] {
        if !items.is_empty() {
            page.parts.push(Part { title: title.into(), items, shape: Shape::Tiles, ..Part::default() });
        }
    }
    page.over = if super::page_of(on.address).ends_with(MODEL) {
        Some(models(on, id, held))
    } else if on.said("run").is_some() {
        Some(running(on, one, &name))
    } else {
        None
    };
}

/// The page that chooses its model, after its own address.
pub const MODEL: &str = "/model";

/// What it is sent, always then when a task needs it.
fn carries(on: &On<Library>, id: &str, page: &mut Page<Library>) {
    let language = on.language;
    let size = on.data.sizes.get(id);
    let waits = size.is_none() && !on.errors.keys().any(|key| key.starts_with("size|"));
    let sent = size.iter().flat_map(|size| &size.runtimes).map(|sent| {
        let over = if sent.left_out > 0 { "+" } else { "" };
        Key::new(format!("{} · {}", runtime(&sent.runtime, language), fill(language.in_tokens(), format!("{}{over}", tokens(sent.always_tokens, language)))), Act::Rest)
    });
    let mut items = vec![Item::Choice(String::new(), sent.collect())];
    items.extend(size.iter().flat_map(|size| &size.parts).map(|part| carried(part, if part.slot == "own" { language.own_words() } else { language.always() }, language)));
    page.parts.push(Part { title: language.prompts().into(), items: if size.is_some() { items } else { Vec::new() }, waits, ..Part::default() });
    let needed: Vec<_> = size.iter().flat_map(|size| &size.on_demand).map(|part| carried(part, "", language)).collect();
    if !needed.is_empty() {
        page.parts.push(Part { title: language.when_needed().into(), count: Some(needed.len()), items: needed, first: 4, ..Part::default() });
    }
}

/// Its model, how hard it thinks, how many of it work at once.
fn how(on: &On<Library>, id: &str, held: Option<&Value>, page: &mut Page<Library>) {
    let language = on.language;
    let model = on.data.sizes.get(id).and_then(|size| size.model.clone()).map_or_else(|| language.any_model().to_owned(), |model| model_name(&model));
    let mut items = vec![Item::Line(Line { face: Face::Icon(IconName::Cpu), title: language.model().into(), words: vec![Word::quiet(model)], keys: vec![Key::new(language.choose_model(), Act::go(format!("{}{MODEL}", agent_page(id))))], ..Line::default() })];
    if let Some(agent) = held {
        let level = agent["reasoning"].as_str().unwrap_or_default();
        let levels = crate::about::levels(language).into_iter().map(|(tag, words)| {
            let act = if tag == level { Act::Rest } else { change(format!("effort|{tag}"), id, move |_| json!({ "reasoning": tag }), None) };
            Key::new(words, act).lit(tag == level)
        });
        items.push(Item::Choice(language.how_hard().into(), levels.collect()));
        let now = AtOnce::of(agent);
        let all = AtOnce::ALL.into_iter().map(|way| {
            let act = if way == now { Act::Rest } else { change(format!("once|{way:?}"), id, move |agent| json!({ "relations": way.relations(agent) }), None) };
            Key::new(ways(way, language).0, act).lit(way == now)
        });
        items.push(Item::Choice(language.at_once().into(), all.collect()));
        items.push(Item::Words(Word::quiet(ways(now, language).1)));
    }
    page.parts.push(Part { items, ..Part::default() });
}

/// The models set up in his workspace, one of them its own; or the best one at each launch.
fn models(on: &On<Library>, id: &str, held: Option<&Value>) -> Over<Library> {
    let (language, sought) = (on.language, on.field(FIND_MODEL));
    let now = held.map(|agent| &agent["model"]).filter(|model| !model.is_null());
    let line = |title: String, model: Value, lit: bool| {
        let sent = model.clone();
        let act = if lit { Act::go(agent_page(id)) } else { change(format!("model|{title}"), id, move |_| json!({ "model": sent }), Some(agent_page(id))) };
        Item::Line(Line { face: Face::Icon(if lit { IconName::Check } else { IconName::Cpu }), title, act, lit, ..Line::default() })
    };
    let known = on.data.models.as_deref().unwrap_or_default();
    let mut items = Vec::new();
    if known.is_empty() && on.data.models.is_some() {
        items.push(Item::Words(Word::quiet(language.no_model())));
    } else if !known.is_empty() {
        items.push(Item::Field(Field { writing: Writing::Search, wide: 640.0, ..Field::new(FIND_MODEL, "", language.find_model()) }));
    }
    items.push(line(language.any_model().into(), Value::Null, now.is_none()));
    let same = |model: &Value| now.is_some_and(|now| now["id"] == model["id"] && now["connection"]["id"] == model["connection"]["id"]);
    items.extend(known.iter().filter_map(|model| model["id"].as_str().map(|id| (model, model_name(id)))).filter(|(_, name)| finds(sought, &[name])).map(|(model, name)| line(name, model.clone(), same(model))));
    Over { title: language.choose_model().into(), items, close: Act::go(agent_page(id)), waits: on.data.models.is_none() && !on.errors.contains_key("models"), ..Over::default() }
}

/// What it should do, in which project, on which computer.
fn running(on: &On<Library>, agent: &Agent, name: &str) -> Over<Library> {
    let (data, language) = (on.data, on.language);
    let field = format!("run|{}", agent.id);
    let project = data.project_to_run();
    let mut items = vec![Item::Field(Field { writing: Writing::Text, wide: 640.0, ..Field::new(field.clone(), fill(language.run_what(), name), "") })];
    if data.book.projects.is_empty() && !on.errors.contains_key("projects") {
        items.push(Item::Words(Word::quiet(language.ag_no_project())));
    }
    let projects = data.book.projects.iter().map(|one| {
        let id = one.id.clone();
        Key::new(one.name.clone(), Act::set(move |data: &mut Library| (data.run_in, data.run_on) = (Some(id.clone()), None))).lit(project == Some(&one.id))
    });
    items.push(Item::Choice(language.in_project().into(), projects.collect()));
    let places = project.and_then(|project| data.places.get(project));
    let any = Key::new(language.any_pc(), Act::set(|data: &mut Library| data.run_on = None)).lit(data.run_on.is_none());
    let machines = places.into_iter().flatten().map(|place| {
        let id = place.machine_id.clone();
        Key::new(place.name.clone(), Act::set(move |data: &mut Library| data.run_on = Some(id.clone()))).lit(data.run_on.as_ref() == Some(&place.machine_id)).off(place.state != "ready")
    });
    items.push(Item::Choice(language.on_pc().into(), std::iter::once(any).chain(machines).collect()));
    // Why none of them can, in the server's own words.
    let ready = places.is_none_or(|places| places.iter().any(|place| place.state == "ready"));
    if !ready {
        items.extend(places.into_iter().flatten().filter(|place| !place.reason.is_empty()).map(|place| Item::Words(Word::quiet(place.reason.clone()))));
    }
    if let Some(said) = &data.starting {
        items.push(Item::Words(Word::of(Tone::Quiet, said.clone())));
    }
    let going = on.going("run-agent");
    let (agent_id, title) = (agent.id.clone(), name.to_owned());
    let launch = Launch { workspace: on.workspace.to_owned(), project: project.cloned().unwrap_or_default(), agent: Some(agent_id), machine: data.run_on.clone(), ..Launch::default() };
    let words = field.clone();
    let send = Act::send("run-agent", move |errand: Errand<Library>| {
        let launch = Launch { text: errand.field(&words), request: uuid(), ..launch.clone() };
        let (title, words) = (title.clone(), words.clone());
        Box::pin(async move {
            let told = |said: Option<String>| {
                errand.tell(move |data: &mut Library| data.starting = Some(said.unwrap_or_else(|| language.starts_now().into())));
                true
            };
            let started = errand.reads.start(launch, told).await;
            errand.tell(|data: &mut Library| data.starting = None);
            match started {
                Ok(run) => Ok(After::act(Act::Conversation(run, title)).clears(&[&words])),
                Err(NoStart::Failed(why)) => Err(why),
                Err(NoStart::Said(said)) => Err(Error::Refused(Refusal { said, ..Refusal::from(409) })),
            }
        })
    });
    let ready = !on.field(&field).is_empty() && project.is_some();
    Over {
        title: fill(language.run_it(), name),
        items,
        keys: vec![Key::new(if going { language.starts_now() } else { language.run() }, send).icon(IconName::SquareTerminal).strong().off(!ready || going)],
        close: Act::go(agent_page(&agent.id)),
        waits: data.book.agents.is_none(),
    }
}

/// A new agent, blank: he writes what it is.
pub fn blank(on: &On<Library>, page: &mut Page<Library>) {
    let language = on.language;
    page.above = vec![above(language)];
    page.title = language.create_agent().into();
    page.note = vec![Word::quiet(language.only_you())];
    let way = on.data.at_once;
    let all = AtOnce::ALL.into_iter().map(|one| Key::new(ways(one, language).0, Act::set(move |data: &mut Library| data.at_once = one)).lit(one == way));
    let under = on.said("under");
    let make = Act::send("make-agent", move |errand: Errand<Library>| {
        let (name, says, told, under) = (errand.field(NAME), errand.field(WHEN), errand.field(TOLD), under.clone());
        let slug = format!("agent-{}", uuid().chars().take(8).collect::<String>());
        Box::pin(async move {
            let body = json!({ "key": { "namespace": "agents", "slug": slug }, "name": format!("{name} system instructions"), "content": told });
            let written = errand.reads.write::<Prompt>(&["prompts"], Body::Json(body)).await?;
            let agent = new_agent(&name, &says, written.reference(), under.as_deref(), way);
            let id = agent["id"].as_str().unwrap_or_default().to_owned();
            saved(&errand.reads, move |_: &Graph| Ok(vec![agent.clone()])).await?;
            Ok(After::act(Act::go(agent_page(&id))).clears(&[NAME, WHEN, TOLD]))
        })
    });
    let ready = [NAME, TOLD].iter().all(|name| !on.field(name).is_empty());
    let items = vec![
        Item::Field(Field { wide: 640.0, ..Field::new(NAME, language.its_name(), "") }),
        Item::Field(Field { wide: 640.0, ..Field::new(WHEN, language.when_called(), language.when_hint()) }),
        Item::Field(Field { writing: Writing::Text, wide: 960.0, ..Field::new(TOLD, language.prompt_words(), language.told_hint()) }),
        Item::Choice(language.at_once().into(), all.collect()),
        Item::Words(Word::quiet(ways(way, language).1)),
        Item::Keys(vec![Key::new(language.make_agent(), make).strong().off(!ready), Key::new(language.keep_it(), Act::go(AGENTS))]),
    ];
    page.parts.push(Part { items, shape: Shape::Plain, ..Part::default() });
}
