//! A conversation in a window: what it does is the screen's own (`galaius_screen::talk`), as in a browser; here is only what
//! a window does for any of them. Its rows are drawn as they come into view, each found again by its key.

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::ops::Range;
use std::rc::Rc;
use std::sync::Arc;
use std::time::Duration;

use futures_channel::oneshot;
use galaius_screen::conversation::{Conversation, Over, Part};
use galaius_screen::look::{Colour, Look, WIDE};
use galaius_screen::node::{Block, Press};
use galaius_screen::talk::{Place, Talk};
use galaius_ui_core::client::Client;
use galaius_ui_core::platform::{Clock, Here, Pending, Store as _};
use gpui_kit::component::input::{InputEvent, Textarea, TextareaState};
use gpui_kit::prelude::*;
use gpui_kit::*;
use web_time::{SystemTime, UNIX_EPOCH};

use crate::Painter;

/// This many rows from its first one, he is near its top.
const AHEAD: usize = 8;
/// Nearer its end than this, he reads the end.
const END: Pixels = px(24.0);
/// Rows drawn out of sight, above and under what he sees.
const BEYOND: Pixels = px(800.0);

/// What the program the window belongs to does for it.
pub trait Gives: 'static {
    /// An address of the app, or of a file, opened where this program opens them.
    fn goes(&self, address: &str, window: &mut Window, cx: &mut App);
    /// The files he picks, each its name and its bytes.
    fn picks(&self, cx: &mut App) -> Pending<Vec<(String, Vec<u8>)>>;
    /// It is not his to read any more.
    fn gone(&self, window: &mut Window, cx: &mut App);
    /// His voice from now to `heard`, as a WAV; None: no microphone.
    fn hears(&self, _: &mut App) -> Pending<Option<Vec<u8>>> {
        Box::pin(std::future::ready(None))
    }
    fn heard(&self, _: &mut App) {}
    /// What the clipboard holds that is no words, taken as files: whether there was any.
    fn pastes(&self, _: &ClipboardItem, _: &mut App) -> bool {
        false
    }
}

/// What the conversation asks of the window, done once what asked is over: it asks in the middle of its own changes.
pub(crate) enum Do {
    Rows(Vec<Block>),
    Draws,
    Writes(String),
    Listens,
    Copies(String),
    End,
    Shows(String),
    Moved,
    Picks(oneshot::Sender<Vec<(String, Vec<u8>)>>),
    Hears(oneshot::Sender<Option<Vec<u8>>>),
    Heard,
    Gone,
}

/// The window's clock.
#[derive(Clone)]
pub struct Timer(BackgroundExecutor);

impl Clock for Timer {
    fn rest(&self, time: Duration) -> Pending<()> {
        Box::pin(self.0.timer(time))
    }
}

pub(crate) struct Desk {
    asks: async_channel::Sender<Do>,
    foreground: ForegroundExecutor,
    beside: BackgroundExecutor,
    here: Here,
    /// What it does goes on as long as the window shows it, never after.
    works: Works,
    list: ListState,
    /// The key of each row, and the words in the box, as they are drawn.
    keys: Rc<RefCell<Vec<Option<String>>>>,
    words: Rc<RefCell<String>>,
}

pub(crate) type Works = Rc<RefCell<Option<Vec<Task<()>>>>>;

impl Desk {
    /// What a view gives the screen it shows: `asks` is done by the view, `works` goes on as long as it stands, `list` and
    /// `keys` are the rows it draws as they come into view (none: it draws them all), `words` what its box holds.
    pub(crate) fn new<V>(asks: async_channel::Sender<Do>, here: Here, works: Works, list: ListState, keys: Rc<RefCell<Vec<Option<String>>>>, words: Rc<RefCell<String>>, cx: &Context<V>) -> Self {
        Self { asks, foreground: cx.foreground_executor().clone(), beside: cx.background_executor().clone(), here, works, list, keys, words }
    }

    fn asks(&self, what: Do) {
        // Closed: the window is gone, and what is asked of it with it.
        let _ = self.asks.try_send(what);
    }
}

/// Whether its first line, then its last one, is in his sight.
fn ends(list: &ListState) -> (bool, bool) {
    let (top, count) = (list.logical_scroll_top(), list.item_count());
    let last = count.checked_sub(1).map(|last| list.bounds_for_item(last));
    let end = list.viewport_bounds().bottom() + END;
    (top.item_ix == 0 && top.offset_in_item <= px(1.0), list.is_following_tail() || last.is_none_or(|last| last.is_some_and(|last| last.bottom() <= end)))
}

impl Place for Desk {
    type Clock = Timer;

    fn clock(&self) -> Timer {
        Timer(self.beside.clone())
    }

    fn now(&self) -> f64 {
        SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64()
    }

    fn runs(&self, work: Pending<()>) {
        if let Some(works) = self.works.borrow_mut().as_mut() {
            works.retain(|work| !work.is_ready());
            works.push(self.foreground.spawn(work));
        }
    }

    fn draws(&self, part: Part, blocks: &[Block]) {
        self.asks(if part == Part::Rows { Do::Rows(blocks.to_vec()) } else { Do::Draws });
    }

    /// A window has no address: what stands over it is drawn, and Escape leaves it.
    fn stands(&self, _: &str) {}

    fn picks(&self) -> Pending<Vec<(String, Vec<u8>)>> {
        let (says, said) = oneshot::channel();
        self.asks(Do::Picks(says));
        Box::pin(async move { said.await.unwrap_or_default() })
    }

    fn gone(&self) {
        self.asks(Do::Gone);
    }

    fn near_top(&self) -> bool {
        self.list.item_count() > 0 && self.list.logical_scroll_top().item_ix < AHEAD
    }

    fn to_end(&self) {
        self.asks(Do::End);
    }

    fn ends(&self) -> (bool, bool) {
        ends(&self.list)
    }

    fn first_seen(&self) -> Option<String> {
        self.keys.borrow().get(self.list.logical_scroll_top().item_ix).cloned().flatten()
    }

    fn shows(&self, key: &str) {
        self.asks(Do::Shows(key.to_owned()));
    }

    fn hears(&self) -> Pending<Option<Vec<u8>>> {
        let (says, said) = oneshot::channel();
        self.asks(Do::Hears(says));
        Box::pin(async move { said.await.ok().flatten() })
    }

    fn heard(&self) {
        self.asks(Do::Heard);
    }

    fn copies(&self, words: &str) {
        self.asks(Do::Copies(words.to_owned()));
    }

    fn written(&self) -> String {
        self.words.borrow().clone()
    }

    fn writes(&self, words: &str) {
        words.clone_into(&mut self.words.borrow_mut());
        self.asks(Do::Writes(words.to_owned()));
    }

    fn listens(&self) {
        self.asks(Do::Listens);
    }

    fn kept(&self, name: &str) -> Option<String> {
        String::from_utf8(self.here.read(&file(name))?).ok()
    }

    fn keeps(&self, name: &str, words: Option<&str>) {
        match words {
            // A disk that takes nothing keeps nothing: his words are still in the box.
            Some(words) => drop(self.here.write(&file(name), words.as_bytes())),
            None => self.here.remove(&file(name)),
        }
    }
}

/// The file kept under `name`, whatever is in it.
fn file(name: &str) -> String {
    let plain: String = name.chars().map(|letter| if letter.is_ascii_alphanumeric() || letter == '-' { letter } else { '_' }).collect();
    format!("{plain}.txt")
}

/// The rows of `was` that are others in `now`, and how many stand in their place: the smallest change between the two.
fn changed(was: &[Block], now: &[Block]) -> (Range<usize>, usize) {
    let same = was.iter().zip(now).take_while(|(was, now)| was == now).count();
    let end = was[same..].iter().rev().zip(now[same..].iter().rev()).take_while(|(was, now)| was == now).count();
    (same..was.len() - end, now.len() - end - same)
}

/// The letters its words are drawn in, given once to the program's text system.
pub fn letters() -> Vec<std::borrow::Cow<'static, [u8]>> {
    [include_bytes!("../letters/Rubik-400.ttf").as_slice(), include_bytes!("../letters/Rubik-500.ttf"), include_bytes!("../letters/Rubik-600.ttf"), include_bytes!("../letters/Rubik-700.ttf"), include_bytes!("../letters/code/regular.ttf")].map(Into::into).to_vec()
}

pub struct Talking {
    talk: Talk<Here, Desk>,
    gives: Rc<dyn Gives>,
    rows: Rc<Vec<Block>>,
    keys: Rc<RefCell<Vec<Option<String>>>>,
    list: ListState,
    over: ScrollHandle,
    field: Entity<TextareaState>,
    words: Rc<RefCell<String>>,
    works: Works,
    /// The pictures read so far, by their address; None: on their way, or not to be had.
    pictures: HashMap<String, Option<Arc<RenderImage>>>,
    moved: Rc<Cell<bool>>,
    /// Drawn in its dark colours.
    pub dark: bool,
    focus: FocusHandle,
    _asked: Task<()>,
    _typed: Subscription,
}

impl Drop for Talking {
    fn drop(&mut self) {
        // Each of them holds the conversation, which holds them.
        self.works.take();
    }
}

impl Focusable for Talking {
    fn focus_handle(&self, _: &App) -> FocusHandle {
        self.focus.clone()
    }
}

impl Talking {
    /// `shown` read as `client`, and followed as long as this stands.
    pub fn new(shown: Conversation, here: Here, client: Option<Client<Here>>, gives: Rc<dyn Gives>, dark: bool, window: &mut Window, cx: &mut Context<Self>) -> Self {
        let (asks, asked) = async_channel::unbounded();
        let hint = shown.hint();
        let field = cx.new(|cx| TextareaState::new(window, cx).auto_grow(1, 8).submit_on_enter(true).placeholder(hint));
        let typed = cx.subscribe_in(&field, window, |view, field, event: &InputEvent, _, cx| match event {
            InputEvent::PressEnter { shift: false, .. } => view.talk.pressed(&Press::Send),
            InputEvent::Change => {
                let words = field.read(cx).value().to_string();
                if *view.words.borrow() != words {
                    view.words.replace(words);
                    view.talk.typed();
                }
            }
            _ => {}
        });
        let list = ListState::new(0, ListAlignment::Bottom, BEYOND);
        list.set_follow_mode(FollowMode::Tail);
        let moved = Rc::new(Cell::new(false));
        list.set_scroll_handler({
            let (asks, moved) = (asks.clone(), moved.clone());
            // One word for the many of one gesture.
            move |_, _, _| if !moved.replace(true) { drop(asks.try_send(Do::Moved)) }
        });
        let (keys, words, works) = (Rc::<RefCell<Vec<_>>>::default(), Rc::<RefCell<String>>::default(), Rc::new(RefCell::new(Some(Vec::new()))));
        let rows = shown.part(Part::Rows);
        let desk = Desk::new(asks, here.clone(), works.clone(), list.clone(), keys.clone(), words.clone(), cx);
        let talk = Talk::new(here, desk, shown);
        let does = cx.spawn_in(window, async move |view, cx| {
            while let Ok(what) = asked.recv().await {
                if view.update_in(cx, |view, window, cx| view.does(what, window, cx)).is_err() {
                    break;
                }
            }
        });
        let mut view = Self { talk, gives, rows: Rc::default(), keys, list, over: ScrollHandle::new(), field, words, works, pictures: HashMap::new(), moved, dark, focus: cx.focus_handle(), _asked: does, _typed: typed };
        view.takes(rows);
        view.talk.begins(client);
        view
    }

    /// `rows` in place of those shown: what did not change is not measured again, and what he reads stays under his eyes.
    fn takes(&mut self, rows: Vec<Block>) {
        let (range, count) = changed(&self.rows, &rows);
        if !range.is_empty() || count > 0 {
            self.keys.replace(rows.iter().map(|row| row.key.clone()).collect());
            self.list.splice(range, count);
            self.rows = Rc::new(rows);
        }
    }

    /// Where he stands among the rows is known once they are laid out.
    fn settles(&self, window: &mut Window, cx: &mut Context<Self>) {
        cx.on_next_frame(window, |_, window, cx| cx.on_next_frame(window, |view, _, _| view.talk.moved()));
    }

    fn does(&mut self, what: Do, window: &mut Window, cx: &mut Context<Self>) {
        match what {
            Do::Rows(rows) => {
                self.takes(rows);
                self.settles(window, cx);
            }
            Do::Draws => {}
            Do::Writes(words) => self.field.update(cx, |field, cx| field.set_value(words, window, cx)),
            Do::Listens => self.field.update(cx, |field, cx| field.focus(window, cx)),
            Do::Copies(words) => cx.write_to_clipboard(ClipboardItem::new_string(words)),
            Do::End => {
                self.list.scroll_to_end();
                self.list.set_follow_mode(FollowMode::Tail);
                self.settles(window, cx);
            }
            Do::Shows(key) => {
                let at = self.keys.borrow().iter().position(|row| row.as_deref() == Some(&key));
                if let Some(item_ix) = at {
                    // A line that comes does not take him back to the end.
                    self.list.pause_following_tail();
                    self.list.scroll_to(ListOffset { item_ix, offset_in_item: px(0.0) });
                    self.settles(window, cx);
                }
            }
            Do::Moved => {
                self.moved.set(false);
                self.talk.moved();
            }
            Do::Picks(says) => {
                let picked = self.gives.picks(cx);
                cx.foreground_executor().spawn(async move { drop(says.send(picked.await)) }).detach();
            }
            Do::Hears(says) => {
                let sound = self.gives.hears(cx);
                cx.foreground_executor().spawn(async move { drop(says.send(sound.await)) }).detach();
            }
            Do::Heard => self.gives.heard(cx),
            Do::Gone => {
                self.takes(Vec::new());
                self.works.take();
                self.gives.clone().gone(window, cx);
            }
        }
        cx.notify();
    }

    /// The picture at `address`, asked for the first time it is drawn.
    fn reads(&mut self, address: &str, cx: &mut Context<Self>) {
        if self.pictures.contains_key(address) {
            return;
        }
        // Not signed in yet: asked at a later drawing.
        let Some(asked) = self.talk.bytes(address) else { return };
        self.pictures.insert(address.to_owned(), None);
        let address = address.to_owned();
        pictured(asked, cx, move |view, ready| drop(view.pictures.insert(address, ready)));
    }

    /// Its project, once whoever opened it knows it.
    pub fn belongs(&self, project: Option<galaius_screen::conversation::Project>) {
        self.talk.belongs(project);
    }

    /// What stands over it is what `query` names, as its address would.
    pub fn stands(&self, query: &str) {
        self.talk.stands(Over::of(query), true);
    }

    /// Files he let go on the window, or pasted; None: one that cannot be read.
    pub fn adds(&self, files: Vec<(String, Option<Vec<u8>>)>) {
        self.talk.joins(files);
    }
}

/// The picture `asked` gives, made ready beside the drawing: what shows it takes its height at once. `keeps` has it once it
/// is; None: not to be had.
pub(crate) fn pictured<V: 'static>(asked: Pending<Result<Vec<u8>, galaius_ui_core::client::Error>>, cx: &mut Context<V>, keeps: impl FnOnce(&mut V, Option<Arc<RenderImage>>) + 'static) {
    cx.spawn(async move |view, cx| {
        let Ok(bytes) = asked.await else { return };
        let Ok((drawer, beside)) = view.update(cx, |_, cx| (cx.svg_renderer(), cx.background_executor().clone())) else { return };
        let ready = beside.spawn(async move { kind(&bytes).and_then(|kind| Image::from_bytes(kind, bytes).to_image_data(drawer).ok()) }).await;
        let _ = view.update(cx, |view, cx| {
            keeps(view, ready);
            cx.notify();
        });
    })
    .detach();
}

/// The box he writes in, as a painter draws it: the room around his words is the look's, the box brings none of its own.
pub(crate) fn written(field: Entity<TextareaState>, wide: bool, gives: Rc<dyn Gives>) -> Rc<dyn Fn(&galaius_screen::node::Field) -> AnyElement> {
    Rc::new(move |of| {
        let ((size, line, _), gives) = (of.look.style(wide).letters, gives.clone());
        Textarea::new(&field).appearance(false).p_0().text_size(px(size)).line_height(px(line)).on_paste(move |item, _, cx| gives.pastes(item, cx)).into_any_element()
    })
}

/// What kind of picture `bytes` are, by how they begin.
fn kind(bytes: &[u8]) -> Option<ImageFormat> {
    match bytes {
        [0x89, b'P', b'N', b'G', ..] => Some(ImageFormat::Png),
        [0xff, 0xd8, 0xff, ..] => Some(ImageFormat::Jpeg),
        [b'G', b'I', b'F', b'8', ..] => Some(ImageFormat::Gif),
        [b'R', b'I', b'F', b'F', _, _, _, _, b'W', b'E', b'B', b'P', ..] => Some(ImageFormat::Webp),
        [b'<', ..] => Some(ImageFormat::Svg),
        _ => None,
    }
}

/// The addresses of the pictures `blocks` show.
pub(crate) fn pictures(blocks: &[Block]) -> Vec<String> {
    use galaius_screen::node::Node;
    fn of(block: &Block, found: &mut Vec<String>) {
        for kid in &block.kids {
            match kid {
                Node::Block(kid) => of(kid, found),
                Node::Picture(picture) => found.push(picture.address.clone()),
                _ => {}
            }
        }
    }
    let mut found = Vec::new();
    blocks.iter().for_each(|block| of(block, &mut found));
    found
}

impl Render for Talking {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        // Its own room, not the window's: it may stand beside other things.
        let own = f32::from(self.list.viewport_bounds().size.width);
        let wide = if own > 0.0 { own } else { f32::from(window.viewport_size().width) } >= WIDE;
        let (head, over, joined, dock, bar) = self.talk.shown(|shown| (shown.part(Part::Head), shown.part(Part::Over), shown.part(Part::Joined), shown.dock(), shown.part(Part::Bar)));
        let pictured: Vec<String> = pictures(&over).into_iter().chain(pictures(&self.rows)).collect();
        pictured.iter().for_each(|address| self.reads(address, cx));
        let (talk, gives) = (self.talk.clone(), self.gives.clone());
        let (field, held) = (self.field.clone(), Rc::new(self.pictures.clone()));
        let painter = Painter {
            wide,
            high: f32::from(window.viewport_size().height),
            dark: self.dark,
            pressed: Rc::new(move |press, _, _| talk.pressed(press)),
            goes: Rc::new(move |address, window, cx| gives.goes(address, window, cx)),
            field: written(field, wide, self.gives.clone()),
            picture: Rc::new(move |picture| held.get(&picture.address).cloned().flatten()),
        };
        let middle = |on: Div| div().w_full().flex().flex_col().items_center().child(on.w_full());
        let (rows, list_painter) = (self.rows.clone(), painter.clone());
        let last = rows.len().saturating_sub(1);
        let paints = move |at: usize, _: &mut Window, _: &mut App| {
            let Some(row) = rows.get(at) else { return Empty.into_any_element() };
            // The room around the rows is the first one's and the last one's.
            let mut held = Look::Rows.style(list_painter.wide);
            held.pad[0] = if at == 0 { held.pad[0] } else { held.gap };
            held.pad[2] = if at == last { held.pad[2] } else { 0.0 };
            div().w_full().flex().flex_col().items_center().child(list_painter.dressed(div(), &held).w_full().child(list_painter.block(row))).into_any_element()
        };
        let stands = !over.is_empty();
        painter
            .holds(Look::Screen)
            .size_full()
            .font_family("Rubik")
            .track_focus(&self.focus)
            .on_key_down(cx.listener(|view, event: &KeyDownEvent, _, _| {
                if event.keystroke.key == "escape" {
                    view.talk.stands(Over::Nothing, true);
                }
            }))
            .children(head.iter().map(|part| painter.block(part)))
            .child(
                div()
                    .relative()
                    .flex_1()
                    .min_h_0()
                    .child(list(self.list.clone(), paints).size_full())
                    .when(stands, |on| {
                        on.child(
                            div().id("over").absolute().inset_0().bg(painter.tint(Colour::Page)).overflow_y_scroll().track_scroll(&self.over).occlude().child(middle(painter.holds(Look::Over).children(over.iter().map(|part| painter.block(part))))),
                        )
                    }),
            )
            .child(middle(
                painter
                    .holds(Look::Dock)
                    .when(!joined.is_empty(), |on| on.child(painter.holds(Look::Shelf).children(joined.iter().map(|part| painter.block(part)))))
                    .child(painter.block(&dock)),
            ))
            .when(!wide, |on| on.child(painter.holds(Look::Bar).border_t_1().border_color(painter.tint(Colour::Line)).children(bar.iter().map(|part| div().flex_1().min_w_0().child(painter.block(part))))))
    }
}

#[cfg(test)]
mod tests {
    use super::{changed, file};
    use galaius_screen::look::Look;
    use galaius_screen::node::{block, words, Block};

    fn rows(said: &[&str]) -> Vec<Block> {
        said.iter().map(|said| block(Look::Row).key(*said).with(words(*said))).collect()
    }

    #[test]
    fn only_the_rows_that_changed_are_measured_again() {
        let read = |was: &[&str], now: &[&str]| changed(&rows(was), &rows(now));
        assert_eq!(read(&["a", "b"], &["a", "b"]), (2..2, 0));
        assert_eq!(read(&["c"], &["a", "b", "c"]), (0..0, 2), "an older page above");
        assert_eq!(read(&["a", "b"], &["a", "b", "c"]), (2..2, 1));
        assert_eq!(read(&["a", "b", "c"], &["a", "d", "c"]), (1..2, 1));
        assert_eq!(read(&["a", "a"], &["a"]), (1..2, 0), "one of two alike");
        assert_eq!(read(&["a"], &[]), (0..1, 0));
        assert_eq!(read(&[], &["a"]), (0..0, 1));
    }

    #[test]
    fn words_are_kept_in_a_plain_file_whatever_the_name() {
        assert_eq!(file("galaius-draft ../a/b"), "galaius-draft____a_b.txt");
    }
}
