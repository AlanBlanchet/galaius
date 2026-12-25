//! How the conversation's pane shares its width: the stream's reading column, and the steps drawer on its right
//! (visual-critic 7595fe80: opened inline, 60 steps pushed the « Réponse » card off screen). The drawer takes the room
//! right of the column; when that room is short the column slides left, its width kept; when the pane cannot hold a
//! readable column beside the drawer, the drawer lies over the stream. Pure, so each width is tested apart from drawing.

/// The reading column at most (words per line stay readable on a wide screen), and at least beside the drawer.
pub const READING: f32 = 720.0;
pub const READING_MIN: f32 = 400.0;
/// The pane's edge and the gap between column and drawer.
pub const EDGE: f32 = 24.0;
/// The pane's edge on a phone.
const PHONE: (f32, f32) = (480.0, 12.0);
/// The drawer's width, least and most.
pub const DRAWER: (f32, f32) = (380.0, 520.0);

/// Where the column and the drawer sit in a pane, in px.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Room {
    /// The column's insets from the pane's left and right edges.
    pub left: f32,
    pub right: f32,
    /// The drawer's width (0: closed).
    pub drawer: f32,
    /// The drawer lies over the stream (a pane too narrow for both).
    pub over: bool,
}

#[cfg(test)]
impl Room {
    /// The column's width.
    pub fn reading(&self, pane: f32) -> f32 {
        pane - self.left - self.right
    }
}

/// The pane `pane` px wide, its drawer open or not. The column is as wide either way (a press never re-wraps a line):
/// where both fit, as wide as beside the narrowest drawer, centred while the drawer is closed.
pub fn share(pane: f32, drawer: bool) -> Room {
    let pane = pane.max(0.0);
    let edge = if pane < PHONE.0 { PHONE.1 } else { EDGE };
    let beside = pane - DRAWER.0 - 2.0 * EDGE;
    let over = beside < READING_MIN;
    let reading = if over { READING.min(pane - 2.0 * edge) } else { READING.min(beside) }.max(0.0);
    let left = ((pane - reading) / 2.0).max(edge.min(pane / 2.0));
    let closed = Room { left, right: (pane - left - reading).max(0.0), drawer: 0.0, over: false };
    if !drawer {
        return closed;
    }
    if over {
        return Room { drawer: pane.min(DRAWER.1), over: true, ..closed };
    }
    // The room right of the centred column; short of the narrowest drawer, the column slides left beside it.
    let free = pane - (left + reading) - EDGE;
    if free >= DRAWER.0 {
        return Room { drawer: free.min(DRAWER.1), ..closed };
    }
    let left = pane - DRAWER.0 - EDGE - reading;
    Room { left, right: pane - left - reading, drawer: DRAWER.0, over: false }
}

#[cfg(test)]
#[path = "room_test.rs"]
mod tests;
