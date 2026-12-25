//! A change of his agents, whichever place makes it: made over them as they are now, and made again when someone saved first.

use std::rc::Rc;

use galaius_ui_core::client::{Body, Done, Error, Refusal};
use galaius_ui_core::graph::Graph;
use galaius_ui_core::platform::Pending;
use serde_json::Value;

use crate::sheet::{Act, After, Errand, Read};
use crate::view::HisReads;

/// The agents a change writes, of the graph it is made over.
pub type Change = dyn Fn(&Graph) -> Result<Vec<Value>, Error>;

/// `change` saved; a change of nothing sends nothing.
pub async fn saved(reads: &HisReads, change: impl Fn(&Graph) -> Result<Vec<Value>, Error>) -> Result<(), Error> {
    let mut again = true;
    loop {
        let graph = reads.get::<Graph>(&["agent-graph"], "").await?;
        let changed = change(&graph)?;
        if changed.is_empty() {
            return Ok(());
        }
        let sent: Pending<Result<Done, Error>> = reads.write(&["agent-graph"], Body::Put(graph.saves(&changed)));
        match sent.await {
            Err(Error::Refused(why)) if why.status == 409 && std::mem::take(&mut again) => {}
            other => return other.map(drop),
        }
    }
}

/// The change that lays what `of` says over agent `id`; `of` refuses in words.
pub fn amends(id: &str, of: impl Fn(&Value) -> Result<Value, &'static str> + 'static) -> Rc<Change> {
    let id = id.to_owned();
    Rc::new(move |graph: &Graph| {
        let agent = graph.agent(&id).ok_or_else(|| Error::Refused(Refusal::from(404)))?;
        let change = of(agent).map_err(|words| Error::Refused(Refusal { status: 409, code: String::new(), said: Some(words.into()) }))?;
        graph.amended(|one| Ok(if one["id"] == id.as_str() { change.clone() } else { Value::Null }))
    })
}

/// The change of agent `id` that only the program's own words can refuse, sent under `key`; `then` once it is saved.
pub fn amend<D: 'static>(key: impl Into<String>, id: &str, of: impl Fn(&Value) -> Result<Value, &'static str> + 'static, then: impl Fn() -> After<D> + 'static) -> Act<D> {
    let (change, then) = (amends(id, of), Rc::new(then));
    Act::send(key, move |errand: Errand<D>| {
        let (reads, change, then) = (errand.reads.clone(), change.clone(), then.clone());
        Box::pin(async move { saved(&reads, &*change).await.map(|()| then()) })
    })
}

/// His agents as they are saved, to see and change what each has.
pub fn read<D: 'static>(put: impl Fn(&mut D, Graph) + 'static) -> Read<D> {
    Read::of(GRAPH, |reads| reads.get(&["agent-graph"], ""), put)
}

pub const GRAPH: &str = "graph";
