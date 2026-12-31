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
    /// None of its agents works, and it stopped before its end.
    rests: bool,
    /// An agent asks him something.
    asks: bool,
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
        if path.ends_with("/transcriptions") {
            let status = if served.refuses { 503 } else { 200 };
            return Box::pin(std::future::ready(read(Reply { status, body: br#"{"text":" said "}"#.to_vec(), ..Reply::default() })));
        }
        let body = if path == "/bootstrap" {
            r#"{"account":{"account_id":"a","email":"a@example.com"},"workspaces":[],"current_workspace_id":"w","csrf_token":"proof","session_expires_at":"2099-01-01T00:00:00Z"}"#.to_owned()
        } else if let Some((_, said)) = &call.write {
            if served.refuses {
                return Box::pin(std::future::ready(read(Reply { status: 503, ..Reply::default() })));
            }
            if path.contains("/files?name=") {
                return Box::pin(std::future::ready(read(Reply { status: 200, body: br#"{"key":"f1","name":"a.txt"}"#.to_vec(), ..Reply::default() })));
            }
            if path.ends_with("/stop") {
                return Box::pin(std::future::ready(read(Reply { status: 200, body: br#"{"unreachable":{"a1":"pc_away"}}"#.to_vec(), ..Reply::default() })));
            }
            if path.ends_with("/resume") {
                return Box::pin(std::future::ready(read(Reply { status: 200, body: b"{}".to_vec(), ..Reply::default() })));
            }
            let said: serde_json::Value = serde_json::from_slice(said).unwrap();
            if path == "/news/answer" {
                served.taken.push((format!("{} {}", said["id"].as_str().unwrap(), said["key"].as_str().unwrap_or("-")), said["text"].as_str().unwrap_or_default().to_owned()));
                served.told += 1;
                return Box::pin(std::future::ready(read(Reply { status: 200, body: b"{}".to_vec(), ..Reply::default() })));
            }
            served.carried += said["files"].as_array().map_or(0, Vec::len);
            let key = call.headers.iter().find(|(name, _)| name.eq_ignore_ascii_case("idempotency-key")).map(|(_, key)| key.clone()).unwrap();
            served.taken.push((key, said["text"].as_str().unwrap().to_owned()));
            "{}".to_owned()
        } else if path.contains("transcript?before=") {
            if served.tears {
                return Box::pin(std::future::ready(read(Reply { status: 502, ..Reply::default() })));
            }
            if path.contains("before=200") { format!(r#"{{"items":[{}],"before":100}}"#, line("final", "b", "two", "")) } else { format!(r#"{{"items":[{}]}}"#, line("final", "a", "one", "")) }
        } else if path.contains("/step?line=") {
            if served.tears {
                return Box::pin(std::future::ready(read(Reply { status: 502, ..Reply::default() })));
            }
            r#"{"step":{"at":10,"kind":"tool","ok":true,"input":{"text":"ls"},"output":{"text":"a.txt"}},"rest":"here"}"#.to_owned()
        } else if path.ends_with("/agents") {
            r#"[{"run_id":"a1","name":"task","role":"maker","status":"working"}]"#.to_owned()
        } else if path.ends_with("/for-you") {
            let gone = served.taken.iter().any(|(key, _)| key.starts_with("q1"));
            if gone || !served.asks { "{}".to_owned() } else {
                r#"{"total":2,"items":[{"id":"q1","kind":"question","what":"question","text":"Which one?","answers":[{"key":"0","label":"This"},{"key":"1","label":"That","detail":"Later"}],"advised":1,"own_words":true,"press":"here","conversation":"","anchor":{"run":"","at":9}},
                    {"id":"q2","kind":"question","what":"question","text":"Elsewhere?","conversation":"other"},{"id":"n1","kind":"message","what":"news","text":"Told","conversation":""}]}"#.to_owned()
            }
        } else if path.contains("events?page=") && served.shuts > 0 {
            let status = served.shuts;
            return Box::pin(std::future::ready(Err(Error::refusal(status, b"{}"))));
        } else if path.ends_with("/project-conversations/") && served.rests {
            r#"{"run_id":"","title":"T","state":"failed","at_work":[]}"#.to_owned()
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
    shown: RefCell<Vec<String>>,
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
    fn ends(&self) -> (bool, bool) {
        (*self.0.near.borrow(), !*self.0.near.borrow())
    }
    fn first_seen(&self) -> Option<String> {
        self.rows().last().cloned()
    }
    fn shows(&self, key: &str) {
        self.0.shown.borrow_mut().push(key.to_owned());
    }
    fn hears(&self) -> Pending<Option<Vec<u8>>> {
        Box::pin(std::future::ready(Some(vec![1, 2])))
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
    talk.begins(None);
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
        talk.begins(None);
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
fn a_step_is_read_whole_and_left_for_its_work() {
    let (here, window) = (Here::default(), Window::default());
    let talk = opened(&here, &window);
    talk.0.shown.borrow_mut().items = serde_json::from_str(&format!("[{},{}]", line("sent", "m", "asked", ""), line("step", "s", "does", ""))).unwrap();
    here.0.lock().unwrap().tears = true;
    talk.pressed(&Press::Line("10.1".into()));
    window.settles();
    assert_eq!(window.part("over"), ["title", "about", "quiet"]);
    here.0.lock().unwrap().tears = false;
    talk.pressed(&Press::Reread);
    window.settles();
    assert_eq!(window.part("over"), ["title", "about", "given-name", "given", "returned-name", "returned"]);
    talk.pressed(&Press::Copy("returned".into()));
    assert_eq!(*window.0.copied.borrow(), "a.txt");
    talk.pressed(&Press::Shut);
    assert_eq!(window.0.address.borrow().clone(), [Over::Line(10, 1), Over::Work(10)]);
}

#[test]
fn everything_stops_only_once_he_said_so_and_what_did_not_is_told() {
    let (here, window) = (Here::default(), Window::default());
    let talk = opened(&here, &window);
    let stopped = || here.0.lock().unwrap().asked.iter().filter(|path| path.ends_with("/stop")).count();
    talk.pressed(&Press::Stop);
    assert_eq!((window.part("joined"), stopped()), (vec!["stop-ask".to_owned()], 0));
    talk.pressed(&Press::Stop);
    assert!(window.part("joined").is_empty());
    talk.pressed(&Press::Stop);
    talk.pressed(&Press::StopAll);
    let asked = window.part("joined");
    window.settles();
    assert_eq!((asked.len(), stopped()), (0, 1));
    // Its record still says one is at work: told to stop again, it can be.
    assert!(talk.0.shown.borrow().facts.works);
    talk.0.shown.borrow_mut().facts.at_work = 0;
    talk.pressed(&Press::Stop);
    assert_eq!(stopped(), 2, "one alone stops at once");
}

#[test]
fn a_conversation_that_stopped_is_asked_to_go_on_once() {
    let (here, window) = (Here::default(), Window::default());
    here.0.lock().unwrap().rests = true;
    let talk = opened(&here, &window);
    assert_eq!(window.rows().last().map(String::as_str), Some("end"));
    here.0.lock().unwrap().refuses = true;
    talk.pressed(&Press::GoOn);
    window.settles();
    assert_eq!(talk.0.shown.borrow().resume, crate::conversation::Resume::Failed);
    here.0.lock().unwrap().refuses = false;
    talk.pressed(&Press::GoOn);
    window.settles();
    assert_eq!(talk.0.shown.borrow().resume, crate::conversation::Resume::Asked);
}

#[test]
fn what_changed_just_after_its_record_was_read_is_asked_again_once() {
    let (here, window) = (Here::default(), Window::default());
    let talk = opened(&here, &window);
    let work = || window.0.work.borrow().len();
    talk.0.due.set(false);
    let before = work();
    talk.knows();
    talk.knows();
    assert_eq!(work(), before + 1);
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

#[test]
fn a_question_is_answered_on_its_card_by_a_press_or_in_his_words_and_none_of_them_is_lost() {
    let (here, window) = (Here::default(), Window::default());
    here.0.lock().unwrap().asks = true;
    let talk = opened(&here, &window);
    // Where it was asked, before the line that came after it; another conversation's, and what only tells, are not here.
    assert_eq!(window.rows(), ["older", "asks-q1", "c"]);
    here.0.lock().unwrap().refuses = true;
    talk.pressed(&Press::Own("q1".into()));
    assert_eq!(window.part("joined"), ["own"]);
    window.writes(" The third ");
    talk.pressed(&Press::Send);
    assert_eq!((window.written().as_str(), window.part("joined").len()), ("", 0));
    window.settles();
    assert_eq!((window.written().as_str(), window.part("joined"), here.0.lock().unwrap().taken.len()), ("The third", vec!["own".to_owned()], 0));
    // He changes his mind: the ready answer, once however often he presses; it stays said once the server forgets it.
    here.0.lock().unwrap().refuses = false;
    talk.pressed(&Press::Answer("q1".into(), "1".into()));
    talk.pressed(&Press::Answer("q1".into(), "0".into()));
    window.settles();
    assert_eq!(here.0.lock().unwrap().taken, [("q1 1".to_owned(), String::new())]);
    assert_eq!((window.rows(), window.part("joined").len(), window.written().as_str()), (vec!["older".to_owned(), "asks-q1".into(), "c".into()], 0, "The third"));
}

#[test]
fn what_he_says_is_written_after_his_words_and_kept_until_it_is() {
    let (here, window) = (Here::default(), Window::default());
    let talk = opened(&here, &window);
    window.writes("I ");
    here.0.lock().unwrap().refuses = true;
    talk.pressed(&Press::Speak);
    window.settles();
    assert_eq!((window.written().as_str(), window.part("joined")), ("I ", vec!["voice".to_owned()]));
    here.0.lock().unwrap().refuses = false;
    talk.pressed(&Press::Speak);
    window.settles();
    assert_eq!((window.written().as_str(), window.part("joined").len(), window.0.kept.borrow().len()), ("I said", 0, 1));
}

#[test]
fn the_keys_of_the_box_go_to_his_message_before_and_to_the_last_line() {
    let (here, window) = (Here::default(), Window::default());
    let talk = Talk::new(here.clone(), window.clone(), Conversation::default());
    talk.0.shown.borrow_mut().items = serde_json::from_str(&format!("[{},{},{}]", line("sent", "m", "asked", ""), line("step", "s", "does", ""), line("final", "z", "done", ""))).unwrap();
    talk.pressed(&Press::Before);
    assert_eq!(*window.0.shown.borrow(), ["m"]);
    // The first line is far, the last one near: only the way up is lit.
    let shown = talk.0.shown.borrow();
    assert_eq!((shown.far, shown.before("work-z"), shown.before("m")), (false, Some("m"), None));
}
