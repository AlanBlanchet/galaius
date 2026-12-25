//! « Show me around »: what this page is for, then its places one after the other, each ringed where it stands with a card
//! beside it. Nothing on the page moves; a place that is not on it is passed over.

use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;

use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::kit::Drawn as _;
use crate::view::Galaius;
use crate::words::{fill, Language, Words as _};

/// The card's width, how far it stands from what it speaks of, and the ring around that.
const CARD: f32 = 320.0;
const APART: f32 = 16.0;
const RING: f32 = 4.0;
/// The height a card is given room for.
const TALL: f32 = 180.0;

/// A place of the page he can be shown.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Spot {
    Projects,
    Search,
    Agents,
    Box,
    Computer,
}

/// The order they are shown in.
const ORDER: [Spot; 5] = [Spot::Projects, Spot::Search, Spot::Agents, Spot::Box, Spot::Computer];

impl Spot {
    /// Its name, and what he does there.
    fn words(self, language: Language) -> (&'static str, &'static str) {
        match self {
            Self::Projects => (language.tour_projects(), language.tour_projects_says()),
            Self::Search => (language.tour_search(), language.tour_search_says()),
            Self::Agents => (language.launched_by_agents(), language.tour_agents_says()),
            Self::Box => (language.tour_box(), language.tour_box_says()),
            Self::Computer => (language.tour_computer(), language.tour_computer_says()),
        }
    }
}

/// Where each place stands, as last drawn.
#[derive(Clone, Default)]
pub struct Spots(Rc<RefCell<HashMap<Spot, Bounds<Pixels>>>>);

impl Spots {
    /// Put in an element (a `relative` one): its bounds are `spot`'s.
    pub fn at(&self, spot: Spot) -> impl IntoElement {
        let spots = self.0.clone();
        canvas(
            move |bounds, _, _| {
                spots.borrow_mut().insert(spot, bounds);
            },
            |_, _, _, _| {},
        )
        .absolute()
        .top_0()
        .left_0()
        .size_full()
    }

    fn shown(&self) -> Vec<(Spot, Bounds<Pixels>)> {
        let spots = self.0.borrow();
        ORDER.iter().filter_map(|spot| Some((*spot, *spots.get(spot)?))).collect()
    }
}

/// Where a card of `wide` by `TALL` stands beside `spot` in `room`: on its right, else under it, on its left, over it; else
/// at the bottom.
fn beside(spot: Bounds<Pixels>, wide: Pixels, room: Size<Pixels>) -> Point<Pixels> {
    let (tall, apart) = (px(TALL), px(APART));
    let within = |at: Pixels, long: Pixels, all: Pixels| at.min(all - apart - long).max(apart);
    let (x, y) = (within(spot.left(), wide, room.width), within(spot.top(), tall, room.height));
    if spot.right() + apart * 2.0 + wide <= room.width {
        point(spot.right() + apart, y)
    } else if spot.bottom() + apart * 2.0 + tall <= room.height {
        point(x, spot.bottom() + apart)
    } else if spot.left() >= apart * 2.0 + wide {
        point(spot.left() - apart - wide, y)
    } else if spot.top() >= apart * 2.0 + tall {
        point(x, spot.top() - apart - tall)
    } else {
        point(within(px(0.0), wide, room.width), room.height - apart - tall)
    }
}

impl Galaius {
    /// The tour from its first place.
    pub(crate) fn show_around(&mut self, cx: &mut Context<Self>) {
        // What is on the page now says so as it is drawn again.
        self.spots.0.borrow_mut().clear();
        (self.guiding, self.touring) = (false, Some(0));
        self.list_changed(cx);
        cx.notify();
    }

    fn tour_to(&mut self, at: Option<usize>, cx: &mut Context<Self>) {
        self.touring = at;
        cx.notify();
    }

    /// The place he is shown now, over the page.
    pub(crate) fn tour(&self, window: &mut Window, cx: &mut Context<Self>) -> Option<AnyElement> {
        let at = self.touring?;
        let shown = self.spots.shown();
        let Some((spot, bounds)) = shown.get(at).copied() else {
            window.request_animation_frame();
            return None;
        };
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let room = window.viewport_size();
        let (title, says) = spot.words(language);
        let ring = bounds.dilate(px(RING));
        let veil = |x: Pixels, y: Pixels, wide: Pixels, tall: Pixels| div().absolute().left(x).top(y).w(wide.max(px(0.0))).h(tall.max(px(0.0))).bg(black().opacity(0.45));
        let veils = [
            veil(px(0.0), px(0.0), room.width, ring.top()),
            veil(px(0.0), ring.bottom(), room.width, room.height - ring.bottom()),
            veil(px(0.0), ring.top(), ring.left(), ring.size.height),
            veil(ring.right(), ring.top(), room.width - ring.right(), ring.size.height),
        ];
        let wide = px(CARD).min(room.width - px(APART * 2.0));
        let place = beside(ring, wide, room);
        let last = at + 1 >= shown.len();
        let next = self.button("tour-next", if last { language.tour_done() } else { language.tour_next() }, true).h(px(36.0)).on_click(cx.listener(move |view, _: &ClickEvent, _, cx| view.tour_to((!last).then_some(at + 1), cx)));
        let before = (at > 0).then(|| self.button("tour-before", language.tour_before(), false).h(px(36.0)).on_click(cx.listener(move |view, _: &ClickEvent, _, cx| view.tour_to(Some(at - 1), cx))));
        let skip = (!last).then(|| self.link("tour-skip", language.tour_skip()).on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.tour_to(None, cx))));
        let card = div()
            .id("tour-card")
            .occlude()
            .on_click(|_, _, cx| cx.stop_propagation())
            .absolute()
            .left(place.x)
            .top(place.y)
            .w(wide)
            .p(size.s16)
            .flex()
            .flex_col()
            .gap(size.s8)
            .rounded(size.radius_container)
            .bg(colour.panel)
            .border_1()
            .border_color(colour.border)
            .shadow_lg()
            .child(div().text_size(size.caption).text_color(colour.text_weak).child(fill(&fill(language.step_of(), at + 1), shown.len())))
            .child(div().text_size(size.body).font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(title))
            .child(div().text_color(colour.text).child(says))
            .child(div().flex().items_center().gap(size.s8).children(skip).child(div().flex_1()).children(before).child(next));
        let ring = div().absolute().left(ring.left()).top(ring.top()).w(ring.size.width).h(ring.size.height).rounded(size.radius_control).border_2().border_color(colour.primary);
        let page = div().id("tour").occlude().absolute().top_0().left_0().size_full().on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.tour_to(None, cx))).children(veils).child(ring).child(card);
        Some(deferred(page).with_priority(3).into_any_element())
    }
}

#[cfg(test)]
mod tests {
    use super::{beside, APART, CARD, TALL};
    use gpui_kit::{px, size, Bounds, point, Pixels};

    #[test]
    fn the_card_stands_in_the_window_and_never_over_what_it_speaks_of() {
        let wide = |room: gpui_kit::Size<Pixels>| px(CARD).min(room.width - px(APART * 2.0));
        let spots = [(0.0, 60.0, 300.0, 700.0), (8.0, 10.0, 36.0, 36.0), (330.0, 760.0, 1090.0, 120.0), (1390.0, 10.0, 36.0, 36.0)];
        for (x, y, w, h) in spots {
            let room = size(px(1440.0), px(900.0));
            let spot = Bounds { origin: point(px(x), px(y)), size: size(px(w), px(h)) };
            let card = Bounds { origin: beside(spot, wide(room), room), size: size(wide(room), px(TALL)) };
            assert!(!card.intersects(&spot) && card.left() >= px(0.0) && card.top() >= px(0.0) && card.right() <= room.width && card.bottom() <= room.height, "{spot:?} {card:?}");
        }
        // No side has room: still whole in the window.
        let room = size(px(390.0), px(844.0));
        let spot = Bounds { origin: point(px(0.0), px(100.0)), size: size(px(390.0), px(700.0)) };
        let at = beside(spot, wide(room), room);
        assert!(at.x >= px(0.0) && at.x + wide(room) <= room.width && at.y + px(TALL) <= room.height);
    }
}
