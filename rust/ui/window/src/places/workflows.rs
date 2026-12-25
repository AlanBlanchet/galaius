//! His workflows and the ready-made ones: how each stands, put away or brought back. The board one is drawn on is the
//! platform's own page.

use galaius_ui_core::client::{Body, Done};
use galaius_ui_core::flows::{Archive, Flow, Runs, Stands, Template, Used};
use gpui_kit::assets::IconName;
use serde_json::json;

use super::library::{above, parts, Shelf};
use crate::sheet::{done, finds, Act, After, Errand, Face, Field, Item, Key, Line, On, Page, Part, Place, Read, Shape, Tone, Word, Writing};
use crate::view::since;
use crate::words::{fill, Language};

pub const WORKFLOWS: &str = "#workflows";
const FIND: &str = "find-workflow";
const CARD: f32 = 280.0;
/// The runs read to say how each stands.
const RUNS: usize = 100;

galaius_ui_core::words! {
    trait FlowWords {
        the_workflows: "Workflows", "Workflows";
        wf_yours: "Vos workflows", "Your workflows";
        ready_ones: "Modèles officiels", "Official templates";
        find_flow: "Rechercher les workflows", "Search workflows";
        new_flow: "Créer un workflow", "Create a workflow";
        none_yet: "Transformez une idée en workflow : partez d’un modèle officiel, ou reliez vous-même entrées, modèles, agents et résultats.", "Turn an idea into a workflow: start from an official template, or connect inputs, models, agents and results yourself.";
        no_flow_named: "Aucun workflow ne porte ce nom.", "No workflow has this name.";
        put_away: "Archivés", "Archived";
        away_means: "Toujours enregistrés et lançables. Un nom de test range aussi un workflow ici.", "Still saved and runnable. A test name files a workflow here too.";
        put_it_away: "Archiver", "Archive";
        bring_back: "Restaurer", "Restore";
        use_it: "Utiliser", "Use";
        never_ran: "Jamais lancé", "Never run";
        running_now: "En cours", "Running";
        ended_well: "Réussi", "Succeeded";
        ended_badly: "Échoué", "Failed";
        was_stopped: "Arrêté", "Stopped";
        ago: "il y a {}", "{} ago";
        lacks: "Il manque : {}", "Missing: {}";
        opens_board: "Son tableau s’ouvre sur la page web.", "Its board opens on the web page.";
    }
}

#[derive(Default)]
pub struct Workflows {
    flows: Option<Vec<Flow>>,
    archive: Archive,
    runs: Option<Runs>,
    templates: Vec<Template>,
    ready: bool,
}

/// The list; a workflow's own page is its board.
fn list(address: &str) -> bool {
    address == WORKFLOWS || address == READY
}

const READY: &str = "#workflows?tab=templates";

fn stands(on: &On<Workflows>, flow: &Flow) -> Option<Word> {
    let language = on.language;
    let Some(ran) = on.data.runs.as_ref()?.newest(flow) else { return Some(Word::quiet(language.never_ran())) };
    let (tone, words) = match ran.status {
        Stands::Running => (Tone::Asks, language.running_now()),
        Stands::Succeeded => (Tone::Good, language.ended_well()),
        Stands::Failed => (Tone::Bad, language.ended_badly()),
        Stands::Cancelled => (Tone::Quiet, language.was_stopped()),
        Stands::Other => return None,
    };
    Some(Word::of(tone, format!("{words} · {}", fill(language.ago(), since(ran.created_at, on.now, language)))))
}

fn card(on: &On<Workflows>, flow: &Flow, away: bool) -> Item<Workflows> {
    let language = on.language;
    let id = flow.id().to_owned();
    let turn = Act::send(format!("archive|{id}"), move |errand: Errand<Workflows>| {
        done(errand.reads.write::<Done>(&["workflows", &id, "archive"], if away { Body::Delete } else { Body::Put(json!({})) }))
    });
    let (words, icon) = if away { (language.bring_back(), IconName::Undo2) } else { (language.put_it_away(), IconName::Archive) };
    let steps = flow.steps().join(" → ");
    // One filed by its name alone has nothing to undo.
    let keys = if away && !on.data.archive.holds(flow) { Vec::new() } else { vec![Key::new(words, turn).icon(icon).small()] };
    Item::Line(Line { face: Face::Icon(IconName::Workflow), title: flow.name.clone(), words: stands(on, flow).into_iter().chain([Word::quiet(steps)]).collect(), about: language.opens_board().into(), keys, act: Act::web(flow.address()), ..Line::default() })
}

fn template(one: &Template, language: Language) -> Item<Workflows> {
    let (slug, tag) = (one.slug.clone(), language.tag());
    let take = Act::send(format!("use|{slug}"), move |errand: Errand<Workflows>| {
        let copied = errand.reads.send::<Used>(format!("{}?locale={tag}", errand.reads.under(&["workflow-templates", &slug])), Body::Json(json!({ "group_id": null })));
        Box::pin(async move { copied.await.map(|used| After::act(Act::web(used.workflow.address()))) })
    });
    let mut words = vec![Word::quiet(one.summary.clone())];
    words.extend((!one.blocked.is_empty()).then(|| Word::of(Tone::Asks, fill(language.lacks(), one.blocked.join(", ")))));
    Item::Line(Line { face: Face::Icon(IconName::Workflow), title: one.name.clone(), words, keys: vec![Key::new(language.use_it(), take).icon(IconName::Plus)], ..Line::default() })
}

impl Place for Workflows {
    type Data = Self;

    fn draws(address: &str) -> bool {
        list(address)
    }

    fn reads(on: &On<Self>) -> Vec<Read<Self>> {
        let tag = on.language.tag();
        let mut all = vec![
            Read::of("flows", |reads| reads.get(&["workflows"], ""), |data: &mut Self, flows: Vec<Flow>| data.flows = Some(flows)),
            Read::maybe("archive", |reads| reads.get(&["workflow-archive"], ""), |data: &mut Self, archive: Archive| data.archive = archive),
            Read::maybe("templates", move |reads| reads.get(&["workflow-templates"], &format!("?locale={tag}")), |data: &mut Self, templates: Vec<Template>| data.templates = templates),
        ];
        let ids: Vec<_> = on.data.flows.iter().flatten().map(|flow| galaius_ui_core::client::encode(flow.id())).collect();
        if !ids.is_empty() {
            let query = format!("?limit={RUNS}&previews=apart&workflow={}", ids.join(","));
            all.push(Read::of("runs", move |reads| reads.get(&["runs"], &query), |data: &mut Self, runs: Runs| data.runs = Some(runs)));
        }
        all
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let (data, language, sought) = (on.data, on.language, on.field(FIND));
        let mut page = Page { face: Face::Icon(IconName::Workflow), title: language.the_workflows().into(), above: vec![above(language)], ..Page::default() };
        parts(on, &mut page, Shelf::Workflows);
        page.keys.push(Key::new(language.new_flow(), Act::web(WORKFLOWS)).icon(IconName::Plus).strong());
        let ready: Vec<_> = data.templates.iter().filter(|one| one.proven()).collect();
        let on_ready = data.ready || on.address == READY;
        let search = Item::Field(Field { writing: Writing::Search, wide: 640.0, ..Field::new(FIND, "", language.find_flow()) });
        let mut head = Vec::new();
        if !ready.is_empty() {
            let tab = |words: &str, to: bool| Key::new(words, Act::set(move |data: &mut Self| data.ready = to)).lit(on_ready == to);
            head.push(Item::Choice(String::new(), vec![tab(language.wf_yours(), false), tab(language.ready_ones(), true)]));
        }
        head.push(search);
        page.parts.push(Part { items: head, shape: Shape::Plain, ..Part::default() });
        if on_ready && !ready.is_empty() {
            let items: Vec<_> = ready.into_iter().filter(|one| finds(sought, &[&one.name, &one.summary])).map(|one| template(one, language)).collect();
            let hint = if items.is_empty() { language.no_flow_named() } else { "" };
            page.parts.push(Part { items, hint: hint.into(), shape: Shape::Cards(CARD), ..Part::default() });
            return page;
        }
        let away = |flow: &&Flow| data.archive.holds(flow) || flow.trial();
        let all = data.flows.as_deref().unwrap_or_default();
        let named = |flow: &&Flow| finds(sought, &[&[flow.name.as_str()], flow.steps().as_slice()].concat());
        let own: Vec<_> = all.iter().filter(|flow| !away(flow)).filter(named).map(|flow| card(on, flow, false)).collect();
        let hint = if data.flows.is_none() || !own.is_empty() { "" } else if sought.is_empty() { language.none_yet() } else { language.no_flow_named() };
        page.parts.push(Part { items: own, hint: hint.into(), shape: Shape::Cards(CARD), waits: data.flows.is_none() && !on.errors.contains_key("flows"), ..Part::default() });
        let filed: Vec<_> = all.iter().filter(away).filter(named).map(|flow| card(on, flow, true)).collect();
        if !filed.is_empty() {
            page.parts.push(Part { title: language.put_away().into(), count: Some(filed.len()), about: language.away_means().into(), items: filed, first: 3, ..Part::default() });
        }
        page
    }
}
