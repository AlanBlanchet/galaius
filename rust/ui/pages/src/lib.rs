//! A PDF's pages as pictures. The window asks for one page at a time at the size it is read (`Desk::ask`) and hears it back
//! in tiles (`Desk::heard`): the document is opened and drawn beside it, never on the thread that draws the window.

use hayro::hayro_interpret::InterpreterSettings;
use hayro::hayro_syntax::Pdf;
use hayro::vello_cpu::color::palette::css::WHITE;
use hayro::{render, PixmapSettings, RenderCache, RenderSettings};

#[cfg(not(target_family = "wasm"))]
mod native;
#[cfg(target_family = "wasm")]
pub mod web;

#[cfg(not(target_family = "wasm"))]
pub use native::Desk;
#[cfg(target_family = "wasm")]
pub use web::Desk;

/// A tile's side, in pixels: small enough that the graphics card takes several between two frames.
pub const TILE: usize = 512;
/// The most pixels a page is drawn with: past it, it is drawn at this and shown larger.
const PIXELS: f32 = 24e6;
/// The longest side it is drawn with.
const SIDE: f32 = 8192.0;
/// What the renderer keeps of the fonts and pictures of the pages it drew is let go after this many.
const KEPT: usize = 64;

/// A page's size, in points.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Shape {
    pub width: f32,
    pub height: f32,
}

/// A part of a page: its corner, its size, its rows of BGRA pixels, opaque.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Tile {
    pub x: usize,
    pub y: usize,
    pub width: usize,
    pub height: usize,
    pub pixels: Vec<u8>,
}

/// A page drawn, `scale` pixels to a point asked.
#[derive(Debug, Clone, PartialEq)]
pub struct Sheet {
    pub page: usize,
    pub scale: f32,
    pub width: usize,
    pub height: usize,
    pub tiles: Vec<Tile>,
}

/// What the desk says back.
#[derive(Debug, Clone, PartialEq)]
pub enum Heard {
    /// The document is open: its pages.
    Open(Vec<Shape>),
    /// It is no PDF, damaged beyond reading, or closed by a password.
    Unread,
    Drawn(Sheet),
    /// This page alone does not draw.
    Blank(usize),
}

/// An open document.
pub struct Book {
    pdf: Pdf,
}

impl Book {
    pub fn open(bytes: Vec<u8>) -> Option<Self> {
        Pdf::new(bytes).ok().filter(|pdf| !pdf.pages().is_empty()).map(|pdf| Self { pdf })
    }

    pub fn shapes(&self) -> Vec<Shape> {
        self.pdf.pages().iter().map(|page| page.render_dimensions()).map(|(width, height)| Shape { width, height }).collect()
    }
}

/// Draws the pages of one document, with what the pages before taught it.
pub struct Press<'a> {
    book: &'a Book,
    kept: RenderCache<'a>,
    drawn: usize,
}

impl<'a> Press<'a> {
    pub fn new(book: &'a Book) -> Self {
        Self { book, kept: RenderCache::new(), drawn: 0 }
    }

    /// Page `page` (from 0) at `scale` pixels a point, or as near as the most it is drawn with allows.
    pub fn draw(&mut self, page: usize, scale: f32) -> Option<Sheet> {
        let drawn = self.book.pdf.pages().get(page)?;
        let (width, height) = drawn.render_dimensions();
        let fits = fitting(width, height, scale)?;
        self.drawn += 1;
        if self.drawn % KEPT == 0 {
            self.kept = RenderCache::new();
        }
        let settings = PixmapSettings { x_scale: fits, y_scale: fits, bg_color: WHITE };
        let pixels = render(drawn, &self.kept, &InterpreterSettings::default(), &RenderSettings::default(), &settings);
        let (width, height) = (usize::from(pixels.width()), usize::from(pixels.height()));
        let mut tiles = cut(pixels.data_as_u8_slice(), width, height);
        tiles.iter_mut().flat_map(|tile| tile.pixels.chunks_exact_mut(4)).for_each(|pixel| pixel.swap(0, 2));
        Some(Sheet { page, scale, width, height, tiles })
    }
}

/// The scale a page of this size is drawn at when `scale` is asked; None: it has no size.
fn fitting(width: f32, height: f32, scale: f32) -> Option<f32> {
    let fits = scale.min(SIDE / width.max(height)).min((PIXELS / (width * height)).sqrt());
    (fits.is_finite() && width * fits >= 1.0 && height * fits >= 1.0).then_some(fits)
}

/// `pixels`, four bytes each, in tiles.
pub fn cut(whole: &[u8], width: usize, height: usize) -> Vec<Tile> {
    let corners = (0..height).step_by(TILE).flat_map(|y| (0..width).step_by(TILE).map(move |x| (x, y)));
    corners
        .map(|(x, y)| {
            let (wide, high) = (TILE.min(width - x), TILE.min(height - y));
            let mut pixels = Vec::with_capacity(wide * high * 4);
            for row in y..y + high {
                pixels.extend_from_slice(&whole[(row * width + x) * 4..][..wide * 4]);
            }
            Tile { x, y, width: wide, height: high, pixels }
        })
        .collect()
}

/// `whole` at half its width and height, each pixel the mean of the four it stands for (at an odd edge, of the ones there are).
pub fn halved(whole: &[u8], width: usize, height: usize) -> (Vec<u8>, usize, usize) {
    let (wide, high) = (width.div_ceil(2), height.div_ceil(2));
    let mut half = Vec::with_capacity(wide * high * 4);
    for y in 0..high {
        let (above, below) = (y * 2 * width, (y * 2 + 1).min(height - 1) * width);
        for x in 0..wide {
            let (left, right) = (x * 2, (x * 2 + 1).min(width - 1));
            let from = [above + left, above + right, below + left, below + right];
            half.extend((0..4).map(|byte| (from.iter().map(|at| whole[at * 4 + byte] as u16).sum::<u16>() / 4) as u8));
        }
    }
    (half, wide, high)
}

#[cfg(test)]
#[path = "lib_test.rs"]
mod tests;
