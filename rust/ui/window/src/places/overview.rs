//! His Overview, the page his logo opens: what waits on him, a box to ask from, his month in messages and in money, who
//! works for him now, and his workflows.

use std::collections::BTreeMap;

use chrono::{DateTime, Datelike as _, Local, NaiveDate, TimeZone as _, Timelike as _, Utc};
use galaius_ui_core::api::{Conversation, Crew, Whose, Worker};
use galaius_ui_core::billing::Month;
use galaius_ui_core::client::{encode, Error};
use galaius_ui_core::flows::{Archive, Flow};
use galaius_ui_core::home::Tally;
use galaius_ui_core::lists::{All, Listed, Project, Waiting};
use galaius_ui_core::platform::Pending;
use gpui_kit::assets::IconName;

use super::billing::{usd, CREDITS};
use super::workflows::WORKFLOWS;
use super::{page_of, FOR_YOU, OVERVIEW};
use crate::sheet::{Act, After, Chart, Errand, Face, Field, Item, Key, Line, Meter, On, Page, Part, Place, Read, Shape, Tone, Word};
use crate::view::{ago, HisReads};
use crate::words::{fill, Language, Words as _};

const ASK: &str = "ask";
/// The projects his question may go to, before the others.
const ASKED: usize = 6;
const CARD: f32 = 240.0;
/// The agent he talks to, by its role.
const MAIN: &str = "main";

galaius_ui_core::words! {
    trait HomeWords {
        overview: "Vue d’ensemble", "Overview";
        morning: "Bonjour", "Good morning";
        afternoon: "Bonjour", "Good afternoon";
        evening: "Bonsoir", "Good evening";
        ask_hint: "Demandez à Galaius…", "Ask Galaius…";
        ask_in: "Projet", "Project";
        take_there: "Écrire dans ce projet", "Write in this project";
        see: "Voir", "See";
        thing_waits: "{} chose vous attend", "{} thing waits for you";
        things_wait: "{} choses vous attendent", "{} things wait for you";
        none_waits: "Rien ne vous attend.", "Nothing waits for you.";
        activity: "Activité", "Activity";
        sent_this_month: "messages envoyés ce mois", "messages sent this month";
        today: "aujourd’hui", "today";
        nobody_works: "Aucun agent ne travaille en ce moment.", "No agent is working right now.";
        money: "Argent ce mois", "Money this month";
        out_of: "sur {}", "of {}";
        credits: "Crédits", "Credits";
        your_flows: "Vos workflows", "Your workflows";
        no_flow: "Aucun workflow pour l’instant.", "No workflow yet.";
        flow_steps: "{} étapes", "{} steps";
    }
}

#[derive(Default)]
pub struct Overview {
    waits: Option<usize>,
    projects: Vec<Project>,
    /// The project he chose for his question.
    asks: Option<String>,
    tally: Option<Tally>,
    /// Each at work, by its run; None: a conversation's own.
    agents: BTreeMap<String, Option<Worker>>,
    /// The conversations whose own agent works.
    told: BTreeMap<String, Conversation>,
    month: Option<Month>,
    flows: Option<Vec<Flow>>,
    archive: Archive,
}

/// One at work: its conversation, and the agent in it (None: the conversation's own).
struct AtWork<'a> {
    run: &'a str,
    conversation: &'a str,
    agent: Option<&'a Worker>,
}

impl Overview {
    /// A conversation's own agent, by what its computer calls it: no agent's page names it.
    fn own(run: &str) -> bool {
        run.starts_with("session:")
    }

    /// Whom his question goes to: the project he chose, else the one that moved last.
    fn asked(&self) -> Option<&Project> {
        self.projects.iter().find(|project| Some(&project.id) == self.asks.as_ref()).or_else(|| self.projects.iter().max_by_key(|project| project.last_activity_at))
    }

    /// The agents at work: his conversations' own first, then the ones that began first.
    fn at_work(&self) -> Vec<AtWork<'_>> {
        let Some(tally) = &self.tally else { return Vec::new() };
        let mut rows: Vec<_> = tally.working().into_iter().filter_map(|(run, conversation)| {
            let agent = if Self::own(run) { None } else { self.agents.get(run)?.as_ref() };
            Some(AtWork { run, conversation, agent })
        }).collect();
        rows.sort_by(|a, b| {
            let began = |row: &AtWork| row.agent.map_or(0.0, |agent| agent.started_at.unwrap_or_default());
            a.agent.is_some().cmp(&b.agent.is_some()).then(began(a).total_cmp(&began(b)))
        });
        rows
    }
}

/// The day his month began.
fn first_day(now: DateTime<Utc>) -> NaiveDate {
    let today = now.with_timezone(&Local).date_naive();
    today.with_day(1).unwrap_or(today)
}

fn greeting(on: &On<Overview>) -> String {
    let language = on.language;
    let hello = match on.now.with_timezone(&Local).hour() {
        5..=11 => language.morning(),
        12..=17 => language.afternoon(),
        _ => language.evening(),
    };
    match on.called.split_whitespace().next() {
        Some(first) => format!("{hello}, {first}."),
        None => format!("{hello}."),
    }
}

/// His question, and the project it goes to: his words wait there in the box he writes in.
fn ask(on: &On<Overview>) -> Option<Part<Overview>> {
    let language = on.language;
    let chosen = on.data.asked()?;
    // Once taken there, his words are no longer here.
    let there = || {
        let project = encode(&chosen.id);
        Act::send(ASK, move |errand: Errand<Overview>| {
            let words = errand.field(ASK);
            let say = if words.is_empty() { String::new() } else { format!("&say={}", encode(&words)) };
            let after = After::act(Act::go(format!("#chat?project={project}{say}"))).clears(&[ASK]);
            Box::pin(async move { Ok(after) })
        })
    };
    let mut shown: Vec<_> = on.data.projects.iter().take(ASKED).collect();
    if !shown.iter().any(|project| project.id == chosen.id) {
        shown.pop();
        shown.push(chosen);
    }
    let keys = shown.into_iter().map(|project| {
        let id = project.id.clone();
        Key::new(&project.name, Act::set(move |data: &mut Overview| data.asks = Some(id.clone()))).lit(project.id == chosen.id)
    });
    let field = Item::Field(Field { wide: 640.0, enter: there(), ..Field::new(ASK, "", language.ask_hint()) });
    Some(Part { items: vec![field, Item::Choice(language.ask_in().into(), keys.collect()), Item::Keys(vec![Key::new(language.take_there(), there()).icon(IconName::MessageSquare).strong()])], shape: Shape::Plain, ..Part::default() })
}

fn activity(on: &On<Overview>) -> Part<Overview> {
    let language = on.language;
    let part = Part { title: language.activity().into(), ..Part::default() };
    let Some(tally) = &on.data.tally else { return Part { waits: !on.errors.contains_key("tally"), ..part } };
    let days = tally.days(first_day(on.now), on.now.with_timezone(&Local).date_naive(), &Local);
    let months: Vec<_> = language.months().split(' ').collect();
    let named = |day: NaiveDate| format!("{} {}", day.day(), months.get(day.month0() as usize).copied().unwrap_or_default());
    let first = days.first().map(|(day, _)| named(*day)).unwrap_or_default();
    let all = days.iter().map(|(_, many)| many).sum();
    let points = days.into_iter().map(|(day, many)| (named(day), many as f64)).collect();
    Part { count: Some(all), hint: language.sent_this_month().into(), items: vec![Item::Chart(Chart { points, from: first, to: language.today().into() })], ..part }
}

fn at_work(on: &On<Overview>) -> Part<Overview> {
    let (data, language) = (on.data, on.language);
    let part = Part { title: language.at_work().into(), ..Part::default() };
    let Some(tally) = &data.tally else { return Part { waits: !on.errors.contains_key("tally"), ..part } };
    let many = tally.working().len();
    let rows: Vec<_> = data.at_work().into_iter().map(|row| {
        let title = data.told.get(row.conversation).map(|told| told.title.clone()).unwrap_or_default();
        let (face, name, does, at) = match row.agent {
            Some(agent) => (Face::Role(agent.role.clone().unwrap_or_else(|| agent.name.clone()), agent.called()), agent.called(), agent.does().to_owned(), agent.last_at),
            None => (Face::Role(MAIN.into(), "Galaius".into()), "Galaius".to_owned(), title, data.told.get(row.conversation).map(|told| told.updated_at.timestamp() as f64)),
        };
        let aside = at.and_then(|at| Utc.timestamp_opt(at as i64, 0).single()).map(|at| Word::quiet(ago(at, on.now, language)));
        Item::Line(Line { face, title: name.clone(), words: vec![Word::quiet(does)], aside: aside.into_iter().collect(), act: Act::Conversation(if row.agent.is_some() { row.run } else { row.conversation }.to_owned(), name), ..Line::default() })
    }).collect();
    let named = rows.len();
    Part { count: Some(many), waits: named < many, hint: if many == 0 { language.nobody_works().into() } else { String::new() }, items: rows, first: 8, ..part }
}

fn money(on: &On<Overview>) -> Part<Overview> {
    let language = on.language;
    let part = Part { title: language.money().into(), keys: vec![Key::new(language.credits(), Act::go(CREDITS))], ..Part::default() };
    let Some(month) = &on.data.month else { return Part { waits: !on.errors.contains_key("month"), ..part } };
    let spent = if month.cap_usd > 0.0 { (month.spent_usd / month.cap_usd) as f32 } else { 0.0 };
    let of = if month.cap_usd > 0.0 { fill(language.out_of(), usd(month.cap_usd, language)) } else { String::new() };
    Part { items: vec![Item::Meter(Meter { name: usd(month.spent_usd, language), part: spent, words: of, tone: if spent >= 1.0 { Tone::Bad } else { Tone::Quiet } })], ..part }
}

fn flows(on: &On<Overview>) -> Part<Overview> {
    let (data, language) = (on.data, on.language);
    let part = Part { title: language.your_flows().into(), keys: vec![Key::new(language.see(), Act::go(WORKFLOWS))], shape: Shape::Cards(CARD), ..Part::default() };
    let Some(flows) = &data.flows else { return Part { waits: !on.errors.contains_key("flows"), ..part } };
    let items: Vec<_> = flows.iter().filter(|flow| !flow.trial() && !data.archive.holds(flow)).map(|flow| {
        let steps = language.counted(flow.steps().len(), language.one_step(), language.flow_steps());
        Item::Line(Line { face: Face::Icon(IconName::Workflow), title: flow.name.clone(), words: vec![Word::quiet(steps)], act: Act::web(flow.address()), ..Line::default() })
    }).collect();
    Part { count: Some(items.len()), hint: if items.is_empty() { language.no_flow().into() } else { String::new() }, items, first: 6, ..part }
}

impl Place for Overview {
    type Data = Self;

    fn draws(address: &str) -> bool {
        page_of(address) == OVERVIEW
    }

    fn reads(on: &On<Self>) -> Vec<Read<Self>> {
        let since = Local.from_local_datetime(&first_day(on.now).and_time(Default::default())).earliest().map_or(on.now, |at| at.with_timezone(&Utc)).format("%Y-%m-%dT%H:%M:%SZ");
        let query = format!("?since={}", encode(&since.to_string()));
        let mut all = vec![
            Read::of("for-you", |reads| reads.ask(All::<Waiting>::of(reads.workspace())), |data: &mut Self, page| data.waits = Some(Vec::<Waiting>::from(page).iter().filter(|row| row.waits()).count())).every(30),
            Read::of("projects", |reads| reads.ask(All::<Project>::of(reads.workspace())), |data: &mut Self, page| data.projects = page.into()),
            Read::of("tally", move |reads| reads.get(&["project-conversations", "tally"], &query), |data: &mut Self, tally| data.tally = Some(tally)).every(20),
            Read::of("month", |reads| reads.get(&["billing", "month"], ""), |data: &mut Self, month| data.month = Some(month)).every(60),
            Read::of("flows", |reads| reads.get(&["workflows"], ""), |data: &mut Self, flows| data.flows = Some(flows)),
            Read::maybe("archive", |reads| reads.get(&["workflow-archive"], ""), |data: &mut Self, archive| data.archive = archive),
        ];
        let Some(tally) = &on.data.tally else { return all };
        // Who they are: each as the server keeps it.
        for (run, conversation) in tally.working() {
            if !Self::own(run) {
                let (asked, held) = (run.to_owned(), run.to_owned());
                let ask = move |reads: HisReads| -> Pending<Result<Option<Worker>, Error>> {
                    let (crew, run) = (reads.ask(Crew { workspace: reads.workspace().to_owned(), run: asked.clone() }), asked.clone());
                    Box::pin(async move { crew.await.map(|crew| crew.into_iter().find(|worker| worker.run_id == run)).or_else(|error| if error.status() == Some(404) { Ok(None) } else { Err(error) }) })
                };
                all.push(Read::of(format!("agent|{run}"), ask, move |data: &mut Self, agent| { data.agents.insert(held.clone(), agent); }).every(30));
            }
            if Self::own(run) || on.data.agents.get(run).is_some_and(Option::is_none) {
                let (asked, held) = (conversation.to_owned(), conversation.to_owned());
                all.push(Read::of(format!("told|{conversation}"), move |reads| reads.ask(Whose { workspace: reads.workspace().to_owned(), run: asked.clone() }), move |data: &mut Self, told| { data.told.insert(held.clone(), told); }));
            }
        }
        all
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let language: Language = on.language;
        let waits = match on.data.waits {
            None => Part { waits: !on.errors.contains_key("for-you"), ..Part::default() },
            Some(many) => {
                let words = if many == 0 { language.none_waits().to_owned() } else { language.counted(many, language.thing_waits(), language.things_wait()) };
                Part { items: vec![Item::Line(Line { face: Face::Icon(IconName::Inbox), title: words, keys: vec![Key::new(language.see(), Act::go(FOR_YOU))], act: Act::go(FOR_YOU), ..Line::default() })], ..Part::default() }
            }
        };
        let parts = ask(on).into_iter().chain([waits, activity(on), flows(on)]).collect();
        Page { face: Face::Icon(IconName::House), title: language.overview().into(), note: vec![Word::quiet(greeting(on))], parts, side: vec![at_work(on), money(on)], ..Page::default() }
    }
}
