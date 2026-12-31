//! The /v1 client a galaius UI reads through: one signed-in session, every question a type of its own (`Ask`, in `api`)
//! that names its path and its answer.

use std::any::Any;
use std::cell::{Cell, RefCell};
use std::fs;
use std::io;
use std::marker::PhantomData;
use std::path::PathBuf;
use std::rc::Rc;
use std::time::Duration;

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use chrono::{DateTime, Utc};
use serde::de::DeserializeOwned;
use serde::Serialize;
use sha2::{Digest, Sha256};

use crate::api::{Bootstrap, FirstPage, OldPage, StreamPage};
use crate::platform::{Call, Kept, Pending, Platform, Reply, Store};
use crate::read::Read;
use crate::shelf::{Shelf, Slot};
use crate::state::Snapshot;
use crate::tokens::Theme;
use crate::words::Language;

/// How long the server holds a stream read for news (s; it caps the hold at 25).
pub const HOLD_SECONDS: u32 = 25;
/// The longest a call waits for its answer: a held read answers within `HOLD_SECONDS`; past that the line is gone.
pub const CALL_LIMIT: Duration = Duration::from_secs(HOLD_SECONDS as u64 + 15);
/// The newest lines a conversation opens on, and the lines of each older page read as he scrolls up.
pub const FIRST_PAGE: u32 = 150;
/// The rows of one list page (the server's most).
pub const LIST_PAGE: u32 = 200;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Error {
    /// The session is over (or never was): sign in again.
    SignedOut,
    /// The server said no.
    Refused(Refusal),
    /// No answer (offline, timed out).
    Network(String),
    /// An answer this client cannot read.
    Unreadable(String),
}

/// The server's no: its status, the name it gives the reason (« machine_offline »; empty: none), and the sentence it wrote
/// for him, when it wrote one.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Refusal {
    pub status: u16,
    pub code: String,
    pub said: Option<String>,
}

impl From<u16> for Refusal {
    fn from(status: u16) -> Self {
        Self { status, ..Self::default() }
    }
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::SignedOut => f.write_str("signed out"),
            Self::Refused(Refusal { status, code, said }) => write!(f, "the server answered {status} {code} {}", said.as_deref().unwrap_or_default()),
            Self::Network(why) => write!(f, "no answer from the server ({why})"),
            Self::Unreadable(why) => write!(f, "an answer this window cannot read ({why})"),
        }
    }
}

impl std::error::Error for Error {}

impl Error {
    /// What the server answered instead: its status, its `code`, and its sentence for him (`said`, else `message`), each
    /// where the answer says it (at its top, or under `detail`).
    pub fn refusal(status: u16, body: &[u8]) -> Self {
        let answer: serde_json::Value = serde_json::from_slice(body).unwrap_or_default();
        let word = |names: &[&str]| {
            let found = [&answer, &answer["detail"]].into_iter().flat_map(|from| names.iter().map(move |name| &from[*name]));
            found.filter_map(|word| word.as_str()).find(|word| !word.trim().is_empty()).map(str::to_owned)
        };
        match status {
            401 => Self::SignedOut,
            status => Self::Refused(Refusal { status, code: word(&["code"]).unwrap_or_default(), said: word(&["said", "message"]) }),
        }
    }

    /// The status the server answered.
    pub fn status(&self) -> Option<u16> {
        match self {
            Self::Refused(refusal) => Some(refusal.status),
            Self::SignedOut => Some(401),
            Self::Network(_) | Self::Unreadable(_) => None,
        }
    }
}

/// A server address as written (`https://host`, `http://127.0.0.1:8817`), without its trailing slash.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Read)]
pub struct Server(String);

impl Server {
    pub fn as_str(&self) -> &str {
        &self.0
    }

    /// `scheme://host[:port]`: what the server checks a write's `Origin` against.
    pub fn origin(&self) -> &str {
        let after_scheme = self.0.find("://").map_or(0, |at| at + 3);
        self.0[after_scheme..].find('/').map_or(&self.0, |end| &self.0[..after_scheme + end])
    }

    /// The page at `place`: an address of its own, or one of this server's (`/x`, `#x`).
    pub fn page(&self, place: &str) -> String {
        match place.chars().next() {
            Some('/') => format!("{}{place}", self.origin()),
            Some('#') => format!("{}/{place}", self.0),
            _ => place.to_owned(),
        }
    }

    /// The host part, as a file name.
    pub fn file_name(&self) -> String {
        self.origin().split("://").nth(1).unwrap_or("server").replace([':', '/'], "_")
    }

    /// The server a computer opens when it was never signed in to one: the build's `GALAIUS_ADDRESS`, else the public one.
    pub fn built_in() -> Self {
        Self::from(option_env!("GALAIUS_ADDRESS").unwrap_or("https://galaius.ai"))
    }

    /// The server this computer signed in to (`galaius login`, its installer), else None.
    pub fn remembered() -> Option<Self> {
        let written = fs::read_to_string(config_dir()?.join("login-server")).ok()?;
        written.lines().next().map(Self::from).filter(|server| !server.0.is_empty())
    }
}

impl<T: AsRef<str>> From<T> for Server {
    fn from(address: T) -> Self {
        Self(address.as_ref().trim().trim_end_matches('/').to_owned())
    }
}

/// galaius's own settings folder (`~/.config/galaius` on Linux), shared with the CLI.
pub fn config_dir() -> Option<PathBuf> {
    Some(dirs::config_dir()?.join("galaius"))
}

/// A session of his on `server`: what every request carries back (`cookie`=`token`), and what its renewal needs.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Read)]
pub struct Session {
    pub server: Server,
    pub cookie: String,
    pub token: String,
    pub csrf_token: String,
    pub expires_at: DateTime<Utc>,
}

impl Session {
    /// The session of a page `server` served: its cookie stays with the browser, the rest comes with the first read.
    pub fn of_page(server: &Server) -> Self {
        Self { server: server.clone(), cookie: String::new(), token: String::new(), csrf_token: String::new(), expires_at: DateTime::<Utc>::MAX_UTC }
    }

    pub fn lives(&self) -> bool {
        self.expires_at > Utc::now()
    }

    /// Tells this session from every other without saying it; None: the browser holds it, and nothing here tells whose it is.
    pub fn mark(&self) -> Option<String> {
        (!self.token.is_empty()).then(|| URL_SAFE_NO_PAD.encode(&Sha256::digest(self.token.as_bytes())[..16]))
    }

    /// A new sign-in, kept for the next start. Whoever it is of, nothing the one before was shown stays.
    pub fn begin(&self, store: &impl Store, server: &Server) {
        Self::end(store, server);
        let _ = self.save(store, server);
    }

    /// The session gone, and what the window showed with it: the next person signing in sees none of it.
    pub fn end(store: &impl Store, server: &Server) {
        Self::forget(store, server);
        Snapshot::forget(store, server);
        Shelf::end(store, server);
    }
}

impl Kept for Session {
    const SUFFIX: &'static str = ".json";
}

/// `bytes` as the file at `path`, readable by its user alone, whole or not at all (written beside it, then renamed).
pub fn write_private(path: &std::path::Path, bytes: &[u8]) -> io::Result<()> {
    let folder = path.parent().ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "no folder"))?;
    fs::create_dir_all(folder)?;
    let staged = folder.join(format!(".{}.{}", path.file_name().and_then(|name| name.to_str()).unwrap_or("file"), std::process::id()));
    let mut options = fs::OpenOptions::new();
    options.write(true).create(true).truncate(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    let mut file = options.open(&staged)?;
    // A file made before (or by another program) is narrowed too: the mode above only applies at creation.
    #[cfg(unix)]
    file.set_permissions(std::os::unix::fs::PermissionsExt::from_mode(0o600))?;
    io::Write::write_all(&mut file, bytes)?;
    fs::rename(staged, path)
}

#[derive(Debug, Read)]
struct Renewal {
    csrf_token: String,
    session_expires_at: DateTime<Utc>,
}

/// What a write carries.
#[derive(Debug, Clone, PartialEq)]
pub enum Body {
    /// Posted.
    Json(serde_json::Value),
    /// Put: it takes the place of what was there.
    Put(serde_json::Value),
    /// Changed: only what it names.
    Patch(serde_json::Value),
    /// Taken away.
    Delete,
    /// A file's own bytes, put as they are.
    File(Vec<u8>),
    /// A sound (WAV), posted.
    Sound(Vec<u8>),
    /// Posted with nothing to say.
    Empty,
}

impl Body {
    /// Its method, its type, its bytes.
    fn sent(self) -> (&'static str, Option<&'static str>, Vec<u8>) {
        match self {
            Self::Json(value) => ("POST", Some("application/json"), bytes_of(&value)),
            Self::Put(value) => ("PUT", Some("application/json"), bytes_of(&value)),
            Self::Patch(value) => ("PATCH", Some("application/json"), bytes_of(&value)),
            Self::File(bytes) => ("PUT", Some("application/octet-stream"), bytes),
            Self::Sound(bytes) => ("POST", Some("audio/wav"), bytes),
            Self::Empty => ("POST", None, Vec::new()),
            Self::Delete => ("DELETE", None, Vec::new()),
        }
    }
}

fn bytes_of(value: &serde_json::Value) -> Vec<u8> {
    serde_json::to_vec(value).unwrap_or_default()
}

/// One question to the server: where it is asked, and the type of its answer. A read by default; one with a `body` is a
/// write.
pub trait Ask {
    type Answer: DeserializeOwned + Send + 'static;

    /// Its address under `/v1`.
    fn path(&self) -> String;

    fn body(&self) -> Option<Body> {
        None
    }

    /// What makes a write tried again the same write, never a second one.
    fn key(&self) -> Option<&str> {
        None
    }

    /// The version it changes: refused once there is a newer one.
    fn over(&self) -> Option<&str> {
        None
    }

    /// Whether its last answer is kept, for a screen to open on while it is asked again.
    fn keeps(&self) -> bool {
        false
    }

    /// Its answer read from the reply.
    fn read(reply: Reply) -> Result<Self::Answer, Error> {
        reply.json()
    }
}

/// An answer of any kind, as its own question reads it.
type Found = Box<dyn Any + Send>;

fn read<A: Ask>(reply: Reply) -> Result<Found, Error> {
    A::read(reply).map(|answer| Box::new(answer) as Found)
}

fn told<A: Ask>(found: Found) -> A::Answer {
    *found.downcast().expect("read by its own question")
}

/// A question whatever its kind: what sends it is written once, not once a kind (a page downloads it).
struct Asked {
    path: String,
    body: Option<Body>,
    key: Option<String>,
    over: Option<String>,
    keeps: bool,
    read: fn(Reply) -> Result<Found, Error>,
}

impl Asked {
    fn of<A: Ask>(ask: &A) -> Self {
        Self { path: ask.path(), body: ask.body(), key: ask.key().map(str::to_owned), over: ask.over().map(str::to_owned), keeps: ask.keeps(), read: read::<A> }
    }
}

/// What an answer is read as.
pub trait Answer: DeserializeOwned + Send + 'static {}

impl<A: DeserializeOwned + Send + 'static> Answer for A {}

/// An answer nobody reads.
pub type Done = serde::de::IgnoredAny;

/// A question that is its address, what it carries and the type of its answer: the ones a place asks (`Reads::get`,
/// `Reads::write`).
pub struct Plain<A> {
    path: String,
    body: Option<Body>,
    key: Option<String>,
    over: Option<String>,
    of: PhantomData<fn() -> A>,
}

impl<A> Plain<A> {
    pub fn read(path: String) -> Self {
        Self { path, body: None, key: None, over: None, of: PhantomData }
    }

    /// Posted, it is one write however often it is sent.
    pub fn write(path: String, body: Body) -> Self {
        let key = matches!(body, Body::Json(_) | Body::Empty).then(|| random(18));
        Self { path, body: Some(body), key, over: None, of: PhantomData }
    }

    /// The same on that version alone.
    pub fn over(self, version: &str) -> Self {
        Self { over: Some(version.to_owned()), ..self }
    }
}

impl<A: Answer> Ask for Plain<A> {
    type Answer = A;

    fn path(&self) -> String {
        self.path.clone()
    }

    fn body(&self) -> Option<Body> {
        self.body.clone()
    }

    fn key(&self) -> Option<&str> {
        self.key.as_deref()
    }

    fn over(&self) -> Option<&str> {
        self.over.as_deref()
    }

    fn keeps(&self) -> bool {
        self.body.is_none()
    }
}

/// An address made of `parts`, each as an address carries it.
pub fn address(parts: &[&str]) -> String {
    // A space there is never a plus.
    parts.iter().map(|part| format!("/{}", encode(part).replace('+', "%20"))).collect()
}

/// The /v1 client of one session, on the platform it is asked from.
#[derive(Clone)]
pub struct Client<P> {
    platform: P,
    /// Shared by every copy of the client: a successor one of them reads serves them all.
    session: Rc<RefCell<Session>>,
    /// What the server words its answers in.
    language: Rc<Cell<Language>>,
    /// His last answers, once it is known who he is.
    shelf: Rc<RefCell<Option<Shelf<P>>>>,
    /// It asks that shelf alone, never the server.
    kept_only: bool,
}

/// How long the kept session must still last for its reads to go before the server has said who he is: one about to be
/// renewed is renewed first.
const SURE: chrono::Duration = chrono::Duration::hours(1);

impl<P: Platform> Client<P> {
    /// The session kept from an earlier start, gone on with as `owner`'s before its server has confirmed it (`enter` then
    /// does): his screens' reads leave with the first of all, not after its answer.
    pub fn resume(platform: P, server: &Server, owner: &str, language: Language) -> Option<Self> {
        let session = platform.session(server).filter(|session| session.expires_at - Utc::now() > SURE)?;
        let client = Self::of(platform, session);
        client.language.set(language);
        client.is_of(owner);
        Some(client)
    }

    /// The same, answered by what is kept of his alone, at once: an answer never kept is an error.
    pub fn kept(&self) -> Self {
        Self { kept_only: true, ..self.clone() }
    }

    /// The session its server last answered (`Session::mark`).
    pub fn mark(&self) -> Option<String> {
        self.session.borrow().mark()
    }

    /// Whose account it is, as far as it is known.
    pub fn owner(&self) -> Option<String> {
        self.shelf.borrow().as_ref().map(|shelf| shelf.owner().to_owned())
    }

    /// Whose it is: his answers are kept from now on.
    fn is_of(&self, owner: &str) {
        let server = self.session.borrow().server.clone();
        let mut shelf = self.shelf.borrow_mut();
        if shelf.as_ref().is_none_or(|shelf| shelf.owner() != owner) {
            *shelf = Some(Shelf::of(self.platform.clone(), &server, owner));
        }
    }

    fn slot(&self, asked: &Asked) -> Option<Slot<P>> {
        if !asked.keeps {
            return None;
        }
        self.shelf.borrow().as_ref().map(|shelf| shelf.slot(&asked.path, self.language.get()))
    }

    /// Signed in: the session kept from an earlier start, else (or when `again`) a new one, and what the server says of its
    /// person.
    /// `resumed`: the client that already goes on with the kept one, confirmed here. `shown` hears « » once a sign-in is
    /// needed, then the page that asks him, where there is one.
    pub async fn enter(platform: P, server: Server, theme: Theme, again: bool, resumed: Option<Self>, shown: impl Fn(&str) + Send + 'static) -> Result<(Self, Bootstrap), Error> {
        let kept = platform.keeps_session();
        if again && kept {
            Session::end(&platform, &server);
        }
        let resumed = resumed.or_else(|| platform.session(&server).filter(|_| kept || !again).map(|session| Self::of(platform.clone(), session)));
        if let Some(client) = resumed {
            // The program that keeps the session may have renewed it since: the one before is never sent again.
            let held = client.session.borrow().token.clone();
            if let Some(next) = client.successor(&held).filter(|_| !kept) {
                client.session.replace(next);
            }
            match client.open().await {
                Err(Error::SignedOut) if kept => Session::end(&platform, &server),
                Err(Error::SignedOut) => {}
                opened => return opened.map(|bootstrap| (client, bootstrap)),
            }
        }
        shown("");
        let session = platform.sign_in(&server, theme, shown).await?;
        let client = Self::of(platform, session);
        let bootstrap = client.open().await?;
        Ok((client, bootstrap))
    }

    fn of(platform: P, session: Session) -> Self {
        Self { language: Rc::new(Cell::new(platform.language())), platform, session: Rc::new(RefCell::new(session)), shelf: Rc::default(), kept_only: false }
    }

    /// Who signed in, their session renewed when it ends within the hour.
    async fn open(&self) -> Result<Bootstrap, Error> {
        let bootstrap = self.sent(&Asked::of(&crate::api::Boot)).await.map(told::<crate::api::Boot>)?;
        {
            let mut session = self.session.borrow_mut();
            session.csrf_token.clone_from(&bootstrap.csrf_token);
            session.expires_at = bootstrap.session_expires_at;
        }
        if let Some(chosen) = bootstrap.account.locale.as_deref() {
            self.language.set(Language::of(chosen));
        }
        self.is_of(&bootstrap.account.account_id);
        if self.platform.keeps_session() && bootstrap.session_expires_at - Utc::now() < SURE {
            self.renew().await?;
        }
        Ok(bootstrap)
    }

    /// `ask`'s answer; asked now, whenever it is awaited.
    pub fn ask<A: Ask + 'static>(&self, ask: A) -> Pending<Result<A::Answer, Error>> {
        let answer = self.answer(Asked::of(&ask));
        Box::pin(async move { answer.await.map(told::<A>) })
    }

    /// Once the program that keeps the session has renewed it, the one before is never sent again: used past the server's
    /// grace, it ends the whole session.
    fn answer(&self, asked: Asked) -> Pending<Result<Found, Error>> {
        if self.kept_only {
            let held = self.slot(&asked).and_then(|slot| slot.held()).ok_or_else(|| Error::Unreadable("nothing is kept of it".into()));
            return Box::pin(std::future::ready(held.and_then(asked.read)));
        }
        let (client, held) = (self.clone(), self.session.borrow().token.clone());
        let renewed = !self.platform.keeps_session() && self.successor(&held).is_some();
        let sent = (!renewed).then(|| self.sent(&asked));
        Box::pin(async move {
            if let Some(sent) = sent {
                match sent.await {
                    Err(Error::SignedOut) => {}
                    answer => return answer,
                }
            }
            client.follow(&held).await?;
            client.sent(&asked).await
        })
    }

    /// The session kept in the place of the one of token `held`, renewed by the program that keeps it.
    fn successor(&self, held: &str) -> Option<Session> {
        self.platform.session(&self.session.borrow().server).filter(|kept| kept.token != held)
    }

    /// Goes on with the successor of the session of token `held`; signed out when there is none.
    async fn follow(&self, held: &str) -> Result<(), Error> {
        let kept = self.successor(held).ok_or(Error::SignedOut)?;
        // Another call may have followed it first.
        if self.session.borrow().token != kept.token {
            // Taken once the server has answered it: what a write proves itself with comes with that first read.
            let next = Self::of(self.platform.clone(), kept);
            next.open().await?;
            // Another account's: nothing of what this one shows is its own, so it ends here as a session that is over does.
            if self.owner().is_some_and(|owner| next.owner().as_deref() != Some(owner.as_str())) {
                return Err(Error::SignedOut);
            }
            self.session.replace(next.session.borrow().clone());
        }
        Ok(())
    }

    fn sent(&self, asked: &Asked) -> Pending<Result<Found, Error>> {
        let mut call = self.call(&asked.path, asked.body.clone(), asked.key.as_deref());
        call.headers.extend(asked.over.clone().map(|version| ("if-match", version)));
        let (slot, read) = (self.slot(asked), asked.read);
        call.headers.extend(slot.as_ref().and_then(Slot::version).map(|version| ("if-none-match", version)));
        self.platform.call(call, move |reply| {
            read(match slot {
                Some(slot) => slot.taken(reply)?,
                None => reply.taken()?,
            })
        })
    }

    fn call(&self, path: &str, body: Option<Body>, key: Option<&str>) -> Call {
        let session = self.session.borrow();
        let mut headers = vec![("accept", "application/json".to_owned()), ("accept-language", self.language.get().tag().to_owned()), ("cookie", format!("{}={}", session.cookie, session.token))];
        let write = body.map(Body::sent);
        if let Some((_, kind, _)) = &write {
            headers.extend([("x-csrf-token", session.csrf_token.clone()), ("origin", session.server.origin().to_owned())]);
            headers.extend(kind.map(|kind| ("content-type", kind.to_owned())));
        }
        headers.extend(key.map(|key| ("idempotency-key", key.to_owned())));
        Call { url: format!("{}/v1{path}", session.server.as_str()), headers, write: write.map(|(method, _, bytes)| (method, bytes)) }
    }

    /// A conversation's newest page, and the channel it is read on through. The by-id read finds a PC run only while its
    /// PC still lists it (or the server keeps a copy); an older one is read on its PC's own route, as the platform's page
    /// reads it (visual-critic 7595fe80: 8 of 17 older conversations opened empty on that 404).
    pub async fn first_page(self, workspace: String, run: String, machine: Option<String>) -> Result<StreamPage, Error> {
        match (self.ask(FirstPage { workspace: workspace.clone(), run: run.clone() }).await, machine) {
            (Err(error), Some(machine)) if error.status() == Some(404) => {
                let events = self.ask(OldPage { workspace, machine: machine.clone(), run }).await?;
                Ok(StreamPage { run_id: String::new(), machine_id: Some(machine), events })
            }
            (read, _) => read,
        }
    }

    /// Its session traded for a successor before it ends (`POST /v1/auth/session/renew`), kept for the next start.
    async fn renew(&self) -> Result<(), Error> {
        let (renewal, cookies) = self.platform.call(self.call("/auth/session/renew", Some(Body::Empty), None), |reply| reply.taken().and_then(|reply| Ok((reply.json::<Renewal>()?, reply.cookies)))).await?;
        let mut session = self.session.borrow_mut();
        if let Some(cookies) = cookies {
            let named = format!("{}=", session.cookie);
            session.token = cookies.iter().find_map(|cookie| cookie.strip_prefix(&named)).ok_or_else(|| Error::Unreadable("a renewal without its cookie".into()))?.to_owned();
        }
        (session.csrf_token, session.expires_at) = (renewal.csrf_token, renewal.session_expires_at);
        let _ = session.save(&self.platform, &session.server);
        Ok(())
    }
}

/// The bytes that plain base64 `text` says; None: it is not base64.
pub fn from_base64(text: &[u8]) -> Option<Vec<u8>> {
    base64::engine::general_purpose::STANDARD.decode(text).ok()
}

/// `bytes` random bytes as base64url: a sign-in's secrets, a message's idempotency key.
pub fn random(bytes: usize) -> String {
    let mut buffer = vec![0u8; bytes];
    getrandom::fill(&mut buffer).expect("the system's random source");
    URL_SAFE_NO_PAD.encode(buffer)
}

/// A random identifier in the shape servers call a UUID (version 4).
pub fn uuid() -> String {
    let mut bytes = [0u8; 16];
    getrandom::fill(&mut bytes).expect("the system's random source");
    (bytes[6], bytes[8]) = (bytes[6] & 0x0f | 0x40, bytes[8] & 0x3f | 0x80);
    let hex: String = bytes.iter().map(|byte| format!("{byte:02x}")).collect();
    [&hex[..8], &hex[8..12], &hex[12..16], &hex[16..20], &hex[20..]].join("-")
}

/// `value` as an address carries it.
pub fn encode(value: &str) -> String {
    form_urlencoded::byte_serialize(value.as_bytes()).collect()
}

/// `part` of an address as its name was written, before `encode`.
pub fn decode(part: &str) -> String {
    let whole = part.replace('+', "%2B").replace('&', "%26").replace('=', "%3D");
    form_urlencoded::parse(whole.as_bytes()).next().map(|(name, _)| name.into_owned()).unwrap_or_default()
}

/// What an address says of `name` (`#data?pc=x` of `pc`: `x`).
pub fn said_of(address: &str, name: &str) -> Option<String> {
    let (_, query) = address.split_once('?')?;
    form_urlencoded::parse(query.as_bytes()).find(|(said, _)| said == name).map(|(_, value)| value.into_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_server_says_its_origin_and_file_name() {
        let public = Server::from("https://galaius.example/plateform/");
        assert_eq!((public.as_str(), public.origin(), public.file_name().as_str()), ("https://galaius.example/plateform", "https://galaius.example", "galaius.example"));
        let local = Server::from("http://127.0.0.1:8817");
        assert_eq!(["/x?y", "#connectors/z", "https://example.com/a"].map(|place| public.page(place)), ["https://galaius.example/x?y", "https://galaius.example/plateform/#connectors/z", "https://example.com/a"]);
        assert_eq!((local.origin(), local.file_name().as_str()), ("http://127.0.0.1:8817", "127.0.0.1_8817"));
    }

    #[test]
    fn an_address_carries_what_it_is_given_and_says_it_back() {
        assert_eq!(address(&["workspaces", "a b", "x/y"]), "/workspaces/a%20b/x%2Fy");
        let page = format!("#chat?project={}&settings=1", encode("p&q"));
        assert_eq!((said_of(&page, "project").as_deref(), said_of(&page, "settings").as_deref(), said_of(&page, "team"), said_of("#chat", "project")), (Some("p&q"), Some("1"), None, None));
    }

    #[test]
    fn a_session_known_by_its_cookie_alone_reads_back_from_its_file_and_lives() {
        let session = Session { cookie: "name".into(), token: "word".into(), ..Session::of_page(&Server::from("https://galaius.example")) };
        let back: Session = serde_json::from_slice(&serde_json::to_vec(&session).unwrap()).unwrap();
        assert!(back.lives());
        assert_eq!(back, session);
    }

    /// A place whose session another program keeps, and the cookies sent from it: the server takes the tokens `new`, and
    /// `other` of another account.
    #[derive(Clone, Default)]
    struct Lodger(std::sync::Arc<std::sync::Mutex<(Option<Session>, Vec<String>)>>);

    impl crate::platform::Transport for Lodger {
        fn call<T: Send + 'static>(&self, call: Call, read: impl FnOnce(Reply) -> Result<T, Error> + Send + 'static) -> Pending<Result<T, Error>> {
            let cookie = call.headers.iter().find(|(name, _)| *name == "cookie").map(|(_, value)| value.clone()).unwrap_or_default();
            let (known, id) = (cookie == "name=new" || cookie == "name=other", if cookie == "name=other" { "b" } else { "a" });
            self.0.lock().unwrap().1.push(cookie);
            let body = format!(r#"{{"account":{{"account_id":"{id}","email":"a@example.com"}},"workspaces":[],"current_workspace_id":"w","csrf_token":"proof","session_expires_at":"2030-01-01T00:00:00Z"}}"#);
            let answer = read(Reply { status: if known { 200 } else { 401 }, body: if known { body.into_bytes() } else { Vec::new() }, cookies: None, version: None });
            Box::pin(std::future::ready(answer))
        }
    }

    /// The folder of the kept answers, which are this program's own.
    const ANSWERS: &str = ".kept/";

    impl Store for Lodger {
        fn read(&self, key: &str) -> Option<Vec<u8>> {
            if key.contains(ANSWERS) {
                return None;
            }
            serde_json::to_vec(self.0.lock().unwrap().0.as_ref()?).ok()
        }
        fn write(&self, key: &str, _: &[u8]) -> io::Result<()> {
            assert!(key.contains(ANSWERS), "the session is another program's to write");
            Ok(())
        }
        fn remove(&self, _: &str) {
            panic!("the session is another program's to forget");
        }
        fn clear(&self, folder: &str, _: Duration) {
            assert!(folder.contains(ANSWERS), "the session is another program's to forget");
        }
    }

    impl Platform for Lodger {
        fn server(&self) -> Server {
            Server::from("https://galaius.example")
        }
        fn setting(&self, _: &str) -> Option<String> {
            None
        }
        fn since_start(&self) -> Duration {
            Duration::ZERO
        }
        fn keeps_session(&self) -> bool {
            false
        }
        fn sign_in(&self, _: &Server, _: Theme, _: impl Fn(&str) + Send + 'static) -> Pending<Result<Session, Error>> {
            Box::pin(std::future::ready(Err(Error::SignedOut)))
        }
        fn open(&self, _: &str) {}
        fn hand(&self, _: &str, _: Vec<u8>) -> Result<(), Error> {
            Ok(())
        }
        fn language(&self) -> crate::words::Language {
            crate::words::Language::English
        }
    }

    #[test]
    fn a_session_renewed_by_the_program_that_keeps_it_is_followed_and_never_written_here() {
        use futures_util::FutureExt;
        let named = |token: &str| Session { cookie: "name".into(), token: token.into(), ..Session::of_page(&Server::from("https://galaius.example")) };
        let place = Lodger::default();
        let client = Client::of(place.clone(), named("old"));
        let ask = |client: &Client<Lodger>| client.ask(crate::api::Boot);
        // Nothing newer kept: it is over.
        place.0.lock().unwrap().0 = Some(named("old"));
        assert_eq!(ask(&client).now_or_never().unwrap().unwrap_err(), Error::SignedOut);
        // A successor: a call already sent with the old one still comes through, the next goes with the new one at once.
        let (first, second) = (ask(&client), ask(&client.clone()));
        place.0.lock().unwrap().0 = Some(named("new"));
        assert!(first.now_or_never().unwrap().is_ok() && second.now_or_never().unwrap().is_ok());
        assert_eq!((client.session.borrow().token.as_str(), client.session.borrow().csrf_token.as_str()), ("new", "proof"));
        place.0.lock().unwrap().1.clear();
        assert!(ask(&client).now_or_never().unwrap().is_ok());
        assert_eq!(place.0.lock().unwrap().1.len(), 1);
        // Renewed while this client asked nothing: the old one, which would end the session, is never sent.
        let idle = Client::of(place.clone(), named("old"));
        place.0.lock().unwrap().1.clear();
        assert!(ask(&idle).now_or_never().unwrap().is_ok());
        assert!(place.0.lock().unwrap().1.iter().all(|sent| sent == "name=new"));
        // Nor by a window that checks again who he is.
        let waited = Client::of(place.clone(), named("old"));
        place.0.lock().unwrap().1.clear();
        let entered = Client::enter(place.clone(), Server::from("https://galaius.example"), Theme::Dark, false, Some(waited), |_| panic!("nobody is asked to sign in"));
        assert!(entered.now_or_never().unwrap().is_ok() && place.0.lock().unwrap().1.iter().all(|sent| sent == "name=new"));
        // Another account signed in beside this window: its session answers nothing of what this one shows, and is not taken.
        let mine = Client::of(place.clone(), named("new"));
        assert!(mine.open().now_or_never().unwrap().is_ok());
        place.0.lock().unwrap().0 = Some(named("other"));
        assert_eq!(ask(&mine).now_or_never().unwrap().unwrap_err(), Error::SignedOut);
        assert_eq!((mine.owner().as_deref(), mine.mark()), (Some("a"), named("new").mark()));
        // Over for good: nothing of the kept session is forgotten here (`Lodger::remove` would panic).
        place.0.lock().unwrap().0 = Some(named("gone"));
        // The window hears that he must sign in as soon as the server refused it, before any page asks him.
        let (told, heard) = std::sync::mpsc::channel();
        assert!(Client::enter(place.clone(), Server::from("https://galaius.example"), Theme::Dark, false, None, move |page| drop(told.send(page.to_owned()))).now_or_never().unwrap().is_err());
        assert_eq!(heard.try_iter().collect::<Vec<_>>(), [""]);
    }
}
