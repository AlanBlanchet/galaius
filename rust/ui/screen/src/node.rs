//! What a screen is made of.

use std::hash::{Hash, Hasher};

use crate::look::Look;
use crate::sign::Sign;

/// What a press does. `word` / `of` are its writing in a page, where a press is found again by the element it fell on.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum Press {
    /// The work of a request, step by step, by its row's key.
    Work(String),
    /// The words of an answer to the clipboard, by its row's key.
    Copy(String),
    /// The older page, asked again after its read failed.
    Older,
    /// A message that did not leave, by its key.
    Again(String),
    Send,
}

impl Press {
    pub fn word(&self) -> String {
        match self {
            Self::Work(key) => format!("work {key}"),
            Self::Copy(key) => format!("copy {key}"),
            Self::Again(key) => format!("again {key}"),
            Self::Older => "older".into(),
            Self::Send => "send".into(),
        }
    }

    pub fn of(word: &str) -> Option<Self> {
        match word.split_once(' ') {
            Some(("work", key)) => Some(Self::Work(key.into())),
            Some(("copy", key)) => Some(Self::Copy(key.into())),
            Some(("again", key)) => Some(Self::Again(key.into())),
            None if word == "older" => Some(Self::Older),
            None if word == "send" => Some(Self::Send),
            _ => None,
        }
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
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Hash)]
pub struct Block {
    pub look: Look,
    pub role: Role,
    /// Its identity among its siblings, across versions of the screen.
    pub key: Option<String>,
    pub press: Option<Press>,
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

    pub fn with(mut self, kid: impl Into<Node>) -> Self {
        self.kids.push(kid.into());
        self
    }

    pub fn all(mut self, kids: impl IntoIterator<Item = Node>) -> Self {
        self.kids.extend(kids);
        self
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
