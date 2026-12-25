//! The organisation on one page: its groups (what each gives, who is in it, its money), its people, who reaches each project,
//! and its keys.

use galaius_ui_core::client::{encode, Body, Done, Error};
use galaius_ui_core::lists::{Named, Project};
use galaius_ui_core::org::{amount, Agent, Budget, Chart, Group, Person, Reach, Usage, FAMILIES};
use galaius_ui_core::platform::Pending;
use galaius_ui_core::teams::MAIN;
use gpui_kit::assets::IconName;
use serde_json::{json, Value};

use super::billing::usd;
use super::page_of;
use super::people::{invites, page_of_person, PEOPLE};
use super::sharing::{self, Shares, Sharing};
use crate::sheet::{finds, Act, After, Errand, Face, Field, Item, Key, Line, Meter, On, Over, Page, Part, Place, Question, Read, Shape, Tone, Word, Writing};
use crate::words::{fill, Language, Words as _};

pub const COMPANY: &str = "#company";

const NAME: &str = "group-name";
const ROLE: &str = "group-role";
const NEW_NAME: &str = "new-group-name";
const NEW_ROLE: &str = "new-group-role";
const FIND: &str = "find-in-organisation";
const CAP: &str = "own-ceiling";

/// The ones offered before he types more.
const OFFERED: usize = 8;
/// The people shown on this page.
const SHOWN: usize = 8;

galaius_ui_core::words! {
    pub trait OrganisationWords {
        rename_it: "Nom et logo", "Name and logo";
        a_company: "Entreprise", "Company";
        a_person: "{} personne", "{} person";
        some_persons: "{} personnes", "{} people";
        a_group_there: "{} groupe", "{} group";
        some_groups: "{} groupes", "{} groups";
        a_project_there: "{} projet", "{} project";
        some_projects: "{} projets", "{} projects";
        add_someone: "Ajouter une personne", "Add a person";
        groups: "Groupes", "Groups";
        how_groups: "Un groupe est un rôle que des personnes tiennent, et ce à quoi il donne accès. Ses permissions vont à chacun de ses membres et de ses sous-groupes. Son responsable ajoute ses membres, crée et gère ses sous-groupes, sans jamais donner plus que ce qu’il a.", "A group is a role people play, and what it gives access to. Its permissions go to every member of it and of its subgroups. Its lead adds its members, creates and runs its subgroups, never giving more than they hold.";
        new_group: "Nouveau groupe", "New group";
        new_subgroup: "Nouveau sous-groupe", "New subgroup";
        whole_company: "Toute l’entreprise", "The whole company";
        a_member: "{} membre", "{} member";
        some_members: "{} membres", "{} members";
        a_permission: "{} permission", "{} permission";
        some_permissions: "{} permissions", "{} permissions";
        every_permission: "toutes les permissions", "every permission";
        led_by: "Resp. {}", "Lead {}";
        for_every_member: "Permissions de tous les membres", "Permissions every member gets";
        for_every_member_about: "Chaque membre de l’entreprise les reçoit, quel que soit son groupe.", "Every member of the company gets them, whatever their group.";
        give: "Donner", "Give";
        by_owners: "Modifiées par les propriétaires de l’entreprise.", "Changed by the company’s owners.";
        none_for_all: "Aucune : chaque permission vient d’un groupe.", "None: every permission comes from a group.";
        not_yours_to_give: "Vous ne l’avez pas : vous ne pouvez pas la donner", "You do not have it: you cannot give it";
        received_from: "reçue de {}", "received from {}";
        received_by_all: "reçue par tout membre de l’entreprise", "received by every member of the company";
        turned_on_here: "activée sur ce groupe", "turned on this group";
        permissions: "Permissions", "Permissions";
        permissions_about: "Ce que ses membres peuvent faire : activées ici, ou reçues des groupes au-dessus. Ses sous-groupes les reçoivent aussi.", "What its members can do: turned on here, or received from the groups above. Its subgroups get them too.";
        by_construction: "Toutes les permissions, par construction.", "Every permission, by construction.";
        no_permission: "Aucune.", "None.";
        set_by: "Réglées par {}.", "Set by {}.";
        family_agents: "Agents", "Agents";
        family_pcs: "PC et données", "PCs and data";
        family_build: "Construire", "Build";
        family_billing: "Facturation", "Billing";
        family_admin: "Administration", "Administration";
        budget_of_all: "Budget mensuel de toute l’organisation", "Monthly budget of the whole company";
        budget_of_all_about: "S’applique à toutes les exécutions de l’entreprise ; chaque groupe, sous-groupe et personne en hérite.", "Applies to every run of the company; every group, subgroup and person inherits it.";
        budget: "Budget mensuel", "Monthly budget";
        budget_about: "S’applique à ce groupe et à ses sous-groupes. Il resserre les plafonds au-dessus, sans jamais les élargir.", "Applies to this group and its subgroups. It narrows the ceilings above, never widens them.";
        here_left: "dépensés ce mois · {} restants", "spent this month · {} left";
        no_ceiling: "dépensés ce mois · aucun plafond ici ni au-dessus", "spent this month · no ceiling here or above";
        own_ceiling: "Plafond propre (USD / mois)", "Own ceiling (USD / month)";
        no_own: "Aucun", "None";
        here_amount_wrong: "Un montant en dollars, ou vide pour aucun.", "An amount in dollars, or blank for none.";
        tighter: "Au-dessus de « {} » ({}) : c’est ce plafond plus bas qui arrête les exécutions.", "Above “{}” ({}): that lower ceiling is the one that stops runs.";
        ceiling_from: "De « {} »", "From “{}”";
        spent_of_cap: "{} sur {}", "{} of {}";
        cap_by: "Fixé par {}, ou par les personnes qui gèrent la facturation.", "Set by {}, or by people who manage billing.";
        people_who_manage: "les personnes qui gèrent les groupes", "people who manage groups";
        group_name: "Nom du groupe", "Group name";
        group_role: "Son rôle, en quelques mots", "Its role, in a few words";
        role_example: "ex. Répond aux clients", "e.g. Answers customers";
        name_example: "ex. Ventes, Support, Facturation", "e.g. Sales, Support, Billing";
        lead_is: "Responsable", "Lead";
        no_lead: "Aucun responsable", "No lead yet";
        lead_does: "Ajoute ses membres, crée et gère ses sous-groupes.", "Adds its members, creates and runs its subgroups.";
        inside: "Fait partie de", "Inside";
        members: "Membres", "Members";
        add_member: "Ajouter un membre", "Add a member";
        all_in_it: "Toute l’entreprise en fait déjà partie.", "Everyone in the company is already in it.";
        members_by: "Son responsable, ou {}, ajoute et retire ses membres.", "Its lead, or {}, adds and removes its members.";
        here_remove: "Retirer", "Remove";
        subgroups: "Sous-groupes", "Subgroups";
        here_agents: "Agents", "Agents";
        agents_about: "Ses membres, et ceux de ses sous-groupes, peuvent les utiliser ; un agent ne fait jamais plus que son responsable.", "Its members, and those of its subgroups, can use them; an agent never does more than its manager can.";
        managed_here: "Géré depuis ce groupe par {}", "Managed from this group by {}";
        given_here: "Donné au groupe et à ses sous-groupes", "Given to the group and its subgroups";
        give_agent: "Donner un agent au groupe", "Give an agent to the group";
        places: "Emplacements partagés", "Shared places";
        places_about: "Partagés avec ce groupe : ses membres les lisent dans Connecteurs.", "Shared with this group: its members read them in Connectors.";
        place_by: "partagé par {}", "shared by {}";
        delete_group: "Supprimer le groupe", "Delete the group";
        delete_group_ask: "Supprimer le groupe « {} » ?", "Delete the group “{}”?";
        delete_group_means: "Ses membres restent dans l’entreprise sans ses permissions ; ses sous-groupes passent dans le groupe au-dessus.", "Its members stay in the company without its permissions; its subgroups join the group above it.";
        here_cancel: "Annuler", "Cancel";
        create_group: "Créer le groupe", "Create the group";
        create_subgroup: "Créer le sous-groupe", "Create the subgroup";
        here_find: "Chercher un nom", "Find a name";
        here_none_found: "Rien à ce nom.", "Nothing by that name.";
        here_type_more: "Tapez un nom pour voir les autres.", "Type a name to see the others.";
        persons: "Personnes", "People";
        all_people: "Toutes les personnes", "All people";
        in_no_group: "Dans aucun groupe", "In no group";
        projects: "Projets", "Projects";
        no_project_yet: "Aucun projet", "No project yet";
        keys_there: "Clés et intégrations", "Keys and integrations";
        model_keys: "Clés de modèles", "Model keys";
        model_keys_about: "Clés des modèles de vos agents.", "Keys your agents’ models run on.";
        integrations: "Intégrations", "Integrations";
        integrations_about: "Les services reliés à cette organisation.", "The services this organisation is connected to.";
        tokens: "Jetons d’accès (scripts)", "Access tokens (scripts)";
        tokens_about: "Les clés avec lesquelles un script agit ici.", "Keys a script signs in with to act here.";
        here_details: "Coordonnées de l’entreprise", "Company details";
        details_about: "SIRET, raison sociale et adresse.", "SIRET, legal name and address.";
        first_groups: "Propriétaires,Administrateurs,Membres,Lecteurs", "Owners,Admins,Members,Viewers";
    }
}

/// The names every organisation's first groups have on the server, in `first_groups`'s order.
const FIRST: [&str; 4] = ["Owners", "Admins", "Members", "Viewers"];

/// A group's name in the reader's language.
pub fn group_name(name: &str, language: Language) -> &str {
    FIRST.iter().position(|first| *first == name).and_then(|at| language.first_groups().split(',').nth(at)).unwrap_or(name)
}

/// A family of rights by its name.
pub fn family(key: &str, language: Language) -> &'static str {
    match key {
        "agents" => language.family_agents(),
        "pcs_data" => language.family_pcs(),
        "build" => language.family_build(),
        "billing" => language.family_billing(),
        _ => language.family_admin(),
    }
}

/// The company's limits, written back whole: only its ceiling is changed here.
type Policy = serde_json::Map<String, Value>;

#[derive(Default)]
pub struct Organisation {
    chart: Option<Chart>,
    usage: Usage,
    policy: Option<Policy>,
    /// The rights the reader holds: the only ones he may give. None: not known yet.
    mine: Option<Vec<String>>,
    projects: Option<Vec<Project>>,
    sharing: Sharing,
    /// The list he chooses from.
    open: Option<&'static str>,
    /// The permissions of the whole company, opened though it gives none.
    giving: bool,
    /// The lead of the group he makes; None: himself.
    lead: Option<String>,
}

impl Shares for Organisation {
    fn sharing(&self) -> &Sharing {
        &self.sharing
    }
    fn sharing_mut(&mut self) -> &mut Sharing {
        &mut self.sharing
    }
}

type One = Organisation;

pub fn page_of_group(id: &str) -> String {
    format!("{COMPANY}?org=g:{}", encode(id))
}

// ---- what a press does ----------------------------------------------------------------------------------------------

/// `body` written at `parts`, the list he chose from closed.
fn sends(key: String, parts: &[&str], body: Body) -> Act<One> {
    let parts: Vec<String> = parts.iter().map(|part| (*part).to_owned()).collect();
    Act::send(key, move |errand: Errand<One>| {
        let asked = errand.reads.write::<Done>(&parts.iter().map(String::as_str).collect::<Vec<_>>(), body.clone());
        Box::pin(async move { asked.await.map(|_| After::put(|data: &mut One| data.open = None).clears(&[FIND])) })
    })
}

fn changes(group: &Group, what: &str, body: Value) -> Act<One> {
    sends(format!("group|{}|{what}", group.id), &["groups", &group.id], Body::Patch(body))
}

/// The list `name` opened, or closed.
fn opens(on: &On<One>, name: &'static str) -> Act<One> {
    let open = on.data.open == Some(name);
    Act::set(move |data: &mut One| data.open = (!open).then_some(name))
}

/// One he may choose: its face, its name, what is said of it, what choosing it does.
type Offer = (Face, String, String, Act<One>);

fn offers(on: &On<One>, offers: Vec<Offer>) -> Vec<Item<One>> {
    let language = on.language;
    let mut items = Vec::new();
    if offers.len() > OFFERED {
        items.push(Item::Field(Field { writing: Writing::Search, ..Field::new(FIND, "", language.here_find()) }));
    }
    let found: Vec<_> = offers.into_iter().filter(|(_, name, words, _)| finds(on.field(FIND), &[name, words])).collect();
    let many = found.len();
    items.extend(found.into_iter().take(OFFERED).map(|(face, title, words, act)| Item::Line(Line { face, title, words: vec![Word::quiet(words)], act, ..Line::default() })));
    items.push(Item::Words(Word::quiet(if many == 0 { language.here_none_found() } else if many > OFFERED { language.here_type_more() } else { "" })));
    items
}

fn person_face(person: &Person) -> Face {
    Face::Person(person.id.clone(), person.called().to_owned())
}

fn agent_face(agent: &Agent, language: Language) -> Face {
    Face::Role(agent.role_key.clone().unwrap_or_else(|| MAIN.to_owned()), agent.called(language).to_owned())
}

// ---- groups ---------------------------------------------------------------------------------------------------------

/// Its lead, its members, its permissions.
fn facts(chart: &Chart, group: &Group, language: Language) -> String {
    let lead = group.manager_account_id.as_deref().and_then(|id| chart.person(id)).map(|lead| fill(language.led_by(), lead.called()));
    let gives = if group.owners() { language.every_permission().to_owned() } else { language.counted(chart.gives(group).len(), language.a_permission(), language.some_permissions()) };
    lead.into_iter().chain([language.counted(group.people.len(), language.a_member(), language.some_members()), gives]).collect::<Vec<_>>().join(" · ")
}

fn groups(on: &On<One>, chart: &Chart, chosen: Option<&Group>) -> Part<One> {
    let language = on.language;
    /// The next ones standing `deep`, each with the ones inside it under it.
    fn level<'a>(deep: usize, left: &mut std::iter::Peekable<impl Iterator<Item = (usize, &'a Group)>>, line: &dyn Fn(&Group) -> Line<One>) -> Vec<Item<One>> {
        let mut items = Vec::new();
        while let Some((_, group)) = left.next_if(|(at, _)| *at == deep) {
            let under = level(deep + 1, left, line);
            items.push(Item::Line(Line { under, ..line(group) }));
        }
        items
    }
    let line = |group: &Group| Line { title: group_name(&group.name, language).to_owned(), words: vec![Word::quiet(facts(chart, group, language))], act: Act::go(page_of_group(&group.id)), lit: chosen.is_some_and(|one| one.id == group.id), ..Line::default() };
    let whole = chart.root().map(|root| {
        let words = [language.counted(chart.people.len(), language.a_member(), language.some_members()), language.counted(root.permissions.len(), language.a_permission(), language.some_permissions())].join(" · ");
        Item::Line(Line { face: Face::Icon(IconName::Building), title: language.whole_company().into(), words: vec![Word::quiet(words)], act: Act::go(COMPANY), lit: chosen.is_none() && !on.narrow, ..Line::default() })
    });
    let listed = level(0, &mut chart.tree().into_iter().peekable(), &line);
    let new = chart.viewer.may_create_groups.then(|| Key::new(language.new_group(), Act::go(format!("{COMPANY}?org=c:new"))).icon(IconName::Plus));
    Part { icon: Some(IconName::Users), title: language.groups().into(), about: language.how_groups().into(), keys: new.into_iter().collect(), items: whole.into_iter().chain(listed).collect(), ..Part::default() }
}

/// What a group gives, right by right: turned on or off here by who may, received from above and said so, or only read.
fn rights(on: &On<One>, chart: &Chart, group: &Group) -> Vec<Item<One>> {
    let language = on.language;
    let received = chart.received(group);
    let from = |key: &str| received.iter().find(|(one, _)| *one == key).map(|(_, from)| if from.root() { language.received_by_all().to_owned() } else { fill(language.received_from(), group_name(&from.name, language)) });
    let mut items = Vec::new();
    for name in FAMILIES {
        let mut lines = Vec::new();
        for right in chart.catalog.iter().filter(|right| right.group == name && right.here()) {
            let (own, from) = (group.permissions.contains(&right.key), from(&right.key));
            if !group.may.rights && !own && from.is_none() {
                continue;
            }
            let holds = on.data.mine.as_ref().map(|mine| mine.contains(&right.key));
            let why = from.clone().unwrap_or_else(|| if !group.may.rights { language.turned_on_here() } else if holds == Some(false) { language.not_yours_to_give() } else { "" }.to_owned());
            let next: Vec<_> = group.permissions.iter().filter(|key| **key != right.key).cloned().chain((!own).then(|| right.key.clone())).collect();
            let act = if from.is_none() && holds == Some(true) { changes(group, &right.key, json!({ "permissions": next })) } else { Act::Rest };
            let keys = if group.may.rights { vec![Key::switch("", own || from.is_some(), act.clone()).off(matches!(act, Act::Rest))] } else { Vec::new() };
            let face = if group.may.rights { Face::None } else { Face::Icon(IconName::Check) };
            lines.push(Item::Line(Line { face, title: right.label(language).into(), words: vec![Word::quiet(why)], about: right.means(language).into(), keys, act, ..Line::default() }));
        }
        if !lines.is_empty() {
            items.push(Item::Head(family(name, language).into()));
            items.append(&mut lines);
        }
    }
    items
}

/// The month's money there, and the ceiling he may set (`save`: with what it becomes; `locked`: whose it is to set).
fn money(on: &On<One>, id: &str, budget: &Budget, save: Option<impl Fn(Option<f64>) -> Act<One>>, locked: String) -> Vec<Item<One>> {
    let language = on.language;
    let own = budget.own.as_ref().map(|own| own.cap_usd);
    let first = own.map(|cap| format!("{cap:.2}")).map(|cap| if language == Language::French { cap.replace('.', ",") } else { cap }).unwrap_or_default();
    let field = format!("{CAP}|{id}");
    let wanted = amount(on.fields.get(&field).map_or(first.as_str(), String::as_str));
    let words = budget.left_usd().map_or_else(|| language.no_ceiling().to_owned(), |left| fill(language.here_left(), usd(left, language)));
    let mut items = vec![Item::Meter(Meter { name: usd(budget.spent_usd, language), part: budget.part().unwrap_or_default(), words, tone: if budget.part() == Some(1.0) { Tone::Bad } else { Tone::Quiet } })];
    match &save {
        Some(save) => {
            let enter = wanted.filter(|cap| *cap != own).map_or(Act::Rest, save);
            let problem = if wanted.is_none() { language.here_amount_wrong().into() } else { String::new() };
            items.push(Item::Field(Field { first, wide: 240.0, problem, enter, leaves: true, ..Field::new(field, language.own_ceiling(), language.no_own()) }));
        }
        None => items.push(Item::Words(Word::quiet(locked))),
    }
    items.extend(budget.tighter().map(|one| Item::Words(Word::of(Tone::Asks, fill(&fill(language.tighter(), group_name(&one.name, language)), usd(one.cap_usd, language))))));
    items.extend(budget.inherited.iter().map(|one| {
        let spent = fill(&fill(language.spent_of_cap(), usd(one.spent_usd, language)), usd(one.cap_usd, language));
        Item::Line(Line { face: Face::Icon(IconName::Building), title: fill(language.ceiling_from(), group_name(&one.name, language)), aside: vec![Word::quiet(spent)], lit: budget.binding() == Some(one), ..Line::default() })
    }));
    items
}

fn company_budget(on: &On<One>, root: &Group) -> Option<Budget> {
    on.data.usage.company(&root.name, on.data.policy.as_ref().and_then(|policy| policy.get("monthly_cost_usd_limit")).and_then(Value::as_f64))
}

fn whole(on: &On<One>, chart: &Chart, root: &Group) -> Vec<Part<One>> {
    let (data, language) = (on.data, on.language);
    let shut = root.may.rights && !data.giving && root.permissions.is_empty();
    let mut items = if shut { Vec::new() } else { rights(on, chart, root) };
    if items.is_empty() && !shut {
        items.push(Item::Words(Word::quiet(language.none_for_all())));
    }
    if !root.may.rights {
        items.insert(0, Item::Words(Word::quiet(language.by_owners())));
    }
    let give = shut.then(|| Key::new(language.give(), Act::set(|data: &mut One| data.giving = true)).icon(IconName::Plus));
    let mut parts = vec![Part { title: language.for_every_member().into(), count: Some(root.permissions.len()), about: language.for_every_member_about().into(), keys: give.into_iter().collect(), items, ..Part::default() }];
    if let Some(budget) = company_budget(on, root) {
        let save = data.policy.clone().filter(|_| root.may.budget).map(|policy| {
            move |cap: Option<f64>| {
                let mut policy = policy.clone();
                policy.insert("monthly_cost_usd_limit".into(), json!(cap));
                sends("company-cap".into(), &["budget"], Body::Put(Value::Object(policy)))
            }
        });
        let items = money(on, "company", &budget, save, fill(language.cap_by(), language.people_who_manage()));
        parts.push(Part { title: language.budget_of_all().into(), about: language.budget_of_all_about().into(), items, ..Part::default() });
    }
    parts
}

/// What it is called, who leads it, what it is in.
fn identity(on: &On<One>, chart: &Chart, group: &Group) -> Part<One> {
    let language = on.language;
    let mut items = Vec::new();
    if group.may.edit {
        let field = |of: &str, label: &str, hint: &str, first: &str, empty: bool, what: &'static str| {
            let name = format!("{of}|{}", group.id);
            let typed = on.fields.get(&name).map_or(first, |typed| typed.trim()).to_owned();
            let enter = if typed != first && (empty || !typed.is_empty()) { changes(group, what, json!({ what: typed })) } else { Act::Rest };
            Item::Field(Field { first: first.to_owned(), enter, leaves: true, ..Field::new(name, label, hint) })
        };
        items.push(field(NAME, language.group_name(), "", &group.name, false, "name"));
        items.push(field(ROLE, language.group_role(), language.role_example(), &group.description, true, "description"));
    } else {
        items.push(Item::Words(Word::quiet(group.description.clone())));
    }
    let lead = group.manager_account_id.as_deref().and_then(|id| chart.person(id));
    let leads = chart.people.iter().filter(|one| Some(&one.id) != group.manager_account_id.as_ref()).map(|one| (person_face(one), one.called().to_owned(), one.email.clone(), changes(group, "lead", json!({ "owner_account_id": one.id, "manager_account_id": one.id })))).collect();
    items.push(chooser(on, "lead", group.may.edit, language.lead_is(), lead.map_or_else(|| language.no_lead().to_owned(), |lead| lead.called().to_owned()), language.lead_does(), lead.map_or(Face::Icon(IconName::UserRound), person_face), leads));
    let inside = |group: Option<&Group>| group.map_or(language.whole_company(), |group| group_name(&group.name, language)).to_owned();
    let parent = group.parent_id.as_deref().and_then(|id| chart.group(id)).filter(|group| !group.root());
    let top = (parent.is_some() && chart.viewer.may_create_groups).then(|| (Face::Icon(IconName::Building), inside(None), String::new(), changes(group, "inside", json!({ "parent_id": null }))));
    let under = chart.tree().into_iter().map(|(_, other)| other).filter(|other| other.may.subgroups && !other.owners() && !chart.under(&group.id, &other.id) && Some(&other.id) != group.parent_id.as_ref());
    let homes = top.into_iter().chain(under.map(|other| (Face::Icon(IconName::Users), inside(Some(other)), facts(chart, other, language), changes(group, "inside", json!({ "parent_id": other.id }))))).collect();
    items.push(chooser(on, "inside", group.may.moves, language.inside(), inside(parent), "", Face::Icon(IconName::Building), homes));
    Part { items, ..Part::default() }
}

/// What is chosen now, opening on what it could be.
#[allow(clippy::too_many_arguments)]
fn chooser(on: &On<One>, name: &'static str, may: bool, title: &str, now: String, about: &str, face: Face, found: Vec<Offer>) -> Item<One> {
    let open = may && on.data.open == Some(name);
    let act = if may && !found.is_empty() { opens(on, name) } else { Act::Rest };
    Item::Line(Line { face, title: title.to_owned(), words: vec![Word::quiet(about)], aside: vec![Word { tone: Tone::Quiet, words: now, framed: may }], act, under: if open { offers(on, found) } else { Vec::new() }, ..Line::default() })
}

fn members(on: &On<One>, chart: &Chart, group: &Group, above: &str) -> Part<One> {
    let language = on.language;
    let is_lead = |person: &Person| Some(&person.id) == group.manager_account_id.as_ref();
    let mut people: Vec<_> = group.people.iter().filter_map(|id| chart.person(id)).collect();
    if let Some(lead) = chart.people.iter().find(|one| is_lead(one)) {
        people.retain(|one| !is_lead(one));
        people.insert(0, lead);
    }
    let alone = group.owners() && group.people.len() == 1;
    let member = |id: &str| ["groups", &group.id, "members", "account", id].map(str::to_owned);
    let mut items: Vec<_> = people
        .iter()
        .map(|one| {
            let removes = (group.may.members && !is_lead(one) && !alone).then(|| Key::new(language.here_remove(), sends(format!("remove|{}", one.id), &member(&one.id).each_ref().map(String::as_str), Body::Delete)).icon(IconName::X).small());
            Item::Line(Line { face: person_face(one), title: one.called().into(), words: vec![Word::quiet(if is_lead(one) { language.lead_is() } else { &one.email })], keys: removes.into_iter().collect(), act: Act::go(page_of_person(&one.id)), ..Line::default() })
        })
        .collect();
    let offered: Vec<Offer> = chart.people.iter().filter(|one| !group.people.contains(&one.id) && !is_lead(one)).map(|one| (person_face(one), one.called().to_owned(), one.email.clone(), sends(format!("add|{}", one.id), &member(&one.id).each_ref().map(String::as_str), Body::Put(json!({}))))).collect();
    let mut keys = Vec::new();
    if !group.may.members {
        items.push(Item::Words(Word::quiet(fill(language.members_by(), above))));
    } else if offered.is_empty() {
        items.push(Item::Words(Word::quiet(language.all_in_it())));
    } else {
        keys.push(Key::new(language.add_member(), opens(on, "member")).icon(IconName::Plus));
        if on.data.open == Some("member") {
            items.push(Item::Head(language.add_member().into()));
            items.extend(offers(on, offered));
        }
    }
    Part { title: language.members().into(), count: Some(people.len()), keys, items, ..Part::default() }
}

fn agents(on: &On<One>, chart: &Chart, group: &Group) -> Option<Part<One>> {
    let language = on.language;
    let line = |agent: &Agent, words: String, takes: Option<Act<One>>| {
        let keys = takes.map(|act| Key::new(language.here_remove(), act).icon(IconName::X).small());
        Item::Line(Line { face: agent_face(agent, language), title: agent.called(language).into(), words: vec![Word::quiet(words)], keys: keys.into_iter().collect(), act: Act::go(format!("#agents/{}", encode(&agent.id))), ..Line::default() })
    };
    let managed = group.agents.iter().filter_map(|id| chart.agent(id)).map(|agent| {
        let by = agent.manager_account_id.as_deref().and_then(|id| chart.person(id)).map(Person::called).unwrap_or_default();
        line(agent, fill(language.managed_here(), by), group.may.remove_agents.contains(&agent.id).then(|| sends(format!("remove|{}", agent.id), &["groups", &group.id, "members", "agent", &agent.id], Body::Delete)))
    });
    let given = group.given.iter().filter(|id| !group.agents.contains(id)).filter_map(|id| chart.agent(id)).map(|agent| line(agent, language.given_here().into(), group.may.give.then(|| sends(format!("remove|{}", agent.id), &["org", "gifts", "node", &group.id, &agent.id], Body::Delete))));
    let mut items: Vec<_> = managed.chain(given).collect();
    let count = items.len();
    let offered: Vec<Offer> = chart.agents.iter().filter(|agent| group.may.give && agent.may.give && !group.given.contains(&agent.id) && !group.agents.contains(&agent.id)).map(|agent| (agent_face(agent, language), agent.called(language).to_owned(), String::new(), sends(format!("give|{}", agent.id), &["org", "gifts", "node", &group.id, &agent.id], Body::Put(json!({}))))).collect();
    if count == 0 && offered.is_empty() {
        return None;
    }
    let keys = if offered.is_empty() { Vec::new() } else { vec![Key::new(language.give_agent(), opens(on, "agent")).icon(IconName::Plus)] };
    if on.data.open == Some("agent") {
        items.push(Item::Head(language.give_agent().into()));
        items.extend(offers(on, offered));
    }
    Some(Part { title: language.here_agents().into(), count: Some(count), about: language.agents_about().into(), keys, items, ..Part::default() })
}

fn one_group(on: &On<One>, chart: &Chart, group: &Group) -> Vec<Part<One>> {
    let (data, language) = (on.data, on.language);
    // Who runs it from above: the nearest lead, else whoever manages groups.
    let above = chart.above(&group.id).into_iter().rev().find_map(|above| above.manager_account_id.as_deref().and_then(|id| chart.person(id))).map_or(language.people_who_manage(), Person::called);
    let mut parts = Vec::new();
    if !group.owners() {
        parts.push(identity(on, chart, group));
    }
    parts.push(members(on, chart, group, above));
    if !group.owners() {
        let inside = chart.inside(Some(&group.id));
        let items = inside.iter().map(|one| Item::Line(Line { face: Face::Icon(IconName::Users), title: group_name(&one.name, language).into(), words: vec![Word::quiet(facts(chart, one, language))], act: Act::go(page_of_group(&one.id)), ..Line::default() })).collect();
        let new = group.may.subgroups.then(|| Key::new(language.new_subgroup(), Act::go(format!("{}&new=1", page_of_group(&group.id)))).icon(IconName::Plus));
        parts.push(Part { title: language.subgroups().into(), count: Some(inside.len()), keys: new.into_iter().collect(), items, ..Part::default() });
    }
    let mut given = if group.owners() { vec![Item::Words(Word::quiet(language.by_construction()))] } else { rights(on, chart, group) };
    if !group.owners() && !group.may.rights {
        given.insert(0, Item::Words(Word::quiet(fill(language.set_by(), above))));
    }
    if given.is_empty() {
        given.push(Item::Words(Word::quiet(language.no_permission())));
    }
    parts.push(Part { title: language.permissions().into(), count: (!group.owners()).then(|| chart.gives(group).len()), about: if group.owners() { String::new() } else { language.permissions_about().into() }, items: given, ..Part::default() });
    parts.extend(agents(on, chart, group));
    let budget = chart.root().and_then(|root| company_budget(on, root)).and_then(|company| data.usage.group(chart, &group.id, &company)).filter(|_| !group.owners());
    if let Some(budget) = budget {
        let id = group.id.clone();
        let save = group.may.budget.then_some(move |cap: Option<f64>| sends(format!("cap|{id}"), &["org", "nodes", &id, "budget"], Body::Put(json!({ "monthly_cap_usd": cap }))));
        parts.push(Part { title: language.budget().into(), about: language.budget_about().into(), items: money(on, &group.id, &budget, save, fill(language.cap_by(), above)), ..Part::default() });
    }
    if !group.owners() && !group.drives.is_empty() {
        let items = group.drives.iter().map(|drive| {
            let icon = if matches!(drive.kind.as_str(), "mailbox" | "gmail") { IconName::Mail } else { IconName::HardDrive };
            let title = if drive.root_name == drive.name { drive.name.clone() } else { format!("{} › {}", drive.name, drive.root_name) };
            let at = if group.people.iter().any(|id| *id == chart.viewer.account_id) { format!("share.{}", drive.share_id) } else { drive.source_id.clone() };
            Item::Line(Line { face: Face::Icon(icon), title, words: vec![Word::quiet(fill(language.place_by(), &drive.shared_by))], act: Act::go(format!("#connectors/{}", encode(&at))), ..Line::default() })
        });
        parts.push(Part { title: language.places().into(), count: Some(group.drives.len()), about: language.places_about().into(), items: items.collect(), ..Part::default() });
    }
    if group.may.delete {
        let name = group_name(&group.name, language);
        let question = Question { title: fill(language.delete_group_ask(), name), words: vec![language.delete_group_means().into()], yes: language.delete_group().into(), no: language.here_cancel().into(), danger: true };
        let (id, next) = (group.id.clone(), group.parent_id.as_deref().and_then(|id| chart.group(id)).filter(|group| !group.root()).map_or_else(|| COMPANY.to_owned(), |parent| page_of_group(&parent.id)));
        let gone = Act::ask("delete-group", question, move |errand: Errand<One>| {
            let (asked, next) = (errand.reads.write::<Done>(&["groups", &id], Body::Delete), next.clone());
            Box::pin(async move { asked.await.map(|_| After::act(Act::go(next))) })
        });
        parts.push(Part { items: vec![Item::Keys(vec![Key::new(language.delete_group(), gone).icon(IconName::Trash).danger()])], shape: Shape::Plain, ..Part::default() });
    }
    parts
}

/// A group to make, inside `parent` or at the top.
fn making(on: &On<One>, chart: &Chart, parent: Option<&Group>) -> Over<One> {
    let (data, language) = (on.data, on.language);
    let me = data.lead.as_deref().unwrap_or(&chart.viewer.account_id);
    let lead = chart.person(me);
    let leads = chart.people.iter().filter(|one| one.id != me).map(|one| {
        let id = one.id.clone();
        (person_face(one), one.called().to_owned(), one.email.clone(), Act::set(move |data: &mut One| (data.lead, data.open) = (Some(id.clone()), None)))
    });
    let (me, inside) = (me.to_owned(), parent.map(|parent| parent.id.clone()));
    let create = Act::send("new-group", move |errand: Errand<One>| -> Pending<Result<After<One>, Error>> {
        let body = json!({ "kind": "department", "name": errand.field(NEW_NAME), "description": errand.field(NEW_ROLE), "parent_id": inside, "owner_account_id": me, "manager_account_id": me, "permissions": [] });
        let asked = errand.reads.write::<Named>(&["groups"], Body::Json(body));
        Box::pin(async move { asked.await.map(|made| After { put: Some(Box::new(|data: &mut One| data.lead = None)), ..After::act(Act::go(page_of_group(&made.id))) }.clears(&[NEW_NAME, NEW_ROLE])) })
    });
    let ready = !on.field(NEW_NAME).is_empty();
    let enter = if ready { create.clone() } else { Act::Rest };
    let items = vec![
        Item::Field(Field { enter: enter.clone(), ..Field::new(NEW_NAME, language.group_name(), language.name_example()) }),
        Item::Field(Field { enter, ..Field::new(NEW_ROLE, language.group_role(), language.role_example()) }),
        chooser(on, "new-lead", true, language.lead_is(), lead.map(|lead| lead.called().to_owned()).unwrap_or_default(), language.lead_does(), lead.map_or(Face::None, person_face), leads.collect()),
    ];
    let close = Act::go(parent.map_or_else(|| COMPANY.to_owned(), |parent| page_of_group(&parent.id)));
    let (title, words) = if parent.is_some() { (language.new_subgroup(), language.create_subgroup()) } else { (language.new_group(), language.create_group()) };
    Over { title: title.into(), items, keys: vec![Key::new(language.here_cancel(), close.clone()), Key::new(words, create).strong().off(!ready)], close, waits: false }
}

// ---- its people, its projects, its keys -----------------------------------------------------------------------------

fn people(on: &On<One>, chart: &Chart) -> Part<One> {
    let language = on.language;
    let line = |one: &Person| {
        let of: Vec<_> = chart.groups.iter().filter(|group| !group.root() && group.people.contains(&one.id)).map(|group| group_name(&group.name, language)).collect();
        let groups = if of.is_empty() { language.in_no_group().to_owned() } else { of.join(" · ") };
        Item::Line(Line { face: person_face(one), title: one.called().into(), words: vec![Word::quiet(groups)], aside: vec![Word::quiet(if one.you { language.you().to_lowercase() } else { String::new() })], act: Act::go(page_of_person(&one.id)), ..Line::default() })
    };
    let all = Key::new(language.all_people(), Act::go(PEOPLE)).icon(IconName::Users);
    Part { icon: Some(IconName::UserRound), title: language.persons().into(), count: Some(chart.people.len()), keys: vec![all], items: chart.people.iter().map(line).collect(), first: SHOWN, ..Part::default() }
}

fn projects(on: &On<One>) -> Part<One> {
    let (data, language) = (on.data, on.language);
    let line = |project: &Project| {
        let access = data.sharing.of.get(&project.id);
        let everyone = access.is_some_and(|access| access.access.audience == "company");
        let marks = access.filter(|access| !everyone && access.people.len() > 1).map(|access| access.people.iter().map(|one| Face::Person(one.account_id.clone(), one.name.clone())).collect()).unwrap_or_default();
        let keys = access.filter(|access| access.access.may.share).map(|_| Key::new(language.persons(), Act::go(format!("{COMPANY}?people={}", encode(&project.id)))).icon(IconName::Users));
        let reach = access.map(|access| sharing::reach(access, language)).unwrap_or_default();
        Item::Line(Line { face: Face::Tile(project.name.clone(), project.colour.clone()), title: project.name.clone(), words: vec![Word::quiet(reach)], marks, keys: keys.into_iter().collect(), act: Act::Project(Named { id: project.id.clone(), name: project.name.clone() }), ..Line::default() })
    };
    let mut items: Vec<_> = data.projects.iter().flatten().map(line).collect();
    if data.projects.as_ref().is_some_and(Vec::is_empty) {
        items.push(Item::Words(Word::quiet(language.no_project_yet())));
    }
    Part { icon: Some(IconName::Folder), title: language.projects().into(), count: data.projects.as_ref().map(Vec::len), items, first: SHOWN, waits: data.projects.is_none() && !on.errors.contains_key("projects"), ..Part::default() }
}

fn keys(language: Language) -> Part<One> {
    let rows = [
        (IconName::Cpu, language.model_keys(), language.model_keys_about(), "models"),
        (IconName::Plug, language.integrations(), language.integrations_about(), "integrations"),
        (IconName::KeyRound, language.tokens(), language.tokens_about(), "keys"),
        (IconName::Building, language.here_details(), language.details_about(), "details"),
    ];
    let items = rows.map(|(icon, title, about, page)| Item::Line(Line { face: Face::Icon(icon), title: title.into(), words: vec![Word::quiet(about)], act: Act::go(format!("{COMPANY}/{page}")), ..Line::default() }));
    Part { icon: Some(IconName::KeyRound), title: language.keys_there().into(), items: items.into(), ..Part::default() }
}

impl Place for Organisation {
    type Data = Self;

    fn draws(address: &str) -> bool {
        page_of(address) == COMPANY
    }

    fn reads(on: &On<Self>) -> Vec<Read<Self>> {
        let me = on.me.to_owned();
        let mut reads = vec![
            Read::of("org", |reads| reads.get(&["org"], ""), |data: &mut Self, chart| data.chart = Some(chart)).every(30),
            Read::maybe("usage", |reads| reads.get(&["org", "usage"], ""), |data: &mut Self, usage| data.usage = usage),
            Read::maybe("policy", |reads| reads.get(&["budget"], ""), |data: &mut Self, policy| data.policy = policy),
            Read::of("projects", |reads| reads.get(&["projects"], ""), |data: &mut Self, projects| data.projects = Some(projects)),
            Read::maybe("mine", move |reads| reads.get(&["members", "account", &me, "access"], ""), |data: &mut Self, mine: Reach| data.mine = Some(mine.held())),
        ];
        let shared = on.said("people");
        for project in on.data.projects.iter().flatten() {
            reads.extend(sharing::reads(&project.id, shared.as_ref() == Some(&project.id)));
        }
        reads
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let (data, language) = (on.data, on.language);
        let page = Page { face: Face::Own(on.workspace.to_owned(), IconName::Building), title: language.organisation().into(), ..Page::default() };
        let Some(chart) = &data.chart else {
            let failed = on.errors.contains_key("org");
            let parts = if failed { vec![projects(on), keys(language)] } else { vec![Part { waits: true, ..Part::default() }] };
            return Page { parts, ..page };
        };
        let said = on.said("org").unwrap_or_default();
        let group = said.strip_prefix("g:").and_then(|id| chart.group(id)).filter(|group| !group.root());
        let of_all = chart.groups.iter().filter(|group| !group.root()).count();
        let mut note = vec![language.a_company().to_owned(), language.counted(chart.people.len(), language.a_person(), language.some_persons()), language.counted(of_all, language.a_group_there(), language.some_groups())];
        note.extend(data.projects.as_ref().map(|projects| language.counted(projects.len(), language.a_project_there(), language.some_projects())));
        let listed = groups(on, chart, group);
        let mut parts = Vec::new();
        let (mut aside, mut chosen, mut above) = (None, None, Vec::new());
        // A phone has one column: the list, or the group he opened.
        if !on.narrow {
            aside = Some(listed);
        } else if group.is_none() {
            parts.push(listed);
        }
        match group {
            Some(group) => {
                if on.narrow {
                    above.push(Key::new(language.organisation(), Act::go(COMPANY)));
                    above.extend(chart.above(&group.id).into_iter().map(|one| Key::new(group_name(&one.name, language), Act::go(page_of_group(&one.id)))));
                }
                chosen = Some(Line { face: Face::Icon(IconName::Users), title: group_name(&group.name, language).into(), words: vec![Word::quiet(facts(chart, group, language))], ..Line::default() });
                parts.extend(one_group(on, chart, group));
            }
            None => {
                parts.extend(chart.root().map(|root| whole(on, chart, root)).into_iter().flatten());
                parts.extend([people(on, chart), projects(on), keys(language)]);
            }
        }
        let over = if said == "c:new" {
            Some(making(on, chart, None))
        } else if let Some(group) = group.filter(|_| on.said("new").is_some()) {
            Some(making(on, chart, Some(group)))
        } else {
            on.said("people").and_then(|id| data.projects.iter().flatten().find(|project| project.id == id)).map(|project| sharing::dialog(on, &project.id, &project.name, Act::go(COMPANY)))
        };
        let page = Page { above, aside, parts, over, ..page };
        // A phone's page is the group's alone.
        if let Some(group) = chosen.take_if(|_| on.narrow) {
            return group.headed(page);
        }
        let mut keys = vec![Key::new(language.rename_it(), Act::go(super::company::DETAILS)).icon(IconName::Pencil).small()];
        keys.extend(chart.viewer.may_manage_members.then(|| Key::new(language.add_someone(), Act::go(invites())).icon(IconName::Plus).strong()));
        Page { title: chart.root().map_or_else(|| language.organisation().to_owned(), |root| root.name.clone()), note: vec![Word::quiet(note.join(" · "))], keys, chosen, ..page }
    }
}
