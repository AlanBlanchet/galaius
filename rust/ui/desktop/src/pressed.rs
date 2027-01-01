//! His own presses in the window, as the system says them: the left button let go, a finger lifted, or the first press of
//! Enter or Space (the keys that press a button), never a letter, a key held down or a mouse that moves. A page's script
//! can say « he pressed » of itself, so what opens a file, moves one or changes where files go is done on the system's
//! word: one act for one press. With none heard, he is asked (`asked::sure`); what he answers a window of the app's with is
//! that answer alone, never a press in the page behind it (`opens`, `closes`).

use std::cell::Cell;
use std::rc::Rc;
use std::time::{Duration, Instant};

use tao::window::Window;
use wry::WebView;

/// How long a press stands for what the page does with it: a page slow to answer is still answering that press.
const STANDS: Duration = Duration::from_secs(2);

/// A click let go this soon after a window of the app's closed was that window's.
const DEAF: Duration = Duration::from_millis(500);
/// A key that says nothing for this long was let go: a held one is said again sooner, but where he set a longer wait.
const LET_GO: Duration = Duration::from_millis(2500);

/// The keys that press what has the focus.
#[derive(Debug, Clone, Copy)]
pub enum Key {
    Enter = 1,
    Space = 2,
}

#[derive(Default)]
struct Heard {
    /// The last press nothing was done with yet.
    unspent: Cell<Option<Instant>>,
    last: Cell<Option<Instant>>,
    /// The keys held down, and when one was last heard: a system says a held one again and again.
    held: Cell<u8>,
    key: Cell<Option<Instant>>,
    /// A window of the app's asks him something.
    asking: Cell<bool>,
    /// When the last one closed.
    closed: Cell<Option<Instant>>,
}

#[derive(Clone, Default)]
pub struct Pressed(Rc<Heard>);

impl Pressed {
    fn now(&self) {
        if self.asking() || self.0.closed.get().is_some_and(|at| at.elapsed() < DEAF) {
            return;
        }
        let now = Some(Instant::now());
        self.0.unspent.set(now);
        self.0.last.set(now);
    }

    #[cfg_attr(target_os = "macos", allow(dead_code))]
    fn key(&self, key: Key, down: bool) {
        let still = self.0.key.replace(Some(Instant::now())).is_some_and(|at| at.elapsed() < LET_GO);
        let held = if still { self.0.held.get() } else { 0 };
        if down && held & key as u8 == 0 {
            self.now();
        }
        self.0.held.set(if down { held | key as u8 } else { held & !(key as u8) });
    }

    /// Whether a window of the app's asks him something.
    pub fn asking(&self) -> bool {
        self.0.asking.get()
    }

    /// A window of the app's opens to ask him something: until it closes, no press is the page's.
    pub fn opens(&self) {
        self.0.asking.set(true);
        self.0.unspent.set(None);
    }

    /// It closed: the key or the button that closed it may still be down.
    pub fn closes(&self) {
        let now = Some(Instant::now());
        self.0.asking.set(false);
        self.0.unspent.set(None);
        self.0.closed.set(now);
        self.0.held.set(Key::Enter as u8 | Key::Space as u8);
        self.0.key.set(now);
    }

    /// Spends his last press, when it is of a moment ago and nothing was done with it yet.
    pub fn spend(&self) -> bool {
        self.spend_within(STANDS)
    }

    /// The same for a press the server answers first: `within`, how long its answer may take.
    pub fn spend_within(&self, within: Duration) -> bool {
        !self.asking() && self.0.unspent.take().is_some_and(|at| at.elapsed() < within)
    }

    /// When he last pressed, spent or not.
    pub fn last(&self) -> Option<Instant> {
        self.0.last.get()
    }

    #[cfg(target_os = "linux")]
    pub fn watch(&self, view: &WebView, _: &Window) {
        use gtk::gdk::{keys::constants, EventKey, EventType};
        use gtk::glib::Propagation::Proceed;
        use gtk::prelude::WidgetExt;
        use wry::WebViewExtUnix;
        fn key(event: &EventKey) -> Option<Key> {
            match event.keyval() {
                constants::Return | constants::KP_Enter | constants::ISO_Enter => Some(Key::Enter),
                constants::space | constants::KP_Space => Some(Key::Space),
                _ => None,
            }
        }
        let view = view.webview();
        let (button, down, up, finger) = (self.clone(), self.clone(), self.clone(), self.clone());
        view.connect_button_release_event(move |_, event| {
            if event.button() == 1 {
                button.now();
            }
            Proceed
        });
        view.connect_key_press_event(move |_, event| {
            if let Some(key) = key(event) {
                down.key(key, true);
            }
            Proceed
        });
        view.connect_key_release_event(move |_, event| {
            if let Some(key) = key(event) {
                up.key(key, false);
            }
            Proceed
        });
        view.connect_touch_event(move |_, touch| {
            if touch.event_type() == EventType::TouchEnd {
                finger.now();
            }
            Proceed
        });
    }

    #[cfg(target_os = "macos")]
    pub fn watch(&self, _: &WebView, window: &Window) {
        use tao::platform::macos::WindowExtMacOS;
        use objc2_app_kit::{NSEvent, NSEventMask, NSEventType};
        /// Return, the number pad's Enter, Space.
        const KEYS: [u16; 3] = [36, 76, 49];
        let (pressed, own) = (self.clone(), window.ns_window().cast_const());
        let heard = block2::RcBlock::new(move |event: std::ptr::NonNull<NSEvent>| {
            // SAFETY: the system gives an event that lives through the call.
            let said = unsafe { event.as_ref() };
            // Every window of the program is heard here, those that ask him something too: the page's alone counts.
            let here = objc2::MainThreadMarker::new().and_then(|main| said.window(main)).is_some_and(|window| objc2::rc::Retained::as_ptr(&window).cast() == own);
            if !here {
                return event.as_ptr();
            }
            if said.r#type() == NSEventType::LeftMouseUp || KEYS.contains(&said.keyCode()) && !said.isARepeat() {
                pressed.now();
            }
            event.as_ptr()
        });
        // SAFETY: the block is called on this thread alone (a local monitor's are) and gives back the event it was given.
        let monitor = unsafe { NSEvent::addLocalMonitorForEventsMatchingMask_handler(NSEventMask::LeftMouseUp | NSEventMask::KeyDown, &heard) };
        // It listens as long as the program runs.
        std::mem::forget(monitor);
    }

    /// The web view of Windows is another program's window: what he presses there is said to this one by the system alone
    /// (`listens`, `hears`).
    #[cfg(windows)]
    pub fn watch(&self, _: &WebView, _: &Window) {}

    /// The system says every press of the mouse and the keyboard while this window is in front, whichever program draws
    /// what he pressed.
    #[cfg(windows)]
    pub fn listens<T>(window: &Window, target: &tao::event_loop::EventLoopWindowTarget<T>) {
        if front(window) {
            target.set_device_event_filter(tao::event_loop::DeviceEventFilter::Never);
        }
    }

    #[cfg(windows)]
    pub fn hears<T>(&self, event: &tao::event::DeviceEvent, window: &Window, target: &tao::event_loop::EventLoopWindowTarget<T>) {
        use tao::event::{DeviceEvent, ElementState};
        use tao::keyboard::KeyCode;
        use windows_sys::Win32::UI::WindowsAndMessaging::{GetSystemMetrics, SM_SWAPBUTTON};
        // Another window is in front: what he does there is not this one's to hear, nor to be woken for.
        if !front(window) {
            return target.set_device_event_filter(tao::event_loop::DeviceEventFilter::Unfocused);
        }
        match event {
            DeviceEvent::Button { button, state: ElementState::Released, .. } => {
                // The mouse says its own buttons (1 left, 2 middle, 3 right): a left-handed person's first one is the right.
                // SAFETY: a plain call.
                let first = if unsafe { GetSystemMetrics(SM_SWAPBUTTON) } == 0 { 1 } else { 3 };
                if *button == first && over(window) {
                    self.now();
                }
            }
            DeviceEvent::Key(said) => {
                let key = match said.physical_key {
                    KeyCode::Enter | KeyCode::NumpadEnter => Key::Enter,
                    KeyCode::Space => Key::Space,
                    _ => return,
                };
                self.key(key, said.state == ElementState::Pressed);
            }
            _ => {}
        }
    }
}

/// Whether the mouse is over `window` or what is drawn in it.
#[cfg(windows)]
fn over(window: &Window) -> bool {
    use tao::platform::windows::WindowExtWindows;
    use windows_sys::Win32::Foundation::POINT;
    use windows_sys::Win32::UI::WindowsAndMessaging::{GetAncestor, GetCursorPos, WindowFromPoint, GA_ROOT};
    let mut at = POINT { x: 0, y: 0 };
    // SAFETY: plain calls; the one place written is `at`.
    let under = unsafe { if GetCursorPos(&mut at) == 0 { return false } else { GetAncestor(WindowFromPoint(at), GA_ROOT) } };
    under as isize == window.hwnd() as isize
}

/// Whether he has `window` in front.
pub fn front(window: &Window) -> bool {
    #[cfg(windows)]
    {
        use tao::platform::windows::WindowExtWindows;
        // The keyboard is the web view's, another program's window inside this one.
        // SAFETY: a plain call.
        let front = unsafe { windows_sys::Win32::UI::WindowsAndMessaging::GetForegroundWindow() };
        front as isize == window.hwnd() as isize
    }
    #[cfg(not(windows))]
    {
        window.is_visible() && window.is_focused()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn one_press_is_one_act_and_none_is_none() {
        let pressed = Pressed::default();
        assert!(!pressed.spend(), "a script alone");
        pressed.now();
        assert!(pressed.spend() && !pressed.spend(), "spent");
        pressed.0.unspent.set(Instant::now().checked_sub(STANDS));
        assert!(!pressed.spend(), "of long ago");
    }

    #[test]
    fn a_key_held_down_is_one_press() {
        let pressed = Pressed::default();
        pressed.key(Key::Enter, true);
        assert!(pressed.spend());
        pressed.key(Key::Enter, true);
        assert!(!pressed.spend(), "said again while held");
        pressed.key(Key::Space, true);
        assert!(pressed.spend(), "another key");
        pressed.key(Key::Enter, false);
        assert!(!pressed.spend(), "let go");
        pressed.key(Key::Enter, true);
        assert!(pressed.spend());
        // Let go where nobody heard it.
        pressed.0.key.set(Instant::now().checked_sub(LET_GO));
        pressed.key(Key::Enter, true);
        assert!(pressed.spend());
    }

    #[test]
    fn what_answers_a_window_is_no_press_in_the_page() {
        let pressed = Pressed::default();
        pressed.now();
        pressed.opens();
        assert!(!pressed.spend(), "of before it asked");
        pressed.now();
        pressed.key(Key::Enter, true);
        assert!(!pressed.spend(), "while it asks");
        pressed.closes();
        for _ in 0..3 {
            pressed.key(Key::Enter, true);
            pressed.key(Key::Space, true);
        }
        pressed.now();
        assert!(!pressed.spend() && pressed.last().is_none_or(|at| at < pressed.0.closed.get().unwrap()), "the answer, held or late");
        // Still held once clicks count again.
        pressed.0.closed.set(Instant::now().checked_sub(DEAF));
        pressed.key(Key::Enter, true);
        assert!(!pressed.spend());
        pressed.key(Key::Enter, false);
        pressed.key(Key::Enter, true);
        assert!(pressed.spend(), "let go, then pressed");
    }
}
