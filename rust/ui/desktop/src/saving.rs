//! The files the web view saves, from its first word of one to what he does with it. The page draws the line that says
//! where a file went (`galaius:saving`, `shell::first_script`) and tells back which line he pressed: it is told a file's
//! name and whether it went to his Downloads, never a path, and names none.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use galaius_ui_core::platform::saved::{self, Choice, Place, Why};
use serde::Serialize;

use crate::rules::Act;

/// A file saved again within this time, the same to the last byte, is the one he has.
const AGAIN: Duration = Duration::from_secs(60);
/// A refused start is told as a failed end within this time, on the systems that tell it at all.
const TURNED_AWAY: Duration = Duration::from_secs(5);
/// The file he gave a place, asked for again, starts within this time: later, the place is no longer said for it.
const PLACED: Duration = Duration::from_secs(10);
/// A window he closed without an answer is followed by none he did not press for, for this long.
const QUIET: Duration = Duration::from_secs(30);
/// How many lines he is shown, and how many files wait at once for a place he is asked.
const LINES: usize = 4;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum State {
    Coming,
    Saved,
    /// He had it: nothing was written a second time.
    Again,
    Failed,
}

struct One {
    id: u64,
    url: String,
    /// The name the page gave it: what tells « the same file ».
    suggested: String,
    path: PathBuf,
    state: State,
    why: Option<Why>,
    /// Its file waits in the app's own folder for a place.
    held: bool,
    /// He is being asked where: nothing is said of it until he answers.
    asked: bool,
    /// Where he said, before it was whole.
    to: Option<Place>,
    /// How much of it came, and of how much, where the system says it.
    part: Option<(u64, u64)>,
    ended: Option<Instant>,
    /// He is told no more of it: he closed its line, another file came after it, or he wants it nowhere.
    shut: bool,
    /// Its end was said.
    told: bool,
}

impl One {
    /// The name the page is told while no file of it stands: without a number, which would tell it what is in his folder.
    fn given(&self) -> String {
        // Before it is shortened: a long one would lose more with its number than without.
        saved::plain_name(&saved::unmarked(&self.suggested))
    }

    /// What came of it goes. In his folder a system's web view takes its own unfinished file away (a Mac's leaves it, and
    /// starts none where a file is): one standing there is his.
    fn drops(&self) {
        if self.held || cfg!(target_os = "macos") {
            let _ = std::fs::remove_file(&self.path);
        }
    }
}

/// What the page is told of one file.
#[derive(Debug, Serialize, PartialEq)]
pub struct Line {
    pub id: u64,
    pub name: String,
    pub state: State,
    /// Its folder is his Downloads; otherwise one he chose, which the page is not told.
    pub downloads: bool,
    pub why: Option<Why>,
    /// « Open » opens it; otherwise it is seen in its folder alone.
    pub opens: bool,
    /// It can be given another place: whole already, held for one, or asked for again.
    pub moves: bool,
    /// The share of it that came, when it is known.
    pub part: Option<f64>,
    /// It can be asked of the server again.
    pub again: bool,
}

/// What a start of a file asks of the app.
#[derive(Debug, PartialEq)]
pub enum Begun {
    /// Goes there.
    At(PathBuf),
    /// Goes there, and he is asked where he wants it.
    Asks(PathBuf, u64),
    /// Nothing is fetched.
    Not,
}

/// What a press asks of the app's window.
#[derive(Debug, PartialEq)]
pub enum Then {
    Nothing,
    /// He chooses a place for that file, from this folder and name.
    Where(u64),
    /// The page asks the server for it again.
    Fetch { url: String, name: String },
}

pub struct Saving {
    pub choice: Choice,
    /// The app's own folder, for a file with no place yet.
    hold: PathBuf,
    all: Vec<One>,
    last: u64,
    /// The addresses just turned away.
    away: HashMap<String, Instant>,
    /// Where the next file of that address goes: he chose it before it was asked for again.
    next: Option<(String, Place, Instant)>,
    /// When he last closed a window of the app's without an answer.
    quiet: Option<Instant>,
}

impl Saving {
    pub fn new(choice: Choice, hold: PathBuf) -> Self {
        // What an earlier start held for him and never placed.
        let _ = std::fs::remove_dir_all(&hold);
        Self { choice, hold, all: Vec::new(), last: 0, away: HashMap::new(), next: None, quiet: None }
    }

    fn one(&mut self, id: u64) -> Option<&mut One> {
        self.all.iter_mut().find(|one| one.id == id)
    }

    /// He closed a window that asked him something.
    pub fn hush(&mut self) {
        self.quiet = Some(Instant::now());
    }

    /// Whether he is asked nothing now. `pressed`: when he last pressed; since he closed a window, he is there again.
    pub fn quiet(&mut self, pressed: Option<Instant>) -> bool {
        self.quiet = self.quiet.filter(|closed| closed.elapsed() < QUIET && pressed.is_none_or(|pressed| pressed < *closed));
        self.quiet.is_some()
    }

    fn holds(&self, id: u64, name: &str) -> Result<PathBuf, Why> {
        let folder = self.hold.join(id.to_string());
        std::fs::create_dir_all(&folder).map(|()| saved::free(&folder, name, |_| false)).map_err(|error| Why::of(&error))
    }

    /// The web view is about to fetch `url`, a file named `suggested`. `pressed`: when he last pressed.
    pub fn begins(&mut self, url: &str, suggested: &str, pressed: Option<Instant>) -> Begun {
        if self.all.iter().any(|one| one.state == State::Coming && one.url == url) {
            self.away.insert(url.to_owned(), Instant::now());
            return Begun::Not;
        }
        self.last += 1;
        let (id, name) = (self.last, saved::plain_name(suggested));
        let chosen = self.next.take_if(|(next, _, at)| next == url || at.elapsed() >= PLACED).filter(|(next, _, at)| next == url && at.elapsed() < PLACED).map(|(_, to, _)| to);
        // A page that saves file after file opens no window after window: the others are saved where his files go.
        let asked = chosen.is_none() && self.choice.ask && !self.quiet(pressed) && self.all.iter().filter(|one| one.asked).count() < LINES;
        let coming = |path: &Path| self.all.iter().any(|one| one.state == State::Coming && saved::alike(&one.path, path));
        let place = if asked || chosen.is_some() { Err(None) } else { self.choice.folder().map(|folder| saved::free(&folder, &name, coming)).map_err(Some) };
        // With no place to go to yet, or one he gave (what stands there goes only once this one is whole), it is kept in
        // the app's own folder.
        let (path, why, held) = match place {
            Ok(path) => (path, None, false),
            Err(why) => match self.holds(id, &name) {
                Ok(path) => (path, why, true),
                Err(why) => {
                    self.fails(id, url, suggested, &name, why);
                    return Begun::Not;
                }
            },
        };
        self.settle();
        self.all.push(One {
            id,
            url: url.to_owned(),
            suggested: suggested.to_owned(),
            path: path.clone(),
            state: State::Coming,
            why,
            held,
            asked,
            to: chosen,
            part: None,
            ended: None,
            shut: false,
            told: false,
        });
        if asked { Begun::Asks(path, id) } else { Begun::At(path) }
    }

    /// It could not even start.
    fn fails(&mut self, id: u64, url: &str, suggested: &str, name: &str, why: Why) {
        self.away.insert(url.to_owned(), Instant::now());
        self.settle();
        self.all.push(One {
            id,
            url: url.to_owned(),
            suggested: suggested.to_owned(),
            path: PathBuf::from(name),
            state: State::Failed,
            why: Some(why),
            held: false,
            asked: false,
            to: None,
            part: None,
            ended: Some(Instant::now()),
            shut: false,
            told: false,
        });
    }

    /// The lines he has read go as another file comes; those still coming, and those that failed, stay.
    fn settle(&mut self) {
        for one in &mut self.all {
            one.shut |= matches!(one.state, State::Saved | State::Again) && !one.asked;
        }
        // What was saved stays known a while, to tell the same file saved again.
        self.all.retain(|one| !one.shut || one.ended.is_none_or(|ended| ended.elapsed() < AGAIN));
    }

    /// `got` bytes of the file at `url` came, of `of` (0: the server did not say).
    pub fn comes(&mut self, url: &str, got: u64, of: u64) {
        if let Some(one) = self.all.iter_mut().find(|one| one.state == State::Coming && one.url == url) {
            one.part = (of > 0).then_some((got.min(of), of));
        }
    }

    /// The fetch of `url` is over, whole or not (`why`: what the system says of it). Whether a line changed.
    pub fn ends(&mut self, url: &str, done: bool, why: Option<Why>) -> bool {
        let turned = self.away.get(url).is_some_and(|at| at.elapsed() < TURNED_AWAY);
        self.away.retain(|_, at| at.elapsed() < TURNED_AWAY);
        if !done && turned {
            self.away.remove(url);
            return false;
        }
        let Some(at) = self.all.iter().position(|one| one.state == State::Coming && one.url == url) else { return false };
        if self.all[at].shut {
            self.all.remove(at).drops();
            return false;
        }
        let there = self.all[at].path.is_file();
        if !done || !there {
            let lost = self.choice.folder().err();
            let one = &mut self.all[at];
            one.drops();
            (one.state, one.ended, one.asked, one.held) = (State::Failed, Some(Instant::now()), false, false);
            one.why = Some(why.or(lost).unwrap_or(Why::Cut));
            return true;
        }
        let one = &mut self.all[at];
        one.ended = Some(Instant::now());
        // Its folder took nothing: he is told why, and the file waits for the place he gives it.
        if one.why.is_some() {
            one.state = State::Failed;
            return true;
        }
        one.state = State::Saved;
        if let Some(to) = one.to.take() {
            let id = one.id;
            self.put(id, &to);
            return true;
        }
        if !one.held {
            self.had(at);
        }
        true
    }

    /// The file at `at` is the one he saved a moment ago: the copy goes, his stays.
    fn had(&mut self, at: usize) {
        let new = &self.all[at];
        let twin = self.all.iter().position(|one| {
            one.id != new.id
                && one.suggested == new.suggested
                && matches!(one.state, State::Saved | State::Again)
                && !one.held
                && one.ended.is_some_and(|ended| ended.elapsed() < AGAIN)
                && one.path != new.path
                && saved::same(&one.path, &new.path)
        });
        if let Some(twin) = twin {
            let path = self.all[twin].path.clone();
            let new = &mut self.all[at];
            let _ = std::fs::remove_file(&new.path);
            (new.path, new.state) = (path, State::Again);
            self.all.remove(twin);
        }
    }

    /// Where a choice of place for `id` starts: its folder and its name.
    pub fn from(&self, id: u64) -> Option<(Option<PathBuf>, String)> {
        let one = self.all.iter().find(|one| one.id == id)?;
        let folder = if one.held || one.state == State::Failed { self.choice.start() } else { one.path.parent().map(Path::to_owned) };
        let name = if one.held || one.state == State::Failed { saved::plain_name(&one.suggested) } else { one.path.file_name()?.to_string_lossy().into_owned() };
        Some((folder, name))
    }

    /// He gave `id` that place; None: he closed the choice.
    pub fn placed(&mut self, id: u64, to: Option<PathBuf>) -> Then {
        let Some(one) = self.one(id) else { return Then::Nothing };
        let asked = std::mem::take(&mut one.asked);
        if to.is_none() {
            self.quiet = Some(Instant::now());
        }
        let Some(one) = self.one(id) else { return Then::Nothing };
        match (to.map(Place::chosen), one.state) {
            // Asked where, he answered « nowhere »: it is not saved, as in any browser.
            (None, State::Coming) if asked => one.shut = true,
            (None, _) if asked => {
                let _ = std::fs::remove_file(&one.path);
                self.all.retain(|one| one.id != id);
            }
            (None, _) => {}
            (Some(to), State::Coming) => one.to = Some(to),
            (Some(to), State::Failed) if !one.held => {
                let (url, name) = (one.url.clone(), one.given());
                self.all.retain(|one| one.id != id);
                self.next = Some((url.clone(), to, Instant::now()));
                return Then::Fetch { url, name };
            }
            (Some(to), _) => self.put(id, &to),
        }
        Then::Nothing
    }

    /// The file of `id`, whole, at the place he gave it.
    fn put(&mut self, id: u64, place: &Place) {
        let Some(one) = self.one(id) else { return };
        let to = place.now();
        match saved::moved(&one.path, &to) {
            Ok(()) => (one.path, one.held, one.why, one.state) = (to, false, None, State::Saved),
            // Still where it was: saved there, or held for another place.
            Err(why) => {
                one.why = Some(why);
                if one.held {
                    one.state = State::Failed;
                }
            }
        }
    }

    /// What `act` on the line of `id` would touch: the file's name as he reads it. None: nothing of his, whoever asks.
    pub fn touches(&self, id: u64, act: Act) -> Option<String> {
        let one = self.all.iter().find(|one| one.id == id)?;
        let whole = matches!(one.state, State::Saved | State::Again);
        match act {
            Act::Open | Act::Show => whole,
            Act::Elsewhere => true,
            Act::Again => false,
            Act::Close => one.held,
        }
        .then(|| one.path.file_name().unwrap_or_default().to_string_lossy().into_owned())
    }

    /// He pressed `act` on the line of `id`.
    pub fn press(&mut self, id: u64, act: Act) -> Then {
        let Some(one) = self.one(id) else { return Then::Nothing };
        let whole = matches!(one.state, State::Saved | State::Again);
        match act {
            Act::Open | Act::Show if whole => {
                let path = one.path.clone();
                if (if act == Act::Open { saved::open(&path) } else { saved::show(&path) }).is_err() {
                    // He moved it, or threw it away, since.
                    self.all.retain(|one| one.id != id);
                }
            }
            Act::Elsewhere => return Then::Where(id),
            Act::Again if one.state == State::Failed && !one.held => {
                let (url, name) = (one.url.clone(), one.given());
                self.all.retain(|one| one.id != id);
                return Then::Fetch { url, name };
            }
            Act::Close if one.state != State::Coming => {
                if one.held {
                    let _ = std::fs::remove_file(&one.path);
                }
                if whole {
                    one.shut = true;
                } else {
                    self.all.retain(|one| one.id != id);
                }
            }
            _ => {}
        }
        Then::Nothing
    }

    fn line(&self, one: &One) -> Line {
        // No place of its own yet: the name it was given, and the folder his files go to.
        let placed = !one.held && matches!(one.state, State::Saved | State::Again);
        // What a page made (`blob:`) is gone with the press that made it.
        let again = !one.held && (one.url.starts_with("http://") || one.url.starts_with("https://"));
        Line {
            id: one.id,
            name: if placed { one.path.file_name().unwrap_or_default().to_string_lossy().into_owned() } else { one.given() },
            state: one.state,
            downloads: if placed { one.path.parent().is_some_and(Choice::downloads) } else { self.choice.is_downloads() },
            why: one.why.filter(|_| one.state != State::Coming),
            opens: saved::opens(&one.path),
            part: one.part.map(|(got, of)| got as f64 / of as f64),
            again,
            moves: match one.state {
                State::Coming => false,
                State::Failed => one.held || again,
                State::Saved | State::Again => true,
            },
        }
    }

    /// The lines he sees, oldest first. A file he is asked about has none until he answers.
    pub fn lines(&self) -> Vec<Line> {
        let shown: Vec<_> = self.all.iter().filter(|one| !one.asked && !one.shut).map(|one| self.line(one)).collect();
        let from = shown.len().saturating_sub(LINES);
        shown.into_iter().skip(from).collect()
    }

    /// The files that ended since this was last asked, each told once.
    pub fn ended(&mut self) -> Vec<Line> {
        let new: Vec<u64> = self.all.iter().filter(|one| one.state != State::Coming && !one.asked && !one.shut && !one.told).map(|one| one.id).collect();
        self.all.iter_mut().filter(|one| new.contains(&one.id)).for_each(|one| one.told = true);
        self.all.iter().filter(|one| new.contains(&one.id)).map(|one| self.line(one)).collect()
    }

    /// Another page is drawn: what he read on the one before is not said again.
    pub fn turned(&mut self) {
        self.settle();
    }

    /// All the page is told: a word it reads as data.
    pub fn word(&self) -> serde_json::Value {
        serde_json::json!({ "lines": self.lines(), "downloads": self.choice.is_downloads(), "ask": self.choice.ask })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FILE: &str = "https://galaius.example/v1/files/plan.pdf";

    struct Bench {
        root: PathBuf,
        saving: Saving,
    }

    impl Bench {
        fn new(name: &str) -> Self {
            let root = std::env::temp_dir().join(format!("galaius-saving-{name}-{}", std::process::id()));
            let _ = std::fs::remove_dir_all(&root);
            std::fs::create_dir_all(root.join("his")).unwrap();
            let mut choice = Choice::default();
            choice.goes(root.join("his"));
            Self { saving: Saving::new(choice, root.join("hold")), root }
        }

        fn fetch(&mut self, url: &str, name: &str, bytes: &[u8]) -> PathBuf {
            let (Begun::At(path) | Begun::Asks(path, _)) = self.saving.begins(url, name, None) else { panic!("{name} did not start") };
            std::fs::write(&path, bytes).unwrap();
            assert!(self.saving.ends(url, true, None));
            path
        }

        fn line(&self) -> Line {
            self.saving.lines().pop().expect("a line")
        }

        fn his(&self) -> Vec<String> {
            let mut names: Vec<_> = std::fs::read_dir(self.root.join("his")).unwrap().map(|file| file.unwrap().file_name().into_string().unwrap()).collect();
            names.sort();
            names
        }
    }

    impl Drop for Bench {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.root);
        }
    }

    #[test]
    fn a_saved_file_is_said_by_its_name_and_no_path_reaches_the_page() {
        let mut bench = Bench::new("said");
        bench.fetch(FILE, "../plan.pdf", b"one");
        let line = bench.line();
        assert_eq!((line.name.as_str(), line.state, line.downloads, line.opens), ("plan.pdf", State::Saved, false, true));
        assert!(!bench.saving.word().to_string().contains("galaius-saving"), "{}", bench.saving.word());
    }

    #[test]
    fn the_same_file_again_is_one_file_and_another_of_its_name_is_two() {
        let mut bench = Bench::new("again");
        bench.fetch(FILE, "plan.pdf", b"one");
        bench.fetch("blob:https://galaius.example/2", "plan.pdf", b"one");
        assert_eq!((bench.line().state, bench.line().name.as_str(), bench.his()), (State::Again, "plan.pdf", vec!["plan.pdf".to_owned()]));
        assert_eq!(bench.saving.lines().len(), 1);
        // Changed since: a file of its own.
        bench.fetch(FILE, "plan.pdf", b"two");
        assert_eq!((bench.line().state, bench.line().name.as_str()), (State::Saved, "plan (1).pdf"));
    }

    #[test]
    fn a_second_press_while_it_comes_fetches_nothing_and_fails_nothing() {
        let mut bench = Bench::new("twice");
        let Begun::At(path) = bench.saving.begins(FILE, "plan.pdf", None) else { panic!() };
        assert_eq!(bench.saving.begins(FILE, "plan.pdf", None), Begun::Not);
        assert!(!bench.saving.ends(FILE, false, None), "the turned away one says nothing");
        bench.saving.comes(FILE, 5, 10);
        assert_eq!((bench.line().state, bench.line().part), (State::Coming, Some(0.5)));
        std::fs::write(path, b"one").unwrap();
        assert!(bench.saving.ends(FILE, true, None));
        assert_eq!(bench.line().state, State::Saved);
    }

    #[test]
    fn a_folder_that_is_gone_loses_no_file() {
        let mut bench = Bench::new("gone");
        std::fs::remove_dir(bench.root.join("his")).unwrap();
        // One the page made: it cannot be asked for again.
        bench.fetch("blob:https://galaius.example/1", "notes.txt", b"words");
        let line = bench.line();
        assert_eq!((line.state, line.why, line.again), (State::Failed, Some(Why::Folder), false));
        assert_eq!(bench.saving.press(line.id, Act::Elsewhere), Then::Where(line.id));
        let to = bench.root.join("there.txt");
        assert_eq!(bench.saving.placed(line.id, Some(to.clone())), Then::Nothing);
        assert_eq!((std::fs::read(to).unwrap().as_slice(), bench.line().state), (b"words".as_slice(), State::Saved));
    }

    #[test]
    fn a_fetch_cut_short_says_why_leaves_nothing_and_can_be_asked_again_elsewhere() {
        let mut bench = Bench::new("cut");
        let Begun::At(path) = bench.saving.begins(FILE, "plan.pdf", None) else { panic!() };
        assert!(!path.exists());
        assert!(bench.saving.ends(FILE, false, Some(Why::Refused)));
        let line = bench.line();
        assert_eq!((line.state, line.why, line.again, bench.his()), (State::Failed, Some(Why::Refused), true, vec![]));
        let to = bench.root.join("his/mine.pdf");
        std::fs::write(&to, b"older").unwrap();
        assert_eq!(bench.saving.placed(line.id, Some(to.clone())), Then::Fetch { url: FILE.into(), name: "plan.pdf".into() });
        let Begun::At(path) = bench.saving.begins(FILE, "plan.pdf", None) else { panic!() };
        // What he said to replace is there until the new one is whole.
        assert_eq!(std::fs::read(&to).unwrap(), b"older");
        std::fs::write(path, b"whole").unwrap();
        bench.saving.ends(FILE, true, None);
        assert_eq!((std::fs::read(&to).unwrap().as_slice(), bench.line().name.as_str()), (b"whole".as_slice(), "mine.pdf"));
    }

    #[test]
    fn a_failed_file_takes_no_other_with_it() {
        let mut bench = Bench::new("two");
        let other = "https://galaius.example/v1/files/other";
        let (Begun::At(one), Begun::At(two)) = (bench.saving.begins(FILE, "plan.pdf", None), bench.saving.begins(other, "plan.pdf", None)) else { panic!() };
        assert_ne!(one, two);
        assert_eq!(bench.line().name, "plan.pdf", "one still coming tells nothing of his folder");
        std::fs::write(&one, b"one").unwrap();
        bench.saving.ends(FILE, true, None);
        // He put a file of his own there meanwhile (a Mac's web view would have started its own there first).
        if cfg!(not(target_os = "macos")) {
            std::fs::write(&two, b"his").unwrap();
            bench.saving.ends(other, false, None);
            assert_eq!((std::fs::read(one).unwrap(), std::fs::read(two).unwrap()), (b"one".to_vec(), b"his".to_vec()));
        }
    }

    #[test]
    fn a_place_he_gave_is_for_the_file_asked_for_at_once() {
        let mut bench = Bench::new("late");
        let his = bench.root.join("his/mine.pdf");
        std::fs::write(&his, b"older").unwrap();
        bench.saving.next = Some((FILE.into(), Place::chosen(his.clone()), Instant::now().checked_sub(PLACED).unwrap()));
        bench.fetch(FILE, "plan.pdf", b"late");
        assert_eq!((std::fs::read(his).unwrap(), bench.line().name.as_str()), (b"older".to_vec(), "plan.pdf"));
    }

    #[test]
    fn a_place_he_gave_replaces_what_he_saw_there_alone() {
        let mut bench = Bench::new("newer");
        bench.saving.choice.ask = true;
        let other = "https://galaius.example/v1/files/other";
        let to = bench.root.join("his/mine.pdf");
        let (Begun::Asks(one, first), Begun::Asks(two, second)) = (bench.saving.begins(FILE, "plan.pdf", None), bench.saving.begins(other, "plan.pdf", None)) else { panic!() };
        for id in [first, second] {
            bench.saving.placed(id, Some(to.clone()));
        }
        for (path, url, bytes) in [(one, FILE, b"one"), (two, other, b"two")] {
            std::fs::write(path, bytes).unwrap();
            bench.saving.ends(url, true, None);
        }
        // One place given to two files, or written by him since: the later one stands beside it.
        assert_eq!((std::fs::read(&to).unwrap(), std::fs::read(bench.root.join("his/mine (1).pdf")).unwrap()), (b"one".to_vec(), b"two".to_vec()));
        assert_eq!(bench.line().name, "mine (1).pdf");
    }

    #[test]
    fn names_of_one_place_on_some_system_are_two_files() {
        let mut bench = Bench::new("case");
        let (Begun::At(one), Begun::At(two)) = (bench.saving.begins(FILE, "Plan.pdf", None), bench.saving.begins("https://galaius.example/b", "plan.pdf", None)) else { panic!() };
        assert!(!saved::alike(&one, &two), "{one:?} {two:?}");
    }

    #[test]
    fn a_file_not_there_yet_tells_nothing_of_his_folder() {
        let mut bench = Bench::new("tells");
        bench.saving.begins(FILE, "divorce (1).pdf", None);
        assert_eq!(bench.line().name, "divorce.pdf");
        bench.saving.ends(FILE, false, None);
        let line = bench.line();
        assert_eq!(line.name, "divorce.pdf");
        assert_eq!(bench.saving.press(line.id, Act::Again), Then::Fetch { url: FILE.into(), name: "divorce.pdf".into() });
    }

    #[test]
    fn a_page_opens_no_window_after_window() {
        let mut bench = Bench::new("windows");
        bench.saving.choice.ask = true;
        let asks = |bench: &mut Bench, at: usize, pressed| matches!(bench.saving.begins(&format!("https://galaius.example/{at}"), "a.pdf", pressed), Begun::Asks(..));
        assert_eq!((0..9).filter(|at| asks(&mut bench, *at, None)).count(), LINES);
        for id in 1..=9 {
            bench.saving.placed(id, None);
        }
        assert!(!asks(&mut bench, 10, None), "he closed one");
        assert!(asks(&mut bench, 11, Some(Instant::now())), "he pressed since");
    }

    #[test]
    fn asked_each_time_a_file_goes_where_he_says_or_nowhere() {
        let mut bench = Bench::new("ask");
        bench.saving.choice.ask = true;
        // He answers after it came.
        let Begun::Asks(path, id) = bench.saving.begins(FILE, "plan.pdf", None) else { panic!() };
        std::fs::write(path, b"one").unwrap();
        bench.saving.ends(FILE, true, None);
        assert!(bench.saving.lines().is_empty() && bench.his().is_empty());
        bench.saving.placed(id, Some(bench.root.join("his/a.pdf")));
        assert_eq!((bench.line().name.as_str(), bench.his()), ("a.pdf", vec!["a.pdf".to_owned()]));
        // He answers while it comes.
        let Begun::Asks(path, id) = bench.saving.begins(FILE, "plan.pdf", None) else { panic!() };
        bench.saving.placed(id, Some(bench.root.join("his/b.pdf")));
        std::fs::write(path, b"one").unwrap();
        bench.saving.ends(FILE, true, None);
        assert_eq!(bench.line().name, "b.pdf");
        // He closes the window: nothing is kept, nothing is said.
        let Begun::Asks(path, id) = bench.saving.begins(FILE, "plan.pdf", None) else { panic!() };
        bench.saving.placed(id, None);
        std::fs::write(&path, b"one").unwrap();
        assert!(!bench.saving.ends(FILE, true, None));
        assert_eq!(bench.his(), ["a.pdf", "b.pdf"]);
    }

    #[test]
    fn a_line_stays_until_closed_or_the_next_one_but_a_failed_one_until_closed() {
        let mut bench = Bench::new("lines");
        bench.fetch(FILE, "a.pdf", b"a");
        bench.saving.begins("https://galaius.example/b", "b.pdf", None);
        assert_eq!(bench.saving.lines().iter().map(|line| line.name.as_str()).collect::<Vec<_>>(), ["b.pdf"]);
        bench.saving.ends("https://galaius.example/b", false, None);
        bench.fetch("https://galaius.example/c", "c.pdf", b"c");
        assert_eq!(bench.saving.lines().iter().map(|line| line.name.as_str()).collect::<Vec<_>>(), ["b.pdf", "c.pdf"]);
        for line in bench.saving.lines() {
            bench.saving.press(line.id, Act::Close);
        }
        assert!(bench.saving.lines().is_empty());
    }

    #[test]
    fn each_end_is_told_once() {
        let mut bench = Bench::new("told");
        bench.fetch(FILE, "a.pdf", b"a");
        assert_eq!(bench.saving.ended().len(), 1);
        assert!(bench.saving.ended().is_empty());
        bench.saving.turned();
        assert!(bench.saving.lines().is_empty());
    }
}
