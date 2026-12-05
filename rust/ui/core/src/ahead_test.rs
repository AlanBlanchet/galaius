use super::*;

fn page(cursor: i64) -> StreamPage {
    serde_json::from_value(serde_json::json!({ "machine_id": "pc-1", "events": { "cursor": cursor } })).unwrap()
}

#[test]
fn a_page_read_ahead_opens_its_conversation_once() {
    let ahead = Ahead::default();
    ahead.keep("run-a", Some(page(7)), Instant::now());
    assert_eq!(ahead.take("run-a").map(|page| page.events.cursor), Some(Some(7)));
    assert_eq!(ahead.take("run-a"), None, "taken: the next open reads again");
    assert_eq!(ahead.take("run-b"), None, "never read ahead");
}

#[test]
fn a_stale_or_refused_read_opens_nothing() {
    let ahead = Ahead::default();
    ahead.keep("stale", Some(page(1)), Instant::now() - FRESH - Duration::from_millis(1));
    ahead.keep("refused", None, Instant::now());
    assert_eq!((ahead.take("stale"), ahead.take("refused")), (None, None));
}

#[test]
fn an_open_joins_the_read_still_out() {
    let ahead = Ahead::default();
    let read = Arc::new(Read { at: Instant::now(), page: Mutex::new(None), answered: Condvar::new() });
    ahead.reads.lock().unwrap().insert("run-a".into(), read.clone());
    let answering = std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(50));
        read.answer(Some(page(9)));
    });
    assert_eq!(ahead.take("run-a").map(|page| page.events.cursor), Some(Some(9)));
    answering.join().unwrap();
}

#[test]
fn a_read_still_out_is_said_until_answered() {
    let ahead = Ahead::default();
    assert!(!ahead.out());
    let read = Arc::new(Read { at: Instant::now(), page: Mutex::new(None), answered: Condvar::new() });
    ahead.reads.lock().unwrap().insert("run-a".into(), read.clone());
    assert!(ahead.out());
    read.answer(None);
    assert!(!ahead.out());
}
