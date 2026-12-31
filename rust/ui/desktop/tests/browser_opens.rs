//! A press that leaves for the browser, in the app itself, on a display of its own: however long the server takes to give the
//! address, one press opens the browser once, on that address; with no press, a page opens nothing.
//! Needs `Xvfb` and `xdotool`; a computer without them runs nothing here and says so.
#![cfg(target_os = "linux")]

mod run;

use std::process::Command;
use std::time::Duration;

use run::Run;

/// The whole page is one key. The address comes as the platform's own requests give it: behind another answer the page was
/// already waiting for, which is where the web view forgets the press (its own word for one, `assign`, is dropped there).
const PAGE: &str = r##"<!doctype html><html lang="en" data-theme="dark"><head><meta charset="utf-8"><link rel="manifest" href="/manifest"><title>stands in</title></head>
<body style="margin:0"><button style="width:100vw;height:100vh">leave</button><script>
const at = what => fetch("/at/" + what), browse = url => galaiusDesktop.browse(url);
let presses = 0, turn = [];
setInterval(() => fetch("/slow/200").then(() => turn.splice(0).forEach(go => go())), 400);
const behind = wait => new Promise(go => turn.push(() => fetch("/slow/" + wait).then(go)));
browse("https://nobody.example/").then(said => at("unasked/" + said));
document.querySelector("button").addEventListener("click", async () => {
  const press = ++presses;
  await behind(press === 1 ? 100 : 3000);
  const said = await browse("https://accounts.example/o?press=" + press + "&next=https%3A%2F%2Fa.example%2F");
  at("press-" + press + "/" + said);
  at("again-" + press + "/" + await browse("https://twice.example/"));
});
</script></body></html>"##;

/// The whole page is one link, first one that asks for its own window, then a plain one; a while after each press, the page
/// asks for a page of its own choosing.
const LINKS: &str = r##"<!doctype html><html lang="en" data-theme="dark"><head><meta charset="utf-8"><link rel="manifest" href="/manifest"><title>stands in</title></head>
<body style="margin:0"><a style="display:block;width:100vw;height:100vh" target="_blank" href="https://link.example/1">leave</a><script>
let presses = 0;
fetch("/at/drawn");
const link = document.querySelector("a");
link.addEventListener("click", () => {
  const press = ++presses;
  setTimeout(async () => {
    const said = await galaiusDesktop.browse("https://twice.example/");
    link.removeAttribute("target");
    link.href = "https://link.example/2";
    fetch("/at/after-" + press + "/" + said);
  }, 1500);
});
</script></body></html>"##;

fn presses(run: &Run) {
    let done = Command::new("xdotool").args(["mousemove", "300", "300", "click", "1"]).env("DISPLAY", &run.screen).status();
    assert!(done.is_ok_and(|done| done.success()), "the press");
}

fn starts(page: &'static str, browser: &str) -> Option<Run> {
    let run = Command::new("xdotool").arg("version").output().ok().and_then(|_| Run::start(page, browser));
    if run.is_none() {
        eprintln!("not run: this computer has no Xvfb or no xdotool");
    }
    run
}

#[test]
fn one_press_opens_the_browser_once_however_long_the_address_took() {
    let Some(mut run) = starts(PAGE, r#"echo "$1" >> "$HOME/opened.txt""#) else { return };
    run.until("a page that asks with no press is told so", |run| (run.asked("/at/unasked/unheard") == 1).then_some(()));
    std::thread::sleep(Duration::from_millis(500));
    for press in [1, 2] {
        presses(&run);
        run.until("the page is told the browser opened", |run| (run.asked(&format!("/at/press-{press}/opened")) == 1).then_some(()));
        run.until("the same press opens nothing more", |run| (run.asked(&format!("/at/again-{press}/unheard")) == 1).then_some(()));
    }
    let opened = std::fs::read_to_string(run.home.join("opened.txt")).expect("what was opened");
    assert_eq!(opened.lines().collect::<Vec<_>>(), [1, 2].map(|press| format!("https://accounts.example/o?press={press}&next=https%3A%2F%2Fa.example%2F")));
    let said = run.said();
    assert_eq!(said.matches("the browser opened on https://accounts.example in ").count(), 2, "{said}");
    assert!(!said.contains("press="), "the address itself is never written: {said}");
    // No opener stays in the system's list once it ended.
    let left = Command::new("ps").args(["--ppid", &run.app.id().to_string(), "-o", "stat=,comm="]).output().expect("its children");
    let left = String::from_utf8_lossy(&left.stdout).into_owned();
    assert!(!left.lines().any(|line| line.trim_start().starts_with('Z')), "{left}");
}

#[test]
fn a_browser_that_does_not_open_is_said_to_the_page() {
    let Some(mut run) = starts(PAGE, "exit 3") else { return };
    run.until("the page is drawn", |run| (run.asked("/at/unasked/unheard") == 1).then_some(()));
    std::thread::sleep(Duration::from_millis(500));
    presses(&run);
    run.until("the page is told it did not open", |run| (run.asked("/at/press-1/failed") == 1).then_some(()));
}

#[test]
fn a_link_he_presses_is_all_that_press_opens() {
    let Some(mut run) = starts(LINKS, r#"echo "$1" >> "$HOME/opened.txt""#) else { return };
    run.until("the page is drawn", |run| (run.asked("/at/drawn") == 1).then_some(()));
    std::thread::sleep(Duration::from_millis(1500));
    for press in [1, 2] {
        presses(&run);
        run.until("the page opens nothing more with that press", |run| (run.asked(&format!("/at/after-{press}/unheard")) == 1).then_some(()));
    }
    let opened = std::fs::read_to_string(run.home.join("opened.txt")).expect("what was opened");
    assert_eq!(opened.lines().collect::<Vec<_>>(), ["https://link.example/1", "https://link.example/2"]);
}
