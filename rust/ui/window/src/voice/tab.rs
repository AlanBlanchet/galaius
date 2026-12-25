//! A browser tab's microphone: asked for by the browser itself the first time, its sound read as samples.

use galaius_ui_core::platform::Pending;
use gpui_kit::component::speech::{AudioFormat, AudioInput, AudioSink, SpeechError};
use gpui_kit::{App, Subscription};
use wasm_bindgen::prelude::Closure;
use wasm_bindgen::{JsCast, JsValue};
use wasm_bindgen_futures::JsFuture;
use web_sys::{AudioContext, AudioProcessingEvent, DomException, MediaDeviceInfo, MediaDeviceKind, MediaDevices, MediaStream, MediaStreamConstraints, MediaStreamTrack, ScriptProcessorNode};

use super::{Microphone as Named, Picked};

/// The samples the browser hands over at once.
const CHUNK: u32 = 4096;

pub(super) struct Microphone(pub Picked);

fn devices() -> Option<MediaDevices> {
    web_sys::window()?.navigator().media_devices().ok()
}

/// The microphones the browser names: none before it was allowed one.
pub(super) fn microphones() -> Pending<Vec<Named>> {
    Box::pin(async move {
        let Some(asked) = devices().and_then(|devices| devices.enumerate_devices().ok()) else { return Vec::new() };
        let Ok(found) = JsFuture::from(asked).await else { return Vec::new() };
        let heard = js_sys::Array::from(&found).iter().filter_map(|device| device.dyn_into::<MediaDeviceInfo>().ok());
        heard
            .filter(|device| device.kind() == MediaDeviceKind::Audioinput && !device.device_id().is_empty() && !device.label().is_empty() && device.device_id() != "communications")
            .map(|device| Named { default: device.device_id() == "default", id: device.device_id(), name: device.label() })
            .collect()
    })
}

/// The microphone open, closed when dropped.
struct Open {
    stream: MediaStream,
    context: AudioContext,
    node: ScriptProcessorNode,
    _heard: Closure<dyn FnMut(AudioProcessingEvent)>,
}

impl Drop for Open {
    fn drop(&mut self) {
        self.node.set_onaudioprocess(None);
        close(&self.stream);
        let _ = self.context.close();
    }
}

fn close(stream: &MediaStream) {
    stream.get_tracks().iter().filter_map(|track| track.dyn_into::<MediaStreamTrack>().ok()).for_each(|track| track.stop());
}

fn why(error: JsValue) -> SpeechError {
    match error.dyn_ref::<DomException>().map(DomException::name).unwrap_or_default().as_str() {
        "NotAllowedError" | "SecurityError" => SpeechError::PermissionDenied,
        "NotReadableError" | "AbortError" => SpeechError::input(std::io::Error::other("another program holds it")),
        _ => SpeechError::NoInputDevice,
    }
}

/// Sound brought from the browser's own rate to the one asked: each sample the mean of those it stands for.
struct Slower {
    step: f64,
    /// How much of the sample being made is there, and its sum.
    had: f64,
    sum: f64,
}

impl Slower {
    fn slow(&mut self, sound: &[f32]) -> Vec<i16> {
        let mut out = Vec::with_capacity((sound.len() as f64 / self.step) as usize + 1);
        for sample in sound {
            let mut left = 1.0;
            while self.had + left >= self.step {
                let part = self.step - self.had;
                let mean = (self.sum + f64::from(*sample) * part) / self.step;
                out.push((mean.clamp(-1.0, 1.0) * f64::from(i16::MAX)) as i16);
                left -= part;
                (self.had, self.sum) = (0.0, 0.0);
            }
            self.had += left;
            self.sum += f64::from(*sample) * left;
        }
        out
    }
}

/// `asked` for now, while the browser still sees his press.
fn asked(picked: Option<&str>) -> Result<Pending<Result<MediaStream, SpeechError>>, SpeechError> {
    let devices = devices().ok_or(SpeechError::Unsupported)?;
    let wants = MediaStreamConstraints::new();
    let clean = js_sys::Object::new();
    for word in ["echoCancellation", "noiseSuppression"] {
        let _ = js_sys::Reflect::set(&clean, &word.into(), &JsValue::TRUE);
    }
    // The one he picked where it is plugged in, else the browser's own.
    if let Some(picked) = picked {
        let _ = js_sys::Reflect::set(&clean, &"deviceId".into(), &picked.into());
    }
    wants.set_audio(&clean);
    let stream = devices.get_user_media_with_constraints(&wants).map_err(|_| SpeechError::Unsupported)?;
    Ok(Box::pin(async move { JsFuture::from(stream).await.map(JsCast::unchecked_into).map_err(why) }))
}

fn listen(stream: MediaStream, format: AudioFormat, heard: async_channel::Sender<Vec<i16>>) -> Result<Open, JsValue> {
    let context = AudioContext::new()?;
    let source = context.create_media_stream_source(&stream)?;
    let node = context.create_script_processor_with_buffer_size_and_number_of_input_channels_and_number_of_output_channels(CHUNK, 1, 1)?;
    let mut slower = Slower { step: f64::from(context.sample_rate()) / f64::from(format.sample_rate()), had: 0.0, sum: 0.0 };
    let hears = Closure::<dyn FnMut(AudioProcessingEvent)>::new(move |event: AudioProcessingEvent| {
        if let Ok(sound) = event.input_buffer().and_then(|sound| sound.get_channel_data(0)) {
            let _ = heard.try_send(slower.slow(&sound));
        }
    });
    node.set_onaudioprocess(Some(hears.as_ref().unchecked_ref()));
    source.connect_with_audio_node(&node)?;
    // It runs only while it leads somewhere; what it gives out is silence.
    node.connect_with_audio_node(&context.destination())?;
    Ok(Open { stream, context, node, _heard: hears })
}

impl AudioInput for Microphone {
    fn start(&self, format: AudioFormat, sink: AudioSink, cx: &mut App) -> Result<Subscription, SpeechError> {
        let stream = asked(self.0.borrow().as_deref())?;
        let (heard, hears) = async_channel::unbounded();
        let over = hears.clone();
        cx.spawn(async move |cx| {
            let opened = match stream.await {
                // Ended before the browser answered.
                Ok(stream) if hears.is_closed() => return close(&stream),
                Ok(stream) => listen(stream, format, heard).map_err(why),
                Err(error) => Err(error),
            };
            let _open = match opened {
                Ok(open) => open,
                Err(error) => return cx.update(|cx| sink.error(error, cx)),
            };
            while let Ok(samples) = hears.recv().await {
                cx.update(|cx| sink.push(samples, cx));
            }
        })
        // Never dropped while it waits: the browser would open the microphone for nobody.
        .detach();
        Ok(Subscription::new(move || {
            over.close();
        }))
    }
}
