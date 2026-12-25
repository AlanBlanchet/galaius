//! A Linux computer's microphone, through the recorder its sound system comes with: linked to a sound library, the whole
//! program would not start on a computer without it.

use std::io::Read as _;
use std::process::{Child, Command, Stdio};

use gpui_kit::component::speech::{AudioFormat, AudioInput, AudioSink, SpeechError};
use gpui_kit::{App, Subscription};

/// The recorders known, and how each is told to write plain samples out.
const RECORDERS: [(&str, &[&str], &str, &str); 2] = [
    ("parecord", &["--raw", "--format=s16le", "--latency-msec=50"], "--rate=", "--channels="),
    ("arecord", &["-q", "-t", "raw", "-f", "S16_LE"], "--rate=", "--channels="),
];
/// Read at once, at most.
const CHUNK: usize = 8192;

pub(super) struct Recorder;

fn opened(format: AudioFormat) -> Result<Child, SpeechError> {
    let start = |(name, words, rate, channels): &(&str, &[&str], &str, &str)| {
        Command::new(name).args(*words).arg(format!("{rate}{}", format.sample_rate())).arg(format!("{channels}{}", format.channels())).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn().ok()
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

impl AudioInput for Recorder {
    fn start(&self, format: AudioFormat, sink: AudioSink, cx: &mut App) -> Result<Subscription, SpeechError> {
        let mut recorder = opened(format)?;
        let mut sound = recorder.stdout.take().ok_or(SpeechError::Unsupported)?;
        let (heard, hears) = async_channel::unbounded();
        std::thread::spawn(move || {
            let (mut held, mut chunk) = (Vec::new(), [0; CHUNK]);
            while let Ok(read @ 1..) = sound.read(&mut chunk) {
                held.extend_from_slice(&chunk[..read]);
                if heard.send_blocking(samples(&mut held)).is_err() {
                    break;
                }
            }
        });
        let task = cx.spawn(async move |cx| {
            while let Ok(samples) = hears.recv().await {
                cx.update(|cx| sink.push(samples, cx));
            }
            // It ended by itself: there is nothing to record from.
            cx.update(|cx| sink.error(SpeechError::NoInputDevice, cx));
        });
        Ok(Subscription::new(move || {
            drop(task);
            let _ = recorder.kill();
            let _ = recorder.wait();
        }))
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn a_sample_cut_in_two_waits_for_its_other_half() {
        let mut bytes = vec![1, 0, 255];
        assert_eq!((super::samples(&mut bytes), &*bytes), (vec![1], &[255u8][..]));
        bytes.push(255);
        assert_eq!((super::samples(&mut bytes), bytes.len()), (vec![-1], 0));
    }
}
