//! `galaius-page draw`: a conversation's first read (JSON on the standard input) as the page a server sends.

#[cfg(not(target_family = "wasm"))]
fn main() -> Result<(), Box<dyn std::error::Error>> {
    use galaius_page::sheet::{page, Facts, Files};
    use galaius_screen::conversation::{Conversation, Older};
    use galaius_ui_core::api::StreamPage;

    #[derive(serde::Deserialize)]
    #[serde(default)]
    #[derive(Default)]
    struct Asked {
        title: String,
        agent: String,
        clock: i32,
        workspace: String,
        run: String,
        works: bool,
        script: String,
        program: String,
        letters: String,
        page: Option<StreamPage>,
    }
    let asked: Asked = serde_json::from_reader(std::io::stdin().lock())?;
    let events = asked.page.ok_or("no page")?.events;
        let shown = Conversation { title: asked.title, agent: asked.agent, clock: asked.clock, works: asked.works, older: if events.older().is_some() { Older::More } else { Older::Whole }, items: events.lines(true), ..Conversation::default() };
    print!("{}", page(&shown, &Facts { workspace: asked.workspace, run: asked.run }, &Files { script: asked.script, program: asked.program, letters: asked.letters }));
    Ok(())
}

#[cfg(target_family = "wasm")]
fn main() {}
