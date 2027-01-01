//! The app's own words, each written once in both languages. The app speaks the platform's language: the page says the
//! one it drew in (the browser's, as on the site), kept for the next start; before any page, the system's.

pub use galaius_ui_core::words::Language;

galaius_ui_core::words! {
    /// What the app says of itself, around the page.
    pub trait Words {
        sign_in_title: "Connexion à Galaius", "Sign in to Galaius";
        sign_in_words: "Autorisez cette fenêtre dans la page Galaius ouverte dans votre navigateur.", "Allow this window in the Galaius page opened in your browser.";
        reopen: "Rouvrir la page", "Open the page again";
        copy: "Copier le lien", "Copy the link";
        by_password: "Se connecter avec un mot de passe", "Sign in with a password";
        failed_title: "Connexion impossible", "Sign-in failed";
        retry: "Réessayer", "Try again";
        stuck_words: "La page ne répond plus. La relancer ? Le texte non enregistré sera perdu.", "The page no longer responds. Start it again? Unsaved text will be lost.";
        again: "Relancer", "Start again";
        wait: "Attendre", "Wait";
        ended_title: "Cette page s’est arrêtée", "This page stopped";
        ended_words: "Elle s’est arrêtée plusieurs fois de suite. Vos projets et vos agents continuent.", "It stopped several times in a row. Your projects and agents go on.";
        no_answer_title: "Galaius ne répond pas", "Galaius is not answering";
        no_answer_words: "Vérifiez votre connexion à Internet. Un nouvel essai se fait tout seul dans quelques secondes.", "Check your Internet connection. Another try starts by itself in a few seconds.";
        no_browser: "Le navigateur n’a pas répondu, ou Galaius n’est pas joignable. Vérifiez votre connexion puis réessayez.", "The browser did not answer, or Galaius cannot be reached. Check your connection, then try again.";
        refused: "Galaius a refusé cette connexion. Réessayez depuis cette fenêtre.", "Galaius refused this sign-in. Try again from this window.";
        unreadable: "Galaius a répondu d’une façon que cette version ne comprend pas. Réessayez dans un instant.", "Galaius answered in a way this version does not understand. Try again in a moment.";
        not_opened: "Votre navigateur ne s’est pas ouvert", "Your browser did not open";
        not_opened_words: "Appuyez de nouveau.", "Press again.";
        in_downloads: "Enregistré dans Téléchargements", "Saved in Downloads";
        in_his_folder: "Enregistré dans le dossier que vous avez choisi", "Saved in the folder you chose";
        not_saved: "Fichier non enregistré", "File not saved";
        save_as: "Enregistrer sous", "Save as";
        save: "Enregistrer", "Save";
        choose_folder: "Dossier où enregistrer les fichiers", "Folder to save files in";
        choose: "Choisir", "Choose";
        cancel: "Annuler", "Cancel";
        yes: "Oui", "Yes";
        no: "Non", "No";
        sure_open: "Ouvrir « {name} » ?", "Open “{name}”?";
        sure_show: "Montrer « {name} » dans son dossier ?", "Show “{name}” in its folder?";
        sure_elsewhere: "Enregistrer « {name} » ailleurs ?", "Save “{name}” elsewhere?";
        sure_drop: "Jeter « {name} », qui n’a pas encore de dossier ?", "Discard “{name}”, which has no folder yet?";
        sure_leaves: "Ouvrir {name} dans votre navigateur ?", "Open {name} in your browser?";
        sure_mail: "Ouvrir votre messagerie ?", "Open your mail app?";
        sure_folder: "Changer le dossier où vont vos fichiers ?", "Change the folder your files go to?";
        sure_ask: "Demander où enregistrer chaque fichier ?", "Ask where to save each file?";
        sure_no_ask: "Ne plus demander où enregistrer chaque fichier ?", "Stop asking where to save each file?";
        open_app: "Ouvrir Galaius", "Open Galaius";
        web_screens: "Écrans web", "Web screens";
        rust_screens: "Écrans Rust", "Rust screens";
        no_rust_screens: "Les écrans Rust ne s’affichent pas sur cet ordinateur : voici les écrans web.", "The Rust screens cannot be shown on this computer: these are the web screens.";
        this_pc: "Ce PC", "This PC";
        pc_connected: "Connecté", "Connected";
        pc_one_agent: "1 agent actif", "1 agent working";
        pc_agents: "{n} agents actifs", "{n} agents working";
        pc_reconnecting: "Reconnexion…", "Reconnecting…";
        pc_paused: "En pause", "Paused";
        pc_refused: "À reconnecter", "Sign in again";
        pc_off: "Éteint", "Off";
        pc_screen: "Partage d’écran", "Screen sharing";
        pc_pause: "Mettre ce PC en pause", "Pause this PC";
        pc_resume: "Reprendre sur ce PC", "Resume this PC";
        pc_start: "Démarrer Galaius sur ce PC", "Start Galaius on this PC";
        pc_updating: "Mise à jour après les agents", "Update after the agents";
        pc_stop: "Arrêter Galaius sur ce PC", "Stop Galaius on this PC";
        close: "Fermer", "Close";
        quit: "Quitter", "Quit";
        open: "Ouvrir", "Open";
        updated_title: "Mise à jour installée", "Update installed";
        updated_words: "Elle s’ouvre au prochain démarrage de Galaius.", "It opens the next time Galaius starts.";
        update_elsewhere_title: "Mise à jour à installer depuis le navigateur", "Update to install from the browser";
        update_elsewhere_words: "Ouvrez Galaius dans votre navigateur : sa touche « Mettre à jour l’app de bureau » l’installe.", "Open Galaius in your browser: its “Update desktop app” key installs it.";
    }
}
