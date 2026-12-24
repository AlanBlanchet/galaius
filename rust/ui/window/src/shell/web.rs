//! A browser tab: its console, and the icon its page names.

use super::Shell;

pub struct Tab;

impl Shell for Tab {
    fn begin() {
        gpui_kit::platform::web_init();
    }
}
