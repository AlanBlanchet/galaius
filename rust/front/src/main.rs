//! The native front of the `galaius` CLI.
//!
//! One rule: a command line is answered here only when the answer is provably the one the Python CLI would give;
//! every other command line, and every doubt (an option not understood, a file not readable, another runtime active),
//! is handed to the Python CLI of this runtime with `exec`, unchanged.  Switching back needs no reinstall:
//! `GALAIUS_FRONT=off` hands everything over.
//!
//! Answered here:
//! - `--version` / `-v`
//! - `agents wait`: only the WAITING (a wait lives up to 10 minutes).  The moment the wait may be over, Python takes the
//!   same process over, in this runtime, and says the result (`wait`).
//! - `line wait` / `line gate`, galaius's own and never typed: the waiter holding a queued spawn's place, which starts
//!   the Python full waiter only once its gates let the run start (`waiter`).
//! - `hub park`, galaius's own: the dispatcher while every thread of it only waits (`hub`).

mod runtime;

#[cfg(target_os = "linux")]
mod aside;
#[cfg(target_os = "linux")]
mod folder;
#[cfg(target_os = "linux")]
mod gate;
#[cfg(target_os = "linux")]
mod hub;
#[cfg(target_os = "linux")]
mod line;
#[cfg(target_os = "linux")]
mod memory;
#[cfg(target_os = "linux")]
mod places;
#[cfg(target_os = "linux")]
mod process;
#[cfg(target_os = "linux")]
mod records;
#[cfg(target_os = "linux")]
mod rules;
#[cfg(target_os = "linux")]
mod wait;
#[cfg(target_os = "linux")]
mod waiter;

use std::ffi::OsString;
use std::io::Write;
use std::process::ExitCode;

use runtime::Runtime;

fn main() -> ExitCode {
    let argv: Vec<OsString> = std::env::args_os().skip(1).collect();
    // Started by galaius from the active runtime: these need no Python CLI beside the program.
    #[cfg(target_os = "linux")]
    {
        let unreadable = |why: String| {
            eprintln!("ERROR: galaius-front: {why}");
            ExitCode::from(2)
        };
        if let Some(asked) = waiter::Command::parse(&argv) {
            return asked.map_or_else(unreadable, waiter::Command::run);
        }
        if let Some(asked) = hub::Command::parse(&argv) {
            return asked.map_or_else(unreadable, hub::Command::run);
        }
    }
    let runtime = match Runtime::here() {
        Ok(runtime) => runtime,
        Err(why) => {
            eprintln!("ERROR: galaius-front: {why}");
            return ExitCode::from(127);
        }
    };
    let switched_off = std::env::var_os("GALAIUS_FRONT").is_some_and(|value| value == "off");
    if !switched_off && cfg!(target_os = "linux") && runtime.is_active() {
        if let [only] = argv.as_slice() {
            if only == "--version" || only == "-v" {
                if let Some(version) = runtime.version() {
                    let mut out = std::io::stdout().lock();
                    // Named as Python's `galaius --version` names it (galaius/cli/root.py `CLIENT`): the client line, apart
                    // from the server's version a Galaius site shows.
                    if writeln!(out, "galaius client {version}").and_then(|()| out.flush()).is_ok() {
                        return ExitCode::SUCCESS;
                    }
                    // An output that cannot be written (a full disk, a reader gone): Python says so, with its exit code.
                }
            }
        }
        #[cfg(target_os = "linux")]
        if let Some(asked) = wait::Command::parse(&argv) {
            return match wait::run(&asked, &argv) {
                wait::End::Python { argv, env } => runtime.exec_python(&argv, &env),
                wait::End::Interrupted => ExitCode::from(130),
            };
        }
    }
    runtime.exec_python(&argv, &[])
}
