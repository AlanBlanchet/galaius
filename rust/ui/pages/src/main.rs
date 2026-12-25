//! The worker a browser tab draws its PDF pages in. A program draws them on a thread of its own, and has no use for this one.

fn main() {
    #[cfg(target_family = "wasm")]
    galaius_pages::web::work();
}
