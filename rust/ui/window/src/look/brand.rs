//! What the window wears: the look its server gives (`galaius_ui_core::identity`), else the one built in; its letters, its
//! mark, and the theme it makes in light and dark.

use std::borrow::Cow;
use std::collections::{BTreeMap, HashMap};
use std::sync::Arc;

use futures_util::FutureExt as _;
use galaius_ui_core::client::Server;
use galaius_ui_core::identity::{Look, Part, Wears};
use galaius_ui_core::platform::{Kept as _, Store};
use galaius_ui_core::tokens::{Missing, Theme as Mode, Tokens};
use gpui_kit::{App, Context, Image, ImageFormat};

use crate::theme::Theme;
use crate::view::HisReads;

/// Files built into the program, by name.
macro_rules! built_in {
    ($folder:literal: $($file:literal),* $(,)?) => { [$(($file, include_bytes!(concat!($folder, $file)).as_slice())),*] };
}

/// The files the built-in look names (`identity/identity.json`; its test).
const LOOK: [(&str, &[u8]); 6] = built_in!("../../../identity/": "Manrope-400.ttf", "Manrope-500.ttf", "Manrope-600.ttf", "Manrope-700.ttf", "mark.svg", "mark-dark.svg");
/// The face every look keeps beside the conversation's (`galaius_paint::talking::letters`, figures and code among them): the
/// arrows and signs of the agents' words that the others lack (a browser lends the window no face of its own).
const FACES: [(&str, &[u8]); 1] = built_in!("../../brand/fonts/": "symbols/regular.ttf");

// The icons the window and its components draw, built in: the ones not listed draw nothing.
gpui_kit::assets::icon_assets!(
    pub Icons,
    [
        Archive, ArrowDown, ArrowDownToLine, ArrowDownUp, ArrowLeft, ArrowUp, BookOpen, Bot, Bug, Building, Building2, CalendarClock, Check, ChevronDown, ChevronLeft, ChevronRight, Circle, CircleCheck, CircleDashed, CirclePause,
        CircleQuestionMark, CircleStop, Close, Cloud, ContactRound, Copy, Cpu, CreditCard, Crown, Database, Download, Ellipsis, ExternalLink, Eye, EyeOff, File, FileText, Folder, Funnel, GitBranch, Globe,
        HardDrive, House, Image, Inbox, Info, KeyRound, Landmark, Layers, LibraryBig, Link, ListChecks, LoaderCircle, LogOut, Mail, MessageCircle, MessageSquare, MessageSquareText, Mic, Minus,
        Monitor, Moon, Palette, Paperclip, Pause, Pencil, Play, Plug, Plus, Receipt, RefreshCw, ScrollText, Search, Settings, Shapes, ShieldCheck, Signature, Sparkles, Square, SquareKanban,
        SquarePen, SquareTerminal, Star, Sun,
        Tag, Trash, TriangleAlert, Undo2, Unplug, Upload, UserPlus, UserRound, Users, Wallet, Workflow, X, Zap
    ]
);

/// Letters the text system draws from now on. A face it refuses leaves the one before it in its place.
fn give<'a>(faces: impl Iterator<Item = &'a [u8]>, cx: &App) {
    if let Err(error) = cx.text_system().add_fonts(faces.map(|face| Cow::Owned(face.to_vec())).collect()) {
        log::warn!("faces that did not load ({error}); the ones before them are used");
    }
}

/// The built-in faces, before anything is drawn.
pub fn load_faces(cx: &App) {
    give(FACES.iter().chain(&LOOK[..4]).map(|(_, bytes)| *bytes), cx);
    if let Err(why) = cx.text_system().add_fonts(galaius_paint::talking::letters()) {
        log::error!("the letters of the conversation were not read: {why}");
    }
}

/// The look worn, and its files that are not built in.
#[derive(Clone)]
pub struct Worn {
    look: Look,
    files: HashMap<String, Vec<u8>>,
    roles: Arc<HashMap<String, Arc<Image>>>,
}

/// Each role's picture, white on nothing.
fn pictures(look: &Look) -> Arc<HashMap<String, Arc<Image>>> {
    let drawn = |strokes: &String| format!(r##"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="#ffffff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="{strokes}"/></svg>"##);
    // A server that says none leaves the built-in ones.
    let built_in = Look::built_in().roles;
    let roles = if look.roles.is_empty() { &built_in } else { &look.roles };
    Arc::new(roles.iter().map(|(role, strokes)| (role.clone(), Arc::new(Image::from_bytes(ImageFormat::Svg, drawn(strokes).into_bytes())))).collect())
}

impl Worn {
    /// The one its server wore last, else the built-in one.
    pub fn first(store: &impl Store, server: &Server) -> Self {
        Self::of(Look::load(store, server).unwrap_or_else(Look::built_in), HashMap::new())
    }

    fn of(look: Look, files: HashMap<String, Vec<u8>>) -> Self {
        Self { roles: pictures(&look), look, files }
    }

    /// The picture of `role`, when it has one.
    pub fn role(&self, role: &str) -> Option<Arc<Image>> {
        self.roles.get(role).cloned()
    }

    /// The one its server wears now, with its files, and kept for the next start; None: the same, or none is given.
    pub async fn now(&self, reads: &HisReads, store: &impl Store, server: &Server) -> Option<Self> {
        let look = reads.ask(Wears).await.ok()?;
        let missing: Vec<String> = look.files().filter(|name| !self.has(&look, name)).cloned().collect();
        if look == self.look && missing.is_empty() {
            return None;
        }
        let mut files = HashMap::new();
        for name in missing {
            files.insert(name.clone(), reads.ask(Part(name)).await.ok()?);
        }
        let _ = look.save(store, server);
        Some(Self::of(look, files))
    }

    /// Its faces given to the text system.
    pub fn load(&self, cx: &App) {
        give(self.look.faces.iter().filter_map(|face| self.files.get(face)).map(Vec::as_slice), cx);
    }

    fn has(&self, look: &Look, name: &str) -> bool {
        look.id == Look::built_in().id && LOOK.iter().any(|(file, _)| *file == name) || look.id == self.look.id && self.files.contains_key(name)
    }

    /// How it draws in `mode`. A look that lacks what a theme needs is not worn: the built-in one is.
    pub fn theme(&self, mode: Mode) -> Result<Theme, Missing> {
        Theme::read(&Tokens::built_in().wearing(&self.look), mode).or_else(|missing| {
            log::warn!("the look {} is not worn: {missing}", self.look.id);
            Theme::read(&Tokens::built_in(), mode)
        })
    }

    /// The mark on `mode`'s grounds.
    pub fn mark(&self, mode: Mode) -> Arc<Image> {
        let built_in = if mode == Mode::Dark { LOOK[5].1 } else { LOOK[4].1 };
        Arc::new(Image::from_bytes(ImageFormat::Svg, self.files.get(self.look.mark.on(mode)).map_or(built_in, Vec::as_slice).to_vec()))
    }
}

/// The services' own marks, each read the first time it is drawn.
#[derive(Default)]
pub struct Logos {
    /// None: on its way, or none is given.
    held: HashMap<String, Option<Arc<Image>>>,
}

/// What a service is called elsewhere, and the name its mark goes by.
const ALIASES: [(&str, &str); 34] = [
    ("drive", "google_drive"), ("googledrive", "google_drive"), ("ssh_server", "sftp"), ("ssh", "sftp"), ("mail_server", "smtp"), ("mailbox", "smtp"), ("mail", "smtp"), ("imap", "smtp"),
    ("http_server", "http"), ("object_storage", "s3_compatible"), ("s3", "s3_compatible"), ("workspace_storage", "storage_folder"), ("provider_api", "model_api"), ("service_connector", "app"),
    ("discord_webhook", "discord"), ("teams_webhook", "teams"), ("microsoft_teams", "teams"), ("ovhcloud", "ovh"), ("computer", "machine"), ("anthropic", "claude"), ("chatgpt", "openai"),
    ("google_ai", "gemini"), ("vertex_ai", "gemini"), ("dashscope", "qwen"), ("kimi", "moonshot"), ("zhipu", "zai"), ("grok", "xai"), ("copilot", "github_copilot"), ("bedrock", "aws"),
    ("bedrock_converse", "aws"), ("amazon_nova", "aws"), ("azure_ai", "azure"), ("codex", "openai"), ("claude_code", "claude"),
];

/// The mark of service `id` among `marks`: the last of its dotted parts that has one, by its own name or another it goes by.
fn mark_of<'a, T>(id: &str, marks: &'a BTreeMap<String, T>) -> Option<(&'a str, &'a T)> {
    let id = id.trim().to_lowercase();
    id.rsplit('.').find_map(|part| {
        let other = ALIASES.iter().find(|(name, _)| *name == part).map(|(_, mark)| *mark);
        // Its file says « google-drive », its service « google_drive ».
        let same = |mark: &str, name: &str| mark.len() == name.len() && mark.bytes().zip(name.bytes()).all(|(one, other)| one == other || matches!((one, other), (b'-', b'_') | (b'_', b'-')));
        [Some(part), other].into_iter().flatten().find_map(|name| marks.iter().find(|(mark, _)| same(mark, name)))
    }).map(|(name, mark)| (name.as_str(), mark))
}

/// The picture of a mark's file. One that only holds a photograph is that photograph: the text system draws lines, not photographs.
fn picture(file: Vec<u8>) -> Image {
    const HELD: &[u8] = b"href=\"data:image/png;base64,";
    let held = file.windows(HELD.len()).position(|part| part == HELD).and_then(|at| {
        let rest = &file[at + HELD.len()..];
        galaius_ui_core::client::from_base64(&rest[..rest.iter().position(|byte| *byte == b'"')?])
    });
    match held {
        Some(png) => Image::from_bytes(ImageFormat::Png, png),
        None => Image::from_bytes(ImageFormat::Svg, file),
    }
}

impl Logos {
    /// The mark of service `id`, when it is here.
    pub fn of(&mut self, id: &str, worn: &Worn, reads: Option<&HisReads>, cx: &mut Context<Self>) -> Option<Arc<Image>> {
        let (key, file) = mark_of(id, &worn.look.logos)?;
        if let Some(held) = self.held.get(key) {
            return held.clone();
        }
        let (file, reads) = (file.clone(), reads?.clone());
        // As an earlier start drew it, until the server says what it is now.
        let mark = |drawn| Some(Arc::new(picture(drawn)));
        let kept = reads.kept().ask(Part(file.clone())).now_or_never().and_then(Result::ok);
        let shown = kept.clone().and_then(mark);
        self.held.insert(key.to_owned(), shown.clone());
        let key = key.to_owned();
        cx.spawn(async move |logos, cx| {
            let Some(drawn) = reads.ask(Part(file)).await.ok().filter(|drawn| kept.as_ref() != Some(drawn)) else { return };
            let _ = logos.update(cx, |logos, cx| {
                logos.held.insert(key, mark(drawn));
                cx.notify();
            });
        })
        .detach();
        shown
    }
}

#[cfg(test)]
mod tests {
    use super::{Look, LOOK};

    #[test]
    fn a_service_has_its_mark_whatever_it_is_called() {
        let marks = ["claude", "slack", "s3_compatible", "google-drive"].map(|name| (name.to_owned(), ())).into_iter().collect();
        let found = ["anthropic", "Claude", "service_connector.slack", "workspace.0a.object_storage", "slack.unheard", "unheard", "google_drive"].map(|id| super::mark_of(id, &marks).map(|(name, _)| name.to_owned()));
        assert_eq!(found, [Some("claude"), Some("claude"), Some("slack"), Some("s3_compatible"), Some("slack"), None, Some("google-drive")].map(|name| name.map(str::to_owned)));
    }

    #[test]
    fn every_file_of_the_built_in_look_is_built_in() {
        assert_eq!(Look::built_in().files().map(String::as_str).collect::<Vec<_>>(), LOOK.map(|(name, _)| name));
    }
}
