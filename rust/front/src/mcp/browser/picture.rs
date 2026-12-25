//! Which part of a capture is handed back, and how big (`galaius.desktop.frames.Framing`, `galaius.server.pictures`): cropped and
//! shrunk as Pillow does, to the same bytes of pixels.

use std::io::Cursor;

use super::value::short_text;

/// Tallest picture handed over (`pictures.MAX_HEIGHT`).
const MAX_HEIGHT: u32 = 2048;
/// Largest encoded one (`pictures.MAX_BYTES`): one above it is shrunk until it fits.
const MAX_BYTES: usize = 3_500_000;

#[derive(Debug, Clone, Copy, Default)]
pub struct Framing {
    /// x, y, width, height in the capture's own pixels.
    pub region: Option<(i64, i64, i64, i64)>,
    pub max_width: Option<u32>,
    pub max_height: Option<u32>,
}

/// What a capture became: its bytes, and how its points map back to the capture's; "" when nothing changed.
pub struct Framed {
    pub png: Vec<u8>,
    pub note: String,
}

impl Framing {
    pub fn apply(&self, png: &[u8]) -> Result<Framed, String> {
        let same = || Framed { png: png.to_vec(), note: String::new() };
        if self.region.is_none() && self.max_width.is_none() && self.max_height.is_none() {
            return Ok(same());
        }
        let mut pixels = Pixels::read(png)?;
        let (width, height) = (pixels.width as i64, pixels.height as i64);
        let whole = (0, 0, width, height);
        let (x, y, w, h) = self.region.unwrap_or(whole);
        if x < 0 || y < 0 || w <= 0 || h <= 0 || x.saturating_add(w) > width || y.saturating_add(h) > height {
            return Err(format!("region {w}x{h}+{x}+{y} is not inside the {width}x{height} capture — give x, y, w, h in the captured image's pixels"));
        }
        let cropped = (x, y, w, h) != whole;
        if cropped {
            pixels = pixels.cropped(x as usize, y as usize, w as usize, h as usize);
        }
        let over = |size: i64, most: Option<u32>| most.map_or(1.0, |most| size as f64 / f64::from(most));
        let scale = over(w, self.max_width).max(over(h, self.max_height)).max(1.0);
        if scale == 1.0 && !cropped {
            return Ok(same());
        }
        if scale != 1.0 {
            let shrunk = |size: i64| (size as f64 / scale).round_ties_even().max(1.0) as usize;
            pixels = pixels.shrunk(shrunk(w), shrunk(h));
        }
        let by = short_text(scale);
        let down = if scale == 1.0 { String::new() } else { format!(", downscaled scale {by}") };
        let note = format!(
            "(image {}x{} = capture region {w}x{h}+{x}+{y}{down}; an image point (u, v) is capture point ({x} + u*{by}, {y} + v*{by}))",
            pixels.width, pixels.height
        );
        Ok(Framed { png: pixels.written()?, note })
    }

    /// The picture to hand the caller, at most `max_width` wide unless its call named another width; its note says how its points
    /// map back when it is smaller than what the call framed.
    pub fn shown(&self, png: &[u8], max_width: u32) -> Result<Framed, String> {
        let asked = self.apply(png)?.note;
        let mut capped = Self { max_width: Some(self.max_width.unwrap_or(max_width)), max_height: Some(MAX_HEIGHT), ..*self };
        loop {
            let framed = capped.apply(png)?;
            let width = capped.max_width.unwrap_or(max_width);
            if framed.png.len() <= MAX_BYTES || width < 64 {
                let note = if framed.note == asked { String::new() } else { format!("smaller than the capture {}", framed.note) };
                return Ok(Framed { note, ..framed });
            }
            capped.max_width = Some(width * 3 / 4);
        }
    }
}

struct Pixels {
    width: usize,
    height: usize,
    /// Bytes of one pixel, one per channel.
    channels: usize,
    data: Vec<u8>,
}

impl Pixels {
    fn read(png: &[u8]) -> Result<Self, String> {
        let unreadable = |error: png::DecodingError| format!("unreadable capture: {error}");
        let mut decoder = png::Decoder::new(Cursor::new(png));
        decoder.set_transformations(png::Transformations::normalize_to_color8());
        let mut reader = decoder.read_info().map_err(unreadable)?;
        let mut data = vec![0; reader.output_buffer_size().ok_or("unreadable capture: too large")?];
        let info = reader.next_frame(&mut data).map_err(unreadable)?;
        data.truncate(info.buffer_size());
        Ok(Self { width: info.width as usize, height: info.height as usize, channels: info.color_type.samples(), data })
    }

    fn written(&self) -> Result<Vec<u8>, String> {
        let mut png = Vec::new();
        let mut encoder = png::Encoder::new(&mut png, self.width as u32, self.height as u32);
        encoder.set_color(match self.channels {
            1 => png::ColorType::Grayscale,
            2 => png::ColorType::GrayscaleAlpha,
            3 => png::ColorType::Rgb,
            _ => png::ColorType::Rgba,
        });
        encoder.set_depth(png::BitDepth::Eight);
        let written = encoder.write_header().and_then(|mut writer| {
            writer.write_image_data(&self.data)?;
            writer.finish()
        });
        written.map_err(|error| format!("the picture could not be written: {error}"))?;
        Ok(png)
    }

    /// The rectangle, already checked to lie inside.
    fn cropped(&self, x: usize, y: usize, width: usize, height: usize) -> Self {
        let (row, from, wide) = (self.width * self.channels, x * self.channels, width * self.channels);
        let data = self.data.chunks_exact(row).skip(y).take(height).flat_map(|line| &line[from..from + wide]).copied().collect();
        Self { width, height, channels: self.channels, data }
    }

    /// `Image.resize(…, LANCZOS)`: across, then down.  A page's capture is opaque, so its channels are independent.
    fn shrunk(&self, width: usize, height: usize) -> Self {
        let across = Weights::of(self.width, width);
        let down = Weights::of(self.height, height);
        let channels = self.channels;
        let mut narrow = vec![0; width * self.height * channels];
        for (line, into) in self.data.chunks_exact(self.width * channels).zip(narrow.chunks_exact_mut(width * channels)) {
            for (x, pixel) in into.chunks_exact_mut(channels).enumerate() {
                let (first, weights) = across.at(x);
                for (channel, value) in pixel.iter_mut().enumerate() {
                    *value = settled(weights.iter().zip(line[first * channels + channel..].iter().step_by(channels)));
                }
            }
        }
        let mut data = vec![0; width * height * channels];
        for (y, into) in data.chunks_exact_mut(width * channels).enumerate() {
            let (first, weights) = down.at(y);
            for (at, value) in into.iter_mut().enumerate() {
                *value = settled(weights.iter().zip(narrow[first * width * channels + at..].iter().step_by(width * channels)));
            }
        }
        Self { width, height, channels, data }
    }
}

/// Pillow's fixed point: 8 bits of colour and 2 of headroom in 32.
const PRECISION: u32 = 32 - 8 - 2;

fn settled<'a>(weighed: impl Iterator<Item = (&'a i32, &'a u8)>) -> u8 {
    let sum = weighed.fold(1i64 << (PRECISION - 1), |sum, (weight, value)| sum + i64::from(*weight) * i64::from(*value));
    (sum >> PRECISION).clamp(0, 255) as u8
}

/// What each point of a shrunk line takes of the line it comes from.
struct Weights(Vec<(usize, Vec<i32>)>);

impl Weights {
    fn of(from: usize, to: usize) -> Self {
        const LOBES: f64 = 3.0;
        let lanczos = |x: f64| {
            let sinc = |x: f64| if x == 0.0 { 1.0 } else { (x * std::f64::consts::PI).sin() / (x * std::f64::consts::PI) };
            if (-LOBES..LOBES).contains(&x) { sinc(x) * sinc(x / LOBES) } else { 0.0 }
        };
        let scale = from as f64 / to as f64;
        let stretch = scale.max(1.0);
        let support = LOBES * stretch;
        let point = |at: usize| {
            let center = (at as f64 + 0.5) * scale;
            let first = ((center - support + 0.5).max(0.0)) as usize;
            let last = ((center + support + 0.5) as usize).min(from);
            let weights: Vec<f64> = (first..last).map(|x| lanczos((x as f64 - center + 0.5) / stretch)).collect();
            let total: f64 = weights.iter().sum();
            let whole = |weight: &f64| (weight / total * f64::from(1u32 << PRECISION)).round() as i32;
            (first, weights.iter().map(whole).collect())
        };
        Self((0..to).map(point).collect())
    }

    fn at(&self, point: usize) -> (usize, &[i32]) {
        let (first, weights) = &self.0[point];
        (*first, weights)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn capture(width: usize, height: usize) -> Vec<u8> {
        let data = (0..width * height).flat_map(|at| [(at % 251) as u8, (at / width * 7 % 256) as u8, (at * at % 256) as u8]).collect();
        Pixels { width, height, channels: 3, data }.written().unwrap()
    }

    #[test]
    fn a_capture_is_cropped_then_shrunk_and_says_how_to_map_back() {
        let png = capture(1280, 720);
        let framed = Framing { max_width: Some(300), ..Framing::default() }.apply(&png).unwrap();
        assert_eq!(framed.note, "(image 300x169 = capture region 1280x720+0+0, downscaled scale 4.26667; an image point (u, v) is capture point (0 + u*4.26667, 0 + v*4.26667))");
        let framed = Framing { region: Some((10, 20, 200, 100)), ..Framing::default() }.apply(&png).unwrap();
        assert_eq!(framed.note, "(image 200x100 = capture region 200x100+10+20; an image point (u, v) is capture point (10 + u*1, 20 + v*1))");
        let (part, whole) = (Pixels::read(&framed.png).unwrap(), Pixels::read(&png).unwrap());
        assert_eq!(part.data[..600], whole.data[(20 * 1280 + 10) * 3..(20 * 1280 + 210) * 3]);
        let refused = Framing { region: Some((1200, 0, 200, 100)), ..Framing::default() }.apply(&png).err().unwrap();
        assert_eq!(refused, "region 200x100+1200+0 is not inside the 1280x720 capture — give x, y, w, h in the captured image's pixels");
    }

    #[test]
    fn a_picture_as_wide_as_allowed_is_the_capture_itself() {
        let png = capture(640, 300);
        let framed = Framing::default().shown(&png, 1280).unwrap();
        assert!(framed.png == png && framed.note.is_empty());
        let framed = Framing::default().shown(&png, 320).unwrap();
        assert!(framed.note.starts_with("smaller than the capture (image 320x150 = "));
        assert!(Framing::default().shown(&capture(4, 6000), 1280).unwrap().note.contains("(image 1x2048 = "));
    }
}
