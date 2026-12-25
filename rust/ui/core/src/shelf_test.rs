use std::io;

use super::*;
use crate::platform::Kept as _;

/// What is kept, and how many times something was written.
#[derive(Clone, Default)]
struct Memory(Arc<Mutex<(HashMap<String, Vec<u8>>, usize)>>);

impl Store for Memory {
    fn read(&self, key: &str) -> Option<Vec<u8>> {
        self.0.lock().unwrap().0.get(key).cloned()
    }
    fn write(&self, key: &str, bytes: &[u8]) -> io::Result<()> {
        let mut held = self.0.lock().unwrap();
        held.0.insert(key.into(), bytes.into());
        held.1 += usize::from(!key.ends_with("owner"));
        Ok(())
    }
    fn remove(&self, key: &str) {
        self.0.lock().unwrap().0.remove(key);
    }
    fn clear(&self, folder: &str, older: Duration) {
        self.0.lock().unwrap().0.retain(|key, _| !older.is_zero() || !key.starts_with(folder));
    }
}

fn answer(status: u16, body: &str, version: Option<&str>) -> Reply {
    Reply { status, body: body.into(), cookies: None, version: version.map(str::to_owned) }
}

#[test]
fn an_answer_is_held_for_the_next_start_and_named_by_its_version() {
    let (store, server) = (Memory::default(), Server::from("https://galaius.example"));
    let slot = || Shelf::of(store.clone(), &server, "me").slot("/projects", Language::English);
    assert!(slot().held().is_none() && slot().version().is_none());
    slot().taken(answer(200, "[1]\n[2]", Some("W/\"a\""))).unwrap();
    // Another start: nothing in memory, all of it on the shelf.
    assert_eq!((slot().held().unwrap().body, slot().version().as_deref()), (b"[1]\n[2]".to_vec(), Some("W/\"a\"")));
    assert_eq!(slot().taken(answer(UNCHANGED, "", None)).unwrap().body, b"[1]\n[2]");
    // An answer without a version is held too, and asks for nothing.
    slot().taken(answer(200, "[3]", None)).unwrap();
    assert_eq!((slot().held().unwrap().body, slot().version()), (b"[3]".to_vec(), None));
}

#[test]
fn the_same_answer_is_written_once_and_a_failure_never() {
    let store = Memory::default();
    let slot = Shelf::of(store.clone(), &Server::from("https://galaius.example"), "me").slot("/for-you", Language::English);
    for _ in 0..3 {
        slot.taken(answer(200, "{}", None)).unwrap();
    }
    assert!(slot.taken(answer(502, "<html>", None)).is_err() && matches!(slot.taken(answer(401, "", None)), Err(Error::SignedOut)));
    assert_eq!(slot.held().unwrap().body, b"{}");
    assert_eq!(store.0.lock().unwrap().1, 1);
    slot.taken(answer(200, &"x".repeat(LARGEST + 1), None)).unwrap();
    assert_eq!(store.0.lock().unwrap().1, 1);
}

#[test]
fn an_unchanged_answer_that_is_gone_is_asked_whole_the_next_time() {
    let store = Memory::default();
    let slot = Shelf::of(store.clone(), &Server::from("https://galaius.example"), "me").slot("/projects", Language::English);
    slot.taken(answer(200, "[]", Some("v"))).unwrap();
    store.0.lock().unwrap().0.clear();
    assert_eq!(slot.version().as_deref(), Some("v"));
    assert!(slot.taken(answer(UNCHANGED, "", None)).is_err());
    assert_eq!(slot.version(), None);
}

#[test]
fn a_new_sign_in_starts_with_nothing_of_the_one_before() {
    use crate::client::Session;
    let (store, server) = (Memory::default(), Server::from("https://galaius.example"));
    Shelf::of(store.clone(), &server, "me").slot("/projects", Language::English).taken(answer(200, "[]", None)).unwrap();
    store.write(&crate::state::Snapshot::key(&server), b"{}").unwrap();
    Session::of_page(&server).begin(&store, &server);
    assert_eq!(store.0.lock().unwrap().0.keys().cloned().collect::<Vec<_>>(), [Session::key(&server)]);
}

#[test]
fn nobody_reads_the_answers_of_another() {
    let (store, server) = (Memory::default(), Server::from("https://galaius.example"));
    let of = |owner: &str, language| Shelf::of(store.clone(), &server, owner).slot("/projects", language);
    let answers = || store.0.lock().unwrap().0.keys().filter(|key| !key.ends_with("owner")).count();
    of("me", Language::English).taken(answer(200, "[]", None)).unwrap();
    assert!(of("me", Language::French).held().is_none() && of("me", Language::English).held().is_some());
    // Another account signs in: nothing of the one before stays, and its last answers on their way are not kept.
    let mine = of("me", Language::English);
    assert!(of("you", Language::English).held().is_none());
    assert_eq!(answers(), 0);
    mine.taken(answer(200, "[1]", None)).unwrap();
    assert_eq!(answers(), 0);
    // He signs out: the same.
    let yours = of("you", Language::English);
    yours.taken(answer(200, "[2]", None)).unwrap();
    assert_eq!(answers(), 1);
    Shelf::end(&store, &server);
    yours.taken(answer(200, "[3]", None)).unwrap();
    assert!(store.0.lock().unwrap().0.is_empty());
}
