use std::sync::{Arc, Mutex};
use std::time::Duration;

use galaius_ui_core::client::{Error, Server, Session};
use galaius_ui_core::platform::{Call, Pending, Platform, Reply, Store, Transport};
use galaius_ui_core::tokens::Theme;
use galaius_ui_core::words::Language;

use super::Visit;
use crate::conversation::{Part, Project};
use crate::node::Press;
use crate::places::told::Line;
use crate::places::{List, Places, Spot};
use crate::tried::Window;

/// A server of one board: a request that waits for him, one at work, a question and a news.
#[derive(Clone, Default)]
struct Here(Arc<Mutex<Served>>);

#[derive(Default)]
struct Served {
    asked: Vec<String>,
    told: Vec<(String, String, serde_json::Value)>,
    refuses: bool,
    shuts: u16,
    replied: bool,
}

impl Transport for Here {
    fn call<T: Send + 'static>(&self, call: Call, read: impl FnOnce(Reply) -> Result<T, Error> + Send + 'static) -> Pending<Result<T, Error>> {
        let mut served = self.0.lock().unwrap();
        let path = call.url.split_once("/v1").map(|(_, path)| path.to_owned()).unwrap_or_default();
        let answers = |status: u16, body: String| -> Pending<Result<T, Error>> { Box::pin(std::future::ready(if status < 400 { read(Reply { status, body: body.into_bytes(), ..Reply::default() }) } else { Err(Error::refusal(status, b"{}")) })) };
        if let Some((method, said)) = &call.write {
            if served.refuses {
                return answers(503, String::new());
            }
            served.replied = *method == "PUT";
            served.told.push(((*method).into(), path, serde_json::from_slice(said).unwrap_or_default()));
            return answers(200, "{}".into());
        }
        served.asked.push(path.clone());
        let body = match path.as_str() {
            "/bootstrap" => r#"{"account":{"account_id":"a","email":"a@example.com"},"workspaces":[],"current_workspace_id":"w","csrf_token":"proof","session_expires_at":"2099-01-01T00:00:00Z"}"#.to_owned(),
            "/workspaces/w/projects/p/asks?cards=1" if served.shuts > 0 => return answers(served.shuts, String::new()),
            "/workspaces/w/projects/p/asks?cards=1" => r#"{"asks":[{"id":"a1","title":"Garden","state":"not_started","last_asked":"2026-12-30T09:00:00Z","times":1},{"id":"a2","title":"Gate","state":"building","last_asked":"2026-12-30T09:00:00Z","times":2}]}"#.to_owned(),
            "/workspaces/w/asks?ask=a1" => r#"{"asks":[{"id":"a1","title":"Garden","raised":[{"at":"2026-12-30T09:00:00Z","words":"Dig it","conversation":"session:x:run"}]}]}"#.to_owned(),
            "/workspaces/w/for-you" => {
                let gone = served.told.iter().any(|(_, _, said)| said["id"] == "q");
                let asks = r#"{"id":"q","text":"Which one?","what":"question","created_at":"2026-12-30T09:00:00Z","project":{"id":"p","name":"P"},"answers":[{"key":"0","label":"This"}],"own_words":true,"press":"here"},"#;
                format!(r#"{{"items":[{}{{"id":"n","text":"Told","what":"news","created_at":"2026-12-29T09:00:00Z","project":{{"id":"p","name":"P"}}}}]}}"#, if gone { "" } else { asks })
            }
            "/news/replies?workspace=w" if served.replied => r#"{"replies":[{"ask":"a1","answer":"Dig deeper","left_at":null}],"dealt":{}}"#.to_owned(),
            "/news/replies?workspace=w" => r#"{"replies":[],"dealt":{}}"#.to_owned(),
            "/workspaces/w/projects" if served.shuts > 0 => return answers(served.shuts, String::new()),
            "/workspaces/w/projects" => r#"[{"id":"p","name":"P"}]"#.to_owned(),
            "/workspaces/w/project-conversations?limit=50" if served.refuses => return answers(503, String::new()),
            "/workspaces/w/project-conversations?limit=50" => r#"[{"run_id":"r","title":"T","state":"done","projects":["p"]}]"#.to_owned(),
            other => panic!("{other}"),
        };
        answers(200, body)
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

fn opened(here: &Here, window: &Window, list: List) -> Visit<Here, Window> {
    let spot = Spot { list, workspace: "w".into(), project: Some(Project { id: "p".into(), name: "P".into() }), english: true, ..Spot::default() };
    let visit = Visit::new(here.clone(), window.clone(), Places { spot, ..Places::default() });
    visit.begins(None);
    window.settles();
    visit
}

/// What was written to the server, without what a news read says of itself.
fn told(here: &Here) -> Vec<(String, String, serde_json::Value)> {
    here.0.lock().unwrap().told.iter().filter(|(_, _, said)| said["opened"].is_null()).cloned().collect()
}

#[test]
fn a_board_is_read_whole_before_it_is_drawn_and_a_reply_waits_on_its_card() {
    let (here, window) = (Here::default(), Window::default());
    let visit = opened(&here, &window, List::Board);
    assert_eq!(window.rows(), ["title", "lanes"]);
    visit.pressed(&Press::Open("a1".into()));
    window.settles();
    assert_eq!((window.part("over"), window.part("dock")), (["where", "title", "raise-0", "keys"].map(String::from).to_vec(), ["says", "box-a1"].map(String::from).to_vec()));
    window.0.field.replace("Dig deeper ".into());
    visit.typed();
    assert_eq!(window.0.kept.borrow().get("galaius-draft a1").map(String::as_str), Some("Dig deeper "));
    here.0.lock().unwrap().refuses = true;
    visit.pressed(&Press::Send);
    window.settles();
    // It did not leave: his words are in the box again.
    assert_eq!((window.0.field.borrow().as_str(), window.part("dock").len(), told(&here).len()), ("Dig deeper", 2, 0));
    here.0.lock().unwrap().refuses = false;
    visit.pressed(&Press::Send);
    visit.pressed(&Press::Send);
    window.settles();
    let sent = told(&here);
    assert_eq!((sent.len(), sent[0].0.as_str(), sent[0].1.as_str(), sent[0].2["run"].as_str(), sent[0].2["text"].as_str()), (1, "PUT", "/news/replies", Some("session:x:run"), Some("Dig deeper")));
    assert!(window.part("over").contains(&"reply".into()) && window.part("dock").is_empty() && window.0.kept.borrow().is_empty());
    visit.pressed(&Press::Drop("a1".into()));
    window.settles();
    assert_eq!((told(&here)[1].0.as_str(), told(&here)[1].1.as_str(), window.part("dock").len()), ("DELETE", "/news/replies/a1", 2));
    assert_eq!(window.0.address.borrow().as_slice(), ["card=a1"]);
}

#[test]
fn an_answer_leaves_a_moment_later_and_can_be_taken_back_till_then() {
    let (here, window) = (Here::default(), Window::default());
    let visit = opened(&here, &window, List::Waits);
    visit.pressed(&Press::Answer("q".into(), "0".into()));
    window.settles();
    assert!(told(&here).is_empty());
    visit.pressed(&Press::Undo("q".into()));
    *window.0.passed.borrow_mut() = Duration::from_secs(6);
    window.settles();
    assert!(told(&here).is_empty(), "taken back, it never leaves");
    *window.0.passed.borrow_mut() = Duration::ZERO;
    visit.pressed(&Press::Answer("q".into(), "0".into()));
    // He goes away before the moment is over: it leaves at once, and once.
    visit.leaves();
    *window.0.passed.borrow_mut() = Duration::from_secs(6);
    window.settles();
    assert_eq!(told(&here).iter().map(|(_, _, said)| said["key"].as_str()).collect::<Vec<_>>(), [Some("0")]);
    // It stays where it stood, and says what he answered.
    assert_eq!(window.rows(), ["title", "item-n", "item-q"]);
}

#[test]
fn a_news_opened_is_read_and_what_is_pressed_early_is_done_once_it_is_read() {
    let (here, window) = (Here::default(), Window::default());
    let spot = Spot { list: List::Waits, workspace: "w".into(), ..Spot::default() };
    let visit = Visit::new(here.clone(), window.clone(), Places { spot, ..Places::default() });
    visit.begins(None);
    visit.pressed(&Press::Open("n".into()));
    assert!(window.part("over").is_empty());
    window.settles();
    assert!(window.part("over").contains(&"title".into()) && visit.shown(|shown| shown.item("n").is_some_and(|item| item.read)));
    let told = here.0.lock().unwrap().told.clone();
    assert_eq!((told.len(), told[0].2["key"].as_str(), told[0].2["opened"].as_bool()), (1, Some("seen"), Some(true)));
    visit.pressed(&Press::Shut);
    assert!(window.part("over").is_empty() && visit.shown(|shown| shown.part(Part::Dock).is_empty()));
}

#[test]
fn a_board_he_may_not_read_any_more_leaves_and_one_that_failed_is_asked_again() {
    for (status, gone) in [(403, true), (404, true), (500, false)] {
        let (here, window) = (Here::default(), Window::default());
        here.0.lock().unwrap().shuts = status;
        let visit = opened(&here, &window, List::Board);
        assert_eq!((*window.0.gone.borrow(), window.rows().len()), (gone, if gone { 0 } else { 2 }), "{status}");
        if !gone {
            here.0.lock().unwrap().shuts = 0;
            visit.pressed(&Press::Reread);
            window.settles();
            assert_eq!(window.rows(), ["title", "lanes"]);
        }
    }
}

#[test]
fn a_box_already_there_when_the_page_opens_has_what_he_had_typed_and_never_loses_what_he_types_meanwhile() {
    for (typed, held) in [("", "kept"), ("new", "new")] {
        let (here, window) = (Here::default(), Window::default());
        window.0.kept.borrow_mut().insert("galaius-draft a1".into(), "kept".into());
        window.0.field.replace(typed.into());
        let spot = Spot { list: List::Board, workspace: "w".into(), project: Some(Project { id: "p".into(), name: "P".into() }), ..Spot::default() };
        let visit = Visit::new(here.clone(), window.clone(), Places { spot, ..Places::default() });
        visit.stands("?card=a1", true);
        visit.typed();
        visit.begins(None);
        window.settles();
        assert_eq!((window.0.field.borrow().as_str(), window.0.kept.borrow()["galaius-draft a1"].as_str()), (held, held));
    }
}

#[test]
fn his_projects_stand_without_the_reads_they_can_do_without_and_not_without_their_own() {
    let (here, window) = (Here::default(), Window::default());
    here.0.lock().unwrap().refuses = true;
    let visit = opened(&here, &window, List::Projects);
    let goes = |visit: &Visit<Here, Window>| visit.shown(|shown| shown.part(Part::Rows)[0].goes.clone().unwrap());
    assert_eq!((window.rows(), goes(&visit), *window.0.gone.borrow()), (vec!["project-p".to_owned()], "/#chat?project=p".to_owned(), false));
    here.0.lock().unwrap().refuses = false;
    visit.pressed(&Press::Reread);
    window.settles();
    assert_eq!((goes(&visit), window.0.kept.borrow().get("galaius-opens p").map(String::as_str)), ("/c/r".to_owned(), Some("r")));
    // The next time, they stand on their conversations before anything is read.
    let spot = Spot { list: List::Projects, workspace: "w".into(), lines: vec![Line { id: "p".into(), name: "P".into(), ..Line::default() }], ..Spot::default() };
    let next = Visit::new(here.clone(), window.clone(), Places { spot, ..Places::default() });
    assert_eq!(goes(&next), "/c/r");
    let (here, window) = (Here::default(), Window::default());
    here.0.lock().unwrap().shuts = 500;
    opened(&here, &window, List::Projects);
    assert_eq!((window.rows(), *window.0.gone.borrow()), (vec!["unread".to_owned()], false));
}
