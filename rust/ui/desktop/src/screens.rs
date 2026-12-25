//! The Rust screens' window: this same program, started again (`galaius_ui_core::host`). A process of its own because its
//! drawing loop and the web view's cannot share one; its fall (a computer with no graphics, a driver's crash) then takes
//! neither the tray nor the web page with it.

use std::io;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::time::{Duration, Instant};

use galaius_ui_core::client::Server;
use galaius_ui_core::host::{self, Asked, Said, Stand};
use galaius_ui_core::tokens::Theme;

/// How long the window has to draw its first frame before the web page stands in for it, and before it is given up: a
/// computer's first start prepares its graphics card, which took 29 s on a busy one. How long to close once told to.
const DRAWN_SOON: Duration = Duration::from_secs(3);
const DRAWN_WITHIN: Duration = Duration::from_secs(120);
const CLOSED_WITHIN: Duration = Duration::from_secs(3);

/// What comes from the window.
#[derive(Debug)]
pub enum Heard {
    Word(Said),
    /// `DRAWN_SOON` has passed, then `DRAWN_WITHIN` (`over`).
    Late { over: bool },
    /// It closed, or fell.
    Ended,
}

pub struct Opened {
    child: Child,
    /// None once it is told to close.
    words: Option<ChildStdin>,
    /// Which one it is: what an earlier window still says is not heard.
    pub round: u64,
    pub drawn: bool,
    /// Whether he is in it.
    pub front: bool,
}

impl Opened {
    /// The window on `server`, in `theme`, standing on `stand`; what it says goes to `heard`, from a thread of its own.
    pub fn start(server: &Server, theme: Theme, stand: Option<Stand>, round: u64, heard: impl Fn(Heard) + Clone + Send + 'static) -> io::Result<Self> {
        // An upgrade may have replaced its file since: on Linux the running program is still there under this name.
        let program = std::env::current_exe().ok().filter(|own| own.is_file()).unwrap_or_else(|| "/proc/self/exe".into());
        let mut child = Command::new(program)
            .args([server.as_str(), host::WORD])
            .env("GALAIUS_THEME", theme.name())
            .envs(stand.map(|stand| (Stand::GIVEN, stand.word())))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()?;
        let words = child.stdin.take();
        if let Some(said) = child.stdout.take() {
            let heard = heard.clone();
            std::thread::spawn(move || {
                host::listen(said, |word| heard(Heard::Word(word)));
                heard(Heard::Ended);
            });
        }
        std::thread::spawn(move || {
            std::thread::sleep(DRAWN_SOON);
            heard(Heard::Late { over: false });
            std::thread::sleep(DRAWN_WITHIN - DRAWN_SOON);
            heard(Heard::Late { over: true });
        });
        Ok(Self { child, words, round, drawn: false, front: false })
    }

    /// `asked`, told; a window that fell meanwhile says so itself (`Heard::Ended`).
    pub fn tell(&mut self, asked: &Asked) {
        if let Some(words) = &mut self.words {
            let _ = host::tell(words, asked);
        }
    }

    /// The window closed, whatever it takes; whether it ended well by itself.
    pub fn end(&mut self) -> bool {
        self.words = None;
        let until = Instant::now() + CLOSED_WITHIN;
        while Instant::now() < until {
            match self.child.try_wait() {
                Ok(Some(status)) => return status.success(),
                Ok(None) => std::thread::sleep(Duration::from_millis(20)),
                Err(_) => break,
            }
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
        false
    }
}

impl Drop for Opened {
    fn drop(&mut self) {
        self.end();
    }
}
