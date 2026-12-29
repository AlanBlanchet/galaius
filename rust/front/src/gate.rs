//! A `Gate`: one condition a run passes before it starts on this computer (`spawn_line.SpawnLine._admits`).  Gates
//! compose in the order they are asked; the first that holds says why.

use std::fmt;

/// Why a run may not start here now.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Hold {
    /// The agents' memory is past its soft limit (`memory::MemoryGate`).
    Memory,
    /// No place is free to it (`places::Places`).
    Places,
}

impl fmt::Display for Hold {
    fn fmt(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
        out.write_str(match self {
            Self::Memory => "memory",
            Self::Places => "places",
        })
    }
}

/// The run asking to start: its parent, whether it is first in line, and whether it gives way to one waiting there (it then
/// takes no place its parent gave back).
#[derive(Debug, Clone, Copy)]
pub struct Subject<'line> {
    pub parent: Option<&'line str>,
    pub first: bool,
    pub behind: bool,
}

pub trait Gate {
    /// Why `who` may not start now; None when this gate lets it.
    fn check(&mut self, who: &Subject<'_>) -> Option<Hold>;
}

/// Both, in order: the second is not asked (nor reads anything) when the first holds.
impl<A: Gate, B: Gate> Gate for (A, B) {
    fn check(&mut self, who: &Subject<'_>) -> Option<Hold> {
        self.0.check(who).or_else(|| self.1.check(who))
    }
}

/// A gate not set on this computer (no soft memory limit) holds nothing.
impl<G: Gate> Gate for Option<G> {
    fn check(&mut self, who: &Subject<'_>) -> Option<Hold> {
        self.as_mut()?.check(who)
    }
}

impl<G: Gate> Gate for &mut G {
    fn check(&mut self, who: &Subject<'_>) -> Option<Hold> {
        (**self).check(who)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Says(Option<Hold>, u32);

    impl Gate for Says {
        fn check(&mut self, _: &Subject<'_>) -> Option<Hold> {
            self.1 += 1;
            self.0
        }
    }

    #[test]
    fn the_first_gate_that_holds_answers_and_the_next_is_not_asked() {
        let who = Subject { parent: None, first: true, behind: false };
        let (mut memory, mut places) = (Says(Some(Hold::Memory), 0), Says(Some(Hold::Places), 0));
        assert_eq!((&mut memory, &mut places).check(&who), Some(Hold::Memory));
        assert_eq!((memory.1, places.1), (1, 0));
        assert_eq!((None::<Says>, places).check(&who), Some(Hold::Places));
        assert_eq!((Says(None, 0), Says(None, 0)).check(&who), None);
    }
}
