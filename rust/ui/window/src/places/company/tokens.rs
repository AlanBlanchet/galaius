//! What lets a script act in his organisation: each token by its first letters, a new one's whole said once.

use galaius_ui_core::client::{Body, Done};
use galaius_ui_core::links::{NewToken, Token};
use gpui_kit::assets::IconName;
use serde_json::json;

use super::super::organisation::COMPANY;
use super::super::page_of;
use crate::sheet::{Act, After, Errand, Face, Item, Key, Line, On, Page, Part, Place, Question, Read, Tone, Word};
use crate::view::moment;
use crate::words::{fill, Language, Words as _};

const TOKENS: &str = "#company/keys";

galaius_ui_core::words! {
    trait TokenWords {
        the_tokens: "Jetons d’accès (scripts)", "Access tokens (scripts)";
        what_tokens_do: "Un jeton permet à un script d’agir dans cette organisation. Révoqué, il s’arrête aussitôt.", "A token lets a script act in this organisation. Revoke one and it stops at once.";
        no_token: "Aucun jeton.", "No token.";
        tokens_not_his: "Créer, voir et révoquer les jetons demande un droit que vous n’avez pas ici. Demandez-le à une personne qui gère les membres.", "Creating, seeing and revoking tokens needs a right you do not hold here. Ask someone who manages members for it.";
        new_token: "Nouveau jeton", "New token";
        make_token: "Créer le jeton", "Create the token";
        it_may: "Ce qu’il peut faire", "What it may do";
        may_read: "Lecture", "Read";
        may_write: "Écriture", "Write";
        may_run: "Exécution", "Run";
        never_used: "jamais utilisé", "never used";
        copy_now: "Copiez ce jeton maintenant", "Copy this token now";
        said_once: "Il est affiché une seule fois et ne peut pas être récupéré.", "It is shown once and cannot be recovered.";
        copy_token: "Copier", "Copy";
        have_copied: "Je l’ai copié", "I have copied it";
        revoke: "Révoquer", "Revoke";
        revoke_ask: "Révoquer {} ?", "Revoke {}?";
        revoke_means: "Le script qui l’envoie s’arrête aussitôt. Rien ne le rétablit.", "The script that sends it stops at once. Nothing brings it back.";
        revoke_not: "Annuler", "Cancel";
        the_revoked: "Jetons révoqués", "Revoked tokens";
        works_no_more: "Ne fonctionne plus", "No longer works";
    }
}

pub struct Tokens {
    tokens: Option<Vec<Token>>,
    /// Just made: said until he has it, or leaves.
    made: Option<NewToken>,
    /// What the next one may do.
    scopes: Vec<&'static str>,
}

impl Default for Tokens {
    fn default() -> Self {
        Self { tokens: None, made: None, scopes: vec![Token::SCOPES[0]] }
    }
}

fn scope_words(scope: &str, language: Language) -> &str {
    match scope {
        "read" => language.may_read(),
        "write" => language.may_write(),
        "execute" => language.may_run(),
        other => other,
    }
}

fn token(one: &Token, language: Language) -> Item<Tokens> {
    let name = format!("{}…", one.prefix);
    if one.revoked_at.is_some() {
        return Item::Line(Line { face: Face::Icon(IconName::KeyRound), title: name, words: vec![Word::quiet(language.works_no_more())], ..Line::default() });
    }
    let used = one.last_used_at.map_or_else(|| language.never_used().to_owned(), |at| moment(at.timestamp() as f64, language));
    let does: Vec<_> = one.scopes.iter().map(|scope| scope_words(scope, language)).collect();
    let question = Question { title: fill(language.revoke_ask(), &name), words: vec![language.revoke_means().into()], yes: language.revoke().into(), no: language.revoke_not().into(), danger: true };
    let id = one.id.clone();
    let gone = Act::ask(format!("revoke|{id}"), question, move |errand: Errand<Tokens>| {
        let (sent, id) = (errand.reads.write::<Done>(&["api-keys", &id], Body::Delete), id.clone());
        Box::pin(async move { sent.await.map(|_| After::put(move |data: &mut Tokens| data.made = data.made.take().filter(|made| made.key.id != id))) })
    });
    Item::Line(Line { face: Face::Icon(IconName::KeyRound), title: name, words: vec![Word::quiet(format!("{} · {used}", does.join(" · ")))], keys: vec![Key::new(language.revoke(), gone).danger()], ..Line::default() })
}

/// What the next one may do, and the key that makes it.
fn making(on: &On<Tokens>) -> Part<Tokens> {
    let language = on.language;
    let scopes = &on.data.scopes;
    let choices = Token::SCOPES.into_iter().map(|scope| {
        let held = scopes.contains(&scope);
        Key::new(scope_words(scope, language), Act::set(move |data: &mut Tokens| if held { data.scopes.retain(|one| *one != scope) } else { data.scopes.push(scope) })).lit(held)
    });
    let asked: Vec<_> = Token::SCOPES.into_iter().filter(|scope| scopes.contains(scope)).collect();
    let none = asked.is_empty();
    let make = Act::send("make", move |errand: Errand<Tokens>| {
        let sent = errand.reads.write::<NewToken>(&["api-keys"], Body::Json(json!({ "scopes": asked })));
        Box::pin(async move { sent.await.map(|made| After::put(move |data: &mut Tokens| data.made = Some(made))) })
    });
    Part { title: language.new_token().into(), items: vec![Item::Choice(language.it_may().into(), choices.collect()), Item::Keys(vec![Key::new(language.make_token(), make).strong().off(none)])], ..Part::default() }
}

impl Place for Tokens {
    type Data = Self;

    fn left(data: &mut Self) {
        data.made = None;
    }

    fn draws(address: &str) -> bool {
        page_of(address) == TOKENS
    }

    fn reads(_: &On<Self>) -> Vec<Read<Self>> {
        vec![Read::of("tokens", |reads| reads.get(&["api-keys"], ""), |data: &mut Self, tokens| data.tokens = Some(tokens))]
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let (data, language) = (on.data, on.language);
        let mut page = Page { face: Face::Icon(IconName::KeyRound), title: language.the_tokens().into(), note: vec![Word::quiet(language.what_tokens_do())], above: vec![Key::new(language.organisation(), Act::go(COMPANY))], ..Page::default() };
        let failed = on.errors.get("tokens");
        if failed.is_some_and(|error| error.status() == Some(403)) {
            page.parts.push(Part { items: vec![Item::Words(Word::quiet(language.tokens_not_his()))], ..Part::default() });
            return page;
        }
        if let Some(made) = &data.made {
            let keys = vec![Key::new(language.copy_token(), Act::Copy(made.secret.clone())).icon(IconName::Copy).strong(), Key::new(language.have_copied(), Act::set(|data: &mut Tokens| data.made = None))];
            page.parts.push(Part { title: language.copy_now().into(), hint: language.said_once().into(), items: vec![Item::Words(Word::of(Tone::Good, made.secret.clone())), Item::Keys(keys)], ..Part::default() });
        }
        let (gone, kept): (Vec<_>, Vec<_>) = data.tokens.iter().flatten().partition(|one| one.revoked_at.is_some());
        let hint = if kept.is_empty() && data.tokens.is_some() { language.no_token() } else { "" };
        page.parts.push(Part { title: language.the_tokens().into(), count: Some(kept.len()).filter(|count| *count > 0), hint: hint.into(), items: kept.into_iter().map(|one| token(one, language)).collect(), waits: data.tokens.is_none() && failed.is_none(), ..Part::default() });
        page.parts.push(making(on));
        if !gone.is_empty() {
            page.parts.push(Part { title: language.the_revoked().into(), count: Some(gone.len()), items: gone.into_iter().map(|one| token(one, language)).collect(), first: 3, ..Part::default() });
        }
        page
    }
}
