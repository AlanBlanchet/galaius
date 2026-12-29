//! `galaius-desktop [SERVER | galaius:…]`: the Galaius desktop app. The whole platform in its own native window (the
//! system's web view), signed in once through the browser, kept between starts, with its tray icon, its notifications
//! and its own updates. SERVER defaults to the one this computer signed in to (`galaius login`), else the build's.
//! A second start, or a `galaius:` link, shows the app already open. The tray's menu says which screens it shows: the
//! platform's web page, or the Rust ones (`screens`).
// Opened from the Start menu, the program shows its window alone: no console beside it.
#![cfg_attr(windows, windows_subsystem = "windows")]

mod asked;
#[cfg(target_os = "linux")]
mod dropped;
mod ended;
mod instance;
mod pages;
mod pc;
mod pressed;
mod remembered;
mod rules;
mod saving;
mod screens;
mod shell;
mod signed;
mod stood;
mod update;
mod words;

use galaius_ui_core::client::Server;
use galaius_ui_core::host;

fn main() -> std::process::ExitCode {
    // Started again by the app as its window: it draws the Rust screens and nothing else.
    if host::app().is_some() {
        return galaius_window::run();
    }
    let started = std::time::Instant::now();
    #[cfg(target_os = "linux")]
    ended::more_files();
    let word = std::env::args().nth(1).unwrap_or_default();
    if word == "--version" {
        println!("galaius-desktop {}", update::VERSION);
        return std::process::ExitCode::SUCCESS;
    }
    let server =
        if word.starts_with("http://") || word.starts_with("https://") { Server::from(&word) } else { Server::remembered().unwrap_or_else(Server::built_in) };
    let Ok(held) = instance::hold(&word) else { return std::process::ExitCode::SUCCESS };
    // A later version kept by the last start's update takes this start over: only a start that is the app, since one that
    // hands its word on never says it started well, and would have that version refused.
    update::hand_over(&std::env::args_os().skip(1).collect::<Vec<_>>());
    match shell::run(server, held, rules::word_place(&word), started) {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(why) => {
            instance::release();
            eprintln!("galaius-desktop: {why}");
            std::process::ExitCode::FAILURE
        }
    }
}
