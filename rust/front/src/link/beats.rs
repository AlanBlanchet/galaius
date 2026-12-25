//! One connection's beats, posted to the server from the moment its hello names them to its end: what tells the server this
//! computer is on, whatever else is slow here (`galaius.machine.connection.link.beats.Beats`).

use std::sync::mpsc::{channel, RecvTimeoutError, Sender};
use std::sync::Arc;
use std::time::Duration;

use ureq::tls::{Certificate, RootCerts, TlsConfig};
use ureq::Agent;

use super::channel::{To, Trust};
use crate::mcp::relay::say;

/// Dropped, they end.
pub struct Beats(#[allow(dead_code, reason = "held for its drop alone")] Sender<()>);

impl Beats {
    pub fn started(to: &To, trust: &Arc<Trust>) -> Option<Self> {
        let every = Duration::try_from_secs_f64(to.every).ok().filter(|every| !every.is_zero())?;
        let (held, ended) = channel::<()>();
        let (address, bearer, trust) = (to.beat.clone(), format!("Bearer {}", to.token), trust.clone());
        let run = move || {
            let roots = trust.roots.iter().map(|root| Certificate::from_der(root).to_owned()).collect::<Vec<_>>();
            let tls = TlsConfig::builder().root_certs(RootCerts::Specific(Arc::new(roots))).build();
            let within = every.saturating_sub(Duration::from_secs(1)).max(Duration::from_secs(1));
            // `max_idle_age`: a connection as old as the last beat may be closed by the server just as this one goes out on it.
            let asked = Agent::config_builder().tls_config(tls).proxy(None).timeout_global(Some(within)).max_idle_age(within);
            let http: Agent = asked.http_status_as_error(false).user_agent(trust.agent.as_str()).build().into();
            let mut failed = String::new();
            while ended.recv_timeout(every) == Err(RecvTimeoutError::Timeout) {
                let said = match http.post(&address).header("Authorization", &bearer).send_empty().map(|answer| answer.status().as_u16()) {
                    Ok(204 | 404) => String::new(), // 404: its hello not read yet, or an older server
                    Ok(status) => format!("HTTP {status}"),
                    Err(error) => error.to_string(),
                };
                if !said.is_empty() && said != failed {
                    say(&format!("a beat did not reach the server ({said}); the next one tries again"));
                }
                failed = said;
            }
        };
        std::thread::Builder::new().name("beats".to_owned()).spawn(run).ok().map(|_| Self(held))
    }
}
