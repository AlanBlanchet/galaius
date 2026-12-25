//! A project's settings: its name, its colour, its folder on each computer, its team, who has it, and its end.

use galaius_ui_core::access::ProjectAccess;
use galaius_ui_core::client::{encode, said_of, Body, Done, Error};
use galaius_ui_core::lists::{Named, Project};
use galaius_ui_core::making::{self, Placement, COLOURS};
use galaius_ui_core::pcs::{names, system_name, Identity};
use galaius_ui_core::teams::Here;
use gpui_kit::assets::IconName;
use serde_json::{json, Value};

use super::sharing::{self, Shares, Sharing};
use super::teams::{logo, sheet_of};
use super::{page_of, CHAT, PROJECTS};
use crate::sheet::{done, Act, After, Errand, Face, Field, Item, Key, Line, On, Page, Part, Place, Question, Read, Tone, Word};
use crate::words::{fill, Language, Words as _};

const NAME: &str = "project-name";

galaius_ui_core::words! {
    trait Says {
        title: "Réglages du projet", "Project settings";
        identity: "Nom et couleur", "Name and colour";
        name: "Nom", "Name";
        name_hint: "ex. Site web", "e.g. Website";
        colour: "Couleur", "Colour";
        colours: "Rouge,Rose,Magenta,Bleu,Sarcelle,Vert", "Red,Pink,Magenta,Blue,Teal,Green";
        no_name: "Donnez un nom au projet.", "Give the project a name.";
        taken: "Vous avez déjà un projet de ce nom.", "You already have a project with this name.";
        repository: "Dépôt : {}", "Repository: {}";
        none_yet: "Aucun pour l’instant", "None yet";
        folders: "Dossiers", "Folders";
        no_pc: "Aucun PC n’est encore relié à votre compte. Reliez-en un dans PC ; il s’affiche ici.", "No PC is connected to your account yet. Connect one in PCs; it shows here.";
        made_first: "Créé au premier lancement sur ce PC", "Made at the first launch on this PC";
        off_line: "hors ligne", "offline";
        never_seen: "pas encore connecté", "not connected yet";
        here_signed_out: "déconnecté", "signed out";
        agents_off: "agents coupés", "agents off";
        no_program: "aucun programme", "no program";
        outdated: "à mettre à jour", "to update";
        turn_on: "Activer les agents", "Turn agents on";
        install: "Installer un programme", "Install a program";
        installing: "Installation…", "Installing…";
        here_sign_in: "Se reconnecter", "Sign in again";
        start_here: "Lancer ici", "Start here";
        starts_here: "les agents démarrent ici", "agents start here";
        remove: "Retirer", "Remove";
        remove_folder: "Retirer {} du projet ?", "Remove {} from the project?";
        nothing_deleted: "Rien n’est effacé sur le PC.", "Nothing is deleted on the PC.";
        nowhere: "Sur aucun de vos PC, ou fermé aux agents", "On none of your PCs, or closed to agents";
        open_pcs: "Ouvrir PC", "Open PCs";
        choose_who: "Choisir qui travaille ici", "Choose who works here";
        so_many_agents: "{} agents", "{} agents";
        here_delete: "Supprimer le projet", "Delete project";
        delete_question: "Supprimer {} ?", "Delete {}?";
        conversations_stay: "Ses conversations restent où elles sont.", "Its conversations stay where they are.";
        yes_delete: "Supprimer", "Delete";
        cancel: "Annuler", "Cancel";
        here_back: "Retour au projet", "Back to the project";
        one_folder: "{} dossier", "{} folder";
        more_folders: "{} dossiers", "{} folders";
        on_pcs: "{} sur {} PC", "{} on {} PCs";
        on_one: "{} sur {} PC", "{} on {} PC";
        only_you: "vous seul", "only you";
        everyone: "toute l’organisation", "the whole organisation";
        so_many_people: "{} personnes", "{} people";
        one_person: "{} personne", "{} person";
        and_invited: "{} + {} invitation", "{} + {} invitation";
        and_more_invited: "{} + {} invitations", "{} + {} invitations";
    }
}

fn named(project: &Project) -> Named {
    Named { id: project.id.clone(), name: project.name.clone() }
}

#[derive(Default)]
pub struct Settings {
    projects: Option<Vec<Project>>,
    placed: Option<Vec<Placement>>,
    identities: Vec<Identity>,
    /// Who works there; None: this server keeps no team.
    here: Option<Here>,
    sharing: Sharing,
    /// The computers a program is being installed on.
    installing: Vec<String>,
}

impl Shares for Settings {
    fn sharing(&self) -> &Sharing {
        &self.sharing
    }

    fn sharing_mut(&mut self) -> &mut Sharing {
        &mut self.sharing
    }
}

/// The settings of `project`.
fn at(project: &str) -> String {
    format!("{CHAT}?project={}&settings=1", encode(project))
}

/// One change of the project, sent as it is made.
fn change(id: &str, key: &str, body: Value) -> Act<Settings> {
    let id = id.to_owned();
    Act::send(key, move |errand: Errand<Settings>| done(errand.reads.write::<Done>(&["projects", &id], Body::Patch(body.clone()))))
}

fn summary(project: &Project, placed: Option<&[Placement]>, access: Option<&ProjectAccess>, language: Language) -> String {
    let folders = placed.map(|placed| making::stand(placed, &project.rules)).filter(|stand| stand.folders > 0).map(|stand| {
        let folders = fill(if stand.folders == 1 { language.one_folder() } else { language.more_folders() }, stand.folders);
        fill(&fill(if stand.pcs == 1 { language.on_one() } else { language.on_pcs() }, folders), stand.pcs)
    });
    let people = access.map(|access| {
        let people = match access.people.len() {
            _ if access.access.audience == "company" => return language.everyone().to_owned(),
            0 | 1 if access.waiting_count == 0 => return language.only_you().to_owned(),
            1 => fill(language.one_person(), 1),
            many => fill(language.so_many_people(), many),
        };
        match access.waiting_count {
            0 => people,
            1 => fill(&fill(language.and_invited(), people), 1),
            many => fill(&fill(language.and_more_invited(), people), many),
        }
    });
    folders.into_iter().chain(people).collect::<Vec<_>>().join(" · ")
}

fn identity(on: &On<Settings>, project: &Project, may: bool) -> Part<Settings> {
    let language = on.language;
    let field = format!("{NAME}|{}", project.id);
    let written = on.fields.get(&field).map_or(project.name.as_str(), |name| name.trim());
    let taken = on.data.projects.iter().flatten().any(|other| other.id != project.id && other.name.trim().to_lowercase() == written.to_lowercase());
    let problem = if written.is_empty() { language.no_name() } else if taken { language.taken() } else { "" };
    let save = if may && problem.is_empty() && written != project.name { change(&project.id, "name", json!({ "name": written })) } else { Act::Rest };
    let colours = COLOURS.iter().zip(language.colours().split(',')).map(|(colour, name)| {
        let lit = project.colour.as_deref() == Some(colour);
        Key::new(name, if lit { Act::Rest } else { change(&project.id, "colour", json!({ "colour": colour })) }).dot(*colour).lit(lit).off(!may)
    });
    let items = vec![
        Item::Field(Field { first: project.name.clone(), problem: problem.into(), enter: save, leaves: true, ..Field::new(field, language.name(), language.name_hint()) }),
        Item::Choice(language.colour().into(), colours.collect()),
        Item::Words(Word::quiet(fill(language.repository(), project.repository.as_deref().unwrap_or(language.none_yet())))),
    ];
    Part { title: language.identity().into(), items, ..Part::default() }
}

/// The last name of a path, in any system's writing.
fn last(path: &str) -> &str {
    path.trim_end_matches(['/', '\\']).rsplit(['/', '\\']).next().unwrap_or(path)
}

fn removal(project: &Project, folder: &str, language: Language) -> Key<Settings> {
    let question = Question { title: fill(language.remove_folder(), last(folder)), words: vec![language.nothing_deleted().into()], yes: language.remove().into(), no: language.cancel().into(), danger: false };
    let (id, body) = (project.id.clone(), json!({ "rules": making::without(&project.rules, folder) }));
    Key::new(language.remove(), Act::ask(format!("remove|{folder}"), question, move |errand: Errand<Settings>| done(errand.reads.write::<Done>(&["projects", &id], Body::Patch(body.clone())))))
}

/// Its program installed on a computer, as its offer says; the line there says how it goes.
fn install(project: &str, pc: &Placement) -> Option<Act<Settings>> {
    let offer = pc.installs()?;
    let (project, machine) = (project.to_owned(), pc.machine_id.clone());
    let body = json!({ "choice": "auto", "repository": offer.repository, "source_id": offer.source_id });
    Some(Act::send(format!("install|{machine}"), move |errand: Errand<Settings>| {
        let (asked, machine) = (errand.reads.write::<Done>(&["projects", &project, "machines", &machine, "create"], Body::Json(body.clone())), machine.clone());
        Box::pin(async move { asked.await.map(|_| After::put(move |data: &mut Settings| data.installing.push(machine))) })
    }))
}

fn computer(on: &On<Settings>, project: &Project, pc: &Placement, name: String, may: bool) -> Line<Settings> {
    let (data, language) = (on.data, on.language);
    let id = pc.machine_id.clone();
    let usable = may && !pc.away() && pc.state != "outdated";
    let going = data.installing.contains(&id);
    let aside = match pc.state.as_str() {
        "offline" if pc.seen == Some(false) => Word::quiet(language.never_seen()),
        "offline" => Word::quiet(language.off_line()),
        "signed_out" => Word::of(Tone::Asks, language.here_signed_out()),
        "agents_off" => Word::of(Tone::Asks, language.agents_off()),
        "no_programs" => Word::of(Tone::Asks, if going { language.installing() } else { language.no_program() }),
        "outdated" => Word::of(Tone::Asks, language.outdated()),
        _ => Word::default(),
    };
    let fix = if !usable {
        None
    } else if let Some(act) = install(&project.id, pc).filter(|_| !going) {
        Some(Key::new(language.install(), act))
    } else if pc.state == "agents_off" {
        let id = id.clone();
        Some(Key::new(language.turn_on(), Act::send(format!("agents|{id}"), move |errand: Errand<Settings>| {
            let (reads, id) = (errand.reads.clone(), id.clone());
            Box::pin(async move { reads.set_agents(&id, |agents| agents.run_agents = true).await.map(|_| After::default()) })
        })))
    } else {
        pc.reconnect.as_ref().map(|_| Key::new(language.here_sign_in(), Act::go(format!("{}?pc={}", super::pcs::PCS, encode(&id)))))
    };
    let held = pc.held();
    let ruled = |folder: &str| making::without(&project.rules, folder).len() != project.rules.len();
    // The one folder of a computer stands on its line; several, each on its own.
    let mut keys: Vec<Key<Settings>> = fix.into_iter().collect();
    let mut under = Vec::new();
    match held.as_slice() {
        [] | [_] => keys.extend(held.first().filter(|folder| may && ruled(folder)).map(|folder| removal(project, folder, language))),
        many => under.extend(many.iter().enumerate().map(|(at, folder)| {
            let mut keys = Vec::new();
            if may && ruled(folder) {
                keys.extend((at > 0).then(|| Key::new(language.start_here(), change(&project.id, &format!("first|{folder}"), json!({ "rules": making::first(&project.rules, folder) })))));
                keys.push(removal(project, folder, language));
            }
            Item::Line(Line { face: Face::Icon(IconName::Folder), title: last(folder).into(), words: vec![Word::quiet(*folder), Word::quiet(if at == 0 { language.starts_here() } else { "" })], keys, ..Line::default() })
        })),
    }
    let words = match held.first() {
        Some(folder) if held.len() == 1 => (*folder).to_owned(),
        Some(_) => String::new(),
        None if pc.away() => String::new(),
        None => if pc.state == "no_folder" { language.made_first().to_owned() } else { pc.reason.clone() },
    };
    let words = [pc.os.as_deref().map(|os| system_name(os).to_owned()).unwrap_or_default(), words].map(Word::quiet);
    Line { face: Face::Icon(IconName::Monitor), title: name, words: words.into(), aside: vec![aside], keys, under, ..Line::default() }
}

fn folders(on: &On<Settings>, project: &Project, may: bool) -> Part<Settings> {
    let (data, language) = (on.data, on.language);
    let part = Part { title: language.folders().into(), ..Part::default() };
    let Some(placed) = &data.placed else { return Part { waits: !on.errors.contains_key("placed"), ..part } };
    let mut called = names(placed.iter().map(|pc| (pc.machine_id.as_str(), pc.name.as_str())), &data.identities);
    let (away, there): (Vec<_>, Vec<_>) = placed.iter().partition(|pc| pc.away());
    let mut items: Vec<Item<Settings>> = there.into_iter().chain(away).map(|pc| Item::Line(computer(on, project, pc, called.remove(&pc.machine_id).unwrap_or_else(|| pc.name.clone()), may))).collect();
    items.extend(making::stand(placed, &project.rules).nowhere.into_iter().map(|folder| {
        let mut keys = vec![Key::new(language.open_pcs(), Act::go(super::pcs::PCS))];
        keys.extend(may.then(|| removal(project, folder, language)));
        Item::Line(Line { face: Face::Icon(IconName::Folder), title: last(folder).into(), words: vec![Word::quiet(folder), Word::quiet(language.nowhere())], keys, ..Line::default() })
    }));
    if items.is_empty() {
        items.push(Item::Words(Word::quiet(language.no_pc())));
    }
    Part { items, ..part }
}

fn team(on: &On<Settings>, project: &Project) -> Option<Part<Settings>> {
    let (here, language) = (on.data.here.as_ref()?, on.language);
    let title = match &here.team {
        Some(team) => team.name.clone(),
        None if here.staffed() => fill(language.so_many_agents(), here.agents.len()),
        None => language.choose_who().into(),
    };
    let marks = here.in_play().into_iter().map(|one| logo(one)).collect();
    Some(Part { title: language.team().into(), items: vec![Item::Line(Line { face: Face::Icon(IconName::Bot), title, marks, act: Act::go(sheet_of(&project.id, None)), ..Line::default() })], ..Part::default() })
}

impl Place for Settings {
    type Data = Self;

    fn draws(address: &str) -> bool {
        page_of(address) == CHAT && said_of(address, "settings").is_some() && said_of(address, "project").is_some()
    }

    fn reads(on: &On<Self>) -> Vec<Read<Self>> {
        let Some(project) = on.said("project") else { return Vec::new() };
        let (placed, here) = (project.clone(), project.clone());
        let going = on.data.placed.iter().flatten().any(|pc| on.data.installing.contains(&pc.machine_id));
        let mut reads = vec![
            Read::of("projects", |reads| reads.get(&["projects"], ""), |data: &mut Self, projects| data.projects = Some(projects)),
            Read::of("placed", move |reads| reads.get(&["projects", &placed, "placements"], ""), |data: &mut Self, placed: Vec<Placement>| {
                // Done, failed (it is offered again) or gone: nothing is awaited there.
                data.installing.retain(|id| placed.iter().any(|pc| pc.machine_id == *id && pc.online && pc.state != "ready" && pc.offer.is_none()));
                data.placed = Some(placed);
            }).every(if going { 2 } else { 20 }),
            Read::maybe("identities", |reads| reads.get(&["machines", "identities"], ""), |data: &mut Self, all| data.identities = all),
            Read::maybe("here", move |reads| reads.get(&["projects", &here, "team"], ""), |data: &mut Self, here| data.here = here),
        ];
        reads.extend(sharing::reads(&project, on.said("people").is_some()));
        reads
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let (data, language) = (on.data, on.language);
        let id = on.said("project").unwrap_or_default();
        let Some(project) = data.projects.iter().flatten().find(|project| project.id == id) else {
            return Page { above: vec![Key::new(language.all_projects(), Act::go(PROJECTS))], title: language.title().into(), parts: vec![Part { waits: data.projects.is_none() && !on.errors.contains_key("projects"), ..Part::default() }], ..Page::default() };
        };
        let access = data.sharing.of.get(&id);
        let may = access.is_none_or(ProjectAccess::may_change);
        let mut parts = vec![identity(on, project, may), folders(on, project, may)];
        parts.extend(team(on, project));
        parts.push(sharing::people(on, &id, format!("{}&people=1", at(&id))));
        let mut keys = Vec::new();
        if may {
            let question = Question { title: fill(language.delete_question(), &project.name), words: vec![language.conversations_stay().into()], yes: language.yes_delete().into(), no: language.cancel().into(), danger: true };
            let gone = id.clone();
            keys.push(Key::new(language.here_delete(), Act::ask("delete", question, move |errand: Errand<Self>| {
                let asked = errand.reads.write::<Done>(&["projects", &gone], Body::Delete);
                Box::pin(async move { asked.await.map(|_| After::act(Act::go(PROJECTS))) as Result<_, Error> })
            })).icon(IconName::Trash).danger());
        }
        keys.push(Key::new(language.here_back(), Act::Project(named(project))));
        parts.push(Part { items: vec![Item::Keys(keys)], shape: crate::sheet::Shape::Plain, ..Part::default() });
        let over = on.said("people").map(|_| sharing::dialog(on, &id, &project.name, Act::go(at(&id))));
        Page {
            above: vec![Key::new(project.name.clone(), Act::Project(named(project)))],
            face: Face::Tile(project.name.clone(), project.colour.clone()),
            title: language.title().into(),
            note: vec![Word::quiet(summary(project, data.placed.as_deref(), access, language))],
            parts,
            over,
            ..Page::default()
        }
    }
}
