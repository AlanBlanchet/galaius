//! The app itself, started on a display of its own, with a home of its own and a server that stands in for the platform:
//! the page's process is ended as a crash ends it, and the page has to come back by itself, on the place he was on.
//! Needs `Xvfb`; a computer without it runs nothing here and says so.
#![cfg(target_os = "linux")]

mod run;

use std::process::Command;

use run::Run;

/// The platform's page as the app knows one (its manifest link). Drawn first, it moves to a place, which the app keeps;
/// drawn again, it moves nowhere by itself. Each move is told to the server with the draw's number.
const PAGE: &str = r##"<!doctype html><html lang="en" data-theme="dark"><head><meta charset="utf-8"><link rel="manifest" href="/manifest"><title>stands in</title></head><body><script>
addEventListener("hashchange", () => fetch("/at/LOAD/" + location.hash.slice(1)));
if (LOAD === 1) setTimeout(() => { location.hash = "#chat?run=one"; }, 300);
</script></body></html>"##;
const PLACE: &str = "chat?run=one";

#[test]
fn a_page_whose_process_is_ended_comes_back_by_itself_on_the_place_he_was_on() {
    let Some(mut run) = Run::start(PAGE, ":") else {
        eprintln!("not run: this computer has no Xvfb");
        return;
    };
    // The page is drawn, moved to its place, and the app wrote that place down.
    run.until("the first page on its place", |run| (run.asked(&format!("/at/1/{PLACE}")) == 1).then_some(()));
    run.until("the place kept by the app", |run| {
        let kept = std::fs::read_dir(run.home.join(".local/share/galaius/desktop")).ok()?;
        kept.filter_map(Result::ok).find(|file| file.file_name().to_string_lossy().starts_with("place-") && std::fs::read_to_string(file.path()).is_ok_and(|place| place == PLACE))
    });
    // Ended twice, as the system's own kill and a crash do: each time another process draws the page again. A fault sent
    // from outside is taken once by the web view's own handler, which then steps aside (a fault of the process's own
    // comes again by itself): it is sent until the process is gone.
    for (draw, signal) in [(2, "-KILL"), (3, "-SEGV")] {
        let before = run.until("the page's process", |run| Some(run.pages()).filter(|pages| !pages.is_empty()));
        run.until(&format!("another process for the page after {signal}"), |run| {
            let now = run.pages();
            for page in now.iter().filter(|page| before.contains(page)) {
                let _ = Command::new("kill").args([signal, &page.to_string()]).status();
            }
            Some(now).filter(|now| !now.is_empty() && now.iter().all(|page| !before.contains(page)))
        });
        run.until(&format!("the page asked of the server again after {signal}"), |run| (run.asked("/plateform/") == draw).then_some(()));
        run.until(&format!("the place he was on, opened by the page drawn after {signal}"), |run| (run.asked(&format!("/at/{draw}/{PLACE}")) == 1).then_some(()));
    }
    assert_eq!(run.app.try_wait().expect("the app's state"), None, "the app itself still runs");
}
