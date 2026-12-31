//! A place that draws nothing, for the tests of what a screen does.

use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;
use std::task::Poll;
use std::time::Duration;

use futures_util::task::noop_waker;
use galaius_ui_core::platform::{Clock, Pending};

use crate::conversation::Part;
use crate::node::Block;
use crate::talk::Place;

/// A clock that stands still: a wait is over once the test says as long went by.
#[derive(Clone)]
pub struct Still(Window);

impl Clock for Still {
    fn rest(&self, time: Duration) -> Pending<()> {
        let window = self.0.clone();
        Box::pin(std::future::poll_fn(move |_| if *window.0.passed.borrow() >= time { Poll::Ready(()) } else { Poll::Pending }))
    }
}

/// A window with no picture: what it was asked to do.
#[derive(Clone, Default)]
pub struct Window(pub Rc<Seen>);

#[derive(Default)]
pub struct Seen {
    pub work: RefCell<Vec<Pending<()>>>,
    pub keys: RefCell<HashMap<&'static str, Vec<String>>>,
    pub address: RefCell<Vec<String>>,
    pub gone: RefCell<bool>,
    pub near: RefCell<bool>,
    pub copied: RefCell<String>,
    pub shown: RefCell<Vec<String>>,
    pub field: RefCell<String>,
    pub kept: RefCell<HashMap<String, String>>,
    pub passed: RefCell<Duration>,
}

impl Window {
    /// Runs all that can go on until nothing does.
    pub fn settles(&self) {
        let waker = noop_waker();
        let mut turn = std::task::Context::from_waker(&waker);
        for _ in 0..50 {
            let work: Vec<_> = self.0.work.borrow_mut().drain(..).collect();
            let rest: Vec<_> = work.into_iter().filter_map(|mut one| one.as_mut().poll(&mut turn).is_pending().then_some(one)).collect();
            self.0.work.borrow_mut().extend(rest);
        }
    }

    pub fn rows(&self) -> Vec<String> {
        self.part("rows")
    }

    pub fn part(&self, part: &str) -> Vec<String> {
        self.0.keys.borrow().get(part).cloned().unwrap_or_default()
    }
}

impl Place for Window {
    type Clock = Still;

    fn clock(&self) -> Still {
        Still(self.clone())
    }
    fn now(&self) -> f64 {
        10.0
    }
    fn runs(&self, work: Pending<()>) {
        self.0.work.borrow_mut().push(work);
    }
    fn draws(&self, part: Part, blocks: &[Block]) {
        self.0.keys.borrow_mut().insert(part.name(), blocks.iter().filter_map(|block| block.key.clone()).collect());
    }
    fn stands(&self, over: &str) {
        self.0.address.borrow_mut().push(over.into());
    }
    fn picks(&self) -> Pending<Vec<(String, Vec<u8>)>> {
        Box::pin(std::future::ready(vec![("a.txt".into(), b"abc".to_vec())]))
    }
    fn gone(&self) {
        *self.0.gone.borrow_mut() = true;
    }
    fn near_top(&self) -> bool {
        *self.0.near.borrow()
    }
    fn ends(&self) -> (bool, bool) {
        (*self.0.near.borrow(), !*self.0.near.borrow())
    }
    fn first_seen(&self) -> Option<String> {
        self.rows().last().cloned()
    }
    fn shows(&self, key: &str) {
        self.0.shown.borrow_mut().push(key.to_owned());
    }
    fn hears(&self) -> Pending<Option<Vec<u8>>> {
        Box::pin(std::future::ready(Some(vec![1, 2])))
    }
    fn to_end(&self) {}
    fn copies(&self, words: &str) {
        *self.0.copied.borrow_mut() = words.into();
    }
    fn written(&self) -> String {
        self.0.field.borrow().clone()
    }
    fn writes(&self, words: &str) {
        *self.0.field.borrow_mut() = words.into();
    }
    fn kept(&self, name: &str) -> Option<String> {
        self.0.kept.borrow().get(name).cloned()
    }
    fn keeps(&self, name: &str, words: Option<&str>) {
        let mut kept = self.0.kept.borrow_mut();
        match words {
            Some(words) => drop(kept.insert(name.into(), words.into())),
            None => drop(kept.remove(name)),
        }
    }
}
