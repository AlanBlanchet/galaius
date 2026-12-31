//! The app itself, started on a display of its own, with a home of its own and a server that stands in for the platform.
//! Needs `Xvfb`.
#![allow(dead_code)]

use std::io::{BufRead, BufReader, Write};
use std::net::TcpListener;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// How long each step may take: a first start draws within a few seconds, a page again within one.
const WITHIN: Duration = Duration::from_secs(40);

/// The server that stands in: every address it was asked, in order.
fn serves(page: &'static str) -> (String, Arc<Mutex<Vec<String>>>) {
    let listener = TcpListener::bind(("127.0.0.1", 0)).expect("a port of this computer");
    let address = format!("http://127.0.0.1:{}", listener.local_addr().expect("its port").port());
    let asked = Arc::new(Mutex::new(Vec::new()));
    let heard = asked.clone();
    std::thread::spawn(move || {
        for stream in listener.incoming() {
            let Ok(mut stream) = stream else { continue };
            let mut lines = BufReader::new(stream.try_clone().expect("the same connection")).lines();
            let Some(Ok(first)) = lines.next() else { continue };
            for line in lines {
                if line.map_or(true, |line| line.is_empty()) {
                    break;
                }
            }
            let path = first.split(' ').nth(1).unwrap_or("").to_owned();
            let draws = {
                let mut heard = heard.lock().expect("what was asked");
                heard.push(path.clone());
                heard.iter().filter(|asked| *asked == "/plateform/").count()
            };
            let (status, more, body) = match path.as_str() {
                "/v1/auth/window/enter" => ("302 Found", "Location: /plateform/\r\n", String::new()),
                "/plateform/" => ("200 OK", "Content-Type: text/html\r\n", page.replace("LOAD", &draws.to_string())),
                "/v1/version" => ("200 OK", "Content-Type: application/json\r\n", r#"{"build_id":"stands-in"}"#.to_owned()),
                "/health" => ("200 OK", "", "ok".to_owned()),
                path if path.starts_with("/at/") => ("200 OK", "", String::new()),
                // An answer the server takes its time over; the page asks another one meanwhile.
                path if path.starts_with("/slow/") => {
                    let wait = path.trim_start_matches("/slow/").parse().unwrap_or(0);
                    std::thread::spawn(move || {
                        std::thread::sleep(Duration::from_millis(wait));
                        let _ = write!(stream, "HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                    });
                    continue;
                }
                _ => ("404 Not Found", "", String::new()),
            };
            let _ = write!(stream, "HTTP/1.1 {status}\r\n{more}Content-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n{body}", body.len());
        }
    });
    (address, asked)
}

/// The app running on its own display, in its own home; both end with it, and the home is removed.
pub struct Run {
    pub app: Child,
    display: Child,
    pub home: PathBuf,
    /// Its display, as `DISPLAY` names it.
    pub screen: String,
    asked: Arc<Mutex<Vec<String>>>,
}

impl Run {
    /// The app on a server whose platform page is `page`; `browser`: what stands in for the system's opener (a shell script).
    /// None: this computer has no `Xvfb`.
    pub fn start(page: &'static str, browser: &str) -> Option<Self> {
        // The display's number is the one the server chose itself and wrote: none is guessed, none of his is used.
        let mut display = Command::new("Xvfb").args(["-displayfd", "1", "-screen", "0", "1280x900x24", "-nolisten", "tcp"]).stdout(Stdio::piped()).stderr(Stdio::null()).spawn().ok()?;
        let mut number = String::new();
        BufReader::new(display.stdout.take().expect("its output")).read_line(&mut number).expect("the display's number");
        let home = std::env::temp_dir().join(format!("galaius-desktop-run-{}-{}", std::process::id(), number.trim()));
        let runtime = home.join("run");
        std::fs::create_dir_all(&runtime).expect("a home of its own");
        let (address, asked) = serves(page);
        let programs = home.join("programs");
        std::fs::create_dir_all(&programs).expect("its programs");
        std::fs::write(programs.join("xdg-open"), format!("#!/bin/sh\n{browser}\n")).expect("the opener that stands in");
        std::fs::set_permissions(programs.join("xdg-open"), std::os::unix::fs::PermissionsExt::from_mode(0o755)).expect("which runs");
        let path = std::env::join_paths(std::iter::once(programs).chain(std::env::split_paths(&std::env::var_os("PATH").unwrap_or_default()))).expect("where programs are");
        let screen = format!(":{}", number.trim());
        let said = std::fs::File::create(home.join("said.txt")).expect("where the app's words go");
        // Nothing of the person's session reaches it: no bus (a tray icon or a notification of this run would show on his
        // own screen), no other display, no folder of his.
        let app = Command::new(env!("CARGO_BIN_EXE_galaius-desktop"))
            .arg(&address)
            .env_clear()
            .env("PATH", path)
            .env("HOME", &home)
            .env("XDG_RUNTIME_DIR", &runtime)
            .env("DISPLAY", &screen)
            .env("GDK_BACKEND", "x11")
            .env("DBUS_SESSION_BUS_ADDRESS", format!("unix:path={}", runtime.join("no-bus").display()))
            .env("NO_AT_BRIDGE", "1")
            .stdout(Stdio::null())
            .stderr(said)
            .spawn()
            .expect("the app starts");
        Some(Self { app, display, home, screen, asked })
    }

    pub fn asked(&self, address: &str) -> usize {
        self.asked.lock().expect("what was asked").iter().filter(|asked| *asked == address).count()
    }

    /// What the app wrote of itself.
    pub fn said(&self) -> String {
        std::fs::read_to_string(self.home.join("said.txt")).unwrap_or_default()
    }

    /// The page's processes: the web view's, started by the app (straight, or through the web view's own sandbox).
    pub fn pages(&self) -> Vec<u32> {
        let stat = |pid: u32| {
            let stat = std::fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
            let (name, rest) = stat.split_once('(')?.1.rsplit_once(')')?;
            Some((name.to_owned(), rest.split_whitespace().nth(1)?.parse::<u32>().ok()?))
        };
        let of_the_app = |mut pid: u32| {
            while let Some((_, parent)) = stat(pid) {
                if parent == self.app.id() {
                    return true;
                }
                pid = parent;
            }
            false
        };
        let Ok(running) = std::fs::read_dir("/proc") else { return Vec::new() };
        running
            .filter_map(|entry| entry.ok()?.file_name().to_str()?.parse::<u32>().ok())
            .filter(|pid| stat(*pid).is_some_and(|(name, _)| name.starts_with("WebKitWebProces")) && of_the_app(*pid))
            .collect()
    }

    /// Waits for `look` to give something; past `WITHIN`, fails with `what` and the app's own words.
    pub fn until<T>(&mut self, what: &str, mut look: impl FnMut(&mut Self) -> Option<T>) -> T {
        let limit = Instant::now() + WITHIN;
        loop {
            if let Some(found) = look(self) {
                return found;
            }
            let ended = self.app.try_wait().expect("the app's state");
            if ended.is_some() || Instant::now() > limit {
                let said = std::fs::read_to_string(self.home.join("said.txt")).unwrap_or_default();
                let asked = self.asked.lock().expect("what was asked").join(" ");
                panic!("never: {what} (the app ended: {ended:?})\nasked of the server: {asked}\nthe app said:\n{said}");
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }
}

impl Drop for Run {
    fn drop(&mut self) {
        for child in [&mut self.app, &mut self.display] {
            let _ = child.kill();
            let _ = child.wait();
        }
        let _ = std::fs::remove_dir_all(&self.home);
    }
}
