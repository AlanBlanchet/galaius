//! The desk of a browser tab: a worker, whose program (`main`) is fetched when the first one is made. What the two say to
//! each other is written and read here alone.

use async_channel::Receiver;
use js_sys::{Array, Float32Array, Uint8Array};
use wasm_bindgen::prelude::Closure;
use wasm_bindgen::{JsCast, JsValue};
use web_sys::{DedicatedWorkerGlobalScope, Event, MessageEvent, Worker};

use crate::{Book, Heard, Press, Shape, Sheet, Tile};

/// The worker's program, beside the page (`index.html` names it).
const PROGRAM: &str = "./galaius-pages_loader.js";
/// The numbers a tile starts with, then its pixels.
const TILE: u32 = 5;
/// The numbers a page starts with, then its tiles.
const SHEET: u32 = 4;

pub struct Desk {
    worker: Option<Worker>,
    _hears: Closure<dyn FnMut(MessageEvent)>,
    _fails: Closure<dyn FnMut(Event)>,
}

impl Desk {
    /// The desk of the document `bytes` are, and what it says.
    pub fn open(bytes: Vec<u8>) -> (Self, Receiver<Heard>) {
        let (say, heard) = async_channel::unbounded();
        let worker = Worker::new(PROGRAM).ok();
        let (mut bytes, to, said) = (Some(bytes), worker.clone(), say.clone());
        let hears = Closure::<dyn FnMut(MessageEvent)>::new(move |event: MessageEvent| {
            let words = event.data();
            // It is up: the document is its own from now on.
            if words.is_null() {
                if let Some((bytes, to)) = bytes.take().zip(to.as_ref()) {
                    let bytes = Uint8Array::from(bytes.as_slice()).buffer();
                    let _ = to.post_message_with_transfer(&bytes, &Array::of1(&bytes));
                }
            } else if let Some(heard) = read(&words) {
                let _ = said.try_send(heard);
            }
        });
        let failed = say.clone();
        let fails = Closure::<dyn FnMut(Event)>::new(move |_: Event| drop(failed.try_send(Heard::Unread)));
        match &worker {
            Some(worker) => {
                worker.set_onmessage(Some(hears.as_ref().unchecked_ref()));
                worker.set_onerror(Some(fails.as_ref().unchecked_ref()));
            }
            None => drop(say.try_send(Heard::Unread)),
        }
        (Self { worker, _hears: hears, _fails: fails }, heard)
    }

    /// Page `page` (from 0) wanted at `scale` pixels a point.
    pub fn draw(&self, page: usize, scale: f32) {
        if let Some(worker) = &self.worker {
            let _ = worker.post_message(&Array::of2(&(page as f64).into(), &scale.into()));
        }
    }
}

impl Drop for Desk {
    fn drop(&mut self) {
        if let Some(worker) = &self.worker {
            worker.terminate();
        }
    }
}

fn read(words: &JsValue) -> Option<Heard> {
    if let Some(sizes) = words.dyn_ref::<Float32Array>() {
        return Some(Heard::Open(sizes.to_vec().chunks_exact(2).map(|size| Shape { width: size[0], height: size[1] }).collect()));
    }
    if let Some(page) = words.as_f64() {
        return Some(Heard::Blank(page as usize));
    }
    let Some(words) = words.dyn_ref::<Array>() else { return Some(Heard::Unread) };
    let number = |at| words.get(at).as_f64().unwrap_or_default();
    let tile = |at: u32| {
        let at = SHEET + at * TILE;
        let pixels = words.get(at + 4).dyn_into::<Uint8Array>().ok()?.to_vec();
        Some(Tile { x: number(at) as usize, y: number(at + 1) as usize, width: number(at + 2) as usize, height: number(at + 3) as usize, pixels })
    };
    let tiles = (0..(words.length() - SHEET) / TILE).map(tile).collect::<Option<Vec<_>>>()?;
    Some(Heard::Drawn(Sheet { page: number(0) as usize, scale: number(1) as f32, width: number(2) as usize, height: number(3) as usize, tiles }))
}

fn say(scope: &DedicatedWorkerGlobalScope, heard: Heard) {
    let given = Array::new();
    let words: JsValue = match heard {
        Heard::Open(shapes) => Float32Array::from(shapes.iter().flat_map(|shape| [shape.width, shape.height]).collect::<Vec<_>>().as_slice()).into(),
        Heard::Unread => JsValue::FALSE,
        Heard::Blank(page) => (page as f64).into(),
        Heard::Drawn(sheet) => {
            let words = Array::of4(&(sheet.page as f64).into(), &sheet.scale.into(), &(sheet.width as f64).into(), &(sheet.height as f64).into());
            for tile in sheet.tiles {
                for number in [tile.x, tile.y, tile.width, tile.height] {
                    words.push(&(number as f64).into());
                }
                let pixels = Uint8Array::from(tile.pixels.as_slice());
                given.push(&pixels.buffer());
                words.push(&pixels);
            }
            words.into()
        }
    };
    let _ = scope.post_message_with_transfer(&words, &given);
}

/// The worker's side: the document first, then a page at a time. It ends when its desk is dropped, and all it holds with it.
pub fn work() {
    let scope: DedicatedWorkerGlobalScope = js_sys::global().unchecked_into();
    let (up, mut press) = (scope.clone(), None::<Press<'static>>);
    let hears = Closure::<dyn FnMut(MessageEvent)>::new(move |event: MessageEvent| {
        let words = event.data();
        if let Some(asked) = words.dyn_ref::<Array>() {
            let (page, scale) = (asked.get(0).as_f64().unwrap_or_default() as usize, asked.get(1).as_f64().unwrap_or(1.0) as f32);
            let drawn = press.as_mut().and_then(|press| press.draw(page, scale));
            return say(&scope, drawn.map_or(Heard::Blank(page), Heard::Drawn));
        }
        let Some(book) = Book::open(Uint8Array::new(&words).to_vec()) else { return say(&scope, Heard::Unread) };
        say(&scope, Heard::Open(book.shapes()));
        press = Some(Press::new(Box::leak(Box::new(book))));
    });
    up.set_onmessage(Some(hears.as_ref().unchecked_ref()));
    hears.forget();
    let _ = up.post_message(&JsValue::NULL);
}
