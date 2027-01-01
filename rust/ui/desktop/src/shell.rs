//! The app's window: a native window holding the system's web view on the whole platform, its tray icon and its
//! notifications. The web view keeps its own copy between starts (session, the platform's files, its settings) in the
//! person's data folder, so a start draws from it at once. Only the platform's pages are shown in it; every other address
//! opens in the system browser, and the platform's Google sign-in is done there too (Google refuses web views): the app
//! then enters with the session that sign-in gave it. A session typed into the server's own card (a password account)
//! is kept the same way once the server's door has said it is his (`learn_held`).

use std::cell::RefCell;
use std::path::PathBuf;
use std::rc::Rc;
use std::time::{Duration, Instant};

use galaius_ui_core::client::{Error, Server, Session};
use galaius_ui_core::comeback::{Door, Waiting};
use galaius_ui_core::host::{Asked, Said as WindowSaid};
use galaius_ui_core::platform::{Here, Kept as _, Platform as _};
use galaius_ui_core::reach::{Answer, Fell};
use galaius_ui_core::platform::saved::{self, Choice};
#[cfg(target_os = "linux")]
use galaius_ui_core::platform::saved::Why;
use galaius_ui_core::signin;
use galaius_ui_core::tokens::{Theme, Tokens};
use tao::dpi::LogicalSize;
use tao::event::{Event, StartCause, WindowEvent};
use tao::event_loop::{ControlFlow, EventLoopBuilder, EventLoopProxy};
use tao::window::{Icon, Window, WindowBuilder};
use tray_icon::menu::{CheckMenuItem, Menu, MenuEvent, MenuItem, PredefinedMenuItem};
use tray_icon::{MouseButton, MouseButtonState, TrayIcon, TrayIconBuilder, TrayIconEvent};
use wry::http::{HeaderMap, HeaderValue};
#[cfg(target_os = "linux")]
use wry::DragDropEvent;
use wry::{NewWindowResponse, PageLoadEvent, PermissionKind, PermissionResponse, WebContext, WebView, WebViewBuilder};

#[cfg(target_os = "linux")]
use crate::dropped;
use crate::ended::{self, Ended, Next};
use crate::pc::{self, Line, Pc, State};
use crate::remembered::{data_folder, Remembered, Screens};
use crate::rules::{self, Act, Goes, Leaves, Refused, Said, Site};
use crate::pressed::{front, Pressed};
use crate::saving::{Begun, Line as Saved, Saving, State as Went, Then};
use crate::screens::{Heard, Opened};
use crate::stood::Stood;
use crate::words::{Language, Words as _};
use crate::{instance, pages, update};

/// The header the app enters with: the session its sign-in gave it. A page cannot put a header on a navigation, so no
/// page signs a web view in to someone else's account.
const ENTER_WITH: &str = "x-galaius-window-session";
const ICON: &[u8] = include_bytes!("../../window/brand/icon.svg");
const ICON_SIDE: u32 = 128;
/// Where the page waits behind the Rust screens: on no conversation.
const HOME: &str = "home";
/// How often the session the hidden web page renews is looked at while the Rust window lives on it: well within the time
/// the server still takes the one before.
const SESSION_LOOK: Duration = Duration::from_secs(60);
/// How long the server may take to answer a press that leaves for the browser: past it, he presses again.
const LEAVES_WITHIN: Duration = Duration::from_secs(60);
/// How long the web page's window has to be drawn before the Rust screens' one closes behind it.
const TAKEN_OVER: Duration = Duration::from_millis(250);

/// How often the page is told how much of a file came.
#[cfg(target_os = "linux")]
const COMES: Duration = Duration::from_millis(200);

/// What the window's loop is told, from the web view, the tray, the sign-in and the server's first answer.
#[derive(Debug)]
enum Told {
    /// Another start, the tray or a notification asks for the window; with the place to open, if any.
    Open(Option<String>),
    Page(Said),
    /// The platform's Google sign-in was pressed.
    Google,
    SignInPage(String),
    SignedIn(Session),
    SignInFailed(u64, String),
    /// The page's own process ended, as the web view says why.
    Ended(String),
    /// The page is stuck over words he typed that it does not keep: he is asked whether it starts again.
    Stuck,
    /// What he answered: true, the page again.
    Again(bool),
    /// The web view's every process ended (WebView2's own browser): nothing is drawn in this window any more.
    #[cfg(windows)]
    Gone,
    /// The server did not answer the start's question.
    Unreached,
    /// The web view ended on the entry address itself: this server has no door for the app.
    NoDoor,
    /// A file he saves began, or ended: the page draws its line.
    Saving,
    /// More of one came: that line alone.
    Comes,
    /// He is asked where that file goes.
    Where(u64),
    /// The place he gave it (None: he closed the choice).
    Placed(u64, Option<PathBuf>),
    /// He was asked whether he wants that: None, he does not.
    Sure(Option<Wanted>),
    /// The folder his files go to, as he chose it.
    Folder(Option<PathBuf>),
    /// The page drew no line of the file that ended.
    Undrawn(Saved),
    /// What the page is told of files held over the window or let go on it (`dropped`): a script.
    Files(String),
    /// The page asked for the app's own installer: the computer's Galaius program is asked to set it up instead.
    Update,
    /// Whether that program set the later version up.
    Updated(bool),
    /// The build the server runs now.
    Build(String),
    /// What the server's door said of a session the app did not sign in to: its token and its cookie's name when it
    /// is his (`learn_held`), none otherwise.
    Held(Option<(String, String)>),
    /// A page is being drawn in the web view: what the one before asked for is over.
    Turned,
    /// A service's answer came to the port that press was given.
    Answered(String, Answer),
    /// The web view was asked for an address of the browser's.
    Leaves(String),
    /// He was asked whether it opens: the address, the page's name for its asking, his answer.
    SureLeaves(String, Option<String>, bool),
    /// Whether the browser opened; the name the page gave its asking, if it did ask.
    Left(Option<String>, bool),
    /// Whether the system showed the notification the page named so.
    Notified(String, bool),
    /// Whether the server still takes the session kept (None: it did not answer).
    Stands(Option<bool>),
    /// The screens he chose in the tray's menu.
    Choose(Screens),
    /// This computer's connection, as it is now (None: it has none).
    Pc(Option<Pc>),
    /// A line of the computer's part of the tray's menu.
    Pressed(Line),
    /// From the Rust screens' window of that round.
    Window(u64, Heard),
    Quit,
}

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
enum Showing {
    /// Asked, nothing drawn yet.
    Loading,
    Platform,
    /// The server's own sign-in card.
    Gate,
    /// The app's card, waiting for the browser.
    SigningIn,
    NoAnswer,
}

/// What he pressed for on the page's lines and settings of saved files.
#[derive(Debug, Clone, Copy)]
enum Wanted {
    File(u64, Act),
    Folder,
    Ask(bool),
}

struct App {
    server: Server,
    /// The server's origin: the one whose pages are drawn here.
    origin: String,
    theme: Theme,
    /// The language of the app's own words: the platform's, as its last page said it.
    language: Language,
    /// The computer's Galaius program was asked for a later version in this start: once, whatever a page asks again.
    updating: bool,
    /// The word the later version kept is opened with, once this one has ended.
    next: Option<String>,
    /// The server's build changed since the last start: the platform's page drops what it kept once it is drawn (a
    /// page still loading has nothing to ask it of).
    stale: bool,
    showing: Showing,
    /// The platform was drawn in this start: a sign-in card after that is his own sign-out, and opens no browser.
    was_in: bool,
    /// He asked for the server's card (a password account): the browser is not opened over it.
    by_password: bool,
    sign_in: u64,
    sign_in_page: Option<String>,
    /// The session the next start enters with, as kept on disk: the one file the Rust screens read too. Its cookie's name
    /// is told at the app's sign-in, or by the server's door for a session typed into its card (`learn_held`). None: no
    /// session is read out of the web view.
    kept: Option<Session>,
    /// The door is being asked about a session the app did not sign in to: one ask at a time.
    learning: bool,
    place: Option<String>,
    /// The screens he chose, and their window while it is open (None: closed, or the web page is chosen).
    screens: Screens,
    opened: Option<Opened>,
    /// Where he has the app on his screen.
    stood: Stood,
    /// This computer's connection, which the tray icon shows.
    pc: Option<Pc>,
    /// Numbers those windows.
    round: u64,
    /// They could not be shown in this start: the web page is, until he chooses them again.
    failed: bool,
    /// That is still to be said to him, on the platform's page.
    unsaid: bool,
    /// They open once he is signed in.
    once_in: bool,
    /// Their open window waits for him to be signed in.
    waiting: bool,
    /// The place they were opened on from the web page: not having it leaves them where they are.
    offered: Option<String>,
    /// The port the page's last press waits at for a service's answer, by that press's name: one at a time.
    port: Option<(String, Waiting)>,
    /// When the program started, until its first platform page is drawn (said once on stderr).
    started: Option<std::time::Instant>,
    /// The files he saves, as the web view's own handlers fill them.
    saving: Rc<RefCell<Saving>>,
    /// His presses, as the system says them.
    pressed: Pressed,
    /// The sites he said no to when asked whether one opens in his browser.
    refused: Refused,
    /// The files he is still to be asked about.
    to_ask: std::collections::VecDeque<u64>,
    /// When the page's own process ended lately.
    ended: Ended,
    /// A box of the page holds words he typed that the page does not keep, as the page last said: a page that answers
    /// nothing more is not ended over them.
    writing: Rc<std::cell::Cell<bool>>,
    /// He is being asked whether a page stuck over such words starts again: one question at a time.
    asking: Rc<std::cell::Cell<bool>>,
    /// When this start began.
    #[cfg(windows)]
    began: std::time::Instant,
    proxy: EventLoopProxy<Told>,
}

/// The session of `server` kept between starts, readable by its user alone: the one every galaius window of this computer
/// reads. The web view's own copy drops it when the app ends (the server's cookie lasts « this browser session »), and
/// each renewal changes it: the app writes down the one the web view holds and enters with it at the next start.
fn kept_session(server: &Server) -> Option<Session> {
    // An earlier version kept it in a file of the app's own (its token, then its cookie's name): moved, once.
    if let Some(before) = data_folder().map(|folder| folder.join(format!("session-{}", server.file_name()))) {
        if let Ok(written) = std::fs::read_to_string(&before) {
            let mut lines = written.lines().map(str::trim).filter(|line| !line.is_empty());
            let moved = lines.next().zip(lines.next()).map(|(token, cookie)| session(server, token, cookie).save(&Here::default(), server));
            if !matches!(moved, Some(Err(_))) {
                let _ = std::fs::remove_file(before);
            }
        }
    }
    Here::default().session(server)
}

/// Whether the server still takes `kept`; None: it did not answer.
fn stands(kept: &Session) -> Option<bool> {
    let agent: ureq::Agent = ureq::Agent::config_builder().timeout_global(Some(Duration::from_secs(6))).http_status_as_error(false).build().into();
    let answer = agent.get(&format!("{}/v1/bootstrap", kept.server.as_str())).header("cookie", format!("{}={}", kept.cookie, kept.token)).call().ok()?;
    Some(answer.status().as_u16() != 401)
}

/// A session known by its cookie alone: the server says the rest at its first read.
fn session(server: &Server, token: &str, cookie: &str) -> Session {
    Session { cookie: cookie.to_owned(), token: token.to_owned(), ..Session::of_page(server) }
}

/// Where the app keeps the place of `server`'s platform he was last on: the next start opens there.
fn kept_place(server: &Server) -> Option<PathBuf> {
    Some(data_folder()?.join(format!("place-{}", server.file_name())))
}

/// A cookie the web view holds: its name, the host or domain it was set for, its value, and whether it is hidden from
/// page scripts (as the server's session is).
type Held = (String, Option<String>, String, bool);

/// The cookies the web view would send to `page`.
/// On Linux they are read from the web view itself, which names a cookie set for a whole domain with its leading dot.
#[cfg(target_os = "linux")]
fn held_cookies(view: &WebView, page: &str) -> Vec<Held> {
    use webkit2gtk::{CookieManagerExt, WebViewExt, WebsiteDataManagerExt};
    use wry::WebViewExtUnix;
    let Some(manager) = view.webview().website_data_manager().and_then(|manager| manager.cookie_manager()) else { return Vec::new() };
    let (said, heard) = std::sync::mpsc::channel();
    manager.cookies(page, gtk::gio::Cancellable::NONE, move |cookies| {
        let found: Vec<_> = cookies
            .unwrap_or_default()
            .into_iter()
            .map(|mut cookie| {
                let text = |value: Option<gtk::glib::GString>| value.map(|value| value.to_string());
                (text(cookie.name()).unwrap_or_default(), text(cookie.domain()), text(cookie.value()).unwrap_or_default(), cookie.is_http_only())
            })
            .collect();
        let _ = said.send(found);
    });
    // The answer comes through the window's own loop: it is turned until then, never longer than two seconds.
    let until = std::time::Instant::now() + Duration::from_secs(2);
    while std::time::Instant::now() < until {
        if let Ok(found) = heard.try_recv() {
            return found;
        }
        gtk::main_iteration_do(false);
    }
    Vec::new()
}

/// Elsewhere the library's own list is all there is: it drops a domain's leading dot, so a cookie set for the whole
/// domain of the server's very host is not told apart there.
#[cfg(not(target_os = "linux"))]
fn held_cookies(view: &WebView, page: &str) -> Vec<Held> {
    view.cookies_for_url(page)
        .map(|cookies| {
            cookies
                .iter()
                .map(|cookie| (cookie.name().to_owned(), cookie.domain().map(str::to_owned), cookie.value().to_owned(), cookie.http_only() == Some(true)))
                .collect()
        })
        .unwrap_or_default()
}

/// The mark as straight RGBA, for the window and the tray, there with this computer's `state` over it. None if the
/// picture does not draw.
fn icon_pixels(state: Option<State>) -> Option<Vec<u8>> {
    use resvg::{tiny_skia, usvg};
    let mut pixmap = tiny_skia::Pixmap::new(ICON_SIDE, ICON_SIDE)?;
    let over = state.map(State::over);
    for picture in std::iter::once(ICON).chain(over.as_ref().map(String::as_bytes)) {
        let tree = usvg::Tree::from_data(picture, &usvg::Options::default()).ok()?;
        let scale = ICON_SIDE as f32 / tree.size().width();
        resvg::render(&tree, tiny_skia::Transform::from_scale(scale, scale), &mut pixmap.as_mut());
    }
    Some(
        pixmap
            .pixels()
            .iter()
            .flat_map(|pixel| {
                let straight = pixel.demultiply();
                [straight.red(), straight.green(), straight.blue(), straight.alpha()]
            })
            .collect(),
    )
}

/// What a platform page runs once when the server's build changed: its worker and the files that worker kept go, then
/// the page is asked again.
const FRESH: &str = r#"(async()=>{
try{for(const kept of await navigator.serviceWorker.getRegistrations())await kept.unregister()}catch{}
try{for(const name of await caches.keys())await caches.delete(name)}catch{}
location.reload();
})()"#;

/// What every page of the web view starts with: the app's name for the platform (`window.galaiusDesktop`: its version,
/// `pc`, which of his computers this is and how its connection stands (`Pc::said`; undefined until the app said it, the event `galaius:pc` at each
/// change), `startPc`, which starts that connection again,
/// `notify` for what the platform would otherwise push (`front`: shown over its own window too; answered with whether the system showed it), `port`, where a service's sign-in comes back to, `browse`, which opens another site's page in the system browser for his last press, however long the server took to give its address (answered `opened`, `failed`, or `unheard` when no press of his stands for it; its second word, a function, is called when he is asked first whether it opens, so that the page waits for his answer and not for a time), and `saving`, the files he saves: `draw` takes their lines, the rest carries his press on one, which the app takes for his only on the system's word: `Pressed`), and the page's own word once it is drawn (with its theme
/// and the language it drew in, which the platform writes on the page; said again when either changes). A platform
/// page also reloads on F5 / Ctrl+R (the web view has no key of its own for it), and says each place it moves to
/// (by a link, by the platform's own history calls, by going back). It also says whether a box he typed in (a text
/// area, an editable part) holds words the page does not keep: words found nowhere in the page's own storage a second
/// after his last key, looked at again after each of his presses. A page that answers nothing more is not ended over them.
/// `key`: this start's word, held inside the script alone (the page it runs in, never a frame): the app takes a
/// platform page's message only with it (`rules::said`). One press waits at a port at a time: another tells the one before it is replaced.
fn first_script(key: &str) -> String {
    format!(
        r#"(()=>{{
if(window.top!==window)return;
const key={key};
const {{stringify}}=JSON,door=window.webkit?.messageHandlers?.ipc??window.chrome?.webview??window.ipc,send=door.postMessage.bind(door);
const post=message=>{{try{{send(stringify({{__proto__:null,...message,key}}))}}catch{{}}}};
const load=Array.from(crypto.getRandomValues(new Uint8Array(16)),byte=>byte.toString(16).padStart(2,"0")).join("");
let press=null,presses=0;
addEventListener("galaius:press",event=>{{const said=event.detail;if(!press||!said||said.ask!==press.ask)return;if("at" in said)press.opened(said.at);else{{const {{answered}}=press;press=null;answered(said.answer)}}}});
const port=answered=>new Promise(opened=>{{if(press){{const before=press;press=null;before.answered({{state:"",error:"replaced"}});before.opened(null)}}const ask=load+"-"+(++presses);press={{ask,answered,opened:at=>opened(at&&Object.freeze({{port:at.port,back:at.back,shut:()=>{{if(press&&press.ask===ask)press=null;post({{kind:"shut",ask}})}}}}))}};post({{kind:"port",ask}})}});
const shown=new Map();
addEventListener("galaius:shown",event=>{{const said=event.detail,done=said&&shown.get(said.ask);if(done){{shown.delete(said.ask);done(said.shown===true)}}}});
const notify=(title,body,link,front)=>{{const said={{kind:"notify",title:String(title??""),body:String(body??""),link:link?String(link):null}};if(!front)return void post(said);return new Promise(done=>{{const ask=load+"-"+(++presses);shown.set(ask,done);post({{...said,ask}})}})}};
const leaving=new Map();
addEventListener("galaius:browser",event=>{{const said=event.detail,one=said&&leaving.get(said.ask);if(!one)return;if(said.said==="asking"){{try{{one.asked?.()}}catch{{}}return}}leaving.delete(said.ask);one.done(said.said)}});
const browse=(url,asked)=>new Promise(done=>{{const ask=load+"-"+(++presses);leaving.set(ask,{{done,asked:typeof asked==="function"?asked:null}});post({{kind:"browse",url:String(url),ask}})}});
let draws=null;
addEventListener("galaius:saving",event=>{{if(draws&&event.detail){{event.preventDefault();draws(event.detail)}}}});
const saving=Object.freeze({{draw:drawn=>{{draws=drawn;post({{kind:"saving"}})}},press:(id,act)=>post({{kind:"file",id,act}}),folder:()=>post({{kind:"folder"}}),ask:on=>post({{kind:"ask",on:on===true}})}});
let here;
addEventListener("galaius:pc",event=>{{const said=event.detail;here=said?Object.freeze({{id:String(said.id),state:String(said.state)}}):null}},true);
const startPc=()=>post({{kind:"startpc"}});
Object.defineProperty(window,"galaiusDesktop",{{value:Object.freeze({{version:{version},notify,port,browse,saving,startPc,get pc(){{return here}}}})}});
if(location.protocol==="about:")return;
addEventListener("keydown",event=>{{if(event.key==="F5"||((event.ctrlKey||event.metaKey)&&!event.altKey&&!event.shiftKey&&event.key.toLowerCase()==="r")){{event.preventDefault();location.reload()}}}},true);
let place=location.hash;
const moved=()=>{{if(location.hash!==place){{place=location.hash;post({{kind:"place",place}})}}}};
for(const name of["pushState","replaceState"]){{const own=history[name];history[name]=function(...said){{const done=own.apply(this,said);moved();return done}}}}
addEventListener("hashchange",moved);addEventListener("popstate",moved);
const boxes=new Set();let writing=false,looks=0;
const kept=text=>{{try{{const inside=stringify(text).slice(1,-1);for(const store of[localStorage,sessionStorage])for(let at=0;at<store.length;at++){{const held=store.getItem(store.key(at))??"";if(held.includes(text)||held.includes(inside))return true}}}}catch{{}}return false}};
const look=()=>{{let now=false;for(const box of boxes){{const text=box.isConnected?String(box.value??box.textContent??"").trim():"";if(!text)boxes.delete(box);else if(!kept(text))now=true}}if(now!==writing){{writing=now;post({{kind:"writing",on:now}})}}if(now)soon(5000)}};
const soon=after=>{{clearTimeout(looks);looks=setTimeout(look,after)}};
addEventListener("input",event=>{{const box=event.target;if(event.isTrusted&&box instanceof HTMLElement&&(box instanceof HTMLTextAreaElement||box.isContentEditable)){{boxes.add(box);soon(1000)}}}},true);
for(const name of["click","keyup","focusout"])addEventListener(name,()=>{{if(boxes.size)soon(1000)}},true);
new PerformanceObserver(asked=>{{if(asked.getEntries().some(entry=>entry.name.endsWith("/auth/session/renew")))post({{kind:"renewed"}})}}).observe({{type:"resource"}});
const tell=()=>{{
  const gate=Boolean(document.querySelector('a[href*="/auth/google/start"],form[action$="/auth/password"]'));
  if(!gate&&!document.querySelector('link[rel="manifest"]'))return;
  post({{kind:"page",gate,theme:document.documentElement.dataset.theme==="dark"?"dark":"light",lang:String(document.documentElement.lang||navigator.language||"")}});
}};
if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",tell,{{once:true}});else tell();
new MutationObserver(()=>{{if(document.querySelector('link[rel="manifest"]')&&!document.querySelector('a[href*="/auth/google/start"],form[action$="/auth/password"]'))tell()}}).observe(document.documentElement,{{attributes:true,attributeFilter:["lang","data-theme"]}});
}})();"#,
        version = serde_json::Value::from(update::VERSION),
        key = serde_json::Value::from(key)
    )
}

/// What a service answered, as the page is told it: its fields, each as it came.
fn answered(Answer { state, gave }: Answer) -> serde_json::Value {
    match gave {
        Ok((code, iss)) => serde_json::json!({ "answer": { "state": state, "code": code, "iss": iss } }),
        Err(why) => serde_json::json!({ "answer": { "state": state, "error": if why == Fell::Denied { "denied" } else { "failed" } } }),
    }
}

/// The question about an address of `site` that leaves: the app's own words around a host, and nothing of a mail address.
fn sure_leaves(site: &Site, words: Language) -> String {
    match site {
        Site::Host(host) => words.sure_leaves().replace("{name}", host),
        Site::Mail => words.sure_mail().to_owned(),
    }
}

/// Tells the page's press `ask` what `said` holds: data alone, whatever a service wrote in it, and nothing to another page.
fn press_script(ask: &str, mut said: serde_json::Value) -> String {
    said["ask"] = ask.into();
    format!("window.dispatchEvent(new CustomEvent(\"galaius:press\",{{detail:{said}}}))")
}

/// Why a sign-in ended badly, in his words.
fn sign_in_words(error: &Error, language: Language) -> String {
    match error {
        Error::Network(_) => language.no_browser(),
        Error::SignedOut | Error::Refused(_) => language.refused(),
        Error::Unreadable(_) => language.unreadable(),
    }
    .to_owned()
}

impl App {
    fn enter_address(&self) -> String {
        format!("{}/v1/auth/window/enter", self.server.as_str())
    }

    /// Asks the server for the platform, entering with the kept session when there is one.
    fn enter(&mut self, view: &WebView) {
        self.showing = Showing::Loading;
        let mut headers = HeaderMap::new();
        if let Some(token) = self.kept.as_ref().and_then(|kept| HeaderValue::from_str(&kept.token).ok()) {
            headers.insert(ENTER_WITH, token);
        }
        if let Err(error) = view.load_url_with_headers(&self.enter_address(), headers) {
            eprintln!("galaius-desktop: the web view did not take the address ({error})");
        }
        // The server asked beside the web view: with no answer and nothing kept to draw, the app says so itself.
        let (server, proxy) = (self.server.clone(), self.proxy.clone());
        std::thread::spawn(move || {
            let agent: ureq::Agent = ureq::Agent::config_builder().timeout_global(Some(Duration::from_secs(6))).build().into();
            if agent.get(&format!("{}/health", server.as_str())).call().is_err() {
                // The kept copy, when there is one, draws within this time.
                std::thread::sleep(Duration::from_secs(3));
                let _ = proxy.send_event(Told::Unreached);
                return;
            }
            // The build it runs now: a start after the server changed drops what the web view kept of the old one.
            let version = agent
                .get(&format!("{}/v1/version", server.as_str()))
                .call()
                .ok()
                .and_then(|mut answer| answer.body_mut().read_json::<serde_json::Value>().ok());
            if let Some(build) = version.as_ref().and_then(|version| version.get("build_id")).and_then(|build| build.as_str()) {
                let _ = proxy.send_event(Told::Build(build.to_owned()));
            }
        });
    }

    /// `kept` is the session the next start enters with (None: none, and nothing of what it showed), written only when
    /// it changed.
    fn keep(&mut self, kept: Option<Session>) {
        if kept == self.kept {
            return;
        }
        match &kept {
            Some(kept) => drop(kept.save(&Here::default(), &self.server)),
            None => Session::end(&Here::default(), &self.server),
        }
        self.kept = kept;
    }

    /// The address of the platform page drawn, when it is the server's own: the only page whose cookies are looked at.
    fn platform_page(&self, view: &WebView) -> Option<String> {
        (self.showing == Showing::Platform).then(|| view.url().ok()).flatten().filter(|url| rules::origin(url).as_deref() == Some(self.origin.as_str()))
    }

    /// Keeps the session the web view holds now (a renewal changed it since the last look). Read only once a session
    /// is kept and its cookie's name known (the app's own sign-in, or the door's word: `learn_held`), for the platform
    /// page drawn at the server's own address, under that one name (`rules::held_session`): no other site's cookie,
    /// whatever its name, becomes his session.
    fn keep_held(&mut self, view: &WebView) {
        let Some(Session { cookie: named, token, .. }) = self.kept.clone() else { return };
        let Some(page) = self.platform_page(view) else { return };
        let cookies = held_cookies(view, &page);
        let held = rules::held_session(&self.origin, &named, cookies.iter().map(|(name, domain, value, _)| (name.as_str(), domain.as_deref(), value.as_str())))
            .filter(|held| *held != token)
            .map(|held| session(&self.server, held, &named));
        if held.is_some() {
            self.keep(held);
        }
    }

    /// The platform is drawn with a session the app did not sign in to: he typed his password into the server's own
    /// card, and the web view holds that session under a name the app was never told (it would be gone at the next
    /// start: the server's cookie lasts « this browser session »). The program itself shows the server's door, as a
    /// start does, each cookie that may be it (`rules::may_be_session`: the server's very host, hidden from scripts);
    /// the one the door sends back under the very name the web view holds it (`rules::door_took`) is his session, kept
    /// from then on as a browser sign-in's is. Off the window's thread; the door's word comes back as `Told::Held`.
    fn learn_held(&mut self, view: &WebView) {
        if self.learning || self.kept.is_some() {
            return;
        }
        let Some(page) = self.platform_page(view) else { return };
        let cookies = held_cookies(view, &page);
        let asked: Vec<(String, String)> = rules::may_be_session(
            &self.origin,
            cookies.iter().map(|(name, domain, value, hidden)| (name.as_str(), domain.as_deref(), value.as_str(), *hidden)),
        )
        .into_iter()
        .map(|(name, value)| (name.to_owned(), value.to_owned()))
        .collect();
        if asked.is_empty() {
            return;
        }
        self.learning = true;
        let (door, proxy) = (self.enter_address(), self.proxy.clone());
        std::thread::spawn(move || {
            // The door answers with a redirect: read as it is, never followed.
            let agent: ureq::Agent =
                ureq::Agent::config_builder().timeout_global(Some(Duration::from_secs(6))).max_redirects(0).http_status_as_error(false).build().into();
            let his = asked.into_iter().find(|(name, value)| {
                agent
                    .get(&door)
                    .header(ENTER_WITH, value.as_str())
                    .call()
                    .is_ok_and(|answer| rules::door_took(name, value, answer.headers().get_all("set-cookie").iter().filter_map(|sent| sent.to_str().ok())))
            });
            let _ = proxy.send_event(Told::Held(his.map(|(name, value)| (value, name))));
        });
    }

    /// The browser signs him in; the app's card waits for it.
    fn sign_in(&mut self) {
        self.sign_in += 1;
        self.sign_in_page = None;
        let (server, theme, language, proxy, round) = (self.server.clone(), self.theme, self.language, self.proxy.clone(), self.sign_in);
        std::thread::spawn(move || {
            let opener = {
                let proxy = proxy.clone();
                // The page is told which app asks (its version), and drawn in the app's language.
                move |url: &str| {
                    let url = format!("{}&version={}", url.replace("&lang=fr", &format!("&lang={}", language.tag())), update::VERSION.replace('+', "%2B"));
                    let _ = proxy.send_event(Told::SignInPage(url.clone()));
                    signin::open_browser(&url)
                }
            };
            let _ = match signin::sign_in(&server, theme, opener) {
                Ok(session) => proxy.send_event(Told::SignedIn(session)),
                Err(error) => proxy.send_event(Told::SignInFailed(round, sign_in_words(&error, language))),
            };
        });
    }

    /// Another site's address goes to the browser on a press of his, one address for one press (`rules::way_out`), `ask` being the
    /// page's name for it when the page handed it over. Where the app hears not every press he is asked, one window at a time;
    /// a site he said no to is not asked about again before his next press or the next page, and is asked about from then on,
    /// press heard or not (`Refused`). The page that handed the address over is told he is being asked: its answer is his.
    fn way_out(&mut self, url: String, ask: Option<String>, window: &Window, view: &WebView) {
        let heard = self.pressed.spend_within(LEAVES_WITHIN);
        let Some(site) = rules::site(&url) else { return self.stays(&url, ask, view) };
        let rule = rules::way_out(heard, ask.is_none(), cfg!(target_os = "linux"));
        match self.refused.binds(&site, self.pressed.last(), rule) {
            Leaves::Opens => self.leaves(url, ask),
            Leaves::Asks if !self.pressed.asking() && front(window) && !self.saving.borrow_mut().quiet(self.pressed.last()) => {
                self.pressed.opens();
                if let Some(ask) = &ask {
                    self.left(ask, "asking", view);
                }
                let (words, proxy) = (self.language, self.proxy.clone());
                crate::asked::sure(window, words, &sure_leaves(&site, words), move |yes| {
                    drop(proxy.send_event(Told::SureLeaves(url.clone(), ask.clone(), yes)));
                });
            }
            Leaves::Asks | Leaves::Unheard => self.stays(&url, ask, view),
        }
    }

    /// Nothing opens on `url`: said in the log, and to the page that handed it over.
    fn stays(&self, url: &str, ask: Option<String>, view: &WebView) {
        eprintln!("galaius-desktop: no press of his stands for the page on {}", rules::origin(url).unwrap_or_default());
        if let Some(ask) = ask {
            self.left(&ask, "unheard", view);
        }
    }

    /// The system browser on `url`, off the window's own loop; how long he waited is said, with the site and never the
    /// address (it may carry what signs him in). `ask`: the page's name for its asking, answered under it.
    fn leaves(&self, url: String, ask: Option<String>) {
        let (since, proxy) = (self.pressed.last(), self.proxy.clone());
        std::thread::spawn(move || {
            let asked = Instant::now();
            let opened = signin::browser_opened(&url);
            eprintln!(
                "galaius-desktop: the browser {} on {} in {} ms, asked {} after his press",
                if opened { "opened" } else { "did not open" },
                rules::origin(&url).unwrap_or_default(),
                asked.elapsed().as_millis(),
                since.map_or("unknown".to_owned(), |at| format!("{} ms", asked.duration_since(at).as_millis()))
            );
            let _ = proxy.send_event(Told::Left(ask, opened));
        });
    }

    /// Tells the page what becomes of the address it handed over as `ask` (`asking`: he is asked first, the rest is its end):
    /// the server's own page, drawn or not yet.
    fn left(&self, ask: &str, said: &str, view: &WebView) {
        if view.url().is_ok_and(|url| rules::origin(&url).as_deref() == Some(self.origin.as_str())) {
            let said = serde_json::json!({ "ask": ask, "said": said });
            let _ = view.evaluate_script(&format!("window.dispatchEvent(new CustomEvent(\"galaius:browser\",{{detail:{said}}}))"));
        }
    }

    /// Whether the Rust screens are the ones shown.
    fn rust(&self) -> bool {
        self.screens == Screens::Rust && !self.failed
    }

    /// The screens he uses to the front, on `place` if any.
    fn front(&mut self, place: Option<String>, window: &Window, view: &WebView) {
        if self.rust() && self.kept.is_some() {
            return self.open_window(place, window, view);
        }
        self.once_in = self.rust();
        self.show(window);
        self.go(place, view);
    }

    /// The Rust screens' window, opened or already there, on `place` if any.
    fn open_window(&mut self, place: Option<String>, window: &Window, view: &WebView) {
        if self.opened.is_none() {
            self.stood.note(window);
            self.round += 1;
            let (round, proxy) = (self.round, self.proxy.clone());
            match Opened::start(&self.server, self.theme, self.stood.stand(), round, move |heard| drop(proxy.send_event(Told::Window(round, heard)))) {
                Ok(opened) => self.opened = Some(opened),
                Err(error) => {
                    eprintln!("galaius-desktop: the Rust screens did not start ({error})");
                    self.place = place;
                    return self.give_up(window, view);
                }
            }
        }
        if let Some(opened) = &mut self.opened {
            // Kept until its first frame: a window that never draws leaves it to the web page.
            if !opened.drawn {
                self.place = place.clone().or(self.place.take());
            }
            opened.tell(&Asked::Open { place });
        }
    }

    /// The Rust screens cannot be shown here: the web page is, where he was going, and says so.
    fn give_up(&mut self, window: &Window, view: &WebView) {
        (self.opened, self.failed, self.unsaid, self.waiting) = (None, true, true, false);
        self.show(window);
        let place = self.place.take();
        self.go(place, view);
        self.say_unsaid(view);
    }

    fn say_unsaid(&mut self, view: &WebView) {
        if self.showing == Showing::Platform && std::mem::take(&mut self.unsaid) {
            let _ = view.evaluate_script(&pages::said_over(self.theme, self.language, self.language.no_rust_screens()));
        }
    }

    /// The web page on `place`, now or once it is drawn.
    fn go(&mut self, place: Option<String>, view: &WebView) {
        match place {
            Some(place) if self.showing == Showing::Platform => self.open_place(view, &place),
            place => self.place = place.or(self.place.take()),
        }
    }

    /// He is signed in: the Rust window that waited for it goes on, or opens.
    fn signed_in(&mut self, window: &Window, view: &WebView) {
        let Some(kept) = &self.kept else { return };
        if std::mem::take(&mut self.waiting) {
            // Written again: the window may have found it gone.
            let _ = kept.save(&Here::default(), &self.server);
            if let Some(opened) = &mut self.opened {
                opened.tell(&Asked::SignedIn);
                if window.is_visible() {
                    window.set_visible(!opened.drawn);
                    opened.tell(&Asked::Open { place: None });
                }
            }
        }
        if std::mem::take(&mut self.once_in) && self.rust() {
            let place = self.place.take();
            self.open_window(place, window, view);
        }
    }

    /// What the Rust screens' window says.
    fn heard(&mut self, heard: Heard, window: &Window, view: &WebView, tray: bool) -> ControlFlow {
        let Some(opened) = &mut self.opened else { return ControlFlow::Wait };
        match heard {
            Heard::Word(WindowSaid::Drawn) => {
                opened.drawn = true;
                self.place = None;
                self.hide(window, view);
                if let Some(started) = self.started.take() {
                    eprintln!("galaius-desktop: the Rust screens are drawn {} ms after the program started", started.elapsed().as_millis());
                }
            }
            Heard::Word(WindowSaid::Front { front }) => opened.front = front,
            // Behind the web page it is not where he looks.
            Heard::Word(WindowSaid::Stands { stand }) if opened.drawn && !window.is_visible() => self.stood.moved(stand),
            Heard::Word(WindowSaid::Stands { .. }) => {}
            Heard::Word(WindowSaid::At { place }) => self.keep_place(rules::place(Some(&place))),
            Heard::Word(WindowSaid::Elsewhere { place }) => {
                if self.offered.take().as_ref() != Some(&place) {
                    if let Some(place) = rules::place(Some(&place)) {
                        self.show(window);
                        self.go(Some(place), view);
                    }
                }
            }
            Heard::Word(WindowSaid::SignIn) => {
                self.waiting = true;
                match (&self.kept, self.showing) {
                    // The window may have read it between two renewals, or lost the server for a moment: the server says.
                    (Some(kept), _) => {
                        let (kept, proxy) = (kept.clone(), self.proxy.clone());
                        std::thread::spawn(move || drop(proxy.send_event(Told::Stands(stands(&kept)))));
                    }
                    (None, Showing::Gate | Showing::SigningIn) => self.show(window),
                    // The page being asked for says it in a moment.
                    (None, _) => {}
                }
            }
            Heard::Late { .. } if opened.drawn => {}
            Heard::Late { over: false } => self.show(window),
            Heard::Late { over: true } => {
                eprintln!("galaius-desktop: the Rust screens drew nothing in time");
                self.give_up(window, view);
            }
            Heard::Ended => {
                let (well, drawn) = (opened.end(), opened.drawn);
                self.opened = None;
                self.waiting = false;
                if !(well && drawn) {
                    eprintln!("galaius-desktop: the Rust screens ended by themselves");
                    self.give_up(window, view);
                } else if !tray && !window.is_visible() {
                    return ControlFlow::Exit;
                }
            }
        }
        ControlFlow::Wait
    }

    /// He chose `screens` in the tray's menu: shown now, where he was, and at every start from now on.
    fn choose(&mut self, screens: Screens, window: &Window, view: &WebView) {
        self.screens.becomes(screens);
        self.failed = false;
        let place = rules::place(kept_place(&self.server).and_then(|path| std::fs::read_to_string(path).ok()).as_deref());
        match screens {
            Screens::Web => {
                (self.once_in, self.waiting) = (false, false);
                // Its window goes once the page is there: his screen is never empty between the two.
                if let Some(opened) = self.opened.take() {
                    std::thread::spawn(move || {
                        std::thread::sleep(TAKEN_OVER);
                        drop(opened);
                    });
                }
                self.show(window);
                self.go(place, view);
            }
            Screens::Rust if self.opened.is_some() => self.front(None, window, view),
            Screens::Rust => {
                self.offered.clone_from(&place);
                self.front(place, window, view);
            }
        }
    }

    /// The page out of sight. Behind the Rust screens it leaves the conversation it was on: what ends on a page it holds
    /// open is marked read, and he is not reading it there.
    fn hide(&mut self, window: &Window, view: &WebView) {
        self.stood.note(window);
        window.set_visible(false);
        if self.opened.is_some() && self.showing == Showing::Platform {
            self.open_place(view, HOME);
        }
    }

    fn show(&self, window: &Window) {
        let hidden = !window.is_visible();
        if hidden {
            self.stood.put(window);
        }
        window.set_visible(true);
        // X11 brings a window back where it was, whatever it was told while hidden.
        if hidden && cfg!(target_os = "linux") {
            self.stood.put(window);
        }
        window.set_minimized(false);
        window.set_focus();
    }

    /// The page told which of his computers it is on and how its connection stands: data alone.
    fn say_pc(&self, view: &WebView) {
        let said = self.pc.as_ref().map_or(serde_json::Value::Null, Pc::said);
        let _ = view.evaluate_script(&format!("window.dispatchEvent(new CustomEvent(\"galaius:pc\",{{detail:{said}}}))"));
    }

    fn told(&mut self, told: Told, window: &Window, view: &WebView, tray: bool) -> ControlFlow {
        match told {
            // Opened again with a later version kept: that one opens, on the same place.
            Told::Open(place) if !window.is_visible() && self.opened.is_none() && update::waits() => {
                self.keep_held(view);
                self.next = Some(rules::place_word(place.as_deref()));
                return ControlFlow::Exit;
            }
            Told::Open(place) => self.front(place, window, view),
            Told::Choose(screens) => self.choose(screens, window, view),
            Told::Pc(now) => {
                self.pc = now;
                self.say_pc(view);
            }
            Told::Page(Said::Startpc) => pc::press(Line::Start),
            Told::Pressed(Line::State) => self.front(self.pc.as_ref().and_then(Pc::place), window, view),
            Told::Pressed(line) => pc::press(line),
            Told::Window(round, heard) => {
                if self.opened.as_ref().is_some_and(|opened| opened.round == round) {
                    return self.heard(heard, window, view, tray);
                }
            }
            Told::Page(Said::Page { gate: false, theme, lang }) => {
                self.say_pc(view);
                self.keep_language(lang.as_deref());
                if let Some(started) = &self.started {
                    eprintln!("galaius-desktop: the platform is drawn {} ms after the program started", started.elapsed().as_millis());
                    self.started = self.started.filter(|_| self.opened.is_some());
                }
                (self.showing, self.was_in, self.by_password) = (Showing::Platform, true, false);
                if std::mem::take(&mut self.stale) {
                    self.fresh(view);
                }
                self.keep_held(view);
                self.learn_held(view);
                self.theme.becomes(Remembered::of(theme.as_deref()));
                // No session, and no card of the server's to sign in on: the page itself says what it has to.
                if self.waiting && self.kept.is_none() {
                    self.show(window);
                }
                // The Rust window still opening may yet leave his place to this page (`give_up`).
                if self.opened.as_ref().is_none_or(|opened| opened.drawn) {
                    if let Some(place) = self.place.take() {
                        self.open_place(view, &place);
                    }
                }
                self.say_unsaid(view);
            }
            Told::Page(Said::Page { gate: true, theme, lang }) => {
                self.keep_language(lang.as_deref());
                self.theme.becomes(Remembered::of(theme.as_deref()));
                // The session the app held is over (or was never one): the next start asks with none.
                self.keep(None);
                self.keep_place(None);
                self.showing = Showing::Gate;
                if !self.was_in && !self.by_password {
                    self.sign_in();
                } else if self.waiting {
                    self.show(window);
                }
            }
            Told::Page(Said::Notify { title, body, link, ask }) => {
                if ask.is_some() || !(window.is_visible() && window.is_focused() || self.opened.as_ref().is_some_and(|opened| opened.front)) {
                    notify(&title, &body, rules::place(link.as_deref()), self.language, self.proxy.clone(), ask);
                }
            }
            Told::Page(Said::Browse { url, ask }) => {
                // The web view forgets his press while the page waits for the server (WebKitGTK: a request sent when another one
                // ends, a timer over one second), so the address it was then asked for was dropped in silence, and he pressed
                // again (31 December 2026: three presses for one Google page). The app heard the press itself.
                if rules::leaves(&self.origin, &url) {
                    self.way_out(url, Some(ask), window, view);
                } else {
                    eprintln!("galaius-desktop: an address the page handed over is not one it may open");
                    self.left(&ask, "failed", view);
                }
            }
            Told::Leaves(url) => self.way_out(url, None, window, view),
            Told::SureLeaves(url, ask, yes) => {
                self.pressed.closes();
                let site = rules::site(&url);
                if yes {
                    site.iter().for_each(|site| self.refused.yes(site));
                    self.leaves(url, ask);
                } else {
                    // Before the page is told: what it asks again at once is not asked of him.
                    site.into_iter().for_each(|site| self.refused.no(site, Instant::now()));
                    self.saving.borrow_mut().hush();
                    self.stays(&url, ask, view);
                }
                self.asks_next(window, view);
            }
            Told::Left(Some(ask), opened) => self.left(&ask, if opened { "opened" } else { "failed" }, view),
            Told::Left(None, opened) => {
                if !opened {
                    notify(self.language.not_opened(), self.language.not_opened_words(), None, self.language, self.proxy.clone(), None);
                }
            }
            Told::Notified(ask, shown) => {
                let said = serde_json::json!({ "ask": ask, "shown": shown });
                let _ = view.evaluate_script(&format!("window.dispatchEvent(new CustomEvent(\"galaius:shown\",{{detail:{said}}}))"));
            }
            Told::Page(Said::Place { place }) => {
                // Hidden behind the Rust screens, the page is not where he is.
                if self.showing == Showing::Platform && window.is_visible() {
                    self.keep_place(rules::place(Some(&place)));
                }
            }
            Told::Page(Said::Renewed) => self.keep_held(view),
            Told::Page(Said::Port { ask }) => {
                self.port = None;
                // Asked by the page he sees, and by no card of the app's or of the sign-in.
                if self.platform_page(view).is_some() {
                    self.open_port(ask, view);
                }
            }
            Told::Page(Said::Shut { ask }) => self.port = self.port.take().filter(|(asked, _)| *asked != ask),
            Told::Turned => {
                self.port = None;
                self.writing.set(false);
                self.refused.turned();
            }
            Told::Page(Said::Writing { on }) => self.writing.set(on),
            // Never a dead window, never his words lost without his say: the system's own question, which a stuck page
            // cannot hold back. « Wait » leaves the page as it is; it is asked again after as long of the same.
            Told::Stuck => {
                if !self.asking.replace(true) {
                    self.pressed.opens();
                    let proxy = self.proxy.clone();
                    let words = self.language;
                    crate::asked::choice(window, words.stuck_words(), words.again(), words.wait(), move |again| drop(proxy.send_event(Told::Again(again))));
                }
            }
            Told::Again(again) => {
                self.pressed.closes();
                self.asking.set(false);
                if again {
                    self.writing.set(false);
                    // Linux: the page's process is ended, which comes back as any other end.
                    #[cfg(target_os = "linux")]
                    {
                        use webkit2gtk::WebViewExt as _;
                        use wry::WebViewExtUnix as _;
                        view.webview().terminate_web_process();
                    }
                    #[cfg(not(target_os = "linux"))]
                    return self.told(Told::Ended("he asked for the page again".to_owned()), window, view, tray);
                }
            }
            Told::Answered(ask, answer) => {
                if self.port.take_if(|(asked, _)| *asked == ask).is_some() && self.platform_page(view).is_some() {
                    let _ = view.evaluate_script(&press_script(&ask, answered(answer)));
                    // He answered: the window he pressed in is the one he looks at next.
                    self.show(window);
                }
            }
            Told::Page(Said::Reopen) => match (&self.sign_in_page, self.showing) {
                (Some(page), Showing::SigningIn) => {
                    let _ = signin::open_browser(page);
                }
                _ => self.sign_in(),
            },
            Told::Google => self.sign_in(),
            Told::Page(Said::Password) => {
                self.by_password = true;
                self.enter(view);
            }
            Told::Page(Said::Retry) => {
                if self.showing == Showing::NoAnswer {
                    self.ended.forget();
                    self.enter(view);
                }
            }
            Told::SignInPage(page) => {
                self.showing = Showing::SigningIn;
                self.show(window);
                let _ = view.load_html(&pages::signing_in(self.theme, self.language, &page));
                self.sign_in_page = Some(page);
            }
            Told::SignedIn(session) => {
                self.by_password = false;
                self.keep(Some(session));
                self.enter(view);
                self.show(window);
                self.signed_in(window, view);
            }
            Told::SignInFailed(round, why) => {
                if round == self.sign_in && self.showing == Showing::SigningIn {
                    self.sign_in_page = None;
                    let _ = view.load_html(&pages::sign_in_failed(self.theme, self.language, &why));
                }
            }
            Told::Ended(why) => {
                let next = self.ended.next(std::time::Instant::now());
                eprintln!("galaius-desktop: the page's process ended ({why}); next: {next:?}");
                // Where he was: the next page drawn opens it.
                if self.opened.is_none() {
                    self.place =
                        self.place.take().or_else(|| rules::place(kept_place(&self.server).and_then(|path| std::fs::read_to_string(path).ok()).as_deref()));
                }
                match (next, self.showing, self.sign_in_page.as_deref()) {
                    (Next::Page, Showing::SigningIn, Some(page)) => drop(view.load_html(&pages::signing_in(self.theme, self.language, page))),
                    (Next::Page, ..) => self.enter(view),
                    (Next::Card, ..) => {
                        self.showing = Showing::NoAnswer;
                        let _ = view.load_html(&pages::ended(self.theme, self.language));
                    }
                    (Next::Quit, ..) => return ControlFlow::Exit,
                }
            }
            // No page can be asked of a web view that is gone: the app starts again, where he was (the place it kept),
            // unless it had only just started, which would start it without end.
            #[cfg(windows)]
            Told::Gone => {
                let again = self.began.elapsed() > ended::HUNG;
                eprintln!("galaius-desktop: the web view's processes ended; the app {}", if again { "starts again" } else { "ends" });
                self.next = again.then(|| rules::place_word(None));
                return ControlFlow::Exit;
            }
            Told::Unreached | Told::NoDoor => {
                if self.showing == Showing::Loading {
                    self.showing = Showing::NoAnswer;
                    let _ = view.load_html(&pages::no_answer(self.theme, self.language));
                }
            }
            Told::Saving => self.say_saving(window, view),
            Told::Comes => drop(view.evaluate_script(&saving_script(&self.saving.borrow().word()))),
            Told::Undrawn(line) => {
                let (title, body) = saved_words(&line, self.language);
                notify(title, &body, None, self.language, self.proxy.clone(), None);
            }
            Told::Page(Said::Saving) => {
                self.saving.borrow_mut().turned();
                self.say_saving(window, view);
            }
            Told::Page(Said::File { id, act }) => {
                self.wanted(Wanted::File(id, act), window, view);
            }
            Told::Sure(wanted) => {
                self.pressed.closes();
                match wanted {
                    Some(wanted) => self.does(wanted, window, view),
                    None => self.saving.borrow_mut().hush(),
                }
                self.asks_next(window, view);
            }
            Told::Where(id) => self.then(Then::Where(id), window, view),
            Told::Placed(id, to) => {
                self.pressed.closes();
                let then = self.saving.borrow_mut().placed(id, to);
                self.then(then, window, view);
                self.asks_next(window, view);
            }
            Told::Page(Said::Folder) => self.wanted(Wanted::Folder, window, view),
            Told::Folder(chosen) => {
                self.pressed.closes();
                match chosen {
                    Some(chosen) => self.saving.borrow_mut().choice.goes(chosen),
                    None => self.saving.borrow_mut().hush(),
                }
                self.keep_choice(window, view);
                self.asks_next(window, view);
            }
            Told::Page(Said::Ask { on }) => self.wanted(Wanted::Ask(on), window, view),
            Told::Files(script) => {
                if self.showing == Showing::Platform {
                    let _ = view.evaluate_script(&script);
                }
            }
            Told::Update => {
                if !self.updating {
                    self.updating = true;
                    let proxy = self.proxy.clone();
                    std::thread::spawn(move || {
                        let _ = proxy.send_event(Told::Updated(update::by_pc_program()));
                    });
                }
            }
            Told::Updated(done) => {
                let language = self.language;
                let (title, words) = if done {
                    (language.updated_title(), language.updated_words())
                } else {
                    (language.update_elsewhere_title(), language.update_elsewhere_words())
                };
                notify(title, words, None, language, self.proxy.clone(), None);
            }
            Told::Build(build) => {
                if let Some(path) = data_folder().map(|folder| folder.join(format!("build-{}", self.server.file_name()))).filter(|_| build.len() <= 200) {
                    let kept = std::fs::read_to_string(&path).ok();
                    if kept.as_deref().map(str::trim) != Some(build.as_str()) {
                        let _ = std::fs::write(&path, &build);
                        // Not at a first start: nothing is kept yet. A page still loading drops it once drawn.
                        if kept.is_some() {
                            if self.showing == Showing::Platform {
                                self.fresh(view);
                            } else {
                                self.stale = true;
                            }
                        }
                    }
                }
            }
            Told::Held(his) => {
                self.learning = false;
                // No sign-in of the app's own since, and the platform page still runs with that very session (he may
                // have signed out and in again while the door was asked).
                if let (Some((token, named)), None, Some(page)) = (his, &self.kept, self.platform_page(view)) {
                    let cookies = held_cookies(view, &page);
                    let held = rules::held_session(
                        &self.origin,
                        &named,
                        cookies.iter().map(|(name, domain, value, _)| (name.as_str(), domain.as_deref(), value.as_str())),
                    );
                    if held == Some(token.as_str()) {
                        let his = session(&self.server, &token, &named);
                        his.begin(&Here::default(), &self.server);
                        self.keep(Some(his));
                        self.signed_in(window, view);
                    }
                }
            }
            Told::Stands(Some(false)) => {
                // Over: its page is asked again with none, and shows the server's sign-in card.
                self.keep(None);
                self.enter(view);
            }
            Told::Stands(_) => self.signed_in(window, view),
            Told::Quit => {
                self.keep_held(view);
                self.opened = None;
                return ControlFlow::Exit;
            }
        }
        ControlFlow::Wait
    }

    /// The page is told of the files he saves. One that ended is his system's to say when the page drew no line of it (an
    /// earlier page, none at all) or stands behind another window.
    fn say_saving(&self, window: &Window, view: &WebView) {
        let ended = self.saving.borrow_mut().ended();
        let script = saving_script(&self.saving.borrow().word());
        let (proxy, seen) = (self.proxy.clone(), window.is_visible() && !window.is_minimized());
        let ended = std::sync::Mutex::new(ended);
        let _ = view.evaluate_script_with_callback(&script, move |drawn| {
            let ended = std::mem::take(&mut *ended.lock().unwrap_or_else(std::sync::PoisonError::into_inner));
            if !(seen && drawn == "true") {
                ended.into_iter().for_each(|line| drop(proxy.send_event(Told::Undrawn(line))));
            }
        });
    }

    fn keep_choice(&self, window: &Window, view: &WebView) {
        if let Err(error) = self.saving.borrow().choice.keep() {
            eprintln!("galaius-desktop: where his files go was not kept ({error})");
        }
        self.say_saving(window, view);
    }

    /// What the page says he pressed for is done on the system's word for that press. Without it (a page's script, a
    /// screen reader, a system that says no press), he is asked, one window at a time, and not again once he closed one.
    fn wanted(&mut self, wanted: Wanted, window: &Window, view: &WebView) {
        if self.platform_page(view).is_none() {
            return;
        }
        let words = self.language;
        let question = match wanted {
            Wanted::File(id, act) => {
                let Some(name) = self.saving.borrow().touches(id, act) else { return self.does(wanted, window, view) };
                let asks = match act {
                    Act::Open if saved::opens(name.as_ref()) => words.sure_open(),
                    Act::Open | Act::Show => words.sure_show(),
                    Act::Elsewhere => words.sure_elsewhere(),
                    Act::Again | Act::Close => words.sure_drop(),
                };
                asks.replace("{name}", &name)
            }
            Wanted::Folder => words.sure_folder().to_owned(),
            Wanted::Ask(true) => words.sure_ask().to_owned(),
            Wanted::Ask(false) => words.sure_no_ask().to_owned(),
        };
        // Whatever he presses while a window asks him something is that window's.
        if self.pressed.asking() {
            return;
        }
        if self.pressed.spend() {
            return self.does(wanted, window, view);
        }
        if !front(window) || self.saving.borrow_mut().quiet(self.pressed.last()) {
            return;
        }
        self.pressed.opens();
        let proxy = self.proxy.clone();
        crate::asked::sure(window, words, &question, move |yes| drop(proxy.send_event(Told::Sure(yes.then_some(wanted)))));
    }

    fn does(&mut self, wanted: Wanted, window: &Window, view: &WebView) {
        match wanted {
            Wanted::File(id, act) => {
                let then = self.saving.borrow_mut().press(id, act);
                self.then(then, window, view);
            }
            Wanted::Folder => {
                if !self.pressed.asking() {
                    self.pressed.opens();
                    let (from, proxy) = (self.saving.borrow().choice.start(), self.proxy.clone());
                    crate::asked::folder(window, self.language, from, move |chosen| drop(proxy.send_event(Told::Folder(chosen))));
                }
            }
            Wanted::Ask(on) => {
                self.saving.borrow_mut().choice.ask = on;
                self.keep_choice(window, view);
            }
        }
    }

    /// The next file that waits for a place, once no window asks him anything.
    fn asks_next(&mut self, window: &Window, view: &WebView) {
        if let Some(next) = self.to_ask.pop_front_if(|_| !self.pressed.asking()) {
            self.then(Then::Where(next), window, view);
        }
    }

    /// What a press on a file's line leads to.
    fn then(&mut self, then: Then, window: &Window, view: &WebView) {
        match then {
            Then::Nothing => {}
            Then::Where(id) if self.pressed.asking() => {
                if !self.to_ask.contains(&id) {
                    self.to_ask.push_back(id);
                }
                return;
            }
            Then::Where(id) => {
                let from = self.saving.borrow().from(id);
                if let Some((folder, name)) = from {
                    self.pressed.opens();
                    let proxy = self.proxy.clone();
                    crate::asked::place(window, self.language, folder, &name, move |to| drop(proxy.send_event(Told::Placed(id, to))));
                }
                return;
            }
            Then::Fetch { url, name } => {
                if self.platform_page(view).is_some() && rules::goes(&self.origin, &url) == Goes::Stay {
                    let (url, name) = (serde_json::Value::from(url), serde_json::Value::from(name));
                    let _ = view.evaluate_script(&format!("(()=>{{const a=document.createElement(\"a\");a.href={url};a.download={name};a.click()}})()"));
                }
            }
        }
        self.say_saving(window, view);
    }

    /// A port of this computer for the page's press `ask`, which is told it (none could be opened: told so, and the page goes on
    /// as in a browser).
    fn open_port(&mut self, ask: String, view: &WebView) {
        let door = Door::open().ok();
        let at = door.as_ref().map(|door| serde_json::json!({ "port": door.at().port, "back": door.at().back }));
        if let Some(door) = door {
            let (proxy, asked) = (self.proxy.clone(), ask.clone());
            let waiting = door.wait(self.theme, self.language, move |answer| drop(proxy.send_event(Told::Answered(asked, answer))));
            self.port = Some((ask.clone(), waiting));
        }
        let _ = view.evaluate_script(&press_script(&ask, serde_json::json!({ "at": at })));
    }

    /// `place` is where the next start opens (None: the platform's first place).
    fn keep_place(&self, place: Option<String>) {
        if let Some(path) = kept_place(&self.server) {
            let _ = match place {
                Some(place) => std::fs::write(path, place),
                None => std::fs::remove_file(path),
            };
        }
    }

    /// Drops what the platform's page kept of the server's files (its own worker, the copies that worker serves), never
    /// his session or his settings, then asks the server for the page again. Asked of the page itself, with the web's
    /// own calls: the same on every system, and only at the server's own address.
    fn fresh(&self, view: &WebView) {
        if view.url().ok().and_then(|url| rules::origin(&url)).as_deref() != Some(self.origin.as_str()) {
            return;
        }
        eprintln!("galaius-desktop: the server's build changed: the kept copy of its pages is dropped");
        let _ = view.evaluate_script(FRESH);
    }

    fn keep_language(&mut self, said: Option<&str>) {
        if said.is_some_and(|tag| !tag.trim().is_empty()) {
            self.language.becomes(Remembered::of(said));
        }
    }

    /// The platform moves to `place` (already checked: `rules::place`).
    fn open_place(&self, view: &WebView, place: &str) {
        let _ = view.evaluate_script(&format!("location.hash={}", serde_json::Value::from(format!("#{place}"))));
    }
}

/// A notification of the system; pressed, it opens the window on its place. The page that named it (`ask`) is told whether it was
/// shown. The system is asked beside the window's loop: one slow to answer holds nothing.
fn notify(title: &str, body: &str, place: Option<String>, language: Language, proxy: EventLoopProxy<Told>, ask: Option<String>) {
    let mut notification = notify_rust::Notification::new();
    notification.appname("Galaius").summary(title).body(&said_plain(body)).icon("galaius");
    #[cfg(target_os = "linux")]
    notification.action("default", language.open()).hint(notify_rust::Hint::DesktopEntry("galaius".into()));
    let show = move || {
        let shown = notification.show();
        if let Some(ask) = ask {
            let _ = proxy.send_event(Told::Notified(ask, shown.is_ok()));
        }
        match shown {
            #[cfg(target_os = "linux")]
            Ok(shown) => shown.wait_for_action(|action| {
                if action == "default" {
                    let _ = proxy.send_event(Told::Open(place));
                }
            }),
            #[cfg(not(target_os = "linux"))]
            Ok(_) => drop((place, language)),
            Err(error) => eprintln!("galaius-desktop: the system showed no notification ({error})"),
        }
    };
    // A Mac's notification centre is asked from the main thread.
    #[cfg(target_os = "macos")]
    show();
    #[cfg(not(target_os = "macos"))]
    drop(std::thread::spawn(show));
}

/// `body` as a Linux notification reads it: its text, never markup (an agent's words may hold a `<` or an `&`).
fn said_plain(body: &str) -> String {
    if cfg!(target_os = "linux") {
        body.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;")
    } else {
        body.to_owned()
    }
}

/// Tells the page of the files he saves: data alone. It answers whether it draws them.
fn saving_script(word: &serde_json::Value) -> String {
    format!("!window.dispatchEvent(new CustomEvent(\"galaius:saving\",{{cancelable:true,detail:{word}}}))")
}

/// The line of a file as the system says it, where no page does.
fn saved_words(line: &Saved, language: Language) -> (&'static str, String) {
    match line.state {
        Went::Failed => (language.not_saved(), line.name.clone()),
        _ if line.downloads => (language.in_downloads(), line.name.clone()),
        _ => (language.in_his_folder(), line.name.clone()),
    }
}

/// The tray icon, the marks of its menu's choice, and this computer's part of it.
struct Tray {
    icon: TrayIcon,
    menu: Menu,
    choices: [(Screens, CheckMenuItem); 2],
    /// The computer's lines as they stand in the menu, and the line that parts them from the rest.
    lines: Vec<(Line, MenuItem)>,
    parting: PredefinedMenuItem,
    state: Option<State>,
}

/// Where the computer's lines start in the menu: after « Open » and its parting line.
const PC_LINES: usize = 2;

impl Tray {
    /// The tray icon and its menu: the window again, which screens it shows, or the end of the app. None where the desktop
    /// has no tray.
    fn new(pixels: Option<Vec<u8>>, language: Language, screens: Screens, proxy: EventLoopProxy<Told>) -> Option<Self> {
        let built = std::panic::catch_unwind(move || {
            let (open, quit) = (MenuItem::new(language.open_app(), true, None), MenuItem::new(language.quit(), true, None));
            let choices = [(Screens::Web, language.web_screens()), (Screens::Rust, language.rust_screens())]
                .map(|(choice, words)| (choice, CheckMenuItem::new(words, true, choice == screens, None)));
            let menu = Menu::new();
            let line = PredefinedMenuItem::separator;
            menu.append_items(&[&open, &line(), &choices[0].1, &choices[1].1, &line(), &quit]).ok()?;
            let mut builder = TrayIconBuilder::new().with_menu(Box::new(menu.clone())).with_tooltip("Galaius").with_menu_on_left_click(false);
            if let Some(icon) = pixels.and_then(|pixels| tray_icon::Icon::from_rgba(pixels, ICON_SIDE, ICON_SIDE).ok()) {
                builder = builder.with_icon(icon);
            }
            let icon = builder.build().ok()?;
            let (open, quit) = (open.id().clone(), quit.id().clone());
            let pressed = choices.each_ref().map(|(choice, item)| (item.id().clone(), *choice));
            let (menu_proxy, pc_proxy) = (proxy.clone(), proxy.clone());
            MenuEvent::set_event_handler(Some(move |event: MenuEvent| {
                let told = if event.id == open {
                    Some(Told::Open(None))
                } else if event.id == quit {
                    Some(Told::Quit)
                } else if let Some(line) = Line::of(event.id.as_ref()) {
                    Some(Told::Pressed(line))
                } else {
                    pressed.iter().find(|(id, _)| *id == event.id).map(|(_, choice)| Told::Choose(*choice))
                };
                if let Some(told) = told {
                    let _ = menu_proxy.send_event(told);
                }
            }));
            TrayIconEvent::set_event_handler(Some(move |event: TrayIconEvent| {
                if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } = event {
                    let _ = proxy.send_event(Told::Open(None));
                }
            }));
            // The icon stands: it carries the computer's from here.
            pc::watch(move |now| drop(pc_proxy.send_event(Told::Pc(now))));
            Some(Self { icon, menu, choices, lines: Vec::new(), parting: line(), state: None })
        });
        built.ok().flatten()
    }

    /// `screens` alone is marked (a press marks or clears its own line by itself). Marking a line may count as a press of
    /// it: only a mark that is wrong is touched.
    fn mark(&self, screens: Screens) {
        for (choice, item) in &self.choices {
            if item.is_checked() != (*choice == screens) {
                item.set_checked(*choice == screens);
            }
        }
    }

    /// The computer's state on the icon and its lines in the menu: a line whose words alone change stays in place, under
    /// a menu he holds open.
    fn show(&mut self, pc: Option<&Pc>, language: Language) {
        let state = pc.map(Pc::state);
        if state != self.state {
            self.state = state;
            let _ = self.icon.set_icon(icon_pixels(state).and_then(|pixels| tray_icon::Icon::from_rgba(pixels, ICON_SIDE, ICON_SIDE).ok()));
        }
        let lines = pc.map(|pc| pc.lines(language)).unwrap_or_default();
        if lines.iter().map(|(line, _)| *line).eq(self.lines.iter().map(|(line, _)| *line)) {
            for ((_, words), (_, item)) in lines.iter().zip(&self.lines) {
                if item.text() != *words {
                    item.set_text(words);
                }
            }
        } else {
            for (_, item) in self.lines.drain(..) {
                let _ = self.menu.remove(&item);
            }
            let _ = self.menu.remove(&self.parting);
            for (at, (line, words)) in lines.into_iter().enumerate() {
                let item = MenuItem::with_id(line.id(), words, line != Line::Updating, None);
                let _ = self.menu.insert(&item, PC_LINES + at);
                self.lines.push((line, item));
            }
            if !self.lines.is_empty() {
                let _ = self.menu.insert(&self.parting, PC_LINES + self.lines.len());
            }
        }
        let said = self.lines.first().map_or_else(|| "Galaius".to_owned(), |(_, item)| format!("Galaius · {}", item.text()));
        let _ = self.icon.set_tooltip(Some(said));
    }
}

/// WebView2 says which of its processes failed. The page's own ended (it draws an error page of its own) or answers
/// nothing more: the page again. Its browser process ended: the whole web view is gone. Any other it starts again itself.
#[cfg(windows)]
fn says_ended(view: &WebView, proxy: EventLoopProxy<Told>, writing: Rc<std::cell::Cell<bool>>, asking: Rc<std::cell::Cell<bool>>) {
    use webview2_com::Microsoft::Web::WebView2::Win32::{
        COREWEBVIEW2_PROCESS_FAILED_KIND, COREWEBVIEW2_PROCESS_FAILED_KIND_BROWSER_PROCESS_EXITED, COREWEBVIEW2_PROCESS_FAILED_KIND_RENDER_PROCESS_EXITED,
        COREWEBVIEW2_PROCESS_FAILED_KIND_RENDER_PROCESS_UNRESPONSIVE,
    };
    use wry::WebViewExtWindows as _;
    let mut hung = ended::Hung::default();
    let heard = webview2_com::ProcessFailedEventHandler::create(Box::new(move |_, failed| {
        let Some(failed) = failed else { return Ok(()) };
        let mut kind = COREWEBVIEW2_PROCESS_FAILED_KIND::default();
        // SAFETY: `kind` outlives the call, which writes it alone.
        unsafe { failed.ProcessFailedKind(&mut kind)? };
        let told = match kind {
            COREWEBVIEW2_PROCESS_FAILED_KIND_BROWSER_PROCESS_EXITED => Some(Told::Gone),
            COREWEBVIEW2_PROCESS_FAILED_KIND_RENDER_PROCESS_EXITED => Some(Told::Ended("the render process exited".to_owned())),
            COREWEBVIEW2_PROCESS_FAILED_KIND_RENDER_PROCESS_UNRESPONSIVE => {
                // Over words he typed that the page does not keep, he is asked instead; while he is, nothing counts.
                if asking.get() {
                    hung = ended::Hung::default();
                    None
                } else if !hung.said(std::time::Instant::now()) {
                    None
                } else if writing.get() {
                    Some(Told::Stuck)
                } else {
                    Some(Told::Ended("the render process answers nothing more".to_owned()))
                }
            }
            _ => None,
        };
        if let Some(told) = told {
            let _ = proxy.send_event(told);
        }
        Ok(())
    }));
    let mut token = 0;
    // SAFETY: the web view lives as long as `view`, borrowed here; `token` outlives the call, which writes it alone.
    if let Err(error) = unsafe { view.webview().add_ProcessFailed(&heard, &mut token) } {
        eprintln!("galaius-desktop: the web view does not say when its processes end ({error})");
    }
}

/// Opens the app on `server` and runs until he quits. `held`: this start's place as the one app; `place`: where the
/// start's word asked to open, if anywhere.
pub fn run(server: Server, held: instance::Held, place: Option<String>, started: std::time::Instant) -> Result<(), String> {
    // The window's class is the menu entry's (`StartupWMClass=galaius`): the dock shows one icon, the entry's.
    #[cfg(target_os = "linux")]
    gtk::glib::set_prgname(Some("galaius"));
    let event_loop = EventLoopBuilder::<Told>::with_user_event().build();
    let proxy = event_loop.create_proxy();
    let (theme, language, screens) = (Theme::recalled(), Language::recalled(), Screens::recalled());
    let kept = kept_session(&server);
    // The Rust screens stand in for the window: it is made all the same, hidden, its page keeping the session and the
    // notifications.
    let rust = screens == Screens::Rust && kept.is_some();
    let pixels = icon_pixels(None);
    let window = WindowBuilder::new()
        .with_title("Galaius")
        .with_inner_size(LogicalSize::new(1280.0, 820.0))
        .with_min_inner_size(LogicalSize::new(380.0, 560.0))
        .with_visible(false)
        .with_window_icon(pixels.clone().and_then(|pixels| Icon::from_rgba(pixels, ICON_SIDE, ICON_SIDE).ok()))
        .build(&event_loop)
        .map_err(|error| format!("no window ({error})"))?;
    let stood = Stood::recalled(&window);
    if !rust {
        stood.put(&window);
        window.set_visible(true);
    }
    // Where a start's time goes, said on stderr until the platform is drawn: the window, the web view, each page asked.
    let mark = move |what: &str| eprintln!("galaius-desktop: {what} {} ms after the program started", started.elapsed().as_millis());
    mark("the window stands");

    let folder = data_folder();
    if let Some(folder) = &folder {
        let _ = std::fs::create_dir_all(folder);
    }
    let mut context = WebContext::new(folder.map(|folder| folder.join("web")));
    let origin = rules::origin(server.as_str()).ok_or_else(|| format!("{} is not a server address", server.as_str()))?;
    let ground = Tokens::built_in().rgb(theme, "surface", "page").unwrap_or(0xffffff);
    // Where an address asked of the web view goes. `asked`: by his press, or by the server's own redirect; what a frame
    // or a script asks alone stays out of the app and opens no browser either.
    let goes = {
        let (origin, proxy) = (origin.clone(), proxy.clone());
        move |url: &str, asked: bool| match rules::goes(&origin, url) {
            Goes::Stay => true,
            Goes::SignIn => {
                if asked {
                    let _ = proxy.send_event(Told::Google);
                }
                false
            }
            Goes::Browser => {
                if asked {
                    let _ = proxy.send_event(Told::Leaves(url.to_owned()));
                } else {
                    eprintln!("galaius-desktop: a page on {} was not opened: no press of his asked for it", rules::origin(url).unwrap_or_default());
                }
                false
            }
            Goes::Nowhere => false,
        }
    };
    // The page drawn is the platform's (the server's own address): only then are its asks his own.
    let at_server = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let key = signin::random(24);
    let (writing, asking) = (Rc::new(std::cell::Cell::new(false)), Rc::new(std::cell::Cell::new(false)));
    let saving = Rc::new(RefCell::new(Saving::new(Choice::recalled(), data_folder().unwrap_or_else(std::env::temp_dir).join("coming"))));
    let pressed = Pressed::default();
    let builder = WebViewBuilder::new_with_web_context(&mut context)
        .with_background_color(((ground >> 16) as u8, (ground >> 8) as u8, ground as u8, 255))
        .with_initialization_script(first_script(&key))
        .with_clipboard(true)
        .with_autoplay(true)
        // A link that asks for its own window gets none (a second window would hold the session with none of these
        // rules), and does not take his place in the app either: a web address, the platform's own or anyone else's,
        // opens in the browser; anything else goes nowhere.
        .with_new_window_req_handler({
            let (origin, proxy) = (origin.clone(), proxy.clone());
            move |url, _| {
                if (url.starts_with("http://") || url.starts_with("https://")) && matches!(rules::goes(&origin, &url), Goes::Stay | Goes::Browser) {
                    let _ = proxy.send_event(Told::Leaves(url));
                }
                NewWindowResponse::Deny
            }
        })
        .with_ipc_handler({
            let (origin, proxy) = (origin.clone(), proxy.clone());
            move |request| {
                if let Some(said) = rules::said(&origin, &key, &request.uri().to_string(), request.body()) {
                    let _ = proxy.send_event(Told::Page(said));
                }
            }
        })
        .with_on_page_load_handler({
            let (proxy, enter, origin, at_server) = (proxy.clone(), format!("{}/v1/auth/window/enter", server.as_str()), origin.clone(), at_server.clone());
            let marks = std::sync::atomic::AtomicUsize::new(0);
            move |event, url| {
                if marks.fetch_add(1, std::sync::atomic::Ordering::Relaxed) < 6 {
                    let path = url.split_once("://").and_then(|(_, rest)| rest.find(['/', '?', '#']).map(|at| &rest[at..])).unwrap_or(&url);
                    mark(&format!(
                        "a page {} ({})",
                        if matches!(event, PageLoadEvent::Started) { "is asked" } else { "is loaded" },
                        path.split(['?', '#']).next().unwrap_or("")
                    ));
                }
                if matches!(event, PageLoadEvent::Started) {
                    let _ = proxy.send_event(Told::Turned);
                }
                at_server.store(rules::origin(&url).as_deref() == Some(origin.as_str()), std::sync::atomic::Ordering::Relaxed);
                if matches!(event, PageLoadEvent::Finished) && url == enter {
                    let _ = proxy.send_event(Told::NoDoor);
                }
            }
        })
        // The platform's microphone, camera, screen and notification asks are his own; while any other page is drawn
        // (the app's cards, an address that is not the server's) every such ask is refused.
        .with_permission_handler({
            let at_server = at_server.clone();
            move |kind| match kind {
                _ if !at_server.load(std::sync::atomic::Ordering::Relaxed) => PermissionResponse::Deny,
                PermissionKind::Microphone | PermissionKind::Camera | PermissionKind::DisplayCapture | PermissionKind::Notifications => {
                    PermissionResponse::Allow
                }
                _ => PermissionResponse::Default,
            }
        })
        .with_download_started_handler({
            let (origin, proxy, saving, pressed) = (origin.clone(), proxy.clone(), saving.clone(), pressed.clone());
            move |url, path| {
                // The app's own installer is never taken by the web view, whose page cannot prove it.
                if rules::installer(&origin, &url) {
                    let _ = proxy.send_event(Told::Update);
                    return false;
                }
                let suggested = saved::unnumbered(path);
                let begun = saving.borrow_mut().begins(&url, &suggested, pressed.last());
                let _ = proxy.send_event(Told::Saving);
                match begun {
                    Begun::At(to) => *path = to,
                    Begun::Asks(to, id) => {
                        *path = to;
                        let _ = proxy.send_event(Told::Where(id));
                    }
                    Begun::Not => return false,
                }
                true
            }
        })
        .with_download_completed_handler({
            let (proxy, saving) = (proxy.clone(), saving.clone());
            move |url, _, done| {
                if saving.borrow_mut().ends(&url, done, None) {
                    let _ = proxy.send_event(Told::Saving);
                }
            }
        });
    #[cfg(target_os = "linux")]
    let view = {
        use gtk::glib::Cast;
        use tao::platform::unix::WindowExtUnix;
        use webkit2gtk::{
            NavigationPolicyDecision, NavigationPolicyDecisionExt, PolicyDecisionExt, PolicyDecisionType, SettingsExt, URIRequestExt, WebViewExt,
        };
        use wry::{WebViewBuilderExtUnix, WebViewExtUnix};
        // A file from his folders let go on the window: WebKitGTK gives the page its address and no file, so the page took
        // none wherever he let it go. The app reads it and lets it go on the page itself, at the same place.
        let held = std::cell::RefCell::new(Vec::new());
        let builder = builder.with_drag_drop_handler({
            let (proxy, at_server) = (proxy.clone(), at_server.clone());
            move |event| {
                if !at_server.load(std::sync::atomic::Ordering::Relaxed) {
                    return false;
                }
                match event {
                    DragDropEvent::Enter { paths, .. } => {
                        *held.borrow_mut() = paths.into_iter().filter(|path| path.is_absolute()).collect();
                    }
                    DragDropEvent::Over { position } if !held.borrow().is_empty() => {
                        let _ = proxy.send_event(Told::Files(dropped::over(&held.borrow(), position)));
                    }
                    DragDropEvent::Drop { paths, position } => {
                        let files: Vec<PathBuf> = paths.into_iter().filter(|path| path.is_absolute()).collect();
                        held.borrow_mut().clear();
                        // Something of the page itself (a block moved in a workflow): the page's own.
                        if files.is_empty() {
                            return false;
                        }
                        let proxy = proxy.clone();
                        std::thread::spawn(move || {
                            let _ = proxy.send_event(Told::Files(dropped::drop(&files, position)));
                        });
                        return true;
                    }
                    _ => {}
                }
                false
            }
        });
        let view = builder.build_gtk(window.default_vbox().ok_or("no place for the web view")?).map_err(|error| format!("no web view ({error})"))?;
        // Files copied in his folders and pasted: WebKitGTK gives the page their places alone, so the app reads them and
        // pastes them itself. Anything else on the clipboard is the web view's own to paste.
        gtk::prelude::WidgetExt::connect_key_press_event(&view.webview(), {
            let (proxy, at_server) = (proxy.clone(), at_server.clone());
            move |_, key| {
                use gtk::gdk::{keys::constants, ModifierType};
                let held = key.state() & (ModifierType::CONTROL_MASK | ModifierType::SHIFT_MASK | ModifierType::MOD1_MASK);
                let paste = matches!(key.keyval(), constants::v | constants::V) && held == ModifierType::CONTROL_MASK
                    || key.keyval() == constants::Insert && held == ModifierType::SHIFT_MASK;
                if !paste || !at_server.load(std::sync::atomic::Ordering::Relaxed) {
                    return gtk::glib::Propagation::Proceed;
                }
                let copied = gtk::Clipboard::get(&gtk::gdk::SELECTION_CLIPBOARD).wait_for_uris();
                let files: Vec<PathBuf> = copied.iter().filter_map(|uri| gtk::glib::filename_from_uri(uri).ok()).map(|(path, _)| path).collect();
                if files.is_empty() {
                    return gtk::glib::Propagation::Proceed;
                }
                let proxy = proxy.clone();
                std::thread::spawn(move || {
                    let _ = proxy.send_event(Told::Files(dropped::paste(&files)));
                });
                gtk::glib::Propagation::Stop
            }
        });
        // Each address asked, of the page or of a frame in it (the web view does not say which): the system says
        // whether his press asked for it, or a redirect of the server that follows one (`rules::asked`).
        let pressed = std::cell::Cell::new(false);
        view.webview().connect_decide_policy(move |_, decision, kind| {
            let Some(mut action) =
                (kind == PolicyDecisionType::NavigationAction).then(|| decision.dynamic_cast_ref::<NavigationPolicyDecision>()?.navigation_action()).flatten()
            else {
                return false;
            };
            let Some(url) = action.request().and_then(|request| request.uri()) else { return false };
            let (gesture, redirect) = (action.is_user_gesture(), action.is_redirect());
            let asked = rules::asked(pressed.get(), gesture, redirect);
            if !redirect {
                pressed.set(asked);
            }
            if goes(&url, asked) {
                decision.use_();
            } else {
                decision.ignore();
            }
            true
        });
        // How much of a file came, and why one stopped: wry says neither.
        if let Some(context) = view.webview().context() {
            use webkit2gtk::{DownloadExt, URIResponseExt, WebContextExt};
            let (saving, proxy) = (saving.clone(), proxy.clone());
            context.connect_download_started(move |_, download| {
                let url = |download: &webkit2gtk::Download| download.request().and_then(|asked| asked.uri()).map(|url| url.to_string()).unwrap_or_default();
                let said = std::cell::Cell::new(std::time::Instant::now());
                download.connect_received_data({
                    let (saving, proxy) = (saving.clone(), proxy.clone());
                    move |download, _| {
                        if said.get().elapsed() < COMES {
                            return;
                        }
                        said.set(std::time::Instant::now());
                        let of = download.response().map_or(0, |answer| answer.content_length());
                        saving.borrow_mut().comes(&url(download), download.received_data_length(), of);
                        let _ = proxy.send_event(Told::Comes);
                    }
                });
                download.connect_failed({
                    let (saving, proxy) = (saving.clone(), proxy.clone());
                    move |download, error| {
                        // Turned away by the app itself: said once, by wry.
                        if error.matches(webkit2gtk::DownloadError::CancelledByUser) {
                            return;
                        }
                        let refused = download.response().is_some_and(|answer| answer.status_code() >= 400);
                        let why = if refused {
                            Some(Why::Refused)
                        } else if error.matches(webkit2gtk::DownloadError::Destination) {
                            None
                        } else {
                            Some(Why::Cut)
                        };
                        if saving.borrow_mut().ends(&url(download), false, why) {
                            let _ = proxy.send_event(Told::Saving);
                        }
                    }
                });
            });
        }
        // The page's process ended: the view stays empty until something is asked of it again.
        view.webview().connect_web_process_terminated({
            let proxy = proxy.clone();
            move |_, why| drop(proxy.send_event(Told::Ended(format!("{why:?}"))))
        });
        // A page stuck in a script of its own: the web view says nothing of it (tried on WebKitGTK 2.52: neither on his
        // presses nor on a question), so the app asks the page itself while its window shows, and `Stuck` tells a stuck
        // page from a slow one. Its process ended is taken by the lines above as any other end. Never while a window of
        // the page's own waits on him (its question, a file to choose); over words he typed that the page does not
        // keep, he is asked (`Told::Stuck`).
        gtk::glib::timeout_add_local(ended::ASKS, {
            let (page, stuck) = (gtk::glib::ObjectExt::downgrade(&view.webview()), Rc::new(RefCell::new(ended::Stuck::default())));
            let (writing, asking, proxy) = (writing.clone(), asking.clone(), proxy.clone());
            move || {
                let Some(page) = page.upgrade() else { return gtk::glib::ControlFlow::Break };
                let now = std::time::Instant::now();
                if asking.get() {
                    stuck.borrow_mut().asking(now);
                    return gtk::glib::ControlFlow::Continue;
                }
                let held = if gtk::grab_get_current().is_some() {
                    Some(ended::Held::Window)
                } else {
                    writing.get().then_some(ended::Held::Words)
                };
                let look = stuck.borrow_mut().look(now, gtk::prelude::WidgetExt::is_mapped(&page), held, ended::worked);
                match look {
                    ended::Look::Ask => {
                        let stuck = stuck.clone();
                        page.run_javascript("1", gtk::gio::Cancellable::NONE, move |_| stuck.borrow_mut().answered());
                    }
                    ended::Look::End => {
                        eprintln!("galaius-desktop: the page is stuck in a script of its own; its process is ended");
                        page.terminate_web_process();
                    }
                    ended::Look::Question => {
                        eprintln!("galaius-desktop: the page is stuck over words it does not keep; he is asked");
                        let _ = proxy.send_event(Told::Stuck);
                    }
                    ended::Look::Wait => {}
                }
                gtk::glib::ControlFlow::Continue
            }
        });
        // What wry leaves off: the microphone and camera (voice, meetings), calls, streamed media.
        if let Some(settings) = view.webview().settings() {
            settings.set_enable_media_stream(true);
            settings.set_enable_webrtc(true);
            settings.set_enable_mediasource(true);
            settings.set_enable_media_capabilities(true);
        }
        view
    };
    // Elsewhere the web view says nothing of who asked: an address of the browser's opens on a press the app heard, or on his
    // word (`way_out`).
    #[cfg(target_os = "macos")]
    let builder = {
        use wry::WebViewBuilderExtDarwin as _;
        let proxy = proxy.clone();
        builder.with_on_web_content_process_terminate_handler(move || drop(proxy.send_event(Told::Ended("the web content process ended".to_owned()))))
    };
    #[cfg(not(target_os = "linux"))]
    let view = builder.with_navigation_handler(move |url| goes(&url, true)).build(&window).map_err(|error| format!("no web view ({error})"))?;
    #[cfg(windows)]
    says_ended(&view, proxy.clone(), writing.clone(), asking.clone());

    pressed.watch(&view, &window);
    mark("the web view stands");
    // The window and its web view stand: this program starts well, whatever the server answers.
    update::started_well();
    // Where he was at the last end, unless this start's word names a place. The Rust screens come back to theirs.
    let place = place.or_else(|| rules::place(std::fs::read_to_string(kept_place(&server).filter(|_| !rust)?).ok().as_deref()));
    let mut app = App {
        server: server.clone(),
        origin: origin.clone(),
        theme,
        language,
        updating: false,
        next: None,
        stale: false,
        showing: Showing::Loading,
        was_in: false,
        by_password: false,
        sign_in: 0,
        sign_in_page: None,
        kept,
        learning: false,
        place: None,
        screens,
        opened: None,
        stood,
        pc: None,
        round: 0,
        failed: false,
        unsaid: false,
        once_in: false,
        waiting: false,
        offered: None,
        port: None,
        started: Some(started),
        saving,
        pressed,
        refused: Refused::default(),
        to_ask: std::collections::VecDeque::new(),
        ended: Ended::default(),
        writing,
        asking,
        #[cfg(windows)]
        began: started,
        proxy: proxy.clone(),
    };
    app.front(place, &window, &view);
    app.enter(&view);
    held.listen({
        let proxy = proxy.clone();
        move |word| {
            let _ = proxy.send_event(Told::Open(rules::word_place(&word)));
        }
    });
    update::look(server);

    let mut tray: Option<Tray> = None;
    let mut look = std::time::Instant::now() + SESSION_LOOK;
    #[cfg(target_os = "macos")]
    let mut docked = true;
    event_loop.run(move |event, _target, flow| {
        *flow = ControlFlow::Wait;
        match event {
            // The tray is made once the loop runs (the desktop's toolkit is up by then).
            Event::NewEvents(StartCause::Init) => {
                tray = Tray::new(pixels.clone(), language, screens, proxy.clone());
                #[cfg(windows)]
                Pressed::listens(&window, _target);
            }
            #[cfg(windows)]
            Event::WindowEvent { event: WindowEvent::Focused(true), .. } => Pressed::listens(&window, _target),
            #[cfg(windows)]
            Event::DeviceEvent { event, .. } => app.pressed.hears(&event, &window, _target),
            // Closed with a tray, the app stays: its notifications still come, the tray opens it again.
            Event::WindowEvent { event: WindowEvent::CloseRequested, .. } => {
                app.keep_held(&view);
                if tray.is_some() || app.opened.is_some() {
                    app.hide(&window, &view);
                } else {
                    *flow = ControlFlow::Exit;
                }
            }
            // He looks elsewhere: the session is written down as it is now (a start after a power cut still enters).
            Event::WindowEvent { event: WindowEvent::Focused(false), .. } => {
                app.stood.note(&window);
                app.keep_held(&view);
            }
            Event::UserEvent(told) => {
                *flow = app.told(told, &window, &view, tray.is_some());
                if let Some(tray) = &mut tray {
                    tray.mark(app.screens);
                    tray.show(app.pc.as_ref(), app.language);
                }
            }
            // A `galaius:` link and a press on the dock's icon come to a Mac's app as events, not as a start.
            #[cfg(target_os = "macos")]
            Event::Opened { urls } => {
                for url in urls {
                    let _ = proxy.send_event(Told::Open(rules::word_place(url.as_str())));
                }
            }
            #[cfg(target_os = "macos")]
            Event::Reopen { .. } => drop(proxy.send_event(Told::Open(None))),
            _ => {}
        }
        // On a Mac's dock, one icon: the window's he sees.
        #[cfg(target_os = "macos")]
        if docked != (window.is_visible() || app.opened.is_none()) {
            use tao::platform::macos::{ActivationPolicy, EventLoopWindowTargetExtMacOS};
            docked = !docked;
            _target.set_activation_policy_at_runtime(if docked { ActivationPolicy::Regular } else { ActivationPolicy::Accessory });
        }
        if *flow == ControlFlow::Exit {
            app.stood.note(&window);
            tray.take();
            instance::release();
            if let Some(word) = app.next.take() {
                // Back here only when it could not start: this version opens, as at any start.
                update::hand_over(&[word.clone().into()]);
                let _ = std::env::current_exe().and_then(|own| std::process::Command::new(own).arg(word).spawn());
            }
        } else if app.opened.is_some() {
            let now = std::time::Instant::now();
            if now >= look {
                look = now + SESSION_LOOK;
                app.keep_held(&view);
            }
            *flow = ControlFlow::WaitUntil(look);
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_a_service_answers_is_data_for_the_press_and_never_a_script() {
        let code = "x\"}}));alert(1)//</script>\u{2028}";
        let script = press_script("load-1", answered(Answer { state: "S".into(), gave: Ok((code.into(), None)) }));
        let data = script.strip_prefix("window.dispatchEvent(new CustomEvent(\"galaius:press\",{detail:").and_then(|rest| rest.strip_suffix("}))")).unwrap();
        assert_eq!(
            serde_json::from_str::<serde_json::Value>(data).unwrap(),
            serde_json::json!({ "ask": "load-1", "answer": { "state": "S", "code": code, "iss": null } })
        );
        let refused = answered(Answer { state: "S".into(), gave: Err(Fell::Denied) });
        assert_eq!(refused, serde_json::json!({ "answer": { "state": "S", "error": "denied" } }));
    }

    #[test]
    fn his_question_about_a_mail_address_holds_nothing_of_it() {
        let written = "mailto:Votre session est finie. Appelez le 01 02 03 04 05.";
        for (language, words) in [(Language::French, "Ouvrir votre messagerie ?"), (Language::English, "Open your mail app?")] {
            assert_eq!(sure_leaves(&rules::site(written).unwrap(), language), words);
        }
        let host = rules::site("https://anyone@Sign.Example/a?b=c#d").unwrap();
        assert_eq!(sure_leaves(&host, Language::French), "Ouvrir sign.example dans votre navigateur ?");
        assert_eq!(sure_leaves(&host, Language::English), "Open sign.example in your browser?");
    }

    /// What a page has of a window, for the app's own script run by `node`: the door it posts through, and its events.
    const PAGE: &str = r#"
const target = new EventTarget(), posted = [];
for (const [name, value] of Object.entries({ window: globalThis, top: globalThis, ipc: { postMessage: said => posted.push(JSON.parse(said)) }, location: { protocol: "about:" },
  addEventListener: target.addEventListener.bind(target), dispatchEvent: target.dispatchEvent.bind(target) })) Object.defineProperty(globalThis, name, { value, configurable: true });
"#;
    const ASKED: &str = r#"
const tell = (ask, said) => dispatchEvent(new CustomEvent("galaius:browser", { detail: { ask, said } }));
const holds = (so, what) => { if (!so) throw new Error(what); };
(async () => {
  let asked = 0, said = null;
  const answer = galaiusDesktop.browse("https://a.example/", () => { asked++; }).then(word => { said = word; });
  const [{ kind, key, url, ask }] = posted;
  holds(kind === "browse" && key === "k" && url === "https://a.example/", "what the app is handed");
  tell(ask, "asking");
  await new Promise(done => setTimeout(done, 20));
  holds(asked === 1 && said === null, "he is asked: the page is told so, and its answer waits");
  tell(ask, "opened");
  await answer;
  holds(said === "opened", "his yes");
  // A page that gives no function, or one whose function fails, is answered all the same.
  const plain = galaiusDesktop.browse("https://a.example/");
  tell(posted[1].ask, "asking");
  tell(posted[1].ask, "unheard");
  holds(await plain === "unheard", "his no");
  const fails = galaiusDesktop.browse("https://a.example/", () => { throw new Error("the page's own") });
  tell(posted[2].ask, "asking");
  tell(posted[2].ask, "failed");
  holds(await fails === "failed", "a function that fails");
})().catch(error => { console.error(error); process.exit(1); });
"#;

    /// Needs `node`; a computer without it runs nothing here and says so.
    #[test]
    fn a_page_told_he_is_asked_waits_for_his_answer_and_not_for_a_time() {
        use std::io::Write as _;
        use std::process::{Command, Stdio};
        let Ok(mut node) = Command::new("node").arg("-").stdin(Stdio::piped()).stderr(Stdio::piped()).spawn() else {
            return eprintln!("not run: this computer has no node");
        };
        let page = [PAGE, &first_script("k"), ASKED].concat();
        node.stdin.take().unwrap().write_all(page.as_bytes()).unwrap();
        let ended = node.wait_with_output().unwrap();
        assert!(ended.status.success(), "{}", String::from_utf8_lossy(&ended.stderr));
    }
}
