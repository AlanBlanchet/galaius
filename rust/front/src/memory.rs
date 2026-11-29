//! The memory gate (`limits.admission.SoftMemory`): no turn starts while the agents' memory, the computer's free memory
//! or the time it stalls on memory is past its limit.  A hold begun lasts until every figure is back under its release
//! share; when it began is shared state, read and written here as Python does.

use std::io;
use std::path::{Path, PathBuf};

use serde::Deserialize;

use crate::folder::AgentsFolder;
use crate::gate::{Gate, Hold, Subject};
use crate::rules::RULES;

/// The limits as the process that started the waiter reads them (`SoftMemory.model_dump`).
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SoftMemory {
    soft_percent: f64,
    release_percent: f64,
    /// The agents' slice; None where it does not exist.
    cgroup: Option<PathBuf>,
    pc_min_percent: f64,
    pc_release_percent: f64,
    meminfo: Option<PathBuf>,
    stall_percent: f64,
    stall_release_percent: f64,
    pressure: Option<PathBuf>,
}

/// One look at the computer; None where a figure cannot be measured, which then holds nothing.
#[derive(Debug, Default, PartialEq)]
struct Readings {
    /// The slice's working set, in percent of its cap.
    used: Option<f64>,
    /// The computer's free memory, in percent of its RAM.
    available: Option<f64>,
    /// The share of time every task of the computer stalled on memory, over 10 s and 60 s.
    stall: Option<(f64, f64)>,
    /// The same of the slice's own tasks, over 10 s.
    own_stall: Option<f64>,
}

impl SoftMemory {
    fn read(&self) -> Readings {
        let used = self.cgroup.as_deref().and_then(|group| Some(100.0 * working_set(group)? as f64 / cap(group)? as f64));
        let available = (self.pc_min_percent != 0.0).then(|| available_percent(self.meminfo.as_deref()?)).flatten();
        let stall = (self.stall_percent != 0.0).then(|| full_stall(self.pressure.as_deref()?)).flatten();
        let own_stall = stall.and(self.cgroup.as_deref()).and_then(|group| full_stall(&group.join("memory.pressure"))).map(|(short, _)| short);
        Readings { used, available, stall, own_stall }
    }

    /// Whether the hold stands, `begun` saying whether one already does.
    fn holds(&self, now: &Readings, begun: bool) -> bool {
        // The slice's own stall is the computer's too, and only freeing the slice ends it: it holds through `used` alone.
        let ours = now.own_stall.is_some_and(|own| own >= self.stall_percent);
        let over = now.used.is_some_and(|used| used >= self.soft_percent)
            || now.available.is_some_and(|free| free < self.pc_min_percent)
            || now.stall.is_some_and(|(short, _)| short >= self.stall_percent && !ours);
        let clear = now.used.is_none_or(|used| used < self.release_percent)
            && now.available.is_none_or(|free| free >= self.pc_release_percent)
            && (ours || now.stall.is_none_or(|(_, long)| long < self.stall_release_percent));
        !clear && (begun || over)
    }

    /// The hold now, its beginning kept in (or cleared from) the shared state.
    fn hold(&self, folder: &AgentsFolder, now: f64) -> io::Result<bool> {
        let readings = self.read();
        folder.shared_state(&RULES.line.memory_state, |raw| {
            let since = raw.as_deref().and_then(|bytes| std::str::from_utf8(bytes).ok()?.trim().parse::<f64>().ok());
            let held = self.holds(&readings, since.is_some());
            let replacement = match (held, since) {
                (true, None) => Some(format!("{now:?}").into_bytes()),
                (false, Some(_)) => Some(Vec::new()),
                _ => None,
            };
            Ok((held, replacement))
        })
    }
}

pub struct MemoryGate<'a> {
    pub limits: &'a SoftMemory,
    pub folder: &'a AgentsFolder,
    pub now: f64,
}

impl Gate for MemoryGate<'_> {
    /// A state that cannot be read or written holds nothing here: the full waiter then judges.
    fn check(&mut self, _: &Subject<'_>) -> Option<Hold> {
        self.limits.hold(self.folder, self.now).unwrap_or(false).then_some(Hold::Memory)
    }
}

fn read_number(path: &Path) -> Option<u64> {
    std::fs::read_to_string(path).ok()?.trim().parse().ok()
}

/// The lower of the group's `memory.max` and `memory.high`; None when it has neither.
fn cap(group: &Path) -> Option<u64> {
    ["memory.max", "memory.high"].iter().filter_map(|name| read_number(&group.join(name)).filter(|cap| *cap > 0)).min()
}

/// `memory.current` less the file cache the kernel drops first (`inactive_file`).
fn working_set(group: &Path) -> Option<u64> {
    let current = read_number(&group.join("memory.current"))?;
    let stat = std::fs::read_to_string(group.join("memory.stat")).ok()?;
    let inactive = stat.lines().find_map(|line| line.strip_prefix("inactive_file ")).map_or(Some(0), |value| value.trim().parse().ok())?;
    Some(current.saturating_sub(inactive))
}

/// `MemAvailable` in percent of `MemTotal`.
fn available_percent(meminfo: &Path) -> Option<f64> {
    let text = std::fs::read_to_string(meminfo).ok()?;
    let field =
        |name: &str| -> Option<f64> { text.lines().find_map(|line| line.strip_prefix(name)?.strip_prefix(':'))?.split_whitespace().next()?.parse().ok() };
    let total = field("MemTotal").filter(|total| *total > 0.0)?;
    Some(100.0 * field("MemAvailable")? / total)
}

/// The `full` line of a pressure file: (`avg10`, `avg60`).
fn full_stall(pressure: &Path) -> Option<(f64, f64)> {
    let text = std::fs::read_to_string(pressure).ok()?;
    let line = text.lines().find_map(|line| line.strip_prefix("full "))?;
    let field = |name: &str| line.split_whitespace().find_map(|pair| pair.strip_prefix(name)?.strip_prefix('=')?.parse::<f64>().ok());
    Some((field("avg10")?, field("avg60")?))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn limits() -> SoftMemory {
        serde_json::from_str(
            r#"{"soft_percent":85,"release_percent":80,"cgroup":null,"pc_min_percent":15,"pc_release_percent":20,
                "meminfo":null,"stall_percent":5.0,"stall_release_percent":1.0,"pressure":null}"#,
        )
        .unwrap()
    }

    fn used(used: f64) -> Readings {
        Readings { used: Some(used), ..Readings::default() }
    }

    #[test]
    fn a_hold_begins_past_the_soft_share_and_ends_under_the_release_share() {
        let limits = limits();
        assert!(!limits.holds(&used(84.9), false) && limits.holds(&used(85.0), false));
        assert!(limits.holds(&used(80.0), true), "between the two: held while begun");
        assert!(!limits.holds(&used(80.0), false), "between the two: never begun there");
        assert!(!limits.holds(&used(79.9), true));
        assert!(!limits.holds(&Readings::default(), true) && !limits.holds(&Readings::default(), false), "nothing measurable holds nothing");
    }

    #[test]
    fn the_computer_short_of_memory_or_stalling_holds_and_the_slice_s_own_stall_never_does() {
        let limits = limits();
        let free = |free: f64| Readings { available: Some(free), ..Readings::default() };
        assert!(limits.holds(&free(14.9), false) && !limits.holds(&free(15.0), false));
        assert!(limits.holds(&free(19.9), true) && !limits.holds(&free(20.0), true));
        let stall = |short: f64, long: f64, own: Option<f64>| Readings { stall: Some((short, long)), own_stall: own, ..Readings::default() };
        assert!(limits.holds(&stall(5.0, 1.0, None), false));
        assert!(!limits.holds(&stall(5.0, 0.9, None), false), "the last minute already under the release share: clear, as Python judges it");
        assert!(limits.holds(&stall(0.0, 1.0, None), true) && !limits.holds(&stall(0.0, 0.9, None), true));
        assert!(!limits.holds(&stall(50.0, 50.0, Some(5.0)), false) && !limits.holds(&stall(50.0, 50.0, Some(5.0)), true));
    }

    #[test]
    fn the_figures_are_read_as_the_kernel_writes_them() {
        let folder = tempfile::tempdir().unwrap();
        let put = |name: &str, body: &str| {
            std::fs::write(folder.path().join(name), body).unwrap();
            folder.path().join(name)
        };
        put("memory.max", "2000\n");
        put("memory.high", "max\n");
        put("memory.current", "1500\n");
        put("memory.stat", "anon 1\ninactive_file 500\nworkingset_refault 2\n");
        assert_eq!((cap(folder.path()), working_set(folder.path())), (Some(2000), Some(1000)));
        put("memory.high", "800\n");
        assert_eq!(cap(folder.path()), Some(800), "the lower cap");
        let meminfo = put("meminfo", "MemTotal:       2000 kB\nMemFree: 1 kB\nMemAvailable:    500 kB\n");
        assert_eq!(available_percent(&meminfo), Some(25.0));
        let pressure = put("pressure", "some avg10=9.00 avg60=9.00 avg300=0 total=1\nfull avg10=2.50 avg60=0.75 avg300=0 total=1\n");
        assert_eq!(full_stall(&pressure), Some((2.5, 0.75)));
        assert_eq!(full_stall(&folder.path().join("absent")), None);
    }
}
