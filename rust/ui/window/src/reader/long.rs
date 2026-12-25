//! An element as tall as all it holds, which makes only what is in sight: the pages of a document, the rows of a table, in
//! whatever scrolls them.

use std::rc::Rc;

use gpui_kit::prelude::*;
use gpui_kit::*;

/// The part of the element in sight, from its own top, how wide it is, and how wide the place it is seen through.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Seen {
    pub top: f32,
    pub bottom: f32,
    pub width: f32,
    pub across: f32,
}

type Tall = Rc<dyn Fn(f32, &mut Window, &mut App) -> f32>;
type Make = Box<dyn FnOnce(Seen, &mut Window, &mut App) -> Vec<Placed>>;

/// What is in sight, each at its own place in the element.
pub type Placed = (Point<Pixels>, AnyElement);

pub struct Long {
    tall: Tall,
    make: Option<Make>,
    scroll: ScrollHandle,
    style: StyleRefinement,
}

/// `tall`: its height at a width; `make`: what is in sight of it in `scroll`.
pub fn long(scroll: &ScrollHandle, tall: impl Fn(f32, &mut Window, &mut App) -> f32 + 'static, make: impl FnOnce(Seen, &mut Window, &mut App) -> Vec<Placed> + 'static) -> Long {
    Long { tall: Rc::new(tall), make: Some(Box::new(make)), scroll: scroll.clone(), style: StyleRefinement::default() }
}

/// `make`'s one element over all of what holds it, kept at the top of what is in sight, `under` px below it. `tall` is told its height.
pub fn pinned(under: f32, make: impl FnOnce(&mut Window, &mut App) -> AnyElement + 'static, tall: impl FnOnce(f32) + 'static) -> impl IntoElement {
    canvas(
        move |bounds, window, cx| {
            let sight = window.content_mask().bounds;
            let mut made = make(window, cx);
            let height = made.layout_as_root(size(AvailableSpace::Definite(bounds.size.width), AvailableSpace::MinContent), window, cx).height;
            let top = (sight.top() - bounds.top() + px(under)).min(bounds.size.height - height).max(px(0.0));
            made.prepaint_at(bounds.origin + point(px(0.0), top), window, cx);
            tall(height.into());
            made
        },
        |_, mut made, window, cx| made.paint(window, cx),
    )
    .absolute()
    .top_0()
    .left_0()
    .size_full()
}

impl Styled for Long {
    fn style(&mut self) -> &mut StyleRefinement {
        &mut self.style
    }
}

impl Element for Long {
    type RequestLayoutState = ();
    type PrepaintState = Vec<Placed>;

    fn id(&self) -> Option<ElementId> {
        None
    }

    fn source_location(&self) -> Option<&'static std::panic::Location<'static>> {
        None
    }

    fn request_layout(&mut self, _: Option<&GlobalElementId>, _: Option<&InspectorElementId>, window: &mut Window, _: &mut App) -> (LayoutId, ()) {
        let mut style = Style::default();
        style.refine(&self.style);
        let tall = self.tall.clone();
        let layout = window.request_measured_layout(style, move |known, offered, window, cx| {
            let width = known.width.unwrap_or(match offered.width {
                AvailableSpace::Definite(width) => width,
                _ => px(0.0),
            });
            size(width, known.height.unwrap_or_else(|| px(tall(width.into(), window, cx))))
        });
        (layout, ())
    }

    fn prepaint(&mut self, _: Option<&GlobalElementId>, _: Option<&InspectorElementId>, bounds: Bounds<Pixels>, (): &mut (), window: &mut Window, cx: &mut App) -> Vec<Placed> {
        // Not the mask: what slides it sideways cuts that to its own ground.
        let (sight, across) = (self.scroll.bounds(), window.content_mask().bounds.size.width);
        let seen = Seen { top: (sight.top() - bounds.top()).into(), bottom: (sight.bottom() - bounds.top()).into(), width: bounds.size.width.into(), across: across.min(bounds.size.width).into() };
        let mut placed = self.make.take().map(|make| make(seen, window, cx)).unwrap_or_default();
        for (at, element) in &mut placed {
            element.prepaint_as_root(bounds.origin + *at, size(AvailableSpace::Definite(bounds.size.width), AvailableSpace::MinContent), window, cx);
        }
        placed
    }

    fn paint(&mut self, _: Option<&GlobalElementId>, _: Option<&InspectorElementId>, _: Bounds<Pixels>, (): &mut (), placed: &mut Vec<Placed>, window: &mut Window, cx: &mut App) {
        placed.iter_mut().for_each(|(_, element)| element.paint(window, cx));
    }
}
