//! Who asks (`account.caller.Caller`, `registry.resolve_session_id`, `run_ledger.own_conversation`): the run whose own
//! scope this process lives in, else what its environment says.

use super::ledger::Ledger;
use super::{Doubt, Sure};
use crate::process;
use crate::records::valid_id;

/// How a run's own scope is named (`host.processes.RUN_SCOPE_PREFIX`): this, the run id, a nonce.
const RUN_SCOPE_PREFIX: &str = "galaius-run-";
/// Where each agent CLI says which conversation a command it runs is in (`Caller.THREAD`).
const THREADS: [&str; 2] = ["CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID"];

fn said(name: &str) -> Sure<Option<String>> {
    match std::env::var(name) {
        Ok(value) => Ok(Some(value).filter(|value| !value.is_empty())),
        Err(std::env::VarError::NotPresent) => Ok(None),
        Err(std::env::VarError::NotUnicode(_)) => Err(Doubt("an environment that is not text")),
    }
}

/// The run `unit` is named for (`host.processes.unit_run`).
fn unit_run(unit: &str) -> Option<&str> {
    let named = unit.strip_prefix(RUN_SCOPE_PREFIX)?.strip_suffix(".scope")?;
    let (run, nonce) = named.rsplit_once('-')?;
    let hex = |text: &str, length: usize| text.len() == length && text.bytes().all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte));
    let parts: Vec<&str> = run.split('-').collect();
    (hex(nonce, 8) && parts.len() == 5 && parts.iter().zip([8, 4, 4, 4, 12]).all(|(part, length)| hex(part, length))).then_some(run)
}

/// The run this process acts as by the scope it lives in (`ScopeAbove.of`).  A scope named for a run counts once this
/// process descends from that run's recorded one; every other proof is Python's to ask for.
pub fn scope_run(ledger: &Ledger) -> Sure<Option<String>> {
    let line = process::ancestry(i64::from(std::process::id()));
    for (at, pid) in line.iter().enumerate() {
        let Some(unit) = process::unit(*pid) else { continue };
        let Some(run_id) = unit_run(&unit) else { continue };
        // A run with no record here is taken at its scope's word.
        let found = Ledger::one(ledger.folder, ledger.now, run_id)?;
        let Some(run) = found.get(run_id)? else { return Ok(Some(run_id.to_owned())) };
        return match run.pid {
            Some(pid) if line[at..].contains(&pid) && run.process_running() => Ok(Some(run_id.to_owned())),
            _ => Err(Doubt("a scope its run's process does not vouch for")),
        };
    }
    Ok(None)
}

/// The conversation a command that names none is about; None: it names one nobody can tell.
pub fn conversation(ledger: &Ledger) -> Sure<String> {
    let run = scope_run(ledger)?;
    let parent = match &run {
        Some(run) => Some(run.clone()),
        None => said("GALAIUS_PARENT_RUN_ID")?,
    };
    if let Some(session) = match &parent {
        Some(parent) => ledger.get(parent)?.and_then(|parent| parent.session_id.clone()),
        None => None,
    } {
        return ledger.conversation_named(&session);
    }
    let session = match said("GALAIUS_SESSION_ID")? {
        Some(session) => Some(session),
        // A child's vendor thread cannot establish its unknown parent's conversation.
        None if parent.is_none() => THREADS.iter().map(|name| said(name)).collect::<Sure<Vec<_>>>()?.into_iter().flatten().next(),
        None => None,
    };
    if let Some(session) = session {
        return if valid_id(&session) { ledger.conversation_named(&session) } else { Err(Doubt("a session id no registry holds")) };
    }
    for name in ["GALAIUS_RUN_ID", "GALAIUS_PARENT_RUN_ID"] {
        if let Some(run_id) = said(name)? {
            return ledger.get(&run_id)?.map_or(Err(Doubt("a run not on record")), |run| ledger.conversation_of(run));
        }
    }
    Err(Doubt("nobody's conversation"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_run_s_own_scope_names_it() {
        let id = "ae90a467-24a8-5c3c-a2a4-5cc7c60b0ab8";
        assert_eq!(unit_run(&format!("galaius-run-{id}-0123abcd.scope")), Some(id));
        for other in [format!("galaius-run-{id}.scope"), format!("galaius-run-{id}-0123abcd.service"), format!("galaius-run-{id}-xyz3abcd.scope"), "app-code.scope".to_owned(), "galaius-run-a-b.scope".to_owned()] {
            assert_eq!(unit_run(&other), None, "{other}");
        }
    }
}
