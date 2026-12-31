//! What waits for him: each thing a card with the keys it asks for, or open, whole, with its answers.

use galaius_ui_core::file::{ending, Shown};
use galaius_ui_core::lists::{Joined, Waiting};

use super::told::{seconds, Card};
use super::{Given, Leaves, Places, DELETE};
use crate::look::Look;
use crate::node::{block, words, Block, Node, Picture, Press, Role};
use crate::prose;
use crate::sign::Sign;
use crate::words::{Language, Words as _};

/// An answer short enough for a key of its card.
const SHORT: usize = 16;

/// What a thing is, in a word, and its sign.
pub(super) fn kind(item: &Waiting, language: Language) -> (Sign, &'static str) {
    match item.what.as_str() {
        "mail" | "send" => (Sign::Mail, language.kind_mail()),
        "signature" => (Sign::Edit, language.kind_sign()),
        "failure" | "pc" | "money" => (Sign::Warning, language.kind_problem()),
        "access" => (Sign::Key, language.kind_access()),
        "news" if item.files.iter().any(drawn) => (Sign::Eye, language.kind_see()),
        "news" => (Sign::News, language.kind_news()),
        _ if item.asks() => (Sign::Question, language.kind_question()),
        _ => (Sign::Todo, language.kind_todo()),
    }
}

/// Whether a file is a picture every place draws.
fn drawn(file: &Joined) -> bool {
    matches!(ending(&file.name).as_str(), "png" | "jpg" | "jpeg" | "gif" | "webp")
}

/// It has its own card, on the page that sends or signs it.
fn apart(item: &Waiting) -> bool {
    item.target.is_some() || item.press == "card" || matches!(item.what.as_str(), "mail" | "signature")
}

/// Another site a thing sends him to.
fn site(item: &Waiting) -> Option<&str> {
    item.opens.as_deref().filter(|link| link.starts_with("http"))
}

impl Places {
    fn picture(&self, file: &Joined, look: Look) -> Option<Node> {
        Some(Node::Picture(Picture { look, address: self.address(&file.url)?, name: file.name.clone() }))
    }

    /// Where a thing apart is dealt with: its own card, on the page this one takes the place of.
    fn own_page(&self, item: &Waiting) -> String {
        item.link.as_deref().and_then(|link| self.address(link)).unwrap_or_else(|| self.spot.today.clone())
    }

    /// The list: a card each.
    pub(super) fn waiting(&self) -> Vec<Block> {
        let language = self.language();
        let waits = self.waits.iter().flatten();
        let rows: Vec<Block> = waits.map(|item| self.item_card(item)).collect();
        if rows.is_empty() { vec![block(Look::Quiet).key("none").with(words(language.for_you_none()))] } else { rows }
    }

    fn item_card(&self, item: &Waiting) -> Block {
        let language = self.language();
        let (sign, kind) = kind(item, language);
        let whose = item.project.as_ref().map_or(language.no_project(), |project| project.name.as_str());
        let head = block(Look::ItemHead)
            .with(Node::Sign(sign, Look::KeySign))
            .with(block(Look::ItemWhose).with(words(format!("{whose} · {kind}"))))
            .with(block(Look::ItemWhen).with(words(self.clock().ago(seconds(item.created_at)))));
        let title = item.line();
        let line = match &item.decided {
            Some(decided) => language.decided().replace("{}", decided),
            None if title.trim() == item.text.trim() => item.reach.clone().or_else(|| item.cause.clone()).unwrap_or_default(),
            None => item.text.clone(),
        };
        // Pressed anywhere but on a key, it opens.
        let picture = item.files.iter().find(|file| drawn(file)).and_then(|file| self.picture(file, Look::ItemPicture));
        let opens = block(Look::ItemOpens)
            .press(Press::Open(item.id.clone()))
            .all(picture)
            .with(head)
            .with(block(Look::ItemTitle).with(words(title)))
            .all((!line.is_empty()).then(|| block(Look::ItemLine).with(words(line)).into()));
        let keys = match self.given(&item.id) {
            Some(given) => self.gave(given),
            None => self.item_keys(item, false),
        };
        block(Look::ItemCard).key(format!("item-{}", item.id)).with(opens).with(keys)
    }

    /// What he answered, and the key that takes it back while it can be.
    fn gave(&self, given: &Given) -> Block {
        let (sign, look) = if given.stands == Leaves::Left { (Sign::Check, Look::WorkSign) } else { (Sign::Later, Look::WaitSign) };
        block(Look::ItemKeys)
            .with(Node::Sign(sign, look))
            .with(block(Look::ListWords).with(words(self.became(given))))
            .all((given.stands == Leaves::Soon).then(|| block(Look::OpenKeyBare).press(Press::Undo(given.id.clone())).with(words(self.language().undo())).into()))
    }

    /// The keys of a thing, the first the one it asks for: `whole`, it is open and each of its answers has its own.
    fn item_keys(&self, item: &Waiting, whole: bool) -> Block {
        let language = self.language();
        let open = |says: &str| block(Look::OpenKey).press(Press::Open(item.id.clone())).with(words(says)).into();
        let give = |at: usize| block(Look::OpenKey).press(Press::Answer(item.id.clone(), item.answers[at].key.clone())).with(words(&item.answers[at].label)).into();
        let mut keys: Vec<Node> = Vec::new();
        let goes = site(item).map(|link| block(Look::OpenKey).goes(link).with(words(language.open_site())).into());
        if whole {
            keys.extend(goes);
            if apart(item) {
                keys.push(block(Look::OpenKey).goes(self.own_page(item)).with(words(language.answer_there())).into());
            }
            keys.extend(item.conversation.as_deref().map(|run| self.said_in(run)));
        } else if item.decided.is_some() {
            keys.push(open(language.see_it()));
        } else if item.what == "news" {
            keys.push(open(if item.read { language.read_again() } else { language.read_it() }));
        } else if apart(item) {
            let says = if item.what == "signature" { language.read_and_sign() } else { language.read_mail() };
            keys.push(block(Look::OpenKey).goes(self.own_page(item)).with(words(if item.what == "mail" || item.what == "signature" { says } else { language.see_it() })).into());
        } else {
            let more = item.asked.is_some() || item.explanation.is_some() || !item.about.is_empty() || !item.files.is_empty();
            let short = item.answers.iter().all(|answer| answer.label.chars().count() <= SHORT && answer.detail.is_empty());
            if item.direct() {
                keys.push(goes.unwrap_or_else(|| open(language.see_it())));
                keys.push(give(0));
            } else if let Some(goes) = goes {
                keys.push(goes);
            } else if !more && short && (1..=2).contains(&item.answers.len()) {
                keys.extend((0..item.answers.len()).map(give));
            } else {
                keys.push(open(if item.answers.is_empty() && !item.own_words { language.see_it() } else { language.answer_it() }));
            }
        }
        let away = block(Look::DeleteKey).press(Press::Answer(item.id.clone(), DELETE.into())).named(language.delete()).with(Node::Sign(Sign::Delete, Look::SendSign));
        block(Look::ItemKeys).all(keys).with(away)
    }

    /// A thing that waits, whole: what it is, its words, what it comes with, its answers.
    pub(super) fn item_open(&self, card: Option<&Card>, item: &Waiting) -> Vec<Block> {
        let language = self.language();
        let (sign, says) = kind(item, language);
        let prose = |key: &str, text: &str| block(Look::OpenSaid).key(key).all(prose::read(text, true));
        let title = item.name();
        let mut rows = vec![
            block(Look::ItemHead).key("where").with(Node::Sign(sign, Look::KeySign)).with(block(Look::ItemWhose).with(words(says))).with(block(Look::ItemWhen).with(words(self.clock().stamp(seconds(item.created_at))))),
            block(Look::OpenTitle).role(Role::Heading(2)).key("title").with(words(title)),
        ];
        let mut told = vec![title.trim()];
        for (key, text) in [("text", Some(item.text.as_str())), ("about", Some(item.about.as_str())), ("why", item.why.as_deref()), ("explained", item.explanation.as_deref()), ("reach", item.reach.as_deref()), ("cause", item.cause.as_deref())] {
            if let Some(text) = text.map(str::trim).filter(|text| !text.is_empty() && !told.contains(text)) {
                told.push(text);
                rows.push(prose(key, text));
            }
        }
        if let Some(decided) = &item.decided {
            rows.push(prose("decided", &language.decided().replace("{}", decided)));
        }
        for (at, file) in item.files.iter().enumerate() {
            let Some(address) = self.address(&file.url) else { continue };
            let row = match self.picture(file, Look::Large).filter(|_| drawn(file)) {
                Some(picture) => block(Look::PictureKey).goes(address).with(picture).with(block(Look::When).with(words(&file.name))),
                None => block(Look::FileKey).goes(address).with(Node::Sign(if Shown::of(&file.name).anywhere() { Sign::File } else { Sign::Attach }, Look::KeySign)).with(block(Look::FileName).with(words(&file.name))),
            };
            rows.push(block(Look::OpenFile).key(format!("file-{at}")).with(row));
        }
        // One that explains itself is told once.
        if let Some(asked) = item.asked.as_deref().filter(|asked| item.explanation.is_none() && !asked.trim().is_empty()) {
            rows.push(block(Look::HisSaid).key("asked").with(self.line(Look::AsksHead, Sign::Inbox, language.agent_message())).with(block(Look::HisWordsAt).all(prose::read(asked, false))));
        }
        if let Some(given) = self.given(&item.id) {
            rows.push(self.gave(given).key("gave"));
            return rows;
        }
        if self.failed(&item.id) && self.answers().is_none() {
            rows.push(block(Look::Quiet).key("failed").with(words(language.answer_not())));
        }
        if !apart(item) && item.what != "news" {
            rows.extend(item.answers.iter().enumerate().map(|(at, answer)| {
                block(Look::AnswerKey)
                    .key(format!("answer-{at}"))
                    .press(Press::Answer(item.id.clone(), answer.key.clone()))
                    .with(block(Look::ListWords).with(block(Look::ListName).with(words(&answer.label))).all((!answer.detail.trim().is_empty()).then(|| block(Look::AnswerSays).with(words(answer.detail.trim())).into())))
                    .all((item.advised == Some(at) && item.answers.len() > 1).then(|| block(Look::Advised).with(words(language.advised())).into()))
            }));
        }
        rows.push(self.item_keys(item, true).key("keys"));
        if let Some(for_what) = card.map(|card| card.title.as_str()).or(self.request.as_ref().filter(|request| item.ask.as_ref() == Some(&request.id)).map(|request| request.title.as_str())) {
            rows.push(block(Look::HisSaid).key("for").with(block(Look::AsksHead).with(words(language.what_for()))).with(block(Look::HisWordsAt).with(words(for_what))));
        }
        rows
    }
}
