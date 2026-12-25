//! What each of the platform's places holds, as the server says it and as a screen reads it: one file per place.

pub mod actions;
pub mod billing;
pub mod community;
mod company;
pub mod file;
pub mod flows;
pub mod folder;
pub mod graph;
pub mod home;
pub mod library;
pub mod links;
pub mod making;
pub mod pcs;
pub mod reach;
pub mod roster;
pub mod runs;
pub mod secrets;
pub mod teams;
pub mod uses;

pub use company::{access, members, org};
