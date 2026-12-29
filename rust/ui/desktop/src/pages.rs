//! The app's own pages, written into the web view while the platform is not there: waiting for the browser's sign-in,
//! no answer from the server. One card, drawn with the platform's tokens and faces, in the theme the platform last drew.

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use galaius_ui_core::tokens::{Theme, Tokens};

use crate::words::{Language, Words as _};

/// The faces the tokens name, built in (OFL): a computer without them draws the same letters.
const BODY: &[u8] = include_bytes!("../../identity/Manrope-400.ttf");
const BODY_STRONG: &[u8] = include_bytes!("../../identity/Manrope-600.ttf");
const HEADING: &[u8] = include_bytes!("../../identity/Manrope-700.ttf");
const MARK: &str = include_str!("../../identity/mark.svg");
const MARK_DARK: &str = include_str!("../../identity/mark-dark.svg");

/// A press on the card: its words, what it tells the app (`rules::Said`, or `copy` for the page itself), its weight.
pub struct Press {
    pub words: &'static str,
    pub says: &'static str,
    pub strong: bool,
}

/// The card's text as HTML text.
fn escape(text: &str) -> String {
    text.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;").replace('"', "&quot;")
}

/// One card: its title, its words, its presses, `quiet`, a last press drawn as a link, what « copy » copies, and after
/// how many seconds it asks again by itself.
struct Card<'a> {
    title: &'a str,
    words: &'a str,
    presses: &'a [Press],
    quiet: Option<Press>,
    copied: &'a str,
    retry_seconds: Option<u32>,
}

/// A card drawn in `theme`, in `language`.
fn card(theme: Theme, language: Language, Card { title, words, presses, quiet, copied, retry_seconds }: Card) -> String {
    let tokens = Tokens::built_in();
    let token = |group: &str, key: &str| tokens.text(theme, group, key).unwrap_or("inherit").to_owned();
    let face = |name: &str, weight: u32, bytes: &[u8]| {
        format!("@font-face{{font-family:\"{name}\";font-weight:{weight};src:url(data:font/ttf;base64,{}) format(\"truetype\")}}", STANDARD.encode(bytes))
    };
    let buttons: String = presses
        .iter()
        .map(|press| {
            format!("<button class=\"{}\" data-says=\"{}\">{}</button>", if press.strong { "strong" } else { "plain" }, press.says, escape(press.words))
        })
        .collect();
    let quiet = quiet.map(|press| format!("<button class=\"quiet\" data-says=\"{}\">{}</button>", press.says, escape(press.words))).unwrap_or_default();
    let retry = retry_seconds.map(|seconds| format!("setTimeout(()=>say('retry'),{});", seconds * 1000)).unwrap_or_default();
    format!(
        r#"<!doctype html><html lang="{lang}" data-theme="{theme}"><meta charset="utf-8"><meta name="color-scheme" content="{theme}"><title>Galaius</title>
<style>{body_face}{strong_face}{heading_face}
*{{box-sizing:border-box}}
html,body{{height:100%;margin:0}}
body{{display:grid;place-items:center;padding:24px;background:{page};color:{text};font:16px/24px "{body}",system-ui,sans-serif;-webkit-user-select:none;user-select:none}}
main{{width:min(440px,100%);padding:32px;border:1px solid {border};border-radius:16px;background:{ground};animation:arrive 220ms cubic-bezier(.2,.8,.2,1) both}}
.mark{{width:40px;height:40px;display:block;margin-bottom:24px}}
.mark svg{{width:100%;height:100%;display:block}}
h1{{margin:0 0 12px;font:700 21px/32px "{heading}",system-ui,sans-serif;color:{strong}}}
p{{margin:0 0 24px;font-size:14px;line-height:20px;color:{text}}}
.row{{display:flex;flex-wrap:wrap;gap:8px}}
button{{font:600 14px/20px "{body}",system-ui,sans-serif;min-height:44px;padding:0 16px;border-radius:8px;cursor:pointer;transition:background-color 120ms ease-out,border-color 120ms ease-out}}
button:focus-visible{{outline:2px solid {accent};outline-offset:2px}}
.strong,.plain{{flex:1 1 150px}}
.strong{{border:1px solid {accent_ground};background:{accent_ground};color:{accent_text}}}
.strong:hover{{filter:brightness(1.08)}}
.plain{{border:1px solid {border_strong};background:transparent;color:{strong}}}
.plain:hover{{background:{hover}}}
.quiet{{display:block;margin:16px 0 0;padding:0;min-height:24px;border:0;background:none;color:{accent};font-weight:400;text-decoration:underline;text-underline-offset:3px}}
@keyframes arrive{{from{{opacity:0;transform:translateY(8px)}}}}
@media (prefers-reduced-motion:reduce){{main{{animation:none}}button{{transition:none}}}}
</style>
<main><span class="mark">{mark}</span><h1>{title}</h1><p>{words}</p><div class="row">{buttons}</div>{quiet}</main>
<script>
const say=kind=>window.ipc.postMessage(JSON.stringify({{kind}}));
const copied={copied};
for(const button of document.querySelectorAll('button'))button.addEventListener('click',()=>{{
  const says=button.dataset.says;
  if(says!=='copy')return say(says);
  const done=()=>{{const was=button.textContent;button.textContent='Lien copié';setTimeout(()=>button.textContent=was,1600)}};
  const area=document.createElement('textarea');area.value=copied;document.body.append(area);area.select();
  try{{document.execCommand('copy');done()}}catch{{}}area.remove();
}});
{retry}
</script></html>"#,
        theme = theme.name(),
        body_face = face("Manrope", 400, BODY),
        strong_face = face("Manrope", 600, BODY_STRONG),
        heading_face = face("Manrope", 700, HEADING),
        body = token("typography", "body-font-family"),
        heading = token("typography", "heading-font-family"),
        page = token("surface", "page"),
        ground = token("color", "neutral-background"),
        border = token("color", "neutral-border-weak"),
        border_strong = token("color", "neutral-border-strong"),
        hover = token("color", "neutral-background-hover"),
        text = token("color", "neutral-text"),
        strong = token("color", "neutral-text-strong"),
        accent = token("color", "primary-text"),
        accent_ground = token("color", "primary-background-strong"),
        accent_text = token("color", "primary-text-strong"),
        mark = if theme == Theme::Dark { MARK_DARK } else { MARK },
        lang = language.tag(),
        title = escape(title),
        words = escape(words),
        // `<` written as its escape: the link never closes the script it sits in.
        copied = serde_json::Value::from(copied).to_string().replace('<', "\\u003c"),
    )
}

/// Waiting for the browser: `page` is the sign-in page it opened.
pub fn signing_in(theme: Theme, language: Language, page: &str) -> String {
    let presses = [Press { words: language.reopen(), says: "reopen", strong: true }, Press { words: language.copy(), says: "copy", strong: false }];
    let quiet = Some(Press { words: language.by_password(), says: "password", strong: false });
    card(
        theme,
        language,
        Card { title: language.sign_in_title(), words: language.sign_in_words(), presses: &presses, quiet, copied: page, retry_seconds: None },
    )
}

/// The sign-in did not end well: why, in his words, and the way to try again.
pub fn sign_in_failed(theme: Theme, language: Language, why: &str) -> String {
    let presses = [Press { words: language.retry(), says: "reopen", strong: true }];
    let quiet = Some(Press { words: language.by_password(), says: "password", strong: false });
    card(theme, language, Card { title: language.failed_title(), words: why, presses: &presses, quiet, copied: "", retry_seconds: None })
}

/// The server does not answer and nothing is kept to show: said once, tried again by itself.
pub fn no_answer(theme: Theme, language: Language) -> String {
    let presses = [Press { words: language.retry(), says: "retry", strong: true }];
    card(
        theme,
        language,
        Card { title: language.no_answer_title(), words: language.no_answer_words(), presses: &presses, quiet: None, copied: "", retry_seconds: Some(8) },
    )
}

/// The page's process ended again and again (`ended`): said with a press, never an empty window.
pub fn ended(theme: Theme, language: Language) -> String {
    let presses = [Press { words: language.retry(), says: "retry", strong: true }];
    card(
        theme,
        language,
        Card { title: language.ended_title(), words: language.ended_words(), presses: &presses, quiet: None, copied: "", retry_seconds: None },
    )
}

/// A sentence of the app's own over the platform's page, until he closes it: the script that puts it there.
pub fn said_over(theme: Theme, language: Language, words: &str) -> String {
    let tokens = Tokens::built_in();
    let token = |group: &str, key: &str| tokens.text(theme, group, key).unwrap_or("inherit").to_owned();
    let bar = format!(
        "position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:2147483647;display:flex;gap:16px;align-items:center;max-width:min(560px,calc(100vw - 48px));padding:12px 16px;border-radius:8px;border:1px solid {};background:{};color:{};font:14px/20px {},system-ui,sans-serif",
        token("color", "neutral-border-strong"),
        token("color", "neutral-background"),
        token("color", "neutral-text-strong"),
        token("typography", "body-font-family"),
    );
    let key = "all:unset;cursor:pointer;font-weight:600;padding:4px 8px";
    let text = |words: &str| serde_json::Value::from(words).to_string();
    format!(
        "(()=>{{document.getElementById('galaius-said')?.remove();const bar=document.createElement('div'),close=document.createElement('button');bar.id='galaius-said';bar.setAttribute('role','status');bar.style.cssText={};close.style.cssText={};bar.append({},close);close.textContent={};close.onclick=()=>bar.remove();document.body.append(bar)}})()",
        text(&bar),
        text(key),
        text(words),
        text(language.close()),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_page_is_drawn_in_its_theme_with_the_tokens() {
        let tokens = Tokens::built_in();
        for theme in [Theme::Dark, Theme::Light] {
            let page = signing_in(theme, Language::French, "https://galaius.example/v1/auth/window?port=1");
            assert!(page.contains(&format!("background:{}", tokens.text(theme, "surface", "page").unwrap())));
            assert!(page.contains(&format!("data-theme=\"{}\"", theme.name())) && !page.contains("inherit;"));
            assert!(page.contains("data-says=\"reopen\"") && page.contains("data-says=\"copy\"") && page.contains("data-says=\"password\""));
        }
    }

    #[test]
    fn what_a_page_shows_or_copies_is_never_read_as_markup_or_script() {
        let page = sign_in_failed(Theme::Dark, Language::French, "<script>x</script> & \"y\"");
        assert!(page.contains("&lt;script&gt;x&lt;/script&gt; &amp; &quot;y&quot;"));
        let page = signing_in(Theme::Dark, Language::English, "https://a.example/?x=\"</script><script>alert(1)//");
        assert!(!page.contains("</script><script>alert(1)"), "the copied link closes no script");
    }

    #[test]
    fn no_answer_tries_again_by_itself() {
        assert!(no_answer(Theme::Light, Language::French).contains("setTimeout(()=>say('retry'),8000)"));
    }

    #[test]
    fn each_page_speaks_the_language_it_is_given() {
        let (french, english) = (no_answer(Theme::Light, Language::French), no_answer(Theme::Light, Language::English));
        assert!(french.contains("<html lang=\"fr\"") && french.contains("Galaius ne répond pas") && !french.contains("is not answering"));
        assert!(english.contains("<html lang=\"en\"") && english.contains("Galaius is not answering") && !english.contains("ne répond pas"));
        assert!(signing_in(Theme::Dark, Language::English, "x").contains("Sign in with a password"));
    }
}
