//! The desk of a program: a thread of its own, which holds the document and ends with the last handle on it.

use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::mpsc;

use async_channel::{Receiver, Sender};

use crate::{Book, Heard, Press};

pub struct Desk {
    asks: mpsc::Sender<(usize, f32)>,
}

impl Desk {
    /// The desk of the document `bytes` are, and what it says.
    pub fn open(bytes: Vec<u8>) -> (Self, Receiver<Heard>) {
        let (asks, asked) = mpsc::channel();
        let (say, heard) = async_channel::unbounded();
        let refused = say.clone();
        if std::thread::Builder::new().name("pages".into()).spawn(move || work(bytes, &asked, &say)).is_err() {
            let _ = refused.try_send(Heard::Unread);
        }
        (Self { asks }, heard)
    }

    /// Page `page` (from 0) wanted at `scale` pixels a point.
    pub fn draw(&self, page: usize, scale: f32) {
        let _ = self.asks.send((page, scale));
    }
}

/// A damaged document may make its renderer give up on a page: that page alone is lost.
fn work(bytes: Vec<u8>, asked: &mpsc::Receiver<(usize, f32)>, say: &Sender<Heard>) {
    let Ok(Some((shapes, book))) = catch_unwind(|| Book::open(bytes).map(|book| (book.shapes(), book))) else {
        let _ = say.try_send(Heard::Unread);
        return;
    };
    let _ = say.try_send(Heard::Open(shapes));
    let mut press = Press::new(&book);
    while let Ok((page, scale)) = asked.recv() {
        let drawn = catch_unwind(AssertUnwindSafe(|| press.draw(page, scale))).unwrap_or_else(|_| {
            press = Press::new(&book);
            None
        });
        if say.try_send(drawn.map_or(Heard::Blank(page), Heard::Drawn)).is_err() {
            return;
        }
    }
}
