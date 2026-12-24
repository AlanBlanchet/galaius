//! The window's own words, each written once in both languages.

pub use galaius_ui_core::words::Language;

galaius_ui_core::words! {
    /// What the window says. `{}`: what it speaks of.
    pub trait Words {
        conversations: "Conversations", "Conversations";
        for_you: "Pour vous", "For you";
        projects: "Projets", "Projects";
        connectors: "Connecteurs", "Connectors";
        nothing_waits: "Rien ne vous attend.", "Nothing is waiting on you.";
        no_project: "Aucun projet pour l’instant.", "No project yet.";
        no_connector: "Aucun connecteur pour l’instant.", "No connector yet.";
        open: "Ouvrir", "Open";
        connected: "Connecté", "Connected";
        not_connected: "Non connecté", "Not connected";
        allowed: "autorisé", "allowed";
        asks_first: "vous demande d’abord", "asks you first";
        off: "non", "off";
        used_in: "Utilisé dans {}", "Used in {}";
        every_conversation: "Toutes les conversations", "All conversations";
        search: "Rechercher une conversation", "Search a conversation";
        write: "Écrire à l’agent…", "Write to the agent…";
        not_sent: "Message non envoyé : {}", "Message not sent: {}";
        not_updated: "Liste non mise à jour : {}", "List not updated: {}";
        searching: "Recherche dans toutes les conversations…", "Searching every conversation…";
        none_found: "Aucune conversation ne contient « {} ».", "No conversation contains “{}”.";
        loading_more: "Chargement des conversations…", "Loading conversations…";
        you: "Vous", "You";
        agent: "Agent", "Agent";
        one_step: "{} étape", "{} step";
        steps: "{} étapes", "{} steps";
        one_message: "{} message", "{} message";
        messages: "{} messages", "{} messages";
        going_on: "en cours", "in progress";
        close: "Fermer (Échap)", "Close (Esc)";
        answer: "Réponse", "Answer";
        copy: "Copier", "Copy";
        opening: "Ouverture…", "Opening…";
        live: "En direct", "Live";
        reconnecting: "Reconnexion…", "Reconnecting…";
        cut: "Arrêté", "Stopped";
        connecting: "Connexion à Galaius…", "Connecting to Galaius…";
        reading: "Lecture de vos conversations…", "Reading your conversations…";
        no_conversation: "Aucune conversation pour l’instant.", "No conversation yet.";
        choose: "Choisissez une conversation.", "Choose a conversation.";
        resuming: "Message envoyé · l’agent reprend…", "Message sent · the agent is resuming…";
        retry: "Réessayer", "Try again";
        reading_older: "Lecture des messages précédents…", "Reading earlier messages…";
        older_unread: "Messages précédents non lus · Réessayer", "Earlier messages not read · Try again";
        one_new: "{} nouvelle ligne ↓", "{} new line ↓";
        new: "{} nouvelles lignes ↓", "{} new lines ↓";
        sending: "Envoi…", "Sending…";
        new_conversation: "Nouvelle conversation", "New conversation";
        start_in: "Nouvelle conversation dans {}", "New conversation in {}";
        start: "Lancer", "Start";
        starting: "La conversation démarre…", "The conversation is starting…";
        not_started: "La conversation n’a pas démarré.", "The conversation did not start.";
        stop: "Arrêter", "Stop";
        stopping: "Arrêt…", "Stopping…";
        not_stopped: "L’agent n’a pas été arrêté : {}", "The agent was not stopped: {}";
        file_not_read: "Le fichier « {} » n’a pas pu être lu.", "The file “{}” could not be read.";
        sent: "Envoyé", "Sent";
        send: "Envoyer", "Send";
        reopen: "Rouvrir la page", "Open the page again";
        copied: "Lien copié", "Link copied";
        copy_link: "Copier le lien", "Copy the link";
        tried_at: "Dernier essai à {}", "Last try at {}";
        sign_in: "Se connecter", "Sign in";
        signing_in: "Connexion à Galaius", "Sign in to Galaius";
        allow: "Autorisez cette fenêtre dans la page Galaius ouverte dans votre navigateur.", "Allow this window in the Galaius page opened in your browser.";
        not_signed_in: "Connexion impossible", "Sign-in failed";
        signed_out: "la session est terminée, reconnectez-vous.", "the session is over, sign in again.";
        refused: "le serveur a refusé (HTTP {}).", "the server refused (HTTP {}).";
        no_browser: "pas de réponse du serveur ou du navigateur.", "no answer from the server or the browser.";
        no_answer: "pas de réponse du serveur.", "no answer from the server.";
        unreadable: "une réponse que cette fenêtre ne sait pas lire : mettez Galaius à jour.", "an answer this window cannot read: update Galaius.";
        pc_removed: "Son ordinateur a été retiré de Galaius : les messages de cette conversation ne sont plus lisibles.", "Its computer was removed from Galaius: the messages of this conversation can no longer be read.";
        pc_away: "Son ordinateur n’est pas connecté : cette conversation se lit quand il revient.", "Its computer is not connected: this conversation can be read when it is back.";
        not_read: "Cette conversation n’a pas pu être lue : {}", "This conversation could not be read: {}";
        working: "En cours", "Working";
        waiting: "En attente", "Waiting";
        done: "Terminée", "Done";
        failed: "Échouée", "Failed";
        stopped: "Arrêtée", "Stopped";
        lost: "Perdue", "Lost";
        step: "Étape", "Step";
        terminal: "Terminal", "Terminal";
        thinking: "Réflexion", "Thinking";
        file_read: "Lecture", "Read";
        file_written: "Écriture", "Write";
        looked_up: "Recherche", "Search";
        web: "Web", "Web";
        tools: "Outils", "Tools";
        tasks: "Tâches", "Tasks";
        usage_limit: "Limite d’usage atteinte", "Usage limit reached";
        capped: "Votre plafond atteint", "Your cap reached";
        check: "Contrôle automatique de fin de tour", "Automatic end-of-turn check";
        now: "à l’instant", "just now";
        minutes: "{} min", "{} min";
        hours: "{} h", "{} h";
        yesterday: "hier", "yesterday";
        days: "{} j", "{} d";
    }
}

/// `template` with what it speaks of in its place.
pub fn fill(template: &str, what: impl std::fmt::Display) -> String {
    template.replacen("{}", &what.to_string(), 1)
}
