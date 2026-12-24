//! The desktop shell's tests: the icon a window manager shows.

use super::{Desktop, Shell};

#[test]
fn the_icon_draws_the_mark_on_its_tile() {
    let icon = Desktop::icon().expect("the icon draws");
    let at = |x: u32, y: u32| icon.get_pixel(x, y).0;
    // The tile's light ground near an edge, its rounded corner clear, the accent at the centre.
    assert_eq!(at(64, 6), [0xf8, 0xf5, 0xf7, 0xff]);
    assert_eq!(at(0, 0)[3], 0);
    let [red, green, blue, alpha] = at(64, 63);
    assert!(alpha == 0xff && red > 0xa0 && green < 0x40 && blue > 0x50, "{:?}", at(64, 63));
}
