//! The services outside his organisation calls: the tool connections its agents use, and its own addresses, called or posted to.

use galaius_ui_core::actions::Connected;
use galaius_ui_core::client::{Body, Done};
use galaius_ui_core::links::{secure, Address, Link, SHAPES};
use gpui_kit::assets::IconName;
use serde_json::json;

use super::super::organisation::COMPANY;
use super::super::page_of;
use crate::sheet::{done, Act, After, Errand, Face, Field, Item, Key, Line, On, Over, Page, Part, Place, Question, Read, Shape, Tone, Word, Writing};
use crate::words::{fill, Language, Words as _};

pub const INTEGRATIONS: &str = "#company/integrations";
const NAME: &str = "link-name";
const ENDPOINT: &str = "link-address";
const SECRET: &str = "link-secret";

galaius_ui_core::words! {
    trait LinkWords {
        integrations: "Intégrations", "Integrations";
        what_they_are: "Les services reliés à cette organisation.", "The services this organisation is connected to.";
        tools: "Connexions d’outils", "Tool connections";
        tools_mean: "Donnent à vos agents les outils d’un service. La clé reste sur le serveur.", "Give your agents a service’s tools. The key stays on the server.";
        no_tools: "Aucune connexion d’outils ajoutée.", "No tool connection added.";
        add_tools: "Ajouter une connexion d’outils", "Add a tool connection";
        in_web: "Services web et webhooks", "Web services and webhooks";
        web_means: "Les adresses qu’appellent vos agents et workflows, ou où ils publient.", "The addresses your agents and workflows call or post to.";
        no_web: "Aucune adresse ajoutée.", "No address added.";
        an_api: "API HTTP", "HTTP API";
        api_means: "Une adresse que vos agents peuvent appeler.", "An address your agents may call.";
        a_webhook: "Webhook", "Webhook";
        webhook_means: "Une adresse où publier : Discord, Teams, un déploiement…", "An address to post to: Discord, Teams, a deployment…";
        link_name: "Nom", "Name";
        base_address: "Adresse (https)", "Address (https)";
        only_https: "Une adresse qui commence par https://", "An address that starts with https://";
        any_shape: "Générique", "Generic";
        shape: "Format", "Shape";
        token: "Jeton (facultatif)", "Token (optional)";
        token_kept: "Laissez vide pour garder celui qui est enregistré.", "Leave blank to keep the saved one.";
        save_link: "Enregistrer", "Save";
        test_link: "Tester", "Test";
        answers: "Répond.", "It answers.";
        change: "Modifier", "Edit";
        remove_link: "Supprimer", "Remove";
        remove_ask: "Supprimer « {} » ?", "Remove “{}”?";
        remove_means: "Les agents et workflows qui l’utilisent ne l’atteignent plus ; ce qui était enregistré de secret est effacé.", "Agents and workflows that use it stop reaching it; the secret saved for it is erased.";
        shut: "Annuler", "Cancel";
        one_tool: "{} outil", "{} tool";
        some_tools: "{} outils", "{} tools";
        ready: "Prête", "Ready";
        to_approve: "À approuver", "To approve";
        list_changed: "Liste d’outils changée", "Tool list changed";
        in_no_answer: "Injoignable", "Not reachable";
        see_tools: "Voir ses outils", "See its tools";
        approve: "Approuver cette liste", "Approve this list";
        read_again: "Relire ses outils", "Read its tools again";
        more_in: "Les comptes, fichiers et e-mails se connectent dans Connecteurs.", "Accounts, files and mail are connected in Connectors.";
        open_connectors: "Ouvrir Connecteurs", "Open Connectors";
    }
}

#[derive(Default)]
pub struct Integrations {
    links: Option<Vec<Link>>,
    servers: Option<Vec<Connected>>,
    /// The shape chosen for the webhook he writes.
    shape: Option<&'static str>,
    /// The one whose last test it answered.
    tested: Option<String>,
}

fn words_of(kind: Address, language: Language) -> (&'static str, &'static str, IconName) {
    match kind {
        Address::Api => (language.an_api(), language.api_means(), IconName::Globe),
        Address::Webhook => (language.a_webhook(), language.webhook_means(), IconName::Zap),
    }
}

fn shape_words(shape: &str, language: Language) -> &str {
    match shape {
        "discord_webhook" => "Discord",
        "teams_webhook" => "Microsoft Teams",
        _ => language.any_shape(),
    }
}

/// The page that writes one: a new one of `kind`, or `link` again.
fn writes(kind: Address, link: Option<&Link>) -> Act<Integrations> {
    let which = link.map(|link| format!("?connection={}", galaius_ui_core::client::encode(&link.id))).unwrap_or_default();
    Act::go(format!("{INTEGRATIONS}/{}{which}", kind.tag()))
}

fn remove(key: String, name: &str, at: Vec<String>, language: Language) -> Key<Integrations> {
    let question = Question { title: fill(language.remove_ask(), name), words: vec![language.remove_means().into()], yes: language.remove_link().into(), no: language.shut().into(), danger: true };
    let gone = Act::ask(key, question, move |errand: Errand<Integrations>| done(errand.reads.write::<Done>(&at.iter().map(String::as_str).collect::<Vec<_>>(), Body::Delete)));
    Key::new(language.remove_link(), gone).icon(IconName::Trash).small().danger()
}

fn link(on: &On<Integrations>, one: &Link, kind: Address) -> Item<Integrations> {
    let language = on.language;
    let (_, _, icon) = words_of(kind, language);
    // A webhook's address is its secret: only its host is said.
    let endpoint = one.endpoint.as_deref().unwrap_or_default();
    let host = endpoint.trim_start_matches("https://").split('/').next().unwrap_or_default();
    let mut keys = Vec::new();
    // Any request to a webhook is a real post: it is never tested.
    if kind == Address::Api {
        let id = one.id.clone();
        keys.push(Key::new(language.test_link(), Act::send(format!("test|{id}"), move |errand: Errand<Integrations>| {
            let (sent, id) = (errand.reads.write::<Done>(&["connections", &id, "test"], Body::Json(json!({}))), id.clone());
            Box::pin(async move {
                sent.await.map(|_| After::put(move |data: &mut Integrations| data.tested = Some(id)))
            })
        })).icon(IconName::RefreshCw).small());
    }
    keys.push(Key::new(language.change(), writes(kind, Some(one))).icon(IconName::Pencil).small());
    keys.push(remove(format!("remove|{}", one.id), &one.name, vec!["connections".into(), one.id.clone()], language));
    let tested = (on.data.tested.as_ref() == Some(&one.id)).then(|| Word::of(Tone::Good, language.answers()));
    Item::Line(Line { face: Face::Icon(icon), title: one.name.clone(), words: std::iter::once(Word::quiet(host)).chain(tested).collect(), keys, ..Line::default() })
}

fn server(on: &On<Integrations>, one: &Connected) -> Item<Integrations> {
    let language = on.language;
    let (tone, state) = match one.status.as_str() {
        "ready" => (Tone::Good, language.ready()),
        "needs_approval" => (Tone::Asks, language.to_approve()),
        "changed" => (Tone::Asks, language.list_changed()),
        _ => (Tone::Bad, language.in_no_answer()),
    };
    let id = one.id.clone();
    let again = Act::send(format!("again|{id}"), move |errand: Errand<Integrations>| done(errand.reads.write::<Done>(&["mcp-servers", &id, "refresh"], Body::Empty)));
    let mut keys = vec![
        Key::new(language.see_tools(), Act::go(format!("{INTEGRATIONS}?tools={}", galaius_ui_core::client::encode(&one.id)))),
        Key::new(language.read_again(), again).icon(IconName::RefreshCw).small(),
    ];
    keys.push(remove(format!("remove|{}", one.id), &one.name, vec!["mcp-servers".into(), one.id.clone()], language));
    let words = vec![Word::quiet(language.counted(one.tools(), language.one_tool(), language.some_tools()))];
    Item::Line(Line { face: Face::Service(one.name.to_lowercase(), one.name.clone()), title: one.name.clone(), words, aside: vec![Word::of(tone, state)], keys, ..Line::default() })
}

/// The tools one offers; the list he approves is the one he sees here.
fn offered(one: &Connected, language: Language) -> Over<Integrations> {
    let items = one.offers().map(|(name, says)| Item::Line(Line { face: Face::Icon(IconName::Zap), title: name.to_owned(), words: vec![Word::quiet(says)], ..Line::default() })).collect();
    let mut keys = Vec::new();
    if matches!(one.status.as_str(), "needs_approval" | "changed") && one.tools() > 0 {
        let (id, digest) = (one.id.clone(), one.digest.clone());
        keys.push(Key::new(language.approve(), Act::send("approve", move |errand: Errand<Integrations>| {
            let sent = errand.reads.write::<Done>(&["mcp-servers", &id, "approve"], Body::Json(json!({ "digest": digest })));
            Box::pin(async move { sent.await.map(|_| After::act(Act::go(INTEGRATIONS))) })
        })).strong());
    }
    Over { title: one.name.clone(), items, keys, close: Act::go(INTEGRATIONS), waits: false }
}

/// One of the organisation's own addresses, written.
fn writing(on: &On<Integrations>, kind: Address, was: Option<&Link>) -> Over<Integrations> {
    let language = on.language;
    let (title, means, _) = words_of(kind, language);
    let of = |field: &str| format!("{field}|{}|{}", kind.tag(), was.map(|was| was.id.as_str()).unwrap_or_default());
    let (name, endpoint, secret) = (of(NAME), of(ENDPOINT), of(SECRET));
    let first = |held: Option<&str>| held.unwrap_or_default().to_owned();
    let (first_name, first_endpoint) = (was.map_or_else(|| title.to_owned(), |was| was.name.clone()), first(was.and_then(|was| was.endpoint.as_deref())));
    let said = |field: &str, first: &str| on.fields.get(field).map_or(first, |words| words.trim()).to_owned();
    let (now_name, now_endpoint) = (said(&name, &first_name), said(&endpoint, &first_endpoint));
    let shape = on.data.shape.or_else(|| SHAPES.into_iter().find(|shape| was.is_some_and(|was| was.provider.as_deref().unwrap_or_default() == *shape))).unwrap_or_default();
    let wrong = !now_endpoint.is_empty() && !secure(&now_endpoint);
    let ready = !now_name.is_empty() && !now_endpoint.is_empty() && !wrong;
    let held = was.cloned();
    let (named, clears) = (secret.clone(), [name.clone(), endpoint.clone(), secret.clone()]);
    let save = Act::send("save-link", move |errand: Errand<Integrations>| {
        let token = errand.field(&named);
        let body = kind.saved(held.as_ref(), &now_name, &now_endpoint, shape, !token.is_empty());
        let clears = clears.clone();
        Box::pin(async move {
            let saved = errand.reads.write::<Link>(&["connections"], Body::Json(body)).await?;
            if !token.is_empty() {
                errand.reads.write::<Done>(&["connections", &saved.id, "secret"], Body::Put(json!({ "secret": token }))).await?;
            }
            Ok(After { clears: clears.into(), ..After::act(Act::go(INTEGRATIONS)) })
        })
    });
    let mut items = vec![
        Item::Words(Word::quiet(means)),
        Item::Field(Field { first: first_name, wide: 640.0, ..Field::new(name, language.link_name(), "") }),
        Item::Field(Field { first: first_endpoint, problem: if wrong { language.only_https().into() } else { String::new() }, wide: 640.0, ..Field::new(endpoint, language.base_address(), "https://") }),
    ];
    if kind == Address::Webhook {
        items.insert(2, Item::Choice(language.shape().into(), SHAPES.into_iter().map(|one| Key::new(shape_words(one, language), Act::set(move |data: &mut Integrations| data.shape = Some(one))).lit(one == shape)).collect()));
        items.push(Item::Field(Field { writing: Writing::Secret, wide: 640.0, ..Field::new(secret, language.token(), if was.is_some() { language.token_kept() } else { "" }) }));
    }
    Over { title: title.into(), items, keys: vec![Key::new(language.shut(), Act::go(INTEGRATIONS)), Key::new(language.save_link(), save).strong().off(!ready)], close: Act::go(INTEGRATIONS), waits: false }
}

/// A tool connection added by its address, with its key when it asks for one.
fn adding(on: &On<Integrations>) -> Over<Integrations> {
    let language = on.language;
    let (name, endpoint, secret) = (format!("{NAME}|tools"), format!("{ENDPOINT}|tools"), format!("{SECRET}|tools"));
    let wrong = !on.field(&endpoint).is_empty() && !secure(on.field(&endpoint));
    let ready = !on.field(&name).is_empty() && secure(on.field(&endpoint));
    let names = [name.clone(), endpoint.clone(), secret.clone()];
    let add = Act::send("add-tools", move |errand: Errand<Integrations>| {
        let [name, url, token] = names.each_ref().map(|field| errand.field(field));
        let auth = if token.is_empty() { "none" } else { "bearer" };
        let sent = errand.reads.write::<Connected>(&["mcp-servers"], Body::Json(json!({ "name": name, "url": url, "auth": auth, "secret": Some(token).filter(|token| !token.is_empty()) })));
        let clears = names.clone();
        Box::pin(async move {
            // What it offers is his to approve: it opens at once.
            sent.await.map(|made| After { clears: clears.into(), ..After::act(Act::go(format!("{INTEGRATIONS}?tools={}", galaius_ui_core::client::encode(&made.id)))) })
        })
    });
    Over {
        title: language.add_tools().into(),
        items: vec![
            Item::Words(Word::quiet(language.tools_mean())),
            Item::Field(Field { wide: 640.0, ..Field::new(name, language.link_name(), "") }),
            Item::Field(Field { problem: if wrong { language.only_https().into() } else { String::new() }, wide: 640.0, ..Field::new(endpoint, language.base_address(), "https://") }),
            Item::Field(Field { writing: Writing::Secret, wide: 640.0, ..Field::new(secret, language.token(), "") }),
        ],
        keys: vec![Key::new(language.shut(), Act::go(INTEGRATIONS)), Key::new(language.add_tools(), add).strong().off(!ready)],
        close: Act::go(INTEGRATIONS),
        waits: false,
    }
}

/// The kind of address one of its own pages writes.
fn written(address: &str) -> Option<Address> {
    let kind = page_of(address).strip_prefix(INTEGRATIONS)?.strip_prefix('/')?;
    Address::ALL.into_iter().find(|one| one.tag() == kind)
}

impl Place for Integrations {
    type Data = Self;

    fn left(data: &mut Self) {
        (data.shape, data.tested) = (None, None);
    }

    fn draws(address: &str) -> bool {
        page_of(address) == INTEGRATIONS || written(address).is_some()
    }

    fn reads(_: &On<Self>) -> Vec<Read<Self>> {
        vec![
            Read::of("links", |reads| reads.get(&["connections"], ""), |data: &mut Self, links: Vec<Link>| data.links = Some(links)),
            Read::maybe("servers", |reads| reads.get(&["mcp-servers"], ""), |data: &mut Self, servers: Vec<Connected>| data.servers = Some(servers)),
        ]
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let (data, language) = (on.data, on.language);
        let mut page = Page { face: Face::Icon(IconName::Plug), title: language.integrations().into(), note: vec![Word::quiet(language.what_they_are())], above: vec![Key::new(language.organisation(), Act::go(COMPANY))], ..Page::default() };
        let servers: Vec<_> = data.servers.iter().flatten().filter(|one| one.own()).map(|one| server(on, one)).collect();
        let hint = if servers.is_empty() && data.servers.is_some() { language.no_tools() } else { "" };
        let add = Key::new(language.add_tools(), Act::go(format!("{INTEGRATIONS}?add=1"))).icon(IconName::Plus);
        page.parts.push(Part { title: language.tools().into(), about: language.tools_mean().into(), hint: hint.into(), items: servers, keys: vec![add], waits: data.servers.is_none() && !on.errors.contains_key("servers"), ..Part::default() });
        let mut links: Vec<_> = data.links.iter().flatten().filter_map(|one| Address::of(one).map(|kind| (one, kind))).collect();
        links.sort_by_key(|(one, _)| galaius_ui_core::words::plain(&one.name));
        let hint = if links.is_empty() && data.links.is_some() { language.no_web() } else { "" };
        let keys = Address::ALL.into_iter().map(|kind| Key::new(words_of(kind, language).0, writes(kind, None)).icon(IconName::Plus)).collect();
        let items = links.into_iter().map(|(one, kind)| link(on, one, kind)).collect();
        page.parts.push(Part { title: language.in_web().into(), about: language.web_means().into(), hint: hint.into(), items, keys, waits: data.links.is_none() && !on.errors.contains_key("links"), ..Part::default() });
        page.parts.push(Part { items: vec![Item::Words(Word::quiet(language.more_in())), Item::Keys(vec![Key::new(language.open_connectors(), Act::go(super::super::CONNECTORS)).icon(IconName::Plug)])], shape: Shape::Plain, ..Part::default() });
        page.over = if let Some(kind) = written(on.address) {
            let id = on.said("connection");
            let was = id.as_ref().and_then(|id| data.links.iter().flatten().find(|one| one.id == *id));
            // The one to change is not read yet: its fields would start empty.
            (id.is_none() || was.is_some()).then(|| writing(on, kind, was))
        } else if on.said("add").is_some() {
            Some(adding(on))
        } else {
            on.said("tools").and_then(|id| data.servers.iter().flatten().find(|one| one.id == id)).map(|one| offered(one, language))
        };
        page
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_kind_of_address_is_written_on_its_own_page() {
        assert_eq!([written("#company/integrations/http"), written("#company/integrations/webhook?connection=a"), written("#company/integrations"), written("#company/integrations/ssh")], [Some(Address::Api), Some(Address::Webhook), None, None]);
    }
}
