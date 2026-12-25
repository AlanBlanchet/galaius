//! `galaius-window [SERVER]`: galaius drawn on the GPU (GPUI), in a window of its own or, built for the browser, in a tab
//! of the server that serves it. SERVER defaults to the one this computer signed in to
//! (`galaius login`), else the build's (`Server::built_in`): the installed desktop app opens from its menu entry with no
//! word. `GALAIUS_THEME=light` draws the light theme; `GALAIUS_WINDOW_BENCH=<file>` measures frame times.
// Opened from the Start menu, the program shows its window alone: no console beside it (its log then goes nowhere).
#![cfg_attr(windows, windows_subsystem = "windows")]

fn main() -> std::process::ExitCode {
    galaius_window::run()
}
