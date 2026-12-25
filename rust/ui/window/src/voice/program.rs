//! A Linux computer's microphone, through the recorder its sound system comes with: linked to a sound library, the whole
//! program would not start on a computer without it.

use std::io::Read as _;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex, PoisonError};

use galaius_ui_core::platform::Pending;
use gpui_kit::component::speech::{AudioFormat, AudioInput, AudioSink, SpeechError};
use gpui_kit::{App, Subscription};

use super::{Microphone, Picked};

/// The recorders known, how each is told to write plain samples out, and which microphone to read (a name only the first knows).
const RECORDERS: [(&str, &[&str], &str, &str, Option<&str>); 2] = [
    ("parecord", &["--raw", "--format=s16le", "--latency-msec=50"], "--rate=", "--channels=", Some("--device=")),
    ("arecord", &["-q", "-t", "raw", "-f", "S16_LE"], "--rate=", "--channels=", None),
];
/// Read at once, at most.
const CHUNK: usize = 8192;

pub(super) struct Recorder(pub Picked);

fn opened(format: AudioFormat, picked: Option<&str>) -> Result<Child, SpeechError> {
    let start = |(name, words, rate, channels, device): &(&str, &[&str], &str, &str, Option<&str>)| {
        let device = device.zip(picked).map(|(device, picked)| format!("{device}{picked}"));
        Command::new(name).args(*words).arg(format!("{rate}{}", format.sample_rate())).arg(format!("{channels}{}", format.channels())).args(device).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn().ok()
    };
    RECORDERS.iter().find_map(start).ok_or(SpeechError::Unsupported)
}

/// The whole samples of `bytes`, an odd byte left in it for the next ones.
fn samples(bytes: &mut Vec<u8>) -> Vec<i16> {
    let whole = bytes.len() / 2 * 2;
    let samples = bytes[..whole].chunks_exact(2).map(|pair| i16::from_le_bytes([pair[0], pair[1]])).collect();
    bytes.drain(..whole);
    samples
}

/// What the thread that records holds, and the window with it.
#[derive(Default)]
struct Recording {
    recorder: Option<Child>,
    over: bool,
}

/// Starts the recorder, hands on what it hears until it ends or `recording` is over, and gives why it ended. The start
/// waits for a program read from the disk: never on the drawing thread.
fn record(format: AudioFormat, picked: Option<&str>, recording: &Mutex<Recording>, heard: &async_channel::Sender<Result<Vec<i16>, SpeechError>>) -> SpeechError {
    let Ok(mut recorder) = opened(format, picked) else { return SpeechError::Unsupported };
    let Some(mut sound) = recorder.stdout.take() else { return SpeechError::Unsupported };
    {
        let mut recording = recording.lock().unwrap_or_else(PoisonError::into_inner);
        if recording.over {
            let _ = recorder.kill();
        }
        recording.recorder = Some(recorder);
    }
    let (mut held, mut chunk) = (Vec::new(), [0; CHUNK]);
    while let Ok(read @ 1..) = sound.read(&mut chunk) {
        held.extend_from_slice(&chunk[..read]);
        if heard.send_blocking(Ok(samples(&mut held))).is_err() {
            break;
        }
    }
    let ended = recording.lock().unwrap_or_else(PoisonError::into_inner).recorder.take();
    if let Some(mut ended) = ended {
        let _ = ended.kill();
        let _ = ended.wait();
    }
    // It ended by itself: there is nothing to record from.
    SpeechError::NoInputDevice
}

impl AudioInput for Recorder {
    fn start(&self, format: AudioFormat, sink: AudioSink, cx: &mut App) -> Result<Subscription, SpeechError> {
        let recording = Arc::new(Mutex::new(Recording::default()));
        let (heard, hears) = async_channel::unbounded();
        std::thread::spawn({
            let (recording, picked) = (recording.clone(), self.0.borrow().clone());
            move || {
                let why = record(format, picked.as_deref(), &recording, &heard);
                let _ = heard.send_blocking(Err(why));
            }
        });
        let task = cx.spawn(async move |cx| {
            while let Ok(said) = hears.recv().await {
                cx.update(|cx| match said {
                    Ok(samples) => sink.push(samples, cx),
                    Err(why) => sink.error(why, cx),
                });
            }
        });
        Ok(Subscription::new(move || {
            drop(task);
            let mut recording = recording.lock().unwrap_or_else(PoisonError::into_inner);
            recording.over = true;
            // Its thread reads the end of the sound then, and waits for it.
            if let Some(recorder) = recording.recorder.as_mut() {
                let _ = recorder.kill();
            }
        }))
    }
}

/// The microphones `listed` names (`pactl list sources`), `default` said first among them; what a speaker plays is none.
fn named(listed: &str, default: &str) -> Vec<Microphone> {
    let field = |block: &str, name: &str| block.lines().find_map(|line| Some(line.trim().strip_prefix(name)?.trim().to_owned()));
    let one = |block: &str| {
        let (id, name, plays) = (field(block, "Name:")?, field(block, "Description:")?, field(block, "Monitor of Sink:")?);
        (plays == "n/a").then(|| Microphone { default: id == default, id, name })
    };
    let mut all: Vec<Microphone> = listed.split("Source #").filter_map(one).collect();
    all.sort_by_key(|microphone| !microphone.default);
    all
}

/// The microphones of this computer; none where its sound system does not say them.
pub(super) fn microphones() -> Pending<Vec<Microphone>> {
    let said = |words: &[&str]| Some(String::from_utf8_lossy(&Command::new("pactl").args(words).env("LC_ALL", "C.UTF-8").output().ok()?.stdout).into_owned());
    let (tell, told) = async_channel::bounded(1);
    std::thread::spawn(move || {
        let default = said(&["get-default-source"]).unwrap_or_default();
        let _ = tell.send_blocking(named(&said(&["list", "sources"]).unwrap_or_default(), default.trim()));
    });
    Box::pin(async move { told.recv().await.unwrap_or_default() })
}

#[cfg(test)]
mod tests {
    #[test]
    fn the_microphones_are_the_sources_no_speaker_plays_the_default_first() {
        let source = |id: &str, name: &str, plays: &str| format!("Source #4\n\tState: SUSPENDED\n\tName: {id}\n\tDescription: {name}\n\tMonitor of Sink: {plays}\n");
        let listed = [source("card.monitor", "Monitor of Card", "card"), source("card", "Card", "n/a"), source("headset", "Casque Stéréo", "n/a")].concat();
        let named: Vec<_> = super::named(&listed, "headset").into_iter().map(|microphone| (microphone.id, microphone.name, microphone.default)).collect();
        assert_eq!(named, [("headset".to_owned(), "Casque Stéréo".to_owned(), true), ("card".to_owned(), "Card".to_owned(), false)]);
        assert!(super::named("", "").is_empty());
    }

    #[test]
    fn a_sample_cut_in_two_waits_for_its_other_half() {
        let mut bytes = vec![1, 0, 255];
        assert_eq!((super::samples(&mut bytes), &*bytes), (vec![1], &[255u8][..]));
        bytes.push(255);
        assert_eq!((super::samples(&mut bytes), bytes.len()), (vec![-1], 0));
    }
}
