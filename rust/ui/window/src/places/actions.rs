//! What his agents can do, by category: what each has, given or taken back, and the services his organisation connects.

use galaius_ui_core::actions::{Builtin, Catalog, Connected, Provider, Thing};
use galaius_ui_core::client::{Body, Done};
use galaius_ui_core::graph::Graph;
use galaius_ui_core::library::Agent;
use gpui_kit::assets::IconName;
use serde_json::{json, Value};

use super::library::{above, parts, Shelf};
use super::roster::{self, amend};
use super::teams::{self, Book, Holds, TeamWords as _};
use crate::sheet::{finds, Act, After, Errand, Face, Field, Item, Key, Line, On, Over, Page, Part, Place, Question, Read, Shape, Tone, Word, Writing};
use crate::words::{fill, Language};

pub const ACTIONS: &str = "#tools";
const FIND: &str = "find-action";
const FIND_AGENT: &str = "find-given";
const SECRET: &str = "action-key";
/// The agents a line names before it counts the others.
const NAMED: usize = 3;

galaius_ui_core::words! {
    trait ActionWords {
        the_actions: "Actions", "Actions";
        what_they_do: "Ce que vos agents peuvent faire.", "What your agents can do.";
        find_action: "Rechercher une action", "Search an action";
        add_to: "Ajouter à un agent", "Add to an agent";
        held_by: "L’ont : {}", "Held by {}";
        and_more: "{} et {} de plus", "{} and {} more";
        provided: "Fourni par Galaius", "Provided by Galaius";
        servers: "Logiciels (connexions d’outils)", "Software (tool connections)";
        no_server: "Aucune autre connexion d’outils.", "No other tool connection.";
        one_tool: "{} outil", "{} tool";
        some_tools: "{} outils", "{} tools";
        give_title: "Donner « {} » à", "Give “{}” to";
        has_it: "L’a", "Has it";
        given: "« {} » ajouté à {}.", "“{}” added to {}.";
        taken: "« {} » retiré de {}.", "“{}” taken from {}.";
        no_room: "Plus de place sur cet agent (32 serveurs).", "No room left on this agent (32 servers).";
        to_connect: "À connecter ({})", "To connect ({})";
        nothing_found: "Aucune action ne porte ce nom.", "No action has this name.";
        connect_service: "Connecter", "Connect";
        connect_title: "Connecter {}", "Connect {}";
        its_key: "Clé d’API {}", "{} API key";
        make_key: "Créer une clé chez {}", "Create a key at {}";
        key_stays: "La clé reste sur le serveur Galaius ; l’agent ne la voit jamais.", "The key stays on the Galaius server; the agent never sees it.";
        is_connected: "{} est connecté : ajoutez-le à un agent.", "{} is connected: add it to an agent.";
        ac_cut: "Déconnecter", "Disconnect";
        cut_ask: "Déconnecter {} pour toute l’entreprise ?", "Disconnect {} for the whole company?";
        cut_means: "Les agents qui l’ont le perdent, la clé est effacée.", "Agents that have it lose it; the key is erased.";
        is_cut: "{} est déconnecté.", "{} is disconnected.";
        ac_stop: "Annuler", "Cancel";
        now_connected: "Connecté", "Connected";
        to_approve: "Sa liste d’outils est à approuver.", "Its tool list is to approve.";
        tools_changed: "Sa liste d’outils a changé : à revoir.", "Its tool list changed: review it.";
        ac_no_answer: "La clé est refusée ou le service ne répond pas.", "The key is refused or the service does not answer.";
        apis: "API", "APIs";
        api_means: "Une clé d’API de modèles (OpenAI, Anthropic, Mistral…) fait tourner les agents dont le modèle est chez ce fournisseur.", "A model API key (OpenAI, Anthropic, Mistral…) runs the agents whose model is at that provider.";
        open_apis: "Voir les clés", "See the keys";
    }
}

#[derive(Default)]
pub struct Actions {
    book: Book,
    graph: Option<Graph>,
    builtin: Option<Builtin>,
    catalog: Option<Catalog>,
    servers: Option<Vec<Connected>>,
    waiting: bool,
}

impl Holds for Actions {
    fn book(&self) -> &Book {
        &self.book
    }

    fn book_mut(&mut self) -> &mut Book {
        &mut self.book
    }
}

fn stands(status: &str, language: Language) -> Word {
    match status {
        "ready" | "" => Word::framed(Tone::Good, language.now_connected()),
        "needs_approval" => Word::of(Tone::Asks, language.to_approve()),
        "changed" => Word::of(Tone::Asks, language.tools_changed()),
        _ => Word::of(Tone::Bad, language.ac_no_answer()),
    }
}

/// The agents that have `thing`, by name.
fn holders(on: &On<Actions>, thing: &Thing) -> Vec<String> {
    let Some(graph) = &on.data.graph else { return Vec::new() };
    let mut names: Vec<_> = on.data.book.agents.iter().flatten().filter(|agent| !agent.trial() && graph.agent(&agent.id).is_some_and(|one| thing.held(one))).map(|agent| agent.called(on.language)).collect();
    names.sort_by_key(|name| galaius_ui_core::words::plain(name));
    names
}

fn held_by(names: &[String], language: Language) -> String {
    let said = names.iter().take(NAMED).cloned().collect::<Vec<_>>().join(", ");
    match names.len() {
        0 => String::new(),
        count if count > NAMED => fill(language.held_by(), fill(&fill(language.and_more(), said), count - NAMED)),
        _ => fill(language.held_by(), said),
    }
}

fn address(what: &str, id: &str) -> String {
    format!("{ACTIONS}?{what}={}", galaius_ui_core::client::encode(id))
}

fn give_key(id: &str, language: Language) -> Key<Actions> {
    Key::new(language.add_to(), Act::go(address("give", id))).icon(IconName::Plus)
}

fn provider(on: &On<Actions>, one: &Provider) -> Item<Actions> {
    let language = on.language;
    let name = one.name(language).to_owned();
    let thing = on.data.builtin.as_ref().and_then(|builtin| one.thing(builtin));
    let words = vec![Word::quiet(one.says(language)), Word::quiet(thing.as_ref().map(|thing| held_by(&holders(on, thing), language)).unwrap_or_default())];
    let mut keys = Vec::new();
    match (&one.server_id, one.built_in()) {
        (Some(server), _) => {
            keys.push(give_key(&one.id, language));
            let question = Question { title: fill(language.cut_ask(), &name), words: vec![language.cut_means().into()], yes: language.ac_cut().into(), no: language.ac_stop().into(), danger: true };
            let (server, said) = (server.clone(), fill(language.is_cut(), &name));
            keys.push(Key::new(language.ac_cut(), Act::ask(format!("cut|{server}"), question, move |errand: Errand<Actions>| {
                let (gone, said) = (errand.reads.write::<Done>(&["mcp-servers", &server], Body::Delete), said.clone());
                Box::pin(async move { gone.await.map(|_| After::put(move |data: &mut Actions| data.book.tell(said))) })
            })).icon(IconName::Unplug).small().danger());
        }
        (None, true) if thing.is_some() => keys.push(give_key(&one.id, language)),
        (None, true) => {}
        (None, false) => keys.push(Key::new(language.connect_service(), Act::go(address("connect", &one.id))).icon(IconName::Plug)),
    }
    let face = one.mark.as_ref().map_or(Face::Icon(if one.built_in() { IconName::SquareTerminal } else { IconName::Zap }), |mark| Face::Service(mark.clone(), name.clone()));
    let aside = if one.built_in() { vec![Word::quiet(language.provided())] } else { one.server_id.iter().map(|_| stands(one.status.as_deref().unwrap_or("ready"), language)).collect() };
    Item::Line(Line { face, title: name, words, aside, keys, ..Line::default() })
}

fn server(on: &On<Actions>, one: &Connected) -> Item<Actions> {
    let language = on.language;
    let held = held_by(&holders(on, &Thing::Server(one.id.clone())), language);
    let words = vec![Word::quiet(language.counted(one.tools(), language.one_tool(), language.some_tools())), Word::quiet(held)];
    Item::Line(Line { face: Face::Service(one.name.to_lowercase(), one.name.clone()), title: one.name.clone(), words, aside: vec![stands(&one.status, language)], keys: vec![give_key(&one.id, language)], ..Line::default() })
}

/// What an address names: one of the providers, or one of the organisation's own connections.
fn named(on: &On<Actions>, id: &str) -> Option<(String, Thing)> {
    let data = on.data;
    let known = data.catalog.iter().flat_map(|catalog| &catalog.categories).flat_map(|category| category.offered()).find(|one| one.id == id);
    match known {
        Some(one) => Some((one.name(on.language).to_owned(), one.thing(data.builtin.as_ref()?)?)),
        None => data.servers.iter().flatten().find(|one| one.id == id).map(|one| (one.name.clone(), Thing::Server(one.id.clone()))),
    }
}

/// His agents, each with it or without it.
fn giving(on: &On<Actions>, name: &str, thing: &Thing) -> Over<Actions> {
    let (data, language, sought) = (on.data, on.language, on.field(FIND_AGENT));
    let mut items = vec![Item::Field(Field { writing: Writing::Search, wide: 640.0, ..Field::new(FIND_AGENT, "", language.find_agent()) })];
    let mut all: Vec<(String, &Agent)> = data.book.agents.iter().flatten().filter(|agent| !agent.trial()).map(|agent| (agent.called(language), agent)).collect();
    all.sort_by_key(|(name, _)| galaius_ui_core::words::plain(name));
    for (called, agent) in all.into_iter().filter(|(name, _)| finds(sought, &[name])) {
        let Some(now) = data.graph.as_ref().and_then(|graph| graph.agent(&agent.id)) else { continue };
        let had = thing.held(now);
        let (thing, builtin) = (thing.clone(), data.builtin.clone().unwrap_or_default());
        let said = fill(&fill(if had { language.taken() } else { language.given() }, name), &called);
        let turn = amend(format!("give|{}", agent.id), &agent.id, move |agent: &Value| thing.turned(agent, !had, &builtin).map_err(|_| language.no_room()), move || {
            let said = said.clone();
            After::put(move |data: &mut Actions| data.book.tell(said))
        });
        let (face, _) = data.book.face(&agent.id, &agent.name, agent.main(), language);
        items.push(Item::Line(Line { face, title: called, keys: vec![Key::switch("", had, turn)], ..Line::default() }));
    }
    if items.len() == 1 && data.book.agents.is_some() {
        items.push(Item::Words(Word::quiet(language.no_agent())));
    }
    Over { title: fill(language.give_title(), name), items, close: Act::go(ACTIONS), waits: data.graph.is_none() && !on.errors.contains_key(roster::GRAPH), ..Over::default() }
}

fn connecting(on: &On<Actions>, one: &Provider) -> Over<Actions> {
    let language = on.language;
    let (name, field) = (one.name(language).to_owned(), format!("{SECRET}|{}", one.id));
    let (id, held, said) = (one.id.clone(), field.clone(), fill(language.is_connected(), &name));
    let empty = on.field(&field).is_empty();
    let send = if empty {
        Act::Rest
    } else {
        Act::send("connect-action", move |errand: Errand<Actions>| {
            let sent = errand.reads.write::<Done>(&["tools", "actions", &id, "connect"], Body::Json(json!({ "secret": errand.field(&held) })));
            let (held, said) = (held.clone(), said.clone());
            Box::pin(async move { sent.await.map(|_| After { act: Act::go(ACTIONS), ..After::put(move |data: &mut Actions| data.book.tell(said)) }.clears(&[&held])) })
        })
    };
    let mut keys: Vec<_> = one.key_url.iter().map(|url| Key::new(fill(language.make_key(), &name), Act::Out(url.clone())).icon(IconName::ExternalLink)).collect();
    keys.push(Key::new(language.connect_service(), send.clone()).strong().off(empty));
    Over {
        title: fill(language.connect_title(), &name),
        items: vec![Item::Field(Field { writing: Writing::Secret, enter: send, wide: 640.0, ..Field::new(field, fill(language.its_key(), &name), "") }), Item::Words(Word::quiet(language.key_stays()))],
        keys,
        close: Act::go(ACTIONS),
        waits: false,
    }
}

impl Place for Actions {
    type Data = Self;

    fn left(data: &mut Self) {
        data.book.left();
    }

    fn draws(address: &str) -> bool {
        super::page_of(address) == ACTIONS
    }

    fn reads(_: &On<Self>) -> Vec<Read<Self>> {
        let mut all = teams::reads();
        all.push(roster::read(|data: &mut Self, graph| data.graph = Some(graph)));
        all.push(Read::of("builtin", |reads| reads.get(&["tools", "builtin"], ""), |data: &mut Self, builtin: Builtin| data.builtin = Some(builtin)));
        all.push(Read::of("catalog", |reads| reads.get(&["tools", "actions"], ""), |data: &mut Self, catalog: Catalog| data.catalog = Some(catalog)));
        all.push(Read::maybe("servers", |reads| reads.get(&["mcp-servers"], ""), |data: &mut Self, servers: Vec<Connected>| data.servers = Some(servers)));
        all
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let (data, language, sought) = (on.data, on.language, on.field(FIND));
        let mut page = Page { face: Face::Icon(IconName::Zap), title: language.the_actions().into(), note: vec![Word::quiet(language.what_they_do())], above: vec![above(language)], ..Page::default() };
        parts(on, &mut page, Shelf::Actions);
        page.parts.extend(teams::said(on));
        let search = Item::Field(Field { writing: Writing::Search, wide: 640.0, ..Field::new(FIND, "", language.find_action()) });
        page.parts.push(Part { items: vec![search], shape: Shape::Plain, ..Part::default() });
        let Some(catalog) = &data.catalog else {
            page.parts.push(Part { waits: !on.errors.contains_key("catalog"), ..Part::default() });
            return page;
        };
        // Connected and built in first; the others wait behind one key, and a search finds them all the same.
        let waits = |one: &Provider| one.server_id.is_none() && !one.built_in();
        let mut found = 0;
        for category in &catalog.categories {
            let shown = category.offered().filter(|one| data.waiting || !sought.is_empty() || !waits(one)).filter(|one| finds(sought, &[one.name(language), one.says(language), category.name(language)]));
            let items: Vec<_> = shown.map(|one| provider(on, one)).collect();
            found += items.len();
            if !items.is_empty() {
                page.parts.push(Part { title: category.name(language).into(), items, ..Part::default() });
            }
        }
        let others: Vec<_> = catalog.others(data.servers.as_deref().unwrap_or_default()).into_iter().filter(|one| finds(sought, &[&one.name])).map(|one| server(on, one)).collect();
        found += others.len();
        if sought.is_empty() || !others.is_empty() {
            let hint = if others.is_empty() { language.no_server() } else { "" };
            page.parts.push(Part { title: language.servers().into(), hint: hint.into(), items: others, ..Part::default() });
        }
        if sought.is_empty() {
            let line = Line { face: Face::Icon(IconName::KeyRound), title: language.apis().into(), words: vec![Word::quiet(language.api_means())], keys: vec![Key::new(language.open_apis(), Act::go("#company/integrations"))], ..Line::default() };
            page.parts.push(Part { items: vec![Item::Line(line)], ..Part::default() });
        } else if found == 0 {
            page.parts.push(Part { items: vec![Item::Words(Word::quiet(language.nothing_found()))], shape: Shape::Plain, ..Part::default() });
        }
        let count = catalog.categories.iter().flat_map(|category| category.offered()).filter(|one| waits(one)).count();
        if count > 0 {
            page.keys.push(Key::new(fill(language.to_connect(), count), Act::set(|data: &mut Self| data.waiting = !data.waiting)).icon(IconName::Unplug).lit(data.waiting));
        }
        page.over = if let Some(id) = on.said("give") {
            named(on, &id).map(|(name, thing)| giving(on, &name, &thing))
        } else {
            on.said("connect").and_then(|id| catalog.categories.iter().flat_map(|category| category.offered()).find(|one| one.id == id && waits(one)).map(|one| connecting(on, one)))
        };
        page
    }
}
