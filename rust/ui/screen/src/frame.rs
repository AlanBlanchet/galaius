//! What stands around every screen of a project: the line at its top, the keys at the bottom of a phone, what is seldom asked.

use crate::look::Look;
use crate::node::{block, words, Block, Node};
use crate::sign::Sign;
use crate::words::{Language, Words as _};

/// A place one press away: its sign, its word, how many things are there, whether it is the one shown, what a press does.
pub struct Key {
    pub sign: Sign,
    pub says: &'static str,
    pub count: usize,
    pub lit: bool,
    pub on: Block,
}

/// Where the way back leads, and the list of all projects.
pub struct Ways {
    pub back: Block,
    pub projects: String,
}

pub(crate) fn counted(count: usize) -> Option<Node> {
    (count > 0).then(|| block(Look::Count).with(words(count.to_string())).into())
}

/// Whose screen it is, where it stands, and on a computer the other places.
pub fn head(language: Language, name: &str, state: Option<Node>, ways: Ways, keys: [Key; 4]) -> Block {
    block(Look::Head)
        .key("line")
        .with(Block { look: Look::HeadBack, ..ways.back }.named(language.back()).with(Node::Sign(Sign::Back, Look::KeySign)))
        .with(block(Look::HeadName).goes(ways.projects).named(language.projects()).with(block(Look::HeadWords).with(words(name))).with(Node::Sign(Sign::Down, Look::SmallSign)))
        .all(state)
        .all(keys.map(|key| Block { look: if key.lit { Look::HeadKeyLit } else { Look::HeadKey }, ..key.on }.with(Node::Sign(key.sign, Look::KeySign)).with(words(key.says)).all(counted(key.count)).into()))
}

/// The keys at the bottom of a phone, always there.
pub fn bar(language: Language, back: Block, keys: [Key; 4]) -> Vec<Block> {
    let mut bar = self::keys([Key { sign: Sign::Back, says: language.back(), count: 0, lit: false, on: back }], 0);
    bar.extend(self::keys(keys, 1));
    bar
}

/// `keys` of that bar, the first at place `from`.
pub fn keys<const N: usize>(keys: [Key; N], from: usize) -> Vec<Block> {
    let mut bar = Vec::with_capacity(N);
    for key in keys {
        bar.push(Block { look: if key.lit { Look::BarKeyLit } else { Look::BarKey }, ..key.on }.key(format!("bar-{}", from + bar.len())).with(block(Look::BarSigns).with(Node::Sign(key.sign, Look::KeySign)).all(counted(key.count))).with(words(key.says)));
    }
    bar
}

/// What is seldom asked, each on the page that has it: `project`'s own places where there is one, then `today`.
pub fn more(language: Language, project: Option<impl Fn(&str) -> String>, today: &str) -> Vec<Block> {
    let mut places = Vec::new();
    if let Some(place) = project {
        for (says, more) in [(language.meeting(), "&meet=1"), (language.files(), "&files="), (language.team(), "&team=1"), (language.settings(), "&settings=1")] {
            places.push((says, place(more)));
        }
    }
    places.push((language.usual(), today.to_owned()));
    let line = |(at, (says, address)): (usize, (&str, String))| {
        block(Look::ListKey).key(format!("more-{at}")).goes(address).with(block(Look::ListWords).with(block(Look::ListName).with(words(says)))).with(Node::Sign(Sign::More, Look::MoreSign))
    };
    places.into_iter().enumerate().map(line).collect()
}
