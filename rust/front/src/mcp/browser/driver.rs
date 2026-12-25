//! Playwright's driver, one process per browser session: the messages it speaks (`playwright._impl._connection`) and the objects
//! it told of, kept as they are now so another client can take the session over where it stands (`Driver::replayed`).

use std::collections::{HashMap, HashSet};
use std::io::{self, BufReader, Read, Write};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::mpsc::Sender;
use std::time::{Duration, Instant};

use serde::Deserialize;
use serde_json::{json, Value};

use super::own::Order;
use crate::process::leading;

/// Largest message taken: a capture of a very long page, encoded.
const MESSAGE_MAX: usize = 1 << 30;
/// How long it has to end once told to.
const ENDING: Duration = Duration::from_secs(5);

#[derive(Debug, Clone, Deserialize)]
pub struct DriverStart {
    command: Vec<String>,
    env: HashMap<String, String>,
}

/// One message, its length first.
pub fn framed(message: &[u8]) -> Vec<u8> {
    let mut framed = Vec::with_capacity(message.len() + 4);
    framed.extend((message.len() as u32).to_le_bytes());
    framed.extend(message);
    framed
}

/// The next message; None at the end.
fn next(from: &mut impl Read) -> Option<Vec<u8>> {
    let mut length = [0; 4];
    from.read_exact(&mut length).ok()?;
    let length = u32::from_le_bytes(length) as usize;
    let mut message = Vec::new();
    (length <= MESSAGE_MAX && from.take(length as u64).read_to_end(&mut message).ok()? == length).then_some(message)
}

/// What the driver said of one of its objects.
#[derive(Debug)]
struct Object {
    kind: String,
    /// What it was made by, then whose it became.
    maker: String,
    parent: String,
    children: HashSet<String>,
    /// What it was made with, a frame's address and load states as they are now.
    initializer: Value,
    /// When it was told of: another client hears of them in that order.
    order: u64,
}

pub struct Driver {
    process: Child,
    into: Option<ChildStdin>,
    objects: HashMap<String, Object>,
    told: u64,
    asked: u64,
    /// Which of a session's drivers it is: a late message of an earlier one is told apart.
    pub number: u64,
}

impl Driver {
    pub fn started(start: &DriverStart, number: u64, orders: Sender<Order>) -> io::Result<Self> {
        let [program, arguments @ ..] = start.command.as_slice() else { return Err(io::ErrorKind::InvalidInput.into()) };
        let mut command = Command::new(program);
        command.args(arguments).envs(&start.env).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::inherit());
        let mut process = leading(&mut command).spawn()?;
        let into = process.stdin.take();
        if let Some(from) = process.stdout.take() {
            std::thread::spawn(move || read(from, number, &orders));
        }
        Ok(Self { process, into, objects: HashMap::new(), told: 0, asked: 0, number })
    }

    /// Asks `guid` for `method`; the number its answer carries.
    pub fn ask(&mut self, guid: &str, method: &str, params: &Value, api: &str) -> io::Result<u64> {
        self.asked += 1;
        let metadata = json!({"wallTime": 0, "apiName": api, "internal": api.is_empty()});
        let message = json!({"id": self.asked, "guid": guid, "method": method, "params": params, "metadata": metadata});
        self.send(&serde_json::to_vec(&message)?)?;
        Ok(self.asked)
    }

    fn send(&mut self, message: &[u8]) -> io::Result<()> {
        self.into.as_mut().ok_or(io::ErrorKind::BrokenPipe)?.write_all(&framed(message))
    }

    /// Keeps the objects current with what `event` says of them.
    pub fn heard(&mut self, guid: &str, method: &str, params: &Value) {
        let named = params["guid"].as_str().unwrap_or_default();
        match method {
            "__create__" => {
                self.told += 1;
                let kind = params["type"].as_str().unwrap_or_default().to_owned();
                let object = Object { kind, maker: guid.to_owned(), parent: guid.to_owned(), children: HashSet::new(), initializer: params["initializer"].clone(), order: self.told };
                self.objects.insert(named.to_owned(), object);
                self.adopt(guid, named);
            }
            "__adopt__" => {
                if let Some(before) = self.objects.get(named).map(|child| child.parent.clone()) {
                    self.objects.entry(before).and_modify(|parent| _ = parent.children.remove(named));
                    self.adopt(guid, named);
                }
            }
            "__dispose__" => self.forget(guid),
            "navigated" => self.change(guid, |frame| {
                frame["url"] = params["url"].clone();
                frame["name"] = params["name"].clone();
            }),
            "loadstate" => self.change(guid, |frame| {
                if let Some(states) = frame["loadStates"].as_array_mut() {
                    states.retain(|state| *state != params["remove"] && *state != params["add"]);
                    states.extend(params.get("add").filter(|state| state.is_string()).cloned());
                }
            }),
            _ => {}
        }
    }

    fn adopt(&mut self, parent: &str, child: &str) {
        if let Some(parent) = self.objects.get_mut(parent) {
            parent.children.insert(child.to_owned());
        }
        if let Some(child) = self.objects.get_mut(child) {
            child.parent = parent.to_owned();
        }
    }

    /// An object is gone with all it made.
    fn forget(&mut self, guid: &str) {
        let Some(object) = self.objects.remove(guid) else { return };
        if let Some(parent) = self.objects.get_mut(&object.parent) {
            parent.children.remove(guid);
        }
        let mut gone: Vec<String> = object.children.into_iter().collect();
        while let Some(object) = gone.pop().and_then(|guid| self.objects.remove(&guid)) {
            gone.extend(object.children);
        }
    }

    fn change(&mut self, guid: &str, with: impl FnOnce(&mut Value)) {
        if let Some(object) = self.objects.get_mut(guid) {
            with(&mut object.initializer);
        }
    }

    /// What object `guid` is now; null when it is not known.
    pub fn object(&self, guid: &str) -> &Value {
        self.objects.get(guid).map_or(&Value::Null, |object| &object.initializer)
    }

    /// The one object of a kind the driver makes one of.
    pub fn only(&self, kind: &str) -> Option<(&str, &Value)> {
        self.objects.iter().find(|(_, object)| object.kind == kind).map(|(guid, object)| (guid.as_str(), &object.initializer))
    }

    /// What a client just started hears of a session under way: every object, then which are whose, as the events that announced them
    /// did (`Browser._did_create_context`, `BrowserContext._on_page`, `Page._on_frame_attached`).
    fn replayed(&self, pages: &[String]) -> Vec<Value> {
        let mut known: Vec<(&String, &Object)> = self.objects.iter().collect();
        known.sort_by_key(|(_, object)| object.order);
        // One whose maker is gone is made by the root, which every client knows, and given to its owner once all are there.
        let maker = |object: &Object| if self.objects.contains_key(&object.maker) { object.maker.clone() } else { String::new() };
        let made = |(guid, object): &(&String, &Object)| {
            json!({"guid": maker(object), "method": "__create__", "params": {"type": object.kind, "initializer": object.initializer, "guid": guid}})
        };
        let mut said: Vec<Value> = known.iter().map(made).collect();
        let moved = known.iter().filter(|(_, object)| maker(object) != object.parent);
        said.extend(moved.map(|(guid, object)| json!({"guid": object.parent, "method": "__adopt__", "params": {"guid": guid}})));
        for (guid, object) in &known {
            let parent = &object.parent;
            match object.kind.as_str() {
                "BrowserContext" => said.push(json!({"guid": parent, "method": "context", "params": {"context": {"guid": guid}}})),
                "Page" if pages.contains(guid) => said.push(json!({"guid": parent, "method": "page", "params": {"page": {"guid": guid}}})),
                _ => {}
            }
        }
        for page in pages {
            let main = &self.object(page)["mainFrame"]["guid"];
            let attached = |(guid, object): &&(&String, &Object)| object.kind == "Frame" && *main != ***guid && self.page_of(guid) == Some(page);
            said.extend(known.iter().filter(attached).map(|(guid, _)| json!({"guid": page, "method": "frameAttached", "params": {"frame": {"guid": guid}}})));
        }
        said
    }

    /// The page a frame is in: the one whose main frame is at its top.
    fn page_of(&self, frame: &str) -> Option<&String> {
        let mut top = frame;
        for _ in 0..self.objects.len() {
            match self.object(top)["parentFrame"]["guid"].as_str() {
                Some(parent) => top = parent,
                None => break,
            }
        }
        self.objects.iter().find(|(_, object)| object.kind == "Page" && object.initializer["mainFrame"]["guid"] == *top).map(|(guid, _)| guid)
    }

    /// Tells the client at the other end of `client`, which has just said it is there, of everything so far, and has the driver's own
    /// words go to it from now on.
    pub fn greet(&self, client: &mut (impl Read + Write), pages: &[String]) -> io::Result<()> {
        let first = next(client).and_then(|raw| serde_json::from_slice::<Value>(&raw).ok()).filter(|first| first["method"] == "initialize");
        let first = first.ok_or_else(|| io::Error::other("the client that takes the browser over did not start as one"))?;
        let mut words = Vec::new();
        for said in self.replayed(pages) {
            words.extend(framed(&serde_json::to_vec(&said)?));
        }
        let playwright = self.only("Playwright").map(|(guid, _)| guid);
        words.extend(framed(&serde_json::to_vec(&json!({"id": first["id"], "result": {"playwright": {"guid": playwright}}}))?));
        client.write_all(&words)
    }

    /// What it is asked with, for the client that takes it over: it ends once that is dropped.
    pub fn speaker(&mut self) -> Option<ChildStdin> {
        self.into.take()
    }

    /// Ends it, its browser first: a driver closes what it started when nobody is left to ask.
    pub fn end(mut self) {
        self.into = None;
        let until = Instant::now() + ENDING;
        while Instant::now() < until {
            if !matches!(self.process.try_wait(), Ok(None)) {
                return;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        let _ = self.process.kill();
        let _ = self.process.wait();
    }
}

fn read(from: ChildStdout, number: u64, orders: &Sender<Order>) {
    let mut from = BufReader::new(from);
    while let Some(message) = next(&mut from) {
        if orders.send(Order::Driver(number, message)).is_err() {
            return;
        }
    }
    let _ = orders.send(Order::DriverEnded(number));
}

#[cfg(test)]
mod tests {
    use super::*;

    fn driver() -> Driver {
        let start = DriverStart { command: vec!["cat".to_owned()], env: HashMap::new() };
        let (orders, _) = std::sync::mpsc::channel();
        Driver::started(&start, 0, orders).unwrap()
    }

    fn made(driver: &mut Driver, parent: &str, kind: &str, guid: &str, initializer: Value) {
        driver.heard(parent, "__create__", &json!({"type": kind, "guid": guid, "initializer": initializer}));
    }

    #[test]
    fn another_client_hears_of_every_object_left_as_it_is_now() {
        let mut driver = driver();
        made(&mut driver, "", "Browser", "b", json!({}));
        made(&mut driver, "b", "BrowserContext", "c", json!({}));
        made(&mut driver, "c", "Frame", "f", json!({"url": "about:blank", "name": "", "loadStates": ["commit", "load"]}));
        made(&mut driver, "c", "Page", "p", json!({"mainFrame": {"guid": "f"}}));
        made(&mut driver, "p", "Frame", "g", json!({"parentFrame": {"guid": "f"}}));
        made(&mut driver, "c", "Request", "r", json!({}));
        made(&mut driver, "r", "Response", "s", json!({}));
        driver.heard("p", "__adopt__", &json!({"guid": "r"}));
        driver.heard("f", "navigated", &json!({"url": "https://a.example/", "name": "n"}));
        driver.heard("f", "loadstate", &json!({"remove": "load"}));
        driver.heard("f", "loadstate", &json!({"add": "domcontentloaded"}));
        let said = driver.replayed(&["p".to_owned()]);
        let words: Vec<String> = said.iter().map(|each| format!("{} {}", each["guid"].as_str().unwrap(), each["method"].as_str().unwrap())).collect();
        assert_eq!(words[..7].iter().filter(|word| word.ends_with("__create__")).count(), 7);
        assert_eq!(words[7..], ["p __adopt__", "b context", "c page", "p frameAttached"]);
        assert_eq!(said[2]["params"]["initializer"], json!({"url": "https://a.example/", "name": "n", "loadStates": ["commit", "domcontentloaded"]}));
        assert_eq!(said[5]["guid"], "c");
        driver.heard("p", "__dispose__", &json!({}));
        assert_eq!(driver.objects.len(), 3); // b, c, f: the page went with its frame, its request and that one's response
        driver.end();
    }
}
