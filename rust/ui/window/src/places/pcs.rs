//! His computers: the list of them, and one's own page (how it stands, what runs there, its agent programs, what agents may
//! do on it, what it takes from his others).

use std::collections::{HashMap, HashSet};

use chrono::{DateTime, Utc};
use galaius_ui_core::api::Conversation;
use galaius_ui_core::client::{encode, Answer, Body, Done, Error, Plain};
use galaius_ui_core::lists::{Named, Project};
use galaius_ui_core::pcs::{self, AgentSettings, AgentsOf, AtOnce, Change, Changes, Closed, Fleet, Identity, Inside, Level, Log, Made, Offer, Opens, Past, Pc, Peer, Program, Programs, Review, Row, Stands, Stopped};
use galaius_ui_core::platform::Pending;
use gpui_kit::assets::IconName;
use serde_json::{json, Value};

use super::billing::SUBSCRIPTIONS;
use super::opened::Places;
use super::{page_of, PROJECTS};
use crate::sheet::{done, finds, Act, After, Errand, Face, Field, Item, Key, Line, On, Over, Page, Part, Place, Question, Read, Shape, Tone, Word, Writing};
use crate::view::{ago, lasted, HisReads};
use crate::words::{fill, Language, Words as _};

pub const PCS: &str = "#data";
/// The page that puts Galaius on another computer.
pub const ADD: &str = "#data?connect=machine";

const NAME: &str = "pc-name";
const FIND: &str = "find-folder";
/// The conversations of a computer that are read, and the ones of its history shown first.
const RUNS: usize = 200;
const SHOWN: usize = 8;
/// The projects named on the line of the ones Galaius made.
const MADE: usize = 3;
/// From this many folders on, a field finds one.
const FIND_FROM: usize = 9;

/// The systems Galaius is put on, and their own names.
const PUT_ON: [(&str, &str); 3] = [("windows", "Windows"), ("macos", "macOS"), ("linux", "Linux")];

galaius_ui_core::words! {
    trait Says {
        about: "Là où vos agents travaillent", "Where your agents work";
        your_pcs: "Vos PC", "Your PCs";
        add: "Ajouter un PC", "Add a PC";
        none: "Aucun PC n’est encore relié à votre compte.", "No PC is connected to your account yet.";
        cannot_be_found: "Ce PC n’est plus relié à votre compte.", "This PC is no longer connected to your account.";
        online: "Connecté", "Connected";
        runs_nothing: "N’exécute rien", "Runs nothing";
        silent: "Ne répond pas", "Not answering";
        stuck: "Ne se connecte pas", "Not connecting";
        joining: "Connexion en cours", "Connecting";
        never_yet: "Pas encore connecté", "Not connected yet";
        offline: "Hors ligne", "Offline";
        offline_since: "Hors ligne depuis {}", "Offline for {}";
        client: "Client Galaius {}", "Galaius client {}";
        no_build: "version non communiquée", "build not reported";
        turn_on: "Allumez-le : Galaius s’y reconnecte tout seul. Ses dossiers s’affichent dès son retour.", "Turn it on: Galaius reconnects there by itself. Its folders show once it is back.";
        check_it: "Vérifiez qu’il est allumé et relié à internet, puis réinstallez-y Galaius : cela reprend la connexion et dit ce qui bloque.", "Check that it is on and online, then install Galaius on it again: it resumes the connection and says what blocks it.";
        a_minute: "Il vient d’être ajouté : laissez-lui une minute.", "It was just added: give it a minute.";
        no_service: "Ce PC n’a pas pu lancer Galaius en arrière-plan. Réinstallez-y Galaius.", "This PC could not start Galaius in the background. Install Galaius on it again.";
        service_stopped: "Galaius est installé sur ce PC mais son service d’arrière-plan s’est arrêté. Réinstallez-y Galaius.", "Galaius is installed on this PC but its background service stopped. Install Galaius on it again.";
        unreachable: "Galaius tourne sur ce PC mais n’arrive pas à joindre le serveur (réseau, pare-feu ou proxy). Il réessaie tout seul.", "Galaius runs on this PC but cannot reach the server (network, firewall or proxy). It keeps retrying by itself.";
        crashed: "La connexion de ce PC a planté ; elle redémarre toute seule.", "This PC’s connection crashed; it restarts by itself.";
        install_again: "Réinstaller Galaius", "Install Galaius again";
        rename: "Renommer", "Rename";
        rename_pc: "Renommer ce PC", "Rename this PC";
        name: "Nom", "Name";
        system: "Système", "System";
        save: "Enregistrer", "Save";
        cancel: "Annuler", "Cancel";
        needs_name: "Un PC a besoin d’un nom.", "A PC needs a name.";
        disconnect: "Déconnecter", "Disconnect";
        disconnect_it: "Déconnecter {}", "Disconnect {}";
        disconnect_ask: "Déconnecter {} ?", "Disconnect {}?";
        disconnect_means: "Rien ne peut y tourner ni le lire tant qu’il n’est pas reconnecté. Pour le rajouter, réinstallez-y Galaius (PC › Ajouter un PC).", "Nothing can run on it or read it until it is connected again. To add it back, install Galaius on it again (PCs › Add a PC).";
        disconnect_waits: "Les messages qui l’attendent (pour y tourner, ou pour en copier les fichiers) s’arrêtent ; leurs mots restent à un clic (« Réécrire ce message »).", "Messages waiting for it (to run there, or to copy its files) stop; their words stay one press away (« Write this message again »).";
        stop_all: "Arrêter les agents sur tous mes PC", "Stop agents on all my PCs";
        stop_all_ask: "Arrêter les agents sur tous vos PC ?", "Stop agents on all your PCs?";
        stop_all_means: "Un PC hors ligne les arrête dès sa connexion. Réactivez-les depuis la page de chaque PC.", "A PC that is offline stops them when it connects. Turn them back on from each PC’s page.";
        stop_them: "Tout arrêter", "Stop them all";
        none_on: "Aucun de vos PC n’avait d’agents activés.", "No PC of yours had agents on.";
        off_on: "Agents désactivés sur {} PC.", "Agents are off on {} PC(s).";
        off_later: "{} se désactive(nt) dès sa connexion.", "{} turn(s) off when connected.";
        not_off: "Non arrêtés sur {} : {}", "Not stopped on {}: {}";
        screen: "Écran", "Screen";
        logs: "Journal", "Logs";
        logs_of: "Journal de ce PC", "Logs of this PC";
        no_logs: "Rien de noté depuis la connexion de ce PC.", "Nothing logged since this PC connected.";
        runs: "Conversations sur ce PC", "Conversations on this PC";
        runs_on: "Conversations sur {}", "Conversations on {}";
        no_runs: "Aucune pour l’instant", "None yet";
        write_there: "Écrire à un projet", "Write to a project";
        programs: "Programmes d’agents", "Agent programs";
        ready: "Prêt", "Ready";
        disabled: "Désactivé", "Disabled";
        in_progress: "En cours", "Working";
        trust: "Faire confiance à {} ?", "Trust {}?";
        install: "Installer {} sur {}", "Install {} on {}";
        link_account: "Relier mon compte", "Link my account";
        open_page: "Ouvrir la page de connexion", "Open the sign-in page";
        code: "Code : {}", "Code: {}";
        no_program: "Aucun programme signalé", "No program reported";
        agents_access: "Accès des agents", "Agent access";
        agents_on: "Agents · activés", "Agents · on";
        agents_off: "Agents · désactivés", "Agents · off";
        off_means: "Agents désactivés : rien ne se lance sur ce PC depuis le web. Les dossiers ci-dessous valent toujours pour la page PC et les workflows.", "Agents are off: nothing starts on this PC from the web. The folders below still hold for the PCs page and workflows.";
        in_projects: "Les agents travaillent dans le dossier du projet.", "Agents work in each project’s folder.";
        in_projects_read: "Lecture seule dans le dossier de chaque projet.", "Read only in each project’s folder.";
        work_in: "Les agents travaillent dans {} et peuvent y modifier les fichiers.", "Agents work in {} and may edit the files there.";
        work_in_read: "Les agents travaillent dans {} mais y lisent seulement les fichiers : « Lecture seule partout » est activé (Avancé).", "Agents work in {} but only read the files there: « Read only everywhere » is on (Advanced).";
        also_read: "Ils lisent aussi {}.", "They also read {}.";
        unfenced: "Les agents peuvent aussi lire vos autres fichiers sur ce PC ; cette liste règle où ils travaillent et ce que la page PC et les workflows lisent.", "Agents can also read your other files on this PC; this list sets where they work and what the PCs page and workflows read.";
        too_old: "Le Galaius de ce PC est trop ancien pour prendre ses réglages depuis cette page : mettez-le à jour là-bas.", "Galaius on this PC is too old to take its settings from this page: update it there.";
        only_there: "Changements depuis le web désactivés : ses réglages ne changent que sur ce PC.", "Changes from the web are off: its settings change only on this PC.";
        will_apply: "Changement en attente : il s’applique dès que ce PC répond.", "Change waiting: it applies as soon as this PC answers.";
        pc_refused: "Ce PC a refusé le dernier changement : {}", "This PC refused the last change: {}";
        last_known: "Tel que Galaius l’a vu en dernier", "As Galaius last saw it";
        see: "Voir les noms", "See names";
        read: "Lire", "Read";
        on_review: "Modifier après relecture", "Edit after review";
        sandbox: "Bac à sable", "Sandbox";
        change_files: "Modifier", "Edit";
        see_means: "Seuls les noms des fichiers et dossiers sont vus, jamais leur contenu.", "Only file and folder names are seen, never what is inside.";
        read_means: "Agents, workflows et la page PC lisent les fichiers ici ; rien n’est modifié.", "Agents, workflows and the PCs page read the files here; nothing is changed.";
        on_review_means: "Le travail se fait sur une copie ; rien n’atteint le dossier avant votre accord.", "Work happens on a copy; nothing reaches the folder before you accept it.";
        sandbox_means: "Un dossier de travail : les workflows y créent et modifient tout.", "A working folder: workflows create and change anything inside it.";
        edit_means: "Les agents démarrent ici et modifient les fichiers ; les workflows aussi.", "Agents start here and edit the files; workflows may change them too.";
        other_levels: "Autres niveaux, retirer", "Other levels, remove";
        half_given: "Les agents n’y démarrent pas encore : appuyez sur « Modifier » pour finir.", "Agents do not start here yet: press « Edit » to finish.";
        held_back: "En attente de ce PC : mettez à jour Galaius dessus pour appliquer tout de suite les changements du web.", "Waiting for this PC: update Galaius on it to apply changes from the web at once.";
        remove: "Retirer", "Remove";
        remove_ask: "Retirer {} de la liste ?", "Remove {} from the list?";
        remove_means: "Les agents n’y travaillent plus ; rien n’est effacé sur le PC.", "Agents stop working there; nothing is deleted on the PC.";
        home_folder: "Dossier personnel", "Home folder";
        made_by: "Créés par Galaius", "Made by Galaius";
        add_folder: "Ajouter un dossier", "Add a folder";
        folder_on: "Un dossier sur {}", "A folder on {}";
        what_there: "Ce que les agents peuvent y faire", "What agents may do there";
        take_it: "Choisir « {} »", "Choose « {} »";
        listed_already: "déjà dans la liste", "already in the list";
        nothing_inside: "Aucun dossier ici", "No folder here";
        find: "Chercher un dossier", "Find a folder";
        advanced: "Avancé", "Advanced";
        advanced_title: "Réglages avancés des agents", "Advanced agent settings";
        read_only: "Lecture seule partout", "Read only everywhere";
        read_only_means: "Les agents ne modifient aucun fichier, même dans les dossiers « Modifier ».", "Agents change no file anywhere, even in « Edit » folders.";
        go_on: "Reprendre mes conversations de l’éditeur", "Continue my editor conversations";
        go_on_means: "Un message dans le Chat continue une conversation de l’éditeur dans une copie sur ce PC.", "A message in the Chat continues an editor conversation as a copy on this PC.";
        answer_asks: "Répondre à ce que demandent les agents", "Answer what agents ask";
        answer_means: "Quand un agent demande avant une commande ou une modification, vous répondez depuis le web.", "When an agent asks before a command or a file change, you answer from the web.";
        everything_means: "Les agents peuvent tout ce que votre utilisateur peut : réglé sur le PC lui-même. « Lecture seule partout » le réduit d’ici.", "Agents may do anything your user can: set on the PC itself. « Read only everywhere » narrows it from here.";
        others: "Depuis vos autres PC", "From your other PCs";
        takes: "Prend les lancements · oui", "Takes runs · yes";
        takes_none: "Prend les lancements · non", "Takes runs · no";
        places_free: "{} places libres sur {}", "{} of {} free";
        cannot_fence: "Ce PC ne peut pas isoler un lancement : un agent lancé là lit tous les fichiers de son utilisateur.", "This PC cannot isolate a run: an agent started there reads every file of its user.";
        held_twice: "Un second processus tient la connexion de ce PC : il ne prend aucun lancement.", "A second process holds this PC’s connection: it takes no run.";
        was_me: "C’était moi", "That was me";
        its_agents_off: "Ses agents sont désactivés.", "Its agents are off.";
        its_client_old: "Son Galaius est trop ancien : mettez-le à jour.", "Its Galaius is too old: update it.";
        never_used: "Jamais utilisé depuis cette page web.", "Never used from this web page.";
        is_lent: "PC prêté ou cloud : ne prend aucun lancement de vos autres PC.", "Lent or cloud PC: takes no run from your other PCs.";
        fence_broken: "Isolation en panne : Auto laisse ce PC de côté ; un lancement qui le nomme y va sans isolation.", "Isolation broken: Auto skips this PC; a run naming it goes there without isolation.";
        reviews: "Relectures", "Reviews";
        by_agent: "par un agent", "by an agent";
        by_workflow: "par un workflow", "by a workflow";
        so_many_files: "{} fichier(s)", "{} file(s)";
        read_changes: "Lire les modifications", "Read the changes";
        changes_in: "Modifications dans {}", "Changes in {}";
        discard: "Abandonner", "Discard";
        discard_ask: "Abandonner ces modifications ?", "Discard these changes?";
        discard_means: "Rien n’en atteindra le dossier. Le travail de l’agent sur ces fichiers est perdu.", "Nothing of them reaches the folder. The agent’s work on them is lost.";
        keep_them: "Les garder", "Keep them";
        which_programs: "Programmes autorisés à lancer vos agents", "Programs that may run your agents";
        for_every_pc: "Chaque interrupteur vaut pour tous vos PC.", "Each switch applies to all your PCs.";
        at_once: "Conversations web à la fois", "Web conversations at once";
        at_once_means: "Au-delà, ce qui démarrerait une conversation de plus attend son tour et part tout seul dès qu’une place se libère.", "Past it, whatever would start one more conversation waits its turn and goes by itself once a place frees up.";
        less: "Une de moins", "One less";
        one_more: "Une de plus", "One more";
        now_there: "{} en cours", "{} working now";
        not_honoured: "Ignoré : PC trop ancien", "Ignored: PC too old";
        history: "Historique", "History";
        by_itself: "Galaius (automatique)", "Galaius (automatic)";
        someone_else: "Un autre compte", "Another account";
        did_settings: "A modifié les réglages d’agents", "Changed the agent settings";
        did_prepare: "A préparé un espace de travail", "Prepared a workspace";
        did_start: "A lancé un agent", "Started an agent";
        did_write: "A écrit à un agent", "Wrote to an agent";
        did_stop: "A arrêté un agent", "Stopped an agent";
        did_answer: "A répondu à un agent", "Answered an agent";
        did_go_on: "A repris une conversation de l’éditeur", "Continued an editor conversation";
        did_program: "A activé ou désactivé un programme d’agents", "Switched an agent program on or off";
        did_model: "A activé ou désactivé un modèle", "Switched a model on or off";
        did_limit: "A modifié le nombre de conversations lancées depuis le web en même temps", "Changed how many conversations from the web run at once";
        did_install: "A installé ou connecté un programme d’agents", "Installed or signed in an agent program";
        did_sign_out: "A déconnecté un abonnement", "Signed a subscription out";
        did_code: "A envoyé un code de connexion", "Sent a sign-in code";
        did_allow: "A autorisé une tâche à dépasser un plafond d’abonnement", "Let a task go past a subscription cap";
        did_move: "A déplacé une conversation vers un autre abonnement", "Moved a conversation to another subscription";
        turned_on: "A activé les agents", "Turned agents on";
        turned_off: "A désactivé les agents", "Turned agents off";
        may_go_on: "A permis de reprendre les conversations de l’éditeur", "Let editor conversations continue from the web";
        may_not_go_on: "N’a plus permis de reprendre les conversations de l’éditeur", "Stopped editor conversations continuing from the web";
        may_answer: "A permis de répondre aux agents depuis le web", "Let you answer agents from the web";
        may_not_answer: "N’a plus permis de répondre aux agents depuis le web", "Stopped answering agents from the web";
        may_do: "Ce qu’ils peuvent faire : {} → {}", "What they may do: {} → {}";
        may_edit: "Modifier les fichiers", "Edit files";
        may_all: "Tout (réglé sur le PC)", "Anything (set on the PC)";
        starts_in: "{} : Modifier", "{}: Edit";
        no_longer_in: "{} : les agents n’y démarrent plus", "{}: agents no longer start there";
        on_that_pc: "Sur cet ordinateur :", "On that computer:";
        one_system: "Un système = un PC : en dual boot, connectez Ubuntu et Windows chacun de leur côté.", "One system = one PC: on a dual boot, connect Ubuntu and Windows each from its own side.";
        in_terminal: "Collez-la dans un terminal.", "Paste it in a terminal.";
        open_file: "Ouvrez le fichier téléchargé : il installe Galaius pour vous (sans droits administrateur) et ouvre la page qui approuve cet ordinateur.", "Open the downloaded file: it installs Galaius for you (no administrator rights) and opens the page that approves this computer.";
        unsigned: "Windows peut d’abord afficher « Windows a protégé votre ordinateur » (éditeur inconnu : l’installeur n’est pas encore signé) : cliquez « Informations complémentaires », puis « Exécuter quand même ».", "Windows may first show « Windows protected your PC » (unknown publisher: the installer is not signed yet): click « More info », then « Run anyway ».";
        only_by_tunnel: "Ce serveur ne s’installe qu’à travers votre tunnel SSH vers lui ; l’installation publique est fermée.", "This server installs only through your SSH tunnel to it; public install is closed.";
        not_offered: "Ce serveur ne propose pas encore d’installeur.", "This server offers no installer yet.";
        not_for_it: "Pas encore d’installeur pour ce système.", "No installer for this system yet.";
        download: "Télécharger Galaius pour {} ({} Mo)", "Download Galaius for {} ({} MB)";
        then_allow: "Galaius s’installe, puis votre navigateur s’ouvre : autorisez l’ordinateur. Tous les réglages se font ensuite sur sa page, ici.", "Galaius installs, then your browser opens: allow the computer. Every setting is then chosen on its page, here.";
        awaited: "En attente d’un nouvel ordinateur…", "Waiting for a new computer…";
    }
}

/// What stands over a computer's page.
#[derive(Debug, Clone, PartialEq, Eq)]
enum Open {
    Rename,
    Settings,
    Logs,
    Runs,
    Advanced,
    Folder(String),
    /// A folder being looked for on the computer: where he is in it.
    Browse(String),
    Review(String),
}

#[derive(Default)]
pub struct Pcs {
    /// His, once it is read which are.
    pcs: Option<Vec<Pc>>,
    all: Option<Vec<Pc>>,
    places: Option<Vec<String>>,
    identities: Vec<Identity>,
    projects: Vec<Project>,
    fleet: Vec<Peer>,
    programs: Programs,
    /// What is known of each computer, by its id.
    of: HashMap<String, Own>,
    open: Option<(String, Open)>,
    /// What a folder is added with, the system he says a computer runs, the system Galaius is put on.
    level: Option<Level>,
    system: Option<String>,
    put_on: Option<String>,
    offer: Option<Offer>,
    /// The computers there were when he came: another one just joined.
    known: Option<HashSet<String>>,
    /// What stopping every agent did.
    said: Option<Word>,
}

#[derive(Default)]
struct Own {
    agents: Option<AgentSettings>,
    opens: Option<Opens>,
    programs: Option<Vec<Program>>,
    made: Vec<Made>,
    runs: Option<Vec<Conversation>>,
    at_once: Option<AtOnce>,
    past: Vec<Past>,
    log: Option<Log>,
    reviews: Vec<Review>,
    changes: Option<Changes>,
    /// The folders in each one he looked into.
    inside: HashMap<String, Vec<String>>,
}

/// The read of what he owns.
const PLACES: &str = "owned";

impl Pcs {
    fn sort_out(&mut self) {
        if let (Some(all), Some(places)) = (&self.all, &self.places) {
            self.pcs = Some(pcs::his(all.clone(), places));
        }
    }

    fn own(&mut self, id: &str) -> &mut Own {
        self.of.entry(id.to_owned()).or_default()
    }
}

fn close() -> Act<Pcs> {
    Act::set(|data: &mut Pcs| (data.open, data.system) = (None, None))
}

fn open(id: &str, what: Open) -> Act<Pcs> {
    let id = id.to_owned();
    Act::set(move |data: &mut Pcs| data.open = Some((id.clone(), what.clone())))
}

pub fn page_of_pc(id: &str) -> String {
    format!("{PCS}?computer={}", encode(id))
}

fn joined(data: &Pcs, id: &str) -> Option<DateTime<Utc>> {
    data.identities.iter().find(|one| one.machine_id == id).map(|one| one.linked_at)
}

/// The one he is looking at: the address's, else on a wide window the first of the list.
fn current<'a>(on: &On<'a, Pcs>) -> Option<&'a Pc> {
    let pcs = on.data.pcs.as_deref()?;
    match on.said("computer") {
        // An address may carry it without its dashes.
        Some(id) => pcs.iter().find(|pc| pc.machine.id == id || pc.machine.id.replace('-', "") == id),
        None if on.narrow || on.said("connect").is_some() => None,
        None => pcs.iter().find(|pc| pc.machine.connected()).or(pcs.first()),
    }
}

fn state(pc: &Pc, on: &On<Pcs>) -> Word {
    let language = on.language;
    match pc.stands(joined(on.data, &pc.machine.id), on.now) {
        Stands::Online => Word::framed(Tone::Good, language.online()),
        Stands::RunsNothing => Word::framed(Tone::Bad, language.runs_nothing()),
        Stands::Silent => Word::framed(Tone::Asks, language.silent()),
        Stands::Stuck => Word::framed(Tone::Bad, language.stuck()),
        Stands::Connecting => Word::framed(Tone::Asks, language.joining()),
        Stands::NeverYet => Word::framed(Tone::Asks, language.never_yet()),
        Stands::Offline => Word::framed(Tone::Quiet, pc.last_seen_at.map_or_else(|| language.offline().to_owned(), |at| fill(language.offline_since(), off_for((on.now - at).num_seconds(), language)))),
    }
}

fn shown(on: &On<Pcs>) -> HashMap<String, String> {
    pcs::names(on.data.pcs.iter().flatten().map(|pc| (pc.machine.id.as_str(), pc.machine.name.as_str())), &on.data.identities)
}

// ---- the list -----------------------------------------------------------------------------------------------------

fn stop_all(language: Language) -> Key<Pcs> {
    let question = Question { title: language.stop_all_ask().into(), words: vec![language.stop_all_means().into()], yes: language.stop_them().into(), no: language.cancel().into(), danger: true };
    let act = Act::ask("stop-all", question, move |errand: Errand<Pcs>| {
        Box::pin(async move {
            let done = errand.reads.write::<Stopped>(&["machines", "agent-settings", "stop-all"], Body::Empty).await?;
            Ok(After::put(move |data: &mut Pcs| data.said = Some(stopped(&done, language))))
        })
    });
    Key::new(language.stop_all(), act).icon(IconName::CircleStop).small()
}

fn stopped(done: &Stopped, language: Language) -> Word {
    let (off, waits) = (done.machines.iter().filter(|one| one.applied).count(), done.machines.iter().filter(|one| one.waits()).count());
    let left: Vec<&str> = done.machines.iter().filter(|one| !one.applied && !one.waits()).map(|one| one.detail.as_str()).collect();
    if done.machines.is_empty() {
        return Word::quiet(language.none_on());
    }
    let said = [(off > 0).then(|| fill(language.off_on(), off)), (waits > 0).then(|| fill(language.off_later(), waits)), (!left.is_empty()).then(|| fill(&fill(language.not_off(), left.len()), left.join("; ")))];
    Word::of(if left.is_empty() { Tone::Good } else { Tone::Bad }, said.into_iter().flatten().collect::<Vec<_>>().join(" "))
}

fn list(on: &On<Pcs>, chosen: Option<&Pc>, names: &HashMap<String, String>) -> Part<Pcs> {
    let (data, language) = (on.data, on.language);
    let mut pcs: Vec<&Pc> = data.pcs.iter().flatten().collect();
    pcs.sort_by_key(|pc| !pc.machine.connected());
    let items = pcs
        .iter()
        .map(|pc| Item::Line(Line { face: Face::Icon(IconName::Cpu), title: names[&pc.machine.id].clone(), aside: vec![state(pc, on)], lit: chosen.is_some_and(|chosen| chosen.machine.id == pc.machine.id), act: Act::go(page_of_pc(&pc.machine.id)), ..Line::default() }))
        .collect();
    let keys = if pcs.is_empty() { Vec::new() } else { vec![stop_all(language)] };
    Part { title: language.your_pcs().into(), hint: if data.pcs.is_some() && pcs.is_empty() { language.none().into() } else { String::new() }, keys, items, waits: data.pcs.is_none() && !on.errors.contains_key("pcs") && !on.errors.contains_key(PLACES), ..Part::default() }
}

// ---- one computer -------------------------------------------------------------------------------------------------

fn head(on: &On<Pcs>, pc: &Pc, name: &str) -> Line<Pcs> {
    let (language, id) = (on.language, pc.machine.id.clone());
    let build = pc.build.as_ref().and_then(|build| build.version.clone().filter(|version| !version.is_empty()).or_else(|| build.commit.as_ref().map(|commit| commit.chars().take(7).collect())));
    let mut words = vec![build.map_or_else(|| language.no_build().to_owned(), |build| fill(language.client(), build))];
    words.extend(on.data.identities.iter().find(|one| one.machine_id == id).and_then(|one| one.system.as_deref()).map(|system| pcs::system_name(system).to_owned()));
    let question = Question { title: fill(language.disconnect_ask(), name), words: vec![language.disconnect_means().into(), language.disconnect_waits().into()], yes: fill(language.disconnect_it(), name), no: language.cancel().into(), danger: true };
    let leave = {
        let id = id.clone();
        Act::ask("disconnect", question, move |errand: Errand<Pcs>| {
            let gone = errand.reads.write::<Done>(&["machines", &id], Body::Delete);
            Box::pin(async move { gone.await.map(|_| After::act(Act::go(PCS))) })
        })
    };
    let keys = vec![Key::new(language.rename(), open(&id, Open::Rename)).icon(IconName::Pencil).small(), Key::new(language.disconnect(), leave).icon(IconName::Unplug).small().danger()];
    Line { face: Face::Icon(IconName::Cpu), title: name.to_owned(), words: vec![Word::quiet(words.join(" · "))], aside: vec![state(pc, on)], keys, ..Line::default() }
}

/// Why it is not connected, and the next step.
fn away(on: &On<Pcs>, pc: &Pc) -> Option<Part<Pcs>> {
    let language = on.language;
    let words = match pc.stands(joined(on.data, &pc.machine.id), on.now) {
        Stands::Online | Stands::RunsNothing | Stands::Silent => return None,
        Stands::Offline => language.turn_on(),
        Stands::Connecting => language.a_minute(),
        Stands::NeverYet => language.check_it(),
        Stands::Stuck => match pc.problem.as_ref().map(|problem| problem.code.as_str()) {
            Some("service_unavailable") => language.no_service(),
            Some("service_stopped") => language.service_stopped(),
            Some("channel_unreachable") => language.unreachable(),
            _ => language.crashed(),
        },
    };
    let system = on.data.identities.iter().find(|one| one.machine_id == pc.machine.id).and_then(|one| one.system.clone());
    let again = system.map_or_else(|| ADD.to_owned(), |system| format!("{ADD}&system={}", encode(&system)));
    Some(Part { items: vec![Item::Words(Word::of(Tone::Quiet, words)), Item::Keys(vec![Key::new(language.install_again(), Act::go(again)).icon(IconName::RefreshCw)])], ..Part::default() })
}

/// How long it has been off, to the nearest.
fn off_for(seconds: i64, language: Language) -> String {
    let minutes = ((seconds + 30) / 60).max(1);
    let hours = (minutes + 30) / 60;
    lasted(if minutes < 60 { minutes * 60 } else if hours < 48 { hours * 3600 } else { (hours + 12) / 24 * 86_400 }, language)
}

/// His conversations there, the newest of each project, and the ones no project holds.
fn his_runs<'a>(on: &'a On<Pcs>, own: &'a Own) -> Vec<(Option<&'a Project>, &'a Conversation)> {
    let mut told = HashSet::new();
    let rows = own.runs.iter().flatten().filter(|run| !run.by_agents).map(|run| (run.projects.iter().find_map(|id| on.data.projects.iter().find(|project| project.id == *id)), run));
    rows.filter(|(project, _)| project.is_none_or(|project| told.insert(&project.id))).collect()
}

fn runs(on: &On<Pcs>, pc: &Pc, own: &Own, name: &str) -> Part<Pcs> {
    let (language, id) = (on.language, &pc.machine.id);
    let count = own.runs.as_ref().map(|_| his_runs(on, own).len());
    let keys = [
        (count.unwrap_or_default() > 0).then(|| Key::new(language.open(), open(id, Open::Runs)).icon(IconName::ChevronRight).small()),
        Some(Key::new(language.write_there(), Act::go(format!("{PROJECTS}&pc={}&on={}", encode(id), encode(name))))),
    ];
    Part { icon: Some(IconName::MessageSquare), title: language.runs().into(), count, keys: keys.into_iter().flatten().collect(), ..Part::default() }
}

fn program(on: &On<Pcs>, pc: &Pc, name: &str, one: &Program) -> Line<Pcs> {
    let language = on.language;
    let (id, provider) = (pc.machine.id.clone(), one.provider.clone());
    let deed = format!("program|{}", one.provider);
    let install = {
        let (id, provider) = (id.clone(), provider.clone());
        Act::send(deed.clone(), move |errand: Errand<Pcs>| done(errand.reads.write::<Done>(&["machines", &id, "agent-programs", &provider, "install"], Body::Json(json!({})))))
    };
    let (mut aside, mut keys, mut words) = (Vec::new(), Vec::new(), one.said.clone());
    match one.step.as_str() {
        _ if one.untrusted() => {
            let trust = Act::send(deed, move |errand: Errand<Pcs>| done(errand.reads.write::<Done>(&["machines", &id, "trust"], Body::Json(json!({})))));
            keys.push(Key::new(fill(language.trust(), name), trust));
        }
        "ready" => {
            words.clear();
            aside.push(if on.data.programs.programs_off.contains(&provider) { Word::framed(Tone::Quiet, language.disabled()) } else { Word::framed(Tone::Good, language.ready()) });
        }
        "missing" => keys.push(Key::new(fill(&fill(language.install(), &one.name), name), install).icon(IconName::Download)),
        "failed" => keys.push(Key::new(language.retry(), install).icon(IconName::RefreshCw)),
        // Its account is connected once, for every computer.
        "signed_out" if one.held.is_some() => keys.extend((one.held.as_deref() != Some("pc_cannot")).then(|| Key::new(language.connect(), Act::go(SUBSCRIPTIONS)).icon(IconName::KeyRound))),
        "signed_out" => keys.push(Key::new(language.link_account(), install).icon(IconName::KeyRound)),
        _ => {
            let page = one.sign_in.as_ref().and_then(|sign_in| sign_in.page.clone());
            words = one.sign_in.as_ref().and_then(|sign_in| sign_in.code.as_ref()).map_or(words, |code| fill(language.code(), code));
            match page {
                Some(page) => keys.push(Key::new(language.open_page(), Act::Out(page)).icon(IconName::ExternalLink)),
                None if one.sign_in.is_some() => keys.push(Key::new(language.open_page(), Act::web(page_of_pc(&id))).icon(IconName::ExternalLink)),
                None => aside.push(Word::framed(Tone::Asks, language.in_progress())),
            }
        }
    }
    Line { title: one.name.clone(), words: vec![Word::quiet(words)], aside, keys, ..Line::default() }
}

fn programs(on: &On<Pcs>, pc: &Pc, own: &Own, name: &str) -> Part<Pcs> {
    let language = on.language;
    let items = if pc.machine.connected() {
        own.programs.iter().flatten().map(|one| Item::Line(program(on, pc, name, one))).collect()
    } else {
        // Off: the ones it last reported.
        pc.runtimes.iter().map(|one| Item::Line(Line { title: one.provider.clone(), ..Line::default() })).collect::<Vec<_>>()
    };
    let hint = if !pc.machine.connected() && items.is_empty() { language.no_program() } else { "" };
    Part { icon: Some(IconName::Bot), title: language.programs().into(), hint: hint.into(), waits: pc.machine.connected() && own.programs.is_none() && !on.errors.keys().any(|key| key.starts_with("programs|")), items, ..Part::default() }
}

fn level_words(level: Level, language: Language) -> (&'static str, &'static str) {
    match level {
        Level::See => (language.see(), language.see_means()),
        Level::Read | Level::Hidden => (language.read(), language.read_means()),
        Level::WriteOnReview => (language.on_review(), language.on_review_means()),
        Level::Sandbox => (language.sandbox(), language.sandbox_means()),
        Level::Edit => (language.change_files(), language.edit_means()),
    }
}

fn give(id: &str, path: &str, level: Option<Level>, name: &str, language: Language) -> Act<Pcs> {
    let key = format!("folder|{path}");
    let (id, path) = (id.to_owned(), path.to_owned());
    let send = move |errand: Errand<Pcs>| -> Pending<Result<After<Pcs>, Error>> {
        let (id, path) = (id.clone(), path.clone());
        Box::pin(async move { errand.reads.set_folder(&id, &path, level).await.map(|()| After::put(|data: &mut Pcs| data.open = None)) })
    };
    match level {
        Some(_) => Act::send(key, send),
        None => Act::ask(key, Question { title: fill(language.remove_ask(), name), words: vec![language.remove_means().into()], yes: language.remove().into(), no: language.cancel().into(), danger: true }, send),
    }
}

fn change(id: &str, key: &str, edit: impl Fn(&mut AgentsOf) + Clone + 'static) -> Act<Pcs> {
    let id = id.to_owned();
    Act::send(key, move |errand: Errand<Pcs>| {
        let (id, edit) = (id.clone(), edit.clone());
        Box::pin(async move {
            let after = errand.reads.set_agents(&id, edit).await?;
            Ok(After::put(move |data: &mut Pcs| data.own(&id).agents = Some(after)))
        })
    })
}

fn listed(names: &[&str]) -> String {
    names.join(", ")
}

/// Where agents work there, in full.
fn access_means(agents: &AgentsOf, rows: &[Row], own: &Own, made_in: &str, language: Language) -> String {
    let read_only = agents.agent_permission == pcs::READ_ONLY;
    let mut works: Vec<&str> = rows.iter().filter(|row| row.starts).map(|row| row.name.as_str()).collect();
    let reads: Vec<&str> = rows.iter().filter(|row| row.level == Level::Read && !row.waits).map(|row| row.name.as_str()).collect();
    let mut said = Vec::new();
    if !agents.run_agents {
        said.push(language.off_means().to_owned());
    } else if works.is_empty() {
        said.push(if read_only { language.in_projects_read() } else { language.in_projects() }.to_owned());
    } else {
        works.push(made_in);
        said.push(fill(if read_only { language.work_in_read() } else { language.work_in() }, listed(&works)));
        said.extend((!reads.is_empty()).then(|| fill(language.also_read(), listed(&reads))));
    }
    let fenced = own.opens.as_ref().is_some_and(|opens| opens.fence.on && opens.fence.available);
    if agents.run_agents && own.opens.is_some() && !fenced {
        said.push(language.unfenced().to_owned());
    }
    said.join(" ")
}

fn access(on: &On<Pcs>, pc: &Pc, own: &Own) -> Part<Pcs> {
    let (language, id) = (on.language, pc.machine.id.as_str());
    let part = Part { icon: Some(IconName::Folder), title: language.agents_access().into(), ..Part::default() };
    let Some(settings) = &own.agents else { return Part { waits: !on.errors.keys().any(|key| key.starts_with("agents|")), ..part } };
    let agents = settings.shown();
    let (rows, read_only) = (pcs::rows(&agents.agent_roots, own.opens.as_ref()), agents.agent_permission == pcs::READ_ONLY);
    // A folder's level is the computer's own: it is given while it answers.
    let gives = pc.machine.connected() && settings.may_change() && own.opens.is_some();
    let mut items = Vec::new();
    let stands = match settings.change() {
        Change::Outdated => Some(Word::of(Tone::Asks, language.too_old())),
        Change::Local => Some(Word::quiet(language.only_there())),
        Change::Waiting => Some(Word::of(Tone::Asks, language.will_apply())),
        Change::Refused => Some(Word::of(Tone::Bad, fill(language.pc_refused(), settings.state.as_ref().map(|state| state.detail.clone()).unwrap_or_default()))),
        _ if !pc.machine.connected() => Some(Word::quiet(language.last_known())),
        _ => None,
    };
    items.extend(stands.map(Item::Words));
    let on_way = |row: &Row| on.going(&format!("folder|{}", row.path));
    for row in &rows {
        let mut keys: Vec<Key<Pcs>> = Level::PLAIN
            .iter()
            .map(|level| {
                let lit = row.holds(*level, read_only);
                Key::new(level_words(*level, language).0, if lit { Act::Rest } else { give(id, &row.path, Some(*level), &row.name, language) }).lit(lit).off(!gives || on_way(row))
            })
            .collect();
        keys.push(Key::new(language.other_levels(), open(id, Open::Folder(row.path.clone()))).icon(IconName::Ellipsis).small());
        let plain = Level::PLAIN.contains(&row.level);
        let words = [
            (!plain).then(|| Word::quiet(level_words(row.level, language).0)),
            (!row.refused.is_empty()).then(|| Word::of(Tone::Bad, row.refused.clone())),
            (row.level == Level::Edit && !row.starts).then(|| Word::of(Tone::Asks, language.half_given())),
            row.waits.then(|| Word::of(Tone::Asks, language.held_back())),
        ];
        items.push(Item::Line(Line { face: Face::Icon(IconName::Folder), title: row.name.clone(), words: words.into_iter().flatten().collect(), keys, ..Line::default() }));
    }
    if !own.made.is_empty() {
        let mut chips: Vec<Key<Pcs>> = own.made.iter().take(MADE).map(|one| Key::new(one.name.clone(), Act::Project(Named { id: one.id.clone(), name: one.name.clone() }))).collect();
        chips.extend((own.made.len() > MADE).then(|| Key::new(format!("+{}", own.made.len() - MADE), Act::Rest).off(true)));
        items.push(Item::Choice(language.made_by().into(), chips));
    }
    let mut foot = vec![Key::new(language.add_folder(), open(id, Open::Browse(String::new()))).icon(IconName::Plus).off(!gives)];
    foot.extend(settings.state.is_some().then(|| Key::new(language.advanced(), open(id, Open::Advanced))));
    items.push(Item::Keys(foot));
    let runs = agents.run_agents;
    let switch = Key::switch(if runs { language.agents_on() } else { language.agents_off() }, runs, change(id, "agents", move |agents| agents.run_agents = !runs)).off(!settings.may_change());
    Part { about: access_means(&agents, &rows, own, "~/.galaius/projects", language), keys: vec![switch], items, ..part }
}

fn peer(on: &On<Pcs>, pc: &Pc) -> Option<Part<Pcs>> {
    let language = on.language;
    // Alone among his own, it has nothing to take.
    let peer = on.data.fleet.iter().find(|one| one.id == pc.machine.id).filter(|one| on.data.fleet.len() > 1 && one.state == "online")?;
    let takes = peer.peer_runs == Some(true);
    let id = pc.machine.id.clone();
    let mut keys = Vec::new();
    if peer.switches() {
        let (id, body) = (id.clone(), peer.takes(!takes));
        keys.push(Key::switch(if takes { language.takes() } else { language.takes_none() }, takes, Act::send("peer", move |errand: Errand<Pcs>| done(errand.reads.write::<Done>(&["machines", &id, "peer"], Body::Put(body.clone()))))));
    }
    let closed = peer.closed().map(|closed| match closed {
        Closed::Taken => language.held_twice(),
        Closed::Old => language.its_client_old(),
        Closed::Untrusted => language.never_used(),
        Closed::Lent => language.is_lent(),
        Closed::AgentsOff => language.its_agents_off(),
        Closed::Skipped => language.fence_broken(),
    });
    let mut items: Vec<Item<Pcs>> = closed.map(|words| Item::Words(Word::quiet(words))).into_iter().collect();
    if peer.closed() == Some(Closed::Taken) {
        items.push(Item::Keys(vec![Key::new(language.was_me(), Act::send("peer", move |errand: Errand<Pcs>| done(errand.reads.write::<Done>(&["machines", &id, "peer", "clear"], Body::Json(json!({}))))))]));
    }
    if let Some((free, total)) = peer.places_free.zip(peer.places_total).filter(|_| takes && peer.dispatchable) {
        items.push(Item::Words(Word::quiet(fill(&fill(language.places_free(), free), total))));
    }
    if peer.switches() && peer.can_fence == Some(false) {
        items.push(Item::Words(Word::quiet(language.cannot_fence())));
    }
    Some(Part { icon: Some(IconName::Monitor), title: language.others().into(), keys, items, ..Part::default() })
}

fn reviews(on: &On<Pcs>, pc: &Pc, own: &Own) -> Option<Part<Pcs>> {
    let language = on.language;
    let line = |review: &Review| {
        let words = [if review.origin == "agent" { language.by_agent() } else { language.by_workflow() }.to_owned(), fill(language.so_many_files(), review.files.len()), ago(review.created_at, on.now, language)];
        let state = match review.state.as_str() {
            "ready" => Word::framed(Tone::Asks, language.waiting()),
            "working" => Word::framed(Tone::Quiet, language.in_progress()),
            _ => Word::framed(Tone::Bad, language.failed()),
        };
        Item::Line(Line { title: review.place.clone(), words: vec![Word::quiet(words.join(" · "))], aside: vec![state], keys: vec![Key::new(language.read_changes(), open(&pc.machine.id, Open::Review(review.id.clone())))], ..Line::default() })
    };
    (!own.reviews.is_empty()).then(|| Part { icon: Some(IconName::Eye), title: language.reviews().into(), count: Some(own.reviews.len()), items: own.reviews.iter().map(line).collect(), ..Part::default() })
}

// ---- what stands over its page ------------------------------------------------------------------------------------

/// What an act of its history says.
fn did(past: &Past, language: Language) -> String {
    let said: Vec<String> = past.changes.iter().filter_map(|(field, change)| changed(field, change, language)).collect();
    if !said.is_empty() {
        return said.join(" · ");
    }
    let act = past.action.trim_start_matches("machine_agent.");
    match act {
        "settings_changed" => language.did_settings(),
        "workspace_prepared" => language.did_prepare(),
        "started" => language.did_start(),
        "messaged" => language.did_write(),
        "stopped" => language.did_stop(),
        "answered" => language.did_answer(),
        "continued" => language.did_go_on(),
        "provider_switched" => language.did_program(),
        "model_switched" => language.did_model(),
        "web_limit_changed" => language.did_limit(),
        "program_installed" => language.did_install(),
        "subscription_signed_out" => language.did_sign_out(),
        "sign_in_code_handed" => language.did_code(),
        "allowance_given" => language.did_allow(),
        "moved" => language.did_move(),
        other => return other.replace('_', " "),
    }
    .into()
}

fn changed(field: &str, (before, after): &(Value, Value), language: Language) -> Option<String> {
    let switched = |on: &'static str, off: &'static str| after.as_bool().map(|now| if now { on } else { off }.to_owned());
    let may = |of: &Value| match of.as_str() {
        Some(pcs::READ_ONLY) => language.read_only(),
        Some(pcs::EVERYTHING) => language.may_all(),
        _ => language.may_edit(),
    };
    let folders = |of: &Value| of.as_array().into_iter().flatten().filter_map(|one| one.as_str().map(str::to_owned)).collect::<Vec<_>>();
    match field {
        "run_agents" => switched(language.turned_on(), language.turned_off()),
        "continue_conversations" => switched(language.may_go_on(), language.may_not_go_on()),
        "answer_approvals" => switched(language.may_answer(), language.may_not_answer()),
        "agent_permission" => Some(fill(&fill(language.may_do(), may(before)), may(after))),
        "agent_roots" => {
            let (before, after) = (folders(before), folders(after));
            let name = |path: &String| pcs::parts(path).last().copied().unwrap_or_default().to_owned();
            let added = after.iter().filter(|path| !before.contains(path)).map(|path| fill(language.starts_in(), name(path)));
            let gone = before.iter().filter(|path| !after.contains(path)).map(|path| fill(language.no_longer_in(), name(path)));
            Some(added.chain(gone).collect::<Vec<_>>().join(" · ")).filter(|said| !said.is_empty())
        }
        _ => None,
    }
}

fn setup(on: &On<Pcs>, id: &str, own: &Own) -> Vec<Item<Pcs>> {
    let (data, language) = (on.data, on.language);
    let mut items = vec![Item::Head(language.which_programs().into()), Item::Words(Word::quiet(language.for_every_pc()))];
    // A key he pays by the call is no program: it stands here only once switched off.
    let programs = data.programs.programs.iter().filter(|one| pcs::RUNS_AGENTS.iter().any(|(id, _)| id == one) || data.programs.programs_off.contains(one));
    items.push(Item::Keys(
        programs
            .map(|one| {
                let (provider, active) = (one.clone(), !data.programs.programs_off.contains(one));
                let name = pcs::RUNS_AGENTS.iter().find(|(id, _)| id == one).map_or(one.as_str(), |(_, name)| name);
                Key::switch(name, active, Act::send(format!("switch|{one}"), move |errand: Errand<Pcs>| done(errand.reads.write::<Done>(&["agent-programs", &provider], Body::Put(json!({ "active": !active }))))))
            })
            .collect(),
    ));
    if let Some(at_once) = &own.at_once {
        let set = |limit: i64| {
            let id = id.to_owned();
            Act::send("web-limit", move |errand: Errand<Pcs>| done(errand.reads.write::<Done>(&["machines", &id, "web-limit"], Body::Put(json!({ "limit": limit })))))
        };
        items.push(Item::Head(language.at_once().into()));
        items.push(Item::Words(Word::quiet(language.at_once_means())));
        let mut words = vec![Word::of(Tone::Quiet, at_once.working.map(|count| fill(language.now_there(), count)).unwrap_or_default())];
        words.extend((at_once.honoured == Some(false)).then(|| Word::of(Tone::Asks, language.not_honoured())));
        let keys = vec![Key::new(language.less(), set(at_once.limit - 1)).icon(IconName::Minus).small().off(at_once.limit <= 1), Key::new(language.one_more(), set(at_once.limit + 1)).icon(IconName::Plus).small().off(at_once.most.is_none_or(|most| at_once.limit >= most))];
        items.push(Item::Line(Line { title: at_once.limit.to_string(), words, keys, ..Line::default() }));
    }
    if !own.past.is_empty() {
        items.push(Item::Head(language.history().into()));
        items.extend(own.past.iter().take(SHOWN * 4).map(|past| {
            let who = match past.account_id.as_deref() {
                None => language.by_itself(),
                Some(one) if one == on.me => language.you(),
                Some(_) => language.someone_else(),
            };
            Item::Line(Line { title: did(past, language), words: vec![Word::quiet(format!("{who} · {}", ago(past.at, on.now, language)))], ..Line::default() })
        }));
    }
    items
}

/// The conversations there: a project's by its name, the others by their title.
fn conversations(on: &On<Pcs>, own: &Own) -> Vec<Item<Pcs>> {
    let language = on.language;
    let rows = his_runs(on, own).into_iter().map(|(project, run)| {
        let face = project.map_or(Face::Icon(IconName::MessageSquare), |project| Face::Tile(project.name.clone(), project.colour.clone()));
        let mut words = vec![crate::view::state_words(run.state, language).to_owned()];
        words.extend(project.map(|_| run.title.clone()));
        Item::Line(Line { face, title: project.map_or(&run.title, |project| &project.name).clone(), words: vec![Word::quiet(words.join(" · "))], aside: vec![Word::quiet(ago(run.updated_at, on.now, language))], act: Act::Conversation(run.run_id.clone(), run.title.clone()), ..Line::default() })
    });
    let rows: Vec<_> = rows.collect();
    if rows.is_empty() { vec![Item::Words(Word::quiet(language.no_runs()))] } else { rows }
}

fn folder(on: &On<Pcs>, id: &str, agents: &AgentsOf, row: &Row) -> Over<Pcs> {
    let (language, read_only) = (on.language, agents.agent_permission == pcs::READ_ONLY);
    let trail = [language.home_folder()].into_iter().chain(pcs::parts(&row.path)).collect::<Vec<_>>().join(" › ");
    let mut items = vec![Item::Words(Word::quiet(trail))];
    items.extend(Level::ALL.map(|level| {
        let ((name, means), lit) = (level_words(level, language), row.holds(level, read_only));
        Item::Line(Line { face: Face::Icon(if lit { IconName::Check } else { IconName::Circle }), title: name.into(), words: vec![Word::quiet(means)], lit, act: if lit { Act::Rest } else { give(id, &row.path, Some(level), &row.name, language) }, ..Line::default() })
    }));
    Over { title: row.name.clone(), items, keys: vec![Key::new(language.remove(), give(id, &row.path, None, &row.name, language)).danger()], close: close(), waits: false }
}

/// A folder looked for on the computer, one level at a press; the one he is in is the one he takes.
fn browse(on: &On<Pcs>, id: &str, name: &str, own: &Own, rows: &[Row], at: &str) -> Over<Pcs> {
    let (data, language) = (on.data, on.language);
    let level = data.level.unwrap_or(Level::Read);
    let up = |at: &str| at.rsplit_once('/').map_or(String::new(), |(up, _)| up.to_owned());
    let trail = [language.home_folder()].into_iter().chain(pcs::parts(at)).collect::<Vec<_>>().join(" › ");
    let mut items = vec![Item::Words(Word::quiet(trail))];
    if !at.is_empty() {
        items.push(Item::Keys(vec![Key::new(language.back(), open(id, Open::Browse(up(at)))).icon(IconName::ArrowLeft)]));
    }
    let inside = own.inside.get(at);
    let field = format!("{FIND}|{at}");
    let sought = on.field(&field).to_owned();
    if inside.is_some_and(|folders| folders.len() >= FIND_FROM) {
        items.push(Item::Field(Field { writing: Writing::Search, ..Field::new(field, "", language.find()) }));
    }
    for one in inside.into_iter().flatten().filter(|one| finds(&sought, &[one])) {
        let path = if at.is_empty() { one.clone() } else { format!("{at}/{one}") };
        let held = rows.iter().find(|row| row.path == path).map(|_| Word::quiet(language.listed_already()));
        items.push(Item::Line(Line { face: Face::Icon(IconName::Folder), title: one.clone(), aside: held.into_iter().collect(), act: open(id, Open::Browse(path)), ..Line::default() }));
    }
    if inside.is_some_and(Vec::is_empty) {
        items.push(Item::Words(Word::quiet(language.nothing_inside())));
    }
    if !at.is_empty() {
        let levels = Level::PLAIN.iter().map(|one| Key::new(level_words(*one, language).0, { let one = *one; Act::set(move |data: &mut Pcs| data.level = Some(one)) }).lit(*one == level));
        items.push(Item::Choice(language.what_there().into(), levels.collect()));
    }
    let own_name = pcs::parts(at).last().copied().unwrap_or_default().to_owned();
    let keys = (!at.is_empty()).then(|| Key::new(fill(language.take_it(), &own_name), give(id, at, Some(level), &own_name, language)).strong().off(on.going(&format!("folder|{at}"))));
    let failed = on.errors.keys().any(|key| key.starts_with("inside|"));
    Over { title: fill(language.folder_on(), name), items, keys: keys.into_iter().collect(), close: close(), waits: inside.is_none() && !failed }
}

fn advanced(on: &On<Pcs>, id: &str, settings: &AgentSettings) -> Over<Pcs> {
    let (language, agents) = (on.language, settings.shown());
    let (all, read_only) = (agents.agent_permission == pcs::EVERYTHING, agents.agent_permission == pcs::READ_ONLY);
    let mut items: Vec<Item<Pcs>> = all.then(|| Item::Words(Word::quiet(language.everything_means()))).into_iter().collect();
    let (goes_on, answers) = (agents.continue_conversations, agents.answer_approvals);
    let switches: [(&str, &str, bool, bool, Act<Pcs>); 3] = [
        (language.read_only(), language.read_only_means(), read_only, true, change(id, "read-only", move |agents| agents.agent_permission = if read_only { pcs::MAY_CHANGE } else { pcs::READ_ONLY }.into())),
        (language.go_on(), language.go_on_means(), goes_on, !all, change(id, "go-on", move |agents| agents.continue_conversations = !goes_on)),
        (language.answer_asks(), language.answer_means(), answers, !all, change(id, "answers", move |agents| agents.answer_approvals = !answers)),
    ];
    for (name, means, now, free, act) in switches {
        items.push(Item::Keys(vec![Key::switch(name, now, act).off(!free || !settings.may_change())]));
        items.push(Item::Words(Word::quiet(means)));
    }
    Over { title: language.advanced_title().into(), items, close: close(), ..Over::default() }
}

fn rename(on: &On<Pcs>, id: &str, pc: &Pc) -> Over<Pcs> {
    let (data, language) = (on.data, on.language);
    let identity = data.identities.iter().find(|one| one.machine_id == id);
    let name = identity.map_or(pc.machine.name.as_str(), |one| one.name.as_str());
    let field = format!("{NAME}|{id}");
    let system = data.system.clone().or_else(|| identity.and_then(|one| one.system.clone()));
    let empty = on.fields.get(&field).is_some_and(|name| name.trim().is_empty());
    let save = {
        let (id, field, name, system) = (id.to_owned(), field.clone(), name.to_owned(), system.clone());
        Act::send("rename", move |errand: Errand<Pcs>| {
            let wrote = errand.field(&field);
            let body = json!({ "name": if wrote.is_empty() { name.clone() } else { wrote }, "system": system });
            let saved = errand.reads.write::<Done>(&["machines", &id, "identity"], Body::Put(body));
            Box::pin(async move { saved.await.map(|_| After::put(|data: &mut Pcs| (data.open, data.system) = (None, None))) })
        })
    };
    let systems = pcs::SYSTEMS.iter().map(|(one, name)| Key::new(*name, Act::set(move |data: &mut Pcs| data.system = Some((*one).to_owned()))).lit(system.as_deref() == Some(*one)));
    let items = vec![
        Item::Field(Field { first: name.to_owned(), problem: if empty { language.needs_name().into() } else { String::new() }, enter: if empty { Act::Rest } else { save.clone() }, ..Field::new(field, language.name(), "") }),
        Item::Choice(language.system().into(), systems.collect()),
    ];
    Over { title: language.rename_pc().into(), items, keys: vec![Key::new(language.cancel(), close()), Key::new(language.save(), save).strong().off(empty)], close: close(), waits: false }
}

fn over(on: &On<Pcs>, pc: &Pc, own: &Own, name: &str) -> Option<Over<Pcs>> {
    let (language, id) = (on.language, pc.machine.id.as_str());
    let (_, what) = on.data.open.as_ref().filter(|(of, _)| of == id)?;
    let agents = own.agents.as_ref().map(AgentSettings::shown).unwrap_or_default();
    let rows = pcs::rows(&agents.agent_roots, own.opens.as_ref());
    Some(match what {
        Open::Rename => rename(on, id, pc),
        Open::Settings => Over { title: language.settings().into(), items: setup(on, id, own), close: close(), ..Over::default() },
        Open::Logs => {
            let items = own.log.iter().map(|log| if log.lines.is_empty() { Item::Words(Word::quiet(language.no_logs())) } else { Item::Code(log.lines.iter().rev().cloned().collect::<Vec<_>>().join("\n"), String::new()) });
            Over { title: language.logs_of().into(), items: items.collect(), close: close(), waits: own.log.is_none(), ..Over::default() }
        }
        Open::Runs => Over { title: fill(language.runs_on(), name), items: conversations(on, own), close: close(), ..Over::default() },
        Open::Advanced => advanced(on, id, own.agents.as_ref()?),
        Open::Folder(path) => folder(on, id, &agents, rows.iter().find(|row| row.path == *path)?),
        Open::Browse(at) => browse(on, id, name, own, &rows, at),
        Open::Review(review) => {
            let review = own.reviews.iter().find(|one| one.id == *review)?;
            let mut items: Vec<Item<Pcs>> = (!review.reason.is_empty()).then(|| Item::Words(Word::quiet(review.reason.clone()))).into_iter().collect();
            items.extend(own.changes.iter().map(|changes| Item::Code(changes.lines.join("\n"), "diff".into())));
            let (machine, this) = (id.to_owned(), review.id.clone());
            let question = Question { title: language.discard_ask().into(), words: vec![language.discard_means().into()], yes: language.discard().into(), no: language.keep_them().into(), danger: true };
            let discard = Act::ask("discard", question, move |errand: Errand<Pcs>| {
                let gone = errand.reads.write::<Done>(&["machines", &machine, "places", "reviews", &this, "discard"], Body::Empty);
                Box::pin(async move { gone.await.map(|_| After::put(|data: &mut Pcs| data.open = None)) })
            });
            Over { title: fill(language.changes_in(), &review.place), items, keys: vec![Key::new(language.discard(), discard).danger()], close: close(), waits: own.changes.is_none() }
        }
    })
}

/// Galaius on another computer: its line or its file, by system, and the one that joins.
fn add(on: &On<Pcs>, names: &HashMap<String, String>) -> Over<Pcs> {
    let (data, language) = (on.data, on.language);
    let asked = on.said("system").map(|system| if system == "ubuntu" { "linux".to_owned() } else { system });
    let here = PUT_ON.iter().find(|(system, _)| *system == std::env::consts::OS).map_or(PUT_ON[2].0, |(system, _)| system);
    let system = data.put_on.clone().or(asked).unwrap_or_else(|| here.to_owned());
    let tabs = PUT_ON.iter().map(|(one, name)| Key::new(*name, Act::set(move |data: &mut Pcs| data.put_on = Some((*one).to_owned()))).lit(system == *one));
    let mut items = vec![Item::Words(Word::quiet(language.one_system())), Item::Choice(language.on_that_pc().into(), tabs.collect())];
    if let Some(offer) = &data.offer {
        let name = PUT_ON.iter().find(|(one, _)| *one == system).map_or("", |(_, name)| name);
        match (offer.downloads.get(&system), offer.commands.get(&system)) {
            _ if !offer.offered => items.push(Item::Words(Word::of(Tone::Asks, language.not_offered()))),
            (Some(file), _) => {
                items.push(Item::Keys(vec![Key::new(fill(&fill(language.download(), name), (file.size / 1_000_000).max(1)), if file.url.starts_with("http") { Act::Out(file.url.clone()) } else { Act::web(file.url.clone()) }).icon(IconName::Download).strong()]));
                items.push(Item::Words(Word::quiet(language.open_file())));
                items.extend((!file.signed).then(|| Item::Words(Word::quiet(language.unsigned()))));
            }
            (None, Some(line)) => {
                items.push(Item::Code(line.clone(), String::new()));
                items.push(Item::Keys(vec![Key::new(language.copy(), Act::Copy(line.clone())).icon(IconName::Copy)]));
                items.push(Item::Words(Word::quiet(language.in_terminal())));
            }
            _ => items.push(Item::Words(Word::of(Tone::Asks, language.not_for_it()))),
        }
        items.extend((offer.offered && offer.needs_tunnel).then(|| Item::Words(Word::quiet(language.only_by_tunnel()))));
        items.push(Item::Words(Word::quiet(language.then_allow())));
    }
    let new: Vec<&Pc> = data.pcs.iter().flatten().filter(|pc| data.known.as_ref().is_some_and(|known| !known.contains(&pc.machine.id))).collect();
    if new.is_empty() {
        items.push(Item::Words(Word::quiet(language.awaited())));
    }
    items.extend(new.into_iter().map(|pc| Item::Line(Line { face: Face::Icon(IconName::Cpu), title: names[&pc.machine.id].clone(), aside: vec![state(pc, on)], act: Act::go(page_of_pc(&pc.machine.id)), ..Line::default() })));
    Over { title: language.add().into(), items, close: Act::go(PCS), waits: data.offer.is_none() && !on.errors.contains_key("offer"), ..Over::default() }
}

impl Place for Pcs {
    type Data = Self;

    fn draws(address: &str) -> bool {
        // Whatever else is kept under this address is the platform's.
        page_of(address) == PCS && (!address.contains('?') || galaius_ui_core::client::said_of(address, "computer").is_some() || galaius_ui_core::client::said_of(address, "connect").as_deref() == Some("machine"))
    }

    fn reads(on: &On<Self>) -> Vec<Read<Self>> {
        let pcs = |data: &mut Self, all: Vec<Pc>| {
            data.known.get_or_insert_with(|| all.iter().map(|pc| pc.machine.id.clone()).collect());
            data.all = Some(all);
            data.sort_out();
        };
        let places = || Read::of(PLACES, |reads: HisReads| reads.get(&["data", "sources"], ""), |data: &mut Self, all: Places| {
            data.places = Some(all.sources.into_iter().map(|place| place.id).collect());
            data.sort_out();
        });
        let mut reads = vec![
            Read::of("pcs", |reads| reads.get(&["machines"], ""), pcs).every(5),
            places(),
            Read::maybe("identities", |reads| reads.get(&["machines", "identities"], ""), |data: &mut Self, all| data.identities = all).every(30),
            Read::of("projects", |reads| reads.get(&["projects"], ""), |data: &mut Self, all| data.projects = all),
            Read::of("off", |reads| reads.get(&["agent-programs"], ""), |data: &mut Self, all| data.programs = all),
        ];
        // One that just joined: whether it is his is read anew.
        let joined = on.data.all.iter().flatten().filter(|pc| on.data.known.as_ref().is_some_and(|known| !known.contains(&pc.machine.id)));
        reads.extend(joined.map(|pc| Read { key: format!("{PLACES}|{}", pc.machine.id), ..places() }));
        if on.said("connect").is_some() {
            reads.push(Read::of("offer", |reads| reads.ask(Plain::read("/install".into())), |data: &mut Self, offer| data.offer = Some(offer)));
        }
        let Some(pc) = current(on) else { return reads };
        let (id, connected) = (pc.machine.id.clone(), pc.machine.connected());
        let own = on.data.of.get(&id);
        // One thing of this computer, read at its own address and kept with it. `on`: read anew when it is back.
        fn of<A: Answer>(what: &str, id: &str, connected: bool, parts: &[&str], query: &str, put: impl Fn(&mut Own, A) + 'static) -> Read<Pcs> {
            let (parts, query, own) = (parts.iter().map(|part| (*part).to_owned()).collect::<Vec<_>>(), query.to_owned(), id.to_owned());
            Read::of(format!("{what}|{id}|{connected}"), move |reads| reads.get(&parts.iter().map(String::as_str).collect::<Vec<_>>(), &query), move |data: &mut Pcs, answer| put(data.own(&own), answer))
        }
        let waits = own.and_then(|own| own.agents.as_ref()).is_some_and(|agents| agents.change() == Change::Waiting && agents.online);
        reads.push(of("agents", &id, connected, &["machines", &id, "agent-settings"], "", |own, agents| own.agents = Some(agents)).every(if waits { 4 } else { 30 }));
        reads.push(of("made", &id, connected, &["machines", &id, "projects", "made"], "", |own, made| own.made = made));
        reads.push(of("runs", &id, connected, &["project-conversations"], &format!("?machine={}&limit={RUNS}", encode(&id)), |own, runs| own.runs = Some(runs)).every(30));
        if connected {
            let moves = own.and_then(|own| own.programs.as_ref()).is_some_and(|programs| programs.iter().any(Program::moves));
            reads.push(of("programs", &id, connected, &["machines", &id, "agent-programs"], "", |own, programs| own.programs = Some(programs)).every(if moves { 3 } else { 30 }));
            reads.push(of("opens", &id, connected, &["machines", &id, "places"], "", |own, opens| own.opens = Some(opens)));
            reads.push(of("reviews", &id, connected, &["machines", &id, "places", "reviews"], "", |own, reviews| own.reviews = reviews));
            reads.push(Read::of("fleet", |reads| reads.get(&["pcs"], ""), |data: &mut Self, fleet: Fleet| data.fleet = fleet.pcs).every(30));
        }
        match on.data.open.as_ref().filter(|(of, _)| *of == id).map(|(_, what)| what) {
            Some(Open::Settings) => {
                reads.push(of("at-once", &id, connected, &["machines", &id, "web-limit"], "", |own, at_once| own.at_once = Some(at_once)));
                reads.push(of("past", &id, connected, &["machines", &id, "agent-settings", "history"], "", |own, past| own.past = past));
            }
            Some(Open::Logs) => reads.push(of("log", &id, connected, &["machines", &id, "agents", "logs"], "", |own, log| own.log = Some(log))),
            Some(Open::Browse(at)) => {
                let path = at.clone();
                reads.push(of(&format!("inside|{at}"), &id, connected, &["machines", &id, "places", "browse"], &format!("?path={}", encode(at)), move |own, inside: Inside| drop(own.inside.insert(path.clone(), inside.folders()))));
            }
            Some(Open::Review(review)) => reads.push(of(&format!("changes|{review}"), &id, connected, &["machines", &id, "places", "reviews", review], "", |own, changes| own.changes = Some(changes))),
            _ => {}
        }
        reads
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let (data, language) = (on.data, on.language);
        let (names, chosen, adding) = (shown(on), current(on), on.said("connect").is_some());
        let mut parts = Vec::new();
        let nothing = Own::default();
        let own = chosen.and_then(|pc| data.of.get(&pc.machine.id)).unwrap_or(&nothing);
        let mut over_it = None;
        if let Some(pc) = chosen {
            let (id, name) = (&pc.machine.id, &names[&pc.machine.id]);
            let connected = pc.machine.connected();
            let mut keys = vec![Key::new(language.screen(), Act::web(format!("/screen?workspace={}&pc={}", encode(on.workspace), encode(id)))).icon(IconName::Monitor), Key::new(language.settings(), open(id, Open::Settings)).icon(IconName::Settings)];
            keys.extend(connected.then(|| Key::new(language.logs(), open(id, Open::Logs)).icon(IconName::ScrollText)));
            parts.push(Part { items: vec![Item::Keys(keys)], shape: Shape::Plain, ..Part::default() });
            parts.extend(away(on, pc));
            parts.push(runs(on, pc, own, name));
            parts.push(programs(on, pc, own, name));
            parts.push(access(on, pc, own));
            parts.extend(peer(on, pc).filter(|_| connected));
            parts.extend(reviews(on, pc, own).filter(|_| connected));
            over_it = over(on, pc, own, name);
        } else if data.pcs.is_some() && on.said("computer").is_some() {
            parts.push(Part { hint: language.cannot_be_found().into(), ..Part::default() });
        }
        let above = if on.narrow && !parts.is_empty() { vec![Key::new(language.computers(), Act::go(PCS))] } else { Vec::new() };
        let title = if above.is_empty() { language.computers().to_owned() } else { chosen.map(|pc| names[&pc.machine.id].clone()).unwrap_or_default() };
        let at_list = above.is_empty();
        Page {
            face: if at_list { Face::Icon(IconName::Monitor) } else { Face::None },
            title,
            note: if at_list { data.said.clone().map_or_else(|| vec![Word::quiet(language.about())], |said| vec![said]) } else { Vec::new() },
            keys: if at_list { vec![Key::new(language.add(), Act::go(ADD)).icon(IconName::Plus).strong()] } else { Vec::new() },
            above,
            aside: Some(list(on, chosen, &names)),
            chosen: chosen.map(|pc| head(on, pc, &names[&pc.machine.id])),
            parts,
            over: if adding { Some(add(on, &names)) } else { over_it },
            ..Page::default()
        }
    }
}
