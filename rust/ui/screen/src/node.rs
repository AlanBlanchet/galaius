//! What a screen is made of.

use std::hash::{Hash, Hasher};

use crate::look::{Colour, Look};
use crate::sign::Sign;

/// What a press does. `word` / `of` are its writing in a page, where a press is found again by the element it fell on.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum Press {
    /// The work of a request, step by step, by its row's key.
    Work(String),
    /// The agents of the conversation; what is seldom asked.
    Agents,
    More,
    /// A picture, large, by where it stands (`Over::Picture`); a line of the work, whole (`Over::Line`).
    See(String),
    Line(String),
    /// What stands over the conversation leaves.
    Shut,
    /// The words of an answer to the clipboard, by its row's key.
    Copy(String),
    /// A stretch of code or a quote in the words of a row, by its place among them (from 0) then the row's key.
    Code(String),
    /// The older page, or the agents, asked again after their read failed.
    Older,
    Reread,
    /// A message that did not leave, by its key.
    Again(String),
    /// A message his agent did not read yet, taken back, by its key.
    Retract(String),
    /// The last line; the message of his above what he reads; the agent at work told to stop; his voice, written in the box.
    Last,
    Before,
    Stop,
    /// Told to stop, it and every agent it called; a conversation that stopped, asked to go on.
    StopAll,
    GoOn,
    Speak,
    /// Files to join to his message; one of them taken off, by its key.
    Attach,
    Detach(String),
    Send,
    /// One of the ready answers of a question, by the question's id then the answer's key; or his own words, by its id: the
    /// box answers it until he changes his mind.
    Answer(String, String),
    Own(String),
    /// A card of a list, whole, by its id; a column shown whole, by its place; the times he asked it before.
    Open(String),
    Whole(String),
    Past,
    /// The answer that has not left yet, taken back; his reply that waits for his next message, written again or taken back.
    Undo(String),
    Change,
    Drop(String),
}

impl Press {
    pub fn word(&self) -> String {
        let (word, key) = match self {
            Self::Answer(id, key) => return format!("answer {id} {key}"),
            Self::Work(key) => ("work", key.as_str()),
            Self::See(at) => ("see", at.as_str()),
            Self::Line(at) => ("line", at.as_str()),
            Self::Copy(key) => ("copy", key.as_str()),
            Self::Code(key) => ("code", key.as_str()),
            Self::Again(key) => ("again", key.as_str()),
            Self::Detach(key) => ("detach", key.as_str()),
            Self::Retract(key) => ("retract", key.as_str()),
            Self::Last => ("last", ""),
            Self::Before => ("before", ""),
            Self::Stop => ("stop", ""),
            Self::StopAll => ("stopall", ""),
            Self::GoOn => ("goon", ""),
            Self::Speak => ("speak", ""),
            Self::Agents => ("agents", ""),
            Self::More => ("more", ""),
            Self::Shut => ("shut", ""),
            Self::Older => ("older", ""),
            Self::Reread => ("reread", ""),
            Self::Attach => ("attach", ""),
            Self::Send => ("send", ""),
            Self::Own(id) => ("own", id.as_str()),
            Self::Open(id) => ("open", id.as_str()),
            Self::Whole(at) => ("whole", at.as_str()),
            Self::Past => ("past", ""),
            Self::Undo(id) => ("undo", id.as_str()),
            Self::Change => ("change", ""),
            Self::Drop(id) => ("drop", id.as_str()),
        };
        [word, key].join(" ")
    }

    pub fn of(word: &str) -> Option<Self> {
        let (word, key) = word.split_once(' ')?;
        Some(match word {
            "work" => Self::Work(key.into()),
            "see" => Self::See(key.into()),
            "line" => Self::Line(key.into()),
            "copy" => Self::Copy(key.into()),
            "code" => Self::Code(key.into()),
            "again" => Self::Again(key.into()),
            "detach" => Self::Detach(key.into()),
            "retract" => Self::Retract(key.into()),
            "last" => Self::Last,
            "before" => Self::Before,
            "stop" => Self::Stop,
            "stopall" => Self::StopAll,
            "goon" => Self::GoOn,
            "speak" => Self::Speak,
            "agents" => Self::Agents,
            "more" => Self::More,
            "shut" => Self::Shut,
            "older" => Self::Older,
            "reread" => Self::Reread,
            "attach" => Self::Attach,
            "send" => Self::Send,
            "own" => Self::Own(key.into()),
            "open" => Self::Open(key.into()),
            "whole" => Self::Whole(key.into()),
            "past" => Self::Past,
            "undo" => Self::Undo(key.into()),
            "change" => Self::Change,
            "drop" => Self::Drop(key.into()),
            "answer" => key.split_once(' ').map(|(id, key)| Self::Answer(id.into(), key.into()))?,
            _ => return None,
        })
    }
}

/// What a block is to someone who does not see it: a page writes it as the element of that name.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Hash)]
pub enum Role {
    #[default]
    Plain,
    Paragraph,
    Heading(u8),
    List,
    Numbered,
    Item,
    Quote,
    Code,
    Table,
    Line,
    HeadCell,
    Cell,
}

/// A stretch of words written one way.
#[derive(Debug, Clone, Default, PartialEq, Eq, Hash)]
pub struct Run {
    pub text: String,
    pub bold: bool,
    pub slanted: bool,
    pub struck: bool,
    pub code: bool,
    /// Where a press on it goes.
    pub link: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum Node {
    Block(Block),
    Words(Vec<Run>),
    Sign(Sign, Look),
    Field(Field),
    Picture(Picture),
}

/// A picture he can look at, by its address.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct Picture {
    pub look: Look,
    pub address: String,
    pub name: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Hash)]
pub struct Block {
    pub look: Look,
    /// Its own ground, where it is not its look's.
    pub tint: Option<Colour>,
    pub role: Role,
    /// Its identity among its siblings, across versions of the screen.
    pub key: Option<String>,
    pub press: Option<Press>,
    /// The address a press on it opens: another screen of the app, or a file.
    pub goes: Option<String>,
    /// What it is called, when its words do not say it.
    pub name: Option<&'static str>,
    pub kids: Vec<Node>,
}

/// A place he writes in: the words in it are its painter's, never the description's.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct Field {
    pub look: Look,
    pub hint: String,
}

pub fn block(look: Look) -> Block {
    Block { look, ..Block::default() }
}

pub fn words(text: impl Into<String>) -> Node {
    Node::Words(vec![Run { text: text.into(), ..Run::default() }])
}

impl Block {
    pub fn tint(mut self, tint: Option<Colour>) -> Self {
        self.tint = tint;
        self
    }

    pub fn role(mut self, role: Role) -> Self {
        self.role = role;
        self
    }

    pub fn key(mut self, key: impl Into<String>) -> Self {
        self.key = Some(key.into());
        self
    }

    pub fn press(mut self, press: Press) -> Self {
        self.press = Some(press);
        self
    }

    pub fn goes(mut self, address: impl Into<String>) -> Self {
        self.goes = Some(address.into());
        self
    }

    pub fn named(mut self, name: &'static str) -> Self {
        self.name = Some(name);
        self
    }

    pub fn with(mut self, kid: impl Into<Node>) -> Self {
        self.kids.push(kid.into());
        self
    }

    pub fn all(mut self, kids: impl IntoIterator<Item = Node>) -> Self {
        self.kids.extend(kids);
        self
    }

    /// Whether each thing in it is known by a name of its own: it is changed one by one, never drawn whole again, so a
    /// column stays where he scrolled it.
    pub fn opens(&self) -> bool {
        self.key.is_some() && self.press.is_none() && self.goes.is_none() && !self.kids.is_empty() && self.kids.iter().all(|kid| matches!(kid, Node::Block(kid) if kid.key.is_some()))
    }

    /// What it shows, in one number: the same on every computer and build that describe it alike (FNV-1a), so a page drawn
    /// elsewhere is known to be this one without being read back.
    pub fn mark(&self) -> u64 {
        struct Fnv(u64);
        impl Hasher for Fnv {
            fn finish(&self) -> u64 {
                self.0
            }
            fn write(&mut self, bytes: &[u8]) {
                self.0 = bytes.iter().fold(self.0, |held, byte| (held ^ u64::from(*byte)).wrapping_mul(0x0100_0000_01b3));
            }
            // A length and an enum's number are written the same on 32 and 64 bits.
            fn write_usize(&mut self, number: usize) {
                self.write(&(number as u64).to_le_bytes());
            }
            fn write_isize(&mut self, number: isize) {
                self.write(&(number as i64).to_le_bytes());
            }
        }
        let mut hasher = Fnv(0xcbf2_9ce4_8422_2325);
        self.hash(&mut hasher);
        hasher.finish()
    }
}

impl From<Block> for Node {
    fn from(block: Block) -> Self {
        Self::Block(block)
    }
}
