//! The conversation's words as drawn, each read as markdown once and kept: a line that comes back into view, or stands still
//! while another one grows, is neither read nor laid out from nothing again. Without them a long message took no height for the
//! frame it came into view in, and pushed what he was reading.

use std::collections::HashMap;

use gpui_kit::component::text::TextViewState;
use gpui_kit::*;

/// The lines kept, far more than a window shows: the ones not drawn for longest go first.
const KEPT: usize = 400;

struct Text<S> {
    /// As the conversation says them: other words under the same key are read again.
    words: String,
    state: S,
    drawn: u64,
}

/// Each line's words by the line's own key (`State::line_key`), as `S` holds them drawn.
pub struct Texts<S = Entity<TextViewState>> {
    held: HashMap<usize, Text<S>>,
    draws: u64,
}

impl<S> Default for Texts<S> {
    fn default() -> Self {
        Self { held: HashMap::new(), draws: 0 }
    }
}

impl<S> Texts<S> {
    pub fn of(&self, key: usize) -> Option<&S> {
        self.held.get(&key).map(|text| &text.state)
    }

    /// Line `key` is about to be drawn saying `words`: what draws it is made the first time, and told of other words.
    pub fn ready(&mut self, key: usize, words: &str, make: impl FnOnce(&str) -> S, tell: impl FnOnce(&S, &str)) {
        self.draws += 1;
        if let Some(text) = self.held.get_mut(&key) {
            text.drawn = self.draws;
            if text.words != words {
                tell(&text.state, words);
                words.clone_into(&mut text.words);
            }
            return;
        }
        if self.held.len() >= KEPT {
            let mut drawn: Vec<u64> = self.held.values().map(|text| text.drawn).collect();
            // Half at once, so making room is rare.
            let (_, middle, _) = drawn.select_nth_unstable(KEPT / 2);
            let middle = *middle;
            self.held.retain(|_, text| text.drawn > middle);
        }
        self.held.insert(key, Text { words: words.to_owned(), state: make(words), drawn: self.draws });
    }
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;

    use super::{Texts, KEPT};

    #[test]
    fn a_line_is_read_once_until_it_says_something_else_and_the_ones_long_unseen_go() {
        let (made, told) = (RefCell::new(Vec::new()), RefCell::new(Vec::new()));
        let mut texts = Texts::<usize>::default();
        let mut draw = |key: usize, words: &str| {
            texts.ready(key, words, |_| { made.borrow_mut().push(key); key }, |state, words| told.borrow_mut().push((*state, words.to_owned())));
            (texts.of(key).copied(), texts.held.len())
        };
        draw(1, "one");
        draw(1, "one");
        draw(1, "one and more");
        draw(1, "one and more");
        assert_eq!((made.borrow().len(), told.borrow().clone()), (1, vec![(1, "one and more".to_owned())]));
        for key in 2..=KEPT + 40 {
            let (state, held) = draw(key, "");
            // The one always in view stays, and what is kept is bounded.
            assert!(state == Some(key) && held <= KEPT && draw(1, "one and more").0 == Some(1));
        }
        assert_eq!(made.borrow().iter().filter(|key| **key == 1).count(), 1);
        assert_eq!(draw(2, "").0, Some(2));
        assert_eq!(made.borrow().iter().filter(|key| **key == 2).count(), 2);
    }
}
