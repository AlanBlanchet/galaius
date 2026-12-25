//! What every galaius UI shares: the design tokens, the /v1 types and client, the window's sign-in, the live stream of a
//! conversation, the state a view draws, and the platforms it runs on.

pub mod ahead;
pub mod api;
pub mod billing;
pub mod client;
#[cfg(not(target_family = "wasm"))]
pub mod host;
pub mod identity;
pub mod library;
pub mod lists;
pub mod making;
pub mod pcs;
pub mod merge;
pub mod platform;
pub mod reads;
pub mod roster;
pub mod runs;
pub mod secrets;
#[cfg(not(target_family = "wasm"))]
pub mod signin;
pub mod state;
pub mod stream;
pub mod teams;
pub mod tokens;
pub mod uses;
pub mod words;
