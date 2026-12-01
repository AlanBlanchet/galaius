//! Frame times: the gap between two frames the window presented, while it draws every frame (`GALAIUS_WINDOW_BENCH`).

use std::time::{Duration, Instant};

#[derive(Debug, Default, Clone)]
pub struct Meter {
    last: Option<Instant>,
    gaps: Vec<Duration>,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Summary {
    pub frames: usize,
    pub p50_ms: f64,
    pub p95_ms: f64,
    pub p99_ms: f64,
    pub max_ms: f64,
}

impl Meter {
    pub fn frame(&mut self, at: Instant) {
        if let Some(last) = self.last.replace(at) {
            self.gaps.push(at - last);
        }
    }

    pub fn summary(&self) -> Option<Summary> {
        let mut gaps: Vec<f64> = self.gaps.iter().map(|gap| gap.as_secs_f64() * 1000.0).collect();
        if gaps.is_empty() {
            return None;
        }
        gaps.sort_by(f64::total_cmp);
        let at = |share: f64| gaps[((gaps.len() as f64 * share).ceil() as usize).clamp(1, gaps.len()) - 1];
        Some(Summary { frames: gaps.len(), p50_ms: at(0.50), p95_ms: at(0.95), p99_ms: at(0.99), max_ms: *gaps.last().expect("not empty") })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn percentiles_of_the_gaps_between_frames() {
        let start = Instant::now();
        let mut meter = Meter::default();
        assert_eq!(meter.summary(), None);
        for ms in (0..=100).map(|frame| frame * 10) {
            meter.frame(start + Duration::from_millis(ms));
        }
        meter.frame(start + Duration::from_millis(1100)); // one 100 ms hitch
        let summary = meter.summary().unwrap();
        assert_eq!((summary.frames, summary.p50_ms.round(), summary.p99_ms.round(), summary.max_ms.round()), (101, 10.0, 10.0, 100.0));
    }
}
