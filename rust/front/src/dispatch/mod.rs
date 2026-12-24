//! This computer's message dispatcher: the native one (`hub`), with what it asks Python (`decider`), the turns it runs
//! (`turn`) and what each run waits for (`rest`); and the Python one's keeper while it only waits (`park`).

mod decider;
pub mod hub;
pub mod park;
mod rest;
mod turn;
