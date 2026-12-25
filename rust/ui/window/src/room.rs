//! Where the conversation's reading column stands in its pane. Pure, so each width is tested apart from drawing.

/// The reading column at most: words per line stay readable on a wide screen.
pub const READING: f32 = 720.0;
/// The pane's edge.
pub const EDGE: f32 = 24.0;
/// The pane's edge on a phone.
const PHONE: (f32, f32) = (480.0, 12.0);

/// The column's insets from the pane's left and right edges, in px.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Room {
    pub left: f32,
    pub right: f32,
}

#[cfg(test)]
impl Room {
    /// The column's width.
    pub fn reading(&self, pane: f32) -> f32 {
        pane - self.left - self.right
    }
}

/// The column centred in a pane `pane` px wide.
pub fn share(pane: f32) -> Room {
    let pane = pane.max(0.0);
    let edge = if pane < PHONE.0 { PHONE.1 } else { EDGE };
    let side = ((pane - READING) / 2.0).max(edge.min(pane / 2.0));
    Room { left: side, right: side }
}

#[cfg(test)]
mod tests {
    use super::{share, Room, EDGE, READING};

    #[test]
    fn the_column_is_centred_and_never_wider_than_reading() {
        assert_eq!(share(1600.0), Room { left: 440.0, right: 440.0 });
        assert_eq!((share(600.0).left, share(600.0).reading(600.0)), (EDGE, 600.0 - 2.0 * EDGE));
        // A phone's edges are thinner.
        assert_eq!((share(390.0).left, share(390.0).reading(390.0)), (12.0, 366.0));
        for pane in [0.0f32, 10.0, 47.0, -5.0, 3000.0] {
            let room = share(pane);
            assert!(room.left >= 0.0 && (0.0..=READING).contains(&room.reading(pane.max(0.0))), "{pane}: {room:?}");
        }
    }
}
