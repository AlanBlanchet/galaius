//! `galaius-paint FILE WIDTH HEIGHT LETTERS…`: a conversation's first read (its JSON) painted in a window, to look at it.

use std::borrow::Cow;
use std::rc::Rc;

use galaius_paint::Painter;
use galaius_screen::conversation::{Conversation, Facts, Older, Part};
use galaius_screen::look::{Look, WIDE};
use galaius_ui_core::api::StreamPage;
use gpui_kit::prelude::*;
use gpui_kit::*;

struct Shown {
    conversation: Conversation,
    rows: ScrollHandle,
}

impl Render for Shown {
    fn render(&mut self, window: &mut Window, _: &mut Context<Self>) -> impl IntoElement {
        let painter = Painter {
            wide: f32::from(window.viewport_size().width) >= WIDE,
            pressed: Rc::new(|press, _, cx| {
                if let galaius_screen::node::Press::Copy(key) = press {
                    cx.write_to_clipboard(ClipboardItem::new_string(key.clone()));
                }
            }),
            field: Rc::new(|field| div().text_color(rgb(galaius_screen::look::Colour::Quiet.value(false))).child(field.hint.clone()).into_any_element()),
        };
        let shown = &self.conversation;
        self.rows.scroll_to_bottom();
        painter
            .holds(Look::Screen)
            .size_full()
            .font_family("Rubik")
            .children(shown.part(Part::Head).iter().map(|part| painter.block(part)))
            .child(
                div().id("scroll").flex_1().min_h_0().overflow_y_scroll().track_scroll(&self.rows).child(
                    div().w_full().flex().flex_col().items_center().child(painter.holds(Look::Rows).w_full().children(shown.part(Part::Rows).iter().map(|row| painter.block(row)))),
                ),
            )
            .child(div().w_full().flex().flex_col().items_center().child(div().w_full().max_w(px(if painter.wide { 1134.0 } else { 9999.0 })).child(painter.holds(Look::Dock).child(painter.block(&shown.dock())))))
            .when(!painter.wide, |on| on.child(painter.holds(Look::Bar).children(shown.part(Part::Bar).iter().map(|part| painter.block(part)))))
    }
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let said: Vec<String> = std::env::args().skip(1).collect();
    let [file, wide, high, letters @ ..] = said.as_slice() else { return Err("galaius-paint FILE WIDTH HEIGHT LETTERS…".into()) };
    let page: StreamPage = serde_json::from_slice(&std::fs::read(file)?)?;
    let (wide, high): (f32, f32) = (wide.parse()?, high.parse()?);
    let letters = letters.iter().map(|face| std::fs::read(face).map(Cow::Owned)).collect::<Result<Vec<_>, _>>()?;
    let older = if page.events.older().is_some() { Older::More } else { Older::Whole };
    let conversation = Conversation { facts: Facts { title: "Galaius".into(), clock: 60, ..Facts::default() }, older, items: page.events.lines(true), ..Conversation::default() };
    gpui_kit::platform::application().with_assets(gpui_kit::assets::Assets).run(move |cx: &mut App| {
        if let Err(error) = cx.text_system().add_fonts(letters) {
            eprintln!("letters not read: {error}");
        }
        let options = WindowOptions { window_bounds: Some(WindowBounds::Windowed(Bounds { origin: Point::default(), size: size(px(wide), px(high)) })), ..WindowOptions::default() };
        gpui_kit::init(cx);
        let opened = cx.open_window(options, |_, cx| cx.new(|_| Shown { conversation, rows: ScrollHandle::new() }));
        cx.spawn(async move |cx| {
            if let Err(error) = opened.await {
                eprintln!("the window did not open: {error}");
                cx.update(|cx| cx.quit());
            }
        })
        .detach();
    });
    Ok(())
}
