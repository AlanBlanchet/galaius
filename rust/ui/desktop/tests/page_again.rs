//! The app itself, started on a display of its own, with a home of its own and a server that stands in for the platform:
//! the page's process is ended as a crash ends it, and the page has to come back by itself, on the place he was on.
//! Needs `Xvfb`; a computer without it runs nothing here and says so.
#![cfg(target_os = "linux")]

use std::io::{BufRead, BufReader, Write};
use std::net::TcpListener;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// The platform's page as the app knows one (its manifest link). Drawn first, it moves to a place, which the app keeps;
/// drawn again, it moves nowhere by itself. Each move is told to the server with the draw's number.
const PAGE: &str = r##"<!doctype html><html lang="en" data-theme="dark"><head><meta charset="utf-8"><link rel="manifest" href="/manifest"><title>stands in</title></head><body><script>
addEventListener("hashchange", () => fetch("/at/LOAD/" + location.hash.slice(1)));
if (LOAD === 1) setTimeout(() => { location.hash = "#chat?run=one"; }, 300);
</script></body></html>"##;
const PLACE: &str = "chat?run=one";
/// How long each step may take: a first start draws within a few seconds, a page again within one.
const WITHIN: Duration = Duration::from_secs(40);

/// The server that stands in: every address it was asked, in order.
fn serves() -> (String, Arc<Mutex<Vec<String>>>) {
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
                "/plateform/" => ("200 OK", "Content-Type: text/html\r\n", PAGE.replace("LOAD", &draws.to_string())),
                "/v1/version" => ("200 OK", "Content-Type: application/json\r\n", r#"{"build_id":"stands-in"}"#.to_owned()),
                "/health" => ("200 OK", "", "ok".to_owned()),
                path if path.starts_with("/at/") => ("200 OK", "", String::new()),
                _ => ("404 Not Found", "", String::new()),
            };
            let _ = write!(stream, "HTTP/1.1 {status}\r\n{more}Content-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n{body}", body.len());
        }
    });
    (address, asked)
}

/// The app running on its own display, in its own home; both end with it, and the home is removed.
struct Run {
    app: Child,
    display: Child,
    home: PathBuf,
    asked: Arc<Mutex<Vec<String>>>,
}

impl Run {
    /// None: this computer has no `Xvfb`.
    fn start() -> Option<Self> {
        // The display's number is the one the server chose itself and wrote: none is guessed, none of his is used.
        let mut display = Command::new("Xvfb").args(["-displayfd", "1", "-screen", "0", "1280x900x24", "-nolisten", "tcp"]).stdout(Stdio::piped()).stderr(Stdio::null()).spawn().ok()?;
        let mut number = String::new();
        BufReader::new(display.stdout.take().expect("its output")).read_line(&mut number).expect("the display's number");
        let home = std::env::temp_dir().join(format!("galaius-desktop-page-again-{}", std::process::id()));
        let runtime = home.join("run");
        std::fs::create_dir_all(&runtime).expect("a home of its own");
        let (address, asked) = serves();
        let said = std::fs::File::create(home.join("said.txt")).expect("where the app's words go");
        // Nothing of the person's session reaches it: no bus (a tray icon or a notification of this run would show on his
        // own screen), no other display, no folder of his.
        let app = Command::new(env!("CARGO_BIN_EXE_galaius-desktop"))
            .arg(&address)
            .env_clear()
            .env("PATH", std::env::var_os("PATH").unwrap_or_default())
            .env("HOME", &home)
            .env("XDG_RUNTIME_DIR", &runtime)
            .env("DISPLAY", format!(":{}", number.trim()))
            .env("GDK_BACKEND", "x11")
            .env("DBUS_SESSION_BUS_ADDRESS", format!("unix:path={}", runtime.join("no-bus").display()))
            .env("NO_AT_BRIDGE", "1")
            .stdout(Stdio::null())
            .stderr(said)
            .spawn()
            .expect("the app starts");
        Some(Self { app, display, home, asked })
    }

    fn asked(&self, address: &str) -> usize {
        self.asked.lock().expect("what was asked").iter().filter(|asked| *asked == address).count()
    }

    /// The page's processes: the web view's, started by the app (straight, or through the web view's own sandbox).
    fn pages(&self) -> Vec<u32> {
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
    fn until<T>(&mut self, what: &str, mut look: impl FnMut(&mut Self) -> Option<T>) -> T {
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

#[test]
fn a_page_whose_process_is_ended_comes_back_by_itself_on_the_place_he_was_on() {
    let Some(mut run) = Run::start() else {
        eprintln!("not run: this computer has no Xvfb");
        return;
    };
    // The page is drawn, moved to its place, and the app wrote that place down.
    run.until("the first page on its place", |run| (run.asked(&format!("/at/1/{PLACE}")) == 1).then_some(()));
    run.until("the place kept by the app", |run| {
        let kept = std::fs::read_dir(run.home.join(".local/share/galaius/desktop")).ok()?;
        kept.filter_map(Result::ok).find(|file| file.file_name().to_string_lossy().starts_with("place-") && std::fs::read_to_string(file.path()).is_ok_and(|place| place == PLACE))
    });
    // Ended twice, as the system's own kill and a crash do: each time another process draws the page again. A fault sent
    // from outside is taken once by the web view's own handler, which then steps aside (a fault of the process's own
    // comes again by itself): it is sent until the process is gone.
    for (draw, signal) in [(2, "-KILL"), (3, "-SEGV")] {
        let before = run.until("the page's process", |run| Some(run.pages()).filter(|pages| !pages.is_empty()));
        run.until(&format!("another process for the page after {signal}"), |run| {
            let now = run.pages();
            for page in now.iter().filter(|page| before.contains(page)) {
                let _ = Command::new("kill").args([signal, &page.to_string()]).status();
            }
            Some(now).filter(|now| !now.is_empty() && now.iter().all(|page| !before.contains(page)))
        });
        run.until(&format!("the page asked of the server again after {signal}"), |run| (run.asked("/plateform/") == draw).then_some(()));
        run.until(&format!("the place he was on, opened by the page drawn after {signal}"), |run| (run.asked(&format!("/at/{draw}/{PLACE}")) == 1).then_some(()));
    }
    assert_eq!(run.app.try_wait().expect("the app's state"), None, "the app itself still runs");
}
