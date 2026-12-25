//! Figures of the times the bench measured.

use std::time::Duration;

/// The `share` percentile of `values` in ms (0 for none).
pub fn percentile(values: &[Duration], share: f64) -> f64 {
    let mut ms: Vec<f64> = values.iter().map(|value| value.as_secs_f64() * 1000.0).collect();
    ms.sort_by(f64::total_cmp);
    ms.get(((ms.len() as f64 * share).ceil() as usize).clamp(1, ms.len().max(1)) - 1).copied().unwrap_or(0.0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_percentile_is_a_value_measured() {
        let measured: Vec<Duration> = (1..=100).rev().map(Duration::from_millis).collect();
        assert_eq!([0.5, 0.95, 1.0].map(|share| percentile(&measured, share)), [50.0, 95.0, 100.0]);
        assert_eq!(percentile(&[], 0.5), 0.0);
    }
}
