//! What the app decides without a window: where an address goes, what a page may tell it, which version is newer.

use std::collections::HashMap;
use std::time::Instant;

use serde::Deserialize;

/// Where an address the web view was asked for goes.
#[derive(Debug, PartialEq, Eq)]
pub enum Goes {
    /// The platform's own: shown in the app.
    Stay,
    /// The platform's Google sign-in: the system browser signs in (Google refuses web views), the app waits for it.
    SignIn,
    /// Anyone else's page, or a mail address: the system browser.
    Browser,
    /// Nothing the app or a browser opens.
    Nowhere,
}

/// `scheme://host[:port]` of `url`, lower case; None for an address with no host.
pub fn origin(url: &str) -> Option<String> {
    let (scheme, rest) = url.split_once("://")?;
    let host = rest.split(['/', '?', '#']).next()?.rsplit('@').next()?;
    (!host.is_empty() && scheme.chars().all(|c| c.is_ascii_alphanumeric() || c == '+' || c == '-' || c == '.'))
        .then(|| format!("{}://{}", scheme.to_ascii_lowercase(), host.to_ascii_lowercase()))
}

/// The path of `url` (no query, no fragment).
fn path(url: &str) -> &str {
    let after = url.split_once("://").map_or(url, |(_, rest)| rest);
    let from = after.find('/').map_or("", |at| &after[at..]);
    from.split(['?', '#']).next().unwrap_or("")
}

/// Where `url` goes for an app opened on the server whose origin is `server`.
pub fn goes(server: &str, url: &str) -> Goes {
    // The app's own pages (sign-in, no answer) are written into the view: they have no address of their own.
    if url.starts_with("about:") {
        return Goes::Stay;
    }
    let inner = url.strip_prefix("blob:").unwrap_or(url);
    match origin(inner) {
        Some(found) if found == server.to_ascii_lowercase() => {
            if path(inner).ends_with("/auth/google/start") {
                Goes::SignIn
            } else {
                Goes::Stay
            }
        }
        Some(found) if found.starts_with("http://") || found.starts_with("https://") => Goes::Browser,
        None if url.starts_with("mailto:") => Goes::Browser,
        _ => Goes::Nowhere,
    }
}

/// The host and port `host[:port]` stands for over https, however it is written: the usual port named or left empty, the
/// name closed by a dot.
fn at_https(host: &str) -> (String, u32) {
    let (name, port) = host.rsplit_once(':').filter(|(_, port)| port.bytes().all(|byte| byte.is_ascii_digit())).unwrap_or((host, ""));
    (name.trim_end_matches('.').to_ascii_lowercase(), port.parse().unwrap_or(443))
}

/// Whether a page may hand `url` to the system browser itself: another site's page over https, as `goes` lets one out, and
/// written as the web view writes an address (nothing the browser would read otherwise, no name before the host).
pub fn leaves(server: &str, url: &str) -> bool {
    let host = url.strip_prefix("https://").and_then(|rest| rest.split(['/', '?', '#']).next()).unwrap_or("");
    goes(server, url) == Goes::Browser
        && server.to_ascii_lowercase().strip_prefix("https://").is_none_or(|own| at_https(own) != at_https(host))
        && url.len() <= 8192
        && !host.is_empty()
        && host.bytes().all(|byte| byte.is_ascii_alphanumeric() || b".-:[]".contains(&byte))
        && url.bytes().all(|byte| byte.is_ascii_graphic() && !b"\"<>\\`{}".contains(&byte))
}

/// What a page tells the app (`window.ipc.postMessage`, one JSON object).
#[derive(Debug, PartialEq, Eq, Deserialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Said {
    /// A platform page is drawn; `gate`: it is the server's sign-in card; `theme`: the one it is drawn in.
    Page {
        #[serde(default)]
        gate: bool,
        #[serde(default)]
        theme: Option<String>,
        /// The language it drew in, as the browser names it.
        #[serde(default)]
        lang: Option<String>,
    },
    /// Something for him: its title, its words, and the place it opens (`#…`). `ask`: the page knows it is not what he is
    /// reading, so it is shown whether the window is in front or not, and the page is told under that name whether the system
    /// showed it; none (a page from before it): shown only while the window is not in front.
    Notify {
        title: String,
        #[serde(default)]
        body: String,
        #[serde(default)]
        link: Option<String>,
        #[serde(default)]
        ask: Option<String>,
    },
    /// The platform moved to another of its places (`#…`; none: its first one).
    Place {
        #[serde(default)]
        place: String,
    },
    /// The platform page traded his session for its successor.
    Renewed,
    /// A service's sign-in was pressed: a port of this computer is asked for its answer. `ask` is the app's own script's name
    /// for that one press of that one page load; the page gives nothing.
    Port { ask: String },
    /// That press started nothing: its port closes.
    Shut { ask: String },
    /// His press leaves for `url`, which the server answered with: the system browser opens it (`leaves`), and the page is
    /// told under `ask` whether it did.
    Browse { url: String, ask: String },
    /// He pressed a key of the line of a file he saved (`saving::Line`), by the line's number: the page names no file.
    File { id: u64, act: Act },
    /// The page draws those lines: it is told them, and the choice of place.
    Saving,
    /// He asks for another folder: the system's own window lets him choose it.
    Folder,
    /// Whether he is asked where each time.
    Ask { on: bool },
    /// Whether a box of the page holds words he typed that the page does not keep (`first_script`).
    Writing { on: bool },
    /// This computer's own connection is started again, its pause ended (`pc::press`): a message of his waits for it.
    Startpc,
    /// The app's own page: open the sign-in page again.
    Reopen,
    /// The app's own page: the server's sign-in card instead (a password account).
    Password,
    /// The app's own page: try the server again.
    Retry,
}

/// What he does with a file he saved.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Act {
    Open,
    Show,
    Elsewhere,
    Again,
    Close,
}

/// A page's message with the word that proves who wrote it (`key`: this start's, held by the app's own script in the
/// page itself, where no frame reads it).
#[derive(Deserialize)]
struct Keyed {
    #[serde(default)]
    key: String,
    #[serde(flatten)]
    said: Said,
}

/// Who may say what: a platform page reports itself and notifies; the app's own pages ask for its acts. `from` is the
/// address of the page drawn, whoever wrote (the web view names no frame): a platform page's word counts only with
/// `key`, which a frame inside it does not hold.
pub fn said(server: &str, key: &str, from: &str, message: &str) -> Option<Said> {
    let Keyed { key: shown, said } = serde_json::from_str(message).ok()?;
    let platform = origin(from).is_some_and(|found| found == server.to_ascii_lowercase());
    match said {
        Said::Notify { ref ask, .. } if ask.as_ref().is_some_and(|ask| ask.len() > 64) => None,
        Said::Page { .. } | Said::Notify { .. } | Said::Place { .. } | Said::Renewed | Said::File { .. } | Said::Saving | Said::Folder | Said::Ask { .. } | Said::Writing { .. } | Said::Startpc => (platform && !key.is_empty() && shown == key).then_some(said),
        Said::Port { ref ask } | Said::Shut { ref ask } | Said::Browse { ref ask, .. } => (platform && !key.is_empty() && shown == key && ask.len() <= 64).then_some(said),
        Said::Reopen | Said::Password | Said::Retry => from.starts_with("about:").then_some(said),
    }
}

/// Whether a cookie set for `domain` (as the web view's store names it; none: the page's host alone) is of the very
/// host of the server at `server` (its origin): never another host's, never a whole domain's.
fn of_its_host(server: &str, domain: Option<&str>) -> bool {
    let Some((_, host)) = server.split_once("://") else { return false };
    let host = host
        .strip_prefix('[')
        .and_then(|inside| inside.split_once(']'))
        .map_or_else(|| host.rsplit_once(':').map_or(host, |(host, _)| host), |(inside, _)| inside);
    domain.is_none_or(|domain| domain.trim_matches(['[', ']']).eq_ignore_ascii_case(host))
}

/// The session the web view holds for the server at `server` (its origin), among `cookies` (name, domain, value): the
/// one cookie named as the server names his session's (`name`: told at the app's sign-in, or by its door), set for
/// that very host. A cookie of the same name set for another host, or for a whole domain, is not his session here.
pub fn held_session<'a>(server: &str, name: &str, cookies: impl IntoIterator<Item = (&'a str, Option<&'a str>, &'a str)>) -> Option<&'a str> {
    cookies
        .into_iter()
        .find(|(named, domain, value)| !name.is_empty() && *named == name && !value.is_empty() && of_its_host(server, *domain))
        .map(|(_, _, value)| value)
}

/// How many cookies the server's door is asked about after a sign-in the app did not make.
pub const PROBED: usize = 4;

/// The cookies that may be a session he typed his way into on the server's own card, among `cookies` (name, domain,
/// value, hidden from page scripts): set for the server's very host, hidden from every script as a session is, and a
/// value a header carries as it is. Name and value, at most `PROBED`: which one is his session is the door's to say
/// (`door_took`).
pub fn may_be_session<'a>(server: &str, cookies: impl IntoIterator<Item = (&'a str, Option<&'a str>, &'a str, bool)>) -> Vec<(&'a str, &'a str)> {
    cookies
        .into_iter()
        .filter(|(name, domain, value, hidden)| {
            *hidden
                && !name.is_empty()
                && !value.is_empty()
                && value.len() <= 512
                && value.bytes().all(|byte| byte.is_ascii_graphic())
                && of_its_host(server, *domain)
        })
        .map(|(name, _, value, _)| (name, value))
        .take(PROBED)
        .collect()
}

/// Whether the server's door, shown the cookie `name` = `value` by the program itself, says it is his session: among
/// what its answer sets (`sent`, its `Set-Cookie` lines) is that very value under that very name. The door sends a
/// value back only for a live session of a person; one the web view holds under another name is not the session its
/// platform page runs with, and is never kept in its place.
pub fn door_took<'a>(name: &str, value: &str, sent: impl IntoIterator<Item = &'a str>) -> bool {
    !name.is_empty()
        && !value.is_empty()
        && sent.into_iter().any(|line| {
            line.split(';')
                .next()
                .and_then(|first| first.split_once('='))
                .is_some_and(|(named, back)| named.trim() == name && back.trim().trim_matches('"') == value)
        })
}

/// Whether an address the web view was asked for counts as asked by him. A press says so; a redirect of the server
/// continues what came before it (`pressed`: whether the address it follows was pressed), so one that nothing of his
/// started opens no browser; anything else (a frame, a script, a timer) was not asked.
pub fn asked(pressed: bool, gesture: bool, redirect: bool) -> bool {
    if redirect {
        pressed
    } else {
        gesture
    }
}

/// What becomes of another site's address the page leaves for.
#[derive(Debug, PartialEq, Eq)]
pub enum Leaves {
    Opens,
    /// The app heard no press, on a system where some are never heard (a finger, a screen reader): he is asked.
    Asks,
    /// Nothing he did stands for it; the page is told, and offers a link.
    Unheard,
}

/// `heard`: the app heard a press nothing was done with yet; `link`: the web view itself was asked for the address (else the
/// page handed it over); `says`: that web view says whether he pressed, and lets no address through without (Linux).
pub fn way_out(heard: bool, link: bool, says: bool) -> Leaves {
    match (heard || link && says, says) {
        (true, _) => Leaves::Opens,
        (false, true) => Leaves::Unheard,
        (false, false) => Leaves::Asks,
    }
}

/// What his question about an address that leaves names: another site by its host, or his mail program in the app's own
/// words (a mail address is the page's own text, of any length, and reads as a sentence).
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum Site {
    /// `host[:port]`, lower case.
    Host(String),
    Mail,
}

/// The longest name a host has.
const HOST: usize = 253;

/// What `url`, an address that leaves (`goes`: `Browser`), is to him; none for one no browser reaches.
pub fn site(url: &str) -> Option<Site> {
    if url.starts_with("mailto:") {
        return Some(Site::Mail);
    }
    let host = origin(url)?.split_once("://")?.1.to_owned();
    (at_https(&host).0.len() <= HOST).then_some(Site::Host(host))
}

/// The sites he said no to when asked (`Leaves::Asks`). A no is quiet: nothing more is asked of that site until his next
/// press or the next page, however long that is. From then on it binds: an address of that site is asked about again,
/// even with a press heard (a press elsewhere is none for it, and a page may ask again behind it), until he says yes.
#[derive(Default)]
pub struct Refused(HashMap<Site, Option<Instant>>);

impl Refused {
    /// He said no at `at`.
    pub fn no(&mut self, site: Site, at: Instant) {
        self.0.insert(site, Some(at));
    }

    /// He said yes: that site is as any other again.
    pub fn yes(&mut self, site: &Site) {
        self.0.remove(site);
    }

    /// Another page is drawn.
    pub fn turned(&mut self) {
        self.0.values_mut().for_each(|quiet| *quiet = None);
    }

    /// What becomes of an address of `site` that `rule` (`way_out`) decided of. `pressed`: when he last pressed.
    pub fn binds(&mut self, site: &Site, pressed: Option<Instant>, rule: Leaves) -> Leaves {
        let Some(quiet) = self.0.get_mut(site) else { return rule };
        *quiet = quiet.filter(|no| pressed.is_none_or(|pressed| pressed < *no));
        if quiet.is_some() {
            Leaves::Unheard
        } else {
            Leaves::Asks
        }
    }
}

/// Whether `url` is the server's own installer of this app: never downloaded by the web view, whose page cannot prove
/// it; the computer's Galaius program checks and sets it up instead.
pub fn installer(server: &str, url: &str) -> bool {
    let path = plain(path(url));
    origin(url).is_some_and(|found| found == server.to_ascii_lowercase())
        && (path.starts_with("/install/desktop/") || path.starts_with("/install/native/galaius-desktop"))
}

/// `path` with each `%XX` read as the byte it stands for: the server reads it so, however a page wrote it.
fn plain(path: &str) -> String {
    let (bytes, mut read, mut at) = (path.as_bytes(), Vec::with_capacity(path.len()), 0);
    while at < bytes.len() {
        let byte = bytes.get(at + 1..at + 3).filter(|_| bytes[at] == b'%').and_then(|hex| u8::from_str_radix(std::str::from_utf8(hex).ok()?, 16).ok());
        read.push(byte.unwrap_or(bytes[at]));
        at += if byte.is_some() { 3 } else { 1 };
    }
    String::from_utf8_lossy(&read).into_owned()
}

/// A link kept only when it is a place of the platform (`#chat?run=…`): never an address, never a script.
pub fn place(link: Option<&str>) -> Option<String> {
    let link = link?.trim();
    let place = link.strip_prefix('#').unwrap_or(link);
    let starts_as_a_place = place.chars().next().is_some_and(|first| first.is_ascii_alphabetic());
    let named = place.split(['?', '/']).next().unwrap_or("");
    (starts_as_a_place
        && named.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
        && place.len() <= 512
        && place.chars().all(|c| c.is_ascii_alphanumeric() || "/-_.=&%~?*+".contains(c)))
    .then(|| place.to_owned())
}

/// The word that opens the app on `place` (`word_place` reads it back).
pub fn place_word(place: Option<&str>) -> String {
    place.map_or_else(|| "galaius://open".to_owned(), |place| format!("galaius://open#{place}"))
}

/// The place a start's word asks for: `galaius://open#chat?run=…` (the menu entry and a plain `galaius://open` ask for none).
pub fn word_place(word: &str) -> Option<String> {
    place(Some(word.strip_prefix("galaius://open")?.strip_prefix('#')?))
}

/// A version as the installers name it: `0.2.0+20261220120000` → ([0, 2, 0], 20261220120000). None when not one.
pub fn version(written: &str) -> Option<([u64; 3], u64)> {
    let (numbers, stamp) = written.split_once('+').unwrap_or((written, "0"));
    let mut parts = numbers.split('.').map(|part| part.parse::<u64>().ok());
    let triple = [parts.next()??, parts.next()??, parts.next()??];
    parts.next().is_none().then_some(())?;
    Some((triple, stamp.parse().ok()?))
}

/// Whether `offered` is a later version than `held` (an unreadable one never is).
pub fn newer(offered: &str, held: &str) -> bool {
    match (version(offered), version(held)) {
        (Some(offered), Some(held)) => offered > held,
        (Some(_), None) => true,
        _ => false,
    }
}

/// The version an installer's file name carries (`galaius-desktop_<v>_amd64.deb`, `galaius-desktop-setup-<v>.exe`).
pub fn installer_version(file: &str) -> Option<&str> {
    let named = file
        .strip_prefix("galaius-desktop_")
        .and_then(|rest| rest.strip_suffix("_amd64.deb"))
        .or_else(|| file.strip_prefix("galaius-desktop-setup-").and_then(|rest| rest.strip_suffix(".exe")))?;
    version(named).map(|_| named)
}

#[cfg(test)]
mod tests {
    use super::*;

    const SERVER: &str = "https://galaius.example";

    #[test]
    fn an_address_leaves_on_a_press_the_app_heard_and_he_is_asked_where_some_are_not_heard() {
        for link in [true, false] {
            for says in [true, false] {
                assert_eq!(way_out(true, link, says), Leaves::Opens);
            }
            // Windows, Mac: a link and an address the page hands over follow the one rule.
            assert_eq!(way_out(false, link, false), Leaves::Asks);
        }
        assert_eq!(way_out(false, true, true), Leaves::Opens);
        assert_eq!(way_out(false, false, true), Leaves::Unheard);
    }

    #[test]
    fn a_no_is_quiet_until_his_next_press_or_the_next_page_and_binds_until_a_yes() {
        use std::time::Duration;
        let (evil, other) = (site("https://evil.example/a").unwrap(), site("https://other.example/").unwrap());
        let no = Instant::now();
        let (before, after) = (no.checked_sub(Duration::from_secs(1)), Some(no + Duration::from_secs(1)));
        let asked = |refused: &mut Refused, site: &Site, pressed, heard| refused.binds(site, pressed, way_out(heard, false, false));
        let mut refused = Refused::default();
        assert_eq!(asked(&mut refused, &evil, before, true), Leaves::Opens, "never refused");
        refused.no(evil.clone(), no);
        // Hours later is the same instant to it: no clock is read.
        for pressed in [None, before] {
            assert_eq!(asked(&mut refused, &evil, pressed, false), Leaves::Unheard, "asked again by a script alone");
        }
        assert_eq!(asked(&mut refused, &site("https://EVIL.example/b?c").unwrap(), before, false), Leaves::Unheard, "another address of it");
        assert_eq!(asked(&mut refused, &other, before, false), Leaves::Asks, "another site");
        // He pressed elsewhere: a press is heard, and the refused site is still asked about.
        assert_eq!(asked(&mut refused, &evil, after, true), Leaves::Asks);
        assert_eq!(asked(&mut refused, &evil, after, false), Leaves::Asks);
        assert_eq!(asked(&mut refused, &other, after, true), Leaves::Opens);
        // A second no is quiet again, and the next page ends the quiet, never the no.
        let again = no + Duration::from_secs(2);
        refused.no(evil.clone(), again);
        assert_eq!(asked(&mut refused, &evil, after, false), Leaves::Unheard);
        refused.turned();
        assert_eq!(asked(&mut refused, &evil, after, true), Leaves::Asks);
        refused.yes(&evil);
        assert_eq!(asked(&mut refused, &evil, after, true), Leaves::Opens);
        assert_eq!(asked(&mut refused, &evil, after, false), Leaves::Asks);
        // A mail address is one site, whatever it says.
        refused.no(Site::Mail, again);
        assert_eq!(asked(&mut refused, &site("mailto:b@example.org").unwrap(), after, false), Leaves::Unheard);
    }

    #[test]
    fn his_question_names_a_host_and_never_a_mail_address() {
        assert_eq!(site("https://Accounts.Example:8443/o?next=https%3A%2F%2Fa.example"), Some(Site::Host("accounts.example:8443".into())));
        assert_eq!(site("http://user@xn--ggle-55da.com/"), Some(Site::Host("xn--ggle-55da.com".into())));
        for mail in ["mailto:someone@example.org", "mailto:Votre session est finie. Appelez le 01 02 03 04 05.", &format!("mailto:{}", "a".repeat(100_000))] {
            assert_eq!(site(mail), Some(Site::Mail), "{}", &mail[..20]);
        }
        assert_eq!(site(&format!("https://{}.example/", "a".repeat(HOST))), None);
        assert_eq!(site(&format!("https://{}:8443/", "a".repeat(HOST))), Some(Site::Host(format!("{}:8443", "a".repeat(HOST)))));
        for none in ["javascript:alert(1)", "tel:0102030405", "https://", "about:blank"] {
            assert_eq!(site(none), None, "{none}");
        }
    }

    #[test]
    fn a_page_hands_the_browser_another_sites_address_over_https_and_nothing_else() {
        assert!(leaves(SERVER, "https://accounts.google.com/o/oauth2/v2/auth?scope=a%20b&state=x-y_z&redirect_uri=https%3A%2F%2Fgalaius.example%2Fcb"));
        assert!(leaves(SERVER, "https://127.0.0.1:8443/x"));
        assert!(leaves(SERVER, "https://[::1]/x"));
        // Another port of the same computer is another site; a valid address may hold these three.
        assert!(leaves(SERVER, "https://galaius.example:8443/"));
        assert!(leaves(SERVER, "https://sign.example/auth?scope=a|b&claims=it's^2"));
        assert!(leaves("http://127.0.0.1:8817", "https://127.0.0.1/x"));
        for refused in [
            "http://accounts.google.com/",
            "https://galaius.example/plateform/",
            "https://GALAIUS.example/v1/auth/window",
            "https://galaius.example:443/v1/auth/window",
            "https://galaius.example:0443/v1/auth/window",
            "https://galaius.example:/v1/auth/window",
            "https://galaius.example./v1/auth/window",
            "https://Galaius.example.:443/api/auth/google/start",
            "https://galaius.example/api/auth/google/start",
            "mailto:someone@example.org",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "HTTPS://accounts.google.com/",
            "https://",
            "https:///etc/passwd",
            "https://accounts.google.com@evil.example/",
            "https://evil.example\\@accounts.google.com/",
            "https://accounts.google.com/a b",
            "https://accounts.google.com/\n",
            "https://accounts.google.com/$(x)`id`",
            "-https://accounts.google.com/",
        ] {
            assert!(!leaves(SERVER, refused), "{refused}");
        }
        assert!(!leaves(SERVER, &format!("https://a.example/{}", "a".repeat(8192))));
        let page = "https://galaius.example/plateform/";
        let says = |key: &str| format!(r#"{{"kind":"browse","url":"https://a.example/","ask":"one","key":"{key}"}}"#);
        assert_eq!(said(SERVER, "k", page, &says("k")), Some(Said::Browse { url: "https://a.example/".into(), ask: "one".into() }));
        assert_eq!(said(SERVER, "k", page, &says("other")), None);
        assert_eq!(said(SERVER, "k", "https://a.example/", &says("k")), None);
        assert_eq!(said(SERVER, "k", "about:blank", &says("k")), None);
    }

    #[test]
    fn the_platform_stays_google_signs_in_through_the_browser_and_the_rest_leaves() {
        assert_eq!(goes(SERVER, "https://galaius.example/plateform/#chat"), Goes::Stay);
        assert_eq!(goes(SERVER, "https://GALAIUS.example/v1/auth/window/enter"), Goes::Stay);
        assert_eq!(goes(SERVER, "blob:https://galaius.example/1b2c"), Goes::Stay);
        assert_eq!(goes(SERVER, "about:blank"), Goes::Stay);
        assert_eq!(goes(SERVER, "https://galaius.example/plateform/api/auth/google/start?next=/"), Goes::SignIn);
        assert_eq!(goes(SERVER, "https://accounts.google.com/o/oauth2/v2/auth?client_id=1"), Goes::Browser);
        assert_eq!(goes(SERVER, "mailto:someone@example.org"), Goes::Browser);
        // A look-alike host, the same host on another port, a user-info trick: none is the platform.
        assert_eq!(goes(SERVER, "https://galaius.example.evil.test/"), Goes::Browser);
        assert_eq!(goes(SERVER, "https://galaius.example:8443/"), Goes::Browser);
        assert_eq!(goes(SERVER, "https://galaius.example@evil.test/"), Goes::Browser);
        assert_eq!(goes(SERVER, "javascript:alert(1)"), Goes::Nowhere);
        assert_eq!(goes(SERVER, "file:///etc/passwd"), Goes::Nowhere);
    }

    #[test]
    fn a_port_is_asked_by_the_platforms_page_alone_and_with_nothing_else() {
        let server = "https://app.example";
        let asks = |from: &str, message: &str| said(server, "KEY", from, message);
        for (kind, said) in [("port", Said::Port { ask: "load-1".into() }), ("shut", Said::Shut { ask: "load-1".into() })] {
            let message = format!(r#"{{"kind":"{kind}","ask":"load-1","key":"KEY"}}"#);
            assert_eq!(asks("https://app.example/x", &message), Some(said));
            // Another site's page, the app's own cards, a frame that holds no key, a name no press of ours has.
            assert_eq!([asks("https://evil.example/", &message), asks("about:blank", &message)], [None, None]);
            assert_eq!(asks("https://app.example/x", &message.replace(r#","key":"KEY""#, "")), None);
            assert_eq!(asks("https://app.example/x", &message.replace("load-1", &"x".repeat(65))), None);
        }
    }

    #[test]
    fn a_page_says_only_what_its_kind_may() {
        let page = "https://galaius.example/plateform/";
        assert_eq!(
            said(SERVER, "k1", page, r#"{"kind":"page","gate":true,"theme":"dark","key":"k1"}"#),
            Some(Said::Page { gate: true, theme: Some("dark".into()), lang: None })
        );
        assert_eq!(
            said(SERVER, "k1", page, r##"{"key":"k1","kind":"notify","title":"Fini","link":"#chat/abc"}"##),
            Some(Said::Notify { title: "Fini".into(), body: String::new(), link: Some("#chat/abc".into()), ask: None })
        );
        // One the page wants an answer about names it, in a name no longer than ours are.
        let asked = |ask: &str| said(SERVER, "k1", page, &format!(r#"{{"key":"k1","kind":"notify","title":"Fini","ask":"{ask}"}}"#));
        assert!(matches!(asked("load-1"), Some(Said::Notify { ask: Some(ask), .. }) if ask == "load-1"));
        assert_eq!(asked(&"x".repeat(65)), None);
        // The app's acts are its own pages' alone; a page of the platform, or anyone else's, never asks for them.
        assert_eq!(said(SERVER, "k1", page, r#"{"kind":"password","key":"k1"}"#), None);
        assert_eq!(said(SERVER, "k1", "about:blank", r#"{"kind":"retry"}"#), Some(Said::Retry));
        assert_eq!(said(SERVER, "k1", "about:blank", r#"{"kind":"notify","title":"x","key":"k1"}"#), None);
        assert_eq!(said(SERVER, "k1", "https://evil.test/", r#"{"kind":"page","key":"k1"}"#), None);
        assert_eq!(said(SERVER, "k1", page, "not json"), None);
    }

    #[test]
    fn a_frame_inside_the_platform_page_says_nothing() {
        // The web view names the page drawn for every message: a frame's word comes « from » the platform too. It
        // holds no key: it neither ends his session (« the sign-in card is drawn ») nor shows a notification.
        let page = "https://galaius.example/plateform/";
        assert_eq!(said(SERVER, "k1", page, r#"{"kind":"page","gate":true}"#), None);
        assert_eq!(said(SERVER, "k1", page, r#"{"kind":"page","gate":true,"key":""}"#), None);
        assert_eq!(said(SERVER, "k1", page, r#"{"kind":"notify","title":"Fini","key":"k2"}"#), None);
        assert_eq!(said(SERVER, "k1", page, r#"{"kind":"startpc","key":"k1"}"#), Some(Said::Startpc));
        for (from, key) in [(page, "k2"), ("about:blank", "k1"), ("https://elsewhere.example/", "k1")] {
            assert_eq!(said(SERVER, "k1", from, &format!(r#"{{"kind":"startpc","key":"{key}"}}"#)), None);
        }
        assert_eq!(said(SERVER, "k1", page, r##"{"kind":"place","place":"#data"}"##), None);
        assert_eq!(said(SERVER, "k1", page, r##"{"kind":"place","place":"#data","key":"k1"}"##), Some(Said::Place { place: "#data".into() }));
        assert_eq!(said(SERVER, "", page, r#"{"kind":"page","key":""}"#), None);
    }

    #[test]
    fn only_the_servers_own_cookie_under_the_name_it_gave_is_his_session() {
        let own = [("theme", Some("galaius.example"), "dark"), ("__Host-galaius_session", Some("galaius.example"), "his")];
        assert_eq!(held_session(SERVER, "__Host-galaius_session", own), Some("his"));
        assert_eq!(held_session(SERVER, "__Host-galaius_session", [("__Host-galaius_session", None, "his")]), Some("his"));
        assert_eq!(held_session("http://127.0.0.1:8817", "galaius_local_session", [("galaius_local_session", Some("127.0.0.1"), "his")]), Some("his"));
        assert_eq!(held_session("http://[::1]:8817", "galaius_local_session", [("galaius_local_session", Some("[::1]"), "his")]), Some("his"));
        // Another site's cookie named like ours, first in the jar: never taken, the server's own still is.
        let mixed = [("__Host-galaius_session", Some("evil.test"), "theirs"), ("__Host-galaius_session", Some("galaius.example"), "his")];
        assert_eq!(held_session(SERVER, "__Host-galaius_session", mixed), Some("his"));
        assert_eq!(held_session(SERVER, "__Host-galaius_session", [("__Host-galaius_session", Some("evil.test"), "theirs")]), None);
        // A cookie for the whole domain (a sibling host can set one), a look-alike host, another of the server's names.
        assert_eq!(held_session(SERVER, "__Secure-galaius_session", [("__Secure-galaius_session", Some(".galaius.example"), "theirs")]), None);
        assert_eq!(held_session(SERVER, "__Host-galaius_session", [("__Host-galaius_session", Some("galaius.example.evil.test"), "theirs")]), None);
        assert_eq!(held_session(SERVER, "__Host-galaius_session", [("__Secure-galaius_session", Some("galaius.example"), "theirs")]), None);
        assert_eq!(held_session(SERVER, "__Host-galaius_session", [("__Host-galaius_session", Some("galaius.example"), "")]), None);
        assert_eq!(held_session(SERVER, "", [("", Some("galaius.example"), "theirs")]), None);
    }

    #[test]
    fn a_session_typed_into_the_servers_card_is_among_the_cookies_of_its_very_host_that_no_script_reads() {
        let held = [
            ("theme", Some("galaius.example"), "dark", false),
            ("__Host-galaius_session", Some("galaius.example"), "his-session-token", true),
            ("__Host-galaius_session", Some("evil.test"), "their-session-token", true),
            ("__Secure-galaius_session", Some(".galaius.example"), "a-sibling-hosts-token", true),
            ("empty", Some("galaius.example"), "", true),
            ("odd", Some("galaius.example"), "two words\r\nx-other: 1", true),
        ];
        assert_eq!(may_be_session(SERVER, held), [("__Host-galaius_session", "his-session-token")]);
        assert_eq!(
            may_be_session("http://127.0.0.1:8817", [("galaius_local_session", None, "his-session-token", true)]),
            [("galaius_local_session", "his-session-token")]
        );
        // Never more of them than a card's sign-in leaves: the door is not asked about a jar's worth of values.
        let many: Vec<_> = (0..40).map(|_| ("n", Some("galaius.example"), "some-value", true)).collect();
        assert_eq!(may_be_session(SERVER, many).len(), PROBED);
    }

    #[test]
    fn his_session_is_the_cookie_the_door_sends_back_under_the_very_name_the_web_view_holds_it() {
        let sent = ["__Host-galaius_session_look=\"\"; Max-Age=0; Path=/", "__Host-galaius_session=his-session-token; HttpOnly; Path=/; SameSite=lax; Secure"];
        assert!(door_took("__Host-galaius_session", "his-session-token", sent));
        assert!(door_took("galaius_local_session", "his-session-token", ["galaius_local_session=\"his-session-token\"; Path=/"]));
        // A dead or look-only session: the door sends nothing back. Another value: not this cookie.
        assert!(!door_took("__Host-galaius_session", "his-session-token", []));
        assert!(!door_took("__Host-galaius_session", "his-session-token", ["__Host-galaius_session=another-token; Path=/"]));
        // A live session held under another name is not the one the platform page runs with: never kept in its place.
        assert!(!door_took("planted", "their-session-token", ["__Host-galaius_session=their-session-token; Path=/"]));
        assert!(!door_took("", "", ["=; Path=/"]));
    }

    #[test]
    fn a_redirect_nothing_of_his_started_is_not_asked() {
        assert!(asked(false, true, false), "his press");
        assert!(asked(true, false, true), "the server's redirect of an address he pressed");
        assert!(!asked(false, false, true), "a redirect of an address a frame or the app itself asked");
        assert!(!asked(true, false, false), "a frame's own ask, after a press elsewhere");
    }

    #[test]
    fn the_servers_installer_of_the_app_is_told_apart() {
        assert!(installer(SERVER, "https://galaius.example/install/desktop/linux"));
        assert!(installer(SERVER, "https://galaius.example/install/native/galaius-desktop_0.3.0+20270101000000_amd64.deb"));
        assert!(!installer(SERVER, "https://galaius.example/install/native/galaius_window-0.1.0-py3-none-linux_x86_64.whl"));
        assert!(!installer(SERVER, "https://galaius.example/plateform/files/install/desktop/linux"));
        assert!(!installer(SERVER, "https://evil.test/install/desktop/linux"));
        // However the address is written.
        assert!(installer(SERVER, "https://galaius.example/install/native/galaius%2Ddesktop_0.3.0_amd64.deb"));
        assert!(installer(SERVER, "https://galaius.example/install/%64esktop/linux"));
        assert!(!installer(SERVER, "https://galaius.example/install/native/galaius%5Fwindow-0.1.0-py3-none-linux_x86_64.whl"));
    }

    #[test]
    fn a_notification_opens_a_place_never_an_address() {
        assert_eq!(place(Some("#chat?run=1b2c-3d")).as_deref(), Some("chat?run=1b2c-3d"));
        assert_eq!(place(Some("workflows?workflow=a&workspace=b")).as_deref(), Some("workflows?workflow=a&workspace=b"));
        // As a form writes it: every project is `*`, a space `+`.
        assert_eq!(place(Some("#chat?project=*&file=a+b&run=1b2c")).as_deref(), Some("chat?project=*&file=a+b&run=1b2c"));
        assert_eq!(place(Some("#javascript:alert(1)")), None);
        assert_eq!(place(Some("#//evil.test/x")), None);
        assert_eq!(place(Some("#chat\"onload=")), None);
        assert_eq!(place(Some("#")), None);
        assert_eq!(place(None), None);
    }

    #[test]
    fn a_starts_word_may_name_a_place() {
        for place in [Some("chat?run=1b2c"), None] {
            assert_eq!(word_place(&place_word(place)).as_deref(), place);
        }
        assert_eq!(word_place("galaius://elsewhere#chat"), None);
        assert_eq!(word_place("https://galaius.example"), None);
        assert_eq!(word_place(""), None);
    }

    #[test]
    fn a_later_commit_of_the_same_numbers_is_newer() {
        assert!(newer("0.2.0+20261220120000", "0.1.0+20261210014804"));
        assert!(newer("0.2.0+20261221000000", "0.2.0+20261220120000"));
        assert!(!newer("0.2.0+20261220120000", "0.2.0+20261220120000"));
        assert!(!newer("0.1.0+20270101000000", "0.2.0"));
        assert!(!newer("latest", "0.2.0"));
        assert!(newer("0.2.0", "built by hand"));
    }

    #[test]
    fn an_installers_name_carries_its_version() {
        assert_eq!(installer_version("galaius-desktop_0.2.0+20261220120000_amd64.deb"), Some("0.2.0+20261220120000"));
        assert_eq!(installer_version("galaius-desktop-setup-0.2.0+20261220120000.exe"), Some("0.2.0+20261220120000"));
        assert_eq!(installer_version("galaius-desktop_latest_amd64.deb"), None);
        assert_eq!(installer_version("other_0.2.0_amd64.deb"), None);
    }
}
