//! `galaius/data/place_rules.json`, the file the Python CLI reads its rules from, built into this program.

use std::collections::HashMap;
use std::sync::LazyLock;

use serde::Deserialize;

/// `galaius.config.place_rules.LineRules`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LineRules {
    pub state: String,
    pub ready_state: String,
    pub memory_state: String,
    /// How many times the free memory a hold waits for makes a stall of the computer no shortage.
    pub roomy_shares: f64,
    pub poll_seconds: f64,
    pub ready_ttl_seconds: f64,
    pub ready_refresh_seconds: f64,
    pub stale_seconds: f64,
    pub hold_recheck_seconds: f64,
    pub switch_recheck_seconds: f64,
    pub yielded_exit: i32,
    /// Its file name, which Python looks for beside the runtime's interpreter.
    #[allow(dead_code)]
    pub native_program: String,
    pub native_recheck_seconds: f64,
    pub native_backoff_max_seconds: f64,
}

/// `galaius.config.place_rules.HubRules`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct HubRules {
    pub state: String,
    pub poll_seconds: f64,
    pub working_seconds: f64,
    pub idle_seconds: f64,
    pub deciders_max: usize,
    pub decider_idle_seconds: f64,
    pub decider_retry_seconds: f64,
}

/// `galaius.config.place_rules.PlaceRules`: a field added there and not here fails this program's tests.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PlaceRules {
    pub at_work: Vec<String>,
    pub terminal_statuses: Vec<String>,
    pub formerly_interrupted: String,
    pub tool_prefix: String,
    pub light_tools: Vec<String>,
    pub light_own_tools: Vec<String>,
    pub light_own_prefixes: Vec<String>,
    pub unqueued_roles: Vec<String>,
    pub direction_roles: Vec<String>,
    pub waiting_gap_seconds: f64,
    pub wait_interval_seconds: f64,
    pub wait_default_timeout: f64,
    pub aside_state: String,
    pub aside_grace_seconds: f64,
    pub waiting_flag_minutes: f64,
    pub waited_named_max: usize,
    pub its_agents: String,
    pub aside_said: String,
    pub resting_said: String,
    pub rest_seconds: f64,
    pub rest_shells: Vec<String>,
    pub rest_program: String,
    pub line: LineRules,
    pub hub: HubRules,
    pub system_senders: HashMap<String, String>,
    pub front_wait_variable: String,
    pub settings_read_at_default: Vec<String>,
}

pub static RULES: LazyLock<PlaceRules> =
    LazyLock::new(|| serde_json::from_str(include_str!("../../../galaius/data/place_rules.json")).expect("the rules built in parse: tested"));

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_rules_built_in_parse_and_say_something() {
        assert!(!RULES.at_work.is_empty() && !RULES.light_tools.is_empty() && RULES.wait_interval_seconds > 0.0);
        assert_eq!(RULES.settings_read_at_default.len(), 2);
        assert!(RULES.line.poll_seconds + RULES.line.ready_refresh_seconds < RULES.line.ready_ttl_seconds);
    }
}
