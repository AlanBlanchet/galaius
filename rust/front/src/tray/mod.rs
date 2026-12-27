//! `machine tray`: this computer's icon in the panel, beside its link (`galaius.machine.tray`): how the link stands, and a menu that
//! opens the computer's page, pauses or resumes the link, starts or stops the service.
//!
//! It reads what the link writes in three files (`galaius.machine.presence`) and needs no token and no network.  The words are
//! handed to it.  A StatusNotifierItem with its menu over `com.canonical.dbusmenu`, both on the session bus: where nothing shows
//! such icons, it waits, and appears as soon as something does.  A newer release, or a setting changed, makes this process the
//! Python program again, which says what draws the icon now.

mod bus;
mod mark;

use std::collections::HashMap;
use std::ffi::OsString;
use std::io;
use std::os::unix::fs::OpenOptionsExt;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use rustix::fs::{flock, FlockOperation, OFlags};
use serde::Deserialize;

use crate::folder::Stamp;
use crate::mcp::relay::say;
use crate::resident::{json, Resident};
use crate::runtime::left_behind;
use bus::{Address, Bus, Kind, Message, Pictures, Properties, Value, Wire};

const WATCHER: Address = Address { to: "org.kde.StatusNotifierWatcher", path: "/StatusNotifierWatcher", interface: "org.kde.StatusNotifierWatcher" };
const ITEM: Address = Address { to: "", path: "/StatusNotifierItem", interface: "org.kde.StatusNotifierItem" };
const MENU: Address = Address { to: "", path: "/MenuBar", interface: "com.canonical.dbusmenu" };
const PORTAL: Address = Address { to: "org.freedesktop.portal.Desktop", path: "/org/freedesktop/portal/desktop", interface: "org.freedesktop.portal.OpenURI" };
/// The icon's sizes handed to the panel, which picks the closest to its own.
const SIDES: [usize; 4] = [22, 32, 48, 64];
/// One step of the working icon's pulse; how often the files are read, and what this process stands on.
const FRAME: Duration = Duration::from_millis(400);
const LOOK: Duration = Duration::from_secs(1);
const STANDING: Duration = Duration::from_secs(5);
/// An icon just started waits this long for the one it replaces to let go.
const HANDOVER: Duration = Duration::from_secs(10);

/// How this computer's link stands: what the link says of itself (`Presence.link`), and the two only the icon tells apart.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Shown {
    Connected,
    Reconnecting,
    Paused,
    Refused,
    /// Connected, agents at work.
    #[serde(skip)]
    Working,
    /// No link process at all.
    #[serde(skip)]
    Off,
}

/// `galaius.machine.presence.Presence`.
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(default)]
struct Presence {
    link: Shown,
    runs: u64,
    update_waiting: bool,
    screen: bool,
    pc: String,
    page: String,
}

impl Default for Presence {
    fn default() -> Self {
        Self { link: Shown::Reconnecting, runs: 0, update_waiting: false, screen: false, pc: String::new(), page: String::new() }
    }
}

impl Presence {
    /// A refused computer stays refused once its link stopped: only a new sign-in brings it back.
    fn shown(&self, alive: bool) -> Shown {
        match self.link {
            Shown::Refused => Shown::Refused,
            _ if !alive => Shown::Off,
            Shown::Connected if self.runs > 0 => Shown::Working,
            link => link,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Act {
    Open,
    Screen,
    Pause,
    Resume,
    Start,
    Quit,
}

/// `galaius.machine.tray.words.TrayWords`, in the computer's language.
#[derive(Debug, Deserialize)]
struct Words {
    shown: States,
    /// With the number of runs at work: one, several.
    working: (String, String),
    actions: Actions,
    update: String,
}

#[derive(Debug, Deserialize)]
struct States {
    connected: String,
    reconnecting: String,
    paused: String,
    refused: String,
    off: String,
}

#[derive(Debug, Deserialize)]
struct Actions {
    open: String,
    screen: String,
    pause: String,
    resume: String,
    start: String,
    quit: String,
}

/// One frame of the icon: its picture, what it says under the pointer, its menu.
#[derive(Debug, Clone, PartialEq)]
struct View {
    shown: Shown,
    frame: usize,
    tip: String,
    rows: Vec<(String, Option<Act>)>,
}

impl Words {
    fn view(&self, presence: &Presence, alive: bool, frame: usize) -> View {
        let shown = presence.shown(alive);
        let state = match shown {
            Shown::Working => (if presence.runs == 1 { &self.working.0 } else { &self.working.1 }).replace("{n}", &presence.runs.to_string()),
            Shown::Connected => self.shown.connected.clone(),
            Shown::Reconnecting => self.shown.reconnecting.clone(),
            Shown::Paused => self.shown.paused.clone(),
            Shown::Refused => self.shown.refused.clone(),
            Shown::Off => self.shown.off.clone(),
        };
        let mut rows = vec![(if presence.pc.is_empty() { state.clone() } else { format!("{} · {state}", presence.pc) }, None)];
        if !presence.page.is_empty() {
            rows.push((self.actions.open.clone(), Some(Act::Open)));
        }
        if alive && presence.screen && shown != Shown::Refused {
            rows.push((self.actions.screen.clone(), Some(Act::Screen)));
        }
        match shown {
            Shown::Off => rows.push((self.actions.start.clone(), Some(Act::Start))),
            Shown::Paused => rows.push((self.actions.resume.clone(), Some(Act::Resume))),
            Shown::Refused => {}
            _ => rows.push((self.actions.pause.clone(), Some(Act::Pause))),
        }
        if alive && presence.update_waiting {
            rows.push((self.update.clone(), None));
        }
        rows.push((self.actions.quit.clone(), Some(Act::Quit)));
        View { shown, frame: if shown == Shown::Working { frame % mark::FRAMES } else { 0 }, tip: format!("Galaius · {state}"), rows }
    }
}

/// `galaius.machine.presence.PresenceFiles`, in the machine file's folder.
#[derive(Debug, Clone, Deserialize)]
#[serde(transparent)]
struct Files(PathBuf);

impl Files {
    /// A file absent, half written or not this one reads as a link not made yet.
    fn presence(&self) -> Presence {
        std::fs::read(self.0.join("machine-presence.json")).ok().and_then(|raw| serde_json::from_slice(&raw).ok()).unwrap_or_default()
    }

    fn locked(path: &Path) -> io::Result<std::fs::File> {
        let flags = i32::try_from((OFlags::NOFOLLOW | OFlags::CLOEXEC).bits()).unwrap_or(0);
        std::fs::OpenOptions::new().read(true).write(true).create(true).truncate(false).mode(0o600).custom_flags(flags).open(path)
    }

    /// Whether a link process holds its lock now: the system frees it with the process, however it ended.
    fn alive(&self) -> bool {
        let Ok(lock) = Self::locked(&self.0.join("machine-presence.lock")) else { return false };
        flock(&lock, FlockOperation::NonBlockingLockExclusive).is_err()
    }

    fn pause(&self, paused: bool) -> io::Result<()> {
        let path = self.0.join("machine-paused");
        if paused {
            return Self::locked(&path).map(drop);
        }
        std::fs::remove_file(path).or_else(|error| if error.kind() == io::ErrorKind::NotFound { Ok(()) } else { Err(error) })
    }

    /// The icon's own lock, for as long as the file is held; None: another icon runs in this session.
    fn hold(&self) -> io::Result<Option<std::fs::File>> {
        let lock = Self::locked(&self.0.join("tray.lock"))?;
        let until = Instant::now() + HANDOVER;
        while flock(&lock, FlockOperation::NonBlockingLockExclusive).is_err() {
            if Instant::now() >= until {
                return Ok(None);
            }
            std::thread::sleep(Duration::from_millis(200));
        }
        Ok(Some(lock))
    }
}

/// `machine tray ICON`: `galaius.machine.tray.native.NativeTray`.
#[derive(Debug, Deserialize)]
pub struct MachineTray {
    files: Files,
    words: Words,
    /// The runtime it runs from: once another is active, the icon is that one's.
    runtime: PathBuf,
    /// The settings file: changed, what draws the icon is decided anew.
    settings: PathBuf,
    /// The Python program this one took the place of.
    again: Vec<String>,
    /// What starts and stops the service that holds the link.
    start: Vec<String>,
    stop: Vec<String>,
    /// What asks, on this screen, whether to share it.
    screen: Vec<String>,
}

impl Resident for MachineTray {
    const CALL: [&'static str; 2] = ["machine", "tray"];
    const TAKES: &'static str = "ICON";

    fn read(words: &[OsString]) -> Result<Self, String> {
        let [icon] = words else { return Err(Self::usage()) };
        json(icon, "icon")
    }

    fn run(self) -> ExitCode {
        let held = match self.files.hold() {
            Ok(Some(held)) => held,
            Ok(None) => return ExitCode::SUCCESS,
            Err(error) => return failed(&error),
        };
        match Icon::new(Arc::new(self)).and_then(Icon::serve) {
            Ok(Some(again)) => {
                drop(held);
                failed(&Command::new(&again[0]).args(&again[1..]).exec())
            }
            Ok(None) => ExitCode::SUCCESS,
            Err(error) => failed(&error),
        }
    }
}

fn failed(error: &io::Error) -> ExitCode {
    eprintln!("ERROR: galaius-front: the tray icon: {error}");
    ExitCode::FAILURE
}

/// What a click asked for, done apart from the icon: starting or stopping the service takes seconds.
#[derive(Default)]
struct Asked {
    /// The files were changed: the next look is due now.
    done: AtomicBool,
    leaving: AtomicBool,
}

impl MachineTray {
    fn act(&self, act: Act, asked: &Asked) -> io::Result<()> {
        match act {
            Act::Open => {
                let presence = self.files.presence();
                // A refused computer's page is gone: the app's home, where it is added again.
                let page = if presence.link == Shown::Refused { presence.page.split('#').next().unwrap_or_default() } else { &presence.page };
                open(page)?;
            }
            Act::Screen => service(&self.screen)?,
            Act::Pause | Act::Resume => self.files.pause(act == Act::Pause)?,
            Act::Start => {
                self.files.pause(false)?;
                service(&self.start)?;
            }
            Act::Quit => {
                let stopped = self.files.pause(false).and_then(|()| service(&self.stop));
                asked.leaving.store(true, Ordering::Relaxed);
                stopped?;
            }
        }
        Ok(())
    }
}

fn service(command: &[String]) -> io::Result<()> {
    let [program, words @ ..] = command else { return Err(io::ErrorKind::InvalidInput.into()) };
    let done = Command::new(program).args(words).stdin(Stdio::null()).output()?;
    if done.status.success() {
        return Ok(());
    }
    Err(io::Error::other(String::from_utf8_lossy(if done.stderr.is_empty() { &done.stdout } else { &done.stderr }).trim().to_owned()))
}

/// Through the desktop's portal (the session's own browser, whatever this process's environment lacks), else `xdg-open`.
fn open(page: &str) -> io::Result<()> {
    let asked = Bus::session().and_then(|mut bus| bus.ask(PORTAL, "OpenURI", "ssa{sv}", |wire| wire.text("").text(page).properties(&Properties::new())));
    if let Err(error) = asked {
        say(&format!("the desktop portal did not open the page ({error})"));
        let mut opener = Command::new("xdg-open");
        opener.arg(page).process_group(0).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
        opener.spawn()?.wait()?;
    }
    Ok(())
}

struct Icon {
    with: Arc<MachineTray>,
    bus: Bus,
    name: String,
    view: Option<View>,
    /// The menu's, told at each change of it.
    revision: u32,
    pictures: HashMap<(Shown, usize), Pictures>,
    asked: Arc<Asked>,
}

impl Icon {
    fn new(with: Arc<MachineTray>) -> io::Result<Self> {
        let mut bus = Bus::session()?;
        let name = format!("org.kde.StatusNotifierItem-{}-1", std::process::id());
        bus.name(&name)?;
        bus.watch(WATCHER.to)?;
        Ok(Self { with, bus, name, view: None, revision: 1, pictures: HashMap::new(), asked: Arc::default() })
    }

    /// Tells the panel this icon is there: its answer, an error where nothing shows icons yet, is one more message.
    fn register(&mut self) -> io::Result<()> {
        self.bus.call(WATCHER, "RegisterStatusNotifierItem", "s", |wire| wire.text(&self.name)).map(drop)
    }

    /// Until it is told to quit; Some: this process is to become that command.
    fn serve(mut self) -> io::Result<Option<Vec<String>>> {
        let settings = Stamp::at(&self.with.settings);
        let (mut frame, mut looked, mut stood) = (0, None::<Instant>, Instant::now());
        let (mut presence, mut alive) = (Presence::default(), false);
        let mut due = Instant::now();
        while !self.asked.leaving.load(Ordering::Relaxed) {
            if Instant::now() >= due {
                due = Instant::now() + FRAME;
                if stood.elapsed() >= STANDING {
                    stood = Instant::now();
                    if left_behind(&self.with.runtime) || Stamp::at(&self.with.settings) != settings {
                        return Ok(Some(self.with.again.clone()));
                    }
                }
                if self.asked.done.swap(false, Ordering::Relaxed) || looked.is_none_or(|at| at.elapsed() >= LOOK) {
                    looked = Some(Instant::now());
                    (presence, alive) = (self.with.files.presence(), self.with.files.alive());
                }
                frame += 1;
                let first = self.view.is_none();
                self.show(self.with.words.view(&presence, alive, frame))?;
                if first {
                    self.register()?;
                }
            }
            if let Some(message) = self.bus.receive(due)? {
                self.hear(&message)?;
            }
        }
        Ok(None)
    }

    fn show(&mut self, view: View) -> io::Result<()> {
        if self.view.as_ref() == Some(&view) {
            return Ok(());
        }
        let before = self.view.replace(view.clone());
        self.bus.signal(ITEM, "NewIcon", "", |wire| wire)?;
        if before.as_ref().is_none_or(|before| before.tip != view.tip) {
            self.bus.signal(ITEM, "NewToolTip", "", |wire| wire)?;
        }
        if before.is_none_or(|before| before.rows != view.rows) {
            self.revision += 1;
            let revision = self.revision;
            self.bus.signal(MENU, "LayoutUpdated", "ui", |wire| wire.count(revision).int(0))?;
        }
        Ok(())
    }

    fn hear(&mut self, message: &Message) -> io::Result<()> {
        match message.kind {
            // A panel started, or started again: it lists the icons that tell it from now on.
            Kind::Signal if message.member == "NameOwnerChanged" => {
                let owner = message.read("sss", |reader| reader.text().and(reader.text()).and(reader.text()).map(str::to_owned));
                if owner.is_some_and(|owner| !owner.is_empty()) {
                    self.register()?;
                }
                Ok(())
            }
            Kind::Call if message.path == ITEM.path => self.answer_item(message),
            Kind::Call if message.path == MENU.path => self.answer_menu(message),
            Kind::Call => self.bus.refuse(message, "UnknownObject"),
            _ => Ok(()),
        }
    }

    /// What every object is asked; false: something else was.
    fn answer_common(&mut self, message: &Message, interface: &str, properties: impl FnOnce(&mut Self) -> Properties) -> io::Result<bool> {
        match message.member.as_str() {
            "GetAll" => {
                let found = properties(self);
                self.bus.answer(message, "a{sv}", |wire| wire.properties(&found))?;
            }
            "Get" => {
                let wanted = message.read("ss", |reader| reader.text().and(reader.text()).map(str::to_owned));
                match properties(self).iter().find(|(name, _)| Some(*name) == wanted.as_deref()) {
                    Some((_, value)) => self.bus.answer(message, "v", |wire| wire.variant(value))?,
                    None => self.bus.refuse(message, "UnknownProperty")?,
                }
            }
            "Introspect" => {
                let said = format!(
                    "<node><interface name=\"{interface}\"/><interface name=\"org.freedesktop.DBus.Properties\"/><interface name=\"org.freedesktop.DBus.Introspectable\">\
                     <method name=\"Introspect\"><arg type=\"s\" direction=\"out\"/></method></interface></node>"
                );
                self.bus.answer(message, "s", |wire| wire.text(&said))?;
            }
            _ => return Ok(false),
        }
        Ok(true)
    }

    fn answer_item(&mut self, message: &Message) -> io::Result<()> {
        if self.answer_common(message, ITEM.interface, Self::item)? {
            return Ok(());
        }
        self.bus.answer(message, "", |wire| wire) // Activate, SecondaryActivate, ContextMenu, Scroll: the menu does it all
    }

    fn item(&mut self) -> Properties {
        let text = |text: &str| Value::Text(text.to_owned());
        let (shown, frame) = self.view.as_ref().map_or((Shown::Reconnecting, 0), |view| (view.shown, view.frame));
        let drawn = || SIDES.map(|side| (i32::try_from(side).unwrap_or(0), Arc::new(mark::drawn(shown, frame, side)))).to_vec();
        let pictures = self.pictures.entry((shown, frame)).or_insert_with(drawn).clone();
        vec![
            ("Category", text("ApplicationStatus")),
            ("Id", text("galaius")),
            ("Title", text("Galaius")),
            ("Status", text("Active")),
            ("WindowId", Value::Int(0)),
            ("IconName", text("")),
            ("IconPixmap", Value::Pictures(pictures)),
            ("OverlayIconName", text("")),
            ("OverlayIconPixmap", Value::Pictures(Vec::new())),
            ("AttentionIconName", text("")),
            ("AttentionIconPixmap", Value::Pictures(Vec::new())),
            ("AttentionMovieName", text("")),
            ("ToolTip", Value::ToolTip("Galaius", self.view.as_ref().map_or_else(|| "Galaius".to_owned(), |view| view.tip.clone()))),
            ("ItemIsMenu", Value::Flag(true)),
            ("Menu", Value::Path(MENU.path)),
        ]
    }

    /// Row `number` of the menu, from 1: 0 is the menu itself.
    fn row(&self, number: i32) -> Option<&(String, Option<Act>)> {
        self.view.as_ref()?.rows.get(usize::try_from(number).ok()?.checked_sub(1)?)
    }

    fn entry(&self, number: i32) -> Option<Properties> {
        let (label, act) = self.row(number)?;
        Some(vec![("label", Value::Text(label.replace('_', "__"))), ("enabled", Value::Flag(act.is_some())), ("visible", Value::Flag(true))])
    }

    fn answer_menu(&mut self, message: &Message) -> io::Result<()> {
        let menu = |_: &mut Self| -> Properties {
            let text = |text: &str| Value::Text(text.to_owned());
            vec![("Version", Value::Count(3)), ("TextDirection", text("ltr")), ("Status", text("normal")), ("IconThemePath", Value::Texts(Vec::new()))]
        };
        if self.answer_common(message, MENU.interface, menu)? {
            return Ok(());
        }
        let numbers = 1..=i32::try_from(self.view.as_ref().map_or(0, |view| view.rows.len())).unwrap_or(0);
        let entries =
            |wanted: &mut dyn Iterator<Item = i32>| -> Vec<(i32, Properties)> { wanted.filter_map(|number| Some((number, self.entry(number)?))).collect() };
        match message.member.as_str() {
            "GetLayout" => {
                let (rows, revision) = (entries(&mut numbers.clone()), self.revision);
                let row = |wire: &mut Wire, number: i32, entry: &Properties| {
                    wire.typed("(ia{sv}av)").structure(|wire| wire.int(number).properties(entry).array(1, |wire| wire));
                };
                self.bus.answer(message, "u(ia{sv}av)", |wire| {
                    wire.count(revision).structure(|wire| {
                        wire.int(0).properties(&vec![("children-display", Value::Text("submenu".to_owned()))]).array(1, |wire| {
                            rows.iter().for_each(|(number, entry)| row(wire, *number, entry));
                            wire
                        })
                    })
                })
            }
            "GetGroupProperties" => {
                let wanted = message.read("aias", |reader| reader.array(4, bus::Reader::int)).filter(|wanted| !wanted.is_empty());
                let rows = wanted.map_or_else(|| entries(&mut numbers.clone()), |wanted| entries(&mut wanted.into_iter()));
                self.bus.answer(message, "a(ia{sv})", |wire| {
                    wire.array(8, |wire| rows.iter().fold(wire, |wire, (number, entry)| wire.structure(|wire| wire.int(*number).properties(entry))))
                })
            }
            "GetProperty" => {
                let asked = message.read("is", |reader| Some((reader.int()?, reader.text()?.to_owned())));
                let found = asked.and_then(|(number, name)| self.entry(number)?.into_iter().find(|(of, _)| *of == name));
                match found {
                    Some((_, value)) => self.bus.answer(message, "v", |wire| wire.variant(&value)),
                    None => self.bus.refuse(message, "InvalidArgs"),
                }
            }
            "Event" => {
                if let Some((number, event)) = message.read("isvu", clicked) {
                    self.click(number, &event);
                }
                self.bus.answer(message, "", |wire| wire)
            }
            "EventGroup" => {
                for (number, event) in message.read("a(isvu)", |reader| reader.array(8, |reader| reader.structure(clicked))).unwrap_or_default() {
                    self.click(number, &event);
                }
                self.bus.answer(message, "ai", |wire| wire.array(4, |wire| wire))
            }
            "AboutToShow" => self.bus.answer(message, "b", |wire| wire.flag(false)),
            "AboutToShowGroup" => self.bus.answer(message, "aiai", |wire| wire.array(4, |wire| wire).array(4, |wire| wire)),
            _ => self.bus.refuse(message, "UnknownMethod"),
        }
    }

    fn click(&self, number: i32, event: &str) {
        let Some(act) = self.row(number).filter(|_| event == "clicked").and_then(|(_, act)| *act) else { return };
        let (with, asked) = (self.with.clone(), self.asked.clone());
        std::thread::spawn(move || {
            if let Err(error) = with.act(act, &asked) {
                say(&format!("the tray icon could not do what was clicked ({act:?}): {error}"));
            }
            asked.done.store(true, Ordering::Relaxed);
        });
    }
}

/// The row clicked and what was done to it, of `(isvu)`.
fn clicked(reader: &mut bus::Reader) -> Option<(i32, String)> {
    let found = (reader.int()?, reader.text()?.to_owned());
    reader.skip_variant()?;
    reader.count().map(|_| found)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn words() -> Words {
        let said = r#"{"shown":{"connected":"On","working":"","reconnecting":"Back soon","paused":"Paused","refused":"Sign in","off":"Off"},
            "working":["{n} agent","{n} agents"],"actions":{"open":"Open","screen":"Screen sharing","pause":"Pause","resume":"Resume","start":"Start","quit":"Quit"},"update":"Update"}"#;
        serde_json::from_str(said).unwrap()
    }

    #[test]
    fn each_state_shows_its_word_and_only_the_rows_it_can_do() {
        use Act::{Open, Pause, Quit, Resume, Screen, Start};
        for (link, runs, alive, update, screen, shown, first, acts) in [
            ("connected", 0, true, false, false, Shown::Connected, "pc · On", &[None, Some(Open), Some(Pause), Some(Quit)][..]),
            ("connected", 1, true, true, true, Shown::Working, "pc · 1 agent", &[None, Some(Open), Some(Screen), Some(Pause), None, Some(Quit)]),
            ("connected", 3, true, false, false, Shown::Working, "pc · 3 agents", &[None, Some(Open), Some(Pause), Some(Quit)]),
            ("connected", 3, false, true, true, Shown::Off, "pc · Off", &[None, Some(Open), Some(Start), Some(Quit)]),
            ("reconnecting", 3, true, false, false, Shown::Reconnecting, "pc · Back soon", &[None, Some(Open), Some(Pause), Some(Quit)]),
            ("paused", 0, true, false, true, Shown::Paused, "pc · Paused", &[None, Some(Open), Some(Screen), Some(Resume), Some(Quit)]),
            ("refused", 0, false, false, true, Shown::Refused, "pc · Sign in", &[None, Some(Open), Some(Quit)]),
        ] {
            let said = format!(r#"{{"link":"{link}","runs":{runs},"update_waiting":{update},"screen":{screen},"pc":"pc","page":"https://x/#data","version":"1"}}"#);
            let view = words().view(&serde_json::from_str(&said).unwrap(), alive, 7);
            assert_eq!((view.shown, view.rows[0].0.as_str()), (shown, first));
            assert_eq!(view.rows.iter().map(|(_, act)| *act).collect::<Vec<_>>(), acts, "{link} {alive}");
            assert_eq!(view.frame, if shown == Shown::Working { 1 } else { 0 });
        }
    }

    #[test]
    fn the_files_say_what_the_link_wrote_and_whether_it_lives() {
        let folder = tempfile::tempdir().unwrap();
        let files = Files(folder.path().to_owned());
        assert!(files.presence() == Presence::default() && !files.alive());
        std::fs::write(folder.path().join("machine-presence.json"), r#"{"link":"conn"#).unwrap();
        assert!(files.presence() == Presence::default());
        let held = Files::locked(&folder.path().join("machine-presence.lock")).unwrap();
        flock(&held, FlockOperation::LockExclusive).unwrap();
        assert!(files.alive());
        drop(held);
        assert!(!files.alive());
        for paused in [true, true, false, false] {
            files.pause(paused).unwrap();
            assert_eq!(folder.path().join("machine-paused").exists(), paused);
        }
        assert!(files.hold().unwrap().is_some());
    }

    #[test]
    fn states_stay_apart_at_the_size_of_a_panel() {
        let all = [Shown::Connected, Shown::Working, Shown::Reconnecting, Shown::Paused, Shown::Refused, Shown::Off];
        let drawn = all.map(|shown| mark::drawn(shown, 0, 22));
        for (at, picture) in drawn.iter().enumerate() {
            assert_eq!(picture.len(), 4 * 22 * 22);
            assert!(drawn[..at].iter().all(|other| other != picture));
        }
        assert!((1..mark::FRAMES).all(|frame| mark::drawn(Shown::Working, frame, 22) != mark::drawn(Shown::Working, frame - 1, 22)));
    }
}
