//! Everyone in the organisation: what each may do, changed as one and applied once its effect is known, and who is asked in.

use std::cell::Cell;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::rc::Rc;
use std::time::Duration;

use galaius_ui_core::access::{email, Mail, Right};
use galaius_ui_core::client::{encode, Body, Done, Error, Plain};
use galaius_ui_core::members::{Change, Direct, Effect, Invitations, Invited, Member, Members, Standing, State, PRESETS};
use galaius_ui_core::org::{Chart, Permission, Seat, FAMILIES};
use galaius_ui_core::pcs::names;
use galaius_ui_core::platform::Pending;
use gpui_kit::assets::IconName;
use serde_json::{json, to_value};

use super::organisation::{family, group_name, COMPANY};
use super::page_of;
use super::sharing::{held, mail_words, right_word};
use crate::sheet::{done, Act, After, Errand, Face, Field, Item, Key, Line, On, Page, Part, Place, Question, Read, Tone, Word};
use crate::view::{ago, day, HisReads};
use crate::words::{fill, Language, Words as _};

pub const PEOPLE: &str = "#company/people";

const NAME: &str = "invited-name";
const EMAIL: &str = "invited-email";
/// The time he has to take a cancel back: the server has no way to.
const UNDO: Duration = Duration::from_secs(5);
/// His ticks rest this long before their effect is asked.
const PAUSE: Duration = Duration::from_millis(400);

galaius_ui_core::words! {
    trait Says {
        title: "Personnes", "People";
        about: "Qui est ici et ce que chacun peut faire.", "Who is here and what each person may do.";
        one_person_here: "{} personne", "{} person";
        many_here: "{} personnes", "{} people";
        add_here: "Ajouter une personne", "Add a person";
        by_password: "Mot de passe", "Password";
        other_way: "Autre", "Other";
        owner_all: "Propriétaire · tous les droits", "Owner · every right";
        custom: "Sur mesure · {} droits", "Custom · {} rights";
        no_rights: "Aucun droit", "No rights";
        presets: "Administrateur,Membre,Lecteur", "Administrator,Member,Viewer";
        what_presets: "Ce que donne chaque modèle", "What each preset gives";
        here_seen: "vu {}", "seen {}";
        never_in: "jamais connecté", "never signed in";
        one_change: "{} changement non appliqué", "{} change not applied";
        many_changes: "{} changements non appliqués", "{} changes not applied";
        invitations: "Invitations", "Invitations";
        invited_by: "par {}", "by {}";
        saved_on: "Enregistrée le {}", "Saved on {}";
        sent_on: "Envoyée le {}", "Sent on {}";
        sent_again: "Renvoyée le {}", "Sent again on {}";
        opened_on: "Ouverte le {}", "Opened on {}";
        accepted_on: "Acceptée le {}", "Accepted on {}";
        expired_on: "Expirée le {}", "Expired on {}";
        cancelled: "Annulée", "Cancelled";
        mail_held: "e-mail retenu par la limite d’envoi · envoyez-lui le lien", "email held by the sending limit · send them the link";
        copy_invite: "Copier le lien d’invitation", "Copy the invitation link";
        send_again: "Renvoyer", "Send again";
        again_at: "Renvoi possible à {}", "Can be sent again at {}";
        no_more: "Plus de renvoi possible", "No more sends";
        here_cancel_it: "Annuler", "Cancel";
        undo_cancel: "Annuler l’annulation", "Undo cancel";
        so_many_cancelled: "{} annulées · afficher", "{} cancelled · show";
        one_by_one: "Droits donnés un par un · {}", "Rights given one by one · {}";
        into_groups: "Ranger dans les groupes", "Move into groups";
        into_groups_ask: "Mettre chacun dans ses groupes ?", "Put each one in their groups?";
        into_groups_means: "Chacun rejoint les groupes qui donnent déjà ses droits ; personne ne gagne ni ne perd un droit. Une copie des données est gardée avant.", "Each one joins the groups that already give their rights; nobody gains or loses a right. A copy of the data is kept first.";
        also_keeps: "garde aussi : {}", "also keeps: {}";
        rights: "Droits", "Rights";
        own_fixed: "Vos propres droits se changent par une autre personne qui gère les membres.", "Your own rights are changed by another person who manages members.";
        here_not_yours: "Vous ne pouvez pas changer les droits de cette personne.", "You cannot change this person’s rights.";
        through: "par {}", "through {}";
        inherited: "hérité", "inherited";
        taken_though: "retiré à cette personne ({} le donne)", "taken from this person ({} gives it)";
        taken: "retiré à cette personne", "taken from this person";
        given_wait: "donné · à appliquer", "given · to apply";
        taken_wait: "retiré · à appliquer", "taken away · to apply";
        changed_wait: "modifié · à appliquer", "changed · to apply";
        yes: "Oui", "Yes";
        no: "Non", "No";
        agents_each: "Agents, un par un", "Agents, one by one";
        agents_each_about: "« Voir les agents » ouvre les agents partagés avec toute l’organisation. Un agent privé se donne ici.", "“See agents” opens the agents shared with the whole organisation. A private agent is given here.";
        run_it: "Lancer", "Run";
        nothing_given: "Aucun", "None";
        not_shared: "non partagé", "not shared";
        through_org: "par l’organisation", "through the organisation";
        right_missing: "un droit manque", "a right is missing";
        here_given: "donné ici", "given here";
        pcs: "PC", "PCs";
        their_pc: "son PC", "their PC";
        pc_of: "PC de {}", "{}’s PC";
        can_use: "Peut l’utiliser", "Can use";
        is_theirs: "Propriétaire", "Owner";
        no_pc_here: "Aucun PC que vous voyez dans cette organisation.", "No PC you can see in this organisation.";
        here_projects: "Projets", "Projects";
        no_project_here: "Aucun projet que vous voyez dans cette organisation.", "No project you can see in this organisation.";
        effect: "Si vous appliquez", "If you apply";
        no_change: "Aucun changement en attente", "No change waiting";
        nothing_before: "Changez un droit : son effet s’affiche ici, et rien n’est appliqué avant « Appliquer ».", "Change a right: its effect shows here, and nothing is applied before “Apply”.";
        agents_there: "Agents", "Agents";
        working_out: "Calcul de l’effet…", "Working out the effect…";
        effect_unknown: "L’effet n’a pas pu être calculé.", "The effect could not be worked out.";
        gains: "{} gagne", "{} gains";
        loses: "{} perd", "{} loses";
        said_of_it: "{} : {}", "{}: {}";
        nothing_moves: "Rien ne change pour ce que cette personne atteint.", "Nothing changes for what this person can reach.";
        refused_all: "Refusé : rien ne sera appliqué tant que ceci reste", "Refused: nothing will be applied while these stay";
        before_apply: "Avant d’appliquer", "Before you apply";
        apply: "Appliquer", "Apply";
        discard: "Tout annuler", "Discard all";
        take_out: "Retirer", "Remove";
        take_out_ask: "Retirer {} de l’organisation ?", "Remove {} from the organisation?";
        take_out_yes: "Retirer {}", "Remove {}";
        ends_access: "Ce qui s’arrête : son accès à Galaius (déconnexion partout tout de suite, puis connexion refusée tant que vous ne l’invitez pas à nouveau) ; les clés API créées par cette personne ; les liens de ses PC, et les PC prêtés à cette personne ou par elle ; ses exécutions en cours ici et ses déclencheurs ; les invitations envoyées par cette personne.", "What ends: their access to Galaius (signed out everywhere at once, and refused at sign-in until you invite them again); the API keys they created; their PCs’ links, and the PCs lent to or by them; their runs in progress here, and their triggers; the invitations they sent.";
        ends_here: "Ce qui s’arrête, dans cette organisation seulement : ses sessions ici (déconnexion tout de suite) ; les clés API créées ici par cette personne ; les liens de ses PC ici, et les PC prêtés à cette personne ou par elle ; ses exécutions en cours ici et ses déclencheurs ; les invitations envoyées par cette personne.", "What ends, in this organisation only: their sessions here (signed out at once); the API keys they created here; their PCs’ links here, and the PCs lent to or by them; their runs in progress here, and their triggers; the invitations they sent.";
        kept_elsewhere: "Ce que {} garde dans d’autres espaces n’est pas supprimé, mais ne s’ouvre plus pour cette personne.", "What {} keeps in other workspaces is not deleted, but they can no longer open it.";
        same_elsewhere: "Les autres espaces de {} ne changent pas.", "{}’s other workspaces do not change.";
        here_keep: "Annuler", "Cancel";
        their_name: "Nom", "Name";
        their_name_hint: "Prénom et nom", "First and last name";
        their_email: "E-mail", "Email";
        email_hint: "prenom@entreprise.fr", "name@company.com";
        not_email: "Ce n’est pas une adresse e-mail.", "This is not an email address.";
        in_group: "Groupe", "Group";
        beyond: "Donne des droits que vous n’avez pas : {}", "Gives rights you do not hold: {}";
        will_get: "Cette personne recevra", "They will get";
        joins: "Un compte existant rejoint tout de suite avec ces droits. Toute autre personne reçoit un e-mail avec un lien.", "An existing account joins at once with these rights. Anyone else gets an email with a link.";
        send_it: "Envoyer l’invitation", "Send the invitation";
        lent_by_you: "prêté par vous", "lent by you";
        reads_your_account: "Un agent lancé sur votre PC y tourne avec votre compte : la personne à qui vous le prêtez peut lire ce que votre compte lit sur ce PC.", "An agent started on your PC runs as your account there: whoever you lend it to can read what your account reads on it.";
        no_such: "Cette personne n’est pas ici.", "This person is not here.";
        organisation_is: "Organisation", "Organisation";
    }
}

/// What he gives someone he asks in.
#[derive(Default)]
struct Invite {
    /// The group they sit in; None: the usual one.
    group: Option<String>,
    pcs: BTreeSet<String>,
    projects: BTreeMap<String, &'static str>,
    agents: BTreeMap<String, &'static str>,
}

#[derive(Default)]
pub struct People {
    members: Option<Members>,
    invited: Option<Invitations>,
    chart: Option<Chart>,
    direct: Direct,
    /// What he changes of each, until he applies it.
    drafts: HashMap<String, Change>,
    /// What a change would do, by what it was asked for.
    effect: Option<(String, Effect)>,
    /// The row whose level he changes.
    open: Option<String>,
    /// The invitations cancelled here: sent only while it still says so.
    ending: HashMap<String, Rc<Cell<bool>>>,
    every_cancelled: bool,
    invite: Invite,
}

pub fn page_of_person(id: &str) -> String {
    format!("{PEOPLE}?person={}", encode(id))
}

pub fn invites() -> String {
    format!("{PEOPLE}?invite")
}

// ---- who they are ---------------------------------------------------------------------------------------------------

fn preset_word(name: &str, language: Language) -> &'static str {
    PRESETS.iter().position(|preset| *preset == name).and_then(|at| language.presets().split(',').nth(at)).unwrap_or_default()
}

fn stands(standing: Standing, language: Language) -> String {
    match standing {
        Standing::Owner => language.owner_all().into(),
        Standing::Preset(name) => preset_word(name, language).into(),
        Standing::Custom(many) => fill(language.custom(), many),
        Standing::Nothing => language.no_rights().into(),
        Standing::Unsaid => String::new(),
    }
}

/// Their address, how they sign in, when they were last here.
fn about(on: &On<People>, person: &Member) -> Vec<Word> {
    let language = on.language;
    let way = match person.sign_in.as_str() {
        "google" => "Google",
        "agent" => language.agent(),
        "other" => language.other_way(),
        _ => language.by_password(),
    };
    let seen = match person.last_seen_at {
        Some(at) => {
            let minutes = (on.now - at).num_minutes();
            fill(language.here_seen(), if (1..60).contains(&minutes) { fill(language.minutes_ago(), minutes) } else { ago(at, on.now, language) })
        }
        None if person.rights.is_empty() => String::new(),
        None => language.never_in().into(),
    };
    let email = if person.called() == person.email { "" } else { &person.email };
    [email, way, if person.you { language.you() } else { "" }, &seen].map(Word::quiet).into()
}

fn face(person: &Member) -> Face {
    Face::Person(person.account_id.clone(), person.called().to_owned())
}

fn list(on: &On<People>, members: &Members, chosen: Option<&Member>) -> Part<People> {
    let language = on.language;
    let line = |person: &Member| {
        let pending = on.data.drafts.get(&person.account_id).map(Change::len).filter(|many| *many > 0).map(|many| language.counted(many, language.one_change(), language.many_changes()));
        let mut words = about(on, person);
        words.push(Word::quiet(stands(members.stands(person), language)));
        words.extend(pending.map(|pending| Word::of(Tone::Asks, pending)));
        let act = if members.may_manage { Act::go(page_of_person(&person.account_id)) } else { Act::Rest };
        Item::Line(Line { face: face(person), title: person.called().into(), words, act, lit: chosen.is_some_and(|one| one.account_id == person.account_id), ..Line::default() })
    };
    let mut items: Vec<_> = Vec::new();
    items.extend((on.data.direct.movable > 0).then(|| one_by_one(on, members)));
    items.extend(members.people.iter().map(line));
    Part { title: language.counted(members.people.len(), language.one_person_here(), language.many_here()), items, ..Part::default() }
}

/// Rights given to someone alone that their groups already give: moved there on his yes.
fn one_by_one(on: &On<People>, members: &Members) -> Item<People> {
    let (direct, language) = (&on.data.direct, on.language);
    let labels = |keys: &[String]| keys.iter().map(|key| members.catalog.iter().find(|right| right.key == *key).map_or(key.as_str(), |right| right.label(language))).collect::<Vec<_>>().join(", ");
    let named = |names: &[String]| names.iter().map(|name| group_name(name, language)).collect::<Vec<_>>().join(", ");
    let mut words = vec![language.into_groups_means().to_owned()];
    words.extend(direct.moves.iter().map(|one| {
        let kept = if one.kept.is_empty() { String::new() } else { format!(" · {}", fill(language.also_keeps(), labels(&one.kept))) };
        if one.moved.is_empty() { format!("{}{kept}", one.name) } else { format!("{} → {}{kept}", one.name, named(&one.groups)) }
    }));
    let question = Question { title: language.into_groups_ask().into(), words, yes: language.into_groups().into(), no: language.here_keep().into(), danger: false };
    let revision = direct.revision.clone();
    let act = Act::ask("into-groups", question, move |errand: Errand<People>| {
        let asked = errand.reads.write::<Direct>(&["people", "direct-grants"], Body::Json(json!({ "revision": revision })));
        Box::pin(async move { asked.await.map(|direct| After::put(move |data: &mut People| data.direct = direct)) })
    });
    Item::Line(Line { title: fill(language.one_by_one(), direct.movable), keys: vec![Key::new(language.into_groups(), act)], ..Line::default() })
}

fn guide(members: &Members, language: Language) -> Part<People> {
    let items = PRESETS.map(|name| {
        let gives = members.catalog.iter().filter(|right| members.presets.get(name).is_some_and(|keys| keys.contains(&right.key))).map(|right| right.label(language)).collect::<Vec<_>>().join(" · ");
        Item::Line(Line { face: Face::Icon(IconName::ShieldCheck), title: preset_word(name, language).into(), words: vec![Word::quiet(gives)], ..Line::default() })
    });
    Part { title: language.what_presets().into(), items: items.into(), ..Part::default() }
}

// ---- who is asked in ------------------------------------------------------------------------------------------------

/// Cancelled a moment from now, unless he takes it back.
fn cancels(id: &str) -> Act<People> {
    let id = id.to_owned();
    Act::send(format!("cancel|{id}"), move |errand: Errand<People>| {
        let (id, still) = (id.clone(), Rc::new(Cell::new(true)));
        let (told, kept) = (id.clone(), still.clone());
        errand.tell(move |data| drop(data.ending.insert(told, kept)));
        Box::pin(async move {
            errand.reads.rest(UNDO).await;
            if still.get() {
                errand.reads.write::<Done>(&["people", "invitations", &id], Body::Delete).await?;
            }
            Ok(After::put(move |data: &mut People| drop(data.ending.remove(&id))))
        })
    })
}

fn invitation(on: &On<People>, one: &Invited) -> Item<People> {
    let language = on.language;
    let ending = on.data.ending.get(&one.invitation_id).is_some_and(|still| still.get());
    let (tone, said) = match one.state {
        _ if ending => (Tone::Quiet, language.cancelled()),
        State::Sent if one.mail != Mail::Sent => (Tone::Asks, language.saved_on()),
        State::Sent => (Tone::Quiet, if one.sends > 1 { language.sent_again() } else { language.sent_on() }),
        State::Opened => (Tone::Asks, language.opened_on()),
        State::Accepted => (Tone::Good, language.accepted_on()),
        State::Expired => (Tone::Bad, language.expired_on()),
        State::Cancelled => (Tone::Quiet, language.cancelled()),
    };
    let mut words = vec![Word::quiet(if one.invited_by.is_empty() { String::new() } else { fill(language.invited_by(), &one.invited_by) })];
    let mut keys = Vec::new();
    if ending {
        let id = one.invitation_id.clone();
        keys.push(Key::new(language.undo_cancel(), Act::set(move |data: &mut People| {
            if let Some(still) = data.ending.remove(&id) {
                still.set(false);
            }
        })).icon(IconName::Undo2));
    } else {
        if one.waits() && one.mail != Mail::Sent {
            words.push(Word::of(Tone::Asks, if one.mail_held { language.mail_held() } else { mail_words(one.mail, language) }));
        }
        words.push(Word::quiet(if one.spent() { language.no_more() } else { "" }));
        words.extend(one.resend_after.filter(|_| !one.may_resend && !one.past()).map(|at| Word::quiet(fill(language.again_at(), at.with_timezone(&chrono::Local).format("%H:%M")))));
        if one.waits() && !one.link.is_empty() {
            let copy = Key::new(language.copy_invite(), Act::Copy(one.link.clone())).icon(IconName::Copy);
            keys.push(if one.owes_link() { copy } else { copy.small() });
        }
        if one.may_resend && !one.past() {
            let id = one.invitation_id.clone();
            keys.push(Key::new(language.send_again(), Act::send(format!("resend|{id}"), move |errand: Errand<People>| done(errand.reads.write::<Done>(&["people", "invitations", &id, "resend"], Body::Empty)))));
        }
        keys.extend((one.may_cancel && !one.past()).then(|| Key::new(language.here_cancel_it(), cancels(&one.invitation_id)).danger()));
    }
    Item::Line(Line { face: Face::Icon(IconName::Mail), title: one.email.clone(), words, aside: vec![Word::framed(tone, fill(said, day(one.since().with_timezone(&chrono::Local).date_naive(), language)))], keys, ..Line::default() })
}

fn invitations(on: &On<People>) -> Option<Part<People>> {
    let language = on.language;
    let all = &on.data.invited.as_ref()?.invitations;
    let (cancelled, there): (Vec<_>, Vec<_>) = all.iter().partition(|one| one.state == State::Cancelled);
    let (past, waits): (Vec<_>, Vec<_>) = there.into_iter().partition(|one| one.past());
    let shown = cancelled.iter().filter(|_| on.data.every_cancelled);
    let items: Vec<_> = waits.into_iter().chain(past).chain(shown.copied()).map(|one| invitation(on, one)).collect();
    let more = (!cancelled.is_empty() && !on.data.every_cancelled).then(|| Key::new(fill(language.so_many_cancelled(), cancelled.len()), Act::set(|data: &mut People| data.every_cancelled = true)));
    (!all.is_empty()).then(|| Part { title: language.invitations().into(), keys: more.into_iter().collect(), items, ..Part::default() })
}

// ---- what someone may do --------------------------------------------------------------------------------------------

fn edits(person: &Rc<Member>, edit: impl Fn(&mut Change, &Member) + 'static) -> Act<People> {
    let person = person.clone();
    Act::set(move |data: &mut People| {
        let change = data.drafts.entry(person.account_id.clone()).or_default();
        edit(change, &person);
    })
}

/// One of the levels, or none; `least`: what reaches them another way, under which nothing can be given.
fn levels(language: Language, runs: bool, now: Option<&str>, least: Option<&str>, pick: impl Fn(Option<&'static str>) -> Act<People>) -> Item<People> {
    let rank = |verb: &str| Right::ALL.iter().position(|right| *right == Right::of(verb));
    let (least, now) = (least.and_then(rank), now.and_then(rank));
    let none = Key::new(language.nothing_given(), pick(None)).lit(now.is_none() && least.is_none()).off(least.is_some());
    let each = Right::ALL.iter().enumerate().map(|(at, right)| {
        let word = if runs && *right == Right::Use { language.run_it() } else { right_word(*right, language) };
        let given = (Some(at) != least).then(|| right.verb());
        Key::new(word, pick(given)).lit(now.or(least) == Some(at)).off(least.is_some_and(|least| at < least))
    });
    Item::Choice(String::new(), [none].into_iter().chain(each).collect())
}

/// A row whose level opens to be changed.
fn levelled(on: &On<People>, key: String, icon: IconName, title: &str, words: String, level: String, choice: Option<Item<People>>) -> Item<People> {
    let open = on.data.open.as_ref() == Some(&key);
    let may = choice.is_some();
    let act = if may { Act::set(move |data: &mut People| data.open = if open { None } else { Some(key.clone()) }) } else { Act::Rest };
    Item::Line(Line { face: Face::Icon(icon), title: title.into(), words: vec![Word::quiet(words)], aside: vec![Word { tone: Tone::Quiet, words: level, framed: may }], act, under: choice.filter(|_| open).into_iter().collect(), ..Line::default() })
}

fn right(on: &On<People>, person: &Rc<Member>, change: &Change, info: &Permission) -> Option<Item<People>> {
    let language = on.language;
    let row = person.rights.iter().find(|row| row.key == info.key)?;
    let now = change.holds(person, &row.key);
    let via = row.via.as_deref().map(|via| group_name(via, language));
    let from = match (change.moves(&row.key), row.source.as_str()) {
        (true, _) => if now { language.given_wait() } else { language.taken_wait() }.to_owned(),
        (_, "inherited") => via.map_or_else(|| language.inherited().to_owned(), |via| fill(language.through(), via)),
        (_, "denied") => via.map_or_else(|| language.taken().to_owned(), |via| fill(language.taken_though(), via)),
        _ => String::new(),
    };
    let from = if change.moves(&row.key) { Word::of(Tone::Asks, from) } else { Word::quiet(from) };
    let may = row.may_change && person.may_edit;
    let key = row.key.clone();
    let act = if may { edits(person, move |change, person| change.right(person, &key, !now)) } else { Act::Rest };
    let words = if now { language.yes() } else { language.no() };
    let (keys, aside) = if may { (vec![Key::switch(words, now, act.clone())], Vec::new()) } else { (Vec::new(), vec![Word::quiet(words)]) };
    Some(Item::Line(Line { title: info.label(language).into(), words: vec![from], about: info.means(language).into(), aside, keys, act, ..Line::default() }))
}

/// The effect of what he changed, then applying it. Its place is there before he changes anything: no row moves under his
/// pointer.
fn effect(on: &On<People>, person: &Rc<Member>, change: &Change) -> Part<People> {
    let (data, language) = (on.data, on.language);
    let asked = asked(person, change);
    let known = data.effect.as_ref().filter(|(of, _)| *of == asked).map(|(_, effect)| effect);
    let mut said = Vec::new();
    if change.is_empty() {
        said.push(Word::quiet(language.nothing_before()));
    } else if let Some(effect) = known {
        let refused: Vec<_> = effect.refused.iter().map(|one| one.reason.clone()).collect();
        let each = [
            (fill(language.gains(), person.called()), &effect.gains, Tone::Good),
            (fill(language.loses(), person.called()), &effect.loses, Tone::Asks),
            (language.refused_all().into(), &refused, Tone::Bad),
            (language.before_apply().into(), &effect.warnings, Tone::Asks),
        ];
        said.extend(each.into_iter().filter(|(_, lines, _)| !lines.is_empty()).map(|(title, lines, tone)| Word::of(tone, fill(&fill(language.said_of_it(), title), lines.join(" · ")))));
        let moved = [(language.agents_there(), effect.counts.agents), (language.pcs(), effect.counts.pcs), (language.here_projects(), effect.counts.projects)];
        let moved: Vec<_> = moved.into_iter().filter(|(_, count)| count.before != count.after).map(|(name, count)| fill(&fill(language.said_of_it(), name), format!("{} → {}", count.before, count.after))).collect();
        if said.is_empty() && moved.is_empty() {
            said.push(Word::quiet(language.nothing_moves()));
        }
        said.push(Word::quiet(moved.join(" · ")));
    } else if on.errors.contains_key(&format!("effect|{asked}")) {
        said.push(Word::of(Tone::Bad, language.effect_unknown()));
    } else {
        said.push(Word::quiet(language.working_out()));
    }
    let ready = !change.is_empty() && known.is_some_and(|effect| effect.refused.is_empty());
    let hint = if change.is_empty() { language.no_change().to_owned() } else { language.counted(change.len(), language.one_change(), language.many_changes()) };
    Part { title: language.effect().into(), hint, items: said.into_iter().map(Item::Words).chain([Item::Keys(applies(person, change, ready, language))]).collect(), ..Part::default() }
}

fn applies(person: &Rc<Member>, change: &Change, ready: bool, language: Language) -> Vec<Key<People>> {
    let (id, revision, body) = (person.account_id.clone(), person.revision.clone(), to_value(change).unwrap_or_default());
    let gone = id.clone();
    let apply = Act::send("apply", move |errand: Errand<People>| {
        let asked = errand.reads.ask(Plain::<Member>::write(errand.reads.under(&["people", &id]), Body::Put(body.clone())).over(&revision));
        Box::pin(async move {
            asked.await.map(|person| {
                After::put(move |data: &mut People| {
                    data.drafts.remove(&person.account_id);
                    if let Some(one) = data.members.iter_mut().flat_map(|members| &mut members.people).find(|one| one.account_id == person.account_id) {
                        *one = person;
                    }
                })
            })
        })
    });
    vec![Key::new(language.apply(), apply).strong().off(!ready), Key::new(language.discard(), Act::set(move |data: &mut People| drop(data.drafts.remove(&gone)))).off(change.is_empty())]
}

/// What an effect is asked for: whose, and what changes.
fn asked(person: &Member, change: &Change) -> String {
    format!("{}|{}|{}", person.account_id, person.revision, to_value(change).unwrap_or_default())
}

fn one_person(on: &On<People>, members: &Members, person: &Member) -> Vec<Part<People>> {
    let (data, language) = (on.data, on.language);
    let nothing = Change::default();
    let change = data.drafts.get(&person.account_id).unwrap_or(&nothing);
    let person = Rc::new(person.clone());
    let mut parts = Vec::new();
    if person.editable() {
        parts.push(effect(on, &person, change));
    }
    let mut items = Vec::new();
    if let Some(why) = &person.rights_fixed {
        let first = why.chars().take(1).flat_map(char::to_uppercase);
        items.push(Item::Words(Word::quiet(first.chain(why.chars().skip(1)).collect::<String>())));
    } else if !person.editable() {
        items.push(Item::Words(Word::quiet(if person.you { language.own_fixed() } else { language.here_not_yours() })));
    } else {
        let now: Vec<_> = person.rights.iter().map(|row| row.key.as_str()).filter(|key| change.holds(&person, key)).collect();
        let now = members.preset_of(&now);
        items.push(Item::Choice(String::new(), PRESETS.iter().map(|name| {
            let keys = members.presets.get(*name).cloned().unwrap_or_default();
            Key::new(preset_word(name, language), edits(&person, move |change, person| change.preset(person, &keys))).lit(now == Some(*name))
        }).collect()));
    }
    for name in FAMILIES {
        let lines: Vec<_> = members.catalog.iter().filter(|info| info.group == name).filter_map(|info| right(on, &person, change, info)).collect();
        if !lines.is_empty() {
            items.push(Item::Head(family(name, language).into()));
            items.extend(lines);
        }
    }
    parts.push(Part { title: language.rights().into(), items, ..Part::default() });
    let agents = person.agents.iter().map(|agent| {
        let (given, moved) = (change.with_agent(agent), change.moves(&agent.agent_id));
        let from = if moved {
            language.changed_wait()
        } else {
            match (&agent.verb, &agent.granted) {
                (None, _) => language.not_shared(),
                (_, None) => language.through_org(),
                (Some(verb), Some(granted)) if Right::of(verb) != Right::of(granted) => language.right_missing(),
                _ => language.here_given(),
            }
        };
        let least = if agent.granted.is_none() { agent.verb.as_deref() } else { None };
        let reach = given.or(least);
        let level = reach.map_or(language.nothing_given(), |verb| if Right::of(verb) == Right::Use { language.run_it() } else { right_word(Right::of(verb), language) });
        let id = agent.agent_id.clone();
        let choice = (agent.may_change && person.may_edit).then(|| levels(language, true, given, least, |verb| { let id = id.clone(); edits(&person, move |change, person| change.agent(person, &id, verb)) }));
        levelled(on, format!("agent|{}", agent.agent_id), IconName::Bot, &agent.name, from.into(), level.into(), choice)
    });
    parts.push(Part { title: language.agents_each().into(), about: language.agents_each_about().into(), count: Some(person.agents.len()), items: agents.collect(), first: 5, ..Part::default() });
    let called = names(person.pcs.iter().map(|pc| (pc.machine_id.as_str(), pc.name.as_str())), &[]);
    let pcs = person.pcs.iter().map(|pc| {
        let (now, moved) = (pc.owner || change.lends(pc), change.moves(&pc.machine_id));
        let words = if pc.owner { language.their_pc().to_owned() } else if moved { if now { language.given_wait() } else { language.taken_wait() }.to_owned() } else { fill(language.pc_of(), &pc.owner_name) };
        let said = if pc.owner { language.is_theirs() } else if now { language.can_use() } else { language.no() };
        let id = pc.machine_id.clone();
        let may = pc.may_change && !pc.owner && person.may_edit;
        let act = if may { edits(&person, move |change, person| change.pc(person, &id, !now)) } else { Act::Rest };
        let (keys, aside) = if may { (vec![Key::switch(said, now, act.clone())], Vec::new()) } else { (Vec::new(), vec![Word::quiet(said)]) };
        Item::Line(Line { face: Face::Icon(IconName::Monitor), title: called[&pc.machine_id].clone(), words: vec![Word::quiet(words)], keys, aside, act, ..Line::default() })
    });
    let some = |items: Vec<Item<People>>, none: &str| if items.is_empty() { vec![Item::Words(Word::quiet(none))] } else { items };
    parts.push(Part { title: language.pcs().into(), items: some(pcs.collect(), language.no_pc_here()), ..Part::default() });
    let projects = person.projects.iter().map(|project| {
        let (verb, id) = (change.in_project(project), project.project_id.clone());
        let words = if change.moves(&project.project_id) { language.changed_wait() } else { "" };
        let choice = (project.may_change && person.may_edit).then(|| levels(language, false, verb, None, |verb| { let id = id.clone(); edits(&person, move |change, person| change.project(person, &id, verb)) }));
        levelled(on, format!("project|{}", project.project_id), IconName::Folder, &project.name, words.into(), verb.map_or_else(|| language.nothing_given().to_owned(), |verb| held(verb, language)), choice)
    });
    parts.push(Part { title: language.here_projects().into(), items: some(projects.collect(), language.no_project_here()), first: 8, ..Part::default() });
    parts
}

fn removal(person: &Member, language: Language) -> Key<People> {
    let (id, name) = (person.account_id.clone(), person.called());
    let who = if name == person.email { name.to_owned() } else { format!("{name} ({})", person.email) };
    let words = if person.removal_ends_access { [language.ends_access().to_owned(), fill(language.kept_elsewhere(), name)] } else { [language.ends_here().to_owned(), fill(language.same_elsewhere(), name)] };
    let question = Question { title: fill(language.take_out_ask(), who), words: words.into(), yes: fill(language.take_out_yes(), name), no: language.here_keep().into(), danger: true };
    Key::new(language.take_out(), Act::ask("remove", question, move |errand: Errand<People>| {
        let asked = errand.reads.write::<Members>(&["people", &id], Body::Delete);
        Box::pin(async move { asked.await.map(|members| After { put: Some(Box::new(move |data: &mut People| data.members = Some(members))), ..After::act(Act::go(PEOPLE)) }) as Result<_, Error> })
    }))
    .icon(IconName::Trash)
    .danger()
}

// ---- asking someone in ----------------------------------------------------------------------------------------------

/// The group they would sit in: the one he pressed, else the one that gives the usual rights, else the largest he may give.
fn seat<'a>(data: &People, members: &Members, seats: &'a [Seat<'a>]) -> Option<&'a Seat<'a>> {
    let open = || seats.iter().filter(|seat| seat.beyond.is_empty());
    let usual = members.presets.get("member");
    let is = |seat: &Seat| usual.is_some_and(|usual| usual.len() == seat.rights.len() && seat.rights.iter().all(|right| usual.contains(&right.key)));
    open().find(|seat| data.invite.group.as_ref() == Some(&seat.group.id)).or_else(|| open().find(|seat| is(seat))).or_else(|| open().max_by_key(|seat| seat.rights.len()))
}

fn inviting(on: &On<People>, members: &Members) -> Vec<Part<People>> {
    let (data, language) = (on.data, on.language);
    let typed = on.field(EMAIL);
    let known = email(typed);
    let problem = if typed.is_empty() || known.is_some() || !typed.contains('@') { "" } else { language.not_email() };
    let giveable = members.presets.get("admin").cloned().unwrap_or_default();
    let seats = data.chart.as_ref().map(|chart| chart.seats(&giveable)).unwrap_or_default();
    let labels = |rights: &[&Permission]| rights.iter().map(|right| right.label(language)).collect::<Vec<_>>().join(" · ");
    let chosen = seat(data, members, &seats);
    let body = chosen.map(|seat| {
        json!({
            "rights": seat.rights.iter().map(|right| &right.key).collect::<Vec<_>>(),
            "pcs": data.invite.pcs,
            "projects": data.invite.projects.iter().map(|(id, verb)| json!({ "project_id": id, "verb": verb })).collect::<Vec<_>>(),
            "agents": data.invite.agents.iter().map(|(id, verb)| json!({ "agent_id": id, "verb": verb })).collect::<Vec<_>>(),
        })
    });
    let send = Act::send("invite", move |errand: Errand<People>| -> Pending<Result<After<People>, Error>> {
        let mut body = body.clone().unwrap_or_default();
        body["name"] = json!(errand.field(NAME).split_whitespace().collect::<Vec<_>>().join(" "));
        body["email"] = json!(errand.field(EMAIL));
        let asked = errand.reads.write::<Members>(&["people", "invite"], Body::Json(body));
        Box::pin(async move {
            let members = asked.await?;
            Ok(After { put: Some(Box::new(move |data: &mut People| (data.members, data.invite) = (Some(members), Invite::default()))), ..After::act(Act::go(PEOPLE)) }.clears(&[NAME, EMAIL]))
        })
    });
    let ready = known.is_some() && chosen.is_some();
    let enter = if ready { send.clone() } else { Act::Rest };
    let groups = seats.iter().map(|seat| {
        let id = seat.group.id.clone();
        Key::new(group_name(&seat.group.name, language), Act::set(move |data: &mut People| data.invite.group = Some(id.clone()))).lit(chosen.is_some_and(|one| one.group.id == seat.group.id)).off(!seat.beyond.is_empty())
    });
    let mut items = vec![
        Item::Field(Field::new(NAME, language.their_name(), language.their_name_hint())),
        Item::Field(Field { problem: problem.into(), enter, ..Field::new(EMAIL, language.their_email(), language.email_hint()) }),
        Item::Choice(language.in_group().into(), groups.collect()),
    ];
    items.extend(chosen.map(|seat| Item::Line(Line { face: Face::Icon(IconName::ShieldCheck), title: language.will_get().into(), words: vec![Word::quiet(labels(&seat.rights))], ..Line::default() })));
    items.extend(seats.iter().filter(|seat| !seat.beyond.is_empty()).map(|seat| Item::Words(Word::quiet(format!("{} · {}", group_name(&seat.group.name, language), fill(language.beyond(), labels(&seat.beyond)))))));
    items.push(Item::Words(Word::quiet(language.joins())));
    let send_it = || Item::Keys(vec![Key::new(language.send_it(), send.clone()).strong().off(!ready), Key::new(language.here_keep(), Act::go(PEOPLE))]);
    items.push(send_it());
    let mut parts = vec![Part { title: language.add_here().into(), waits: data.chart.is_none() && !on.errors.contains_key("org"), items, ..Part::default() }];
    let Some(you) = members.people.iter().find(|person| person.you) else { return parts };
    let called = names(you.pcs.iter().map(|pc| (pc.machine_id.as_str(), pc.name.as_str())), &[]);
    let pcs: Vec<_> = you.pcs.iter().filter(|pc| pc.owner).map(|pc| {
        let (id, now) = (pc.machine_id.clone(), data.invite.pcs.contains(&pc.machine_id));
        let act = Act::set(move |data: &mut People| if !data.invite.pcs.remove(&id) { data.invite.pcs.insert(id.clone()); });
        Item::Line(Line { face: Face::Icon(IconName::Monitor), title: called[&pc.machine_id].clone(), words: vec![Word::quiet(language.lent_by_you())], keys: vec![Key::switch(if now { language.can_use() } else { language.no() }, now, act.clone())], act, ..Line::default() })
    }).collect();
    if !pcs.is_empty() {
        parts.push(Part { title: language.pcs().into(), about: language.reads_your_account().into(), items: pcs, ..Part::default() });
    }
    let row = |kind: &'static str, icon: IconName, id: &str, name: &str, now: Option<&'static str>, of: fn(&mut Invite) -> &mut BTreeMap<String, &'static str>| {
        let runs = kind == "agent";
        let choice = levels(language, runs, now, None, |verb| {
            let id = id.to_owned();
            Act::set(move |data: &mut People| match verb {
                Some(verb) => drop(of(&mut data.invite).insert(id.clone(), verb)),
                None => drop(of(&mut data.invite).remove(&id)),
            })
        });
        let level = now.map_or(language.nothing_given(), |verb| if runs && Right::of(verb) == Right::Use { language.run_it() } else { right_word(Right::of(verb), language) });
        levelled(on, format!("{kind}|{id}"), icon, name, String::new(), level.into(), Some(choice))
    };
    let projects: Vec<_> = you.projects.iter().filter(|project| project.verb.as_deref() == Some("manage")).map(|project| row("project", IconName::Folder, &project.project_id, &project.name, data.invite.projects.get(&project.project_id).copied(), |invite| &mut invite.projects)).collect();
    if !projects.is_empty() {
        parts.push(Part { title: language.here_projects().into(), items: projects, first: 5, ..Part::default() });
    }
    let agents: Vec<_> = you.agents.iter().filter(|agent| agent.verb.as_deref() == Some("manage")).map(|agent| row("agent", IconName::Bot, &agent.agent_id, &agent.name, data.invite.agents.get(&agent.agent_id).copied(), |invite| &mut invite.agents)).collect();
    if !agents.is_empty() {
        parts.push(Part { title: language.agents_each().into(), about: language.agents_each_about().into(), items: agents, first: 5, ..Part::default() });
    }
    parts
}

impl Place for People {
    type Data = Self;

    fn draws(address: &str) -> bool {
        page_of(address) == PEOPLE
    }

    fn reads(on: &On<Self>) -> Vec<Read<Self>> {
        let mut reads = vec![
            Read::of("people", |reads| reads.get(&["people"], ""), |data: &mut Self, members| data.members = Some(members)).every(30),
            Read::maybe("invited", |reads| reads.get(&["people", "invitations"], ""), |data: &mut Self, invited| data.invited = Some(invited)).every(30),
            Read::maybe("direct", |reads| reads.get(&["people", "direct-grants"], ""), |data: &mut Self, direct| data.direct = direct),
        ];
        reads.extend(on.said("invite").map(|_| Read::of("org", |reads| reads.get(&["org"], ""), |data: &mut Self, chart| data.chart = Some(chart))));
        let person = on.said("person").and_then(|id| on.data.members.as_ref()?.person(&id));
        reads.extend(person.and_then(|person| {
            let change = on.data.drafts.get(&person.account_id).filter(|change| !change.is_empty())?;
            let (id, body, asked) = (person.account_id.clone(), to_value(change).ok()?, asked(person, change));
            let of = asked.clone();
            let ask = move |reads: HisReads| -> Pending<Result<Effect, Error>> {
                let (id, body) = (id.clone(), body.clone());
                Box::pin(async move {
                    reads.rest(PAUSE).await;
                    reads.write(&["people", &id, "preview"], Body::Json(body)).await
                })
            };
            Some(Read::of(format!("effect|{asked}"), ask, move |data: &mut Self, effect| data.effect = Some((of.clone(), effect))))
        }));
        reads
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let (data, language) = (on.data, on.language);
        let page = Page { above: vec![Key::new(language.organisation_is(), Act::go(COMPANY))], title: language.title().into(), note: vec![Word::quiet(language.about())], ..Page::default() };
        let Some(members) = &data.members else {
            return Page { parts: vec![Part { waits: !on.errors.contains_key("people"), ..Part::default() }], ..page };
        };
        let asked = on.said("person");
        let person = asked.as_deref().and_then(|id| members.person(id));
        let invites_now = on.said("invite").is_some() && members.may_invite;
        let add = members.may_invite.then(|| Key::new(language.add_here(), Act::go(invites())).icon(IconName::Plus).strong());
        let listed = list(on, members, person);
        let mut parts = Vec::new();
        let (mut aside, mut chosen, mut above) = (None, None, page.above);
        if !on.narrow {
            aside = Some(listed);
        } else if person.is_none() && !invites_now {
            parts.push(listed);
        } else {
            above.push(Key::new(language.title(), Act::go(PEOPLE)));
        }
        if invites_now {
            parts.extend(inviting(on, members));
        } else if let Some(person) = person {
            let words = about(on, person).into_iter().chain([Word::quiet(stands(members.stands(person), language))]).collect();
            chosen = Some(Line { face: face(person), title: person.called().into(), words, keys: person.may_remove.then(|| removal(person, language)).into_iter().collect(), ..Line::default() });
            parts.extend(one_person(on, members, person));
        } else {
            let missing = asked.map(|_| Part { items: vec![Item::Words(Word::quiet(language.no_such()))], ..Part::default() });
            let guide = members.may_manage.then(|| guide(members, language));
            parts.extend(missing.into_iter().chain(invitations(on)).chain(guide));
        }
        let page = Page { above, aside, parts, ..page };
        if let Some(person) = chosen.take_if(|_| on.narrow) {
            return person.headed(page);
        }
        Page { keys: add.filter(|_| !invites_now).into_iter().collect(), chosen, ..page }
    }
}
