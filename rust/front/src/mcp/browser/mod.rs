//! A client's own browser session, driven here (`galaius.server.tools.web`): the steps of `run_actions` most runs are made of, and
//! the session's own closing.  A call that needs more goes to the Python server, which takes the live session over (`own`).

mod driver;
pub mod own;
mod page;
mod picture;
mod session;
mod steps;
mod value;
