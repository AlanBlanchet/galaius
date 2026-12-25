//! The rings that say how something stands: an arc running round what is at work, held dashes round what waits. The arc is
//! drawn once and turned where it lies in the frame already drawn: no view is built again for it.

use std::cell::RefCell;
use std::collections::HashMap;
use std::f32::consts::TAU;
use std::fmt::Write as _;
use std::sync::Arc;
use std::time::Duration;

use gpui_kit::prelude::*;
use gpui_kit::*;

/// One turn, and how often a second it moves: what plays without end stays cheap.
const TURN: Duration = Duration::from_millis(2400);
const STEPS: f32 = 20.0;
/// Where the arc begins, is whole and ends, in turns from the top.
const ARC: (f32, f32, f32) = (0.20, 0.62, 0.85);
/// The strokes its growing strength is made of.
const SHADES: usize = 24;
const TRACK: f32 = 0.22;
const DASHES: usize = 8;

/// The strokes `(from, to, strength)`, in turns, of a band `line` wide inside a square of `edge`.
fn band(edge: f32, line: f32, strokes: impl IntoIterator<Item = (f32, f32, f32)>) -> Arc<[u8]> {
    let (middle, radius) = (edge / 2.0, (edge - line) / 2.0);
    let at = |turn: f32| ((turn * TAU).sin().mul_add(radius, middle), (-(turn * TAU).cos()).mul_add(radius, middle));
    let mut out = format!(r#"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {edge} {edge}" fill="none" stroke="black" stroke-width="{line}">"#);
    for (from, to, strength) in strokes {
        let ((x, y), (to_x, to_y)) = (at(from), at(to));
        let _ = write!(out, r#"<path stroke-opacity="{strength:.4}" d="M{x:.3} {y:.3}A{radius} {radius} 0 {} 1 {to_x:.3} {to_y:.3}"/>"#, u8::from(to - from > 0.5));
    }
    out += "</svg>";
    out.into_bytes().into()
}

/// The arc's strokes: each lies over the ones before it and ends where they end, so no seam shows between two strengths.
fn arc() -> impl Iterator<Item = (f32, f32, f32)> {
    let (begins, whole, ends) = ARC;
    (1..=SHADES).map(move |shade| {
        let (before, now) = ((shade - 1) as f32 / SHADES as f32, shade as f32 / SHADES as f32);
        (begins + (whole - begins) * before, ends, 1.0 - (1.0 - now) / (1.0 - before))
    })
}

fn dashes() -> impl Iterator<Item = (f32, f32, f32)> {
    (0..DASHES).map(|dash| (dash as f32 / DASHES as f32, (dash as f32 + 2.0 / 3.0) / DASHES as f32, 1.0))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
enum Shape {
    Arc,
    Dashes,
}

/// `shape` as a picture, made once for each size it is drawn in.
fn drawn(shape: Shape, edge: f32, line: f32) -> Arc<[u8]> {
    thread_local!(static MADE: RefCell<HashMap<(Shape, u32, u32), Arc<[u8]>>> = RefCell::default());
    let made = || match shape {
        Shape::Arc => band(edge, line, arc()),
        Shape::Dashes => band(edge, line, dashes()),
    };
    MADE.with_borrow_mut(|held| held.entry((shape, edge.to_bits(), line.to_bits())).or_insert_with(made).clone())
}

/// How thick the band is of a ring `edge` wide.
fn line(edge: f32) -> f32 {
    if edge < 24.0 { 2.0 } else { (edge / 14.0).max(2.5).round() }
}

fn picture(shape: Shape, edge: f32, tint: Rgba) -> Svg {
    svg().data(&drawn(shape, edge, line(edge))).absolute().size_full().text_color(tint)
}

/// Round what is at work: its track, and the arc that runs on it.
pub fn working(edge: f32, tint: Rgba) -> Div {
    let arc = picture(Shape::Arc, edge, tint).with_timed_transformation(TimedTransformation::rotation(TURN, Transformation::default()).with_max_fps(STEPS));
    div().relative().flex_none().size(px(edge)).child(div().absolute().size_full().rounded_full().border(px(line(edge))).border_color(tint.alpha(TRACK))).child(arc)
}

/// Round what waits.
pub fn waiting(edge: f32, tint: Rgba) -> Div {
    div().relative().flex_none().size(px(edge)).child(picture(Shape::Dashes, edge, tint))
}

#[cfg(test)]
mod tests {
    use super::{arc, line, ARC, SHADES};

    #[test]
    fn the_arc_grows_evenly_to_its_whole_strength() {
        let mut seen = 0.0;
        for (at, (from, to, strength)) in arc().enumerate() {
            seen = seen + (1.0 - seen) * strength;
            assert!((seen - (at + 1) as f32 / SHADES as f32).abs() < 1e-4 && from < ARC.1 && to == ARC.2);
        }
        assert_eq!([16.0, 30.0, 34.0, 56.0].map(line), [2.0, 3.0, 3.0, 4.0]);
    }
}
