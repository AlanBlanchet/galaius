//! What every galaius UI shares: the design tokens, the /v1 types and client, the window's sign-in, the live stream of a
//! conversation, the state a view draws, and the platforms it runs on.

pub mod access;
pub mod actions;
pub mod ahead;
pub mod api;
pub mod billing;
pub mod client;
pub mod community;
#[cfg(not(target_family = "wasm"))]
pub mod host;
pub mod file;
pub mod flows;
pub mod folder;
pub mod graph;
pub mod identity;
pub mod library;
pub mod links;
pub mod lists;
pub mod making;
pub mod members;
pub mod merge;
pub mod org;
pub mod pcs;
pub mod platform;
pub mod reads;
pub mod roster;
pub mod secrets;
#[cfg(not(target_family = "wasm"))]
pub mod signin;
pub mod state;
pub mod stream;
pub mod teams;
pub mod tokens;
pub mod words;
