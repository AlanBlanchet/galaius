//! His own presses in the window, as the system says them. A page's script can say « he pressed » of itself, so what
//! opens a file, moves one or changes where files go is done on the system's word: one act for one press.

use std::cell::Cell;
use std::rc::Rc;
use std::time::{Duration, Instant};

use tao::window::Window;
use wry::WebView;

/// How long a press stands for what the page does with it: a page slow to answer is still answering that press.
const STANDS: Duration = Duration::from_secs(2);

#[derive(Clone, Default)]
pub struct Pressed(Rc<Cell<Option<Instant>>>);

impl Pressed {
    #[cfg_attr(windows, allow(dead_code))]
    fn now(&self) {
        self.0.set(Some(Instant::now()));
    }

    /// Spends his last press, when it is of a moment ago and nothing was done with it yet.
    #[cfg(not(windows))]
    pub fn spend(&self, _: &Window) -> bool {
        self.stands()
    }

    #[cfg_attr(windows, allow(dead_code))]
    fn stands(&self) -> bool {
        self.0.take().is_some_and(|at| at.elapsed() < STANDS)
    }

    /// The web view hears a button let go, a key, a finger lifted.
    #[cfg(target_os = "linux")]
    pub fn watch(&self, view: &WebView) {
        use gtk::gdk::EventType;
        use gtk::glib::Propagation::Proceed;
        use gtk::prelude::WidgetExt;
        use wry::WebViewExtUnix;
        let view = view.webview();
        let (button, key, finger) = (self.clone(), self.clone(), self.clone());
        view.connect_button_release_event(move |_, _| {
            button.now();
            Proceed
        });
        view.connect_key_press_event(move |_, _| {
            key.now();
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
    pub fn watch(&self, _: &WebView) {
        use objc2_app_kit::{NSEvent, NSEventMask};
        let pressed = self.clone();
        let heard = block2::RcBlock::new(move |event: std::ptr::NonNull<NSEvent>| {
            pressed.now();
            event.as_ptr()
        });
        // SAFETY: the block is called on this thread alone (a local monitor's are) and gives back the event it was given.
        let monitor = unsafe { NSEvent::addLocalMonitorForEventsMatchingMask_handler(NSEventMask::LeftMouseUp | NSEventMask::KeyDown, &heard) };
        // It listens as long as the program runs.
        std::mem::forget(monitor);
    }

    /// The web view of Windows is another program's window: what he presses there is told to this one by nobody.
    #[cfg(windows)]
    pub fn watch(&self, _: &WebView) {}

    /// Windows says when he last touched the keyboard or the mouse, anywhere, and which window he has in front.
    #[cfg(windows)]
    pub fn spend(&self, window: &Window) -> bool {
        use tao::platform::windows::WindowExtWindows;
        use windows_sys::Win32::System::SystemInformation::GetTickCount;
        use windows_sys::Win32::UI::Input::KeyboardAndMouse::{GetLastInputInfo, LASTINPUTINFO};
        use windows_sys::Win32::UI::WindowsAndMessaging::GetForegroundWindow;
        let mut last = LASTINPUTINFO { cbSize: std::mem::size_of::<LASTINPUTINFO>() as u32, dwTime: 0 };
        // SAFETY: plain calls; the one place written is `last`, whose size it is told.
        let (told, now, front) = unsafe { (GetLastInputInfo(&mut last), GetTickCount(), GetForegroundWindow()) };
        if told == 0 || front as isize != window.hwnd() as isize {
            return false;
        }
        let Some(at) = Instant::now().checked_sub(Duration::from_millis(now.wrapping_sub(last.dwTime).into())) else { return false };
        // A touch already spent is told again until the next one (its clock moves by some 16 ms).
        let new = self.0.get().is_none_or(|spent| at > spent + Duration::from_millis(32));
        self.0.set(Some(at));
        new && at.elapsed() < STANDS
    }
}

#[cfg(all(test, not(windows)))]
mod tests {
    use super::*;

    #[test]
    fn one_press_is_one_act_and_none_is_none() {
        let pressed = Pressed::default();
        assert!(!pressed.stands(), "a script alone");
        pressed.now();
        assert!(pressed.stands() && !pressed.stands(), "spent");
        pressed.0.set(Instant::now().checked_sub(STANDS));
        assert!(!pressed.stands(), "of long ago");
    }
}
