//! How the conversation's pane shares its width: the stream's reading column, and the steps drawer on its right
//! (visual-critic 7595fe80: opened inline, 60 steps pushed the « Réponse » card off screen). The drawer takes the room
//! right of the column; only when that room is short does the column move left, then narrow; only when even a narrowed
//! column would be unreadable does the drawer lie over the stream. Pure, so each width is tested apart from drawing.

/// The reading column at most (words per line stay readable on a wide screen), and at least beside an open drawer.
pub const READING: f32 = 760.0;
pub const READING_MIN: f32 = 400.0;
/// The pane's edge and the gap between column and drawer.
pub const EDGE: f32 = 24.0;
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

/// The pane `pane` px wide, its drawer open or not.
pub fn share(pane: f32, drawer: bool) -> Room {
    let pane = pane.max(0.0);
    let reading = READING.min(pane - 2.0 * EDGE).max(0.0);
    let left = ((pane - reading) / 2.0).max(EDGE.min(pane / 2.0));
    let closed = Room { left, right: (pane - left - reading).max(0.0), drawer: 0.0, over: false };
    if !drawer {
        return closed;
    }
    // The room right of the column, as it stands.
    let free = pane - (left + reading) - EDGE;
    if free >= DRAWER.0 {
        return Room { drawer: free.min(DRAWER.1), ..closed };
    }
    // The column's right edge at most beside the narrowest drawer: the column moved left first (its lines kept), then narrowed.
    let limit = pane - DRAWER.0 - EDGE;
    let moved = (limit - reading).max(EDGE);
    let narrowed = limit - moved;
    if narrowed < READING_MIN.min(reading) || narrowed <= 0.0 {
        return Room { drawer: pane.min(DRAWER.1), over: true, ..closed };
    }
    Room { left: moved, right: pane - moved - narrowed, drawer: DRAWER.0, over: false }
}

#[cfg(test)]
#[path = "room_test.rs"]
mod tests;
