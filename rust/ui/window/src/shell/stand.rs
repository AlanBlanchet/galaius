//! The window on the place the app gave it (`host::Stand`), said again each time it is moved.

use std::time::Duration;

use galaius_ui_core::host::{self, Opener as _, Said, Stand};
use gpui_kit::*;

/// How long the window rests before where it stands is said: a drag, or a window growing to the whole screen, passes by
/// many places.
const RESTED: Duration = Duration::from_millis(300);

/// The bounds a window opens on; None: the app gave no place.
pub fn opens_on() -> Option<WindowBounds> {
    let stand = Stand::given()?;
    let own = |pixels: f64| px(stand.own(pixels) as f32);
    let bounds = Bounds::new(point(own(stand.x.into()), own(stand.y.into())), size(own(stand.width.into()), own(stand.height.into())));
    // On X11 it is put on its place first (`settle`), then grows on the screen that place is on.
    Some(if stand.filled && !cfg!(target_os = "linux") { WindowBounds::Maximized(bounds) } else { WindowBounds::Windowed(bounds) })
}

/// Called once, before its first frame.
#[cfg(target_os = "linux")]
pub fn settle(window: &Window) {
    let Some(stand) = Stand::given() else { return };
    if let Err(error) = put(window, stand) {
        log::warn!("the window stays where the desktop put it: {error}");
    }
    if stand.filled {
        window.zoom_window();
    }
}

#[cfg(not(target_os = "linux"))]
pub fn settle(_: &Window) {}

/// A window manager places a new X11 window itself (GPUI names no place in the window's hints): it is asked to move it,
/// by what the window draws, not by its frame.
#[cfg(target_os = "linux")]
fn put(window: &Window, stand: Stand) -> Result<(), Box<dyn std::error::Error>> {
    use x11rb::connection::Connection;
    use x11rb::protocol::xproto::{ClientMessageEvent, ConnectionExt, EventMask};
    use x11rb::wrapper::ConnectionExt as _;

    /// `_NET_MOVERESIZE_WINDOW`: static gravity, the four numbers given, asked by a program.
    const ALL: u32 = 10 | 0b1111 << 8 | 1 << 12;

    let Some(number) = x11(window) else { return Ok(()) };
    let (server, screen) = x11rb::connect(None)?;
    let root = server.setup().roots[screen].root;
    let kind = server.intern_atom(false, b"_NET_MOVERESIZE_WINDOW")?.reply()?.atom;
    let word = ClientMessageEvent::new(32, number, kind, [ALL, stand.x as u32, stand.y as u32, stand.width, stand.height]);
    server.send_event(false, root, EventMask::SUBSTRUCTURE_REDIRECT | EventMask::SUBSTRUCTURE_NOTIFY, word)?.check()?;
    // Heard before what the window asks next on its own line.
    server.sync()?;
    Ok(())
}

/// The window's number on an X11 screen; None on another.
#[cfg(target_os = "linux")]
fn x11(window: &Window) -> Option<u32> {
    use raw_window_handle::{HasWindowHandle, RawWindowHandle};
    match HasWindowHandle::window_handle(window).ok()?.as_raw() {
        RawWindowHandle::Xcb(handle) => Some(handle.window.get()),
        _ => None,
    }
}

/// The corner of what the window draws, asked of the screen: GPUI's own is, after some moves, counted from the frame.
#[cfg(target_os = "linux")]
fn corner(window: &Window) -> Option<(i32, i32)> {
    use x11rb::connection::Connection;
    use x11rb::protocol::xproto::ConnectionExt;
    let number = x11(window)?;
    let (server, screen) = x11rb::connect(None).ok()?;
    let at = server.translate_coordinates(number, server.setup().roots[screen].root, 0, 0).ok()?.reply().ok()?;
    Some((at.dst_x.into(), at.dst_y.into()))
}

#[cfg(not(target_os = "linux"))]
fn corner(_: &Window) -> Option<(i32, i32)> {
    None
}

/// Each place the window comes to rest on, told to the app.
pub fn say<T: 'static>(app: &'static host::App, window: &mut Window, cx: &mut Context<T>) {
    // Another move drops the one that rested.
    let mut _resting = Task::ready(());
    cx.observe_window_bounds(window, move |_, window, cx| {
        _resting = cx.spawn_in(window, async move |_, cx| {
            cx.background_executor().timer(RESTED).await;
            let _ = cx.update(|window, _| app.say(&Said::Stands { stand: here(window) }));
        });
    })
    .detach();
}

fn here(window: &Window) -> Stand {
    let scale = window.scale_factor();
    let (filled, bounds) = match window.window_bounds() {
        WindowBounds::Windowed(bounds) => (false, bounds),
        WindowBounds::Maximized(bounds) | WindowBounds::Fullscreen(bounds) => (true, bounds),
    };
    let on_screen = |own: Pixels| (f32::from(own) * scale).round();
    let (x, y) = corner(window).unwrap_or((on_screen(bounds.origin.x) as i32, on_screen(bounds.origin.y) as i32));
    Stand {
        x,
        y,
        width: on_screen(bounds.size.width) as u32,
        height: on_screen(bounds.size.height) as u32,
        scale: (scale * 1000.0).round() as u32,
        filled,
    }
}
