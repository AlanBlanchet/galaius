//! What a step does to the page and reads of it (`galaius.browser.state`, `galaius.server.capture`).

use std::collections::HashSet;
use std::time::Duration;

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use serde_json::{json, Value};

use super::session::{Fault, Session};
use super::value::{argument, first, plain, quoted};

/// What a page moves on by itself is waited for this long (`settle._WALL_CLOCK_CAP`).
const SETTLED_WITHIN: Duration = Duration::from_secs(2);
/// A finite animation, in milliseconds (`settle._ANIMATION_TIMEOUT_MS`).
const ANIMATED_WITHIN: u64 = 1000;
/// How often, and how long apart, a page changing under a read is read again.
const ARRIVALS: usize = 5;
const ARRIVING: Duration = Duration::from_millis(100);
/// Characters of a page's text kept (`state._TEXT_CAP`).
const TEXT_MAX: usize = 2000;
/// Words of a change told (`state._diff_text_and_focus`).
const WORDS: usize = 20;

/// What a step's effect is told by: the page before and after it.
#[derive(Debug, Default)]
pub struct Seen {
    pub url: String,
    pub title: String,
    pub text: String,
    focus: Option<String>,
}

impl Seen {
    /// What changed from this to `after` (`StateChange.compute`).
    pub fn changed(&self, after: &Self) -> String {
        let mut parts = Vec::new();
        let mut moved = |what: &str, was: &str, now: &str| {
            if was != now {
                parts.push(format!("{what}: {was} -> {now}"));
            }
        };
        moved("URL", &self.url, &after.url);
        moved("Title", &self.title, &after.title);
        moved("Focus", self.focus.as_deref().unwrap_or("None"), after.focus.as_deref().unwrap_or("None"));
        for (what, of, without) in [("New text", after, self), ("Removed text", self, after)] {
            let mut told: HashSet<&str> = without.text.split_whitespace().collect();
            let words: Vec<&str> = of.text.split_whitespace().filter(|word| told.insert(word)).take(WORDS).collect();
            if !words.is_empty() {
                parts.push(format!("{what}: {}", words.join(" ")));
            }
        }
        parts.join("\n")
    }
}

/// Playwright's selector for an accessible name, a role when one is given (`get_by_role`, `get_by_text`).
pub fn by_name(name: &str, role: Option<&str>, exact: bool) -> String {
    let end = if exact { 's' } else { 'i' };
    match role {
        Some(role) => format!("internal:role={role}[name=\"{}\"{end}]", name.replace('\\', "\\\\").replace('"', "\\\"")),
        None => format!("internal:text={}{end}", Value::from(name)),
    }
}

fn nth(selector: &str, index: u64) -> String {
    format!("{selector} >> nth={index}")
}

/// Seconds of a duration as steps write it: "3", "8s", "1500ms", "1m"; None: it is a selector.
fn duration(said: &str) -> Option<Duration> {
    let said = said.trim().to_ascii_lowercase();
    let (number, unit) = said.split_at(said.find(|letter: char| !letter.is_ascii_digit() && letter != '.').unwrap_or(said.len()));
    let whole = |part: &str| !part.is_empty() && part.bytes().all(|digit| digit.is_ascii_digit());
    if !number.split_once('.').map_or_else(|| whole(number), |(units, part)| whole(units) && whole(part)) {
        return None;
    }
    let unit = match unit.trim_start() {
        "ms" => 0.001,
        "s" | "" => 1.0,
        "m" => 60.0,
        _ => return None,
    };
    Duration::try_from_secs_f64(number.parse::<f64>().ok()? * unit).ok()
}

impl Session {
    pub fn timeout(&self) -> Result<u64, Fault> {
        self.settings().map(|settings| settings.timeout)
    }

    /// Asks the page's main frame.
    pub fn frame(&mut self, method: &str, params: &Value, api: &str) -> Result<Value, Fault> {
        let (_, frame) = self.page()?;
        self.ask(&frame, method, params, api)
    }

    /// Asks the page itself: its mouse, its keyboard, a capture.
    pub fn on_page(&mut self, method: &str, params: &Value, api: &str) -> Result<Value, Fault> {
        let (page, _) = self.page()?;
        self.ask(&page, method, params, api)
    }

    /// What `script` answers, in the driver's form of it.
    pub fn evaluate(&mut self, script: &str, with: &Value) -> Result<Value, Fault> {
        Ok(self.frame("evaluateExpression", &json!({"expression": script, "arg": argument(with)}), "Page.evaluate")?["value"].take())
    }

    pub fn goto(&mut self, url: &str) -> Result<(), Fault> {
        let timeout = self.timeout()?;
        self.goto_within(url, timeout)
    }

    pub fn goto_within(&mut self, url: &str, timeout: u64) -> Result<(), Fault> {
        self.frame("goto", &json!({"url": url, "timeout": timeout}), "Page.goto").map(drop)
    }

    pub fn title(&mut self) -> Result<String, Fault> {
        Ok(self.frame("title", &json!({}), "Page.title")?["value"].as_str().unwrap_or_default().to_owned())
    }

    /// The title of a page that may be on its way to another, as one that did not open is to the browser's own.
    fn arrived_title(&mut self) -> Result<String, Fault> {
        for _ in 0..ARRIVALS {
            match self.title() {
                Err(Fault::Refused { text, .. }) if text.contains("Execution context was destroyed") => self.pause(ARRIVING)?,
                told => return told,
            }
        }
        self.title()
    }

    /// Waits, a little, for the page to stop moving: what is read after it is what stays (`settle_page`).
    fn settle(&mut self) -> Result<(), Fault> {
        let script = self.settings()?.scripts.settle.clone();
        let (_, frame) = self.page()?;
        let params = json!({"expression": script, "arg": argument(&Value::Null)});
        forgiven(self.ask_within(&frame, "evaluateExpression", &params, "Page.evaluate", Some(SETTLED_WITHIN)).map(drop))
    }

    /// The same for finite animations alone (`settle_animations`).
    pub fn settle_animations(&mut self) -> Result<(), Fault> {
        let script = self.settings()?.scripts.animations.clone();
        let params = json!({"expression": script, "timeout": ANIMATED_WITHIN, "arg": argument(&Value::Null)});
        forgiven(self.frame("waitForFunction", &params, "Page.wait_for_function").map(drop))
    }

    /// The page as a report tells it, and its picture when `pictured` (`PageState.capture`).
    pub fn see(&mut self, pictured: bool) -> Result<(Seen, Vec<u8>), Fault> {
        self.see_in(None, pictured)
    }

    /// The same, its text that of the first element `scope` matches, which is brought into view: refused when there is none.
    pub fn see_in(&mut self, scope: Option<&str>, pictured: bool) -> Result<(Seen, Vec<u8>), Fault> {
        self.ensure()?;
        let title = self.arrived_title()?;
        let url = self.url().unwrap_or_default();
        self.settle()?;
        let scope = scope.map(|scope| nth(scope, 0));
        let png = match &scope {
            Some(scope) => self.element_shot(scope)?,
            None if pictured => self.screenshot()?,
            None => Vec::new(),
        };
        let scripts = &self.settings()?.scripts;
        let (visible, focus) = (scripts.visible_text.clone(), scripts.focus.clone());
        let read = match &scope {
            Some(scope) => self.on_element(scope, &visible, &json!({"cap": TEXT_MAX})),
            None => self.evaluate(&visible, &json!({"cap": TEXT_MAX})),
        };
        let text = match read {
            Err(Fault::Stopped) => return Err(Fault::Stopped),
            Err(_) => {
                let params = json!({"selector": scope.as_deref().unwrap_or("body"), "timeout": self.timeout()?});
                self.frame("innerText", &params, "Page.inner_text").map(|answer| answer["value"].as_str().unwrap_or_default().to_owned())
            }
            Ok(answer) => Ok(answer["s"].as_str().unwrap_or_default().to_owned()),
        };
        let text = unless_stopped(text, String::new())?;
        let focused = unless_stopped(self.evaluate(&focus, &Value::Null), Value::Null)?;
        let focused = plain(&focused);
        let said = |at: usize| focused[at].as_str().filter(|text| !text.is_empty());
        let focus = said(0).map(|tag| format!("{tag}({})", said(1).or(said(2)).unwrap_or_default()));
        Ok((Seen { url, title, text: first(&text, TEXT_MAX).to_owned(), focus }, png))
    }

    pub fn screenshot(&mut self) -> Result<Vec<u8>, Fault> {
        let timeout = self.timeout()?;
        let answer = self.on_page("screenshot", &json!({"type": "png", "timeout": timeout}), "Page.screenshot")?;
        pixels(&answer, "Page.screenshot")
    }

    /// The same once the page stopped moving.
    pub fn settled_shot(&mut self, selector: &str) -> Result<Vec<u8>, Fault> {
        self.settle()?;
        self.element_shot(selector)
    }

    /// What the one element `selector` means is: its tag, its words, its box.
    pub fn portrait(&mut self, selector: &str) -> Result<String, Fault> {
        let found = plain(&self.on_element(selector, "e => [e.tagName.toLowerCase(), e.innerText === undefined ? null : e.innerText]", &Value::Null)?);
        let Some(text) = found[1].as_str() else { return Err(Fault::Said("Locator.inner_text: Error: Node is not an HTMLElement".to_owned())) };
        let mut said = format!("{}: {}", found[0].as_str().unwrap_or_default(), quoted(first(text, 200)));
        if let Some((x, y, width, height)) = self.boxed(selector, false)? {
            said.push_str(&format!(" ({width:.0}x{height:.0} at {x:.0},{y:.0})"));
        }
        Ok(said)
    }

    /// The middle of the first element `selector` matches, brought into view; None: it has no box.
    pub fn centre(&mut self, selector: &str) -> Result<Option<(f64, f64)>, Fault> {
        Ok(self.boxed(&nth(selector, 0), true)?.map(|(x, y, width, height)| (x + width / 2.0, y + height / 2.0)))
    }

    fn boxed(&mut self, selector: &str, into_view: bool) -> Result<Option<(f64, f64, f64, f64)>, Fault> {
        let (timeout, api) = (self.timeout()?, if into_view { "Locator.scroll_into_view_if_needed" } else { "Locator.bounding_box" });
        let found = self.frame("waitForSelector", &json!({"selector": selector, "strict": true, "state": "attached", "timeout": timeout}), api)?;
        let element = found["element"]["guid"].as_str().unwrap_or_default().to_owned();
        let shown = if into_view { self.ask(&element, "scrollIntoViewIfNeeded", &json!({"timeout": timeout}), api).map(drop) } else { Ok(()) };
        let found = shown.and_then(|()| self.ask(&element, "boundingBox", &json!({}), "Locator.bounding_box"));
        unless_stopped(self.ask(&element, "dispose", &json!({}), api), Value::Null)?;
        let place = found?["value"].take();
        Ok((|| Some((place["x"].as_f64()?, place["y"].as_f64()?, place["width"].as_f64()?, place["height"].as_f64()?)))())
    }

    /// A line to the browser's own protocol on this page (`BrowserContext.new_cdp_session`).
    pub fn protocol(&mut self) -> Result<String, Fault> {
        let (page, _) = self.page()?;
        let context = self.context_guid()?;
        let opened = self.ask(&context, "newCDPSession", &json!({"page": {"guid": page}}), "BrowserContext.new_cdp_session")?;
        opened["session"]["guid"].as_str().map(str::to_owned).ok_or_else(super::session::closed)
    }

    /// The picture of the one element `selector` means (`Locator.screenshot`).
    fn element_shot(&mut self, selector: &str) -> Result<Vec<u8>, Fault> {
        const API: &str = "Locator.screenshot";
        let timeout = self.timeout()?;
        let found = self.frame("waitForSelector", &json!({"selector": selector, "strict": true, "state": "attached", "timeout": timeout}), API)?;
        let element = found["element"]["guid"].as_str().unwrap_or_default().to_owned();
        let answer = self.ask(&element, "screenshot", &json!({"type": "png", "timeout": timeout}), API);
        unless_stopped(self.ask(&element, "dispose", &json!({}), API), Value::Null)?;
        pixels(&answer?, API)
    }

    /// What `script` answers of the one element `selector` means, in the driver's form of it.
    fn on_element(&mut self, selector: &str, script: &str, with: &Value) -> Result<Value, Fault> {
        let params = json!({"selector": selector, "strict": true, "timeout": self.timeout()?, "expression": script, "arg": argument(with)});
        Ok(self.frame("evalOnSelector", &params, "Locator.evaluate")?["value"].take())
    }

    /// A step's `wait`: a load state, a duration, or a selector waited for until it shows (`capture._wait`).
    pub fn wait(&mut self, condition: &str) -> Result<(), Fault> {
        let timeout = self.timeout()?;
        if matches!(condition, "networkidle" | "domcontentloaded" | "load") {
            let (_, frame) = self.page()?;
            let reached = self.until(Duration::from_millis(timeout), |live| {
                live.driver.object(&frame)["loadStates"].as_array()?.iter().any(|state| state == condition).then_some(())
            })?;
            let late = || Fault::Refused { late: true, text: format!("Page.wait_for_load_state: Timeout {timeout}ms exceeded.") };
            return reached.ok_or_else(late);
        }
        match duration(condition) {
            Some(pause) => self.pause(pause),
            None => self.wait_for(condition, "visible", timeout),
        }
    }

    pub fn wait_for(&mut self, selector: &str, state: &str, timeout: u64) -> Result<(), Fault> {
        self.frame("waitForSelector", &json!({"selector": selector, "timeout": timeout, "state": state}), "Page.wait_for_selector").map(drop)
    }

    pub fn count(&mut self, selector: &str) -> Result<u64, Fault> {
        Ok(self.frame("queryCount", &json!({"selector": selector}), "Locator.count")?["value"].as_u64().unwrap_or_default())
    }

    fn visible(&mut self, selector: &str) -> Result<bool, Fault> {
        let timeout = self.timeout()?;
        Ok(self.frame("isVisible", &json!({"selector": selector, "strict": true, "timeout": timeout}), "Locator.is_visible")?["value"] == true)
    }

    pub fn click(&mut self, selector: &str, button: &str) -> Result<(), Fault> {
        let timeout = self.timeout()?;
        self.frame("click", &json!({"selector": selector, "button": button, "strict": true, "timeout": timeout}), "Locator.click").map(drop)
    }

    /// Clicks the first visible of what `selector` matches (`models._click_selector`).
    pub fn click_first(&mut self, selector: &str, button: &str) -> Result<(), Fault> {
        let count = self.count(selector)?;
        if count == 0 {
            let candidates = unless_stopped(self.candidates(), String::new())?;
            return Err(Fault::Said(format!(
                "no element matches {} (0 matched) — nothing was clicked.{candidates}\nOr re-scan: get_page_state / \
                 get_interactive_elements return the page's current elements as refs.",
                quoted(selector)
            )));
        }
        if count == 1 {
            return self.click(selector, button);
        }
        for index in 0..count {
            let one = nth(selector, index);
            if self.visible(&one)? {
                return self.click(&one, button);
            }
        }
        self.click(&nth(selector, 0), button)
    }

    fn candidates(&mut self) -> Result<String, Fault> {
        let script = self.settings()?.scripts.closest.clone();
        let found = plain(&self.evaluate(&script, &Value::Null)?);
        let said = |each: &Value, key: &str| each[key].as_str().unwrap_or_default().to_owned();
        let lines: Vec<String> =
            found.as_array().into_iter().flatten().map(|each| format!("  <{}> {} — try {}", said(each, "tag"), quoted(&said(each, "name")), quoted(&said(each, "selector")))).collect();
        Ok(if lines.is_empty() { String::new() } else { format!("\nClosest candidates on the page now:\n{}", lines.join("\n")) })
    }

    /// The one element a name (and a role) means, or what to do about there being none or several (`dispatch._named_locator`).
    pub fn named(&mut self, name: &str, role: Option<&str>) -> Result<String, Fault> {
        let locator = by_name(name, role, false);
        let target = format!("name={}{}", quoted(name), role.map(|role| format!(" role={}", quoted(role))).unwrap_or_default());
        let count = self.count(&locator)?;
        if count == 0 {
            return Err(Fault::Said(format!("No element matches {target}. Check the name/role, or use a `ref` from get_interactive_elements.")));
        }
        if count == 1 {
            return Ok(locator);
        }
        let exact = by_name(name, role, true);
        if self.count(&exact)? == 1 {
            return Ok(exact);
        }
        let mut shown = Vec::new();
        for index in 0..count {
            if self.visible(&nth(&locator, index))? {
                shown.push(index);
            }
        }
        if let [only] = shown.as_slice() {
            return Ok(nth(&locator, *only));
        }
        let mut lines = Vec::new();
        for index in 0..count.min(5) {
            let params = json!({
                "selector": nth(&locator, index), "strict": true, "timeout": 500, "arg": argument(&Value::Null),
                "expression": "e => [e.tagName.toLowerCase(), e.innerText || '']",
            });
            let found = unless_stopped(self.frame("evalOnSelector", &params, "Locator.evaluate"), Value::Null)?;
            let found = plain(&found["value"]);
            lines.push(match (found[0].as_str(), found[1].as_str()) {
                (Some(tag), Some(text)) => {
                    let text = text.split_whitespace().collect::<Vec<_>>().join(" ");
                    format!("  [{index}] <{tag}> {}{}", quoted(first(&text, 50)), if shown.contains(&index) { "" } else { " (hidden)" })
                }
                _ => format!("  [{index}] (could not inspect)"),
            });
        }
        let more = if count > 5 { format!("\n  … and {} more", count - 5) } else { String::new() };
        Err(Fault::Said(format!(
            "{count} elements match {target} — ambiguous. Matches:\n{}{more}\nUse a `ref` from get_interactive_elements, or a more specific \
             `name`/`selector`.",
            lines.join("\n")
        )))
    }

    /// The page at the moment a wait gave up (`dispatch._final_state_digest`).
    pub fn digest(&mut self) -> Result<String, Fault> {
        let script = self.settings()?.scripts.page_text.clone();
        let url = self.url().unwrap_or_default();
        let read = self.title().and_then(|title| Ok((title, self.evaluate(&script, &Value::Null)?)));
        Ok(match read {
            Err(Fault::Stopped) => return Err(Fault::Stopped),
            Err(fault) => format!("(could not read page state: {})", fault.text()),
            Ok((title, text)) => {
                let text = text["s"].as_str().unwrap_or_default();
                let cut = first(text, 200);
                format!("Page state: {} @ {url} — {}", quoted(&title), quoted(&if cut.len() < text.len() { format!("{cut}…") } else { text.to_owned() }))
            }
        })
    }
}

fn pixels(answer: &Value, api: &str) -> Result<Vec<u8>, Fault> {
    STANDARD.decode(answer["binary"].as_str().unwrap_or_default()).map_err(|error| Fault::Said(format!("{api}: {error}")))
}

/// `result`, a refusal of the page read as `otherwise`.
pub fn unless_stopped<T>(result: Result<T, Fault>, otherwise: T) -> Result<T, Fault> {
    match result {
        Err(Fault::Stopped) => Err(Fault::Stopped),
        other => Ok(other.unwrap_or(otherwise)),
    }
}

fn forgiven(result: Result<(), Fault>) -> Result<(), Fault> {
    unless_stopped(result, ())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_wait_is_a_duration_or_a_selector() {
        for (said, millis) in [("3", 3000), ("8s", 8000), (" 1500 ms ", 1500), ("1m", 60_000), ("1.5S", 1500)] {
            assert_eq!(duration(said), Some(Duration::from_millis(millis)), "{said}");
        }
        for said in ["#go", "", "1.", ".5", "3 seconds", "1.2.3", "s", "-1"] {
            assert_eq!(duration(said), None, "{said}");
        }
    }

    #[test]
    fn a_name_is_playwright_s_selector() {
        assert_eq!(by_name("Go now", None, false), "internal:text=\"Go now\"i");
        assert_eq!(by_name("a\"b\\", Some("button"), true), "internal:role=button[name=\"a\\\"b\\\\\"s]");
    }

    #[test]
    fn a_change_says_what_moved_and_which_words_came_and_went() {
        let before = Seen { url: "a".into(), title: "T".into(), text: "one two".into(), focus: None };
        let after = Seen { url: "b".into(), title: "T".into(), text: "two three three".into(), focus: Some("INPUT(i)".into()) };
        assert_eq!(before.changed(&after), "URL: a -> b\nFocus: None -> INPUT(i)\nNew text: three\nRemoved text: one");
        assert_eq!(before.changed(&before), "");
    }
}
