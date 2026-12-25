//! A file over the page, until he closes it: its name, the file, and the key that hands it over.

use std::rc::Rc;

use gpui_kit::assets::IconName;
use gpui_kit::prelude::*;
use gpui_kit::*;

use super::{File, Reader, With};
use crate::kit::Drawn;
use crate::theme::Theme;
use crate::words::Words as _;

const WIDE: f32 = 1120.0;

pub struct Closed;

pub struct Over {
    with: With,
    reader: Entity<Reader>,
    scroll: ScrollHandle,
}

impl EventEmitter<Closed> for Over {}

impl Drawn for Over {
    fn theme(&self) -> &Theme {
        &self.with.theme
    }
}

impl Over {
    pub fn new(file: File, with: With, window: &mut Window, cx: &mut Context<Self>) -> Self {
        let scroll = ScrollHandle::new();
        let reader = cx.new(|cx| Reader::new(file, with.clone(), scroll.clone(), Rc::default(), window, cx));
        cx.observe(&reader, |_, _, cx| cx.notify()).detach();
        Self { with, reader, scroll }
    }

    pub fn dress(&mut self, theme: Theme, language: crate::words::Language, cx: &mut Context<Self>) {
        (self.with.theme, self.with.language) = (theme.clone(), language);
        self.reader.update(cx, |reader, cx| reader.dress(theme, language, cx));
    }
}

impl Render for Over {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour) = (self.with.theme.size, self.with.theme.colour);
        let narrow = window.viewport_size().width <= size.phone;
        let edge = if narrow { px(0.0) } else { size.s16 };
        let name = self.reader.read(cx).file().name.clone();
        let save = self.reader.update(cx, |reader, cx| reader.save_key(cx));
        let card = div()
            .id("file")
            .occlude()
            .on_click(|_, _, cx| cx.stop_propagation())
            .size_full()
            .max_w(px(WIDE))
            .p(size.s16)
            .flex()
            .flex_col()
            .gap(size.s12)
            .when(!narrow, |card| card.rounded(size.radius_shell).border_1().border_color(colour.border).shadow_lg())
            .bg(colour.page)
            .child(
                div()
                    .flex()
                    .items_center()
                    .gap(size.s12)
                    .child(div().flex_1().min_w_0().truncate().font_family(self.with.theme.heading_font.clone()).text_size(size.heading).line_height(size.heading_line).text_color(colour.text_strong).child(name))
                    .child(self.glyph("close", IconName::X, self.with.language.close()).on_click(cx.listener(|_, _: &ClickEvent, _, cx| cx.emit(Closed)))),
            )
            .child(div().id("file-scroll").flex_1().min_h_0().overflow_y_scroll().track_scroll(&self.scroll).child(self.reader.clone()))
            .child(div().flex_none().flex().justify_end().child(save));
        div()
            .id("file-over")
            .occlude()
            .absolute()
            .top_0()
            .left_0()
            .size_full()
            .p(edge)
            .flex()
            .justify_center()
            .bg(black().opacity(0.45))
            .on_click(cx.listener(|_, _: &ClickEvent, _, cx| cx.emit(Closed)))
            .child(card)
    }
}
