//! The steps of `run_actions` answered here (`galaius.actions`), and their report.  A call holding any other step, or written
//! otherwise than these, is the Python server's: it runs them all, or says what is wrong with it.

use std::path::PathBuf;
use std::time::{Duration, Instant};

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use serde::Deserialize;
use serde_json::{json, Map, Value};

use super::page::by_name;
use super::picture::Framing;
use super::session::{Fault, Session};
use super::value::{first, float_text, number_text, quoted, rendered};

/// Characters of a script's answer told (`dispatch._JS_RESULT_CAP`).
const ANSWER_MAX: usize = 4000;
/// Pictures one reply carries (`pictures.MAX_PICTURES`).
const PICTURES_MAX: usize = 12;

fn yes() -> bool {
    true
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Button {
    #[default]
    Left,
    Right,
    Middle,
}

impl Button {
    fn name(self) -> &'static str {
        match self {
            Self::Left => "left",
            Self::Right => "right",
            Self::Middle => "middle",
        }
    }
}

#[derive(Debug, Clone, Copy, Default, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Direction {
    #[default]
    Down,
    Up,
    Left,
    Right,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
enum State {
    #[default]
    Visible,
    Hidden,
    Attached,
    Detached,
}

impl State {
    fn name(self) -> &'static str {
        match self {
            Self::Visible => "visible",
            Self::Hidden => "hidden",
            Self::Attached => "attached",
            Self::Detached => "detached",
        }
    }
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Dialog {
    #[default]
    Accept,
    Dismiss,
}

/// Forced media features: "null" is one no longer forced.
#[derive(Debug, Clone, Deserialize)]
enum Motion {
    #[serde(rename = "reduce")]
    Reduce,
    #[serde(rename = "no-preference")]
    NoPreference,
    #[serde(rename = "null")]
    Unforced,
}

/// `galaius.actions.models`, the forms answered here.
#[derive(Debug, Clone, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
enum Act {
    Navigate {
        url: String,
    },
    #[serde(alias = "eval_js")]
    EvaluateJs {
        #[serde(alias = "code")]
        script: String,
        args: Option<Value>,
    },
    Sleep {
        #[serde(default = "one")]
        duration: f64,
    },
    Screenshot {
        selector: Option<String>,
        path: Option<String>,
        region: Option<(i64, i64, i64, i64)>,
        max_width: Option<u32>,
        #[serde(default = "yes")]
        return_image: bool,
    },
    Click {
        selector: Option<String>,
        x: Option<i64>,
        y: Option<i64>,
        name: Option<String>,
        role: Option<String>,
        #[serde(default)]
        button: Button,
    },
    Hover {
        selector: Option<String>,
        x: Option<i64>,
        y: Option<i64>,
        name: Option<String>,
        role: Option<String>,
    },
    TypeText {
        selector: Option<String>,
        name: Option<String>,
        role: Option<String>,
        text: String,
        #[serde(default = "yes")]
        clear_first: bool,
    },
    Scroll {
        selector: Option<String>,
        x: Option<i64>,
        y: Option<i64>,
        #[serde(default)]
        direction: Direction,
        #[serde(default = "three")]
        amount: u32,
    },
    KeyPress {
        key: String,
    },
    WaitFor {
        selector: Option<String>,
        text: Option<String>,
        #[serde(default)]
        state: State,
        #[serde(default = "ten_seconds")]
        timeout: u64,
    },
    EmulateDevice {
        device: Option<String>,
        width: Option<u32>,
        height: Option<u32>,
        device_scale_factor: Option<f64>,
        is_mobile: Option<bool>,
        has_touch: Option<bool>,
        user_agent: Option<String>,
        reduced_motion: Option<Motion>,
        #[serde(default)]
        reset: bool,
    },
    HandleDialog {
        #[serde(default)]
        action: Dialog,
        prompt_text: Option<String>,
    },
    UploadFile {
        selector: String,
        path: PathBuf,
    },
    Press(Press),
}

/// The pointer held down on a target, then let go (`models.PressAction`): the mouse, or a finger where the page takes touch.
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Press {
    selector: Option<String>,
    x: Option<i64>,
    y: Option<i64>,
    name: Option<String>,
    role: Option<String>,
    #[serde(default = "one")]
    hold: f64,
    #[serde(default)]
    button: Button,
    #[serde(default = "yes")]
    long_press: bool,
    move_to: Option<(i64, i64)>,
    move_at: Option<f64>,
    #[serde(default)]
    capture: bool,
    path: Option<String>,
}

fn one() -> f64 {
    1.0
}

fn three() -> u32 {
    3
}

fn ten_seconds() -> u64 {
    10_000
}

/// Whether an element or a point is named, one way and no other.
fn one_target(selector: bool, x: bool, y: bool, name: bool, role: bool) -> bool {
    matches!((selector, x, y, name), (true, false, false, false) | (false, true, true, false) if !role) || matches!((selector, x, y, name), (false, false, false, true))
}

impl Act {
    fn name(&self) -> &'static str {
        match self {
            Self::Navigate { .. } => "navigate",
            Self::EvaluateJs { .. } => "evaluate_js",
            Self::Sleep { .. } => "sleep",
            Self::Screenshot { .. } => "screenshot",
            Self::Click { .. } => "click",
            Self::Hover { .. } => "hover",
            Self::TypeText { .. } => "type_text",
            Self::Scroll { .. } => "scroll",
            Self::KeyPress { .. } => "key_press",
            Self::WaitFor { .. } => "wait_for",
            Self::EmulateDevice { .. } => "emulate_device",
            Self::HandleDialog { .. } => "handle_dialog",
            Self::UploadFile { .. } => "upload_file",
            Self::Press(_) => "press",
        }
    }

    /// Whether its fields hold together, as the Python models check them.
    fn holds(&self) -> bool {
        match self {
            Self::Sleep { duration } => *duration > 0.0 && *duration <= 300.0,
            // Of an element, cut or shrunk to no size of its own: the Python server says what of it is not said there.
            Self::Screenshot { selector, region, max_width, .. } => {
                region.is_none_or(|(_, _, width, height)| width > 0 && height > 0) && *max_width != Some(0) && (selector.is_none() || region.is_none() && max_width.is_none())
            }
            Self::UploadFile { path, .. } => path.is_absolute() && !path.is_dir(),
            Self::Press(press) => {
                one_target(press.selector.is_some(), press.x.is_some(), press.y.is_some(), press.name.is_some(), press.role.is_some())
                    && press.hold > 0.0
                    && press.hold <= 30.0
                    && press.move_at.is_none_or(|at| press.move_to.is_some() && (0.0..=press.hold).contains(&at))
            }
            Self::Click { selector, x, y, name, role, .. } | Self::Hover { selector, x, y, name, role } => {
                one_target(selector.is_some(), x.is_some(), y.is_some(), name.is_some(), role.is_some())
            }
            Self::TypeText { selector, name, role, .. } => !(selector.is_some() && name.is_some()) && (role.is_none() || name.is_some()),
            Self::Scroll { selector, x, y, amount, .. } => *amount > 0 && x.is_some() == y.is_some() && !(selector.is_some() && x.is_some()),
            Self::WaitFor { selector, text, state, timeout } => *timeout > 0 && !(selector.is_some() && text.is_some()) && (text.is_none() || *state == State::Visible),
            Self::EmulateDevice { device, width, height, reduced_motion, reset, .. } => {
                width.is_some() == height.is_some() && *width != Some(0) && *height != Some(0) && (*reset || device.is_some() || width.is_some() || reduced_motion.is_some())
            }
            _ => true,
        }
    }

    fn selector(&self) -> Option<&str> {
        match self {
            Self::Click { selector, .. } | Self::Hover { selector, .. } | Self::TypeText { selector, .. } | Self::Scroll { selector, .. } | Self::WaitFor { selector, .. } => selector.as_deref(),
            Self::UploadFile { selector, .. } => Some(selector),
            Self::Press(press) => press.selector.as_deref(),
            _ => None,
        }
    }

    /// Whether what it could not do is about an element.
    fn targets(&self) -> bool {
        matches!(self, Self::Click { .. } | Self::Hover { .. } | Self::TypeText { .. }) || self.selector().is_some()
    }
}

struct Step {
    act: Act,
    wait: Option<String>,
}

impl Step {
    fn read(said: Value) -> Option<Self> {
        let Value::Object(mut said) = said else { return None };
        said.retain(|_, value| !value.is_null()); // every field that takes null means by it that it is not given
        let empty = |key: &str| said.get(key) == Some(&"".into());
        if ["selector", "name", "role", "device", "path", "wait"].into_iter().any(empty) {
            return None;
        }
        let wait = match said.remove("wait") {
            None => None,
            Some(Value::String(wait)) => Some(wait),
            Some(_) => return None,
        };
        let act: Act = serde_json::from_value(said.into()).ok()?;
        act.holds().then_some(Self { act, wait })
    }
}

/// One call's steps, and what is waited for once they ran.
pub struct Batch {
    steps: Vec<Step>,
    wait: Option<String>,
    /// The part of the page the last lines tell of.
    scope: Option<String>,
}

/// The `navigate` tool's arguments answered here, `session` apart.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Visit {
    url: String,
    scope: Option<String>,
    wait: Option<String>,
    timeout: Option<u64>,
}

impl Visit {
    /// None: the call is the Python server's.
    pub fn read(mut said: Map<String, Value>) -> Option<Self> {
        said.retain(|_, value| !value.is_null());
        let visit: Self = serde_json::from_value(said.into()).ok()?;
        let empty = [&visit.scope, &visit.wait].into_iter().flatten().any(String::is_empty);
        (!empty).then_some(visit)
    }

    /// Goes there, and tells what the page says.
    pub fn run(&self, on: &mut Session) -> Result<String, Fault> {
        let timeout = self.timeout.map_or_else(|| on.timeout(), Ok)?;
        on.goto_within(&self.url, timeout)?;
        if let Some(wait) = &self.wait {
            on.wait(wait)?;
        }
        let (seen, _) = on.see_in(self.scope.as_deref(), false)?;
        Ok(format!("{}\n\n{}", seen.title, seen.text))
    }
}

/// One capture of a step and the part of it the step asked for.
pub struct Picture {
    png: Vec<u8>,
    framing: Framing,
}

impl Batch {
    /// `run_actions`'s arguments, `session` apart; None: the call is the Python server's.
    pub fn read(mut said: Map<String, Value>) -> Option<Self> {
        said.retain(|_, value| !value.is_null());
        let actions = match said.remove("actions")? {
            Value::String(text) => serde_json::from_str(&text).ok()?, // some clients write a list as its text
            actions => actions,
        };
        let mut worded = |name: &str| match said.remove(name) {
            None => Some(None),
            Some(Value::String(word)) if !word.is_empty() => Some(Some(word)),
            Some(_) => None,
        };
        let (wait, scope) = (worded("wait")?, worded("scope")?);
        let plain = |(name, value): (&String, &Value)| match name.as_str() {
            "allow_self" => value.is_boolean(),
            "record" => *value == false,
            "target" => *value == "browser",
            _ => false,
        };
        if !said.iter().all(plain) {
            return None;
        }
        let Value::Array(actions) = actions else { return None };
        Some(Self { steps: actions.into_iter().map(Step::read).collect::<Option<_>>()?, wait, scope })
    }

    /// Runs them all, a failed one told and passed (`_run_actions_browser`).
    pub fn run(&self, on: &mut Session) -> Result<(String, Vec<Picture>), Fault> {
        let mut run = Run { on, reports: Vec::new(), pictures: Vec::new() };
        for (index, step) in self.steps.iter().enumerate() {
            let number = index + 1;
            match run.step(number, step) {
                Ok(()) => {
                    for dialog in run.on.dialogs() {
                        run.reports.push(format!("Step {number} (dialog): {dialog}"));
                    }
                }
                Err(Fault::Stopped) => return Err(Fault::Stopped),
                Err(fault) => run.report(number, step, &format!("ERROR: {}", fault.text())),
            }
        }
        let waited = self.wait.as_ref().map_or(Ok(()), |wait| run.on.wait(wait));
        let last = match waited.and_then(|()| run.on.see_in(self.scope.as_deref(), false)) {
            Ok((seen, _)) => format!("{} — {}\n{}", seen.title, seen.url, first(&seen.text, 500)),
            Err(Fault::Stopped) => return Err(Fault::Stopped),
            Err(fault) => format!("ERROR capturing final state: {}", fault.text()),
        };
        Ok((format!("{}\n\n---\nFinal state: {last}", run.reports.join("\n")), run.pictures))
    }
}

struct Run<'a> {
    on: &'a mut Session,
    reports: Vec<String>,
    pictures: Vec<Picture>,
}

impl Run<'_> {
    fn report(&mut self, number: usize, step: &Step, said: &str) {
        self.reports.push(format!("Step {number} ({}): {said}", step.act.name()));
    }

    fn step(&mut self, number: usize, step: &Step) -> Result<(), Fault> {
        let wait = |on: &mut Session| step.wait.as_ref().map_or(Ok(()), |wait| on.wait(wait));
        match &step.act {
            Act::HandleDialog { action, prompt_text } => {
                self.on.armed = Some((*action == Dialog::Accept, prompt_text.clone()));
                let answer = prompt_text.as_ref().filter(|text| !text.is_empty()).map(|text| format!(" answering {}", quoted(text))).unwrap_or_default();
                let action = if *action == Dialog::Accept { "accept" } else { "dismiss" };
                self.report(number, step, &format!("armed: the next dialog will be {action}ed{answer}"));
                wait(self.on)
            }
            Act::Screenshot { selector: Some(selector), path, return_image, .. } => {
                wait(self.on)?;
                let said = self.element(selector, path.as_deref(), *return_image)?;
                self.report(number, step, &said);
                Ok(())
            }
            Act::Screenshot { path, region, max_width, return_image, .. } => {
                wait(self.on)?;
                let framing = Framing { region: *region, max_width: *max_width, max_height: None };
                let said = self.screenshot(framing, path.as_deref(), *return_image)?;
                self.report(number, step, &said);
                Ok(())
            }
            Act::EvaluateJs { script, args } => {
                let script = called(script, args.is_some());
                let answer = self.on.evaluate(&script, args.as_ref().unwrap_or(&Value::Null));
                let answer = answer.or_else(|fault| self.explained(&step.act, fault))?;
                wait(self.on)?;
                self.report(number, step, &answer_text(&answer));
                Ok(())
            }
            Act::EmulateDevice { .. } => {
                let said = self.emulate(&step.act)?;
                self.report(number, step, &said);
                wait(self.on)
            }
            Act::Sleep { .. } | Act::WaitFor { .. } | Act::Hover { .. } => {
                let said = match &step.act {
                    Act::Hover { name: Some(name), role, .. } => {
                        let selector = self.on.named(name, role.as_deref())?;
                        let timeout = self.on.timeout()?;
                        self.on.frame("hover", &json!({"selector": selector, "strict": true, "timeout": timeout}), "Locator.hover")?;
                        self.on.settle_animations()?;
                        "hovered".to_owned()
                    }
                    act => self.observed(act).or_else(|fault| self.explained(act, fault))?,
                };
                self.report(number, step, &said);
                wait(self.on)
            }
            act => {
                let named = match act {
                    Act::TypeText { name: Some(name), role, .. } => {
                        let selector = self.on.named(name, role.as_deref())?;
                        self.on.click(&selector, "left")?;
                        Some(selector)
                    }
                    _ => None,
                };
                let (before, _) = self.on.see(false)?;
                let mut told = String::new();
                match (act, named) {
                    (Act::Press(press), _) => told = self.press(press).or_else(|fault| self.explained(act, fault))?,
                    (Act::Click { name: Some(name), role, button, .. }, _) => {
                        let selector = self.on.named(name, role.as_deref())?;
                        self.on.click(&selector, button.name())?;
                    }
                    (Act::TypeText { text, clear_first, .. }, Some(selector)) => self.typed(&selector, text, *clear_first)?,
                    _ => self.act(act).or_else(|fault| self.explained(act, fault))?,
                }
                wait(self.on)?;
                let (after, _) = self.on.see(false)?;
                let pressed = match act {
                    Act::Click { button, .. } | Act::Press(Press { button, .. }) if *button != Button::Left => format!("{}-clicked: ", button.name()),
                    _ => String::new(),
                };
                self.report(number, step, &format!("{pressed}{}{told}", before.changed(&after)));
                Ok(())
            }
        }
    }

    /// The steps that change the page, told by what changed.
    fn act(&mut self, act: &Act) -> Result<(), Fault> {
        match act {
            Act::Navigate { url } => self.on.goto(url),
            Act::Click { selector: Some(selector), button, .. } => self.on.click_first(selector, button.name()),
            Act::Click { x, y, button, .. } => self.on.on_page("mouseClick", &json!({"x": x, "y": y, "button": button.name()}), "Mouse.click").map(drop),
            Act::TypeText { selector: Some(selector), text, clear_first, .. } => self.typed(selector, text, *clear_first),
            Act::TypeText { text, clear_first, .. } => {
                if *clear_first {
                    self.on.on_page("keyboardPress", &json!({"key": "ControlOrMeta+a"}), "Keyboard.press")?;
                }
                self.on.on_page("keyboardType", &json!({"text": text}), "Keyboard.type").map(drop)
            }
            Act::Scroll { selector, x, y, direction, amount } => {
                if let Some(selector) = selector {
                    self.hovered(selector)?;
                } else if x.is_some() {
                    self.on.on_page("mouseMove", &json!({"x": x, "y": y}), "Mouse.move")?;
                }
                let (across, down) = match direction {
                    Direction::Down => (0, 300),
                    Direction::Up => (0, -300),
                    Direction::Right => (300, 0),
                    Direction::Left => (-300, 0),
                };
                for _ in 0..*amount {
                    self.on.on_page("mouseWheel", &json!({"deltaX": across, "deltaY": down}), "Mouse.wheel")?;
                }
                Ok(())
            }
            Act::UploadFile { selector, path } => {
                if let Err(error) = std::fs::metadata(path) {
                    let number = error.raw_os_error().unwrap_or_default();
                    let said = error.to_string();
                    let said = said.split(" (os error").next().unwrap_or_default();
                    return Err(Fault::Said(format!("[Errno {number}] {said}: {}", quoted(&path.to_string_lossy()))));
                }
                let timeout = self.on.timeout()?;
                let path = path.canonicalize().unwrap_or_else(|_| path.clone());
                self.on.frame("setInputFiles", &json!({"selector": selector, "strict": true, "timeout": timeout, "localPaths": [path]}), "Locator.set_input_files").map(drop)
            }
            Act::KeyPress { key } => self.on.on_page("keyboardPress", &json!({"key": key}), "Keyboard.press").map(drop),
            _ => Ok(()),
        }
    }

    /// The steps that change nothing by themselves, told in their own words.
    fn observed(&mut self, act: &Act) -> Result<String, Fault> {
        match act {
            Act::Sleep { duration } => {
                self.on.pause(Duration::from_secs_f64(*duration))?;
                Ok(format!("waited {}s", float_text(*duration)))
            }
            Act::WaitFor { selector: Some(selector), state, timeout, .. } => {
                self.on.wait_for(selector, state.name(), *timeout)?;
                Ok(format!("'{selector}' is {}", state.name()))
            }
            Act::WaitFor { text: Some(text), timeout, .. } => {
                let script = self.on.settings()?.scripts.has_text.clone();
                let params = json!({"expression": script, "timeout": timeout, "arg": super::value::argument(&text.as_str().into())});
                self.on.frame("waitForFunction", &params, "Page.wait_for_function")?;
                Ok(format!("text {} appeared", quoted(text)))
            }
            Act::WaitFor { timeout, .. } => {
                self.on.pause(Duration::from_millis(*timeout))?;
                Ok(format!("waited {timeout}ms (no condition given)"))
            }
            Act::Hover { selector, x, y, .. } => {
                match selector {
                    Some(selector) => self.hovered(selector)?,
                    None => self.on.on_page("mouseMove", &json!({"x": x, "y": y}), "Mouse.move").map(drop)?,
                }
                self.on.settle_animations()?;
                Ok("hovered".to_owned())
            }
            _ => Ok(String::new()),
        }
    }

    fn hovered(&mut self, selector: &str) -> Result<(), Fault> {
        let timeout = self.on.timeout()?;
        self.on.frame("hover", &json!({"selector": selector, "timeout": timeout}), "Page.hover").map(drop)
    }

    fn typed(&mut self, selector: &str, text: &str, clear_first: bool) -> Result<(), Fault> {
        let timeout = self.on.timeout()?;
        let mut params = json!({"selector": selector, "strict": true, "timeout": timeout});
        let (method, field, api) = if clear_first { ("fill", "value", "Locator.fill") } else { ("type", "text", "Locator.type") };
        params[field] = text.into();
        self.on.frame(method, &params, api).map(drop)
    }

    /// A picture of the one element `selector` matches, and what it is (`capture._element_screenshot`).
    fn element(&mut self, selector: &str, path: Option<&str>, shown: bool) -> Result<String, Fault> {
        match self.on.count(selector)? {
            0 => return Ok(format!("No element matches '{selector}'")),
            1 => {}
            count => return Ok(format!("'{selector}' matches {count} elements — use get_interactive_elements and element for precision")),
        }
        let mut said = self.on.portrait(selector)?;
        let png = match self.on.settled_shot(selector) {
            Err(Fault::Stopped) => return Err(Fault::Stopped),
            Err(fault) => return Ok(format!("Cannot screenshot element: {}", fault.text())),
            Ok(png) => png,
        };
        if let Some(path) = path {
            let saved = saved(&self.on.settings()?.out, path, &png).map_err(|error| Fault::Said(error.to_string()))?;
            said.push_str(&format!("\nSaved to {} ({} bytes)", saved.display(), png.len()));
        }
        if shown {
            self.pictures.push(Picture { png, framing: Framing::default() });
            said.push_str(&format!("  [picture {}]", self.pictures.len()));
        }
        Ok(said)
    }

    /// Holds the pointer as asked and lets it go, whatever happened meanwhile; what to say of it after what changed.
    fn press(&mut self, press: &Press) -> Result<String, Fault> {
        let at = match (press.x, press.y) {
            (Some(x), Some(y)) => (x as f64, y as f64),
            _ => {
                let selector = match (&press.selector, &press.name) {
                    (Some(selector), _) => selector.clone(),
                    (None, name) => by_name(name.as_deref().unwrap_or_default(), Some(press.role.as_deref().unwrap_or("button")), false),
                };
                self.on.centre(&selector)?.ok_or_else(|| Fault::Said("press target has no layout box — is it visible?".to_owned()))?
            }
        };
        let finger = self.on.evaluate("navigator.maxTouchPoints > 0", &Value::Null)?["b"] == true;
        if finger && press.button != Button::Left {
            return Err(Fault::Said("a touch has no buttons: use button=left, or a context without touch".to_owned()));
        }
        let mut hand = Hand::down(self.on, press.button, at, finger)?;
        let held = hand.hold(press, at);
        let (long, frame) = held.as_ref().map_or((false, None), |(long, frame)| (*long, frame.clone()));
        let up = hand.up(long || held.is_err());
        held.and(up)?;
        let mut said = if long { "\n  result: long press: contextmenu sent, touch cancelled".to_owned() } else { String::new() };
        if let Some(png) = frame {
            if let Some(path) = &press.path {
                let saved = saved(&self.on.settings()?.out, path, &png).map_err(|error| Fault::Said(error.to_string()))?;
                said.push_str(&format!("  [picture {}]\n  held frame: Saved to {} ({} bytes)", self.pictures.len() + 1, saved.display(), png.len()));
            } else {
                said.push_str(&format!("  [picture {}]", self.pictures.len() + 1));
            }
            self.pictures.push(Picture { png, framing: Framing::default() });
        }
        Ok(said)
    }

    fn screenshot(&mut self, framing: Framing, path: Option<&str>, shown: bool) -> Result<String, Fault> {
        let (seen, png) = self.on.see(true)?;
        let framed = framing.apply(&png).map_err(Fault::Said)?;
        let mut said = format!("{} — {}", seen.title, first(&seen.text, 300));
        if let Some(path) = path {
            let saved = saved(&self.on.settings()?.out, path, &framed.png).map_err(|error| Fault::Said(error.to_string()))?;
            said.push_str(&format!("  (Saved to {} ({} bytes))", saved.display(), framed.png.len()));
        }
        if shown {
            self.pictures.push(Picture { png, framing });
            said.push_str(&format!("  [picture {}]", self.pictures.len()));
        }
        if !framed.note.is_empty() {
            said.push_str(&format!("\n{}", framed.note));
        }
        Ok(said)
    }

    /// The session's device and media from now on (`BrowserManager.emulate_device`, `apply_media`).
    fn emulate(&mut self, act: &Act) -> Result<String, Fault> {
        let Act::EmulateDevice { device, width, height, device_scale_factor, is_mobile, has_touch, user_agent, reduced_motion, reset } = act else {
            return Ok(String::new());
        };
        let media = match reduced_motion {
            None => String::new(),
            Some(motion) => {
                let forced = match motion {
                    Motion::Reduce => Value::from("reduce"),
                    Motion::NoPreference => "no-preference".into(),
                    Motion::Unforced => Value::Null,
                };
                self.on.force(&Map::from_iter([("reduced_motion".to_owned(), forced.clone())]))?;
                self.on.media.remove("reduced_motion");
                let shown = forced.as_str().unwrap_or("default").to_owned();
                if !forced.is_null() {
                    self.on.media.insert("reduced_motion".to_owned(), forced);
                }
                format!("media emulation: reduced_motion={shown}")
            }
        };
        if device.is_none() && width.is_none() && !reset {
            return Ok(media);
        }
        let described = if *reset {
            let (width, height) = self.on.settings()?.viewport();
            self.on.device.clear();
            format!("viewport reset to {width}x{height} (DPR 1)")
        } else {
            let mut profile = match device {
                None => Map::new(),
                Some(name) => match self.on.described(name) {
                    Some(profile) => profile,
                    None => {
                        return Ok(format!(
                            "SKIPPED: Unknown device {}. Use a Playwright device name (e.g. 'iPhone 13', 'Pixel 7', 'iPad Mini'), or give \
                             explicit width+height.",
                            quoted(name)
                        ))
                    }
                },
            };
            let given = [
                ("width", width.map(Value::from)),
                ("height", height.map(Value::from)),
                ("device_scale_factor", device_scale_factor.map(Value::from)),
                ("is_mobile", is_mobile.map(Value::from)),
                ("has_touch", has_touch.map(Value::from)),
                ("user_agent", user_agent.clone().map(Value::from)),
            ];
            profile.extend(given.into_iter().filter_map(|(key, value)| Some((key.to_owned(), value?))));
            let described = device_text(&profile);
            self.on.device = profile;
            described
        };
        let trouble = self.rebuilt()?;
        let described = if trouble.is_empty() { described } else { format!("{described} ({trouble})") };
        Ok(if media.is_empty() { described } else { format!("{described}; {media}") })
    }

    /// A fresh context with the session's cookies, at its address; what went wrong going back there (`_rebuild_context`).
    fn rebuilt(&mut self) -> Result<String, Fault> {
        let url = self.on.url().filter(|url| url != "about:blank");
        let state = self.on.state()?;
        self.on.leave_context()?;
        self.on.context(Some(&state))?;
        let Some(url) = url else { return Ok(String::new()) };
        match self.on.goto(&url) {
            Ok(()) => Ok(String::new()),
            Err(Fault::Stopped) => Err(Fault::Stopped),
            Err(fault) => {
                let url = url.split_once('?').map_or(url.clone(), |(base, _)| format!("{base}?…"));
                Ok(format!("could not return to {url} ({}) — navigate again before acting", fault.text().lines().next().unwrap_or_default()))
            }
        }
    }

    /// The same fault, saying what to do about it (`dispatch._execute_browser_action`).
    fn explained<T>(&mut self, act: &Act, fault: Fault) -> Result<T, Fault> {
        let Fault::Refused { late, text } = fault else { return Err(fault) };
        let kind = act.name();
        if let Act::Navigate { url } = act {
            return Err(Fault::Said(unreached(url, &text, late)));
        }
        let selector = act.selector().map(quoted);
        let first = text.lines().next().unwrap_or_default();
        Err(Fault::Said(if late && !act.targets() {
            format!("{kind} timed out after the configured wait. {}", self.on.digest()?)
        } else if late {
            let place = selector.map(|selector| format!(" for selector {selector}")).unwrap_or_default();
            format!("{kind} timed out{place}: the target never became actionable. get_interactive_elements / get_page_state return the page's current elements as refs.")
        } else if text.contains("strict mode violation") {
            let place = selector.map_or("the locator".to_owned(), |selector| format!("selector {selector}"));
            format!(
                "{kind}: {place} matched multiple elements — narrow it (add :visible, a parent scope, or `>> nth=0`) or use a unique `ref` from \
                 get_interactive_elements."
            )
        } else if text.contains("Execution context was destroyed") {
            format!(
                "{kind}: the page navigated while the script was running, so it never finished. Let the navigation settle first — add a \
                 `wait_for` step (a selector that only exists on the destination) before this one, and re-read the page after."
            )
        } else if act.targets() {
            let place = selector.map(|selector| format!(" (selector {selector})")).unwrap_or_default();
            format!("{kind} failed{place}: {first}. get_interactive_elements lists the page's elements as refs.")
        } else {
            format!("{kind} failed: {first}")
        }))
    }
}

/// How long a finger rests before a phone takes it for a long press, how far it may drift meanwhile, and in how many steps it moves.
const LONG_PRESS: f64 = 0.5;
const DRIFT: f64 = 10.0;
const MOVES: u32 = 8;
const MOVE_EVERY: Duration = Duration::from_millis(16);

/// A pointer held down: the mouse, or a finger, which the browser takes only from its own protocol.
struct Hand<'a> {
    on: &'a mut Session,
    button: Button,
    finger: Option<String>,
}

impl<'a> Hand<'a> {
    fn down(on: &'a mut Session, button: Button, (x, y): (f64, f64), finger: bool) -> Result<Self, Fault> {
        let finger = if finger { Some(on.protocol()?) } else { None };
        let mut hand = Self { on, button, finger };
        if hand.finger.is_some() {
            hand.touch("touchStart", Some((x, y)))?;
        } else {
            hand.on.on_page("mouseMove", &json!({"x": x, "y": y}), "Mouse.move")?;
            hand.on.on_page("mouseDown", &json!({"button": button.name()}), "Mouse.down")?;
        }
        Ok(hand)
    }

    fn protocol(&mut self, method: &str, params: &Value) -> Result<(), Fault> {
        let session = self.finger.clone().unwrap_or_default();
        self.on.ask(&session, "send", &json!({"method": method, "params": params}), "CDPSession.send").map(drop)
    }

    fn touch(&mut self, kind: &str, at: Option<(f64, f64)>) -> Result<(), Fault> {
        let points: Vec<Value> = at.into_iter().map(|(x, y)| json!({"x": x, "y": y, "id": 0})).collect();
        self.protocol("Input.dispatchTouchEvent", &json!({"type": kind, "touchPoints": points}))
    }

    fn moved(&mut self, (x, y): (f64, f64)) -> Result<(), Fault> {
        match self.finger {
            Some(_) => self.touch("touchMove", Some((x, y))),
            None => self.on.on_page("mouseMove", &json!({"x": x, "y": y}), "Mouse.move").map(drop),
        }
    }

    /// Through the hold: the move at its moment, the long press at its own unless the finger drifted off before, the picture at the end.
    /// Whether it was a long press, and that picture (`PressAction._hold_timeline`).
    fn hold(&mut self, press: &Press, (x, y): (f64, f64)) -> Result<(bool, Option<Vec<u8>>), Fault> {
        let began = Instant::now();
        let until = |on: &mut Session, at: f64| on.pause(Duration::from_secs_f64(at).saturating_sub(began.elapsed()));
        let mut moments: Vec<(f64, Option<(f64, f64)>)> = Vec::new();
        if self.finger.is_some() && press.long_press && press.hold >= LONG_PRESS {
            moments.push((LONG_PRESS, None)); // before a move at that very moment: a sort keeps the order of equals
        }
        moments.extend(press.move_to.map(|(to_x, to_y)| (press.move_at.unwrap_or(press.hold), Some((to_x as f64, to_y as f64)))));
        moments.sort_by(|(one, _), (other, _)| one.total_cmp(other));
        let (mut drifted, mut pressed) = (false, false);
        for (at, to) in moments {
            until(self.on, at)?;
            if let Some((to_x, to_y)) = to {
                for step in 1..=MOVES {
                    let part = f64::from(step) / f64::from(MOVES);
                    self.moved((x + (to_x - x) * part, y + (to_y - y) * part))?;
                    self.on.pause(MOVE_EVERY)?;
                }
                drifted = (to_x - x).hypot(to_y - y) > DRIFT;
            } else if !drifted {
                pressed = true;
                for (kind, buttons) in [("mousePressed", 2), ("mouseReleased", 0)] {
                    self.protocol("Input.dispatchMouseEvent", &json!({"type": kind, "x": x, "y": y, "button": "right", "buttons": buttons, "clickCount": 1}))?;
                }
            }
        }
        until(self.on, press.hold)?;
        let shot = press.capture || press.path.is_some();
        Ok((pressed, if shot { Some(self.on.screenshot()?) } else { None }))
    }

    /// Lets go.  A touch `cancelled` clicks nothing: a long press on a phone, or a hold cut short.
    fn up(&mut self, cancelled: bool) -> Result<(), Fault> {
        let Some(session) = self.finger.clone() else {
            return self.on.on_page("mouseUp", &json!({"button": self.button.name()}), "Mouse.up").map(drop);
        };
        let lifted = self.touch(if cancelled { "touchCancel" } else { "touchEnd" }, None);
        self.on.ask(&session, "detach", &json!({}), "CDPSession.detach").and(lifted.map(|()| Value::Null)).map(drop)
    }
}

impl Session {
    /// The reply's text with what is to know of its pictures, and those (`pictures.with_pictures`).
    pub fn with_pictures(&self, mut text: String, pictures: &[Picture]) -> (String, Vec<Value>) {
        let Ok(settings) = self.settings() else { return (text, Vec::new()) };
        if pictures.is_empty() {
            return (text, Vec::new());
        }
        if let Some(model) = &settings.blind {
            text.push_str(&format!("\n(no picture attached: your model {model} takes no image input; pass query=… to have galaius's vision model read the capture)"));
            return (text, Vec::new());
        }
        let mut images = Vec::new();
        let mut notes: Vec<(String, Vec<String>)> = Vec::new();
        for (index, picture) in pictures.iter().take(PICTURES_MAX).enumerate() {
            let (png, note) = match picture.framing.shown(&picture.png, settings.picture_width) {
                Ok(framed) => (framed.png, framed.note),
                Err(why) => (picture.png.clone(), why),
            };
            images.push(json!({"type": "image", "data": STANDARD.encode(png), "mimeType": "image/png"}));
            if !note.is_empty() {
                match notes.iter_mut().find(|(said, _)| *said == note) {
                    Some((_, about)) => about.push((index + 1).to_string()),
                    None => notes.push((note, vec![(index + 1).to_string()])),
                }
            }
        }
        for (note, about) in notes {
            text.push_str(&format!("\n(picture {}: {note})", about.join(", ")));
        }
        if pictures.len() > PICTURES_MAX {
            text.push_str(&format!("\n(pictures {} to {} not attached: at most {PICTURES_MAX} per reply)", PICTURES_MAX + 1, pictures.len()));
        }
        (text, images)
    }
}

/// `galaius.diagnostics.debug_output.resolve_output_path`, then the file there.
fn saved(out: &std::path::Path, path: &str, png: &[u8]) -> std::io::Result<PathBuf> {
    let home = path.strip_prefix('~').filter(|rest| rest.is_empty() || rest.starts_with('/')).zip(std::env::var_os("HOME"));
    let path = home.map_or_else(|| PathBuf::from(path), |(rest, home)| PathBuf::from(home).join(rest.trim_start_matches('/')));
    let path = if path.is_absolute() { path } else { out.join(path) };
    if let Some(folder) = path.parent() {
        std::fs::create_dir_all(folder)?;
    }
    std::fs::write(&path, png)?;
    Ok(path)
}

/// `BrowserManager._describe_device`.
fn device_text(profile: &Map<String, Value>) -> String {
    let said = |key: &str| profile.get(key).map_or("None".to_owned(), Value::to_string);
    let scale = profile.get("device_scale_factor").and_then(Value::as_number).filter(|scale| scale.as_f64() != Some(0.0));
    let mut text = format!("viewport set to {}x{} CSS px", said("width"), said("height"));
    if let Some(scale) = scale {
        text.push_str(&format!(", DPR {}", number_text(scale)));
    }
    for (key, word) in [("is_mobile", ", mobile"), ("has_touch", ", touch")] {
        if profile.get(key) == Some(&true.into()) {
            text.push_str(word);
        }
    }
    if scale.is_some_and(|scale| scale.as_f64() != Some(1.0)) {
        text.push_str(" (screenshots are DPR-scaled; element-ref overlays may be offset at DPR≠1)");
    }
    text
}

/// What a script answered, or that it answered nothing (`dispatch._render_js_result`).
fn answer_text(answer: &Value) -> String {
    let Some(text) = rendered(answer) else {
        return "→ returned undefined/null. To read a value back, `return` it (e.g. `return document.title`) or use an arrow that returns one.".to_owned();
    };
    let length = text.chars().count();
    if length > ANSWER_MAX { format!("{}… (+{} chars)", first(&text, ANSWER_MAX), length - ANSWER_MAX) } else { text }
}

/// Which side a page that did not open failed on (`dispatch._classify_navigate_failure`).
fn unreached(url: &str, text: &str, late: bool) -> String {
    const UNREACHABLE: [(&str, &str); 9] = [
        ("ERR_NAME_NOT_RESOLVED", "DNS lookup failed"),
        ("ERR_CONNECTION_REFUSED", "connection refused"),
        ("ERR_CONNECTION_RESET", "connection reset"),
        ("ERR_CONNECTION_CLOSED", "connection closed"),
        ("ERR_CONNECTION_TIMED_OUT", "connection timed out"),
        ("ERR_ADDRESS_UNREACHABLE", "address unreachable"),
        ("ERR_INTERNET_DISCONNECTED", "no network route"),
        ("ERR_NETWORK_CHANGED", "network changed mid-request"),
        ("ERR_TIMED_OUT", "connection timed out"),
    ];
    let url = quoted(url);
    if late {
        return format!("navigate: {url} is unreachable (timed out loading) — the target never finished responding, not galaius.");
    }
    if let Some((_, why)) = UNREACHABLE.iter().find(|(code, _)| text.contains(code)) {
        return format!("navigate: {url} is unreachable ({why}) — the target failed to connect, not galaius.");
    }
    if ["ERR_CERT_", "ERR_SSL_", "ERR_TLS_"].iter().any(|code| text.contains(code)) {
        return format!("navigate: {url} is unreachable (TLS/certificate error) — the target's certificate failed, not galaius.");
    }
    format!("navigate: {url} failed on galaius's side: {}", text.lines().next().unwrap_or("no further detail"))
}

/// A script as the page runs it: a function as it is, a body made one (`models._wrap_js`).
fn called(script: &str, with_args: bool) -> String {
    let script = script.trim();
    if is_function(script) {
        script.to_owned()
    } else if with_args {
        format!("async (args) => {{ {script} }}")
    } else if needs_body(script) {
        format!("(async () => {{ {script} }})()")
    } else {
        script.to_owned()
    }
}

fn is_word(letter: char) -> bool {
    letter.is_alphanumeric() || letter == '_'
}

/// An arrow or an anonymous `function`, maybe `async`.
fn is_function(script: &str) -> bool {
    let arrow = |rest: &str| rest.trim_start().starts_with("=>");
    let one = |script: &str| {
        if let Some(rest) = script.strip_prefix("function") {
            if rest.trim_start().starts_with('(') {
                return true;
            }
        }
        if let Some(rest) = script.strip_prefix('(') {
            return rest.split_once(')').is_some_and(|(_, rest)| arrow(rest));
        }
        let end = script.find(|letter: char| !is_word(letter) && letter != '$').unwrap_or(script.len());
        script.starts_with(|letter: char| letter.is_ascii_alphabetic() || letter == '_' || letter == '$') && arrow(&script[end..])
    };
    let after_async = script.strip_prefix("async").filter(|rest| rest.starts_with(char::is_whitespace)).map(str::trim_start);
    one(script) || after_async.is_some_and(one)
}

/// A body that answers with `return`, waits, or opens with a statement.
fn needs_body(script: &str) -> bool {
    const STATEMENTS: [&str; 11] = ["const", "let", "var", "if", "for", "while", "do", "try", "switch", "class", "throw"];
    let mut words = script.split(|letter: char| !is_word(letter));
    let opens = words.next().unwrap_or_default();
    // A named function only when its name is one letter long: the Python rule, kept as it is.
    let function = script.strip_prefix("function").filter(|rest| rest.starts_with(char::is_whitespace)).map(str::trim_start);
    let short = function.is_some_and(|rest| {
        let mut letters = rest.chars();
        letters.next().is_some_and(|letter| letter.is_ascii_alphabetic() || letter == '_') && !letters.next().is_some_and(is_word)
    });
    STATEMENTS.contains(&opens) || short || script.split(|letter: char| !is_word(letter)).any(|word| matches!(word, "return" | "await"))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn read(actions: Value) -> Option<Batch> {
        Batch::read(Map::from_iter([("actions".to_owned(), actions)]))
    }

    #[test]
    fn a_script_runs_whichever_way_it_is_written() {
        for script in ["() => { return 1 }", "async (a, b) => a", "x => x", "async x => x", "function (a) { return a }", "async function() {}", "$ => 1"] {
            assert_eq!(called(script, false), script);
            assert_eq!(called(script, true), script);
        }
        for script in ["document.title", "f(1)", "functionless", "returned.await_", "function walk() {}"] {
            assert_eq!(called(script, false), script);
            assert_eq!(called(script, true), format!("async (args) => {{ {script} }}"));
        }
        for script in ["return 1", "const a = 1; a", "if (a) b", "x; await y", "function f() {}", "(a) + (() => { return 1 })()"] {
            assert_eq!(called(script, false), format!("(async () => {{ {script} }})()"));
        }
    }

    #[test]
    fn a_call_is_answered_here_only_as_it_is_understood_whole() {
        let answered = [
            json!([]),
            json!([{"type": "navigate", "url": "https://a.example", "wait": "networkidle"}, {"type": "eval_js", "code": "1", "args": null}]),
            json!([{"type": "press", "x": 1, "y": 2, "hold": 0.2, "move_to": [3, 4], "move_at": 0.2, "long_press": false}, {"type": "press", "name": "Go", "capture": true}]),
            json!([{"type": "upload_file", "selector": "#a", "path": "/no/such.txt"}, {"type": "screenshot", "selector": "#a", "path": "a.png"}]),
            json!([{"type": "click", "selector": "#a", "ref": null}, {"type": "click", "x": 1, "y": 2, "button": "right"}, {"type": "click", "name": "Go", "role": "button"}]),
            json!([{"type": "screenshot", "path": "a.png", "region": [0, 0, 10, 10], "max_width": 5, "return_image": false}]),
            json!([{"type": "wait_for"}, {"type": "wait_for", "text": "a"}, {"type": "type_text", "text": ""}, {"type": "scroll"}, {"type": "hover", "x": 1, "y": 1}]),
            json!([{"type": "emulate_device", "device": "iPhone 13"}, {"type": "emulate_device", "reduced_motion": "null"}, {"type": "handle_dialog"}]),
            json!("[{\"type\": \"sleep\"}]"),
        ];
        for actions in answered {
            assert!(read(actions.clone()).is_some(), "{actions}");
        }
        let python_s = [
            json!([{"type": "sleep"}, {"type": "press", "selector": "#a", "query": "what"}]),
            json!([{"type": "press", "selector": "#a", "move_at": 0.5}]),
            json!([{"type": "press", "selector": "#a", "move_at": 2, "move_to": [1, 2]}]),
            json!([{"type": "press", "hold": 31, "x": 1, "y": 1}]),
            json!([{"type": "press"}]),
            json!([{"type": "upload_file", "selector": "#a", "path": "a.txt"}]),
            json!([{"type": "upload_file", "selector": "#a", "path": "/"}]),
            json!([{"type": "click", "ref": "e3"}]),
            json!([{"type": "click"}]),
            json!([{"type": "click", "selector": "#a", "name": "a"}]),
            json!([{"type": "click", "x": 1}]),
            json!([{"type": "click", "selector": "#a", "observe": "what"}]),
            json!([{"type": "screenshot", "selector": "#a", "max_width": 10}]),
            json!([{"type": "screenshot", "element": 1}]),
            json!([{"type": "screenshot", "query": "what"}]),
            json!([{"type": "screenshot", "region": [0, 0, 0, 10]}]),
            json!([{"type": "sleep", "duration": 301}]),
            json!([{"type": "wait_for", "window": "a"}]),
            json!([{"type": "wait_for", "text": "a", "state": "hidden"}]),
            json!([{"type": "emulate_device", "width": 10}]),
            json!([{"type": "emulate_device", "color_scheme": "dark"}]),
            json!([{"type": "scroll", "name": "a"}]),
            json!([{"type": "navigate"}]),
            json!([{"type": "sleep", "wait": 3}]),
            json!([{"url": "a"}]),
            json!({"type": "sleep"}),
        ];
        for actions in python_s {
            assert!(read(actions.clone()).is_none(), "{actions}");
        }
        for (name, value, here) in [("query", json!("what"), false), ("query", json!(null), true), ("record", json!(true), false), ("record", json!(false), true), ("target", json!("browser"), true), ("target", json!("screen"), false), ("scope", json!("#a"), true), ("wait", json!("#a"), true), ("debug_dir", json!("a"), false)] {
            assert_eq!(Batch::read(Map::from_iter([("actions".to_owned(), json!([])), (name.to_owned(), value.clone())])).is_some(), here, "{name} {value}");
        }
    }

    #[test]
    fn a_page_that_did_not_open_says_which_side_failed() {
        assert!(unreached("http://a", "Page.goto: net::ERR_NAME_NOT_RESOLVED at http://a", false).ends_with("(DNS lookup failed) — the target failed to connect, not galaius."));
        assert!(unreached("http://a", "Page.goto: net::ERR_CERT_DATE_INVALID", false).contains("TLS/certificate error"));
        assert_eq!(unreached("http://a", "Page.goto: net::ERR_ABORTED at\nlog", false), "navigate: 'http://a' failed on galaius's side: Page.goto: net::ERR_ABORTED at");
        assert!(unreached("http://a", "Timeout", true).contains("timed out loading"));
    }

    #[test]
    fn a_device_is_described_as_python_does() {
        let profile = json!({"width": 390, "height": 844, "device_scale_factor": 3.0, "is_mobile": true, "has_touch": true});
        let text = device_text(profile.as_object().unwrap());
        assert_eq!(text, "viewport set to 390x844 CSS px, DPR 3.0, mobile, touch (screenshots are DPR-scaled; element-ref overlays may be offset at DPR≠1)");
        assert_eq!(device_text(json!({"width": 800, "height": 600}).as_object().unwrap()), "viewport set to 800x600 CSS px");
    }
}
