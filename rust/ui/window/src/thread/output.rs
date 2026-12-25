//! What the step at work prints: its last lines, read again and again while the conversation's agent works.

use std::collections::HashMap;
use std::time::Duration;

use galaius_ui_core::api::{ItemKind, LatestSteps, StepRead, StepsRead, TranscriptItem};
use galaius_ui_core::secrets::masked;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::kinds::{steps_of, which, Which};
use crate::shown::Row;
use crate::view::{step_command, Galaius};

/// The lines shown, and how high one is (of its letters).
const LINES: usize = 5;
const HIGH: f32 = 1.45;
/// The latest steps, and how often they are read.
const LATEST: usize = 12;
const EVERY: Duration = Duration::from_secs(2);
/// What an agent's program adds to what a command printed.
const ADDED: &str = "Shell cwd was reset to ";
/// The most of a command shown while it has printed nothing.
const COMMAND: usize = 400;

/// The conversation's latest steps, by their place in it.
#[derive(Default)]
pub struct Output {
    read: HashMap<Which, StepRead>,
    reading: Option<Task<()>>,
}

/// The steps read, each by its place in the conversation.
pub(crate) fn placed(read: StepsRead) -> impl Iterator<Item = (Which, StepRead)> {
    let steps: Vec<StepRead> = read.steps.into_iter().filter(|step| step.kind == "tool").collect();
    which(steps.iter().map(|step| (step.at, step.tool.as_deref()))).into_iter().zip(steps)
}

/// What a tool returned, as a person reads it: a list of texts is its texts.
pub(crate) fn readable(text: &str) -> String {
    let texts = |list: Vec<serde_json::Value>| list.iter().map(|part| part["text"].as_str().map(str::to_owned)).collect::<Option<Vec<_>>>();
    let list = if text.trim_start().starts_with('[') { serde_json::from_str(text).ok() } else { None };
    list.and_then(texts).filter(|texts| !texts.is_empty()).map_or_else(|| text.to_owned(), |texts| texts.join("\n\n"))
}

/// The last lines of what a step returned, else the command it runs; empty when it has neither.
fn told(output: &str, command: &str) -> String {
    let output = readable(output);
    let lines: Vec<&str> = output.trim_end().lines().filter(|line| !line.starts_with(ADDED)).collect();
    if lines.iter().any(|line| !line.trim().is_empty()) {
        return masked(&lines[lines.len().saturating_sub(LINES)..].join("\n")).into_owned();
    }
    if command.is_empty() { String::new() } else { masked(&format!("$ {}", command.chars().take(COMMAND).collect::<String>())).into_owned() }
}

impl Output {
    /// What the steps `lines[first..end]` say now: of the ones at work the last with something to show, else the newest.
    fn of(&self, lines: &[TranscriptItem], first: usize, end: usize) -> String {
        let steps = lines[first..end].iter().filter(|line| line.kind == ItemKind::Step).zip(steps_of(lines, first, end));
        let read: Vec<(bool, String)> = steps
            .map(|(line, which)| {
                let read = self.read.get(&which);
                let output = read.and_then(|read| read.output.as_ref()).map_or("", |output| output.text.as_str());
                (read.is_some_and(|read| read.ok.is_none()), told(output, &step_command(line)))
            })
            .collect();
        read.iter().rev().find(|(going, said)| *going && !said.is_empty()).or(read.last()).map(|(_, said)| said.clone()).unwrap_or_default()
    }
}

impl Galaius {
    /// Reads what the latest steps print, again and again until the agent is done.
    pub(crate) fn read_output(&mut self, cx: &mut Context<Self>) {
        if self.output.reading.is_some() || !self.open_at_work() {
            return;
        }
        self.output.reading = Some(cx.spawn(async move |view, cx| loop {
            let asked = view.update(cx, |view, _| {
                let (reads, run) = (view.reads.clone()?, view.state.selected.clone()?);
                if !view.open_at_work() {
                    view.output = Output::default();
                    return None;
                }
                let since = view.state.lines.iter().rev().filter(|line| line.kind == ItemKind::Step).take(LATEST).last().map(|line| line.at);
                Some(since.map(|since| reads.ask(LatestSteps { workspace: reads.workspace().to_owned(), run, since, limit: LATEST * 3 + 20 })))
            });
            let Ok(Some(asked)) = asked else { return };
            if let Some(Ok(read)) = match asked {
                Some(asked) => Some(asked.await),
                None => None,
            } {
                let read = placed(read).collect();
                let told = view.update(cx, |view, cx| {
                    if view.output.read != read {
                        view.output.read = read;
                        cx.notify();
                    }
                });
                if told.is_err() {
                    return;
                }
            }
            cx.background_executor().timer(EVERY).await;
        }));
    }

    /// The room under the work going on: one height whatever it holds, so nothing moves as a step starts or ends.
    pub(crate) fn output_room(&self) -> AnyElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        // Of the step at work alone: none once the agent wrote its next words.
        let said = match self.rows_shown.iter().rev().skip_while(|row| !matches!(row, Row::Output { .. })).nth(1) {
            Some(Row::Steps { first, end }) => self.output.of(&self.state.lines, *first, *end),
            _ => String::new(),
        };
        let (left, right) = self.column();
        let line = theme.size.caption * HIGH;
        div()
            .w_full()
            .pl(left + theme.size.s24)
            .pr(right)
            .child(
                div()
                    .w_full()
                    .h(line * LINES as f32 + theme.size.s4)
                    .px(theme.size.s4)
                    .py(theme.size.s4 / 2.0)
                    .overflow_hidden()
                    .flex()
                    .flex_col()
                    // Longer than its room, its end shows; shorter, it stands at its top.
                    .justify_end()
                    .rounded(theme.size.radius_control)
                    .when(!said.is_empty(), |room| room.bg(colour.hover))
                    .font_family(theme.code_font.clone())
                    .text_size(theme.size.caption)
                    .line_height(line)
                    .text_color(colour.text_weak)
                    .child(div().flex_none().w_full().mb_auto().child(said)),
            )
            .into_any_element()
    }
}

#[cfg(test)]
mod tests {
    use super::{told, Output, StepRead};
    use crate::kinds::which;
    use galaius_ui_core::api::{StepText, TranscriptItem};

    #[test]
    fn the_room_holds_the_last_lines_printed_else_the_command() {
        assert_eq!(told("1\n2\n3\n4\n5\n6\nShell cwd was reset to /srv\n", "ls"), "2\n3\n4\n5\n6");
        assert_eq!(told(" \n", "make"), "$ make");
        assert_eq!(told(r#"[{"type":"text","text":"one"},{"type":"text","text":"two"}]"#, ""), "one\n\ntwo");
        assert_eq!(told("[1, 2]", ""), "[1, 2]");
        assert_eq!(told("", ""), "");
    }

    #[test]
    fn of_two_steps_at_work_the_last_with_something_to_show_speaks() {
        let line = |at: f64| serde_json::from_value::<TranscriptItem>(serde_json::json!({"at": at, "kind": "step", "text": "", "tool": "Read"})).unwrap();
        let step = |at: f64, ok: Option<bool>, said: &str| StepRead { at, kind: "tool".into(), tool: Some("Read".into()), ok, output: Some(StepText { text: said.into(), clipped: false }), ..StepRead::default() };
        let read = [step(1.0, Some(true), "done"), step(2.0, None, "half"), step(3.0, None, "")];
        let held = Output { read: which(read.iter().map(|step| (step.at, step.tool.as_deref()))).into_iter().zip(read).collect(), reading: None };
        let lines = [line(1.0), line(2.0), line(3.0)];
        assert_eq!(held.of(&lines, 0, 3), "half");
        assert_eq!(held.of(&lines, 0, 1), "done");
    }
}
