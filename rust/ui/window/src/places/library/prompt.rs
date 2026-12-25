//! One prompt: read, rewritten, given to agents, made public, deleted.

use galaius_ui_core::client::{Body, Done, Error, Refusal};
use galaius_ui_core::community::{Publish, Published};
use galaius_ui_core::graph::{follows, given, held, Graph, Held, Slot};
use galaius_ui_core::library::{tokens, Agent, Item as Listed, Prompt, PromptKey, Source};
use gpui_kit::assets::IconName;

use super::super::teams::TeamWords as _;
use super::super::roster::{amends, saved};
use super::{above, agent_tile, Library, Says as _, PROMPTS};
use crate::sheet::{finds, Act, After, Errand, Face, Field, Item, Key, On, Over, Page, Part, Question, Shape, Word, Writing};
use crate::view::day;
use crate::words::{fill, Language};

/// The longest a public title is.
const TITLE: usize = 80;
const FIND: &str = "find-carrier";

galaius_ui_core::words! {
    trait PromptWords {
        words_of: "Le texte", "The text";
        keep: "Enregistrer", "Save";
        kept: "Enregistré.", "Saved.";
        kept_one: "Enregistré. L’agent qui l’utilise suit le nouveau texte.", "Saved. The agent using it follows the new text.";
        kept_many: "Enregistré. Les {} agents qui l’utilisent suivent le nouveau texte.", "Saved. The {} agents using it follow the new text.";
        kept_alone: "Texte enregistré, mais les agents qui l’utilisent gardent l’ancien.", "Text saved, but the agents using it keep the old one.";
        moved: "Ce prompt a été modifié ailleurs. Copiez votre texte, puis rouvrez-le.", "This prompt changed elsewhere. Copy your text, then open it again.";
        give_up: "Annuler", "Cancel";
        give: "Lier à des agents", "Bind to agents";
        give_title: "Lier « {} » à des agents", "Bind “{}” to agents";
        give_means: "Toujours suivi : dans ses instructions à chaque tour (coûte des jetons à chaque fois). Lu au besoin : l’agent le lit seulement quand une tâche le demande.", "Always followed: in its instructions every turn (costs tokens every time). Read when needed: the agent reads it only when a task asks for it.";
        not_bound: "Aucun", "None";
        at_need: "Au besoin", "When needed";
        its_own: "Ce sont ses propres instructions", "These are its own instructions";
        no_room: "Cet agent a déjà le nombre maximum d’instructions dans ce groupe.", "This agent already has the most instructions this group holds.";
        erase: "Supprimer", "Delete";
        erase_ask: "Supprimer « {} » ?", "Delete “{}”?";
        erased: "« {} » est supprimé.", "“{}” is deleted.";
        in_use: "Un agent l’utilise encore : retirez-le d’abord de cet agent.", "An agent still uses it: remove it from that agent first.";
        first_unbind: "Pour le supprimer, retirez-le d’abord des agents qui l’utilisent.", "To delete it, first remove it from the agents using it.";
        publish: "Publier dans la communauté", "Publish to the community";
        publish_title: "Publier « {} » dans la communauté", "Publish “{}” to the community";
        publish_it: "Publier", "Publish";
        publish_means: "Toute personne qui utilise Galaius pourra lire ce texte exact et le copier, sous votre nom.", "Anyone who uses Galaius will be able to read this exact text and copy it, under your name.";
        public_title: "Titre", "Title";
        public_for: "À quoi il sert, en une phrase", "What it is for, in one sentence";
        public_gain: "Ce que la personne qui le trouve y gagne.", "What someone who finds it gets from it.";
        public_words: "Le texte qui sera public", "The text that will be public";
        too_long: "{} caractères au plus.", "{} characters at most.";
        reload_first: "Ce prompt a changé depuis l’ouverture de cette page : rouvrez-le, puis publiez la version à jour.", "This prompt changed since this page opened: open it again, then publish the current version.";
        already_there: "Ce prompt est déjà dans la communauté.", "This prompt is already in the community.";
        may_not: "Publication refusée : seule une personne qui peut modifier ce prompt peut le publier.", "Publishing refused: only someone who may edit this prompt may publish it.";
        now_public: "Publié : on le trouve maintenant dans Communauté.", "Published: it is in Community now.";
        is_public: "Dans la communauté", "In the community";
        pr_since: "Publié le {}", "Published {}";
        copied_once: "copié {} fois", "copied {} time";
        pr_copied: "copié {} fois", "copied {} times";
        older_text: "La communauté montre une version plus ancienne de ce texte.", "The community shows an older version of this text.";
        withdraw: "Retirer de la communauté", "Withdraw from the community";
        withdraw_ask: "Retirer « {} » de la communauté ?", "Withdraw “{}” from the community?";
        withdraw_means: "Il disparaît de la communauté maintenant. Les personnes qui l’ont déjà copié gardent leur copie.", "It leaves the community now. People who already copied it keep their copy.";
        withdrawn: "Il n’est plus dans la communauté.", "It is no longer in the community.";
    }
}

/// The server's no in words of his: `known` says the ones it has.
fn said(error: Error, known: impl Fn(&Refusal) -> Option<&'static str>) -> Error {
    match error {
        Error::Refused(why) => match known(&why) {
            Some(words) => Error::Refused(Refusal { code: String::new(), said: Some(words.into()), ..why }),
            None => Error::Refused(why),
        },
        other => other,
    }
}

fn back(key: &PromptKey) -> Act<Library> {
    Act::go(key.address())
}

fn asks(key: &PromptKey, what: &str) -> Act<Library> {
    Act::go(format!("{}&{what}=1", key.address()))
}

pub fn page(on: &On<Library>, key: &PromptKey, page: &mut Page<Library>) {
    let (data, language) = (on.data, on.language);
    page.face = Face::Icon(IconName::FileText);
    page.above = vec![above(language), Key::new(language.prompts(), Act::go(PROMPTS))];
    let held = data.prompts.get(key);
    let listed = data.pages.values().flat_map(|page| &page.items).find(|item| item.key.as_ref() == Some(key));
    page.title = listed.map(|item| item.name.clone()).or_else(|| held.map(|prompt| prompt.name.clone())).filter(|name| !name.is_empty()).unwrap_or_else(|| key.slug.clone());
    page.note.extend(listed.map(|item| Word::quiet(fill(language.in_tokens(), tokens(item.tokens, language)))));
    page.parts.extend(super::super::teams::said(on));
    let Some(prompt) = held else {
        page.parts.push(Part { waits: !on.errors.keys().any(|key| key.starts_with("prompt|")), ..Part::default() });
        return;
    };
    let users = listed.map(|item| item.used_by.len()).unwrap_or_default();
    if on.said("edit").is_some() {
        page.parts.push(writing(on, key, prompt, users));
        return;
    }
    let name = page.title.clone();
    let mine = listed.is_some_and(|item| item.source == Source::Mine);
    let public = data.published.as_ref().and_then(|all| all.iter().find(|one| one.namespace == key.namespace && one.slug == key.slug));
    page.keys = vec![Key::new(language.here_edit(), asks(key, "edit")).icon(IconName::Pencil), Key::new(language.give(), asks(key, "give")).icon(IconName::Link)];
    if mine && data.published.is_some() && public.is_none() {
        page.keys.push(Key::new(language.publish(), asks(key, "publish")).icon(IconName::Upload));
    }
    if mine && users == 0 {
        page.keys.push(Key::new(language.erase(), erase(key, &name, language)).icon(IconName::Trash).small().danger());
    }
    page.parts.push(Part { items: vec![Item::Prose(prompt.body().to_owned())], ..Part::default() });
    page.parts.extend(public.map(|one| shown(one, prompt, &name, mine, language)));
    carriers(on, listed, page);
    if mine && users > 0 {
        page.parts.push(Part { items: vec![Item::Words(Word::quiet(language.first_unbind()))], shape: Shape::Plain, ..Part::default() });
    }
    page.over = if on.said("give").is_some() {
        Some(giving(on, key, prompt, &name))
    } else if on.said("publish").is_some() && mine {
        Some(publishing(on, key, prompt, &name))
    } else {
        None
    };
}

fn carriers(on: &On<Library>, listed: Option<&Listed>, page: &mut Page<Library>) {
    let Some(listed) = listed else { return };
    let users: Vec<_> = listed.used_by.iter().filter_map(|id| on.data.book.agents.iter().flatten().find(|agent| agent.id == *id)).map(|agent| agent_tile(on, agent)).collect();
    let hint = if users.is_empty() { on.language.here_nobody() } else { "" };
    page.parts.push(Part { title: on.language.used_by().into(), count: Some(users.len()).filter(|count| *count > 0), hint: hint.into(), items: users, shape: Shape::Tiles, ..Part::default() });
}

/// Its words, his to change; the agents that have it follow what he saves.
fn writing(on: &On<Library>, key: &PromptKey, prompt: &Prompt, users: usize) -> Part<Library> {
    let language = on.language;
    let field = format!("words|{}|{}", key.said(), prompt.digest);
    let changed = on.fields.get(&field).is_some_and(|words| !words.trim().is_empty() && words.trim() != prompt.body().trim());
    let (at, held, name) = (key.clone(), prompt.clone(), field.clone());
    let save = Act::send("save-prompt", move |errand: Errand<Library>| {
        let (at, held, name, reads, written) = (at.clone(), held.clone(), name.clone(), errand.reads.clone(), errand.field(&name));
        Box::pin(async move {
            let sent = reads.write::<Prompt>(&["prompts", &at.namespace, &at.slug], Body::Put(held.rewritten(&written))).await;
            let new = sent.map_err(|why| said(why, |why| (why.status == 409).then(|| language.moved())))?;
            let (key, reference) = (at.clone(), new.reference());
            let follow = move |graph: &Graph| graph.amended(|agent| Ok::<_, Error>(follows(agent, &key, &reference)));
            let words = match (users, saved(&reads, follow).await) {
                (0, Ok(())) => language.kept().to_owned(),
                (1, Ok(())) => language.kept_one().to_owned(),
                (_, Ok(())) => fill(language.kept_many(), users),
                (0, Err(_)) => language.kept().to_owned(),
                (_, Err(_)) => language.kept_alone().to_owned(),
            };
            let act = back(&at);
            Ok(After { act, ..After::put(move |data: &mut Library| {
                data.prompts.insert(at, new);
                data.book.tell(words);
            }) }
            .clears(&[&name]))
        })
    });
    Part {
        items: vec![
            Item::Field(Field { first: prompt.body().trim().to_owned(), writing: Writing::Text, wide: 960.0, ..Field::new(field, language.words_of(), language.prompt_hint()) }),
            Item::Keys(vec![Key::new(language.keep(), save).strong().off(!changed), Key::new(language.give_up(), back(key))]),
        ],
        shape: Shape::Plain,
        ..Part::default()
    }
}

fn erase(key: &PromptKey, name: &str, language: Language) -> Act<Library> {
    let question = Question { title: fill(language.erase_ask(), name), words: Vec::new(), yes: language.erase().into(), no: language.give_up().into(), danger: true };
    let (key, name) = (key.clone(), name.to_owned());
    Act::ask("erase-prompt", question, move |errand: Errand<Library>| {
        let (key, words) = (key.clone(), fill(language.erased(), &name));
        let gone = errand.reads.write::<Done>(&["prompts", &key.namespace, &key.slug], Body::Delete);
        Box::pin(async move {
            match gone.await {
                // Deleted from another page already: the same end.
                Ok(_) | Err(Error::Refused(Refusal { status: 404, .. })) => {}
                Err(why) => return Err(said(why, |why| (why.code == "prompt_in_use").then(|| language.in_use()))),
            }
            Ok(After { act: Act::go(PROMPTS), ..After::put(move |data: &mut Library| {
                data.prompts.remove(&key);
                data.pages.values_mut().for_each(|page| page.items.retain(|item| item.key.as_ref() != Some(&key)));
                data.book.tell(words);
            }) })
        })
    })
}

/// His agents, each with how it has the prompt: not at all, always, when a task needs it.
fn giving(on: &On<Library>, key: &PromptKey, prompt: &Prompt, name: &str) -> Over<Library> {
    let (data, language, sought) = (on.data, on.language, on.field(FIND));
    let mut items = vec![Item::Words(Word::quiet(language.give_means())), Item::Field(Field { writing: Writing::Search, wide: 640.0, ..Field::new(FIND, "", language.find_agent()) })];
    let mut all: Vec<(String, &Agent)> = data.book.agents.iter().flatten().map(|agent| (agent.called(language), agent)).collect();
    all.sort_by_key(|(name, _)| galaius_ui_core::words::plain(name));
    for (called, agent) in all.into_iter().filter(|(name, agent)| if sought.is_empty() { !agent.trial() } else { finds(sought, &[name]) }) {
        let Some(now) = data.graph.as_ref().and_then(|graph| graph.agent(&agent.id)).map(|agent| held(agent, key)) else { continue };
        if now == Some(Held::Own) {
            items.push(Item::Choice(called, vec![Key::new(language.its_own(), Act::Rest).off(true)]));
            continue;
        }
        let way = |words: &str, to: Option<Slot>| {
            let lit = now == to.map(Held::In);
            let (key, reference) = (key.clone(), prompt.reference());
            let change = amends(&agent.id, move |agent| given(agent, &key, reference.clone(), to).map_err(|_| language.no_room()));
            let act = if lit { Act::Rest } else { Act::send(format!("give|{}", agent.id), move |errand: Errand<Library>| {
                let (reads, change) = (errand.reads.clone(), change.clone());
                Box::pin(async move { saved(&reads, &*change).await.map(|()| After::default()) })
            }) };
            Key::new(words, act).lit(lit)
        };
        items.push(Item::Choice(called, vec![way(language.not_bound(), None), way(language.always(), Some(Slot::Always)), way(language.at_need(), Some(Slot::OnDemand))]));
    }
    Over { title: fill(language.give_title(), name), items, close: back(key), waits: data.graph.is_none() && !on.errors.contains_key("graph"), ..Over::default() }
}

/// It said as public: since when, how many took it, and the way back.
fn shown(one: &Published, prompt: &Prompt, name: &str, mine: bool, language: Language) -> Part<Library> {
    let copies = usize::try_from(one.copies_total).unwrap_or(usize::MAX);
    let facts = format!("{} · {}", fill(language.pr_since(), day(one.published_at.date_naive(), language)), language.counted(copies, language.copied_once(), language.pr_copied()));
    let mut items = vec![Item::Words(Word::quiet(facts))];
    items.extend((one.digest != prompt.digest).then(|| Item::Words(Word::quiet(language.older_text()))));
    if mine {
        let question = Question { title: fill(language.withdraw_ask(), name), words: vec![language.withdraw_means().into()], yes: language.withdraw().into(), no: language.give_up().into(), danger: true };
        let id = one.id.clone();
        let withdraw = Act::ask("withdraw", question, move |errand: Errand<Library>| {
            let gone = errand.reads.shared::<Done>(&["community", "prompts", &id], Body::Delete);
            Box::pin(async move { gone.await.map(|_| After::put(move |data: &mut Library| data.book.tell(language.withdrawn().into()))) })
        });
        items.push(Item::Keys(vec![Key::new(language.withdraw(), withdraw)]));
    }
    Part { icon: Some(IconName::Globe), title: language.is_public().into(), items, ..Part::default() }
}

/// The exact words that become public, shown before he says so.
fn publishing(on: &On<Library>, key: &PromptKey, prompt: &Prompt, name: &str) -> Over<Library> {
    let language = on.language;
    let (title, summary) = (format!("public-title|{}", key.said()), format!("public-for|{}", key.said()));
    let (first_title, first_summary) = (name.chars().take(TITLE).collect::<String>(), prompt.says());
    let of = |field: &String, first: &str| on.fields.get(field).map_or(first, |words| words.trim()).to_owned();
    let sent = Publish { digest: prompt.digest.clone(), title: of(&title, &first_title), summary: of(&summary, &first_summary), tags: Vec::new() };
    let long = sent.title.chars().count() > TITLE;
    let ready = !long && !sent.title.is_empty() && !sent.summary.is_empty();
    let at = key.clone();
    let publish = Act::send("publish", move |errand: Errand<Library>| {
        let body = serde_json::to_value(&sent).unwrap_or_default();
        let (asked, at) = (errand.reads.write::<Done>(&["prompts", &at.namespace, &at.slug, "publish"], Body::Json(body)), at.clone());
        Box::pin(async move {
            let known = |why: &Refusal| match (why.code.as_str(), why.status) {
                ("prompt_conflict", _) => Some(language.reload_first()),
                ("already_published", _) => Some(language.already_there()),
                (_, 403) => Some(language.may_not()),
                _ => None,
            };
            asked.await.map_err(|why| said(why, known))?;
            Ok(After { act: back(&at), ..After::put(move |data: &mut Library| data.book.tell(language.now_public().into())) })
        })
    });
    Over {
        title: fill(language.publish_title(), name),
        items: vec![
            Item::Words(Word::quiet(language.publish_means())),
            Item::Field(Field { first: first_title, problem: if long { fill(language.too_long(), TITLE) } else { String::new() }, wide: 640.0, ..Field::new(title, language.public_title(), "") }),
            Item::Field(Field { first: first_summary, wide: 640.0, ..Field::new(summary, language.public_for(), language.public_gain()) }),
            Item::Head(language.public_words().into()),
            Item::Prose(prompt.body().to_owned()),
        ],
        keys: vec![Key::new(language.give_up(), back(key)), Key::new(language.publish_it(), publish).icon(IconName::Globe).strong().off(!ready)],
        close: back(key),
        waits: false,
    }
}
