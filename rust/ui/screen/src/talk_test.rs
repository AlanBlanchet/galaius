use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use futures_util::task::noop_waker;
use galaius_ui_core::client::{Error, Server, Session};
use galaius_ui_core::platform::{Call, Clock, Pending, Platform, Reply, Store, Transport};
use galaius_ui_core::tokens::Theme;
use galaius_ui_core::words::Language;

use super::{Place, Talk};
use crate::conversation::{Conversation, Over, Part};
use crate::node::{Block, Press};

/// A server of one conversation: two older pages, a newest one, and what is written to it.
#[derive(Clone, Default)]
struct Here(Arc<Mutex<Served>>);

#[derive(Default)]
struct Served {
    asked: Vec<String>,
    /// Refuses the writes, or the older pages.
    refuses: bool,
    tears: bool,
    /// The status it answers the first page with (0: it answers).
    shuts: u16,
    /// What its messages say they carry.
    carried: usize,
    /// The keys of the messages taken, and whether they were told back.
    taken: Vec<(String, String)>,
    told: usize,
}

fn line(kind: &str, id: &str, text: &str, message: &str) -> String {
    format!(r#"{{"id":"{id}","at":10,"kind":"{kind}","text":"{text}","message_id":"{message}"}}"#)
}

impl Transport for Here {
    fn call<T: Send + 'static>(&self, call: Call, read: impl FnOnce(Reply) -> Result<T, Error> + Send + 'static) -> Pending<Result<T, Error>> {
        let mut served = self.0.lock().unwrap();
        let path = call.url.split_once("/v1").map(|(_, path)| path.to_owned()).unwrap_or_default();
        served.asked.push(path.clone());
        let body = if path == "/bootstrap" {
            r#"{"account":{"account_id":"a","email":"a@example.com"},"workspaces":[],"current_workspace_id":"w","csrf_token":"proof","session_expires_at":"2099-01-01T00:00:00Z"}"#.to_owned()
        } else if let Some((_, said)) = &call.write {
            if served.refuses {
                return Box::pin(std::future::ready(read(Reply { status: 503, ..Reply::default() })));
            }
            if path.contains("/files?name=") {
                return Box::pin(std::future::ready(read(Reply { status: 200, body: br#"{"key":"f1","name":"a.txt"}"#.to_vec(), ..Reply::default() })));
            }
            let said: serde_json::Value = serde_json::from_slice(said).unwrap();
            served.carried += said["files"].as_array().map_or(0, Vec::len);
            let key = call.headers.iter().find(|(name, _)| name.eq_ignore_ascii_case("idempotency-key")).map(|(_, key)| key.clone()).unwrap();
            served.taken.push((key, said["text"].as_str().unwrap().to_owned()));
            "{}".to_owned()
        } else if path.contains("transcript?before=") {
            if served.tears {
                return Box::pin(std::future::ready(read(Reply { status: 502, ..Reply::default() })));
            }
            if path.contains("before=200") { format!(r#"{{"items":[{}],"before":100}}"#, line("final", "b", "two", "")) } else { format!(r#"{{"items":[{}]}}"#, line("final", "a", "one", "")) }
        } else if path.ends_with("/agents") {
            r#"[{"run_id":"a1","name":"task","role":"maker","status":"working"}]"#.to_owned()
        } else if path.contains("events?page=") && served.shuts > 0 {
            let status = served.shuts;
            return Box::pin(std::future::ready(Err(Error::refusal(status, b"{}"))));
        } else if path.ends_with("/project-conversations/") {
            r#"{"run_id":"","title":"T","state":"done","started_at":"2026-12-01T00:00:00Z","updated_at":"2026-12-01T00:00:00Z","at_work":["a1"]}"#.to_owned()
        } else if path.contains("events?page=") {
            format!(r#"{{"events":{{"cursor":300,"before":200,"items":[{}]}}}}"#, line("final", "c", "three", ""))
        } else {
            let Some((key, text)) = served.taken.get(served.told).cloned() else { return Box::pin(std::future::pending()) };
            served.told += 1;
            format!(r#"{{"cursor":{},"items":[{}]}}"#, 300 + served.told, line("sent", &format!("m{}", served.told), &text, &key))
        };
        Box::pin(std::future::ready(read(Reply { status: 200, body: body.into_bytes(), ..Reply::default() })))
    }
}

impl Store for Here {
    fn read(&self, _: &str) -> Option<Vec<u8>> {
        None
    }
    fn write(&self, _: &str, _: &[u8]) -> std::io::Result<()> {
        Ok(())
    }
    fn remove(&self, _: &str) {}
    fn clear(&self, _: &str, _: Duration) {}
}

impl Platform for Here {
    fn server(&self) -> Server {
        Server::from("https://galaius.example")
    }
    fn session(&self, server: &Server) -> Option<Session> {
        Some(Session::of_page(server))
    }
    fn setting(&self, _: &str) -> Option<String> {
        None
    }
    fn since_start(&self) -> Duration {
        Duration::ZERO
    }
    fn sign_in(&self, _: &Server, _: Theme, _: impl Fn(&str) + Send + 'static) -> Pending<Result<Session, Error>> {
        Box::pin(std::future::ready(Err(Error::SignedOut)))
    }
    fn open(&self, _: &str) {}
    fn hand(&self, _: &str, _: Vec<u8>) -> Result<(), Error> {
        Ok(())
    }
    fn language(&self) -> Language {
        Language::English
    }
}

#[derive(Clone)]
struct Never;

impl Clock for Never {
    fn rest(&self, _: Duration) -> Pending<()> {
        Box::pin(std::future::pending())
    }
}

/// A window with no picture: what it was asked to do.
#[derive(Clone, Default)]
struct Window(Rc<Seen>);

#[derive(Default)]
struct Seen {
    work: RefCell<Vec<Pending<()>>>,
    keys: RefCell<HashMap<&'static str, Vec<String>>>,
    address: RefCell<Vec<Over>>,
    gone: RefCell<bool>,
    near: RefCell<bool>,
    copied: RefCell<String>,
    field: RefCell<String>,
    kept: RefCell<HashMap<String, String>>,
}

impl Window {
    /// Runs all that can go on until nothing does.
    fn settles(&self) {
        let waker = noop_waker();
        let mut turn = std::task::Context::from_waker(&waker);
        for _ in 0..50 {
            let work: Vec<_> = self.0.work.borrow_mut().drain(..).collect();
            let rest: Vec<_> = work.into_iter().filter_map(|mut one| one.as_mut().poll(&mut turn).is_pending().then_some(one)).collect();
            self.0.work.borrow_mut().extend(rest);
        }
    }

    fn rows(&self) -> Vec<String> {
        self.part("rows")
    }

    fn part(&self, part: &str) -> Vec<String> {
        self.0.keys.borrow().get(part).cloned().unwrap_or_default()
    }
}

impl Place for Window {
    type Clock = Never;

    fn clock(&self) -> Never {
        Never
    }
    fn now(&self) -> f64 {
        10.0
    }
    fn runs(&self, work: Pending<()>) {
        self.0.work.borrow_mut().push(work);
    }
    fn draws(&self, part: Part, blocks: &[Block]) {
        self.0.keys.borrow_mut().insert(part.name(), blocks.iter().filter_map(|block| block.key.clone()).collect());
    }
    fn stands(&self, over: Over) {
        self.0.address.borrow_mut().push(over);
    }
    fn picks(&self) -> Pending<Vec<(String, Vec<u8>)>> {
        Box::pin(std::future::ready(vec![("a.txt".into(), b"abc".to_vec())]))
    }
    fn gone(&self) {
        *self.0.gone.borrow_mut() = true;
    }
    fn near_top(&self) -> bool {
        *self.0.near.borrow()
    }
    fn to_end(&self) {}
    fn copies(&self, words: &str) {
        *self.0.copied.borrow_mut() = words.into();
    }
    fn written(&self) -> String {
        self.0.field.borrow().clone()
    }
    fn writes(&self, words: &str) {
        *self.0.field.borrow_mut() = words.into();
    }
    fn kept(&self, name: &str) -> Option<String> {
        self.0.kept.borrow().get(name).cloned()
    }
    fn keeps(&self, name: &str, words: Option<&str>) {
        let mut kept = self.0.kept.borrow_mut();
        match words {
            Some(words) => drop(kept.insert(name.into(), words.into())),
            None => drop(kept.remove(name)),
        }
    }
}

fn opened(here: &Here, window: &Window) -> Talk<Here, Window> {
    let talk = Talk::new(here.clone(), window.clone(), Conversation::default());
    talk.begins();
    window.settles();
    talk
}

#[test]
fn older_pages_are_read_as_he_nears_the_top_and_one_that_failed_only_when_he_asks() {
    let (here, window) = (Here::default(), Window::default());
    let talk = opened(&here, &window);
    assert_eq!(window.rows(), ["older", "c"]);
    here.0.lock().unwrap().tears = true;
    *window.0.near.borrow_mut() = true;
    let tries = |here: &Here| here.0.lock().unwrap().asked.iter().filter(|path| path.contains("transcript")).count();
    for _ in 0..80 {
        talk.moved();
        window.settles();
    }
    assert_eq!(tries(&here), 1, "his scrolling does not ask again for what failed");
    here.0.lock().unwrap().tears = false;
    talk.pressed(&Press::Older);
    window.settles();
    assert_eq!((window.rows(), tries(&here)), (vec!["a".into(), "b".into(), "c".into()], 3));
}

#[test]
fn a_message_that_did_not_leave_loses_nothing_and_leaves_once() {
    let (here, window) = (Here::default(), Window::default());
    here.0.lock().unwrap().refuses = true;
    let talk = opened(&here, &window);
    window.writes("hello");
    talk.typed();
    assert_eq!(window.0.kept.borrow().len(), 1);
    talk.pressed(&Press::Send);
    assert_eq!((window.written().as_str(), window.0.kept.borrow().len()), ("", 0));
    window.settles();
    // Opened again, the words are in the box.
    let again = Window(Rc::new(Seen { kept: RefCell::new(window.0.kept.borrow().clone()), ..Seen::default() }));
    opened(&here, &again);
    assert_eq!(again.written(), "hello");
    // Sent again: the same key, drawn once, then the record's own line.
    here.0.lock().unwrap().refuses = false;
    let key = window.rows().pop().unwrap();
    talk.pressed(&Press::Again(key.clone()));
    window.settles();
    assert_eq!(here.0.lock().unwrap().taken, [(key, "hello".to_owned())]);
}

#[test]
fn what_he_presses_before_it_is_read_is_done_once_it_is_unless_he_goes_on_writing() {
    let early = |press: Press, goes_on: bool| {
        let (here, window) = (Here::default(), Window::default());
        let talk = Talk::new(here.clone(), window.clone(), Conversation::default());
        window.writes("early");
        talk.pressed(&press);
        assert_eq!((window.written().as_str(), here.0.lock().unwrap().taken.len()), ("early", 0));
        if goes_on {
            window.writes("early and");
            talk.typed();
        }
        talk.begins();
        window.settles();
        let taken = here.0.lock().unwrap().taken.len();
        let copied = window.0.copied.borrow().clone();
        (window.written(), taken, copied)
    };
    assert_eq!(early(Press::Send, false), (String::new(), 1, String::new()));
    assert_eq!(early(Press::Send, true), ("early and".into(), 0, String::new()));
    assert_eq!(early(Press::Copy("c".into()), false), ("early".into(), 0, "three".into()));
}

#[test]
fn what_he_opens_over_it_is_in_the_address_and_leaves_the_conversation_where_it_was() {
    let (here, window) = (Here::default(), Window::default());
    let talk = opened(&here, &window);
    let rows = window.rows();
    talk.pressed(&Press::Agents);
    window.settles();
    assert_eq!((window.part("over"), window.rows()), (vec!["title".to_owned(), "agent-a1".into()], rows));
    // Where it stood, said by the address itself, is not written there again.
    talk.stands(Over::Nothing, true);
    assert_eq!((window.part("over").len(), window.0.address.borrow().clone()), (0, vec![Over::Agents]));
}

#[test]
fn a_file_he_picks_leaves_with_his_message() {
    let (here, window) = (Here::default(), Window::default());
    let talk = opened(&here, &window);
    talk.pressed(&Press::Attach);
    window.settles();
    assert_eq!(window.part("joined").len(), 1);
    talk.pressed(&Press::Send);
    window.settles();
    assert_eq!((window.part("joined").len(), here.0.lock().unwrap().carried), (0, 1));
}

#[test]
fn a_conversation_that_is_not_his_any_more_leaves_the_screen_and_a_server_away_does_not() {
    for (status, gone) in [(401, true), (403, true), (404, true), (503, false)] {
        let (here, window) = (Here::default(), Window::default());
        here.0.lock().unwrap().shuts = status;
        opened(&here, &window);
        assert_eq!(*window.0.gone.borrow(), gone, "{status}");
    }
}
