//! A conversation: his messages, one line for the work each asked, the answers.

use galaius_ui_core::api::{ItemKind, TranscriptItem};
use galaius_ui_core::merge;
use galaius_ui_core::stream::Update;

use crate::look::Look;
use crate::node::{block, words, Block, Field, Node, Press};
use crate::prose;
use crate::sign::Sign;

/// Where its older lines stand.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Older {
    /// Its first line is shown.
    #[default]
    Whole,
    /// There are more above, or they are being read.
    More,
    /// Their read failed.
    Failed,
}

/// A message of his the record does not hold yet.
#[derive(Debug, Clone, PartialEq)]
pub struct Leaving {
    /// The same however often it is sent.
    pub key: String,
    pub text: String,
    pub at: f64,
    /// It did not leave: he can send it again.
    pub failed: bool,
}

/// What the screen shows.
#[derive(Debug, Clone, Default)]
pub struct Conversation {
    /// Its agent is at work.
    pub works: bool,
    pub leaving: Vec<Leaving>,
    pub title: String,
    /// Who answers in it.
    pub agent: String,
    pub items: Vec<TranscriptItem>,
    pub older: Older,
    /// His clock, in minutes from UTC.
    pub clock: i32,
}

/// One row, by the lines it is made of.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Row {
    Mine(usize),
    /// Work done in lines `.0` to `.1` (excluded).
    Work(usize, usize),
    Answer(usize),
}

/// The rows of `items`, in order of time. What an agent did and said on the way is one line of work; ends of turns that say
/// nothing are part of it.
pub fn rows(items: &[TranscriptItem]) -> Vec<Row> {
    let (mut rows, mut work) = (Vec::new(), None);
    for (at, item) in items.iter().enumerate() {
        let row = match item.kind {
            ItemKind::Sent => Row::Mine(at),
            ItemKind::Final | ItemKind::Error if !item.silent() => Row::Answer(at),
            ItemKind::Step | ItemKind::Said | ItemKind::Notice => {
                work.get_or_insert(at);
                continue;
            }
            _ => continue,
        };
        rows.extend(work.take().map(|from| Row::Work(from, at)));
        rows.push(row);
    }
    rows.extend(work.map(|from| Row::Work(from, items.len())));
    rows
}

/// Hour and minute of `at` (s since the epoch) on a clock `minutes` from UTC.
pub fn hour(at: f64, minutes: i32) -> String {
    let day = (at as i64 + i64::from(minutes) * 60).rem_euclid(86_400);
    format!("{:02}:{:02}", day / 3600, day / 60 % 60)
}

impl Conversation {
    /// What its followed stream says next.
    pub fn hears(&mut self, update: Update) {
        match update {
            Update::Opened { lines, older, .. } => {
                // The same record read again keeps the older lines read above it.
                let whole = self.items.iter().any(|item| lines.iter().any(|line| line.id == item.id));
                if whole {
                    merge::append(&mut self.items, lines);
                } else {
                    self.older = if older.is_some() { Older::More } else { Older::Whole };
                    self.items = merge::tidy(lines);
                }
            }
            Update::More { lines, .. } => merge::append(&mut self.items, lines),
            Update::Kept { .. } | Update::Failed { .. } => {}
        }
        let items = &self.items;
        self.leaving.retain(|mine| !items.iter().rev().any(|item| item.by_person() && (item.message_id.as_deref() == Some(&mine.key) || item.at >= mine.at - 5.0 && item.text.trim() == mine.text.trim())));
    }

    /// The page above, `more` when others stand over it.
    pub fn grows(&mut self, page: Vec<TranscriptItem>, more: bool) {
        merge::prepend(&mut self.items, page);
        self.older = if more { Older::More } else { Older::Whole };
    }

    /// He sends `text`; None when there is nothing to send.
    pub fn sends(&mut self, text: &str, key: String, at: f64) -> Option<Leaving> {
        let text = text.trim();
        if text.is_empty() {
            return None;
        }
        let mine = Leaving { key, text: text.into(), at, failed: false };
        self.leaving.push(mine.clone());
        Some(mine)
    }

    /// It did not leave (`failed`), or leaves again.
    pub fn leaves(&mut self, key: &str, failed: bool) -> Option<Leaving> {
        let mine = self.leaving.iter_mut().find(|mine| mine.key == key)?;
        mine.failed = failed;
        Some(mine.clone())
    }

    /// The words of the row `key` names, as they were written.
    pub fn words(&self, key: &str) -> Option<&str> {
        self.items.iter().find(|item| item.id == key).map(|item| item.text.as_str())
    }

    fn mine(&self, key: &str, text: &str, under: Block) -> Block {
        block(Look::Row).key(key).with(block(Look::Mine).with(block(Look::Bubble).all(prose::read(text, true))).with(under))
    }

    fn leaving(&self, mine: &Leaving) -> Block {
        let under = if mine.failed {
            block(Look::Again).press(Press::Again(mine.key.clone())).with(words("Ce message n’est pas parti. Réessayer"))
        } else {
            block(Look::When).with(words("Envoi…"))
        };
        self.mine(&mine.key, &mine.text, under)
    }

    fn row(&self, row: Row) -> Block {
        match row {
            Row::Mine(at) => {
                let item = &self.items[at];
                self.mine(&item.id, &item.text, block(Look::When).with(words(hour(item.at, self.clock))))
            }
            Row::Work(_, end) => {
                // Named by what it led to: an older page above adds to it and never renames it.
                let key = format!("work-{}", self.items.get(end).map_or("now", |item| &item.id));
                let (sign, look, says) = if self.works && end == self.items.len() { (Sign::Working, Look::WorkingSign, "Au travail") } else { (Sign::Done, Look::WorkSign, "Travail terminé") };
                block(Look::Row).key(&key).with(
                    block(Look::Work)
                        .press(Press::Work(key))
                        .with(Node::Sign(sign, look))
                        .with(block(Look::WorkWords).with(words(says)))
                        .with(block(Look::WorkMore).with(words("Détail")).with(Node::Sign(Sign::More, Look::MoreSign))),
                )
            }
            Row::Answer(at) => {
                let item = &self.items[at];
                block(Look::Row)
                    .key(&item.id)
                    .with(
                        block(Look::AnswerHead)
                            .with(Node::Sign(Sign::Agent, Look::AnswerFace))
                            .with(block(Look::AnswerName).with(words(&self.agent)))
                            .with(
                                block(Look::CopyKey)
                                    .press(Press::Copy(item.id.clone()))
                                    .with(Node::Sign(Sign::Copy, Look::CopySign))
                                    .with(words("Copier la réponse")),
                            ),
                    )
                    .with(block(Look::Answer).all(prose::read(&item.text, false)))
            }
        }
    }

    /// What stands above its first line, and its rows: each has a key.
    pub fn rows(&self) -> Vec<Block> {
        let above = match self.older {
            Older::Whole => None,
            Older::More => Some(block(Look::Quiet).key("older").with(words("Les messages plus anciens arrivent"))),
            Older::Failed => Some(block(Look::Quiet).key("older").press(Press::Older).with(words("Les messages plus anciens ne sont pas arrivés. Réessayer"))),
        };
        above.into_iter().chain(rows(&self.items).into_iter().map(|row| self.row(row))).chain(self.leaving.iter().map(|mine| self.leaving(mine))).collect()
    }

    pub fn head(&self) -> Block {
        block(Look::Head).with(block(Look::Title).with(words(&self.title)))
    }

    pub fn dock(&self) -> Block {
        block(Look::Dock).with(
            block(Look::Box)
                .with(Node::Field(Field { look: Look::Field, hint: format!("Demandez à {}…", self.agent) }))
                .with(Block { name: Some("Envoyer"), ..block(Look::SendKey).press(Press::Send).with(Node::Sign(Sign::Send, Look::SendSign)) }),
        )
    }
}

#[cfg(test)]
#[path = "conversation_test.rs"]
mod tests;
