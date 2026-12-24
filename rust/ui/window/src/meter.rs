//! Frame times: the gap between two frames the window presented, while it draws every frame (`GALAIUS_WINDOW_BENCH`).

use std::time::Duration;

use web_time::Instant;

#[derive(Debug, Default, Clone)]
pub struct Meter {
    last: Option<Instant>,
    gaps: Vec<Duration>,
    /// The drawing thread's time on a CPU and waiting for one (the kernel's run queue) at the last frame, and between frames.
    sched: Option<(u64, u64)>,
    pub on_cpu: Vec<Duration>,
    pub queued: Vec<Duration>,
}

/// This thread's time on a CPU and waiting on the run queue so far (ns; `/proc/thread-self/schedstat`), None where the
/// kernel does not say (another system, schedstats off).
pub fn sched() -> Option<(u64, u64)> {
    let said = std::fs::read_to_string("/proc/thread-self/schedstat").ok()?;
    let mut fields = said.split_whitespace().map(|field| field.parse::<u64>().ok());
    Some((fields.next()??, fields.next()??))
}

/// The `share` percentile of `values` in ms (0 for none).
pub fn percentile(values: &[Duration], share: f64) -> f64 {
    let mut ms: Vec<f64> = values.iter().map(|value| value.as_secs_f64() * 1000.0).collect();
    ms.sort_by(f64::total_cmp);
    ms.get(((ms.len() as f64 * share).ceil() as usize).clamp(1, ms.len().max(1)) - 1).copied().unwrap_or(0.0)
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
        let now = sched();
        if let (Some((cpu, wait)), Some((cpu_before, wait_before))) = (now, self.sched) {
            self.on_cpu.push(Duration::from_nanos(cpu.saturating_sub(cpu_before)));
            self.queued.push(Duration::from_nanos(wait.saturating_sub(wait_before)));
        }
        self.sched = now;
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
