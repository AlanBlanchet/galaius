//! The system's own windows where he chooses a place for a file, or the folder his files go to. Each is open beside the
//! app's loop and tells its answer once (None: he closed it).

use std::path::PathBuf;

use tao::window::Window;

use crate::words::{Language, Words as _};

#[cfg(target_os = "linux")]
fn ask(window: &Window, language: Language, from: Option<PathBuf>, name: Option<&str>, answered: impl Fn(Option<PathBuf>) + 'static) {
    use gtk::prelude::{FileChooserExt, NativeDialogExt};
    use tao::platform::unix::WindowExtUnix;
    let (title, yes, action) = match name {
        Some(_) => (language.save_as(), language.save(), gtk::FileChooserAction::Save),
        None => (language.choose_folder(), language.choose(), gtk::FileChooserAction::SelectFolder),
    };
    let chooser = gtk::FileChooserNative::new(Some(title), Some(window.gtk_window()), action, Some(yes), Some(language.cancel()));
    chooser.set_modal(true);
    chooser.set_local_only(true);
    // A file already there is replaced only once he says so.
    chooser.set_do_overwrite_confirmation(true);
    chooser.set_create_folders(true);
    if let Some(from) = from {
        let _ = chooser.set_current_folder(from);
    }
    if let Some(name) = name {
        chooser.set_current_name(name);
    }
    // The window lives as long as it is held: until it answered.
    let held = std::rc::Rc::new(std::cell::RefCell::new(None));
    chooser.connect_response({
        let held = held.clone();
        move |chooser, response| {
            let chosen = (response == gtk::ResponseType::Accept).then(|| chooser.filename()).flatten();
            if let Some(own) = held.borrow_mut().take() {
                answered(chosen);
                // Let go once its own word is over.
                gtk::glib::idle_add_local_once(move || drop::<gtk::FileChooserNative>(own));
            }
        }
    });
    *held.borrow_mut() = Some(chooser.clone());
    chooser.show();
}

#[cfg(not(target_os = "linux"))]
fn ask(window: &Window, language: Language, from: Option<PathBuf>, name: Option<&str>, answered: impl Fn(Option<PathBuf>) + Send + 'static) {
    let mut chooser = rfd::AsyncFileDialog::new().set_parent(window).set_title(if name.is_some() { language.save_as() } else { language.choose_folder() });
    if let Some(from) = from {
        chooser = chooser.set_directory(from);
    }
    // Opened from the app's own thread (a Mac asks for it), waited for on another.
    let chosen: std::pin::Pin<Box<dyn std::future::Future<Output = Option<rfd::FileHandle>> + Send>> = match name {
        Some(name) => Box::pin(chooser.set_file_name(name).save_file()),
        None => Box::pin(chooser.pick_folder()),
    };
    std::thread::spawn(move || answered(futures_executor::block_on(chosen).map(|chosen| chosen.path().to_owned())));
}

/// Where he wants the file named `name`, from the folder `from`.
pub fn place(window: &Window, language: Language, from: Option<PathBuf>, name: &str, answered: impl Fn(Option<PathBuf>) + Send + 'static) {
    ask(window, language, from, Some(name), answered);
}

/// The folder his files go to from now on.
pub fn folder(window: &Window, language: Language, from: Option<PathBuf>, answered: impl Fn(Option<PathBuf>) + Send + 'static) {
    ask(window, language, from, None, answered);
}
