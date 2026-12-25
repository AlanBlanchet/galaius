//! What the reader says.

galaius_ui_core::words! {
    pub trait Says {
        opening_file: "Ouverture…", "Opening…";
        fitted: "Ajusté", "Fit";
        smaller: "Réduire (−)", "Zoom out (−)";
        larger: "Agrandir (+)", "Zoom in (+)";
        download: "Télécharger", "Download";
        see_more: "Afficher la suite", "Show more";
        only_first: "Le début seulement est affiché : le téléchargement a la suite.", "Only the start is shown: the download has the rest.";
        no_pdf: "Ce PDF ne s’ouvre pas ici. Téléchargez-le.", "This PDF could not be opened here. Download it.";
        not_kept: "Ce fichier n’est plus conservé.", "This file is no longer kept.";
        not_his: "Cette connexion n’a pas le droit de lire ce fichier.", "This sign-in may not read this file.";
        pc_off: "Le PC qui garde ce fichier est éteint ou ne l’a plus.", "The PC that holds this file is off or no longer has it.";
        server_silent: "Le serveur n’a pas répondu.", "The server did not answer.";
        play: "Lire", "Play";
        played_by: "S’ouvre dans le lecteur de ce PC.", "Opens in this computer’s player.";
        too_heavy: "Ce fichier est trop volumineux pour être affiché ici (plus de 20 Mo).", "This file is too large to draw here (over 20 MB).";
        undrawn: "Ce fichier n’a pas pu être affiché ici (endommagé ou illisible).", "This file could not be drawn here (damaged or not readable).";
        not_shown: "Ce type de fichier ne s’affiche pas dans l’app.", "This kind of file is not shown in the app.";
    }
}
