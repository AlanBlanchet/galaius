//! This computer's own connection (`galaius machine`), carried by the app's tray icon: one Galaius icon, with the
//! computer's state on it and every line of its menu. The connection says its state in files of its own folder (the
//! client's `machine/presence.py`): `machine-presence.json`, a lock its process holds while it lives, and
//! `machine-paused`, which pauses it for as long as it is there. The app holds `app-tray.lock` beside them while its
//! icon stands: the computer's own icon is withdrawn meanwhile, and the system frees the lock however the app ends.

use std::fs::{File, OpenOptions};
use std::path::{Path, PathBuf};
use std::time::Duration;

use galaius_ui_core::client::write_private;
use serde::Deserialize;

use crate::words::{Language, Words as _};
use crate::{rules, update};

/// How often the files are read.
const LOOK: Duration = Duration::from_secs(1);

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Link {
    Connected,
    #[default]
    Reconnecting,
    Paused,
    Refused,
}

/// What the connection last wrote of itself.
#[derive(Debug, Clone, PartialEq, Eq, Default, Deserialize)]
#[serde(default)]
struct Presence {
    link: Link,
    runs: u32,
    update_waiting: bool,
    screen: bool,
    pc: String,
    page: String,
}

/// The computer's state now.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Pc {
    presence: Presence,
    alive: bool,
}

/// What the icon shows of it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum State {
    Connected,
    Working,
    Reconnecting,
    Paused,
    Refused,
    Off,
}

/// What a line of the computer's part of the menu is, and does when pressed.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Line {
    /// Its name and state; opens its page.
    State,
    /// Asks, on this screen, whether to share it.
    Screen,
    Pause,
    Resume,
    Start,
    /// A later release waits for the agents at work: said, never pressed.
    Updating,
    Stop,
}

impl Line {
    const EVERY: [Self; 7] = [Self::State, Self::Screen, Self::Pause, Self::Resume, Self::Start, Self::Updating, Self::Stop];

    /// Its name in the menu's events.
    pub fn id(self) -> &'static str {
        match self {
            Self::State => "pc-state",
            Self::Screen => "pc-screen",
            Self::Pause => "pc-pause",
            Self::Resume => "pc-resume",
            Self::Start => "pc-start",
            Self::Updating => "pc-updating",
            Self::Stop => "pc-stop",
        }
    }

    pub fn of(id: &str) -> Option<Self> {
        Self::EVERY.into_iter().find(|line| line.id() == id)
    }
}

impl State {
    /// Its dot, as the computer's own icon has it.
    fn dot(self) -> &'static str {
        match self {
            Self::Connected | Self::Working => "#22c55e",
            Self::Reconnecting => "#f59e0b",
            Self::Paused | Self::Off => "#94a3b8",
            Self::Refused => "#ef4444",
        }
    }

    /// What is drawn over the mark, on its 64-unit grid: the dot, two bars in it when paused, the pupil lit at work.
    pub fn over(self) -> String {
        let more = match self {
            Self::Paused => r##"<path fill="#fff" d="M43.5 43h4v12h-4zM50.5 43h4v12h-4z"/>"##,
            Self::Working => r##"<circle cx="32" cy="32" r="7" fill="#4ade80"/>"##,
            _ => "",
        };
        let dot = self.dot();
        format!(
            r##"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><circle cx="49" cy="49" r="13.5" fill="#fff"/><circle cx="49" cy="49" r="11" fill="{dot}"/>{more}</svg>"##
        )
    }
}

impl Pc {
    /// As `folder` says it now; None: no connection was ever set up on this computer.
    fn read(folder: &Path) -> Option<Self> {
        let written = std::fs::read(folder.join("machine-presence.json")).ok()?;
        // Half written, or by a later release: as a connection that has not said anything yet.
        Some(Self { presence: serde_json::from_slice(&written).unwrap_or_default(), alive: held(&folder.join("machine-presence.lock")) })
    }

    pub fn state(&self) -> State {
        match self.presence.link {
            // Only a new sign-in brings a refused computer back, whether its process still runs or not.
            Link::Refused => State::Refused,
            _ if !self.alive => State::Off,
            Link::Connected if self.presence.runs > 0 => State::Working,
            Link::Connected => State::Connected,
            Link::Reconnecting => State::Reconnecting,
            Link::Paused => State::Paused,
        }
    }

    /// Its lines in the menu, in order: only what this state can do.
    pub fn lines(&self, language: Language) -> Vec<(Line, String)> {
        let state = self.state();
        let said = match state {
            State::Connected => language.pc_connected().to_owned(),
            State::Working if self.presence.runs == 1 => language.pc_one_agent().to_owned(),
            State::Working => language.pc_agents().replace("{n}", &self.presence.runs.to_string()),
            State::Reconnecting => language.pc_reconnecting().to_owned(),
            State::Paused => language.pc_paused().to_owned(),
            State::Refused => language.pc_refused().to_owned(),
            State::Off => language.pc_off().to_owned(),
        };
        let name = if self.presence.pc.is_empty() { language.this_pc() } else { &self.presence.pc };
        let mut lines = vec![(Line::State, format!("{name} · {said}"))];
        if self.alive && self.presence.screen && state != State::Refused {
            lines.push((Line::Screen, language.pc_screen().to_owned()));
        }
        match state {
            State::Off => lines.push((Line::Start, language.pc_start().to_owned())),
            State::Paused => lines.push((Line::Resume, language.pc_resume().to_owned())),
            State::Refused => {}
            _ => lines.push((Line::Pause, language.pc_pause().to_owned())),
        }
        if self.alive {
            if self.presence.update_waiting {
                lines.push((Line::Updating, language.pc_updating().to_owned()));
            }
            lines.push((Line::Stop, language.pc_stop().to_owned()));
        }
        lines
    }

    /// What the platform's page is told of it (`galaiusDesktop.pc`): which of his computers this one is, and its connection's state; null while
    /// it named no page of its own. The page then never tells him that the computer he is on is off (owner 2026-12-27).
    pub fn said(&self) -> serde_json::Value {
        let id = self.presence.page.split_once("computer=").map(|(_, rest)| rest.split('&').next().unwrap_or_default());
        let Some(id) = id.filter(|id| !id.is_empty() && id.bytes().all(|byte| byte.is_ascii_hexdigit() || byte == b'-')) else {
            return serde_json::Value::Null;
        };
        let state = match self.state() {
            State::Connected => "connected",
            State::Working => "working",
            State::Reconnecting => "reconnecting",
            State::Paused => "paused",
            State::Refused => "refused",
            State::Off => "off",
        };
        serde_json::json!({ "id": id, "state": state })
    }

    /// Its page in the app; none for a refused computer, whose page is gone.
    pub fn place(&self) -> Option<String> {
        let (_, place) = self.presence.page.split_once('#').filter(|_| self.presence.link != Link::Refused)?;
        rules::place(Some(place))
    }
}

/// The connection's folder: `~/.config/galaius` on every system (the client's `UserPaths.config`).
fn folder() -> Option<PathBuf> {
    let base = std::env::var_os("XDG_CONFIG_HOME").filter(|set| !set.is_empty()).map(PathBuf::from);
    Some(base.or_else(|| Some(dirs::home_dir()?.join(".config")))?.join("galaius"))
}

/// Whether a process holds the lock at `path` now: a look that lets it go at once.
fn held(path: &Path) -> bool {
    OpenOptions::new().read(true).write(true).open(path).is_ok_and(|file| matches!(file.try_lock(), Err(std::fs::TryLockError::WouldBlock)))
}

/// The lock that says the app's icon stands, held for as long as the file is kept. None: a look holds it this instant.
fn carry(folder: &Path) -> Option<File> {
    let mut options = OpenOptions::new();
    options.read(true).write(true).create(true).truncate(false);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    let file = options.open(folder.join("app-tray.lock")).ok()?;
    file.try_lock().is_ok().then_some(file)
}

/// The app's icon stands: it carries the computer's from now until this program ends, and `told` hears each new state.
pub fn watch(told: impl Fn(Option<Pc>) + Send + 'static) {
    let Some(folder) = folder() else { return };
    std::thread::spawn(move || {
        let (mut carried, mut last) = (None, None);
        loop {
            let now = Pc::read(&folder);
            if last != now {
                told(now.clone());
                last = now;
            }
            // Once its state is on the way to the icon, never before; a computer with no connection has no icon to replace.
            if carried.is_none() && last.is_some() {
                carried = carry(&folder);
            }
            std::thread::sleep(LOOK);
        }
    });
}

/// A pressed line, done off the window's thread: the service takes seconds to start or stop.
pub fn press(line: Line) {
    std::thread::spawn(move || {
        let done = match line {
            Line::State | Line::Updating => Ok(()),
            Line::Screen => program(&["screen", "switch"]),
            Line::Pause => pause(true),
            Line::Resume => pause(false),
            // Neither leaves a pause behind, which the service would obey at its next start.
            Line::Start => pause(false).and_then(|()| service("start")),
            Line::Stop => pause(false).and_then(|()| service("stop")),
        };
        if let Err(why) = done {
            eprintln!("galaius-desktop: {} failed ({why})", line.id());
        }
    });
}

fn pause(paused: bool) -> Result<(), String> {
    let path = folder().ok_or("no folder of its own")?.join("machine-paused");
    let done = if paused { write_private(&path, b"") } else { std::fs::remove_file(&path) };
    done.or_else(|error| if !paused && error.kind() == std::io::ErrorKind::NotFound { Ok(()) } else { Err(error.to_string()) })
}

fn service(act: &str) -> Result<(), String> {
    program(&["machine", "service", act])
}

fn program(words: &[&str]) -> Result<(), String> {
    let done = update::pc_program(words).ok_or("no Galaius program on this computer")?;
    if done.status.success() {
        Ok(())
    } else {
        Err(String::from_utf8_lossy(&done.stderr).trim().to_owned())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pc(written: &str, alive: bool) -> Pc {
        Pc { presence: serde_json::from_str(written).unwrap_or_default(), alive }
    }

    #[test]
    fn each_state_has_its_word_and_only_the_lines_it_can_do() {
        use Line::{Pause, Resume, Screen, Start, State as Said, Stop, Updating};
        for (written, alive, state, first, lines) in [
            (r#"{"link":"connected","pc":"pc"}"#, true, State::Connected, "pc · Connected", vec![Said, Pause, Stop]),
            (r#"{"link":"connected","runs":1,"pc":"pc"}"#, true, State::Working, "pc · 1 agent working", vec![Said, Pause, Stop]),
            (
                r#"{"link":"connected","runs":12,"pc":"pc","update_waiting":true}"#,
                true,
                State::Working,
                "pc · 12 agents working",
                vec![Said, Pause, Updating, Stop],
            ),
            (r#"{"link":"connected","pc":"pc","screen":true}"#, true, State::Connected, "pc · Connected", vec![Said, Screen, Pause, Stop]),
            (r#"{"link":"connected","pc":"pc","screen":true}"#, false, State::Off, "pc · Off", vec![Said, Start]),
            (r#"{"link":"reconnecting","runs":3,"pc":"pc"}"#, true, State::Reconnecting, "pc · Reconnecting…", vec![Said, Pause, Stop]),
            (r#"{"link":"paused","pc":"pc"}"#, true, State::Paused, "pc · Paused", vec![Said, Resume, Stop]),
            (r#"{"link":"connected","runs":4,"pc":"pc","update_waiting":true}"#, false, State::Off, "pc · Off", vec![Said, Start]),
            (r#"{"link":"refused","pc":"pc"}"#, false, State::Refused, "pc · Sign in again", vec![Said]),
            (r#"{"link":"connec"#, true, State::Reconnecting, "This PC · Reconnecting…", vec![Said, Pause, Stop]),
        ] {
            let pc = pc(written, alive);
            let said = pc.lines(Language::English);
            assert_eq!((pc.state(), said[0].1.as_str()), (state, first), "{written}");
            assert_eq!(said.iter().map(|(line, _)| *line).collect::<Vec<_>>(), lines, "{written}");
        }
        assert!(Line::EVERY.into_iter().all(|line| Line::of(line.id()) == Some(line)));
    }

    #[test]
    fn the_state_line_opens_the_computers_page_unless_it_is_gone() {
        let page = r#""page":"https://galaius.example.org/plateform/#data?computer=abc""#;
        assert_eq!(pc(&format!(r#"{{"link":"connected",{page}}}"#), true).place().as_deref(), Some("data?computer=abc"));
        assert_eq!(pc(&format!(r#"{{"link":"refused",{page}}}"#), true).place(), None);
        assert_eq!(pc("{}", true).place(), None);
    }

    #[test]
    fn the_page_is_told_which_computer_it_is_on_and_how_its_connection_stands() {
        let page = r#""page":"https://galaius.example.org/plateform/#data?computer=69c2c8c3-1013""#;
        for (link, alive, state) in [
            ("connected", true, "connected"),
            ("reconnecting", true, "reconnecting"),
            ("connected", false, "off"),
            ("paused", true, "paused"),
            ("refused", false, "refused"),
        ] {
            assert_eq!(pc(&format!(r#"{{"link":"{link}",{page}}}"#), alive).said(), serde_json::json!({ "id": "69c2c8c3-1013", "state": state }));
        }
        for page in ["", "https://galaius.example.org/", "https://galaius.example.org/#data?computer=", "https://x/#data?computer=</script>"] {
            assert!(pc(&serde_json::json!({ "link": "connected", "page": page }).to_string(), true).said().is_null(), "{page}");
        }
    }

    #[test]
    fn a_lock_is_held_for_as_long_as_its_holder_keeps_it() {
        let folder = std::env::temp_dir().join(format!("galaius-pc-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let path = folder.join("app-tray.lock");
        assert!(!held(&path) && Pc::read(&folder).is_none());
        let carried = carry(&folder);
        assert!(carried.is_some() && held(&path) && held(&path) && carry(&folder).is_none());
        drop(carried);
        assert!(!held(&path));
        std::fs::remove_dir_all(&folder).unwrap();
    }
}
