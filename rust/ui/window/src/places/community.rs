//! What others made: found, read, compared, and taken or started from here.

use std::collections::HashMap;

use galaius_ui_core::api::Conversation;
use galaius_ui_core::client::{encode, Body, Error, Refusal};
use galaius_ui_core::community::{compact, leaders, Asked, Began, Can, Detail, Entry, Index, Kind, Sort, COMPARED};
use galaius_ui_core::library::Prompt;
use gpui_kit::assets::IconName;

use super::library::{above, parts, Shelf};
use super::page_of;
use super::teams::PAUSE;
use crate::sheet::{Act, After, Errand, Face, Field, Item, Key, Line, On, Over, Page, Part, Place, Read, Shape, Tone, Word, Writing};
use crate::view::{lasted, since};
use crate::words::{fill, Language};

pub const COMMUNITY: &str = "#prompts/community";
const FIND: &str = "find-community";
const CARD: f32 = 280.0;
/// The conversations a start offers: his newest.
const OFFERED: usize = 6;
/// The projects said to be built with it.
const BUILT: usize = 8;

galaius_ui_core::words! {
    trait CommunityWords {
        the_community: "Communauté", "Community";
        find_any: "Chercher agents, compétences, connexions d’outils…", "Search agents, abilities, tool connections…";
        by_popular: "Populaires", "Popular";
        by_tested: "Testés ici", "Tested here";
        by_recent: "Récents", "Recent";
        an_agent: "Agent", "Agent";
        an_ability: "Compétence", "Ability";
        a_prompt: "Prompt", "Prompt";
        a_connection: "Connexion d’outils", "Tool connection";
        a_workflow: "Workflow", "Workflow";
        entries: "{} entrées", "{} entries";
        refreshed: "mises à jour {}", "refreshed {}";
        not_refreshed: "pas mises à jour depuis {}", "not refreshed for {}";
        none_match: "Rien dans la communauté ne correspond.", "Nothing in the community matches.";
        co_more: "Afficher la suite", "Show more";
        ran_here: "{} exécution ici", "{} run here";
        ran_here_many: "{} exécutions ici", "{} runs here";
        starred: "{} étoiles", "{} stars";
        changed: "Modifié {}", "Changed {}";
        co_start: "Lancer", "Launch";
        start_it: "Lancer {}", "Launch {}";
        add_it: "Ajouter à ma bibliothèque", "Add to my library";
        in_which: "Dans quelle conversation", "In which conversation";
        what_it_does: "Ce qu’il fait", "What it does";
        none_open: "Commencez d’abord une conversation.", "Start a conversation first.";
        limits: "Tourne dans les limites de votre agent, sans vos clés ; vous pouvez l’arrêter.", "Runs inside your agent’s limits, without your keys; you can stop it.";
        co_refused: "Refusé par le contrôle de sécurité", "Refused by the safety check";
        co_not_read: "Fichiers pas encore lus", "Files not read yet";
        not_checked: "En attente de son contrôle de sécurité", "Waiting for its safety check";
        not_here: "Ne se lance pas d’ici", "Not started from here";
        checked: "Vérifié", "Checked";
        its_files: "Ses fichiers", "Its files";
        no_file: "Sa source ne contient aucun fichier à montrer.", "Its source holds no file to show.";
        co_gone: "Cette entrée n’est plus dans la communauté.", "This entry is no longer in the community.";
        its_source: "Sa source", "Its source";
        licence: "Licence", "Licence";
        no_licence: "non indiquée", "none stated";
        built_with: "Construits avec", "Built with it";
        projects: "{} projets publics", "{} public projects";
        compare: "Comparer", "Compare";
        compare_all: "Comparer {}", "Compare {}";
        to_compare: "À comparer", "To compare";
        stars_or_more: "Étoiles", "Stars";
        last_change: "Dernière modification", "Last change";
        runs_done: "Terminées ici", "Done here";
        runs_all: "Exécutions ici", "Runs here";
        may_not_start: "Refusé : vous ne pouvez pas lancer d’agent dans cette conversation.", "Refused: you may not start agents in this conversation.";
        cannot_start: "Il ne peut pas se lancer d’ici : il n’est pas vérifié sûr.", "It cannot start from here: it is not checked safe.";
        unreachable: "Cette conversation n’est pas joignable : choisissez-en une autre.", "That conversation cannot be reached: pick another.";
        shut: "Annuler", "Cancel";
    }
}

#[derive(Default)]
pub struct Community {
    kind: Option<Kind>,
    sort: Sort,
    pages: HashMap<String, Vec<Entry>>,
    /// The question whose answer is on screen while the next one is on its way.
    shown: Option<Asked>,
    /// The entries he asked for after the first page.
    more: usize,
    index: Option<Index>,
    /// Whether one of them ran here for real.
    tested: bool,
    read: HashMap<String, Detail>,
    file: usize,
    picked: Vec<Entry>,
    comparing: bool,
    recent: Option<Vec<Conversation>>,
    /// Where it starts, and which of its actions.
    into: Option<String>,
    action: Option<usize>,
}

/// Which page of it an address is: the list (None), or one entry, whichever of the two ways names it.
fn at(address: &str) -> Option<Option<String>> {
    let open = galaius_ui_core::client::said_of(address, "open");
    let named = |kinds: &[&str]| open.as_deref().and_then(|open| open.split_once(':')).filter(|(kind, _)| kinds.contains(kind)).map(|(_, id)| id.to_owned());
    match page_of(address) {
        COMMUNITY => Some(named(&["community-entry", "community"])),
        super::library::PROMPTS => named(&["community"]).map(Some),
        _ => None,
    }
}

pub fn entry_page(id: &str) -> String {
    format!("{COMMUNITY}?open=community-entry:{}", encode(id))
}

fn kind_words(kind: Kind, language: Language) -> (&'static str, IconName) {
    match kind {
        Kind::Agent => (language.an_agent(), IconName::Bot),
        Kind::Skill => (language.an_ability(), IconName::BookOpen),
        Kind::Prompt => (language.a_prompt(), IconName::FileText),
        Kind::Mcp => (language.a_connection(), IconName::Plug),
        Kind::Pipeline => (language.a_workflow(), IconName::Workflow),
        Kind::Other => ("", IconName::Shapes),
    }
}

impl Community {
    fn asked(&self, sought: &str) -> Asked {
        Asked { sought: sought.to_owned(), kind: self.kind, sort: self.sort }
    }

    /// The entries read of what he asked for, then the question of the next ones (None: that is all of them).
    fn chain(&self, asked: &Asked) -> (Vec<&Entry>, Option<String>) {
        let mut all: Vec<&Entry> = Vec::new();
        let mut from = 0;
        while let Some(page) = self.pages.get(&asked.query(from)) {
            if page.is_empty() {
                return (all, None);
            }
            from += page.len();
            // The list moves while he reads it: one that slid to the next page is not drawn twice.
            let held: std::collections::HashSet<&str> = all.iter().map(|entry| entry.id.as_str()).collect();
            let new: Vec<_> = page.iter().filter(|entry| !held.contains(entry.id.as_str())).collect();
            all.extend(new);
        }
        (all, Some(asked.query(from)))
    }
}

fn figures(entry: &Entry, on: &On<Community>) -> Vec<String> {
    let language = on.language;
    let count = |count: u64| compact(count, language == Language::French);
    let runs = usize::try_from(entry.track_record.runs_here).unwrap_or(usize::MAX);
    [
        entry.popularity.stars.or(entry.popularity.downloads).map(|stars| fill(language.starred(), count(stars))),
        entry.popularity.last_push.map(|at| fill(language.changed(), since(at, on.now, language))),
        (runs > 0).then(|| language.counted(runs, language.ran_here(), language.ran_here_many())),
    ]
    .into_iter()
    .flatten()
    .collect()
}

/// What is said of an entry he cannot take from here.
fn why(can: &Can, language: Language) -> Option<(Tone, String)> {
    Some(match can {
        Can::Start | Can::Copy => return None,
        Can::Refused(reason) if reason.is_empty() => (Tone::Bad, language.co_refused().into()),
        Can::Refused(reason) => (Tone::Bad, format!("{} : {reason}", language.co_refused())),
        Can::Unread => (Tone::Quiet, language.co_not_read().into()),
        Can::Unchecked => (Tone::Quiet, language.not_checked().into()),
        Can::NotHere => (Tone::Quiet, language.not_here().into()),
    })
}

/// Taken or started; None where neither can be.
fn take(entry: &Entry, language: Language) -> Option<Key<Community>> {
    match entry.can() {
        Can::Start => Some(Key::new(language.co_start(), Act::go(format!("{}&start=1", entry_page(&entry.id)))).icon(IconName::Play).strong()),
        Can::Copy => {
            let id = entry.id.clone();
            let copy = Act::send(format!("copy|{id}"), move |errand: Errand<Community>| {
                let copied = errand.reads.write::<Prompt>(&["community", "prompts", &id, "copy"], Body::Empty);
                Box::pin(async move { copied.await.map(|prompt| After::act(Act::go(prompt.key.address()))) })
            });
            Some(Key::new(language.add_it(), copy).icon(IconName::Plus))
        }
        _ => None,
    }
}

fn compared(entry: &Entry, on: &On<Community>) -> Key<Community> {
    let lit = on.data.picked.iter().any(|one| one.id == entry.id);
    let held = entry.clone();
    let turn = Act::set(move |data: &mut Community| {
        let before = data.picked.len();
        data.picked.retain(|one| one.id != held.id);
        if data.picked.len() == before && before < COMPARED {
            data.picked.push(held.clone());
        }
    });
    Key::new(on.language.compare(), turn).icon(if lit { IconName::Check } else { IconName::Layers }).small().lit(lit).off(!lit && on.data.picked.len() >= COMPARED)
}

fn card(entry: &Entry, on: &On<Community>) -> Item<Community> {
    let (kind, icon) = kind_words(entry.kind, on.language);
    let mut words = vec![Word::quiet(figures(entry, on).join(" · "))];
    words.extend(why(&entry.can(), on.language).map(|(tone, words)| Word::of(tone, words)));
    let keys = vec![compared(entry, on)];
    Item::Line(Line { face: Face::Icon(icon), title: entry.name.clone(), words, about: format!("{kind} · {}", entry.says()), keys, act: Act::go(entry_page(&entry.id)), ..Line::default() })
}

fn list(on: &On<Community>, page: &mut Page<Community>) {
    let (data, language) = (on.data, on.language);
    page.title = language.the_community().into();
    let held = data.index.as_ref().map(|index| {
        let old = index.refreshed().map(|at| if index.stale { fill(language.not_refreshed(), lasted((on.now - at).num_seconds().max(0), language)) } else { fill(language.refreshed(), since(at, on.now, language)) });
        let count = fill(language.entries(), compact(index.entries, language == Language::French));
        Word::of(if index.stale { Tone::Asks } else { Tone::Quiet }, std::iter::once(count).chain(old).collect::<Vec<_>>().join(" · "))
    });
    let now = data.asked(on.field(FIND));
    // What was on screen stays there until the next answer is.
    let asked = if data.pages.contains_key(&now.query(0)) { now } else { data.shown.clone().unwrap_or(now) };
    let (found, next) = data.chain(&asked);
    let kinds = Kind::ALL.into_iter().map(|kind| {
        let (words, icon) = kind_words(kind, language);
        let lit = data.kind == Some(kind);
        Key::new(words, Act::set(move |data: &mut Community| (data.kind, data.more) = ((!lit).then_some(kind), 0))).icon(icon).lit(lit)
    });
    let sorts = Sort::ALL.into_iter().zip([(language.by_popular(), IconName::Star), (language.by_tested(), IconName::CircleCheck), (language.by_recent(), IconName::RefreshCw)]);
    let sorts = sorts.filter(|(sort, _)| *sort != Sort::Tested || data.tested).map(|(sort, (words, icon))| Key::new(words, Act::set(move |data: &mut Community| (data.sort, data.more) = (sort, 0))).icon(icon).small().lit(data.sort == sort));
    let search = Item::Field(Field { writing: Writing::Search, wide: 640.0, ..Field::new(FIND, "", language.find_any()) });
    page.parts.push(Part { keys: sorts.collect(), items: [Item::Choice(String::new(), kinds.collect()), search].into_iter().chain(held.map(Item::Words)).collect(), shape: Shape::Plain, ..Part::default() });
    if !data.picked.is_empty() {
        let mut keys: Vec<_> = data.picked.iter().map(|entry| Key { small: false, words: entry.name.clone(), icon: Some(IconName::X), off: false, ..compared(entry, on) }).collect();
        keys.push(Key::new(fill(language.compare_all(), data.picked.len()), Act::set(|data: &mut Community| data.comparing = true)).strong().off(data.picked.len() < 2));
        page.parts.push(Part { items: vec![Item::Choice(language.to_compare().into(), keys)], shape: Shape::Plain, ..Part::default() });
    }
    let waits = found.is_empty() && next.is_some();
    let cards: Vec<_> = found.iter().map(|entry| card(entry, on)).collect();
    let hint = if found.is_empty() && !waits { language.none_match() } else { "" };
    let failed = on.errors.keys().any(|key| key.starts_with("entries|"));
    page.parts.push(Part { items: cards, shape: Shape::Cards(CARD), hint: hint.into(), waits: waits && !failed, ..Part::default() });
    if next.is_some() && !found.is_empty() {
        let shown = found.len();
        let going = data.more >= shown;
        page.parts.push(Part { items: vec![Item::Keys(vec![Key::new(language.co_more(), Act::set(move |data: &mut Community| data.more = shown)).off(going)])], shape: Shape::Plain, ..Part::default() });
    }
    page.over = (data.comparing && data.picked.len() > 1).then(|| side_by_side(on));
}

/// Each of them on each measure, the best of a measure lit.
fn side_by_side(on: &On<Community>) -> Over<Community> {
    let language = on.language;
    let entries: Vec<&Entry> = on.data.picked.iter().collect();
    let best = leaders(&entries);
    let count = |count: u64| compact(count, language == Language::French);
    let say = |entry: &Entry| {
        let measures = entry.measures();
        [
            entry.popularity.stars.or(entry.popularity.downloads).map(count),
            entry.popularity.last_push.map(|at| since(at, on.now, language)),
            Some(entry.track_record.built_with.len().to_string()),
            Some(entry.track_record.runs_here.to_string()),
            measures[4].map(|part| format!("{:.0} %", part * 100.0)),
        ]
    };
    let names = [language.stars_or_more(), language.last_change(), language.built_with(), language.runs_all(), language.runs_done()];
    let said: Vec<_> = entries.iter().map(|entry| say(entry)).collect();
    let mut items: Vec<Item<Community>> = Vec::new();
    for (axis, name) in names.into_iter().enumerate() {
        items.push(Item::Head(name.into()));
        items.extend(entries.iter().enumerate().map(|(at, entry)| {
            let leads = best[axis].contains(&at);
            let words = said[at][axis].clone().unwrap_or_else(|| "—".into());
            Item::Line(Line { face: Face::Icon(kind_words(entry.kind, language).1), title: entry.name.clone(), aside: vec![Word { tone: if leads { Tone::Good } else { Tone::Quiet }, words, framed: leads }], ..Line::default() })
        }));
    }
    items.push(Item::Keys(entries.iter().filter_map(|entry| take(entry, language).map(|key| Key { words: format!("{} · {}", key.words, entry.name), strong: false, ..key })).collect()));
    Over { title: fill(language.compare_all(), entries.len()), items, close: Act::set(|data: &mut Community| data.comparing = false), ..Over::default() }
}

fn entry(on: &On<Community>, id: &str, page: &mut Page<Community>) {
    let (data, language) = (on.data, on.language);
    page.above = vec![above(language), Key::new(language.the_community(), Act::go(COMMUNITY))];
    page.face = Face::Icon(IconName::Globe);
    let detail = data.read.get(id);
    let listed = data.pages.values().flatten().chain(&data.picked).find(|entry| entry.id == id);
    let failed = on.errors.get(&format!("entry|{id}"));
    let Some(entry) = detail.map(|detail| &detail.entry).or(listed) else {
        page.title = language.the_community().into();
        let hint = if failed.is_some_and(|why| why.status() == Some(404)) { language.co_gone() } else { "" };
        page.parts.push(Part { waits: failed.is_none(), hint: hint.into(), ..Part::default() });
        return;
    };
    let (kind, icon) = kind_words(entry.kind, language);
    (page.face, page.title) = (Face::Icon(icon), entry.name.clone());
    let safe = entry.safe().then(|| Word::framed(Tone::Good, language.checked()));
    page.note = [Some(Word::framed(Tone::Quiet, kind)), safe, Some(Word::quiet([entry.author.trim(), &entry.says()].into_iter().filter(|words| !words.is_empty()).collect::<Vec<_>>().join(" · ")))].into_iter().flatten().collect();
    page.keys.extend(take(entry, language));
    page.keys.push(Key { words: language.compare().into(), small: false, ..compared(entry, on) });
    if let Some((tone, words)) = why(&entry.can(), language) {
        page.parts.push(Part { items: vec![Item::Words(Word::of(tone, words))], shape: Shape::Plain, ..Part::default() });
    }
    let source = entry.source.url.as_deref().filter(|url| url.starts_with("https://"));
    let mut facts: Vec<Item<Community>> = figures(entry, on).into_iter().map(|words| Item::Words(Word::quiet(words))).collect();
    facts.push(Item::Line(Line { title: language.licence().into(), aside: vec![Word::quiet(entry.source.licence.as_deref().unwrap_or(language.no_licence()))], ..Line::default() }));
    facts.extend(source.map(|url| Item::Line(Line { face: Face::Icon(IconName::ExternalLink), title: language.its_source().into(), words: vec![Word::quiet(url.trim_start_matches("https://"))], act: Act::Out(url.into()), ..Line::default() })));
    page.parts.push(Part { items: facts, ..Part::default() });
    if !entry.actions.is_empty() {
        let items = entry.actions.iter().map(|action| Item::Line(Line { face: Face::Icon(IconName::Zap), title: action.name.clone(), words: vec![Word::quiet(action.summary.clone())], ..Line::default() }));
        page.parts.push(Part { title: language.what_it_does().into(), items: items.collect(), first: 6, ..Part::default() });
    }
    let files = detail.map(|detail| detail.files.as_slice()).unwrap_or_default();
    let shown = files.get(data.file).or(files.first());
    let mut items = Vec::new();
    if files.len() > 1 {
        let name = |path: &str| path.rsplit('/').next().unwrap_or(path).to_owned();
        items.push(Item::Choice(String::new(), files.iter().enumerate().map(|(at, file)| Key::new(name(&file.path), Act::set(move |data: &mut Community| data.file = at)).lit(shown.is_some_and(|one| one.path == file.path))).collect()));
    }
    items.extend(shown.map(|file| if file.path.to_lowercase().ends_with(".md") || !file.path.contains('.') { Item::Prose(file.text.clone()) } else { Item::Code(file.text.clone(), file.path.rsplit('.').next().unwrap_or_default().to_owned()) }));
    let hint = if detail.is_some() && files.is_empty() { language.no_file() } else { "" };
    page.parts.push(Part { title: language.its_files().into(), items, hint: hint.into(), waits: detail.is_none() && failed.is_none(), ..Part::default() });
    let built = entry.track_record.built_with.iter().filter(|url| url.starts_with("https://")).take(BUILT).map(|url| Item::Line(Line { title: url.trim_start_matches("https://github.com/").to_owned(), act: Act::Out(url.clone()), ..Line::default() }));
    let built: Vec<_> = built.collect();
    if !built.is_empty() {
        page.parts.push(Part { title: language.built_with().into(), count: Some(entry.track_record.built_with.len()), items: built, first: 4, ..Part::default() });
    }
    if on.said("start").is_some() && entry.can() == Can::Start {
        page.over = Some(starting(on, entry));
    }
}

/// Started in one of his conversations, whose agent it then works for.
fn starting(on: &On<Community>, entry: &Entry) -> Over<Community> {
    let (data, language) = (on.data, on.language);
    let chosen = data.action.unwrap_or_default();
    let mut items = Vec::new();
    if !entry.actions.is_empty() {
        items.push(Item::Choice(language.what_it_does().into(), entry.actions.iter().enumerate().map(|(at, action)| Key::new(action.name.clone(), Act::set(move |data: &mut Community| data.action = Some(at))).lit(at == chosen)).collect()));
    }
    // One he can write to: on the server, or on a computer that says which it is.
    let offered: Vec<&Conversation> = data.recent.iter().flatten().filter(|one| !one.read_only && !one.pc_removed).take(OFFERED).collect();
    let into = offered.iter().find(|one| data.into.as_ref() == Some(&one.run_id)).or(offered.first()).copied();
    items.push(Item::Head(language.in_which().into()));
    if data.recent.is_some() && offered.is_empty() {
        items.push(Item::Words(Word::quiet(language.none_open())));
    }
    items.extend(offered.iter().map(|one| {
        let (id, lit) = (one.run_id.clone(), into.is_some_and(|into| into.run_id == one.run_id));
        Item::Line(Line { face: Face::Icon(if lit { IconName::Check } else { IconName::MessageSquare }), title: one.title.clone(), lit, act: Act::set(move |data: &mut Community| data.into = Some(id.clone())), ..Line::default() })
    }));
    items.push(Item::Words(Word::quiet(language.limits())));
    let send = into.map_or(Act::Rest, |into| {
        let (id, title) = (entry.id.clone(), into.title.clone());
        let body = entry.start(&into.run_id, into.host_id.as_deref().or(into.machine_id.as_deref()), entry.actions.get(chosen));
        Act::send("start-entry", move |errand: Errand<Community>| {
            let (sent, title) = (errand.reads.write::<Began>(&["community", "entries", &id, "launch"], Body::Json(body.clone())), title.clone());
            Box::pin(async move {
                let words = |status| match status {
                    403 => Some(language.may_not_start()),
                    409 => Some(language.cannot_start()),
                    404 => Some(language.unreachable()),
                    _ => None,
                };
                match sent.await {
                    Ok(began) => Ok(After::act(Act::Conversation(began.conversation_id, title))),
                    Err(Error::Refused(why)) => Err(Error::Refused(match words(why.status) {
                        Some(words) => Refusal { code: String::new(), said: Some(words.into()), ..why },
                        None => why,
                    })),
                    Err(why) => Err(why),
                }
            })
        })
    });
    Over {
        title: fill(language.start_it(), &entry.name),
        items,
        keys: vec![Key::new(language.shut(), Act::go(entry_page(&entry.id))), Key::new(language.co_start(), send).icon(IconName::Play).strong().off(into.is_none())],
        close: Act::go(entry_page(&entry.id)),
        waits: data.recent.is_none() && !on.errors.contains_key("recent"),
    }
}

impl Place for Community {
    type Data = Self;

    fn left(data: &mut Self) {
        (data.comparing, data.into, data.action, data.file) = (false, None, None, 0);
    }

    fn draws(address: &str) -> bool {
        at(address).is_some()
    }

    fn reads(on: &On<Self>) -> Vec<Read<Self>> {
        let mut all = Vec::new();
        match at(on.address) {
            Some(Some(id)) => {
                let (asked, held) = (id.clone(), id.clone());
                all.push(Read::of(format!("entry|{id}"), move |reads| reads.get(&["community", "entries", &asked], ""), move |data: &mut Self, detail: Detail| drop(data.read.insert(held.clone(), detail))));
                if on.said("start").is_some() {
                    all.push(Read::of("recent", |reads| reads.get(&["project-conversations"], &format!("?limit={}&state=all&sort=activity", OFFERED * 2)), |data: &mut Self, recent: Vec<Conversation>| data.recent = Some(recent)));
                }
            }
            Some(None) => {
                all.push(Read::maybe("index", |reads| reads.get(&["community", "index"], ""), |data: &mut Self, index: Option<Index>| data.index = index));
                all.push(Read::of("tested", |reads| reads.get(&["community", "entries"], "?sort=track_record"), |data: &mut Self, first: Vec<Entry>| data.tested = first.first().is_some_and(Entry::proven)));
                let asked = on.data.asked(on.field(FIND));
                let (read, next) = on.data.chain(&asked);
                let reach = |query: String, first: bool| {
                    let (key, held, shown) = (format!("entries|{query}"), query.clone(), first.then(|| asked.clone()));
                    let waits = first && !asked.sought.is_empty();
                    let ask = move |reads: crate::view::HisReads| -> galaius_ui_core::platform::Pending<Result<Vec<Entry>, Error>> {
                        let query = query.clone();
                        Box::pin(async move {
                            if waits {
                                reads.rest(PAUSE).await;
                            }
                            reads.get(&["community", "entries"], &query).await
                        })
                    };
                    Read::of(key, ask, move |data: &mut Self, page: Vec<Entry>| {
                        if let Some(asked) = &shown {
                            data.shown = Some(asked.clone());
                        }
                        data.pages.insert(held.clone(), page);
                    })
                };
                all.push(reach(asked.query(0), true));
                all.extend(next.filter(|_| !read.is_empty() && read.len() <= on.data.more).map(|query| reach(query, false)));
            }
            None => {}
        }
        all
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let mut page = Page::default();
        parts(on, &mut page, Shelf::Community);
        match at(on.address) {
            Some(Some(id)) => entry(on, &id, &mut page),
            _ => list(on, &mut page),
        }
        page
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_entry_is_one_page_whichever_way_names_it() {
        assert_eq!(at(&entry_page("a b")), Some(Some("a b".into())));
        assert_eq!([at("#prompts?open=community:9"), at("#prompts/community"), at("#prompts/community?q=x"), at("#prompts"), at("#prompts?prompt=a/b")], [Some(Some("9".into())), Some(None), Some(None), None, None]);
    }

    #[test]
    fn a_list_goes_on_until_an_empty_page_and_never_says_one_twice() {
        let entry = |id: &str| {
            let mut entry = Entry::default();
            entry.id = id.into();
            entry
        };
        let asked = Asked::default();
        let mut data = Community::default();
        data.pages.insert(asked.query(0), vec![entry("a"), entry("b")]);
        data.pages.insert(asked.query(2), vec![entry("b"), entry("c")]);
        let ids = |data: &Community| data.chain(&asked).0.iter().map(|entry| entry.id.clone()).collect::<String>();
        assert_eq!((ids(&data).as_str(), data.chain(&asked).1), ("abc", Some(asked.query(4))));
        data.pages.insert(asked.query(4), Vec::new());
        assert_eq!((ids(&data).as_str(), data.chain(&asked).1), ("abc", None));
    }
}
