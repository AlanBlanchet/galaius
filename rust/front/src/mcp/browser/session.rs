//! One browser session: the thread that drives it, from its opening to its end or to the moment the Python server takes it over
//! (`galaius.browser.manager.BrowserManager`, for one tab and no profile on disk).

use std::collections::VecDeque;
use std::io::{self, Read, Write};
use std::net::Shutdown;
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::{UnixListener, UnixStream};
use std::process::{Command, Stdio};
use std::sync::atomic::Ordering;
use std::sync::mpsc::{channel, Receiver, RecvTimeoutError, Sender};
use std::sync::Arc;
use std::time::{Duration, Instant};

use serde::Deserialize;
use serde_json::{json, Map, Value};

use super::driver::{framed, Driver, DriverStart};
use super::own::{Asker, Opening, Order, State, Told, Work};
use super::value::quoted;
use crate::mcp::relay::{say, Event, Line};
use crate::mcp::serve::held;

/// How long the Python server has to take a session over: it may be starting.
const TAKEN_WITHIN: Duration = Duration::from_secs(90);
/// How long it has to say its first word once it did.
const GREETED_WITHIN: Duration = Duration::from_secs(20);
/// How long a browser has to close.
const CLOSED_WITHIN: Duration = Duration::from_secs(5);
/// Requests and console lines kept for `get_logs` (`settings.LOG_MAXLEN`).
const LOGGED: usize = 1000;
/// What a page's events are asked for: the others come unasked.
const LISTENED: [&str; 4] = ["dialog", "request", "response", "console"];

/// `galaius.mcp.own_browser.OwnBrowser`: what this caller's browser is opened with.
#[derive(Clone, Deserialize)]
pub struct Settings {
    /// The run calling; None: the person's own client.
    run: Option<String>,
    /// The calling model, when it takes no picture.
    pub blind: Option<String>,
    driver: DriverStart,
    launch: Map<String, Value>,
    /// Said to the browser beside this process's own variables; `{executable}` in one is the browser's program.
    env: Map<String, Value>,
    viewport: (u32, u32),
    /// Milliseconds a step waits for what it acts on.
    pub timeout: u64,
    /// Seconds without a call after which the browser is closed, its cookies kept; 0: never.
    idle: u64,
    pub picture_width: u32,
    /// Where a relative path a call names lies.
    pub out: std::path::PathBuf,
    pub scripts: Scripts,
}

/// The scripts read off the Python package: each is written once.
#[derive(Clone, Deserialize)]
pub struct Scripts {
    pub settle: String,
    pub animations: String,
    pub visible_text: String,
    pub focus: String,
    pub page_text: String,
    pub closest: String,
    pub has_text: String,
}

impl Settings {
    /// Width and height of a page no device is emulated on.
    pub fn viewport(&self) -> (u32, u32) {
        self.viewport
    }
}

#[derive(Debug)]
pub enum Fault {
    /// The driver refused what it was asked, in Playwright's words.
    Refused { late: bool, text: String },
    Said(String),
    /// No browser could be opened here: the Python server is to try, which installs one or says why not.
    Unopened(String),
    /// Nobody waits for this call any more.
    Stopped,
}

impl Fault {
    pub fn text(self) -> String {
        match self {
            Self::Refused { text, .. } | Self::Said(text) | Self::Unopened(text) => text,
            Self::Stopped => "stopped".to_owned(),
        }
    }
}

pub struct Live {
    pub driver: Driver,
    browser: String,
    context: String,
    pub pages: Vec<String>,
    /// Why the page is dead (`_crashed_pages`).
    crashed: Option<String>,
    /// The number of the question whose answer is waited for, and that answer.
    awaited: u64,
    answer: Option<Value>,
    /// Its browser or its driver ended.
    gone: bool,
}

/// What a session closed for want of use opens again with.
struct Kept {
    state: Value,
    url: Option<String>,
}

pub struct Session {
    name: String,
    /// The connection whose call runs, or ran last.
    asker: Arc<Asker>,
    opening: Opening,
    heard: Receiver<Order>,
    orders: Sender<Order>,
    state: Arc<State>,
    /// Calls that came while another ran.
    waiting: VecDeque<Order>,
    /// The call being run: its connection and its id.
    running: Option<(u64, String)>,
    left: bool,
    settings: Option<Arc<Settings>>,
    live: Option<Live>,
    drivers: u64,
    kept: Option<Kept>,
    /// `emulate_device`'s profile and forced media features, under their Python names.
    pub device: Map<String, Value>,
    pub media: Map<String, Value>,
    /// How the next dialog is answered, once: accepted or not, and the text typed.
    pub armed: Option<(bool, Option<String>)>,
    dialogs: Vec<String>,
    notes: Vec<String>,
    network: VecDeque<Value>,
    console: VecDeque<Value>,
    /// Where the last call left the page.
    left_on: Option<String>,
}

/// Kept for `get_logs`, the oldest forgotten first.
fn logged(log: &mut VecDeque<Value>, entry: Value) {
    if log.len() == LOGGED {
        log.pop_front();
    }
    log.push_back(entry);
}

impl Session {
    /// The session and where its calls go.
    pub fn new(name: String, asker: Arc<Asker>, opening: Opening, state: Arc<State>) -> (Self, Sender<Order>) {
        let (orders, heard) = channel();
        let session = Self {
            name,
            asker,
            opening,
            heard,
            orders: orders.clone(),
            state,
            waiting: VecDeque::new(),
            running: None,
            left: false,
            settings: None,
            live: None,
            drivers: 0,
            kept: None,
            device: Map::new(),
            media: Map::new(),
            armed: None,
            dialogs: Vec::new(),
            notes: Vec::new(),
            network: VecDeque::new(),
            console: VecDeque::new(),
            left_on: None,
        };
        (session, orders)
    }

    /// Runs its calls one after the other until its client leaves, it is closed, or the Python server has it.
    pub fn serve(mut self) {
        while !self.left {
            match self.waiting.pop_front() {
                Some(Order::Run(asker, line, work)) => {
                    self.running = line.key().map(|key| (asker.number, key));
                    self.asker = asker;
                    let answer = self.answer(&line, &work);
                    self.running = None;
                    *held(&self.state.used) = Instant::now();
                    match answer {
                        Ok(answer) => self.tell(Told::Answer(line.key().unwrap_or_default(), answer)),
                        // Another caller's session, which this one may not call here: refused, or served by a session of that server's.
                        Err(Fault::Unopened(_)) if self.live.is_some() || self.kept.is_some() => self.tell(Told::Over(line, None)),
                        Err(Fault::Unopened(why)) => {
                            say(&format!("no browser could be opened here ({why}): the Python server tries"));
                            return self.over(line);
                        }
                        Err(_) => {}
                    }
                    if matches!(work, Work::Close) && self.live.is_none() && self.ended() {
                        return;
                    }
                }
                Some(Order::Hand(asker, line)) => {
                    self.asker = asker;
                    if self.vouched().is_err() {
                        self.tell(Told::Over(line, None));
                        continue;
                    }
                    return self.over(line);
                }
                Some(_) => {}
                None => {
                    let idle = self.settings.as_ref().map(|settings| Duration::from_secs(settings.idle)).filter(|idle| !idle.is_zero());
                    let until = idle.filter(|_| self.live.is_some()).map(|idle| *held(&self.state.used) + idle);
                    let _ = self.turn(until);
                    if until.is_some_and(|until| Instant::now() >= until && self.waiting.is_empty()) {
                        self.rest();
                    }
                }
            }
        }
        self.close();
    }

    /// Whether this session ends, closed: no call came meanwhile.
    fn ended(&mut self) -> bool {
        let sessions = self.opening.sessions.clone();
        sessions.leave(&self.name, || {
            self.waiting.extend(self.heard.try_iter());
            self.waiting.iter().any(|order| matches!(order, Order::Run(..) | Order::Hand(..)))
        })
    }

    /// Whether the caller may use a browser here: asked once of each, and again as a browser is opened, so a changed setting holds.
    fn vouched(&mut self) -> Result<(), Fault> {
        let known = held(&self.asker.allowed).clone().filter(|_| self.live.is_some());
        let settings = match known {
            Some(settings) => settings,
            None => Arc::new(self.settled().map_err(Fault::Unopened)?),
        };
        *held(&self.asker.allowed) = Some(settings.clone());
        self.settings = Some(settings);
        Ok(())
    }

    fn tell(&self, told: Told) {
        Self::tell_to(&self.asker, told);
    }

    fn tell_to(asker: &Asker, told: Told) {
        let _ = asker.events.send(Event::Own(told));
    }

    /// A call's whole answer, as the Python server's own.
    fn answer(&mut self, line: &Line, work: &Work) -> Result<Line, Fault> {
        let tool = match work {
            Work::Run(_) => "run_actions",
            Work::Visit(_) => "navigate",
            Work::Close => {
                if self.live.is_some() || self.kept.is_some() {
                    self.vouched()?;
                }
                let closed = self.live.is_some() || self.kept.is_some();
                self.close();
                self.forget();
                let said = if closed { format!("Session '{}' closed.", self.name) } else { format!("No session '{}' is open here.", self.name) };
                return Ok(line.answered(&reply(&format!("[session: {}]\n{said}", self.name), &[])));
            }
        };
        self.vouched()?;
        let moved = self.moved();
        match self.done(work) {
            Ok((report, pictures)) => {
                self.left_on = self.url();
                let mut said = std::mem::take(&mut self.notes);
                said.push(format!("[session: {}]", self.name));
                said.extend(moved);
                said.push(report);
                let (text, images) = self.with_pictures(said.join("\n"), &pictures);
                Ok(line.answered(&reply(&text, &images)))
            }
            Err(gone @ (Fault::Stopped | Fault::Unopened(_))) => Err(gone),
            Err(fault) => {
                self.left_on = self.url();
                let text = format!("Error executing tool {tool}: {}", fault.text());
                Ok(line.answered(&json!({"content": [{"type": "text", "text": text}], "isError": true})))
            }
        }
    }

    fn done(&mut self, work: &Work) -> Result<(String, Vec<super::steps::Picture>), Fault> {
        self.ensure()?;
        match work {
            Work::Run(batch) => batch.run(self),
            Work::Visit(visit) => Ok((visit.run(self)?, Vec::new())),
            Work::Close => Ok(Default::default()),
        }
    }

    /// The page is not where the last call left it (`core._check_session_drift`).
    fn moved(&self) -> Option<String> {
        let (was, now) = (self.left_on.as_ref()?, self.url()?);
        let shared = "Another caller shares this session (or the page redirected itself), so refs and page state from before may be stale.";
        let cause = if self.name == "default" {
            format!("{shared} Omit session= and you get your own isolated session instead — its name comes back in every reply.")
        } else if self.name == self.asker.name {
            format!(
                "{shared} This session is yours per MCP CONNECTION, and agents sharing one connection (a subagent you spawned) share it — pass \
                 your own session= name to split off from them."
            )
        } else {
            "The page most likely navigated ITSELF — an auth/route redirect, a client-side router, or a stripped #hash all do this; a named \
             session rarely has a second caller. Refs and page state from before may be stale. (If you deliberately share this session name \
             with another agent, it could also be them.)"
                .to_owned()
        };
        (*was != now).then(|| format!("NOTE: this session moved on its own since your last call — you left it on {was}, it is now on {now}. {cause}"))
    }

    pub fn note(&mut self, note: &str) {
        if !self.notes.iter().any(|said| said == note) {
            self.notes.push(note.to_owned());
        }
    }

    pub fn dialogs(&mut self) -> Vec<String> {
        std::mem::take(&mut self.dialogs)
    }

    /// One thing heard, or `until` reached.
    fn turn(&mut self, until: Option<Instant>) -> Result<(), Fault> {
        let order = match until {
            None => self.heard.recv().map_err(|_| Fault::Stopped)?,
            Some(until) => match self.heard.recv_timeout(until.saturating_duration_since(Instant::now())) {
                Ok(order) => order,
                Err(RecvTimeoutError::Timeout) => return Ok(()),
                Err(RecvTimeoutError::Disconnected) => return Err(Fault::Stopped),
            },
        };
        match order {
            Order::Driver(number, message) => self.driver_said(number, &message),
            Order::DriverEnded(number) => {
                if let Some(live) = self.live.as_mut().filter(|live| live.driver.number == number) {
                    live.gone = true;
                }
            }
            Order::Cancel(number, id) if self.running == Some((number, id.clone())) => return Err(Fault::Stopped),
            Order::Cancel(number, id) => {
                self.waiting.retain(|order| !matches!(order, Order::Run(asker, line, _) | Order::Hand(asker, line) if asker.number == number && line.key().as_ref() == Some(&id)));
            }
            Order::End => {
                self.left = true;
                return Err(Fault::Stopped);
            }
            call @ (Order::Run(..) | Order::Hand(..)) => self.waiting.push_back(call),
        }
        Ok(())
    }

    /// Lets `pause` go by, the page's dialogs still answered.
    pub fn pause(&mut self, pause: Duration) -> Result<(), Fault> {
        let until = Instant::now() + pause;
        while Instant::now() < until {
            self.turn(Some(until))?;
        }
        Ok(())
    }

    /// Waits until `met` says something, at most `within`; None: it did not.
    pub fn until<T>(&mut self, within: Duration, met: impl Fn(&Live) -> Option<T>) -> Result<Option<T>, Fault> {
        let until = Instant::now() + within;
        loop {
            let live = self.live.as_ref().filter(|live| !live.gone).ok_or_else(closed)?;
            if let Some(found) = met(live) {
                return Ok(Some(found));
            }
            if Instant::now() >= until {
                return Ok(None);
            }
            self.turn(Some(until))?;
        }
    }

    /// Asks the driver, and waits for its answer.  `api` is the name Playwright's own refusals carry.
    pub fn ask(&mut self, guid: &str, method: &str, params: &Value, api: &str) -> Result<Value, Fault> {
        self.ask_within(guid, method, params, api, None)?.ok_or_else(closed)
    }

    /// The same, given up after `within` (None then).
    pub fn ask_within(&mut self, guid: &str, method: &str, params: &Value, api: &str, within: Option<Duration>) -> Result<Option<Value>, Fault> {
        let until = within.map(|within| Instant::now() + within);
        let live = self.live.as_mut().filter(|live| !live.gone).ok_or_else(closed)?;
        live.answer = None;
        live.awaited = live.driver.ask(guid, method, params, api).map_err(|_| closed())?;
        loop {
            let live = self.live.as_mut().ok_or_else(closed)?;
            if let Some(mut answer) = live.answer.take() {
                return if answer["error"].is_object() && answer["result"].is_null() { Err(refused(&answer, api)) } else { Ok(Some(answer["result"].take())) };
            }
            if live.gone {
                return Err(closed());
            }
            if until.is_some_and(|until| Instant::now() >= until) {
                live.awaited = 0;
                return Ok(None);
            }
            self.turn(until)?;
        }
    }

    /// Asks without waiting: whatever is answered is dropped.
    fn say_to(&mut self, guid: &str, method: &str, params: &Value) {
        if let Some(live) = &mut self.live {
            let _ = live.driver.ask(guid, method, params, "");
        }
    }

    fn driver_said(&mut self, number: u64, message: &[u8]) {
        let Some(live) = self.live.as_mut().filter(|live| live.driver.number == number) else { return };
        let Ok(mut said) = serde_json::from_slice::<Value>(message) else { return };
        if let Some(id) = said["id"].as_u64() {
            if id == live.awaited {
                live.answer = Some(said);
            }
            return;
        }
        let params = said["params"].take();
        let (Some(guid), Some(method)) = (said["guid"].as_str(), said["method"].as_str()) else { return };
        live.driver.heard(guid, method, &params);
        let named = |key: &str| params[key]["guid"].as_str().unwrap_or_default();
        match method {
            "page" if guid == live.context => live.pages.push(named("page").to_owned()),
            "close" if guid == live.context || guid == live.browser => live.gone = true,
            "close" => live.pages.retain(|page| page != guid),
            "crash" if live.pages.first().is_some_and(|page| page == guid) => {
                let url = live.url().unwrap_or_else(|| "unknown".to_owned());
                live.crashed = Some(format!(
                    "the page crashed (renderer died — often an out-of-memory JS execution) and is now an unusable blank tab; last known \
                     URL {}. Close this tab and open a fresh one — its state (including any evaluate_js result in flight) is gone.",
                    quoted(&url)
                ));
            }
            "navigated" => self.shown(),
            "dialog" => {
                let dialog = named("dialog").to_owned();
                self.dialog(&dialog);
            }
            "request" => {
                let request = live.driver.object(named("request"));
                let entry = json!({"method": request["method"], "url": request["url"]});
                logged(&mut self.network, entry);
            }
            "response" => {
                let response = live.driver.object(named("response"));
                let header = |header: &&Value| header["name"].as_str().is_some_and(|name| name.eq_ignore_ascii_case("content-type"));
                let kind = response["headers"].as_array().and_then(|headers| headers.iter().find(header)).map_or("".into(), |header| header["value"].clone());
                if let Some(entry) = self.network.iter_mut().rev().find(|entry| entry["url"] == response["url"] && entry["status"].is_null()) {
                    entry["status"] = response["status"].clone();
                    entry["content_type"] = kind;
                }
            }
            "console" => logged(&mut self.console, json!({"level": params["type"], "text": params["text"]})),
            "pageError" => {
                let error = &params["error"];
                let text = error["error"]["message"].as_str().map_or_else(|| super::value::plain(&error["value"]).to_string(), str::to_owned);
                logged(&mut self.console, json!({"level": "error", "text": text}));
            }
            _ => {}
        }
    }

    /// A page waits on its dialog: it is answered at once, as the last step asked or dismissed.
    fn dialog(&mut self, guid: &str) {
        let Some(live) = &self.live else { return };
        let said = live.driver.object(guid).clone();
        let (method, params, outcome) = match self.armed.take() {
            Some((true, text)) => ("accept", json!({"promptText": text.unwrap_or_default()}), "accepted (armed)"),
            Some((false, _)) => ("dismiss", json!({}), "dismissed (armed)"),
            None => ("dismiss", json!({}), "dismissed (default — arm with a handle_dialog step to accept)"),
        };
        self.say_to(guid, method, &params);
        let text = said["message"].as_str().unwrap_or_default();
        self.dialogs.push(format!("{}({}) → {outcome}", said["type"].as_str().unwrap_or("dialog"), quoted(text)));
    }

    pub fn url(&self) -> Option<String> {
        self.live.as_ref()?.url()
    }

    pub fn settings(&self) -> Result<&Settings, Fault> {
        self.settings.as_deref().ok_or_else(closed)
    }

    /// The page and its main frame.
    pub fn page(&self) -> Result<(String, String), Fault> {
        let live = self.live.as_ref().filter(|live| !live.gone).ok_or_else(closed)?;
        let page = live.pages.first().ok_or_else(closed)?;
        Ok((page.clone(), live.main(page).ok_or_else(closed)?.to_owned()))
    }

    pub fn context_guid(&self) -> Result<String, Fault> {
        self.live.as_ref().map(|live| live.context.clone()).ok_or_else(closed)
    }

    /// The profile Playwright knows as `device`, under its Python names.
    pub fn described(&self, device: &str) -> Option<Map<String, Value>> {
        let (_, utils) = self.live.as_ref()?.driver.only("LocalUtils")?;
        let known = &utils["deviceDescriptors"].as_array()?.iter().find(|known| known["name"] == device)?["descriptor"];
        let named = [
            ("width", &known["viewport"]["width"]),
            ("height", &known["viewport"]["height"]),
            ("device_scale_factor", &known["deviceScaleFactor"]),
            ("is_mobile", &known["isMobile"]),
            ("has_touch", &known["hasTouch"]),
            ("user_agent", &known["userAgent"]),
        ];
        Some(named.into_iter().map(|(name, value)| (name.to_owned(), value.clone())).collect())
    }

    fn shown(&self) {
        if let (Some(run), Some(url)) = (self.settings.as_ref().and_then(|settings| settings.run.as_deref()), self.url()) {
            self.opening.shown.now(&self.name, run, &url);
        }
    }

    /// A page to act on: the browser opened, opened again once dead, its last tab replaced once closed (`BrowserManager.get_page`).
    pub fn ensure(&mut self) -> Result<(), Fault> {
        if self.live.as_ref().is_some_and(|live| live.gone) {
            self.close();
            self.launch()?;
            self.context(None)?;
            self.note(
                "NOTE: this browser session had crashed or disconnected — relaunched it with a fresh blank tab. Page state, and any cookies \
                 not on disk, from before the crash are gone.",
            );
        }
        if self.live.is_none() {
            self.launch()?;
            let kept = self.kept.take();
            self.context(kept.as_ref().map(|kept| &kept.state))?;
            if let Some(url) = kept.and_then(|kept| kept.url) {
                match self.goto(&url) {
                    Err(Fault::Stopped) => return Err(Fault::Stopped),
                    _ => self.left_on = self.url(),
                }
            }
        }
        let live = self.live.as_ref().ok_or_else(closed)?;
        if live.pages.is_empty() {
            let context = live.context.clone();
            self.ask(&context, "newPage", &json!({}), "BrowserContext.new_page")?;
            self.listen()?;
            self.note(
                "NOTE: this browser session had no open tabs (the last one was closed — a shared session can be closed by a concurrent \
                 caller) — opened a fresh blank one. The previous page state is gone; navigate again before acting on refs.",
            );
        }
        match self.live.as_ref().and_then(|live| live.crashed.as_ref()) {
            Some(why) => Err(Fault::Said(format!("Tab 0 crashed — {why}"))),
            None => Ok(()),
        }
    }

    /// Whether this caller may have a browser here, and what it is opened with: asked again at each opening, so a changed setting holds.
    fn settled(&self) -> Result<Settings, String> {
        let [program, arguments @ ..] = self.opening.asks.as_slice() else { return Err("nothing to ask".to_owned()) };
        let mut asked = Command::new(program);
        let mut asked = asked.args(arguments).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::inherit()).spawn().map_err(|error| error.to_string())?;
        if let Some(mut into) = asked.stdin.take() {
            let _ = into.write_all(self.asker.caller.to_string().as_bytes());
        }
        let said = asked.wait_with_output().map_err(|error| error.to_string())?;
        if !said.status.success() {
            return Err("whether this caller may use a browser here could not be told".to_owned());
        }
        let settings: Option<Settings> = serde_json::from_slice(&said.stdout).map_err(|error| error.to_string())?;
        settings.ok_or_else(|| "this caller's browser is the Python server's to open".to_owned())
    }

    fn launch(&mut self) -> Result<(), Fault> {
        let settings = self.settings.clone().ok_or_else(closed)?;
        self.drivers += 1;
        let driver = Driver::started(&settings.driver, self.drivers, self.orders.clone()).map_err(|error| Fault::Unopened(error.to_string()))?;
        self.live = Some(Live { driver, browser: String::new(), context: String::new(), pages: Vec::new(), crashed: None, awaited: 0, answer: None, gone: false });
        self.state.open.store(true, Ordering::Release);
        self.launched().map_err(|fault| match fault {
            Fault::Stopped => fault,
            other => {
                self.close();
                Fault::Unopened(other.text())
            }
        })
    }

    fn launched(&mut self) -> Result<(), Fault> {
        self.ask("", "initialize", &json!({"sdkLanguage": "python"}), "Connection.init")?;
        let live = self.live.as_ref().ok_or_else(closed)?;
        let chromium = live.driver.only("Playwright").and_then(|(_, playwright)| playwright["chromium"]["guid"].as_str()).ok_or_else(closed)?.to_owned();
        let executable = live.driver.object(&chromium)["executablePath"].as_str().unwrap_or_default().to_owned();
        let settings = self.settings()?;
        let mut params = settings.launch.clone();
        let own = std::env::vars().filter(|(name, _)| !settings.env.contains_key(name));
        let added = settings.env.iter().map(|(name, value)| (name.clone(), value.as_str().unwrap_or_default().replace("{executable}", &executable)));
        params.insert("env".to_owned(), own.chain(added).map(|(name, value)| json!({"name": name, "value": value})).collect());
        let browser = self.ask(&chromium, "launch", &params.into(), "BrowserType.launch")?["browser"]["guid"].as_str().ok_or_else(closed)?.to_owned();
        if let Some(live) = &mut self.live {
            live.browser = browser;
        }
        Ok(())
    }

    /// A fresh context and its page, with the session's device and media (`_new_context`).
    pub fn context(&mut self, state: Option<&Value>) -> Result<(), Fault> {
        let (width, height) = self.settings()?.viewport;
        let said = |key: &str| self.device.get(key).cloned();
        let size = |key: &str, own: u32| said(key).filter(|size| !size.is_null()).unwrap_or(own.into());
        let mut params = json!({
            "viewport": {"width": size("width", width), "height": size("height", height)},
            "deviceScaleFactor": said("device_scale_factor").and_then(|scale| scale.as_f64()).filter(|scale| *scale != 0.0).unwrap_or(1.0),
            "selectorEngines": [],
        });
        for (key, name) in [("is_mobile", "isMobile"), ("has_touch", "hasTouch")] {
            if said(key) == Some(true.into()) {
                params[name] = true.into();
            }
        }
        if let Some(agent) = said("user_agent").filter(|agent| agent.as_str().is_some_and(|agent| !agent.is_empty())) {
            params["userAgent"] = agent;
        }
        if let Some(state) = state {
            params["storageState"] = state.clone();
        }
        let browser = self.live.as_ref().ok_or_else(closed)?.browser.clone();
        let made = self.ask(&browser, "newContext", &params, "Browser.new_context")?;
        let context = made["context"]["guid"].as_str().ok_or_else(closed)?.to_owned();
        if let Some(live) = &mut self.live {
            live.context = context.clone();
            live.pages.clear();
            live.crashed = None;
        }
        self.ask(&context, "grantPermissions", &json!({"permissions": ["clipboard-read", "clipboard-write"]}), "BrowserContext.grant_permissions")?;
        self.ask(&context, "newPage", &json!({}), "BrowserContext.new_page")?;
        self.listen()?;
        if !self.media.is_empty() {
            let media = self.media.clone();
            self.force(&media)?;
        }
        Ok(())
    }

    /// The page's events that are only said once asked for.
    fn listen(&mut self) -> Result<(), Fault> {
        let (page, _) = self.page()?;
        for event in LISTENED {
            self.say_to(&page, "updateSubscription", &json!({"event": event, "enabled": true}));
        }
        Ok(())
    }

    /// Forces media features, one given as null no more.
    pub fn force(&mut self, media: &Map<String, Value>) -> Result<(), Fault> {
        let (page, _) = self.page()?;
        let named = |name: &str| match name {
            "reduced_motion" => "reducedMotion",
            "color_scheme" => "colorScheme",
            _ => "forcedColors",
        };
        let params: Map<String, Value> =
            media.iter().map(|(name, value)| (named(name).to_owned(), if value.is_null() { "no-override".into() } else { value.clone() })).collect();
        self.ask(&page, "emulateMedia", &params.into(), "Page.emulate_media").map(drop)
    }

    pub fn state(&mut self) -> Result<Value, Fault> {
        let context = self.live.as_ref().ok_or_else(closed)?.context.clone();
        self.ask(&context, "storageState", &json!({}), "BrowserContext.storage_state")
    }

    /// The context ends, its browser stays (`_rebuild_context`).
    pub fn leave_context(&mut self) -> Result<(), Fault> {
        let Some(live) = &mut self.live else { return Err(closed()) };
        let context = std::mem::take(&mut live.context); // its end is expected
        self.ask(&context, "close", &json!({}), "BrowserContext.close").map(drop)
    }

    /// Closed for want of use: opened again with its cookies, at its address.
    fn rest(&mut self) {
        let url = self.url().filter(|url| url != "about:blank");
        self.kept = self.state().ok().map(|state| Kept { state, url });
        self.close();
    }

    fn close(&mut self) {
        let browser = self.live.as_ref().filter(|live| !live.gone).map(|live| live.browser.clone()).filter(|browser| !browser.is_empty());
        if let Some(browser) = browser {
            let _ = self.ask_within(&browser, "close", &json!({}), "Browser.close", Some(CLOSED_WITHIN));
        }
        if let Some(live) = self.live.take() {
            live.driver.end();
        }
        self.opening.shown.gone(&self.name);
        self.state.open.store(false, Ordering::Release);
    }

    /// Nothing of a session closed on request is found in the next one.
    fn forget(&mut self) {
        (self.kept, self.left_on, self.armed) = (None, None, None);
        (self.device, self.media) = (Map::new(), Map::new());
        self.network.clear();
        self.console.clear();
        self.notes.clear();
        self.dialogs.clear();
    }

    /// `line` is the Python server's, and the session with it: the live browser as it stands, or what it opens again with.
    fn over(mut self, line: Line) {
        let asker = self.asker.clone();
        let live = self.live.as_ref().is_some_and(|live| !live.gone);
        let listener = if live { self.listener() } else { None };
        if self.live.is_some() && listener.is_none() {
            self.rest();
        }
        let kept = self.kept.take().map(|mut kept| {
            if let Some(url) = kept.url {
                kept.state["_url"] = url.into();
            }
            kept.state
        });
        let known = listener.is_some() || kept.is_some() || !self.device.is_empty() || !self.media.is_empty() || self.armed.is_some();
        let session = known.then(|| {
            json!({
                "session": self.name,
                "socket": listener.as_ref().map(|(_, path)| path),
                "state": kept,
                "left_on": self.left_on,
                "device": self.device,
                "media": self.media,
                "dialog": self.armed.as_ref().map(|(accept, text)| json!({"action": if *accept { "accept" } else { "dismiss" }, "prompt_text": text})),
                "notes": self.notes,
                "network": self.network,
                "console": self.console,
                "crashed": self.live.as_ref().and_then(|live| live.crashed.as_ref()),
            })
        });
        Self::tell_to(&asker, Told::Over(line, session));
        if let Some((listener, path)) = listener {
            let client = self.taken(&listener);
            let _ = std::fs::remove_file(path);
            self.pass_on(); // another connection's call would open the session anew there, had it come before
            match client {
                Ok(client) => self.carry(client),
                Err(error) => {
                    say(&format!("a browser session was not taken over: {error}"));
                    self.close();
                }
            }
        }
        self.state.open.store(false, Ordering::Release);
        self.pass_on();
    }

    /// The calls that came before the session went over, for the Python server too, which has it now.  What its driver said meanwhile
    /// is left for `carry`.
    fn pass_on(&mut self) {
        self.opening.sessions.there(&self.name);
        self.waiting.extend(self.heard.try_iter());
        for order in std::mem::take(&mut self.waiting) {
            match order {
                Order::Run(asker, line, _) | Order::Hand(asker, line) => Self::tell_to(&asker, Told::Over(line, None)),
                other => self.waiting.push_back(other),
            }
        }
    }

    /// Where the Python server connects to take the browser over.
    fn listener(&self) -> Option<(UnixListener, std::path::PathBuf)> {
        let path = self.opening.folder.join(format!("{}.sock", self.name));
        let _ = std::fs::remove_file(&path);
        let listener = UnixListener::bind(&path).and_then(|listener| {
            std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;
            listener.set_nonblocking(true)?;
            Ok(listener)
        });
        listener.map_err(|error| say(&format!("a browser session could not be handed over live: {error}"))).ok().map(|listener| (listener, path))
    }

    /// The Python server's connection, once told of everything so far; what the driver says meanwhile is part of it.
    fn taken(&mut self, listener: &UnixListener) -> io::Result<UnixStream> {
        let until = Instant::now() + TAKEN_WITHIN;
        let mut client = loop {
            match listener.accept() {
                Ok((client, _)) => break client,
                Err(error) if error.kind() != io::ErrorKind::WouldBlock => return Err(error),
                Err(_) if Instant::now() >= until => return Err(io::ErrorKind::TimedOut.into()),
                Err(_) => {}
            }
            let _ = self.turn(Some(Instant::now() + Duration::from_millis(20)));
        };
        client.set_nonblocking(false)?;
        client.set_read_timeout(Some(GREETED_WITHIN))?;
        let live = self.live.as_ref().ok_or(io::ErrorKind::BrokenPipe)?;
        live.driver.greet(&mut client, &live.pages)?;
        client.set_read_timeout(None)?;
        Ok(client)
    }

    /// Between the driver and the client that took it over, until one of them ends.
    fn carry(&mut self, mut client: UnixStream) {
        let Some(mut live) = self.live.take() else { return };
        if let (Ok(mut from), Some(mut into)) = (client.try_clone(), live.driver.speaker()) {
            std::thread::spawn(move || passed(&mut from, &mut into));
        }
        self.opening.shown.gone(&self.name);
        loop {
            match self.waiting.pop_front().map_or_else(|| self.heard.recv(), Ok) {
                Ok(Order::Driver(number, message)) if number == live.driver.number => {
                    let _ = client.write_all(&framed(&message)); // a client gone is heard of by the driver, which ends
                }
                Ok(Order::DriverEnded(number)) if number == live.driver.number => break,
                Ok(Order::End) => self.left = true,
                Ok(_) => {}
                Err(_) => break,
            }
        }
        let _ = client.shutdown(Shutdown::Both);
        live.driver.end();
    }
}

impl Live {
    fn main(&self, page: &str) -> Option<&str> {
        self.driver.object(page)["mainFrame"]["guid"].as_str()
    }

    fn url(&self) -> Option<String> {
        self.driver.object(self.main(self.pages.first()?)?)["url"].as_str().map(str::to_owned)
    }
}

/// Every byte of `from` to `into`, read and written.  Not `io::copy`: between a socket and a pipe it splices, and a request spliced into
/// the driver's input was seen to lie there unread until the next one came.
fn passed(from: &mut impl Read, into: &mut impl Write) -> io::Result<()> {
    let mut bytes = vec![0; 64 << 10];
    loop {
        match from.read(&mut bytes)? {
            0 => return Ok(()),
            read => into.write_all(&bytes[..read])?,
        }
    }
}

pub fn reply(text: &str, images: &[Value]) -> Value {
    let content: Vec<Value> = std::iter::once(json!({"type": "text", "text": text})).chain(images.iter().cloned()).collect();
    json!({"content": content, "structuredContent": {"result": text}, "isError": false})
}

pub fn closed() -> Fault {
    Fault::Refused { late: false, text: "Target page, context or browser has been closed".to_owned() }
}

/// The driver's refusal in the words Playwright's Python client puts it (`_connection.parse_error`, `format_call_log`).
fn refused(answer: &Value, api: &str) -> Fault {
    let error = &answer["error"]["error"];
    let log: Vec<&str> = answer["log"].as_array().map(|log| log.iter().filter_map(Value::as_str).collect()).unwrap_or_default();
    let log = if log.iter().all(|line| line.trim().is_empty()) { String::new() } else { format!("\nCall log:\n{}\n", log.join("\n")) };
    Fault::Refused { late: error["name"] == "TimeoutError", text: format!("{api}: {}{log}", error["message"].as_str().unwrap_or("no further detail")) }
}
