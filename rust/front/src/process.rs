//! What `/proc` says of a process, read as `galaius.host.processes` reads it.

use crate::rules::RULES;

/// State letter and start time (clock ticks since boot, field 22) of a process.
#[derive(Debug, PartialEq, Eq)]
pub struct Stat {
    pub state: char,
    pub started: i64,
}

impl Stat {
    /// The fields restart after the last `)`: the command name (field 2) may hold spaces and parentheses.
    pub fn parse(line: &str) -> Option<Self> {
        let (_, after) = line.rsplit_once(')')?;
        let mut fields = after.split_ascii_whitespace();
        let state = fields.next()?.chars().next()?;
        // `starttime` is field 22; `state` was field 3, so 18 more are skipped.
        let started = fields.nth(18)?.parse().ok()?;
        Some(Self { state, started })
    }

    pub fn of(pid: i64) -> Option<Self> {
        Self::parse(&std::fs::read_to_string(format!("/proc/{pid}/stat")).ok()?)
    }

    /// A zombie, or one being removed: it exited though its pid still answers.
    pub fn exited(&self) -> bool {
        matches!(self.state, 'Z' | 'X')
    }
}

/// What can be said of the process a record names.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Liveness {
    Running,
    /// That very process ended, or none was named: this record names a running one never again.
    Ended,
    /// Not certainly running, and it may yet be: a pid recorded with no start time, a file that cannot be read now.
    Unknown,
}

/// Process `pid`, started at `started` when that was recorded.
pub fn liveness(pid: Option<i64>, started: Option<i64>) -> Liveness {
    let Some(pid) = pid.filter(|pid| *pid > 0) else { return Liveness::Ended };
    // Gone, with a start time to tell it from any later process given its pid: it never comes back.
    let ended = if started.is_some() { Liveness::Ended } else { Liveness::Unknown };
    match std::fs::read_to_string(format!("/proc/{pid}/stat")) {
        Ok(line) => match Stat::parse(&line) {
            Some(stat) if !stat.exited() && started.is_none_or(|started| started == stat.started) => Liveness::Running,
            Some(_) => ended,
            None => Liveness::Unknown,
        },
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => ended,
        Err(_) => Liveness::Unknown,
    }
}

/// Whether the process is certainly still running (`AgentRun.process_running`).
pub fn running(pid: Option<i64>, started: Option<i64>) -> bool {
    liveness(pid, started) == Liveness::Running
}

/// The direct children of `pid` (`/proc/<pid>/task/*/children`); none when it cannot be read.
fn children(pid: i64) -> Vec<i64> {
    let Ok(tasks) = std::fs::read_dir(format!("/proc/{pid}/task")) else { return Vec::new() };
    tasks
        .flatten()
        .filter_map(|task| std::fs::read_to_string(task.path().join("children")).ok())
        .flat_map(|listed| listed.split_ascii_whitespace().filter_map(|child| child.parse().ok()).collect::<Vec<_>>())
        .collect()
}

/// `pid` and every process above it, nearest first (`host.processes.process_ancestry`).
pub fn ancestry(pid: i64) -> Vec<i64> {
    let above = |pid: i64| -> Option<i64> {
        let stat = std::fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
        stat.rsplit_once(')')?.1.split_ascii_whitespace().nth(1)?.parse().ok().filter(|parent| *parent > 0)
    };
    std::iter::successors(Some(pid), |pid| above(*pid)).take(256).collect()
}

/// The systemd unit holding `pid`, from its cgroup path (`host.processes.process_unit`).
pub fn unit(pid: i64) -> Option<String> {
    let listed = std::fs::read_to_string(format!("/proc/{pid}/cgroup")).ok()?;
    let path = listed.lines().find_map(|line| line.strip_prefix("0::"))?;
    let leaf = path.trim_end_matches('/').rsplit('/').next()?;
    (leaf.ends_with(".scope") || leaf.ends_with(".service")).then(|| leaf.to_owned())
}

fn program(pid: i64) -> Option<String> {
    Some(std::fs::read_to_string(format!("/proc/{pid}/comm")).ok()?.trim().to_owned())
}

/// Whether `pid` (an agent CLI) only waits out a timer: it has a shell child (a tool call's) and every process at the
/// end of its tool shells' trees is the timer's program (`host.processes.sleeps_in_shell`).
pub fn sleeps_in_shell(pid: i64) -> bool {
    let mut leaves: Vec<Option<String>> = Vec::new();
    for shell in children(pid).into_iter().filter(|child| program(*child).is_some_and(|name| RULES.rest_shells.contains(&name))) {
        let (mut below, mut depth) = (vec![shell], 0);
        while !below.is_empty() && depth < 16 {
            let ended: Vec<(i64, Vec<i64>)> = below.iter().map(|node| (*node, children(*node))).collect();
            leaves.extend(ended.iter().filter(|(node, under)| under.is_empty() && *node != shell).map(|(node, _)| program(*node)));
            below = ended.into_iter().flat_map(|(_, under)| under).collect();
            depth += 1;
        }
    }
    !leaves.is_empty() && leaves.iter().all(|leaf| leaf.as_deref() == Some(RULES.rest_program.as_str()))
}

/// `command` leading a session of its own once started: no signal of this process's terminal or group reaches it.
pub fn leading(command: &mut std::process::Command) -> &mut std::process::Command {
    use std::os::unix::process::CommandExt;
    // SAFETY: the closure runs in the child between fork and exec, where only async-signal-safe calls are allowed:
    // `setsid` is one, and it allocates nothing.  Safe Rust has no stable way to make a child lead its own session.
    unsafe { command.pre_exec(|| rustix::process::setsid().map(drop).map_err(std::io::Error::from)) }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn line(comm: &str, state: &str, start: &str) -> String {
        let middle = (4..22).map(|field| field.to_string()).collect::<Vec<_>>().join(" ");
        format!("12 ({comm}) {state} {middle} {start} 23 24")
    }

    #[test]
    fn a_command_name_with_spaces_and_parentheses_does_not_shift_the_fields() {
        assert_eq!(Stat::parse(&line("a ) (b c", "S", "991")), Some(Stat { state: 'S', started: 991 }));
    }

    #[test]
    fn truncated_or_foreign_lines_are_refused() {
        assert_eq!(Stat::parse(""), None);
        assert_eq!(Stat::parse("12 (x) S 1 2"), None);
        assert_eq!(Stat::parse("no parenthesis"), None);
    }

    #[test]
    fn only_a_shell_waiting_on_a_sleep_is_asleep() {
        use std::os::unix::process::CommandExt;
        let sleeping = |command: &str| {
            // This test process is the agent: its child shell the tool call.  A group of its own, ended whole (a grandchild
            // left behind would hold the test run's output open), and no output of the test's to hold.
            let mut agent = std::process::Command::new("sh")
                .args(["-c", &format!("bash -c '{command}'; true")])
                .process_group(0)
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .spawn()
                .unwrap();
            std::thread::sleep(std::time::Duration::from_millis(500));
            let asleep = sleeps_in_shell(i64::from(agent.id()));
            let group = rustix::process::Pid::from_child(&agent);
            rustix::process::kill_process_group(group, rustix::process::Signal::TERM).unwrap();
            let _ = agent.wait();
            asleep
        };
        assert!(sleeping("sleep 20; true"));
        assert!(!sleeping("tail -f /dev/null; true"));
        assert!(!sleeps_in_shell(i64::from(i32::MAX)), "no such process");
    }

    #[test]
    fn a_zombie_and_a_reused_pid_are_not_running() {
        let me = i64::from(std::process::id());
        let stat = Stat::of(me).expect("own stat");
        assert!(running(Some(me), None) && running(Some(me), Some(stat.started)));
        assert!(!running(Some(me), Some(stat.started + 1)), "another process was given the pid");
        assert!(!running(None, None) && !running(Some(0), None) && !running(Some(-1), None));
        assert_eq!(liveness(Some(me), Some(stat.started + 1)), Liveness::Ended);
        assert_eq!(liveness(Some(i64::from(i32::MAX)), Some(1)), Liveness::Ended);
        assert_eq!(liveness(Some(i64::from(i32::MAX)), None), Liveness::Unknown, "a later process may be given the pid");
        assert!(Stat { state: 'Z', started: 1 }.exited() && Stat { state: 'X', started: 1 }.exited());
    }
}
