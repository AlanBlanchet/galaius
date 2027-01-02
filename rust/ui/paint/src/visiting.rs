//! The lists of a project in a window: its board, what waits for him, his projects. What they do is the screen's own
//! (`galaius_screen::visit`), as in a browser; here is only what a window does for any of them.

use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;
use std::sync::Arc;

use galaius_screen::conversation::Part;
use galaius_screen::look::{Colour, Look, OPEN, WIDE};
use galaius_screen::node::Press;
use galaius_screen::places::Places;
use galaius_screen::visit::Visit;
use galaius_ui_core::client::Client;
use galaius_ui_core::platform::Here;
use gpui_kit::component::input::{InputEvent, TextareaState};
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::talking::{pictured, pictures, written, Desk, Do, Gives, Works};
use crate::Painter;

pub struct Visiting {
    visit: Visit<Here, Desk>,
    gives: Rc<dyn Gives>,
    /// Where he is in the list, and in what is open over it: at its top each time another thing opens.
    rows: ScrollHandle,
    over: ScrollHandle,
    open: Option<String>,
    field: Entity<TextareaState>,
    words: Rc<RefCell<String>>,
    works: Works,
    /// The pictures read so far, by their address; None: on their way, or not to be had.
    pictures: HashMap<String, Option<Arc<RenderImage>>>,
    /// Drawn in its dark colours.
    pub dark: bool,
    focus: FocusHandle,
    _asked: Task<()>,
    _typed: Subscription,
}

impl Drop for Visiting {
    fn drop(&mut self) {
        // What he answered and could still take back leaves now, and is told to the server though this is gone. The rest
        // ends here: each of its works holds the lists, which hold them.
        let before = self.works.borrow_mut().as_mut().map_or(0, |works| {
            works.retain(|work| !work.is_ready());
            works.len()
        });
        self.visit.leaves();
        self.works.take().into_iter().flatten().skip(before).for_each(Task::detach);
    }
}

impl Focusable for Visiting {
    fn focus_handle(&self, _: &App) -> FocusHandle {
        self.focus.clone()
    }
}

impl Visiting {
    /// `shown` read as `client`, and read again as long as this stands.
    pub fn new(shown: Places, here: Here, client: Option<Client<Here>>, gives: Rc<dyn Gives>, dark: bool, window: &mut Window, cx: &mut Context<Self>) -> Self {
        let (asks, asked) = async_channel::unbounded();
        let hint = shown.hint();
        let field = cx.new(|cx| TextareaState::new(window, cx).auto_grow(1, 8).submit_on_enter(true).placeholder(hint));
        let typed = cx.subscribe_in(&field, window, |view, field, event: &InputEvent, _, cx| match event {
            InputEvent::PressEnter { shift: false, .. } => view.visit.pressed(&Press::Send),
            InputEvent::Change => {
                let words = field.read(cx).value().to_string();
                if *view.words.borrow() != words {
                    view.words.replace(words);
                    view.visit.typed();
                }
            }
            _ => {}
        });
        let (words, works) = (Rc::<RefCell<String>>::default(), Rc::new(RefCell::new(Some(Vec::new()))));
        // Its rows are few: all of them are drawn, none is looked for by its place.
        let desk = Desk::new(asks, here.clone(), works.clone(), ListState::new(0, ListAlignment::Top, px(0.0)), Rc::default(), words.clone(), cx);
        let visit = Visit::new(here, desk, shown);
        let does = cx.spawn_in(window, async move |view, cx| {
            while let Ok(what) = asked.recv().await {
                if view.update_in(cx, |view, window, cx| view.does(what, window, cx)).is_err() {
                    break;
                }
            }
        });
        let view = Self { visit, gives, rows: ScrollHandle::new(), over: ScrollHandle::new(), open: None, field, words, works, pictures: HashMap::new(), dark, focus: cx.focus_handle(), _asked: does, _typed: typed };
        view.visit.begins(client);
        view
    }

    fn does(&mut self, what: Do, window: &mut Window, cx: &mut Context<Self>) {
        match what {
            Do::Writes(words) => self.field.update(cx, |field, cx| field.set_value(words, window, cx)),
            Do::Listens => self.field.update(cx, |field, cx| field.focus(window, cx)),
            Do::Copies(words) => cx.write_to_clipboard(ClipboardItem::new_string(words)),
            Do::Gone => {
                self.works.take();
                self.gives.clone().gone(window, cx);
            }
            // A list takes no file and hears no voice: whoever asks has none.
            Do::Picks(says) => drop(says.send(Vec::new())),
            Do::Hears(says) => drop(says.send(None)),
            // Every row is drawn from what the lists show now.
            Do::Rows(_) | Do::Draws | Do::End | Do::Shows(_) | Do::Moved | Do::Heard => {}
        }
        let open = self.visit.shown(|shown| shown.open.clone());
        if self.open != open {
            self.open = open;
            self.over = ScrollHandle::new();
        }
        cx.notify();
    }

    /// The picture at `address`, asked for the first time it is drawn.
    fn reads(&mut self, address: &str, cx: &mut Context<Self>) {
        if self.pictures.contains_key(address) {
            return;
        }
        // Not signed in yet: asked at a later drawing.
        let Some(asked) = self.visit.bytes(address) else { return };
        self.pictures.insert(address.to_owned(), None);
        let address = address.to_owned();
        pictured(asked, cx, move |view, ready| drop(view.pictures.insert(address, ready)));
    }
}

impl Render for Visiting {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        // Its own room, not the window's: it may stand beside other things.
        let own = f32::from(self.rows.bounds().size.width);
        let wide = if own > 0.0 { own } else { f32::from(window.viewport_size().width) } >= WIDE;
        let (look, still, head, rows, over, dock, bar) =
            self.visit.shown(|shown| (shown.rows(), shown.still(), shown.part(Part::Head), shown.part(Part::Rows), shown.part(Part::Over), shown.part(Part::Dock), shown.part(Part::Bar)));
        let shown: Vec<String> = pictures(&over).into_iter().chain(pictures(&rows)).collect();
        shown.iter().for_each(|address| self.reads(address, cx));
        let (visit, gives, held) = (self.visit.clone(), self.gives.clone(), Rc::new(self.pictures.clone()));
        let painter = Painter {
            wide,
            high: f32::from(window.viewport_size().height),
            dark: self.dark,
            pressed: Rc::new(move |press, _, _| visit.pressed(press)),
            goes: Rc::new(move |address, window, cx| gives.goes(address, window, cx)),
            field: written(self.field.clone(), wide, self.gives.clone()),
            picture: Rc::new(move |picture| held.get(&picture.address).cloned().flatten()),
        };
        let middle = |on: Div| div().w_full().flex().flex_col().items_center().child(on.w_full());
        let list = painter.holds(look).children(rows.iter().map(|row| painter.block(row)));
        let room = div().id("rows").size_full().track_scroll(&self.rows);
        // A list that scrolls inside its own columns fills its room; any other is read from its top down.
        let room = if still { room.overflow_hidden().child(list.size_full()) } else { room.overflow_y_scroll().child(middle(list)) };
        painter
            .holds(Look::Screen)
            .size_full()
            .font_family("Rubik")
            .track_focus(&self.focus)
            .on_key_down(cx.listener(|view, event: &KeyDownEvent, _, _| {
                if event.keystroke.key == "escape" {
                    view.visit.pressed(&Press::Shut);
                }
            }))
            .children(head.iter().map(|part| painter.block(part)))
            .child(div().relative().flex_1().min_h_0().child(room).when(!over.is_empty(), |on| {
                on.child(
                    div().id("over").absolute().inset_0().bg(painter.tint(Colour::Page)).overflow_y_scroll().track_scroll(&self.over).occlude().child(middle(painter.holds(Look::Over).max_w(px(OPEN)).children(over.iter().map(|part| painter.block(part))))),
                )
            }))
            .when(!dock.is_empty(), |on| on.child(middle(painter.holds(Look::Dock).max_w(px(OPEN)).children(dock.iter().map(|part| painter.block(part))))))
            .when(!wide, |on| on.child(painter.holds(Look::Bar).border_t_1().border_color(painter.tint(Colour::Line)).children(bar.iter().map(|part| div().flex_1().min_w_0().child(painter.block(part))))))
    }
}
