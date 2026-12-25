//! One run on its own page: what it was asked, how it went step by step, its report, where it ran, what it started and the
//! files it touched.

use std::collections::{HashMap, HashSet};

use chrono::{DateTime, Local, Utc};
use galaius_ui_core::api::{model_name, RunState, RunWhole, StepRead, StepText, WholeStep};
use galaius_ui_core::client::encode;
use galaius_ui_core::runs::{Other, Run, Sort};
use galaius_ui_core::secrets::masked;
use galaius_ui_core::teams::called;
use gpui_kit::assets::IconName;

use super::page_of;
use crate::about::program;
use crate::sheet::{Act, Face, Item, Key, Line, On, Page, Part, Place, Read, Tone, Word};
use crate::view::{day, lasted, state_words};
use crate::words::{fill, Language, Words as _};

const RUN: &str = "#run/";
/// The steps read at once, and the seconds between two reads while it works.
const STEPS: usize = 200;
const AGAIN: u64 = 5;
/// The lines and letters of a text shown before he asks for all of it.
const HEAD: (usize, usize) = (12, 1600);
/// The steps and the files shown before he asks for the rest.
const FIRST: usize = 40;
const FILES: usize = 12;

galaius_ui_core::words! {
    trait Says {
        reading_run: "Lecture de l’exécution…", "Reading the run…";
        not_visible: "Cette exécution n’est pas visible pour vous.", "This run is not visible to you.";
        why_not: "Elle n’existe pas, ou elle appartient à un ordinateur ou un compte que vous ne voyez pas.", "It does not exist, or it belongs to a computer or an account you cannot see.";
        open_it: "Ouvrir la conversation", "Open the conversation";
        started_by: "Lancé par {}", "Started by {}";
        asked: "Ce qu’on lui a demandé", "What it was asked";
        final_report: "Son rapport final", "Its final report";
        steps_done: "Ce qu’il a fait, étape par étape", "What it did, step by step";
        everything: "Tout", "Everything";
        calls: "Appels d’outils", "Tool calls";
        exchanged: "Messages", "Messages";
        errors: "Erreurs", "Errors";
        no_such: "Aucune étape de ce genre dans ce qui est chargé.", "No step of this kind in what is loaded.";
        no_step: "Aucune étape enregistrée pour l’instant.", "No step recorded yet.";
        next_steps: "Afficher les étapes suivantes ({} sur {})", "Show the next steps ({} of {})";
        said_kind: "A dit", "Said";
        final_kind: "Réponse finale", "Final answer";
        received: "A reçu", "Received";
        review: "Revue", "Review";
        error_kind: "Erreur", "Error";
        entry: "Entrée", "Input";
        output_of: "Sortie", "Output";
        not_recorded: "Aucune enregistrée", "None recorded";
        not_yet: "Pas encore de réponse", "No answer yet";
        read_all: "Lire tout", "Read all";
        show_less: "Réduire", "Show less";
        sub_agent: "Ouvrir le sous-agent", "Open the sub-agent";
        where_ran: "Où il a tourné", "Where it ran";
        program_name: "Programme", "Program";
        model_used: "Modèle", "Model";
        thinks: "Réflexion", "Thinking";
        payment: "Paiement", "Payment";
        provider: "Fournisseur", "Provider";
        country: "Pays de la société", "Company country";
        hosting: "Hébergement", "Hosting";
        in_eu: "Dans l’UE", "In the EU";
        out_of_eu: "Hors de l’UE", "Outside the EU";
        level: "Niveau", "Level";
        level_fr: "France · souverain", "France · sovereign";
        level_eu: "Europe · souverain", "Europe · sovereign";
        level_foreign: "Europe, sous droit hors UE", "Europe, under non-EU law";
        level_us: "États-Unis", "United States";
        computer: "Ordinateur", "Computer";
        unknown: "Inconnu", "Unknown";
        sub_agents: "Sous-agents", "Sub-agents";
        asked_nobody: "Il n’a demandé à aucun autre agent.", "It asked no other agent.";
        touched: "Fichiers touchés", "Files touched";
        no_file: "Aucun fichier lu ou modifié.", "No file read or changed.";
        changed: "modifié {}×", "changed {}×";
        read_times: "lu {}×", "read {}×";
    }
}

/// The countries of the companies known: their code, in French, in English.
const COUNTRIES: [(&str, &str, &str); 13] = [
    ("US", "États-Unis", "United States"), ("FR", "France", "France"), ("DE", "Allemagne", "Germany"), ("NL", "Pays-Bas", "Netherlands"), ("GB", "Royaume-Uni", "United Kingdom"),
    ("CN", "Chine", "China"), ("CA", "Canada", "Canada"), ("FI", "Finlande", "Finland"), ("SE", "Suède", "Sweden"), ("CH", "Suisse", "Switzerland"), ("IT", "Italie", "Italy"),
    ("ES", "Espagne", "Spain"), ("IL", "Israël", "Israel"),
];

/// The page of `run`.
pub fn page(run: &str) -> String {
    format!("{RUN}{}", encode(run))
}

/// The run whose page `address` is.
fn run_of(address: &str) -> Option<&str> {
    page_of(address).strip_prefix(RUN).filter(|run| !run.is_empty())
}

/// A text of a run: which run, and its step's number and side (None: what it was asked).
type Text = (String, Option<(usize, bool)>);

#[derive(Default)]
pub struct Runs {
    runs: HashMap<String, Run>,
    /// How many stretches of its steps he asked for after the first.
    more: HashMap<String, usize>,
    /// Its steps read whole.
    steps: HashMap<(String, usize), StepRead>,
    /// The steps he opened, and the texts he asked for whole.
    open: HashSet<(String, usize)>,
    whole: HashSet<Text>,
    sort: Option<Sort>,
}

fn turned<T: Clone + Eq + std::hash::Hash + 'static>(held: fn(&mut Runs) -> &mut HashSet<T>, one: T) -> Act<Runs> {
    Act::set(move |data: &mut Runs| {
        let held = held(data);
        if !held.remove(&one) {
            held.insert(one.clone());
        }
    })
}

/// The first of `words`, and whether something is left out.
fn head(words: &str) -> (String, bool) {
    let lines: Vec<&str> = words.lines().take(HEAD.0).collect();
    let shown: String = lines.join("\n").chars().take(HEAD.1).collect();
    let cut = shown.len() < words.trim_end().len();
    (shown, cut)
}

/// `text` of `on`'s run: its beginning, then the key to all of it. `code`: a program's words.
fn text(on: &On<Runs>, key: Text, text: &StepText, code: bool, items: &mut Vec<Item<Runs>>) {
    let words = masked(&text.text);
    let whole = on.data.whole.contains(&key);
    let (shown, cut) = if whole { (words.clone().into_owned(), false) } else { head(&words) };
    items.push(if code { Item::Code(shown, String::new()) } else { Item::Prose(shown) });
    if cut || whole || text.clipped {
        let going = whole && text.clipped && key.1.is_some_and(|(step, _)| !on.data.steps.contains_key(&(key.0.clone(), step)));
        let words = if going { on.language.reading_run() } else if whole { on.language.show_less() } else { on.language.read_all() };
        items.push(Item::Keys(vec![Key::new(words, turned(|data| &mut data.whole, key)).off(going)]));
    }
}

fn kind(step: &StepRead, language: Language) -> &'static str {
    match step.kind.as_str() {
        "tool" => language.tool(),
        "said" => language.said_kind(),
        "final" => language.final_kind(),
        "sent" => language.received(),
        "check" => language.review(),
        _ => language.error_kind(),
    }
}

fn step(on: &On<Runs>, run: &Run, step: &StepRead) -> Item<Runs> {
    let (language, id) = (on.language, (run.run_id.clone(), step.index));
    let open = on.data.open.contains(&id);
    let failed = step.ok == Some(false) || step.kind == "error";
    // Read whole once he asked for one of its texts.
    let step = on.data.steps.get(&id).map_or(step, |whole| if step.ok.is_some() || whole.ok.is_none() { whole } else { step });
    let said = step.output.as_ref().or(step.input.as_ref());
    let tooled = step.kind == "tool";
    let mut under = Vec::new();
    if open && tooled {
        for (name, held, out) in [(language.entry(), &step.input, false), (language.output_of(), &step.output, true)] {
            under.push(Item::Head(name.into()));
            match held {
                Some(held) => text(on, (id.0.clone(), Some((id.1, out))), held, true, &mut under),
                None => under.push(Item::Words(Word::quiet(if out && step.ok.is_none() { language.not_yet() } else { language.not_recorded() }))),
            }
        }
    } else if let Some(said) = said.filter(|_| !tooled) {
        text(on, (id.0.clone(), Some((id.1, step.output.is_some()))), said, false, &mut under);
    }
    let (icon, tone) = match step.kind.as_str() {
        _ if failed => (IconName::TriangleAlert, Tone::Bad),
        "tool" => (IconName::SquareTerminal, Tone::Quiet),
        "sent" => (IconName::UserRound, Tone::Quiet),
        _ => (IconName::Bot, Tone::Quiet),
    };
    let tool = step.tool.clone().filter(|_| tooled);
    let words = [Word::quiet((step.index + 1).to_string())].into_iter().chain(tool.map(Word::quiet)).chain((failed && tooled).then(|| Word::of(tone, language.failed())));
    Item::Line(Line {
        face: Face::Icon(icon),
        title: if tooled && !step.title.trim().is_empty() { step.title.clone() } else { kind(step, language).into() },
        words: words.collect(),
        keys: step.child_run_id.iter().map(|child| Key::new(language.sub_agent(), Act::go(page(child)))).collect(),
        act: if tooled { turned(|data| &mut data.open, id) } else { Act::Rest },
        lit: open && tooled,
        under,
        ..Line::default()
    })
}

/// Another run, by its agent's name and what it does.
fn other(other: &Other, language: Language) -> Line<Runs> {
    let name = called(&other.name, None, other.role.as_deref(), language);
    let words = [Some(other.title.clone()).filter(|title| *title != name), other.report_line.clone()].into_iter().flatten().filter(|words| !words.trim().is_empty());
    Line {
        face: Face::Role(other.role.clone().unwrap_or_else(|| other.run_id.clone()), name.clone()),
        title: name,
        words: words.map(Word::quiet).collect(),
        aside: vec![Word::of(tone(other.state), state_words(other.state, language))],
        act: Act::go(page(&other.run_id)),
        ..Line::default()
    }
}

fn tone(state: RunState) -> Tone {
    match state {
        RunState::Done => Tone::Good,
        RunState::Waiting => Tone::Asks,
        RunState::Failed | RunState::Lost => Tone::Bad,
        _ => Tone::Quiet,
    }
}

/// `name` and what is known of it.
fn fact(name: &str, value: Option<String>, language: Language) -> Item<Runs> {
    Item::Line(Line { title: name.into(), aside: vec![Word::quiet(value.unwrap_or_else(|| language.unknown().into()))], ..Line::default() })
}

fn facts(run: &Run, language: Language) -> Vec<Item<Runs>> {
    let mut items = Vec::new();
    if let Some(uses) = &run.uses {
        items.push(fact(language.program_name(), Some(program(&uses.provider)), language));
        items.extend(uses.model.as_deref().map(|model| fact(language.model_used(), Some(model_name(model)), language)));
        items.extend(uses.reasoning.as_deref().map(|effort| fact(language.thinks(), Some(crate::about::effort_words(effort, language)), language)));
        let paid = if language == Language::French { &uses.charge_words_fr } else { &uses.charge_words };
        items.extend((!paid.is_empty()).then(|| fact(language.payment(), Some(paid.clone()), language)));
    }
    let from = &run.provenance;
    let hosting = from.hosting.as_deref().map(|place| if place == "eu" { language.in_eu() } else { language.out_of_eu() }.to_owned());
    let level = from.level.as_deref().map(|level| {
        match level {
            "fr" => language.level_fr(),
            "eu" => language.level_eu(),
            "eu_foreign_law" => language.level_foreign(),
            "us" => language.level_us(),
            _ => language.out_of_eu(),
        }
        .to_owned()
    });
    items.push(fact(language.provider(), from.company.clone().or(from.provider.clone()), language));
    let country = from.company_country.as_deref().map(|code| COUNTRIES.iter().find(|(known, ..)| *known == code).map_or(code, |(_, french, english)| if language == Language::French { french } else { english }).to_owned());
    items.push(fact(language.country(), country, language));
    items.push(fact(language.hosting(), hosting, language));
    items.push(fact(language.level(), level, language));
    items.push(fact(language.computer(), run.machine_name.clone(), language));
    items
}

impl Place for Runs {
    type Data = Self;

    fn draws(address: &str) -> bool {
        run_of(address).is_some()
    }

    fn reads(on: &On<Self>) -> Vec<Read<Self>> {
        let Some(id) = run_of(on.address) else { return Vec::new() };
        let live = on.data.runs.get(id).is_none_or(|run| !run.state.ended());
        let last = on.data.more.get(id).copied().unwrap_or_default();
        let mut all: Vec<_> = (0..=last)
            .map(|page| {
                let (run, from) = (id.to_owned(), page * STEPS);
                let read = Read::of(
                    format!("run|{id}|{page}"),
                    move |reads| reads.ask(RunWhole { workspace: reads.workspace().into(), run: run.clone(), from, limit: STEPS }),
                    |data: &mut Self, run: Run| match data.runs.get_mut(&run.run_id) {
                        Some(held) => held.follow(run),
                        None => drop(data.runs.insert(run.run_id.clone(), run)),
                    },
                );
                // Only its end changes while it works.
                if live && page == last { read.every(AGAIN) } else { read }
            })
            .collect();
        for (run, step) in on.data.whole.iter().filter_map(|(run, step)| step.map(|(step, _)| (run, step))).filter(|(run, _)| *run == id) {
            let clipped = on.data.runs.get(run).and_then(|run| run.steps.get(step)).is_some_and(|step| [&step.input, &step.output].into_iter().flatten().any(|text| text.clipped));
            let key = format!("step|{run}|{step}");
            if clipped && !all.iter().any(|read| read.key == key) {
                let (asked, held) = (run.clone(), (run.clone(), step));
                all.push(Read::of(key, move |reads| reads.ask(WholeStep { workspace: reads.workspace().into(), run: asked.clone(), index: step }), move |data: &mut Self, step| drop(data.steps.insert(held.clone(), step))));
            }
        }
        all
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let (language, id) = (on.language, run_of(on.address).unwrap_or_default());
        let mut page = Page { face: Face::Icon(IconName::Bot), title: language.run_page().into(), ..Page::default() };
        let Some(run) = on.data.runs.get(id) else {
            let unseen = on.errors.values().any(|error| matches!(error.status(), Some(403 | 404)));
            let items = if unseen { vec![Item::Words(Word::of(Tone::Asks, language.not_visible())), Item::Words(Word::quiet(language.why_not()))] } else { Vec::new() };
            page.parts.push(Part { waits: on.errors.is_empty(), items, ..Part::default() });
            return page;
        };
        let name = called(&run.name, None, run.role.as_deref(), language);
        let there = run.conversation_id.clone().map(|conversation| Act::Conversation(conversation, run.title.clone()));
        page.above.extend(there.clone().map(|there| Key::new(language.chat(), there)));
        page.above.extend(run.parent.as_ref().map(|parent| Key::new(fill(language.started_by(), called(&parent.name, None, parent.role.as_deref(), language)), Act::go(self::page(&parent.run_id)))));
        page.keys.extend(there.map(|there| Key::new(language.open_it(), there).icon(IconName::MessageCircle).strong()));
        page.face = Face::Role(run.role.clone().unwrap_or_else(|| run.run_id.clone()), name.clone());
        page.note.push(Word::framed(tone(run.state), state_words(run.state, language)));
        page.note.extend((!run.title.trim().is_empty() && run.title != name).then(|| Word::quiet(run.title.clone())));
        page.title = name;
        if let Some(began) = DateTime::<Utc>::from_timestamp(run.started_at as i64, 0) {
            let began = began.with_timezone(&Local);
            page.note.push(Word::quiet(format!("{} {}", day(began.date_naive(), language), began.format("%H:%M"))));
            page.note.extend(run.finished_at.map(|end| Word::quiet(lasted((end - run.started_at).max(0.0) as i64, language))));
        }

        let mut asked = Vec::new();
        text(on, (id.to_owned(), None), &StepText { text: run.task.clone(), clipped: false }, false, &mut asked);
        page.parts.push(Part { title: language.asked().into(), items: asked, ..Part::default() });
        page.parts.extend(run.report.as_ref().filter(|report| !report.trim().is_empty()).map(|report| Part { title: language.final_report().into(), items: vec![Item::Prose(masked(report).into_owned())], ..Part::default() }));

        let sort = on.data.sort.unwrap_or(if on.said("show").as_deref() == Some("tools") { Sort::Tools } else { Sort::All });
        let sorts = Sort::ALL.map(|one| {
            let words = match one {
                Sort::All => language.everything(),
                Sort::Tools => language.calls(),
                Sort::Messages => language.exchanged(),
                Sort::Errors => language.errors(),
            };
            Key::new(format!("{words} · {}", run.steps.iter().filter(|step| one.holds(step)).count()), Act::set(move |data: &mut Self| data.sort = Some(one))).lit(one == sort)
        });
        page.parts.push(Part { title: language.steps_done().into(), count: Some(run.steps_total), items: vec![Item::Choice(String::new(), sorts.into())], shape: crate::sheet::Shape::Plain, ..Part::default() });
        let mut steps: Vec<_> = run.steps.iter().filter(|step| sort.holds(step)).map(|one| step(on, run, one)).collect();
        if steps.is_empty() {
            steps.push(Item::Words(Word::quiet(if run.steps.is_empty() { language.no_step() } else { language.no_such() })));
        }
        page.parts.push(Part { items: steps, first: FIRST, ..Part::default() });
        if run.steps.len() < run.steps_total {
            let (run_id, next) = (run.run_id.clone(), run.steps.len() / STEPS);
            let going = on.data.more.get(id).is_some_and(|more| *more >= next);
            let words = fill(&fill(language.next_steps(), run.steps.len()), run.steps_total);
            let more = Key::new(words, Act::set(move |data: &mut Self| {
                data.more.insert(run_id.clone(), next);
            })).off(going);
            page.parts.push(Part { items: vec![Item::Keys(vec![more])], shape: crate::sheet::Shape::Plain, ..Part::default() });
        }

        page.side.push(Part { title: language.where_ran().into(), items: facts(run, language), ..Part::default() });
        let children: Vec<_> = run.children.iter().map(|one| Item::Line(other(one, language))).collect();
        page.side.push(Part { title: language.sub_agents().into(), count: Some(children.len()), items: if children.is_empty() { vec![Item::Words(Word::quiet(language.asked_nobody()))] } else { children }, first: FILES, ..Part::default() });
        let files: Vec<_> = run
            .touched()
            .into_iter()
            .map(|file| {
                let done = [(file.changes, language.changed()), (file.reads, language.read_times())].into_iter().filter(|(times, _)| *times > 0).map(|(times, words)| Word::quiet(fill(words, times)));
                Item::Line(Line { face: Face::Icon(IconName::File), title: file.path.clone(), aside: done.collect(), ..Line::default() })
            })
            .collect();
        page.side.push(Part { title: language.touched().into(), count: Some(files.len()), items: if files.is_empty() { vec![Item::Words(Word::quiet(language.no_file()))] } else { files }, first: FILES, ..Part::default() });
        page
    }
}

#[cfg(test)]
mod tests {
    use super::{head, page, run_of, HEAD};

    #[test]
    fn a_run_has_its_own_address_and_a_long_text_shows_its_beginning() {
        assert_eq!((run_of(&page("r-1")), run_of("#run/r?show=tools"), run_of("#run/"), run_of("#chat")), (Some("r-1"), Some("r"), None, None));
        let long = "a\n".repeat(HEAD.0 + 1);
        assert_eq!((head("one\ntwo\n"), head(&long).1, head(&"b".repeat(HEAD.1 + 1)).1), (("one\ntwo".into(), false), true, true));
    }
}
