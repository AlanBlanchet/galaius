//! `room`'s tests: the column and the drawer at each pane width, its boundaries included.

use super::{share, Room, DRAWER, EDGE, READING, READING_MIN};

fn column(room: &Room, pane: f32) -> (f32, f32) {
    (room.left, room.left + room.reading(pane))
}

#[test]
fn closed_the_column_is_centred_and_never_wider_than_reading() {
    assert_eq!(share(1600.0, false), Room { left: 440.0, right: 440.0, drawer: 0.0, over: false });
    // Narrower than the column: the edges kept, the column fills the rest.
    let room = share(600.0, false);
    assert_eq!((room.left, room.reading(600.0)), (EDGE, 600.0 - 2.0 * EDGE));
    // A phone's edges are thinner.
    assert_eq!((share(390.0, false).left, share(390.0, false).reading(390.0)), (12.0, 366.0));
    // Degenerate panes never give a negative width.
    for pane in [0.0, 10.0, 47.0, -5.0] {
        for drawer in [false, true] {
            let room = share(pane, drawer);
            assert!(room.left >= 0.0 && room.right >= 0.0 && room.drawer >= 0.0 && room.reading(pane.max(0.0)) >= 0.0, "{pane} {drawer}: {room:?}");
        }
    }
}

#[test]
fn a_wide_pane_opens_the_drawer_without_moving_the_column() {
    // His 1920 screen, list 320 wide: 1600; a wider one; and the pane where the room right of the centred column is
    // exactly the narrowest drawer.
    let exact = READING + 2.0 * (DRAWER.0 + EDGE);
    for pane in [1600.0, 2240.0, exact] {
        let (closed, open) = (share(pane, false), share(pane, true));
        assert_eq!(column(&closed, pane), column(&open, pane), "{pane}");
        assert!(!open.over && (DRAWER.0..=DRAWER.1).contains(&open.drawer), "{pane}: {open:?}");
        assert!(column(&open, pane).1 + EDGE + open.drawer <= pane + 0.01, "{pane}: {open:?}");
    }
    assert_eq!(share(2240.0, true).drawer, DRAWER.1);
    assert_eq!(share(exact, true).drawer, DRAWER.0);
}

#[test]
fn a_middle_pane_slides_the_column_left_never_rewraps_it() {
    // 1280 window, list 320: 960. Closed, the column is already as wide as beside the drawer, centred; open, the same
    // width at the edge (visual-critic 7595fe80 round 3: 760 → 532 px in one frame re-wrapped every line).
    let (closed, open) = (share(960.0, false), share(960.0, true));
    assert!(!open.over);
    assert_eq!(closed.reading(960.0), 960.0 - DRAWER.0 - 2.0 * EDGE);
    assert_eq!(closed.left, (960.0 - closed.reading(960.0)) / 2.0);
    assert_eq!((open.left, open.drawer, open.reading(960.0)), (EDGE, DRAWER.0, closed.reading(960.0)));
    // A pane where sliding left is enough at full width.
    let pane = READING + DRAWER.0 + 2.0 * EDGE + 10.0;
    let open = share(pane, true);
    assert_eq!(open.reading(pane), READING);
    assert!(open.left < share(pane, false).left);
    assert!(column(&open, pane).1 + EDGE + open.drawer <= pane + 0.01);
}

#[test]
fn the_column_keeps_its_width_whether_the_drawer_is_open_or_not() {
    for pane in (0..3000).step_by(7).map(|pane| pane as f32) {
        let (closed, open) = (share(pane, false), share(pane, true));
        assert!((closed.reading(pane) - open.reading(pane)).abs() < 0.01, "{pane}: {closed:?} {open:?}");
        if !open.over {
            assert!(open.left >= EDGE - 0.01 && column(&open, pane).1 + EDGE + open.drawer <= pane + 0.01, "{pane}: {open:?}");
        }
    }
}

#[test]
fn a_narrow_pane_lays_the_drawer_over_the_stream() {
    // 720 window (the least), list 320: 400.
    let room = share(400.0, true);
    assert!(room.over);
    assert_eq!(column(&room, 400.0), column(&share(400.0, false), 400.0));
    assert_eq!(room.drawer, 400.0);
    // The boundary: the narrowed column just readable, then just not.
    let boundary = READING_MIN + DRAWER.0 + 2.0 * EDGE;
    assert!(!share(boundary, true).over);
    assert!(share(boundary - 1.0, true).over);
}
