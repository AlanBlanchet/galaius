//! What every galaius UI shares: the design tokens, the /v1 types and client, the window's sign-in, the live stream of a
//! conversation, the state a view draws, and the platforms it runs on.

// What `#[derive(Read)]` writes names this crate, here too.
extern crate self as galaius_ui_core;

pub mod ahead;
pub mod api;
pub mod client;
#[cfg(all(not(target_family = "wasm"), feature = "calls"))]
pub mod comeback;
pub mod host;
pub mod identity;
pub mod lists;
pub mod merge;
pub mod places;
pub mod platform;
pub mod read;
pub mod reads;
pub mod shelf;
#[cfg(all(not(target_family = "wasm"), feature = "calls"))]
pub mod signin;
pub mod signing;
pub mod state;
pub mod stream;
pub mod tokens;
pub mod words;

pub use places::{access, actions, billing, community, file, flows, folder, graph, home, library, links, making, members, org, pcs, reach, roster, runs, secrets, teams, uses};
