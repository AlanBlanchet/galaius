//! What he says to the box he writes in: pressed, the microphone records; pressed again, the server writes the words down
//! and they go in at his caret, for him to send. Never sent by themselves, and a recording that failed to go is kept.

#[cfg(target_os = "linux")]
mod program;
#[cfg(target_family = "wasm")]
mod tab;

use std::cell::RefCell;
use std::rc::Rc;
use std::time::Duration;

use galaius_ui_core::api::{Hears, HearsAsked, Said, Transcribe};
use galaius_ui_core::client::{self, Error, Refusal};
use gpui_kit::assets::IconName;
use gpui_kit::component::speech::{AudioFormat, RecognitionSession, SpeechError, SpeechEvent, SpeechRecognizer, SpeechSink, SpeechState};
use gpui_kit::prelude::*;
use gpui_kit::*;
use web_time::Instant;

use crate::board::Tone;
use crate::kit::Drawn;
use crate::places::billing::usd;
use crate::view::{error_words, Galaius, Words};
use crate::words::{fill, Language, Words as _};

/// The samples of a second.
const RATE: usize = 16_000;
/// A recording stops itself this long after it began: what the server reads at once.
const LONGEST: usize = 600 * RATE;
/// It stops too when no voice was heard this long (it is billed by the second).
const UNHEARD_SECONDS: usize = 60;
/// Louder than this (dBFS) is a voice near the microphone, not a room's hum.
const VOICE: f32 = -45.0;
/// How long a use and its cost stay said.
const SAID_FOR: Duration = Duration::from_secs(12);
/// What the server answers is asked again after this.
const STALE: Duration = Duration::from_secs(30);

/// What the microphone heard.
#[derive(Default)]
struct Take {
    samples: Vec<i16>,
    /// Where the last voice ends (None: none yet).
    voiced: Option<usize>,
}

impl Take {
    fn push(&mut self, samples: &[i16]) {
        self.samples.extend_from_slice(samples);
        if loudness(samples) > VOICE {
            self.voiced = Some(self.samples.len());
        }
    }

    fn unheard(&self) -> bool {
        self.samples.len() - self.voiced.unwrap_or(0) >= UNHEARD_SECONDS * RATE
    }
}

/// Of the samples' mean power, in dBFS.
fn loudness(samples: &[i16]) -> f32 {
    let power = samples.iter().map(|sample| (f32::from(*sample) / f32::from(i16::MAX)).powi(2)).sum::<f32>() / samples.len().max(1) as f32;
    10.0 * power.max(1e-12).log10()
}

/// `samples` as a sound file (WAV, one channel).
fn wav(samples: &[i16]) -> Vec<u8> {
    let (bytes, rate) = (samples.len() as u32 * 2, RATE as u32);
    let mut file = Vec::with_capacity(44 + bytes as usize);
    file.extend_from_slice(b"RIFF");
    file.extend_from_slice(&(36 + bytes).to_le_bytes());
    file.extend_from_slice(b"WAVEfmt ");
    file.extend_from_slice(&16u32.to_le_bytes());
    // Plain samples, one channel.
    file.extend_from_slice(&[1, 0, 1, 0]);
    file.extend_from_slice(&rate.to_le_bytes());
    file.extend_from_slice(&(rate * 2).to_le_bytes());
    // Two bytes a sample, sixteen bits.
    file.extend_from_slice(&[2, 0, 16, 0]);
    file.extend_from_slice(b"data");
    file.extend_from_slice(&bytes.to_le_bytes());
    file.extend(samples.iter().flat_map(|sample| sample.to_le_bytes()));
    file
}

/// The kit's recogniser that recognises nothing here: it keeps the sound, which the server writes down whole.
struct Keeps(Rc<RefCell<Take>>);

impl SpeechRecognizer for Keeps {
    fn audio_format(&self) -> AudioFormat {
        AudioFormat::new(RATE as u32, 1)
    }

    fn start(&self, sink: SpeechSink, cx: &mut App) -> Result<Box<dyn RecognitionSession>, SpeechError> {
        *self.0.borrow_mut() = Take::default();
        sink.ready(cx);
        Ok(Box::new(Kept(self.0.clone(), sink)))
    }
}

struct Kept(Rc<RefCell<Take>>, SpeechSink);

impl RecognitionSession for Kept {
    fn push_audio(&mut self, samples: &[i16], _: &mut App) {
        self.0.borrow_mut().push(samples);
    }

    fn finish(&mut self, cx: &mut App) {
        self.1.finish(cx);
    }
}

/// What is said over the box of a use of the microphone.
#[derive(Clone)]
enum Told {
    Sending,
    Done(String),
    Failed(String),
}

/// The microphone of the box he writes in.
pub(crate) struct Voice {
    speech: Entity<SpeechState>,
    take: Rc<RefCell<Take>>,
    hears: Option<Hears>,
    asked: Option<Instant>,
    /// The second of the recording last drawn.
    second: usize,
    told: Option<Told>,
    /// Stopped by a silence, not by him.
    stopped_itself: bool,
    /// Whose box the words are for.
    place: String,
    /// A recording the server has not written down, and what makes sending it again the same use.
    held: Option<(Vec<u8>, String)>,
    task: Option<Task<()>>,
}

impl Voice {
    pub(crate) fn new(cx: &mut Context<Galaius>) -> Self {
        let take = Rc::new(RefCell::new(Take::default()));
        let keeps = Keeps(take.clone());
        let speech = cx.new(|cx| {
            let speech = SpeechState::new(cx).recognizer(keeps);
            #[cfg(target_os = "linux")]
            let speech = speech.input(program::Recorder);
            #[cfg(target_family = "wasm")]
            let speech = speech.input(tab::Microphone);
            speech
        });
        cx.observe(&speech, |view, _, cx| view.heard(cx)).detach();
        cx.subscribe(&speech, |view, _, event: &SpeechEvent, cx| view.spoke(event, cx)).detach();
        Self { speech, take, hears: None, asked: None, second: 0, told: None, stopped_itself: false, place: String::new(), held: None, task: None }
    }

    fn recording(&self, cx: &App) -> bool {
        self.speech.read(cx).status().is_capturing()
    }

    /// Who writes the words down, in the server's words.
    fn provider(&self) -> &str {
        self.hears.as_ref().and_then(|hears| hears.provider_name.as_deref()).unwrap_or("ElevenLabs")
    }
}

/// Why the server writes nothing down yet, in words.
fn reason_words(reason: &str, provider: &str, language: Language) -> String {
    match reason {
        "paid_use_not_enabled" => fill(language.voice_not_paid(), provider),
        "monthly_cap_reached" => fill(language.voice_ceiling(), provider),
        "pc_preparing" => fill(language.voice_preparing(), provider),
        _ => language.voice_no_model().to_owned(),
    }
}

/// Why the microphone gave nothing, in words.
fn microphone_words(error: &SpeechError, language: Language) -> &'static str {
    match error {
        SpeechError::PermissionDenied => language.voice_blocked(),
        SpeechError::NoInputDevice => language.voice_no_microphone(),
        SpeechError::Unsupported => language.voice_unsupported(),
        SpeechError::Input(_) | SpeechError::Recognizer(_) => language.voice_busy(),
    }
}

/// Why a recording was not written down, in words, and whether sending it again can do.
fn failure_words(error: &Error, provider: &str, language: Language) -> (String, bool) {
    match error {
        Error::Refused(Refusal { code, status, said }) => match code.as_str() {
            "no_speech" => (language.voice_nothing_heard().to_owned(), false),
            "paid_use_not_enabled" | "monthly_cap_reached" => (reason_words(code, provider, language), false),
            "transcription_unavailable" => (reason_words("no_model", provider, language), false),
            "invalid_request" => (language.voice_unreadable().to_owned(), false),
            _ => (said.clone().map_or_else(|| fill(language.voice_failed(), status), |said| fill(&fill(language.voice_refused(), provider), said)), true),
        },
        error => (error_words(error, false, language), true),
    }
}

/// `words` as they go in after `before` and in front of `after`: a space only where a word would touch them.
fn spaced(before: &str, words: &str, after: &str) -> String {
    let touches = |end: Option<char>| end.is_some_and(|end| !end.is_whitespace());
    let (front, back) = (if touches(before.chars().last()) { " " } else { "" }, if touches(after.chars().next()) { " " } else { "" });
    format!("{front}{}{back}", words.trim())
}

fn clock_words(seconds: usize) -> String {
    format!("{}:{:02}", seconds / 60, seconds % 60)
}

impl Galaius {
    /// Whether the server writes down what he says, asked again once its answer is old.
    pub(crate) fn read_voice(&mut self, cx: &mut Context<Self>) {
        let Some(reads) = self.reads.clone().filter(|_| self.voice.asked.is_none_or(|asked| asked.elapsed() > STALE)) else { return };
        self.voice.asked = Some(Instant::now());
        let asked = reads.ask(HearsAsked { workspace: reads.workspace().to_owned() });
        cx.spawn(async move |view, cx| {
            let hears = asked.await.ok();
            let _ = view.update(cx, |view, cx| {
                view.voice.hears = hears;
                cx.notify();
            });
        })
        .detach();
    }

    /// The microphone gave more sound: the clock, and the ends it puts to itself.
    fn heard(&mut self, cx: &mut Context<Self>) {
        if !self.voice.recording(cx) {
            return cx.notify();
        }
        let (length, unheard, voiced) = {
            let take = self.voice.take.borrow();
            (take.samples.len(), take.unheard(), take.voiced.is_some())
        };
        if unheard && !voiced {
            self.voice.speech.update(cx, |speech, cx| speech.cancel(cx));
            self.voice.told = Some(Told::Failed(fill(self.language.voice_closed(), UNHEARD_SECONDS)));
        } else if unheard || length >= LONGEST {
            self.voice.stopped_itself = unheard;
            self.voice.speech.update(cx, |speech, cx| speech.stop(cx));
        }
        if std::mem::replace(&mut self.voice.second, length / RATE) != length / RATE {
            cx.notify();
        }
    }

    fn spoke(&mut self, event: &SpeechEvent, cx: &mut Context<Self>) {
        match event {
            SpeechEvent::Final(_) => {
                let take = std::mem::take(&mut *self.voice.take.borrow_mut());
                self.voice.held = Some((wav(&take.samples), client::random(18)));
                self.write_down(cx);
            }
            SpeechEvent::Error(error) => {
                log::warn!("the microphone: {error}");
                self.voice.told = Some(Told::Failed(microphone_words(error, self.language).to_owned()));
            }
            SpeechEvent::Started | SpeechEvent::Partial(_) | SpeechEvent::Cancelled => {}
        }
        cx.notify();
    }

    /// The held recording to the server, its words then in the box it is for.
    fn write_down(&mut self, cx: &mut Context<Self>) {
        let (Some(reads), Some((sound, key))) = (self.reads.clone(), self.voice.held.clone()) else { return };
        self.voice.told = Some(Told::Sending);
        let asked = reads.ask(Transcribe { workspace: reads.workspace().to_owned(), sound, key });
        self.voice.task = Some(cx.spawn(async move |view, cx| {
            let answer = asked.await;
            let told = view.update(cx, |view, cx| {
                let told = match &answer {
                    Ok(said) => {
                        view.voice.held = None;
                        view.said_aloud = Some(said.text.clone()).filter(|text| !text.trim().is_empty());
                        Told::Done(view.done_words(said))
                    }
                    Err(error) => {
                        let (words, again) = failure_words(error, view.voice.provider(), view.language);
                        view.voice.held = view.voice.held.take().filter(|_| again);
                        view.voice.asked = None;
                        view.read_voice(cx);
                        Told::Failed(words)
                    }
                };
                view.voice.told = Some(told);
                cx.notify();
            });
            if told.is_err() || answer.is_err() {
                return;
            }
            cx.background_executor().timer(SAID_FOR).await;
            let _ = view.update(cx, |view, cx| {
                view.voice.told = None;
                cx.notify();
            });
        }));
        cx.notify();
    }

    fn done_words(&self, said: &Said) -> String {
        let language = self.language;
        let mut words = vec![(if said.text.trim().is_empty() { language.voice_nothing() } else { language.voice_done() }).to_owned()];
        if self.voice.stopped_itself {
            words.insert(0, fill(language.voice_stopped(), UNHEARD_SECONDS));
        }
        words.extend(said.seconds.map(|seconds| fill(language.seconds(), seconds.round().max(1.0))));
        words.push(said.cost_usd.map_or_else(|| language.voice_cost_unknown().to_owned(), |cost| usd(cost, language)));
        words.join(" · ")
    }

    /// What was written down goes in the box it was said to, at his caret.
    pub(crate) fn put_said(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(words) = self.said_aloud.take() else { return };
        if self.voice.place != self.writes_at() {
            let kept = self.drafts.entry(self.voice.place.clone()).or_default();
            let words = spaced(kept, &words, "");
            return kept.push_str(&words);
        }
        let phone = self.phone;
        self.composer.update(cx, |composer, cx| {
            let (text, at) = (composer.value().to_string(), composer.cursor());
            let (before, after) = text.split_at_checked(at).unwrap_or((&text, ""));
            composer.insert(spaced(before, &words, after), window, cx);
            // A phone keeps its keyboard closed until he taps the words.
            if !phone {
                composer.focus(window, cx);
            }
        });
    }

    /// A recording is for the box he sees: another place opened, it is dropped.
    pub(crate) fn hush(&mut self, cx: &mut Context<Self>) {
        self.voice.speech.update(cx, |speech, cx| if speech.status().is_capturing() { speech.cancel(cx) });
    }

    fn press_voice(&mut self, cx: &mut Context<Self>) {
        let why = self.voice.hears.as_ref().filter(|hears| !hears.ready).and_then(|hears| hears.reason.as_deref()).map(|reason| reason_words(reason, self.voice.provider(), self.language));
        if let Some(why) = why {
            self.voice.told = if self.voice.told.is_some() { None } else { Some(Told::Failed(why)) };
        } else if self.voice.recording(cx) {
            self.voice.speech.update(cx, |speech, cx| speech.stop(cx));
        } else if !matches!(self.voice.told, Some(Told::Sending)) {
            (self.voice.told, self.voice.held, self.voice.second, self.voice.stopped_itself) = (None, None, 0, false);
            self.voice.place = self.writes_at();
            self.voice.speech.update(cx, |speech, cx| speech.start(cx));
        }
        cx.notify();
    }

    /// The microphone's key; none while the server has nothing to write words down with.
    pub(crate) fn voice_key(&self, cx: &mut Context<Self>) -> Option<AnyElement> {
        let (colour, language) = (self.theme.colour, self.language);
        let hears = self.voice.hears.as_ref().filter(|hears| hears.ready || hears.reason.as_deref().is_some_and(|reason| reason != "no_model"))?;
        let recording = self.voice.recording(cx);
        let words = fill(language.dictate(), self.voice.provider());
        let key = div()
            .id("voice")
            .flex_none()
            .size(px(36.0))
            .flex()
            .items_center()
            .justify_center()
            .rounded_full()
            .cursor_pointer()
            .when(recording, |key| key.bg(colour.danger_ground).border_1().border_color(colour.danger))
            .when(!recording, |key| key.hover(move |style| style.bg(colour.hover)))
            .when(!hears.ready || matches!(self.voice.told, Some(Told::Sending)), |key| key.opacity(0.5))
            .child(self.icon(IconName::Mic, 20.0, if recording { colour.danger } else { colour.text_strong }))
            // Recording, the bubble over the box says it.
            .when(!recording, |key| key.tooltip(move |_, cx| cx.new(|_| Words(words.clone(), px(0.0))).into()))
            .on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.press_voice(cx)));
        Some(key.into_any_element())
    }

    /// What the microphone does now, over the box: its clock, what it cost, or why it gave nothing.
    pub(crate) fn voice_said(&self, cx: &mut Context<Self>) -> Option<AnyElement> {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let recording = self.voice.recording(cx);
        let (tone, words) = match &self.voice.told {
            _ if recording => (Tone::Quiet, language.voice_recording().to_owned()),
            Some(Told::Sending) => (Tone::Quiet, fill(language.voice_writing(), self.voice.provider())),
            Some(Told::Done(words)) => (Tone::Quiet, words.clone()),
            Some(Told::Failed(words)) => (Tone::Bad, words.clone()),
            None => return None,
        };
        let over = !recording && !matches!(self.voice.told, Some(Told::Sending));
        let again = over && self.voice.held.is_some();
        let bubble = div()
            .occlude()
            .max_w(px(360.0))
            .px(size.s12)
            .py(size.s8)
            .flex()
            .items_center()
            .gap(size.s8)
            .rounded(size.radius_container)
            .bg(colour.panel)
            .border_1()
            .border_color(colour.border)
            .shadow_md()
            .text_size(size.small)
            .line_height(size.small_line)
            .text_color(if tone == Tone::Bad { tone.tint(&colour) } else { colour.text_strong })
            .when(recording, |bubble| bubble.child(div().flex_none().size(px(10.0)).rounded_full().bg(colour.danger)).child(div().flex_none().font_weight(FontWeight::BOLD).child(clock_words(self.voice.second))))
            .child(div().min_w_0().child(words))
            .when(again, |bubble| bubble.child(self.link("voice-again", language.voice_again()).flex_none().on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.write_down(cx)))))
            .when(over, |bubble| {
                bubble.child(self.glyph_of("voice-close", IconName::X, 16.0, colour.text, language.close_it()).size(px(28.0)).on_click(cx.listener(|view, _: &ClickEvent, _, cx| {
                    (view.voice.told, view.voice.held) = (None, None);
                    cx.notify();
                })))
            });
        Some(div().absolute().right_0().bottom_full().mb(size.s8).child(deferred(bubble).with_priority(1)).into_any_element())
    }
}

#[cfg(test)]
mod tests {
    use super::{failure_words, reason_words, spaced, wav, Error, Refusal, Take, LONGEST, RATE, UNHEARD_SECONDS};
    use crate::words::Language::English;

    #[test]
    fn a_recording_is_a_sound_file_of_its_samples() {
        let file = wav(&[1, -2]);
        assert_eq!((file.len(), &file[..4], &file[8..16], &file[36..40]), (48, &b"RIFF"[..], &b"WAVEfmt "[..], &b"data"[..]));
        assert_eq!((u32::from_le_bytes(file[4..8].try_into().unwrap()), u32::from_le_bytes(file[24..28].try_into().unwrap()), &file[44..]), (40, 16_000, &[1, 0, 254, 255][..]));
        assert!(44 + LONGEST * 2 <= 20 << 20, "the longest is one the server reads");
    }

    #[test]
    fn a_silence_ends_it_a_voice_does_not() {
        let mut take = Take::default();
        take.push(&vec![0; UNHEARD_SECONDS * RATE - 1]);
        assert!(!take.unheard());
        take.push(&[0]);
        assert!(take.unheard() && take.voiced.is_none());
        take.push(&[9_000; 160]);
        assert!(!take.unheard());
        take.push(&vec![20; UNHEARD_SECONDS * RATE]);
        assert!(take.unheard() && take.voiced.is_some());
    }

    #[test]
    fn words_said_touch_no_other_word() {
        assert_eq!(spaced("", " Hello. ", ""), "Hello.");
        assert_eq!(spaced("So", "hello", "there"), " hello ");
        assert_eq!(spaced("So ", "hello", " there"), "hello");
    }

    #[test]
    fn a_failure_that_may_pass_keeps_the_recording() {
        let refused = |code: &str, said: Option<&str>| Error::Refused(Refusal { status: 502, code: code.into(), said: said.map(str::to_owned) });
        assert!(!failure_words(&refused("no_speech", None), "Lab", English).1);
        assert_eq!(failure_words(&refused("paid_use_not_enabled", None), "Lab", English), (reason_words("paid_use_not_enabled", "Lab", English), false));
        let (words, again) = failure_words(&refused("provider_failed", Some("busy")), "Lab", English);
        assert!(again && words.contains("Lab") && words.contains("busy"));
        assert!(failure_words(&Error::Network("off".into()), "Lab", English).1);
    }
}
