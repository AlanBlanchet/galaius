//! Who has a project, and giving it to someone: one list and one dialog, wherever they are drawn.

use std::collections::HashMap;

use galaius_ui_core::access::{reviewed, Audience, Mail, ProjectAccess, Right, Row, Source, Take, To};
use galaius_ui_core::client::{Body, Done, Error};
use galaius_ui_core::org::Chart;
use galaius_ui_core::platform::Pending;
use galaius_ui_core::teams::MAIN;
use gpui_kit::assets::IconName;
use serde_json::{json, Value};

use crate::sheet::{done, Act, After, Errand, Face, Field, Item, Key, Line, On, Over, Part, Question, Read, Tone, Word, Writing};
use crate::view::{day, HisReads};
use crate::words::{fill, Language, Words as _};

/// The field that finds who to add.
const FIND: &str = "add-person";
/// The ones offered before he types more.
const OFFERED: usize = 12;

galaius_ui_core::words! {
    pub trait SharingWords {
        only_you: "vous seul", "only you";
        one_person: "{} personne", "{} person";
        so_many_people: "{} personnes", "{} people";
        and_invited: "{} + {} invitation", "{} + {} invitation";
        and_more_invited: "{} + {} invitations", "{} + {} invitations";
        everyone: "toute l’organisation", "the whole organisation";
        see: "Voir", "See";
        use_it: "Utiliser", "Use";
        here_edit: "Modifier", "Edit";
        manage: "Gérer", "Manage";
        can: "Peut {}", "Can {}";
        after_review: "{} après relecture", "{} after review";
        is_owner: "propriétaire", "owner";
        is_manager: "responsable", "manager";
        through_group: "par son groupe {}", "through their group {}";
        through_team: "par l’agent avec qui il travaille", "through the agent it works with";
        added_by: "ajouté par {}", "added by {}";
        is_admin: "admin", "admin";
        everyone_there: "toute l’entreprise", "everyone in the company";
        by_group: "groupe {}", "group {}";
        paused: "en pause", "paused";
        waits_in: "invitation en attente", "invitation waiting";
        mail_sent: "e-mail envoyé", "email sent";
        mail_later: "e-mail pas encore parti · nouvel essai", "email not sent yet · retrying";
        mail_failed: "e-mail non envoyé · envoyez-lui le lien", "email not sent · send them the link";
        no_mail: "pas d’e-mail · envoyez-lui le lien", "no email · send them the link";
        until: "jusqu’au {}", "until {}";
        all_see: "Toute l’organisation le voit.", "Everyone in the organisation sees it.";
        shared_below: "Partagé avec les personnes ci-dessous.", "Shared with the people below.";
        only_below: "Privé : seulement ceux listés ci-dessous.", "Private: only those listed below.";
        people: "Personnes", "People";
        add_person: "Ajouter une personne", "Add a person";
        share_it: "Partager « {} »", "Share “{}”";
        who_sees: "Qui le voit", "Who sees it";
        only_me: "Moi seulement", "Only me";
        some_people: "Certaines personnes", "Some people";
        whole_org: "Toute l’organisation", "The whole organisation";
        who_has: "Qui y a accès", "Who has access";
        find_person: "Un nom, un groupe, un agent ou une adresse e-mail", "A name, a group, an agent or an email address";
        only_me_question: "Le garder pour vous seul ?", "Keep it to yourself?";
        only_me_takes: "« Moi seulement » retire les accès ajoutés ({}).", "“Only me” removes the access you gave ({}).";
        keeps: "{} garde l’accès par l’organigramme.", "{} keeps access through the org chart.";
        confirm: "Confirmer", "Confirm";
        cancel: "Annuler", "Cancel";
        remove: "Retirer", "Remove";
        invite: "Inviter {}", "Invite {}";
        invite_what: "Seul ce projet lui est ouvert, dès sa connexion avec cette adresse.", "They reach this project only, once they sign in with that address.";
        here_nobody: "Personne ne porte ce nom.", "Nobody has this name.";
        type_more: "Tapez un nom pour voir les autres.", "Type a name to see the others.";
        a_group: "Groupe", "Group";
        an_agent: "Agent", "Agent";
        cannot_share: "Vous pouvez voir qui y a accès ; seul son responsable peut le partager.", "You can see who has access; only its manager can share it.";
        admin_view: "Vue admin : vous le voyez parce que vous administrez l’entreprise.", "Admin view: you see this because you administer the company.";
        new_only: "Un élément créé n’est visible que par vous tant que vous ne le partagez pas.", "Anything new is visible only to you until you share it.";
    }
}

/// What is known of who has what.
#[derive(Default)]
pub struct Sharing {
    /// Each project's, by its id.
    pub of: HashMap<String, ProjectAccess>,
    chart: Option<Chart>,
    /// The access whose right he changes.
    open: Option<String>,
}

pub trait Shares: Default + 'static {
    fn sharing(&self) -> &Sharing;
    fn sharing_mut(&mut self) -> &mut Sharing;
}

/// Who has `project`; `adding`: and who it could be given to.
pub fn reads<D: Shares>(project: &str, adding: bool) -> Vec<Read<D>> {
    let (id, at) = (project.to_owned(), project.to_owned());
    let access = Read::of(format!("access|{project}"), move |reads| reads.get(&["projects", &id, "access"], ""), move |data: &mut D, access| drop(data.sharing_mut().of.insert(at.clone(), access)));
    let chart = adding.then(|| Read::of("chart", |reads| reads.get(&["org"], ""), |data: &mut D, chart| data.sharing_mut().chart = Some(chart)));
    [access].into_iter().chain(chart).collect()
}

/// Who reaches it, in a few words.
pub fn reach(access: &ProjectAccess, language: Language) -> String {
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
}

pub(super) fn right_word(right: Right, language: Language) -> &'static str {
    match right {
        Right::See => language.see(),
        Right::Use => language.use_it(),
        Right::Edit => language.here_edit(),
        Right::Manage => language.manage(),
    }
}

pub(super) fn held(verb: &str, language: Language) -> String {
    let word = right_word(Right::of(verb), language).to_lowercase();
    fill(language.can(), if reviewed(verb) { fill(language.after_review(), &word) } else { word })
}

fn from(row: &Row, language: Language) -> String {
    let named = |words: &str| fill(words, row.source_name.as_deref().unwrap_or_default()).trim().to_owned();
    match row.source() {
        Source::Owner => language.is_owner().into(),
        Source::Manager => language.is_manager().into(),
        Source::Department => named(language.through_group()),
        Source::Team => language.through_team().into(),
        Source::Grant => named(language.added_by()),
        Source::Admin => language.is_admin().into(),
        Source::Company => language.everyone_there().into(),
        Source::Group => named(language.by_group()),
    }
}

pub(super) fn mail_words(mail: Mail, language: Language) -> &'static str {
    match mail {
        Mail::Sent => language.mail_sent(),
        Mail::Later => language.mail_later(),
        Mail::Failed => language.mail_failed(),
        Mail::None => language.no_mail(),
    }
}

fn face(kind: &str, id: &str, name: &str) -> Face {
    match kind {
        "account" => Face::Person(id.to_owned(), name.to_owned()),
        "agent" => Face::Role(id.to_owned(), name.to_owned()),
        "company" => Face::Icon(IconName::Building),
        _ => Face::Icon(IconName::Users),
    }
}

/// `project` given to someone, or what they may do with it changed.
fn give<D: Shares>(project: &str, kind: &'static str, id: &str, right: Right) -> Act<D> {
    let body = json!({ "resource_kind": "project", "resource_id": project, "grantee_kind": kind, "grantee_id": id, "verb": right.verb(), "covers": "self" });
    Act::send(format!("give|{kind}|{id}"), move |errand: Errand<D>| {
        let asked = errand.reads.write::<Done>(&["grants"], Body::Json(body.clone()));
        Box::pin(async move { asked.await.map(|_| After::put(|data: &mut D| data.sharing_mut().open = None).clears(&[FIND])) })
    })
}

fn take_back(reads: &HisReads, project: &str, take: &Take) -> Pending<Result<Done, Error>> {
    match take {
        Take::Grant(grant) => reads.write(&["grants", grant], Body::Delete),
        Take::Invitation(id) => reads.write(&["projects", project, "invitations", id], Body::Delete),
    }
}

fn removal<D: Shares>(project: &str, take: Take, language: Language) -> Key<D> {
    let (key, project) = (format!("{take:?}"), project.to_owned());
    Key::new(language.remove(), Act::send(key, move |errand: Errand<D>| done(take_back(&errand.reads, &project, &take))))
}

/// Everyone who has it, then the ones it waits for.
fn rows<D: Shares>(on: &On<D>, project: &str, access: &ProjectAccess) -> Vec<Item<D>> {
    let language = on.language;
    let row = |row: &Row| {
        let (who, takes) = (&row.grantee, access.takes(row));
        let kind = match who.kind.as_str() {
            "account" => Some("account"),
            "group" | "department" => Some("group"),
            "agent" => Some("agent"),
            _ => None,
        };
        let changes = kind.filter(|_| takes.is_some() && access.access.may.share);
        let key = format!("{}|{}", who.kind, who.id);
        let open = on.data.sharing().open.as_ref() == Some(&key);
        let under = changes.filter(|_| open).map(|kind| {
            Item::Choice(String::new(), Right::ALL.map(|right| Key::new(right_word(right, language), if right == row.right() { Act::Rest } else { give(project, kind, &who.id, right) }).lit(right == row.right())).into())
        });
        let act = if changes.is_some() { Act::set(move |data: &mut D| data.sharing_mut().open = if open { None } else { Some(key.clone()) }) } else { Act::Rest };
        let words = [Word::quiet(from(row, language)), Word::of(Tone::Asks, if row.paused { row.paused_reason.as_deref().unwrap_or(language.paused()) } else { "" })];
        let role = on.data.sharing().chart.iter().flat_map(|chart| &chart.agents).find(|agent| agent.id == who.id).and_then(|agent| agent.role_key.as_deref());
        Item::Line(Line { face: face(&who.kind, role.unwrap_or(&who.id), &who.name), title: who.name.clone(), words: words.into(), aside: vec![Word::quiet(held(&row.verb, language))], keys: takes.into_iter().map(|take| removal(project, take, language)).collect(), act, under: under.into_iter().collect(), ..Line::default() })
    };
    let waiting = access.waiting.iter().map(|one| {
        let until = fill(language.until(), day(one.expires_at.date_naive(), language));
        let mut keys = Vec::new();
        keys.extend((one.mail.owed() && !access.sign_in_link.is_empty()).then(|| Key::new(language.copy_link(), Act::Copy(access.sign_in_link.clone())).icon(IconName::Copy).small()));
        keys.extend(access.may_withdraw.then(|| removal(project, Take::Invitation(one.invitation_id.clone()), language)));
        let words = format!("{} · {} · {until}", language.waits_in(), mail_words(one.mail, language));
        Item::Line(Line { face: Face::Icon(IconName::Mail), title: one.email.clone(), words: vec![Word::quiet(words)], aside: vec![Word::quiet(held(&one.verb, language))], keys, ..Line::default() })
    });
    access.access.rows.iter().map(row).chain(waiting).collect()
}

/// Who has `project`, on a page; `adding`: where the dialog that adds someone is.
pub fn people<D: Shares>(on: &On<D>, project: &str, adding: String) -> Part<D> {
    let language = on.language;
    let part = Part { title: language.people().into(), ..Part::default() };
    let Some(access) = on.data.sharing().of.get(project) else { return Part { waits: !on.errors.contains_key(&format!("access|{project}")), ..part } };
    let hint = match access.seen_by() {
        Audience::Everyone => language.all_see(),
        Audience::Some => language.shared_below(),
        Audience::Me => language.only_below(),
    };
    let add = access.access.may.share.then(|| Key::new(language.add_person(), Act::go(adding)).icon(IconName::Plus));
    Part { hint: hint.into(), keys: add.into_iter().collect(), items: rows(on, project, access), ..part }
}

/// Everything he gave of `project` taken back first when `audience` is him alone, then who sees it said.
fn seen_by<D: Shares>(project: &str, audience: Audience, undone: Vec<Take>) -> impl Fn(Errand<D>) -> Pending<Result<After<D>, Error>> {
    let project = project.to_owned();
    move |errand| {
        let (project, undone) = (project.clone(), if audience == Audience::Me { undone.clone() } else { Vec::new() });
        Box::pin(async move {
            for take in &undone {
                take_back(&errand.reads, &project, take).await?;
            }
            let audience = if audience == Audience::Everyone { "company" } else { "private" };
            errand.reads.write::<Done>(&["audience"], Body::Put(json!({ "resource_kind": "project", "resource_id": project, "audience": audience }))).await.map(|_| After::default())
        })
    }
}

/// Giving `project`: who sees it, who has it, and who else.
pub fn dialog<D: Shares>(on: &On<D>, project: &str, name: &str, close: Act<D>) -> Over<D> {
    let language = on.language;
    let over = Over { title: fill(language.share_it(), name), close, ..Over::default() };
    let Some(access) = on.data.sharing().of.get(project) else { return Over { waits: true, ..over } };
    let (now, undone, kept) = (access.seen_by(), access.undone(), access.kept());
    let choices = [(Audience::Me, language.only_me()), (Audience::Some, language.some_people()), (Audience::Everyone, language.whole_org())].map(|(audience, words)| {
        let sends = seen_by(project, audience, undone.clone());
        let act = if audience == now || audience == Audience::Some && now == Audience::Me {
            Act::Rest
        } else if audience == Audience::Me && now == Audience::Some {
            let mut words = Vec::new();
            words.extend((!undone.is_empty()).then(|| fill(language.only_me_takes(), undone.len())));
            words.extend((!kept.is_empty()).then(|| fill(language.keeps(), kept.join(", "))));
            Act::ask("audience", Question { title: language.only_me_question().into(), words, yes: language.confirm().into(), no: language.cancel().into(), danger: false }, sends)
        } else {
            Act::send("audience", sends)
        };
        Key::new(words, act).lit(audience == now).off(!access.access.may.change_audience)
    });
    let mut items = Vec::new();
    items.extend(access.access.admin_view.then(|| Item::Words(Word::quiet(language.admin_view()))));
    items.push(Item::Choice(language.who_sees().into(), choices.into()));
    items.push(Item::Head(language.who_has().into()));
    items.extend(rows(on, project, access));
    if !access.access.may.share {
        items.push(Item::Words(Word::quiet(language.cannot_share())));
        return Over { items, ..over };
    }
    items.push(Item::Field(Field { writing: Writing::Search, ..Field::new(FIND, language.add_person(), language.find_person()) }));
    let typed = on.field(FIND);
    let Some(chart) = &on.data.sharing().chart else { return Over { waits: !on.errors.contains_key("chart"), items, ..over } };
    let found = access.addable(chart, typed);
    let many = found.len();
    items.extend(found.into_iter().take(OFFERED).map(|to| {
        let (face, title, words, act) = match to {
            To::Person(one) => (face("account", &one.id, one.called()), one.called().to_owned(), one.email.clone(), give(project, "account", &one.id, Right::Use)),
            To::Group(one) => (face("group", &one.id, &one.name), one.name.clone(), language.a_group().into(), give(project, "group", &one.id, Right::Use)),
            To::Agent(one) => {
                let role = one.role_key.clone().unwrap_or_else(|| MAIN.to_owned());
                (Face::Role(role, one.called(language).to_owned()), one.called(language).to_owned(), language.an_agent().into(), give(project, "agent", &one.id, Right::Use))
            }
            To::Email(email) => {
                let body = json!({ "email": email, "projects": [{ "project_id": project, "verb": "use" }] });
                let send = move |errand: Errand<D>| -> Pending<Result<After<D>, Error>> {
                    let asked = errand.reads.write::<Value>(&["people", "invite"], Body::Json(body.clone()));
                    Box::pin(async move { asked.await.map(|_| After::default().clears(&[FIND])) })
                };
                (Face::Icon(IconName::Mail), fill(language.invite(), email), language.invite_what().into(), Act::send("invite", send))
            }
        };
        Item::Line(Line { face, title, words: vec![Word::quiet(words)], keys: vec![Key::new(language.add_person(), act.clone()).icon(IconName::Plus).small()], act, ..Line::default() })
    }));
    let said = if many == 0 { language.here_nobody() } else if many > OFFERED { language.type_more() } else if now == Audience::Me { language.new_only() } else { "" };
    items.push(Item::Words(Word::quiet(said)));
    Over { items, ..over }
}
