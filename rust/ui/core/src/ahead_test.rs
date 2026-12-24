use std::future::{pending, ready};

use futures_channel::oneshot;

use super::*;

fn page(cursor: i64) -> StreamPage {
    serde_json::from_value(serde_json::json!({ "machine_id": "pc-1", "events": { "cursor": cursor } })).unwrap()
}

fn cursor(page: Option<StreamPage>) -> Option<i64> {
    page.and_then(|page| page.events.cursor)
}

#[test]
fn a_page_read_ahead_opens_its_conversation_once() {
    let ahead = Ahead::default();
    assert!(ahead.start("run-a", || ready(Some(page(7)))).is_some());
    assert!(ahead.start("run-a", || ready(Some(page(8)))).is_none(), "a fresh one is kept: not asked twice");
    assert_eq!(cursor(ahead.take("run-a").now_or_never().unwrap()), Some(7));
    assert_eq!(ahead.take("run-a").now_or_never().unwrap(), None, "taken: the next open reads again");
    assert_eq!(ahead.take("run-b").now_or_never().unwrap(), None, "never read ahead");
}

#[test]
fn a_stale_or_refused_read_opens_nothing_and_the_oldest_makes_room() {
    let ahead = Ahead::default();
    let now = Instant::now();
    ahead.start_at("stale", now - FRESH - Duration::from_millis(1), || ready(Some(page(1))));
    ahead.start("refused", || ready(None));
    assert_eq!((ahead.take("stale").now_or_never(), ahead.take("refused").now_or_never()), (Some(None), Some(None)));
    for at in 0..=KEPT as u64 {
        ahead.start_at(&format!("run-{at}"), now - Duration::from_secs(30 - at), || ready(Some(page(1))));
    }
    assert_eq!(ahead.reads.borrow().len(), KEPT);
    assert!(!ahead.reads.borrow().contains_key("run-0"));
}

#[test]
fn an_open_joins_the_read_still_out() {
    let ahead = Ahead::default();
    assert!(!ahead.out());
    let (answer, answered) = oneshot::channel();
    let read = ahead.start("run-a", || answered.map(Result::ok)).unwrap();
    ahead.start("run-b", pending);
    assert!(ahead.out());
    let mut open = Box::pin(ahead.take("run-a"));
    assert!(open.as_mut().now_or_never().is_none(), "it waits for the read");
    answer.send(page(9)).unwrap();
    assert_eq!(cursor(read.now_or_never().unwrap()), Some(9));
    assert_eq!(cursor(open.now_or_never().unwrap()), Some(9));
}

#[test]
fn a_read_is_out_until_answered() {
    let ahead = Ahead::default();
    let read = ahead.start("run-a", || ready(None)).unwrap();
    assert!(ahead.out());
    read.now_or_never();
    assert!(!ahead.out());
}
