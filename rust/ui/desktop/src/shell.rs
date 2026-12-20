//! The app's window: a native window holding the system's web view on the whole platform, its tray icon and its
//! notifications. The web view keeps its own copy between starts (session, the platform's files, its settings) in the
//! person's data folder, so a start draws from it at once. Only the platform's pages are shown in it; every other address
//! opens in the system browser, and the platform's Google sign-in is done there too (Google refuses web views): the app
//! then enters with the session that sign-in gave it.

use std::path::PathBuf;
use std::time::Duration;

use galaius_ui_core::client::{write_private, Error, Server, Session};
use galaius_ui_core::signin;
use galaius_ui_core::tokens::{Theme, Tokens};
use tao::dpi::LogicalSize;
use tao::event::{Event, StartCause, WindowEvent};
use tao::event_loop::{ControlFlow, EventLoopBuilder, EventLoopProxy};
use tao::window::{Icon, Window, WindowBuilder};
use tray_icon::menu::{Menu, MenuEvent, MenuItem, PredefinedMenuItem};
use tray_icon::{MouseButton, MouseButtonState, TrayIcon, TrayIconBuilder, TrayIconEvent};
use wry::http::{HeaderMap, HeaderValue};
use wry::{NewWindowResponse, PageLoadEvent, PermissionKind, PermissionResponse, WebContext, WebView, WebViewBuilder};

use crate::rules::{self, Goes, Said};
use crate::{instance, pages, update};

/// The header the app enters with: the session its sign-in gave it. A page cannot put a header on a navigation, so no
/// page signs a web view in to someone else's account.
const ENTER_WITH: &str = "x-galaius-window-session";
const ICON: &[u8] = include_bytes!("../../window/brand/icon.svg");
const ICON_SIDE: u32 = 128;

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
    /// The server did not answer the start's question.
    Unreached,
    /// The web view ended on the entry address itself: this server has no door for the app.
    NoDoor,
    /// A platform link that asked for its own window: shown here instead.
    Load(String),
    Downloaded(Option<PathBuf>),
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

struct App {
    server: Server,
    /// The server's origin: the one whose pages are drawn here.
    origin: String,
    theme: Theme,
    showing: Showing,
    /// The platform was drawn in this start: a sign-in card after that is his own sign-out, and opens no browser.
    was_in: bool,
    /// He asked for the server's card (a password account): the browser is not opened over it.
    by_password: bool,
    sign_in: u64,
    sign_in_page: Option<String>,
    /// The session the next start enters with, as kept on disk (`kept_session`).
    kept: Option<String>,
    /// The name the server gave that session's cookie when the app signed in. None: the app did not sign in (a
    /// password typed in the server's card), and no session is read out of the web view.
    named: Option<String>,
    place: Option<String>,
    /// When the program started, until its first platform page is drawn (said once on stderr).
    started: Option<std::time::Instant>,
    proxy: EventLoopProxy<Told>,
}

/// Where the app keeps what is its own: the web view's copy and the last theme.
fn data_folder() -> Option<PathBuf> {
    Some(dirs::data_dir()?.join("galaius").join("desktop"))
}

/// Where the app keeps the session of `server` between starts, readable by its user alone. The web view's own copy drops
/// it when the app ends (the server's cookie lasts « this browser session »), and each renewal changes it: the app
/// writes down the one the web view holds and enters with it at the next start.
fn kept_session(server: &Server) -> Option<PathBuf> {
    Some(data_folder()?.join(format!("session-{}", server.file_name())))
}

/// Where the app keeps the place of `server`'s platform he was last on: the next start opens there.
fn kept_place(server: &Server) -> Option<PathBuf> {
    Some(data_folder()?.join(format!("place-{}", server.file_name())))
}

fn kept_theme() -> Theme {
    match data_folder().and_then(|folder| std::fs::read_to_string(folder.join("theme")).ok()).as_deref().map(str::trim) {
        Some("dark") => Theme::Dark,
        _ => Theme::Light,
    }
}

/// The mark as straight RGBA, for the window and the tray. None if the picture does not draw.
fn icon_pixels() -> Option<Vec<u8>> {
    use resvg::{tiny_skia, usvg};
    let tree = usvg::Tree::from_data(ICON, &usvg::Options::default()).ok()?;
    let mut pixmap = tiny_skia::Pixmap::new(ICON_SIDE, ICON_SIDE)?;
    let scale = ICON_SIDE as f32 / tree.size().width();
    resvg::render(&tree, tiny_skia::Transform::from_scale(scale, scale), &mut pixmap.as_mut());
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

/// What every page of the web view starts with: the app's name for the platform (`window.galaiusDesktop`: its version,
/// and `notify` for what the platform would otherwise push), and the page's own word once it is drawn. A platform
/// page also reloads on F5 / Ctrl+R (the web view has no key of its own for it), and says each place it moves to
/// (by a link, by the platform's own history calls, by going back).
/// `key`: this start's word, held inside the script alone (the page it runs in, never a frame): the app takes a
/// platform page's message only with it (`rules::said`).
fn first_script(key: &str) -> String {
    format!(
        r#"(()=>{{
if(window.top!==window)return;
const key={key};
const post=message=>{{try{{window.ipc.postMessage(JSON.stringify({{...message,key}}))}}catch{{}}}};
Object.defineProperty(window,"galaiusDesktop",{{value:Object.freeze({{version:{version},notify:(title,body,link)=>post({{kind:"notify",title:String(title??""),body:String(body??""),link:link?String(link):null}})}})}});
if(location.protocol==="about:")return;
addEventListener("keydown",event=>{{if(event.key==="F5"||((event.ctrlKey||event.metaKey)&&!event.altKey&&!event.shiftKey&&event.key.toLowerCase()==="r")){{event.preventDefault();location.reload()}}}},true);
let place=location.hash;
const moved=()=>{{if(location.hash!==place){{place=location.hash;post({{kind:"place",place}})}}}};
for(const name of["pushState","replaceState"]){{const own=history[name];history[name]=function(...said){{const done=own.apply(this,said);moved();return done}}}}
addEventListener("hashchange",moved);addEventListener("popstate",moved);
const tell=()=>{{
  const gate=Boolean(document.querySelector('a[href*="/auth/google/start"],form[action$="/auth/password"]'));
  if(!gate&&!document.querySelector('link[rel="manifest"]'))return;
  post({{kind:"page",gate,theme:document.documentElement.dataset.theme==="dark"?"dark":"light"}});
}};
if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",tell,{{once:true}});else tell();
}})();"#,
        version = serde_json::Value::from(update::VERSION),
        key = serde_json::Value::from(key)
    )
}

/// Why a sign-in ended badly, in his words.
fn sign_in_words(error: &Error) -> String {
    match error {
        Error::Network(_) => "Le navigateur n’a pas répondu, ou Galaius n’est pas joignable. Vérifiez votre connexion puis réessayez.".into(),
        Error::SignedOut | Error::Refused(_) => "Galaius a refusé cette connexion. Réessayez depuis cette fenêtre.".into(),
        Error::Unreadable(_) => "Galaius a répondu d’une façon que cette version ne comprend pas. Réessayez dans un instant.".into(),
    }
}

impl App {
    fn enter_address(&self) -> String {
        format!("{}/v1/auth/window/enter", self.server.as_str())
    }

    /// Asks the server for the platform, entering with the kept session when there is one.
    fn enter(&mut self, view: &WebView) {
        self.showing = Showing::Loading;
        let mut headers = HeaderMap::new();
        if let Some(token) = self.kept.as_deref().and_then(|token| HeaderValue::from_str(token).ok()) {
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
            }
        });
    }

    /// `token` is the session the next start enters with (None: none), written with its cookie's name (`named`) only
    /// when it changed.
    fn keep(&mut self, token: Option<String>) {
        if token == self.kept {
            return;
        }
        if let Some(path) = kept_session(&self.server) {
            let _ = match (&token, &self.named) {
                (Some(token), Some(named)) => write_private(&path, format!("{token}\n{named}\n").as_bytes()),
                _ => std::fs::remove_file(&path),
            };
        }
        self.kept = token;
    }

    /// Keeps the session the web view holds now (a renewal changed it since the last look). Read only once the app
    /// itself signed in, for the platform page drawn at the server's own address, under the one name the server gave
    /// that session's cookie (`rules::held_session`): no other site's cookie, whatever its name, becomes his session.
    fn keep_held(&mut self, view: &WebView) {
        if self.showing != Showing::Platform || self.kept.is_none() {
            return;
        }
        let Some(named) = self.named.clone() else { return };
        let Some(page) = view.url().ok().filter(|url| rules::origin(url).as_deref() == Some(self.origin.as_str())) else { return };
        let Ok(cookies) = view.cookies_for_url(&page) else { return };
        let held = rules::held_session(&self.origin, &named, cookies.iter().map(|cookie| (cookie.name(), cookie.domain(), cookie.value()))).map(str::to_owned);
        if held.is_some() {
            self.keep(held);
        }
    }

    /// The browser signs him in; the app's card waits for it.
    fn sign_in(&mut self) {
        self.sign_in += 1;
        self.sign_in_page = None;
        let (server, theme, proxy, round) = (self.server.clone(), self.theme, self.proxy.clone(), self.sign_in);
        std::thread::spawn(move || {
            let opener = {
                let proxy = proxy.clone();
                // The page is told which app asks: the browser that allows it then knows an app that updates itself is here.
                move |url: &str| {
                    let url = format!("{url}&version={}", update::VERSION.replace('+', "%2B"));
                    let _ = proxy.send_event(Told::SignInPage(url.clone()));
                    signin::open_browser(&url)
                }
            };
            let _ = match signin::sign_in(&server, theme, opener) {
                Ok(session) => proxy.send_event(Told::SignedIn(session)),
                Err(error) => proxy.send_event(Told::SignInFailed(round, sign_in_words(&error))),
            };
        });
    }

    fn show(&self, window: &Window) {
        window.set_visible(true);
        window.set_minimized(false);
        window.set_focus();
    }

    fn told(&mut self, told: Told, window: &Window, view: &WebView) -> ControlFlow {
        match told {
            Told::Open(place) => {
                self.show(window);
                match place {
                    Some(place) if self.showing == Showing::Platform => self.open_place(view, &place),
                    place => self.place = place.or(self.place.take()),
                }
            }
            Told::Page(Said::Page { gate: false, theme }) => {
                if let Some(started) = self.started.take() {
                    eprintln!("galaius-desktop: the platform is drawn {} ms after the program started", started.elapsed().as_millis());
                }
                (self.showing, self.was_in, self.by_password) = (Showing::Platform, true, false);
                self.keep_held(view);
                self.keep_theme(theme.as_deref());
                if let Some(place) = self.place.take() {
                    self.open_place(view, &place);
                }
            }
            Told::Page(Said::Page { gate: true, theme }) => {
                self.keep_theme(theme.as_deref());
                // The session the app held is over (or was never one): the next start asks with none.
                self.keep(None);
                self.named = None;
                self.keep_place(None);
                self.showing = Showing::Gate;
                if !self.was_in && !self.by_password {
                    self.sign_in();
                }
            }
            Told::Page(Said::Notify { title, body, link }) => {
                if !(window.is_visible() && window.is_focused()) {
                    notify(&title, &body, rules::place(link.as_deref()), self.proxy.clone());
                }
            }
            Told::Page(Said::Place { place }) => {
                if self.showing == Showing::Platform {
                    self.keep_place(rules::place(Some(&place)));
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
                    self.enter(view);
                }
            }
            Told::SignInPage(page) => {
                self.showing = Showing::SigningIn;
                let _ = view.load_html(&pages::signing_in(self.theme, &page));
                self.sign_in_page = Some(page);
            }
            Told::SignedIn(session) => {
                self.by_password = false;
                self.named = Some(session.cookie);
                self.keep(Some(session.token));
                self.enter(view);
                self.show(window);
            }
            Told::SignInFailed(round, why) => {
                if round == self.sign_in && self.showing == Showing::SigningIn {
                    self.sign_in_page = None;
                    let _ = view.load_html(&pages::sign_in_failed(self.theme, &why));
                }
            }
            Told::Unreached | Told::NoDoor => {
                if self.showing == Showing::Loading {
                    self.showing = Showing::NoAnswer;
                    let _ = view.load_html(&pages::no_answer(self.theme));
                }
            }
            Told::Load(url) => {
                if !url.starts_with("about:") && rules::goes(&self.origin, &url) == Goes::Stay {
                    let _ = view.load_url(&url);
                }
            }
            Told::Downloaded(path) => {
                if let Some(name) = path.as_ref().and_then(|path| path.file_name()).and_then(|name| name.to_str()) {
                    notify("Téléchargement terminé", name, None, self.proxy.clone());
                }
            }
            Told::Quit => {
                self.keep_held(view);
                return ControlFlow::Exit;
            }
        }
        ControlFlow::Wait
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

    fn keep_theme(&mut self, said: Option<&str>) {
        let theme = if said == Some("dark") { Theme::Dark } else { Theme::Light };
        if theme != self.theme {
            self.theme = theme;
            if let Some(folder) = data_folder() {
                let _ = std::fs::write(folder.join("theme"), theme.name());
            }
        }
    }

    /// The platform moves to `place` (already checked: `rules::place`).
    fn open_place(&self, view: &WebView, place: &str) {
        let _ = view.evaluate_script(&format!("location.hash={}", serde_json::Value::from(format!("#{place}"))));
    }
}

/// A notification of the system; pressed, it opens the window on its place.
fn notify(title: &str, body: &str, place: Option<String>, proxy: EventLoopProxy<Told>) {
    let mut notification = notify_rust::Notification::new();
    notification.appname("Galaius").summary(title).body(body).icon("galaius");
    #[cfg(target_os = "linux")]
    notification.action("default", "Ouvrir").hint(notify_rust::Hint::DesktopEntry("galaius".into()));
    match notification.show() {
        #[cfg(target_os = "linux")]
        Ok(shown) => {
            std::thread::spawn(move || {
                shown.wait_for_action(|action| {
                    if action == "default" {
                        let _ = proxy.send_event(Told::Open(place));
                    }
                })
            });
        }
        #[cfg(not(target_os = "linux"))]
        Ok(_) => drop((place, proxy)),
        Err(error) => eprintln!("galaius-desktop: the system showed no notification ({error})"),
    }
}

/// A file the platform hands over goes to the person's downloads, never over one already there.
fn download_path(suggested: &std::path::Path) -> Option<PathBuf> {
    let folder = dirs::download_dir().or_else(dirs::home_dir)?;
    let name = suggested.file_name().and_then(|name| name.to_str()).filter(|name| !name.is_empty()).unwrap_or("galaius");
    let (stem, extension) = name.rsplit_once('.').map_or((name, String::new()), |(stem, extension)| (stem, format!(".{extension}")));
    (0..1000).map(|n| folder.join(if n == 0 { name.to_owned() } else { format!("{stem} ({n}){extension}") })).find(|path| !path.exists())
}

/// The tray icon and its menu: the window again, or the end of the app. None where the desktop has no tray.
fn tray(pixels: Option<Vec<u8>>, proxy: EventLoopProxy<Told>) -> Option<TrayIcon> {
    let built = std::panic::catch_unwind(move || {
        let (open, quit) = (MenuItem::new("Ouvrir Galaius", true, None), MenuItem::new("Quitter", true, None));
        let menu = Menu::new();
        menu.append_items(&[&open, &PredefinedMenuItem::separator(), &quit]).ok()?;
        let mut builder = TrayIconBuilder::new().with_menu(Box::new(menu)).with_tooltip("Galaius").with_menu_on_left_click(false);
        if let Some(icon) = pixels.and_then(|pixels| tray_icon::Icon::from_rgba(pixels, ICON_SIDE, ICON_SIDE).ok()) {
            builder = builder.with_icon(icon);
        }
        let tray = builder.build().ok()?;
        let (open, quit) = (open.id().clone(), quit.id().clone());
        let menu_proxy = proxy.clone();
        MenuEvent::set_event_handler(Some(move |event: MenuEvent| {
            let _ = if event.id == open {
                menu_proxy.send_event(Told::Open(None))
            } else if event.id == quit {
                menu_proxy.send_event(Told::Quit)
            } else {
                Ok(())
            };
        }));
        TrayIconEvent::set_event_handler(Some(move |event: TrayIconEvent| {
            if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } = event {
                let _ = proxy.send_event(Told::Open(None));
            }
        }));
        Some(tray)
    });
    built.ok().flatten()
}

/// Opens the app on `server` and runs until he quits. `held`: this start's place as the one app; `place`: where the
/// start's word asked to open, if anywhere.
pub fn run(server: Server, held: instance::Held, place: Option<String>, started: std::time::Instant) -> Result<(), String> {
    // The window's class is the menu entry's (`StartupWMClass=galaius`): the dock shows one icon, the entry's.
    #[cfg(target_os = "linux")]
    gtk::glib::set_prgname(Some("galaius"));
    let event_loop = EventLoopBuilder::<Told>::with_user_event().build();
    let proxy = event_loop.create_proxy();
    let theme = kept_theme();
    let pixels = icon_pixels();
    let window = WindowBuilder::new()
        .with_title("Galaius")
        .with_inner_size(LogicalSize::new(1280.0, 820.0))
        .with_min_inner_size(LogicalSize::new(380.0, 560.0))
        .with_window_icon(pixels.clone().and_then(|pixels| Icon::from_rgba(pixels, ICON_SIDE, ICON_SIDE).ok()))
        .build(&event_loop)
        .map_err(|error| format!("no window ({error})"))?;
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
                    let _ = signin::open_browser(url);
                }
                false
            }
            Goes::Nowhere => false,
        }
    };
    // The page drawn is the platform's (the server's own address): only then are its asks his own.
    let at_server = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let key = signin::random(24);
    let builder = WebViewBuilder::new_with_web_context(&mut context)
        .with_background_color(((ground >> 16) as u8, (ground >> 8) as u8, ground as u8, 255))
        .with_initialization_script(first_script(&key))
        .with_clipboard(true)
        .with_autoplay(true)
        // A link that asks for its own window gets none (a second window would hold the session with none of these
        // rules): the platform's opens here, anyone else's in the browser.
        .with_new_window_req_handler({
            let (origin, proxy) = (origin.clone(), proxy.clone());
            move |url, _| {
                match rules::goes(&origin, &url) {
                    Goes::Stay => drop(proxy.send_event(Told::Load(url))),
                    Goes::Browser => drop(signin::open_browser(&url)),
                    Goes::SignIn | Goes::Nowhere => {}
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
                at_server.store(rules::origin(&url).as_deref() == Some(origin.as_str()), std::sync::atomic::Ordering::Relaxed);
                if matches!(event, PageLoadEvent::Finished) && url == enter {
                    let _ = proxy.send_event(Told::NoDoor);
                }
            }
        })
        // The platform's microphone, camera, screen and notification asks are his own; while any other page is drawn
        // (the app's cards, an address that is not the server's) every such ask is refused.
        .with_permission_handler(move |kind| match kind {
            _ if !at_server.load(std::sync::atomic::Ordering::Relaxed) => PermissionResponse::Deny,
            PermissionKind::Microphone | PermissionKind::Camera | PermissionKind::DisplayCapture | PermissionKind::Notifications => PermissionResponse::Allow,
            _ => PermissionResponse::Default,
        })
        .with_download_started_handler(|_, path| match download_path(path) {
            Some(free) => {
                *path = free;
                true
            }
            None => false,
        })
        .with_download_completed_handler({
            let proxy = proxy.clone();
            move |_, path, done| {
                let _ = proxy.send_event(Told::Downloaded(path.filter(|_| done)));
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
        let view = builder.build_gtk(window.default_vbox().ok_or("no place for the web view")?).map_err(|error| format!("no web view ({error})"))?;
        // Each address asked, of the page or of a frame in it (the web view does not say which): the system says
        // whether his press, or a redirect of the server, asked for it.
        view.webview().connect_decide_policy(move |_, decision, kind| {
            let Some(mut action) =
                (kind == PolicyDecisionType::NavigationAction).then(|| decision.dynamic_cast_ref::<NavigationPolicyDecision>()?.navigation_action()).flatten()
            else {
                return false;
            };
            let Some(url) = action.request().and_then(|request| request.uri()) else { return false };
            if goes(&url, action.is_user_gesture() || action.is_redirect()) {
                decision.use_();
            } else {
                decision.ignore();
            }
            true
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
    // Elsewhere the web view says nothing of who asked: every address is taken as asked by him.
    #[cfg(not(target_os = "linux"))]
    let view = builder.with_navigation_handler(move |url| goes(&url, true)).build(&window).map_err(|error| format!("no web view ({error})"))?;

    mark("the web view stands");
    // The window and its web view stand: this program starts well, whatever the server answers.
    update::started_well();
    // The session kept by the last start, and its cookie's name: the two lines of the file.
    let written = kept_session(&server).and_then(|path| std::fs::read_to_string(path).ok()).unwrap_or_default();
    let mut lines = written.lines().map(str::trim).filter(|line| !line.is_empty()).map(str::to_owned);
    let (kept, named) = (lines.next(), lines.next());
    // Where he was at the last end, unless this start's word names a place.
    let place = place.or_else(|| rules::place(std::fs::read_to_string(kept_place(&server)?).ok().as_deref()));
    let mut app = App {
        server: server.clone(),
        origin: origin.clone(),
        theme,
        showing: Showing::Loading,
        was_in: false,
        by_password: false,
        sign_in: 0,
        sign_in_page: None,
        kept,
        named,
        place,
        started: Some(started),
        proxy: proxy.clone(),
    };
    app.enter(&view);
    held.listen({
        let proxy = proxy.clone();
        move |word| {
            let _ = proxy.send_event(Told::Open(rules::word_place(&word)));
        }
    });
    update::look(server);

    let mut tray_icon: Option<TrayIcon> = None;
    event_loop.run(move |event, _, flow| {
        *flow = ControlFlow::Wait;
        match event {
            // The tray is made once the loop runs (the desktop's toolkit is up by then).
            Event::NewEvents(StartCause::Init) => tray_icon = tray(pixels.clone(), proxy.clone()),
            // Closed with a tray, the app stays: its notifications still come, the tray opens it again.
            Event::WindowEvent { event: WindowEvent::CloseRequested, .. } => {
                app.keep_held(&view);
                if tray_icon.is_some() {
                    window.set_visible(false);
                } else {
                    *flow = ControlFlow::Exit;
                }
            }
            // He looks elsewhere: the session is written down as it is now (a start after a power cut still enters).
            Event::WindowEvent { event: WindowEvent::Focused(false), .. } => app.keep_held(&view),
            Event::UserEvent(told) => *flow = app.told(told, &window, &view),
            _ => {}
        }
        if *flow == ControlFlow::Exit {
            tray_icon.take();
            instance::release();
        }
    });
}
