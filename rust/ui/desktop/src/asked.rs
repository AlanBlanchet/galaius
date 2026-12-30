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

/// Asks him `question`, « no » being what a key pressed by chance answers.
pub fn sure(window: &Window, language: Language, question: &str, answered: impl Fn(bool) + Send + 'static) {
    choice(window, question, language.yes(), language.no(), answered);
}

/// Asks him `question` with his two answers in words (`yes`: true), `no` being what a key pressed by chance answers.
/// Windows' own question has no words of ours on its keys: OK and Cancel.
#[cfg(target_os = "linux")]
pub fn choice(window: &Window, question: &str, yes: &str, no: &str, answered: impl Fn(bool) + Send + 'static) {
    use gtk::prelude::{DialogExt, GtkWindowExt, WidgetExt, WidgetExtManual};
    use tao::platform::unix::WindowExtUnix;
    let asked = gtk::MessageDialog::new(Some(window.gtk_window()), gtk::DialogFlags::MODAL, gtk::MessageType::Question, gtk::ButtonsType::None, question);
    asked.set_title("Galaius");
    asked.add_button(no, gtk::ResponseType::No);
    asked.add_button(yes, gtk::ResponseType::Yes);
    asked.set_default_response(gtk::ResponseType::No);
    asked.connect_response(move |asked, response| {
        // SAFETY: nothing of it is used after.
        unsafe { asked.destroy() };
        answered(response == gtk::ResponseType::Yes);
    });
    asked.show_all();
}

#[cfg(windows)]
pub fn choice(window: &Window, question: &str, _: &str, _: &str, answered: impl Fn(bool) + Send + 'static) {
    use tao::platform::windows::WindowExtWindows;
    use windows_sys::Win32::UI::WindowsAndMessaging::{MessageBoxW, IDOK, MB_DEFBUTTON2, MB_ICONQUESTION, MB_OKCANCEL};
    let wide = |words: &str| words.encode_utf16().chain([0]).collect::<Vec<u16>>();
    let (owner, question, title) = (window.hwnd() as isize, wide(question), wide("Galaius"));
    std::thread::spawn(move || {
        // OK and Cancel, which no letter answers: Yes and No would take a « y » he was typing.
        // SAFETY: both words end with a zero and outlive the call; a window gone since is refused by the system.
        let said = unsafe { MessageBoxW(owner as _, question.as_ptr(), title.as_ptr(), MB_OKCANCEL | MB_ICONQUESTION | MB_DEFBUTTON2) };
        answered(said == IDOK);
    });
}

#[cfg(target_os = "macos")]
pub fn choice(window: &Window, question: &str, yes: &str, no: &str, answered: impl Fn(bool) + Send + 'static) {
    use rfd::{AsyncMessageDialog, MessageButtons, MessageDialogResult};
    // Return answers the first.
    let asked = AsyncMessageDialog::new()
        .set_parent(window)
        .set_title("Galaius")
        .set_description(question)
        .set_buttons(MessageButtons::OkCancelCustom(no.to_owned(), yes.to_owned()))
        .show();
    let yes = MessageDialogResult::Custom(yes.to_owned());
    std::thread::spawn(move || answered(futures_executor::block_on(asked) == yes));
}
