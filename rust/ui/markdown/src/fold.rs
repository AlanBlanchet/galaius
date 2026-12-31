//! A label compared as its lowercase: `[Été]` finds `[été]: …`.

use std::hash::{Hash, Hasher};

#[derive(Debug, Clone, Copy)]
pub(crate) struct UniCase<S>(S);

impl<S> UniCase<S> {
    pub(crate) fn new(label: S) -> Self {
        Self(label)
    }
}

impl<S: AsRef<str>> UniCase<S> {
    fn small(&self) -> impl Iterator<Item = char> + '_ {
        self.0.as_ref().chars().flat_map(char::to_lowercase)
    }
}

impl<S: AsRef<str>> AsRef<str> for UniCase<S> {
    fn as_ref(&self) -> &str {
        self.0.as_ref()
    }
}

impl<S: AsRef<str>> PartialEq for UniCase<S> {
    fn eq(&self, other: &Self) -> bool {
        self.small().eq(other.small())
    }
}

impl<S: AsRef<str>> Eq for UniCase<S> {}

impl<S: AsRef<str>> Hash for UniCase<S> {
    fn hash<H: Hasher>(&self, state: &mut H) {
        self.small().for_each(|letter| letter.hash(state));
    }
}
