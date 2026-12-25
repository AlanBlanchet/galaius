//! A document's pages one under the other, in whatever scrolls them: their places are known at once, each is drawn as he
//! comes near it, at the screen's own sharpness, by a desk beside the window (`galaius_pages`). A picture is a document of one page, here from the start.

use std::cell::Cell;
use std::collections::{HashMap, HashSet};
use std::ops::Range;
use std::rc::Rc;
use std::sync::Arc;

use galaius_pages::{cut, halved, Desk, Heard, Shape, Sheet};
use gpui_kit::assets::IconName;
use gpui_kit::component::input::{Input, InputEvent, InputState};
use gpui_kit::component::Sizable as _;
use gpui_kit::prelude::*;
use gpui_kit::*;

use super::long::{long, pinned, Placed, Seen};
use super::says::Says as _;
use crate::kit::Drawn;
use crate::theme::Theme;
use crate::words::Language;

/// Between two pages, and beside them when they are fitted.
const GAP: f32 = 16.0;
const EDGE: f32 = 24.0;
/// The scale a page is read at when it is not seen whole: A4 at about 740 px.
const READING: f32 = 1.25;
const LEAST: f32 = 0.25;
const ZOOMS: [f32; 12] = [0.5, 0.67, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0];
/// How far past what is in sight pages are drawn ahead, and how far they are kept.
const AHEAD: f32 = 900.0;
const KEPT: f32 = 4000.0;
/// The most tiles that go to the graphics card in one frame.
const SENT: usize = 3;
/// A picture is halved for the graphics card until it is no longer than this.
const SMALLEST: usize = 1024;
/// The keys over the pages.
const BAR: f32 = 48.0;

/// What the pages said: it does not open.
pub struct Unread;

/// A page drawn, and the scale it was drawn at.
pub struct Page {
    scale: f32,
    width: f32,
    height: f32,
    tiles: Vec<Part>,
}

/// A part of a page: its place on it, and whether the graphics card has it.
struct Part {
    place: Bounds<f32>,
    picture: Arc<RenderImage>,
    sent: bool,
}

impl Page {
    fn of(sheet: Sheet) -> Self {
        let tiles = sheet.tiles.into_iter().filter_map(|tile| {
            let place = Bounds::new(point(tile.x as f32, tile.y as f32), size(tile.width as f32, tile.height as f32));
            let pixels = image::RgbaImage::from_raw(tile.width as u32, tile.height as u32, tile.pixels)?;
            Some(Part { place, picture: Arc::new(RenderImage::new(vec![image::Frame::new(pixels)])), sent: false })
        });
        Self { scale: sheet.scale, width: sheet.width as f32, height: sheet.height as f32, tiles: tiles.collect() }
    }

    /// A picture, in parts unless it moves, then its half, the half of that…: shown small, the least that is sharp is drawn.
    pub fn picture(picture: Arc<RenderImage>) -> Vec<Self> {
        let held = picture.size(0);
        let (wide, high) = (held.width.0.max(1) as usize, held.height.0.max(1) as usize);
        let (width, height) = (wide as f32, high as f32);
        match picture.as_bytes(0).filter(|_| picture.frame_count() == 1) {
            Some(pixels) => {
                let part = |pixels: &[u8], width, height| Self::of(Sheet { page: 0, scale: 0.0, width, height, tiles: cut(pixels, width, height) });
                let mut halves = vec![part(pixels, wide, high)];
                let mut last = (std::borrow::Cow::Borrowed(pixels), wide, high);
                while last.1.max(last.2) > SMALLEST {
                    let (half, wide, high) = halved(&last.0, last.1, last.2);
                    halves.push(part(&half, wide, high));
                    last = (half.into(), wide, high);
                }
                halves
            }
            None => vec![Self { scale: 0.0, width, height, tiles: vec![Part { place: Bounds::new(point(0.0, 0.0), size(width, height)), picture, sent: false }] }],
        }
    }
}

impl Page {
    /// What is in sight of it, drawn this wide and high at `top` of the pages. `sends`: how many new parts may still leave in
    /// this frame; `waits`: some wait for the next one.
    fn parts(&mut self, at: usize, top: f32, (width, height): (f32, f32), seen: Seen, sends: &mut usize, waits: &mut bool) -> Vec<Stateful<Img>> {
        let (across, down) = (width / self.width, height / self.height);
        let mut parts = Vec::new();
        for (tile, part) in self.tiles.iter_mut().enumerate() {
            let (from, high) = (part.place.origin.y * down, part.place.size.height * down);
            if top + from > seen.bottom || top + from + high < seen.top {
                continue;
            }
            // He scrolls, and the page fills under him.
            if !part.sent {
                if *sends == 0 {
                    *waits = true;
                    continue;
                }
                (*sends, part.sent) = (*sends - 1, true);
            }
            let picture = img(ImageSource::Render(part.picture.clone())).id(("tile", at * 1000 + tile)).absolute().object_fit(ObjectFit::Fill);
            parts.push(picture.left(px(part.place.origin.x * across)).top(px(from)).w(px(part.place.size.width * across)).h(px(high)));
        }
        parts
    }
}

pub struct Pages {
    theme: Theme,
    language: Language,
    /// None: a picture, whole from the start.
    desk: Option<Desk>,
    shapes: Vec<Shape>,
    /// Each page drawn; of a picture, it and its halves.
    drawn: HashMap<usize, Page>,
    /// The ones that do not draw.
    blank: HashSet<usize>,
    /// The one being drawn.
    out: Option<usize>,
    /// The scale he chose; None: fitted.
    zoom: Option<f32>,
    /// As last drawn: what was in sight, at what scale, and the page he is on.
    seen: Seen,
    last: f32,
    on: usize,
    field: Entity<InputState>,
    focus: FocusHandle,
    /// What scrolls the pages, and how much of its top other keys take.
    scroll: ScrollHandle,
    under: Rc<Cell<f32>>,
    _hears: Option<Task<()>>,
}

impl EventEmitter<Unread> for Pages {}

impl Drawn for Pages {
    fn theme(&self) -> &Theme {
        &self.theme
    }
}

/// The scale at which `shapes` fit a place this wide and high.
fn fitted(shapes: &[Shape], width: f32, height: f32, reading: f32) -> f32 {
    let most = |of: fn(&Shape) -> f32| shapes.iter().map(of).fold(1.0, f32::max);
    ((width - EDGE * 2.0) / most(|shape| shape.width)).min(reading.max((height - EDGE * 2.0) / most(|shape| shape.height))).max(LEAST)
}

/// Where each page begins under the keys, then where the last one ends.
fn places(shapes: &[Shape], scale: f32) -> Vec<f32> {
    let mut at = BAR + GAP / 2.0;
    let mut places = Vec::with_capacity(shapes.len() + 1);
    for shape in shapes {
        places.push(at);
        at += (shape.height * scale).round() + GAP;
    }
    places.push(at);
    places
}

/// The smallest of a picture's halves with a pixel for each of the `wide` it is shown with.
fn least(halves: &HashMap<usize, Page>, wide: f32) -> usize {
    (1..halves.len()).take_while(|at| halves[at].width >= wide).last().unwrap_or_default()
}

/// The pages between `top` and `bottom`.
fn between(places: &[f32], top: f32, bottom: f32) -> Range<usize> {
    let last = places.len().saturating_sub(1);
    let first = places.partition_point(|place| *place <= top).saturating_sub(1).min(last);
    first..places[..last].partition_point(|place| *place < bottom).max(first)
}

impl Pages {
    /// The pages of the document `bytes` are.
    pub fn open(bytes: Vec<u8>, theme: Theme, language: Language, scroll: ScrollHandle, under: Rc<Cell<f32>>, window: &mut Window, cx: &mut Context<Self>) -> Self {
        let (desk, heard) = Desk::open(bytes);
        let hears = cx.spawn(async move |pages, cx| {
            while let Ok(heard) = heard.recv().await {
                if pages.update(cx, |pages, cx| pages.hear(heard, cx)).is_err() {
                    return;
                }
            }
        });
        Self { desk: Some(desk), _hears: Some(hears), ..Self::new(theme, language, scroll, under, window, cx) }
    }

    /// One picture, whole.
    /// `dots`: the pixels it was drawn with for each of its own.
    pub fn picture(halves: Vec<Page>, dots: f32, theme: Theme, language: Language, scroll: ScrollHandle, under: Rc<Cell<f32>>, window: &mut Window, cx: &mut Context<Self>) -> Self {
        let shapes = halves.first().map(|page| Shape { width: page.width / dots, height: page.height / dots }).into_iter().collect();
        Self { shapes, drawn: halves.into_iter().enumerate().collect(), ..Self::new(theme, language, scroll, under, window, cx) }
    }

    fn new(theme: Theme, language: Language, scroll: ScrollHandle, under: Rc<Cell<f32>>, window: &mut Window, cx: &mut Context<Self>) -> Self {
        let field = cx.new(|cx| InputState::new(window, cx).default_value("1"));
        cx.subscribe(&field, |pages: &mut Self, field, event: &InputEvent, cx| {
            if matches!(event, InputEvent::PressEnter { .. }) {
                if let Ok(page) = field.read(cx).value().trim().parse::<usize>() {
                    pages.jump(page.saturating_sub(1), cx);
                }
            }
        })
        .detach();
        // Its pictures leave the graphics card with it.
        cx.on_release(|pages, cx| pages.drawn.drain().flat_map(|(_, page)| page.tiles).for_each(|tile| cx.drop_image(tile.picture, None))).detach();
        Self {
            theme,
            language,
            desk: None,
            shapes: Vec::new(),
            drawn: HashMap::new(),
            blank: HashSet::new(),
            out: None,
            zoom: None,
            seen: Seen { top: 0.0, bottom: 0.0, width: 0.0, across: 0.0 },
            last: 1.0,
            on: 0,
            field,
            focus: cx.focus_handle(),
            scroll,
            under,
            _hears: None,
        }
    }

    pub fn dress(&mut self, theme: Theme, language: Language) {
        (self.theme, self.language) = (theme, language);
    }

    fn hear(&mut self, heard: Heard, cx: &mut Context<Self>) {
        match heard {
            Heard::Open(shapes) => self.shapes = shapes,
            Heard::Unread => cx.emit(Unread),
            Heard::Blank(page) => {
                self.out = None;
                self.blank.insert(page);
            }
            Heard::Drawn(sheet) => {
                self.out = None;
                let page = sheet.page;
                if let Some(held) = self.drawn.insert(page, Page::of(sheet)) {
                    held.tiles.into_iter().for_each(|tile| cx.drop_image(tile.picture, None));
                }
            }
        }
        cx.notify();
    }

    fn scale(&self, width: f32, window: &Window) -> f32 {
        // A picture is never blown up by itself.
        let reading = if self.desk.is_some() { READING } else { 0.0 };
        let fitted = fitted(&self.shapes, width, f32::from(window.viewport_size().height) - BAR, reading);
        self.zoom.unwrap_or(if self.desk.is_some() { fitted } else { fitted.min(1.0) })
    }

    /// Scrolled so that `place` of the pages comes where `from` was.
    fn slide(&self, from: f32, place: f32) {
        let offset = self.scroll.offset();
        self.scroll.set_offset(point(offset.x, offset.y - px(place - from)));
    }

    /// To page `page`, right under the keys.
    fn jump(&mut self, page: usize, cx: &mut Context<Self>) {
        let places = places(&self.shapes, self.last);
        let Some(place) = places.get(page.min(self.shapes.len().saturating_sub(1))) else { return };
        self.slide(self.seen.top + self.under.get(), place - BAR);
        cx.notify();
    }

    /// He keeps the line he reads: the same spot of the same page.
    fn zoom_to(&mut self, zoom: Option<f32>, window: &Window, cx: &mut Context<Self>) {
        let before = places(&self.shapes, self.last);
        let top = self.seen.top + self.under.get() + BAR;
        self.zoom = zoom;
        let after = places(&self.shapes, self.scale(self.seen.across, window));
        if let (Some([from, end]), Some([to, last])) = (before.get(self.on..self.on + 2), after.get(self.on..self.on + 2)) {
            let within = (top - from) / (end - from);
            if top > before[0] {
                self.slide(top, to + within * (last - to));
            }
        }
        cx.notify();
    }

    fn step(&mut self, larger: bool, window: &Window, cx: &mut Context<Self>) {
        let now = self.last;
        let next = if larger { ZOOMS.iter().find(|zoom| **zoom > now + 0.01) } else { ZOOMS.iter().rev().find(|zoom| **zoom < now - 0.01) };
        if let Some(next) = next {
            self.zoom_to(Some(*next), window, cx);
        }
    }

    /// What is in sight, and the page to draw next.
    fn make(&mut self, seen: Seen, window: &mut Window, cx: &mut Context<Self>) -> Vec<Placed> {
        let (sharp, colour) = (window.scale_factor(), self.theme.colour);
        (self.seen, self.last) = (seen, self.scale(seen.width, window));
        let scale = self.last;
        let places = places(&self.shapes, scale);
        let middle = seen.top + self.under.get() + BAR + (seen.bottom - seen.top) / 3.0;
        let on = between(&places, middle, middle).start.min(self.shapes.len().saturating_sub(1));
        if self.on != on {
            self.on = on;
            let field = self.field.clone();
            window.defer(cx, move |window, cx| {
                if !field.read(cx).focus_handle(cx).is_focused(window) {
                    field.update(cx, |field, cx| field.set_value((on + 1).to_string(), window, cx));
                }
            });
        }
        // The pages far from him leave, and the graphics card with them.
        if self.desk.is_some() {
            let kept = between(&places, seen.top - KEPT, seen.bottom + KEPT);
            let far: Vec<usize> = self.drawn.keys().copied().filter(|page| !kept.contains(page)).collect();
            for tile in far.into_iter().filter_map(|page| self.drawn.remove(&page)).flat_map(|page| page.tiles) {
                cx.drop_image(tile.picture, Some(window));
            }
        }
        if let Some(desk) = self.desk.as_ref().filter(|_| self.out.is_none()) {
            let wanted = scale * sharp;
            let near = between(&places, seen.top - AHEAD, seen.bottom + AHEAD);
            let lacks = near.filter(|page| !self.blank.contains(page) && self.drawn.get(page).is_none_or(|drawn| drawn.scale != wanted));
            // The one he is on first, then the nearest, the next before the one behind.
            self.out = lacks.min_by_key(|page| if *page >= on { (page - on) * 2 } else { (on - page) * 2 + 1 });
            if let Some(page) = self.out {
                desk.draw(page, wanted);
            }
        }
        let (mut sends, mut waits) = (SENT, false);
        let ground = if self.desk.is_some() { rgb(0xffffff) } else { colour.panel };
        let placed = between(&places, seen.top, seen.bottom)
            .map(|at| {
                let shape = self.shapes[at];
                // As many of the screen's own pixels as were drawn, when it was drawn at this scale.
                let sized = |points: f32| ((points * scale * sharp).floor() / sharp).max(1.0);
                let (width, height) = (sized(shape.width), sized(shape.height));
                let left = (((seen.width - width) / 2.0).max(0.0) * sharp).round() / sharp;
                let drawn = if self.desk.is_some() { at } else { least(&self.drawn, width * sharp) };
                let tiles = self.drawn.get_mut(&drawn).map(|page| page.parts(drawn, places[at], (width, height), seen, &mut sends, &mut waits)).unwrap_or_default();
                let page = div().relative().w(px(width)).h(px(height)).bg(ground).shadow_sm().children(tiles);
                (point(px(left), px(places[at])), page.into_any_element())
            })
            .collect();
        if waits {
            let pages = cx.weak_entity();
            window.on_next_frame(move |_, cx| drop(pages.update(cx, |_, cx| cx.notify())));
        }
        placed
    }

    /// The keys over the pages: which one he is on, how large they are.
    fn bar(&self, cx: &mut Context<Self>) -> Div {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let level = if self.zoom.is_none() { language.fitted().to_owned() } else { format!("{} %", (self.last * 100.0).round()) };
        let key = |id: &'static str, icon: IconName, words: &'static str| self.glyph_of(id, icon, 16.0, colour.text_strong, words);
        div()
            .w_full()
            .h(px(BAR))
            .block_mouse_except_scroll()
            .flex()
            .items_center()
            .gap(size.s8)
            .bg(colour.page)
            .border_b_1()
            .border_color(colour.border_weak)
            .when(self.shapes.len() > 1, |bar| {
                bar.child(div().w(px(56.0)).h(px(32.0)).rounded(size.radius_control).border_1().border_color(colour.border_strong).bg(colour.panel).flex().items_center().child(Input::new(&self.field).small().appearance(false)))
                    .child(div().text_color(colour.text_weak).child(format!("/ {}", self.shapes.len())))
            })
            .child(div().flex_1())
            .child(key("smaller", IconName::Minus, language.smaller()).on_click(cx.listener(|pages, _: &ClickEvent, window, cx| pages.step(false, window, cx))))
            .child(
                div()
                    .id("level")
                    .h(px(36.0))
                    .min_w(px(56.0))
                    .px(size.s8)
                    .flex()
                    .items_center()
                    .justify_center()
                    .rounded(size.radius_control)
                    .cursor_pointer()
                    .hover(move |style| style.bg(colour.strong))
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(colour.text_strong)
                    .child(level)
                    .on_click(cx.listener(|pages, _: &ClickEvent, window, cx| pages.zoom_to(None, window, cx))),
            )
            .child(key("larger", IconName::Plus, language.larger()).on_click(cx.listener(|pages, _: &ClickEvent, window, cx| pages.step(true, window, cx))))
    }
}

impl Render for Pages {
    fn render(&mut self, _: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        if self.shapes.is_empty() {
            return div().p(self.theme.size.s16).text_color(self.theme.colour.text_weak).child(self.language.opening_file()).into_any_element();
        }
        let (tall, make, bar) = (cx.entity(), cx.entity(), cx.entity());
        // Wider than their place, they slide sideways.
        let widest = self.shapes.iter().map(|shape| shape.width).fold(0.0, f32::max);
        let wide = self.zoom.map_or(0.0, |zoom| widest * zoom + EDGE * 2.0);
        let pages = long(
            &self.scroll,
            move |width, window, cx| {
                let pages = tall.read(cx);
                places(&pages.shapes, pages.scale(width, window)).last().copied().unwrap_or_default()
            },
            move |seen, window, cx| make.update(cx, |pages, cx| pages.make(seen, window, cx)),
        );
        div()
            .relative()
            .w_full()
            .track_focus(&self.focus)
            .on_mouse_down(MouseButton::Left, cx.listener(|pages, _: &MouseDownEvent, window, cx| window.focus(&pages.focus, cx)))
            .on_key_down(cx.listener(|pages, event: &KeyDownEvent, window, cx| {
                if !pages.focus.is_focused(window) {
                    return;
                }
                match event.keystroke.key.as_str() {
                    "+" | "=" => pages.step(true, window, cx),
                    "-" => pages.step(false, window, cx),
                    "0" => pages.zoom_to(None, window, cx),
                    _ => return,
                }
                cx.stop_propagation();
            }))
            .child(div().id("pages").w_full().overflow_x_scroll().restrict_scroll_to_axis().child(pages.w_full().min_w(px(wide))))
            .child(pinned(self.under.get(), move |_, cx| bar.update(cx, |pages, cx| pages.bar(cx)).into_any_element(), |_| {}))
            .into_any_element()
    }
}

#[cfg(test)]
mod tests {
    use super::{between, fitted, places, Shape, BAR, GAP};

    const A4: Shape = Shape { width: 595.0, height: 842.0 };

    #[test]
    fn a_page_fits_its_place_and_stays_readable() {
        // Whole on a tall screen, else read at the reading scale, never wider than its place.
        assert_eq!(fitted(&[A4], 2000.0, 1700.0, 1.25), 1652.0 / 842.0);
        assert_eq!(fitted(&[A4], 960.0, 800.0, 1.25), 1.25);
        assert_eq!(fitted(&[A4], 390.0, 800.0, 1.25), 342.0 / 595.0);
        assert_eq!(fitted(&[A4], 0.0, 0.0, 1.25), 0.25);
    }

    #[test]
    fn the_pages_in_sight_are_found_by_their_places() {
        let places = places(&[A4, A4, Shape { width: 842.0, height: 595.0 }], 1.0);
        let first = BAR + GAP / 2.0;
        assert_eq!(places, [first, first + 842.0 + GAP, first + (842.0 + GAP) * 2.0, first + (842.0 + GAP) * 2.0 + 595.0 + GAP]);
        assert_eq!([between(&places, -50.0, 100.0), between(&places, 500.0, 1200.0), between(&places, 950.0, 960.0), between(&places, 2300.0, 9000.0)], [0..1, 0..2, 1..2, 2..3]);
        assert_eq!((between(&places, 1e6, 2e6), between(&[], 0.0, 9.0), between(&[first], 0.0, 9.0)), (3..3, 0..0, 0..0));
    }
}
