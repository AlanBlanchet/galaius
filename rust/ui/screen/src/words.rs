//! The words of the screens described here, in both languages.

pub use galaius_ui_core::words::Language;

galaius_ui_core::words! {
    pub trait Words {
        sent_not: "Ce message n’est pas parti. Réessayer", "This message did not leave. Try again";
        sending: "Envoi…", "Sending…";
        waits_pc: "Gardé : il partira quand l’ordinateur sera rallumé", "Kept: it leaves when the computer is back on";
        work_done: "Travail terminé", "Work done";
        at_work: "Au travail", "At work";
        work: "Travail", "Work";
        see_work: "Voir le travail", "See the work";
        copy_answer: "Copier la réponse", "Copy the answer";
        older_come: "Les messages plus anciens arrivent", "Older messages are on their way";
        older_failed: "Les messages plus anciens ne sont pas arrivés. Réessayer", "Older messages did not arrive. Try again";
        away: "Connexion perdue. La suite arrive dès son retour.", "Connection lost. The rest comes as soon as it is back.";
        ask: "Demandez à {}…", "Ask {}…";
        send: "Envoyer", "Send";
        attach: "Joindre un fichier", "Attach a file";
        detach: "Retirer ce fichier", "Remove this file";
        attaching: "envoi…", "sending…";
        attach_failed: "non envoyé", "not sent";
        read_only: "Vous pouvez lire cette conversation, sans y écrire.", "You can read this conversation, not write in it.";
        back: "Retour", "Back";
        agents: "Agents", "Agents";
        for_you: "Pour vous", "For you";
        board: "Tableau", "Board";
        more: "Plus", "More";
        meeting: "Réunion", "Meeting";
        files: "Fichiers", "Files";
        team: "Équipe", "Team";
        settings: "Réglages du projet", "Project settings";
        usual: "Ouvrir la page habituelle", "Open the usual page";
        projects: "Changer de projet", "Change project";
        no_agents: "Aucun agent n’a été appelé dans cette conversation.", "No agent was called in this conversation.";
        agents_come: "Les agents arrivent", "The agents are on their way";
        agents_failed: "Les agents ne sont pas arrivés. Réessayer", "The agents did not arrive. Try again";
        waiting: "En attente", "Waiting";
        ended: "Terminé", "Done";
        stopped: "Arrêté", "Stopped";
        no_steps: "Rien n’est encore écrit de ce travail.", "Nothing is written of this work yet.";
        command: "Commande", "Command";
        file_read: "Lecture", "Read";
        edit: "Modification", "Edit";
        looked_up: "Recherche", "Search";
        web: "Web", "Web";
        browser: "Navigateur", "Browser";
        plan: "Plan", "Plan";
        thinking: "Réflexion", "Thinking";
        tool: "Outil", "Tool";
        previous: "Précédente", "Previous";
        next: "Suivante", "Next";
        download: "Ouvrir le fichier", "Open the file";
        last_line: "Aller à la dernière ligne", "Go to the last line";
        message_before: "Votre message précédent", "Your message before";
        stop: "Arrêter le travail", "Stop the work";
        speak: "Dicter", "Dictate";
        speak_end: "Finir de dicter", "Stop dictating";
        voice_writes: "Votre voix s’écrit…", "Writing what you said…";
        voice_failed: "Votre voix n’a pas été écrite. Réessayer", "What you said was not written. Try again";
        voice_refused: "Le micro n’est pas autorisé ici", "The microphone is not allowed here";
        question: "Une question pour vous", "A question for you";
        advised: "Suggéré", "Suggested";
        own_words: "Répondre avec mes mots", "Answer in my own words";
        answers: "Votre réponse à :", "Your answer to:";
        own_not: "Ne plus répondre à cette question", "Stop answering this question";
        answered: "Votre réponse : {}", "Your answer: {}";
        answer_not: "Votre réponse n’est pas partie. Réessayez.", "Your answer did not leave. Try again.";
        answer_there: "Répondre sur sa page", "Answer on its page";
    }
}
