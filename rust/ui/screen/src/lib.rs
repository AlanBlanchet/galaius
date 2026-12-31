//! A screen of galaius, described once. A painter turns the description into what its place draws: page elements in a
//! browser (`galaius-page`), GPUI elements in the installed app. A painter knows the few kinds of `Node` and the fields of
//! `Style`, never a screen: a new screen adds nothing to it.

pub mod conversation;
pub mod failure;
pub mod frame;
pub mod look;
pub mod node;
pub mod places;
pub mod prose;
pub mod sign;
mod step;
pub mod talk;
#[cfg(test)]
mod tried;
pub mod visit;
pub mod when;
pub mod words;
