//! The picture of the icon: the brand mark (a reticle ring, four ticks, the pupil, on its violet-to-cyan gradient) with a dot at
//! its lower right for the state, as `galaius.machine.tray.view.TrayPicture` draws it for the other systems.

use super::Shown;

type Colour = [f64; 3];

const GRADIENT: [Colour; 3] = [[167., 139., 250.], [139., 92., 246.], [34., 211., 238.]];
/// The working pupil and its ring: a brighter green than the dot, seen at 16 px.
const PULSE: Colour = [74., 222., 128.];
const WHITE: Colour = [255.; 3];
const FADED: f64 = 0.4;
/// The working icon's pulse: this many frames.
pub const FRAMES: usize = 6;
/// Each pixel is the mean of this many points a side.
const POINTS: usize = 4;

fn dot(shown: Shown) -> Colour {
    match shown {
        Shown::Connected | Shown::Working => [34., 197., 94.],
        Shown::Reconnecting => [245., 158., 11.],
        Shown::Paused | Shown::Off => [148., 163., 184.],
        Shown::Refused => [239., 68., 68.],
    }
}

/// The colour and the opacity at one point of the logo's 64-unit square.
fn point(shown: Shown, frame: usize, x: f64, y: f64) -> (Colour, f64) {
    let from_dot = (x - 49.).hypot(y - 49.);
    if from_dot <= 13.5 {
        let bar = |left: f64| (left..=left + 4.).contains(&x) && (43. ..=55.).contains(&y);
        // Two bars: paused on purpose, never mistaken for off.
        let white = from_dot > 11. || shown == Shown::Paused && (bar(43.5) || bar(50.5));
        return (if white { WHITE } else { dot(shown) }, 1.);
    }
    let from_centre = (x - 32.).hypot(y - 32.);
    // A tick is a line 5 wide with round ends, 9.5 long, from 2.5 to 12 of each side's middle.
    let tick = |along: f64, across: f64| (along - along.clamp(2.5, 12.)).hypot(across - 32.) <= 2.5;
    let marked = (from_centre - 21.).abs() <= 2.5 || from_centre <= 8.5 || tick(x, y) || tick(64. - x, y) || tick(y, x) || tick(64. - y, x);
    let along = ((x + y) / 128.).clamp(0., 1.) * 2.;
    let (first, last) = if along < 1. { (GRADIENT[0], GRADIENT[1]) } else { (GRADIENT[1], GRADIENT[2]) };
    let mixed = std::array::from_fn(|of| first[of] + (last[of] - first[of]) * along.fract());
    let under = match (marked, shown) {
        (true, Shown::Working) if from_centre <= 8.5 => (PULSE, 1.),
        (true, Shown::Off) => (mixed, FADED),
        (true, _) => (mixed, 1.),
        (false, _) => (mixed, 0.),
    };
    // A bright ring leaving the pupil and fading, one step per frame.
    let grown = 10.5 + frame as f64 * 1.3;
    if shown != Shown::Working || !(grown - 3.5..=grown).contains(&from_centre) {
        return under;
    }
    let over = (255. - 150. * frame as f64 / (FRAMES - 1) as f64) / 255.;
    let opacity = over + under.1 * (1. - over);
    (std::array::from_fn(|of| (PULSE[of] * over + under.0[of] * under.1 * (1. - over)) / opacity), opacity)
}

/// The picture `side` pixels wide, 32 bits a pixel: opacity, red, green, blue.
pub fn drawn(shown: Shown, frame: usize, side: usize) -> Vec<u8> {
    let step = 64. / (side * POINTS) as f64;
    let mut bytes = Vec::with_capacity(4 * side * side);
    for pixel in 0..side * side {
        let (mut colour, mut opacity) = ([0.; 3], 0.);
        for sample in 0..POINTS * POINTS {
            let at = |pixel: usize, sample: usize| ((pixel * POINTS + sample) as f64 + 0.5) * step;
            let (found, seen) = point(shown, frame, at(pixel % side, sample % POINTS), at(pixel / side, sample / POINTS));
            for of in 0..3 {
                colour[of] += found[of] * seen;
            }
            opacity += seen;
        }
        bytes.push((opacity * 255. / (POINTS * POINTS) as f64).round() as u8);
        bytes.extend(colour.map(|sum| if opacity > 0. { (sum / opacity).round() as u8 } else { 0 }));
    }
    bytes
}
