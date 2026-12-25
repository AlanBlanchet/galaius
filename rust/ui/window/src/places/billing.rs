//! What his agents run on and what it costs: his accounts and keys (each one row, one state, one key), and the month's money.
//! Every figure is the server's.

use chrono::{DateTime, Datelike as _, Local, Utc};
use galaius_ui_core::billing::{self, Account, AgentProgram, Card, Charge, Covered, Fix, HeldKey, Login, Month, PaidUse, Policy, Pools, Pricing, Purse, Runtimes, Sent, SignIn, Stands, Subscription, Terms, Tried, Vendor, Why, Window, ACCOUNT_WINDOWS};
use galaius_ui_core::client::{encode, Body, Done, Error, Plain};
use galaius_ui_core::pcs::{Pc, Programs};
use galaius_ui_core::platform::Pending;
use gpui_kit::assets::IconName;
use serde_json::{json, Value};

use super::page_of;
use super::pcs::page_of_pc;
use crate::sheet::{done, finds, Act, After, Errand, Face, Field, Item, Key, Line, Meter, On, Over, Page, Part, Place, Question, Read, Shape, Tone, Word, Writing};
use crate::view::ago;
use crate::words::{fill, Language, Words as _};

pub const SUBSCRIPTIONS: &str = "#company/subscriptions";
/// The keys his agents' models run on, among the organisation's.
const MODELS: &str = "#company/models";
pub(super) const CREDITS: &str = "#credits";

const FIND: &str = "find-provider";
const SECRET: &str = "provider-key";
const CODE: &str = "sign-in-code";
const CAP: &str = "month-cap";

galaius_ui_core::words! {
    trait Says {
        model_keys: "Clés de modèles", "Model keys";
        model_keys_mean: "Les clés sur lesquelles tournent les modèles de vos agents. Une clé se paie à l’usage, sous votre limite du mois.", "Keys your agents’ models run on. A key pays per use, under your monthly limit.";
        add_model_key: "Ajouter une clé de modèle", "Add a model key";
        no_model_key: "Aucune clé pour l’instant.", "No key yet.";
        see_pcs: "Programmes de vos PC", "Your PCs’ programs";
        about: "Abonnements, coûts, ce mois", "Subscriptions, costs, this month";
        subscriptions: "Abonnements", "Subscriptions";
        credits: "Crédits", "Credits";
        here_yours: "Vos abonnements et clés", "Your subscriptions and keys";
        add: "Ajouter un abonnement ou une clé", "Add a subscription or key";
        none: "Aucun abonnement.", "No subscription yet.";
        subscription: "Abonnement", "Subscription";
        api_key: "Clé API", "API key";
        five_hours: "5 h", "5 h";
        week: "Semaine", "Week";
        month: "Mois", "Month";
        calls: "{} appels ce mois", "{} calls this month";
        one_call: "1 appel ce mois", "1 call this month";
        here_reading: "En lecture…", "Being read…";
        ready: "Prêt", "Ready";
        works: "Marche · {}", "Works · {}";
        trying: "Essai…", "Trying…";
        here_not_connected: "Pas connecté", "Not connected";
        refused_by: "Refusé par {}", "Refused by {}";
        limit: "Limite atteinte", "Limit reached";
        limit_of: "{} : limite atteinte", "{}: limit reached";
        until: "jusqu’à {}", "until {}";
        held: "Suspendu", "Held";
        aside: "Mis de côté", "Set aside";
        aside_means: "Vos conversations passent sur un autre compte {}.", "Your runs go on another {} account.";
        pc_offline: "PC hors ligne · {}", "PC offline · {}";
        disabled: "{} désactivé", "{} disabled";
        on_no_pc: "Sur aucun PC", "On no PC";
        to_update: "PC à mettre à jour · {}", "PC to update · {}";
        paid_off: "Usage payant désactivé", "Paid use disabled";
        unanswered: "Dernier appel sans réponse", "Last call unanswered";
        here_key_refused: "clé refusée", "key refused";
        access_refused: "accès refusé", "access refused";
        plan_needed: "abonnement requis", "paid plan needed";
        no_model: "modèle introuvable", "model not found";
        limit_reached: "limite atteinte", "limit reached";
        their_service: "service en panne", "its service failed";
        try_it: "Essayer", "Try";
        connect_it: "Connecter {}", "Connect {}";
        turn_on: "Activer", "Enable";
        update: "Mettre à jour", "Update";
        on_pcs: "Sur {}", "On {}";
        agents_run: "Vos agents tournent dessus", "Your agents run on it";
        last_turn: "Dernier tour · {}", "Last turn · {}";
        tried: "Essayé · {}", "Tried · {}";
        resets: "reprise {}", "resets {}";
        no_usage: "{} n’a pas encore donné son usage.", "{} has not given its usage yet.";
        here_no_answer: "{} n’a pas donné son usage ; nouvel essai dans 5 minutes.", "{} gave no usage; asked again in 5 minutes.";
        refuses: "{} refuse cette connexion : connectez-la à nouveau.", "{} refuses this login: connect it again.";
        his_own: "Vos conversations", "Your own conversations";
        hold_week: "Suspendre les nouveaux tours à (% de sa semaine)", "Hold new turns at (% of its week)";
        hold_hours: "Suspendre les nouveaux tours à (% de ses 5 heures)", "Hold new turns at (% of its 5 hours)";
        no_stop: "aucun", "none";
        percent_wrong: "Un pourcentage de 1 à 100.", "A percent from 1 to 100.";
        save: "Enregistrer", "Save";
        delete_twin: "Supprimer le doublon", "Delete the duplicate";
        delete_ask: "Supprimer {} ?", "Delete {}?";
        delete_yes: "Confirmer la suppression", "Confirm: delete";
        delete_means: "Vos agents ne tourneront plus dessus.", "Your agents will no longer run on it.";
        cancel: "Annuler", "Cancel";
        models: "{} modèles", "{} models";
        rule: "Passer seul à un autre abonnement quand", "Switch to another subscription by itself when";
        rule_about: "Une recommandation, pas une règle stricte : pour toutes vos conversations, et votre propre choix l’emporte toujours.", "A recommendation, not a hard rule: for all your conversations, and your own pick always wins.";
        rule_hours: "l’usage des 5 h atteint (%)", "the 5-hour usage reaches (%)";
        rule_week: "l’usage de la semaine atteint (%)", "this week’s usage reaches (%)";
        rule_month: "l’usage du mois atteint (%)", "this month’s usage reaches (%)";
        families: "Limite hebdomadaire par famille de modèles", "Weekly limit per model family";
        of_the_week: "{} de la semaine", "{} of the week";
        least_used: "sur votre compte le moins utilisé", "on your least-used account";
        find: "Chercher un fournisseur", "Find a provider";
        by_account: "Mon abonnement", "My subscription";
        by_key: "Une clé API", "An API key";
        key_of: "Votre clé API {}", "Your {} API key";
        key_plan: "La clé de votre abonnement {} ou une clé payée à l’usage.", "The key of your {} subscription, or a pay-per-use one.";
        key_checked: "Vérifiée auprès de {} avant d’être gardée, puis utilisable dans tous vos projets.", "Checked with {} before it is kept, then usable in all your projects.";
        make_key: "Créer une clé", "Make a key";
        add_key: "Ajouter la clé", "Add the key";
        checking: "Vérification…", "Checking…";
        open_link: "Ouvrez ce lien là où le compte {} voulu est connecté, puis collez le code affiché.", "Open this link where the {} account you want is signed in, then paste the code it shows.";
        open_link_as: "Ouvrez ce lien là où {} est connecté, puis collez le code affiché.", "Open this link where {} is signed in, then paste the code it shows.";
        enter_code: "Sur cette page, connectez le compte {} voulu, puis entrez ce code.", "On this page, sign in with the {} account you want, then enter this code.";
        copy_code: "Copier le code", "Copy the code";
        open_page: "Ouvrir la page", "Open the page";
        code: "Code", "Code";
        waiting_code: "En attente de {}…", "Waiting for {}…";
        sign_in_failed: "La connexion n’a pas abouti. Réessayez.", "The sign-in did not go through. Try again.";
        this_month: "Ce mois", "This month";
        spent_of: "dépensés sur {}", "spent of {}";
        covered: "Couvert par vos abonnements · Valeur API {}", "Covered by your subscriptions · API value {}";
        by_day: "Jour par jour", "Day by day";
        nothing_paid: "Rien de payé ce mois.", "Nothing paid this month.";
        unpriced: "{} appels sans prix, non comptés", "{} unpriced calls, not counted";
        here_no_project: "hors projet", "no project";
        owed: "{} dus", "{} owed";
        owed_why: "Des appels payants ont dépassé le crédit : ce montant sera retiré de la prochaine recharge.", "Paid calls ran past the credit: this amount comes off the next top-up.";
        card_closed: "Paiement par carte pas encore ouvert", "Card payment not open yet";
        cap: "Limite stricte du mois", "Monthly hard limit";
        cap_about: "Vos abonnements passent d’abord. Une exécution ne passe à l’API que si aucun ne peut la prendre, et seulement sous cette limite, pour toute l’organisation : au-delà, elle est refusée.", "Your subscriptions come first. A run goes to the API only when none of them can take it, and only under this limit, for the whole organisation: a run past it is refused.";
        cap_field: "Limite stricte du mois (USD)", "Monthly hard limit (USD)";
        cap_empty: "Vide : la limite par défaut. En vigueur : {}.", "Empty: the default limit. In force: {}.";
        cap_wrong: "Un montant en dollars.", "An amount in dollars.";
        cap_save: "Enregistrer la limite", "Save the limit";
        keys_count: "Clés d’API comptées, abonnements jamais.", "API keys count, subscriptions never.";
        by_use: "payant à l’usage", "pay as you go";
        by_plan: "abonnement", "subscription";
        at_home: "local", "local";
        paid_use: "Usage payant", "Paid use";
        nothing_to_switch: "Rien à activer", "Nothing to switch on";
        spent: "{} dépensés", "{} spent";
        payment: "Paiement", "Payment";
        balance: "Solde", "Balance";
        empty: "Vide", "Empty";
        low: "Bas", "Low";
        add_credits: "Ajouter des crédits", "Add credits";
        here_plan: "Formule et factures", "Plan and invoices";
        plan_price: "{} par mois", "{} a month";
        api_models: "Modèles par API", "API models";
        price_plus: "Prix + {} %", "Price + {} %";
        not_for_you: "Seules les personnes qui gèrent la facturation de cette organisation voient son solde et son mois.", "Only the people who manage this organisation’s billing see its balance and its month.";
        weekdays: "lun. mar. mer. jeu. ven. sam. dim.", "Mon Tue Wed Thu Fri Sat Sun";
    }
}

/// A sign-in he started: of which program, again for which account.
#[derive(Clone)]
struct Signing {
    provider: String,
    name: String,
    email: String,
    subscription: Option<String>,
    flow: SignIn,
    /// His code is sent, or his word is awaited on the vendor's page: the server is asked.
    asks: bool,
}

#[derive(Default)]
pub struct Billing {
    subscriptions: Option<Vec<Subscription>>,
    accounts: Option<Vec<Account>>,
    logins: Option<Vec<Login>>,
    policy: Option<Policy>,
    pools: Pools,
    programs: Programs,
    paid: Option<PaidUse>,
    pcs: Option<Vec<Pc>>,
    runtimes: Option<Runtimes>,
    month: Option<Month>,
    covered: Covered,
    purse: Option<Purse>,
    terms: Terms,
    pricing: Pricing,
    signing: Option<Signing>,
    /// Joined by its key, though it has an account to sign in to.
    by_key: bool,
    /// Accounts joined here since he came: everything is read again after each.
    joined: u32,
}

impl Billing {
    fn vendor(&self, program: &str) -> Option<&Vendor> {
        self.logins.iter().flatten().map(|login| &login.provider).find(|vendor| vendor.program.as_ref().is_some_and(|one| one.provider == program))
    }

    fn program(&self, provider: &str) -> AgentProgram {
        let known = self.vendor(provider).and_then(|vendor| vendor.program.clone()).unwrap_or_default();
        let name = if known.name.is_empty() { provider.to_owned() } else { known.name.clone() };
        AgentProgram { short: if known.short.is_empty() { name.clone() } else { known.short.clone() }, name, provider: provider.to_owned(), ..known }
    }

    /// The programs signed in on a plan, said with each question of what costs; None: not known yet.
    fn sessions(&self) -> Option<String> {
        let (pcs, runtimes, logins) = (self.pcs.as_ref()?, self.runtimes.as_ref()?, self.logins.as_ref()?);
        let there = pcs.iter().filter(|pc| pc.machine.connected()).flat_map(|pc| pc.runtimes.iter().map(|one| one.provider.as_str()));
        let here = runtimes.runtimes.iter().filter(|one| one.status == "connected").map(|one| one.id.as_str());
        Some(billing::on_plan(there.chain(here), logins).join(","))
    }

    fn cards(&self) -> Vec<Card> {
        let providers: Vec<String> = self.logins.iter().flatten().filter_map(|login| login.provider.program.as_ref().map(|program| program.provider.clone())).collect();
        let cards = billing::cards(self.accounts.as_deref(), self.subscriptions.as_deref().unwrap_or_default(), &providers);
        billing::signed_in(cards, self.logins.as_deref().unwrap_or_default())
    }
}

// ---- figures and times ----------------------------------------------------------------------------------------------

/// Dollars and cents; money spent under a cent is said so, never as nothing.
pub(crate) fn usd(value: f64, language: Language) -> String {
    let small = value != 0.0 && value.abs() < 0.005;
    let cents = if small { 1 } else { (value.abs() * 100.0).round() as u64 };
    let (whole, rest) = ((cents / 100).to_string(), cents % 100);
    let grouped: Vec<&str> = whole.as_bytes().rchunks(3).rev().map(|digits| std::str::from_utf8(digits).unwrap_or_default()).collect();
    let sign = if value < 0.0 && !small { "−" } else { "" };
    let said = match language {
        Language::French => format!("{sign}{},{rest:02}\u{a0}$", grouped.join("\u{202f}")),
        Language::English => format!("{sign}${}.{rest:02}", grouped.join(",")),
    };
    if small { format!("< {said}") } else { said }
}

fn part_of(value: f64, language: Language) -> String {
    match language {
        Language::French => format!("{}\u{a0}%", value.round()),
        Language::English => format!("{}%", value.round()),
    }
}

/// « Mon 23:00 »; a week away or more, its day.
fn weekday(at: DateTime<Utc>, now: DateTime<Utc>, language: Language) -> String {
    let there = at.with_timezone(&Local);
    let days = there.date_naive().signed_duration_since(now.with_timezone(&Local).date_naive()).num_days();
    let day = match days {
        0 => String::new(),
        1..=6 => format!("{} ", language.weekdays().split(' ').nth(there.weekday().num_days_from_monday() as usize).unwrap_or_default()),
        _ => format!("{} ", there.format("%d/%m")),
    };
    format!("{day}{}", there.format("%H:%M"))
}

fn window_name(window: &str, language: Language) -> String {
    match window {
        "five_hour" => language.five_hours().into(),
        "weekly" => language.week().into(),
        "monthly" => language.month().into(),
        family => {
            let name = family.trim_start_matches("weekly_");
            name.chars().take(1).flat_map(char::to_uppercase).chain(name.chars().skip(1)).collect()
        }
    }
}

fn calls(count: u64, language: Language) -> String {
    if count == 1 { language.one_call().into() } else { fill(language.calls(), count) }
}

fn meter(window: &Window, language: Language) -> Meter {
    let tone = if window.used_percent >= 100.0 { Tone::Bad } else { Tone::Quiet };
    Meter { name: window_name(&window.window, language), part: (window.used_percent / 100.0) as f32, words: part_of(window.used_percent, language), tone }
}

/// The same with when it starts again.
fn whole_meter(window: &Window, on: &On<Billing>) -> Meter {
    let meter = meter(window, on.language);
    let again = window.resets_at.filter(|at| *at > on.now).map(|at| fill(on.language.resets(), weekday(at, on.now, on.language)));
    Meter { words: [Some(meter.words.clone()), again].into_iter().flatten().collect::<Vec<_>>().join(" · "), ..meter }
}

fn why_words(why: Why, language: Language) -> Option<&'static str> {
    Some(match why {
        Why::KeyRefused => language.here_key_refused(),
        Why::AccessRefused => language.access_refused(),
        Why::PlanNeeded => language.plan_needed(),
        Why::NoModel => language.no_model(),
        Why::LimitReached => language.limit_reached(),
        Why::TheirService => language.their_service(),
        Why::Unsaid => return None,
    })
}

/// The one state, in words. `vendor`: its short name.
fn state(stands: &Stands, vendor: &str, on: &On<Billing>) -> Word {
    let language = on.language;
    let (tone, words) = match stands {
        Stands::Reading => (Tone::Quiet, language.here_reading().to_owned()),
        Stands::Ready => (Tone::Good, language.ready().into()),
        Stands::Works(Some(seconds), _) => {
            let seconds = format!("{seconds:.1} s");
            (Tone::Good, fill(language.works(), if language == Language::French { seconds.replace('.', ",") } else { seconds }))
        }
        Stands::Works(None, at) => (Tone::Good, at.map_or_else(|| language.ready().to_owned(), |at| fill(language.works(), ago(at, on.now, language)))),
        Stands::Trying => (Tone::Quiet, language.trying().into()),
        Stands::NotConnected => (Tone::Asks, language.here_not_connected().into()),
        Stands::LoginRefused => (Tone::Bad, fill(language.refused_by(), vendor)),
        Stands::Limit(window, until) => {
            let said = window.as_ref().map_or_else(|| language.limit().to_owned(), |window| fill(language.limit_of(), window_name(window, language)));
            let until = until.filter(|at| *at > on.now).map(|at| fill(language.until(), weekday(at, on.now, language)));
            let own = window.as_ref().is_none_or(|window| ACCOUNT_WINDOWS.contains(&window.as_str()));
            (if own { Tone::Bad } else { Tone::Asks }, [Some(said), until].into_iter().flatten().collect::<Vec<_>>().join(" · "))
        }
        Stands::Held => (Tone::Asks, language.held().into()),
        Stands::Aside => (Tone::Asks, language.aside().into()),
        Stands::PcsOff(pcs) => (Tone::Asks, fill(language.pc_offline(), pcs.join(", "))),
        Stands::ProgramOff => (Tone::Asks, fill(language.disabled(), vendor)),
        Stands::OnNoPc => (Tone::Asks, language.on_no_pc().into()),
        Stands::PcOutdated(pc) => (Tone::Asks, fill(language.to_update(), pc)),
        Stands::PaidOff => (Tone::Asks, language.paid_off().into()),
        Stands::Refused(why) => (Tone::Bad, [Some(fill(language.refused_by(), vendor)), why_words(*why, language).map(str::to_owned)].into_iter().flatten().collect::<Vec<_>>().join(" · ")),
        Stands::NoAnswer => (Tone::Bad, language.unanswered().into()),
    };
    Word::framed(tone, words)
}

// ---- what a press does ----------------------------------------------------------------------------------------------

fn shown(key: &str) -> Act<Billing> {
    Act::go(format!("{SUBSCRIPTIONS}?show={}", encode(key)))
}

fn close() -> Act<Billing> {
    Act::go(SUBSCRIPTIONS)
}

/// One tiny call through it: its answer is its state from then on.
fn attempt(key: &str, parts: Vec<String>, body: Value) -> Act<Billing> {
    Act::send(format!("try|{key}"), move |errand: Errand<Billing>| done(errand.reads.write::<Tried>(&parts.iter().map(String::as_str).collect::<Vec<_>>(), Body::Json(body.clone()))))
}

/// The server's word on a sign-in: what the vendor's page asks him, or why there is none.
fn started(errand: &Errand<Billing>, signing: Signing) -> Pending<Result<After<Billing>, Error>> {
    let body = signing.subscription.as_ref().map_or_else(|| json!({}), |id| json!({ "subscription_id": id }));
    let asked = errand.reads.write::<SignIn>(&["held-logins", &signing.provider, "start"], Body::Json(body));
    Box::pin(async move {
        let flow = asked.await?;
        let asks = flow.user_code.is_some();
        Ok(After::put(move |data: &mut Billing| data.signing = Some(Signing { flow, asks, ..signing })).clears(&[CODE]))
    })
}

/// To its vendor's account, signed in here where the server can, else on the platform's page.
fn connects(data: &Billing, provider: &str, email: &str, subscription: Option<&str>) -> Act<Billing> {
    if !data.vendor(provider).is_some_and(Vendor::online) {
        return Act::web(format!("{SUBSCRIPTIONS}?add={}", encode(provider)));
    }
    let signing = Signing { provider: provider.to_owned(), name: data.program(provider).name, email: email.to_owned(), subscription: subscription.map(str::to_owned), flow: SignIn::default(), asks: false };
    Act::send(format!("connect|{provider}|{email}"), move |errand| started(&errand, signing.clone()))
}

fn program_on(provider: &str) -> Act<Billing> {
    let provider = provider.to_owned();
    Act::send(format!("program|{provider}"), move |errand: Errand<Billing>| done(errand.reads.write::<Value>(&["agent-programs", &provider], Body::Put(json!({ "active": true })))))
}

/// One vendor's paid use, on or off.
fn paid_use(data: &Billing, provider: &str, enabled: bool) -> Act<Billing> {
    let (provider, sessions) = (provider.to_owned(), data.sessions().unwrap_or_default());
    Act::send(format!("paid|{provider}"), move |errand: Errand<Billing>| {
        let at = format!("{}?sessions={}", errand.reads.under(&["billing", "paid-use", "providers", &provider]), encode(&sessions));
        let asked = errand.reads.ask(Plain::<PaidUse>::write(at, Body::Put(json!({ "enabled": enabled, "monthly_cap_usd": null }))));
        Box::pin(async move { asked.await.map(|paid| After::put(move |data: &mut Billing| data.paid = Some(paid))) })
    })
}

fn removes(key: &str, name: &str, parts: Vec<String>, language: Language) -> Act<Billing> {
    let question = Question { title: fill(language.delete_ask(), name), words: vec![language.delete_means().into()], yes: language.delete_yes().into(), no: language.cancel().into(), danger: true };
    Act::ask(format!("delete|{key}"), question, move |errand: Errand<Billing>| {
        let gone = errand.reads.write::<Done>(&parts.iter().map(String::as_str).collect::<Vec<_>>(), Body::Delete);
        Box::pin(async move { gone.await.map(|_| After::act(close())) })
    })
}

fn owned(parts: &[&str]) -> Vec<String> {
    parts.iter().map(|part| (*part).to_owned()).collect()
}

// ---- his accounts and keys ------------------------------------------------------------------------------------------

/// An account or a key as its row and its card read it.
struct One {
    key: String,
    provider: String,
    vendor: String,
    title: String,
    kind: String,
    stands: Stands,
    in_use: bool,
    usage: Vec<Window>,
    unread: Option<String>,
    sent: Option<Sent>,
    tried: Option<Tried>,
    keys: Vec<Key<Billing>>,
    pcs: Vec<String>,
    /// An account signed in to, no key.
    signed: bool,
    /// What its card alone holds.
    more: Vec<Item<Billing>>,
    removes: Vec<Key<Billing>>,
}

fn trying(on: &On<Billing>, key: &str, stands: Stands) -> Stands {
    if on.going(&format!("try|{key}")) { Stands::Trying } else { stands }
}

fn account(on: &On<Billing>, card: &Card, cards: &[Card]) -> One {
    let (data, language) = (on.data, on.language);
    let program = data.program(&card.provider);
    let online = data.vendor(&card.provider).is_some_and(Vendor::online);
    let stands = trying(on, &card.key, billing::stands(card, cards, data.policy.as_ref(), &data.programs.programs_off, online, on.now));
    let title = if card.email.is_empty() { program.name.clone() } else { card.email.clone() };
    let kept = data.vendor(&card.provider).is_some_and(Vendor::kept);
    let again = card.refused() && kept;
    let connect = || Key::new(language.connect(), connects(data, &card.provider, &card.email, card.again())).icon(IconName::KeyRound);
    let mut keys = Vec::new();
    match stands.fix() {
        Some(Fix::Connect) if kept => keys.push(connect()),
        Some(Fix::TurnOn) => keys.push(Key::new(language.turn_on(), program_on(&card.provider)).icon(IconName::Zap)),
        Some(Fix::Update) => keys.extend(card.lead().and_then(|lead| lead.tried.as_ref()).and_then(|tried| tried.fix_machine_id.as_ref().or(tried.machine_id.as_ref())).map(|pc| Key::new(language.update(), Act::go(page_of_pc(pc))).icon(IconName::RefreshCw))),
        _ if again => keys.push(connect()),
        _ => {}
    }
    let mut more = Vec::new();
    if stands == Stands::Aside {
        more.push(Item::Words(Word::of(Tone::Asks, fill(language.aside_means(), &program.short))));
    }
    let mut removing = Vec::new();
    if let Some(lead) = card.lead() {
        if stands != Stands::NotConnected || !online {
            keys.push(Key::new(language.try_it(), attempt(&card.key, owned(&["subscriptions", &lead.id, "try"]), json!({ "machine_id": null }))).off(stands == Stands::Trying));
        }
        let hours = card.usage().iter().any(|one| one.window == "five_hour");
        for (window, label, at) in [("five_hour_percent", language.hold_hours(), lead.limits.five_hour_percent), ("weekly_percent", language.hold_week(), lead.limits.weekly_percent)].into_iter().skip(usize::from(!hours)) {
            more.extend(stop(on, lead, window, label, at));
        }
        removing.extend(card.held.get(1).map(|twin| Key::new(language.delete_twin(), removes(&twin.id, &title, owned(&["subscriptions", &twin.id]), language)).icon(IconName::Trash).danger()));
        removing.push(Key::new(language.delete(), removes(&card.key, &title, owned(&["subscriptions", &lead.id]), language)).icon(IconName::Trash).danger());
    }
    let account = card.account.clone().unwrap_or_default();
    let pcs = card.held.iter().flat_map(|held| &held.pcs).filter(|pc| pc.signed_in).map(|pc| pc.pc.clone()).collect::<std::collections::BTreeSet<_>>().into_iter().collect();
    let in_use = card.connected() && stands.runs();
    One { key: card.key.clone(), provider: card.provider.clone(), vendor: program.short, title, kind: format!("{} · {}", program.name, language.subscription()), stands, in_use, usage: account.usage, unread: account.usage_unread, sent: account.sent, tried: card.lead().and_then(|lead| lead.tried.clone()), keys, pcs, signed: true, more, removes: removing }
}

/// Where he stops an account himself: its field, and the key that keeps it once it differs.
fn stop(on: &On<Billing>, lead: &Subscription, window: &'static str, label: &str, at: Option<f64>) -> Vec<Item<Billing>> {
    let (language, name) = (on.language, format!("{window}|{}", lead.id));
    let first = at.map(|at| at.to_string()).unwrap_or_default();
    let typed = on.fields.get(&name).map_or(first.as_str(), String::as_str);
    let wanted = billing::stop(typed);
    let keep = match wanted {
        Some(next) if next != at => {
            let (id, mut limits) = (lead.id.clone(), lead.limits.clone());
            if window == "weekly_percent" { limits.weekly_percent = next } else { limits.five_hour_percent = next }
            Act::send(format!("stop|{name}"), move |errand: Errand<Billing>| done(errand.reads.write::<Value>(&["subscriptions", &id], Body::Patch(json!({ "limits": limits })))))
        }
        _ => Act::Rest,
    };
    let field = Field { first: first.clone(), wide: 160.0, problem: if wanted.is_none() { language.percent_wrong().into() } else { String::new() }, enter: keep.clone(), ..Field::new(name, label, language.no_stop()) };
    let key = matches!(keep, Act::Send(_)).then(|| Item::Keys(vec![Key::new(language.save(), keep)]));
    std::iter::once(Item::Field(field)).chain(key).collect()
}

fn key_of(on: &On<Billing>, login: &Login, key: &HeldKey, agents: bool) -> One {
    let (data, language) = (on.data, on.language);
    let (vendor, id) = (&login.provider, &key.connection.id);
    let paid_off = data.paid.as_ref().map(|paid| paid.off(&vendor.id));
    let stands = trying(on, id, key.stands(paid_off));
    let reading = key.reading.clone().unwrap_or_default();
    let title = reading.account.clone().unwrap_or_else(|| if key.connection.name.is_empty() { vendor.label.clone() } else { key.connection.name.clone() });
    let kind = if reading.kind == "subscription" { [language.subscription(), reading.plan.as_deref().unwrap_or_default()].join(" ").trim().to_owned() } else { language.api_key().to_owned() };
    let mut keys = Vec::new();
    match stands {
        Stands::PaidOff => keys.push(Key::new(language.turn_on(), paid_use(data, &vendor.id, true)).icon(IconName::Zap)),
        Stands::Reading => {}
        _ => keys.push(Key::new(language.try_it(), attempt(id, owned(&["providers", "keys", id, "try"]), json!({}))).off(stands == Stands::Trying)),
    }
    let more = (!key.agent_models.is_empty()).then(|| Item::Words(Word::quiet(fill(language.models(), key.agent_models.len())))).into_iter().collect();
    let removes = vec![Key::new(language.delete(), removes(id, &title, owned(&["providers", &vendor.id, "keys", id]), language)).icon(IconName::Trash).danger()];
    let in_use = agents && stands.runs();
    let unread = reading.usage_unread.filter(|why| why != "not_given");
    One { key: id.clone(), provider: vendor.id.clone(), vendor: vendor.label.clone(), title, kind: format!("{} · {kind}", vendor.label), stands, in_use, usage: reading.usage, unread, sent: Some(key.sent.clone()), tried: key.tried.clone(), keys, pcs: Vec::new(), signed: false, more, removes }
}

/// Its row: how much of it is used, its one state, the one key that helps.
fn row(on: &On<Billing>, one: &One) -> Line<Billing> {
    let language = on.language;
    let top = billing::fullest(&one.usage, false, on.now);
    let mut words = vec![Word::quiet(one.kind.clone())];
    words.extend(billing::fullest(&one.usage, true, on.now).map(|pool| Word::framed(if pool.used_percent >= 100.0 { Tone::Bad } else { Tone::Quiet }, format!("{} {}", window_name(&pool.window, language), part_of(pool.used_percent, language)))));
    words.extend(one.sent.as_ref().filter(|_| top.is_none()).map(|sent| Word::quiet(format!("· {}", calls(sent.own.calls, language)))));
    Line { face: Face::Service(one.provider.clone(), one.vendor.clone()), title: one.title.clone(), words, meters: top.map(|top| meter(top, language)).into_iter().collect(), aside: vec![state(&one.stands, &one.vendor, on)], keys: one.keys.clone(), act: shown(&one.key), ..Line::default() }
}

/// All there is to know of it, over the page.
fn card(on: &On<Billing>, one: One) -> Over<Billing> {
    let language = on.language;
    let mut items = vec![Item::Words(Word::quiet(one.kind)), Item::Words(state(&one.stands, &one.vendor, on))];
    if one.in_use {
        items.push(Item::Words(Word::of(Tone::Good, language.agents_run())));
    }
    if !one.pcs.is_empty() {
        items.push(Item::Words(Word::quiet(fill(language.on_pcs(), one.pcs.join(", ")))));
    }
    if let Some(tried) = one.tried.filter(|tried| tried.outcome != "running") {
        let turn = tried.outcome == "works" && tried.seconds.is_none();
        let when = tried.at.map(|at| fill(if turn { language.last_turn() } else { language.tried() }, ago(at, on.now, language)));
        let said = [when, tried.model, Some(tried.pc), Some(tried.detail)].into_iter().flatten().filter(|said| !said.is_empty()).collect::<Vec<_>>();
        items.push(Item::Words(Word::quiet(said.join(" · "))));
    }
    let windows: Vec<Item<Billing>> = one.usage.iter().filter(|window| window.counts(on.now)).map(|window| Item::Meter(whole_meter(window, on))).collect();
    if windows.is_empty() && !matches!(one.stands, Stands::NotConnected | Stands::Reading) {
        let why = match one.unread.as_deref() {
            Some("refused") => Some(Word::of(Tone::Bad, fill(language.refuses(), &one.vendor))),
            Some("unanswered") => Some(Word::quiet(fill(language.here_no_answer(), &one.vendor))),
            _ => one.signed.then(|| Word::quiet(fill(language.no_usage(), &one.vendor))),
        };
        items.extend(why.map(Item::Words));
    }
    items.extend(windows);
    if let Some(sent) = one.sent {
        items.push(Item::Words(Word::quiet(calls(sent.own.calls, language))));
        items.extend(sent.used_by.into_iter().map(|by| Item::Line(Line { title: by.agent.unwrap_or_else(|| language.his_own().into()), aside: vec![Word::quiet(calls(by.count.calls, language))], ..Line::default() })));
    }
    items.extend(one.more);
    Over { title: one.title, items, keys: one.removes.into_iter().chain(one.keys).collect(), close: close(), waits: false }
}

/// When his runs go on to another account by themselves: a field for each period his accounts are counted over.
fn rule(on: &On<Billing>, cards: &[Card]) -> Option<Part<Billing>> {
    let (language, policy) = (on.language, on.data.policy.as_ref()?);
    let counted = |window: &str| cards.iter().flat_map(Card::usage).any(|one| one.window == window && one.counts(on.now));
    let mut windows: Vec<(&str, &str)> = [("weekly", language.rule_week()), ("monthly", language.rule_month())].into_iter().filter(|(window, _)| counted(window)).collect();
    if windows.is_empty() {
        windows.push(("weekly", language.rule_week()));
    }
    let (mut items, mut next, mut wrong) = (Vec::new(), policy.clone(), false);
    for (window, _) in &windows {
        let typed = on.fields.get(&format!("rule|{window}"));
        match typed.map(|typed| billing::percent(typed)) {
            Some(Some(at)) if policy.of(window) != Some(at) => next = next.with(window, at),
            Some(None) => wrong = true,
            _ => {}
        }
    }
    let changed = next != *policy && !wrong;
    let keep = if changed { Act::send("rule", move |errand: Errand<Billing>| done(errand.reads.write::<Policy>(&["subscriptions", "policy"], Body::Put(json!(next))))) } else { Act::Rest };
    for (window, label) in windows {
        let name = format!("rule|{window}");
        let bad = on.fields.get(&name).is_some_and(|typed| billing::percent(typed).is_none());
        items.push(Item::Field(Field { first: policy.of(window).unwrap_or_default().to_string(), wide: 160.0, problem: if bad { language.percent_wrong().into() } else { String::new() }, enter: keep.clone(), ..Field::new(name, label, "95") }));
    }
    if changed {
        items.push(Item::Keys(vec![Key::new(language.save(), keep)]));
    }
    Some(Part { title: language.rule().into(), about: language.rule_about().into(), items, ..Part::default() })
}

fn families(on: &On<Billing>) -> Option<Part<Billing>> {
    let language = on.language;
    let items: Vec<Item<Billing>> = on
        .data
        .pools
        .pools
        .iter()
        .map(|pool| {
            let out = pool.state == "out";
            let used = if out { language.limit_reached().to_owned() } else { fill(language.of_the_week(), part_of(pool.used_percent, language)) };
            let whose = (!out && pool.accounts_open + pool.accounts_out > 1).then(|| language.least_used().to_owned());
            let again = pool.resets_at.filter(|at| *at > on.now).map(|at| fill(language.resets(), weekday(at, on.now, language)));
            let words = [Some(used), whose, again].into_iter().flatten().collect::<Vec<_>>().join(" · ");
            Item::Meter(Meter { name: window_name(&pool.pool, language), part: if out { 1.0 } else { (pool.used_percent / 100.0) as f32 }, words, tone: if out { Tone::Bad } else { Tone::Quiet } })
        })
        .collect();
    (!items.is_empty()).then(|| Part { title: language.families().into(), items, ..Part::default() })
}

/// What he can join: a vendor's account signed in here, or its key.
fn adding(on: &On<Billing>, chosen: &str) -> Over<Billing> {
    let (data, language) = (on.data, on.language);
    let sought = on.field(FIND);
    let mut items = vec![Item::Field(Field { writing: Writing::Search, ..Field::new(FIND, "", language.find()) })];
    for login in data.logins.iter().flatten() {
        let vendor = &login.provider;
        let account = vendor.program.as_ref().filter(|_| vendor.kept());
        let named = account.map(|program| program.name.as_str()).unwrap_or_default();
        if (account.is_none() && vendor.api.is_none()) || !finds(sought, &[&vendor.label, &vendor.id, named, vendor.plans.as_deref().unwrap_or_default()]) {
            continue;
        }
        let lit = vendor.id == chosen || account.is_some_and(|program| program.provider == chosen);
        let under = if lit { joins(on, vendor, account) } else { Vec::new() };
        let kinds = [account.map(|_| language.subscription()), vendor.api.as_ref().map(|_| language.api_key())].into_iter().flatten().collect::<Vec<_>>().join(" · ");
        items.push(Item::Line(Line { face: Face::Service(vendor.id.clone(), vendor.label.clone()), title: vendor.label.clone(), words: vec![Word::quiet(kinds)], act: if lit { Act::Rest } else { Act::go(format!("{SUBSCRIPTIONS}?add={}", encode(&vendor.id))) }, lit, under, ..Line::default() }));
    }
    Over { title: language.add().into(), items, close: close(), waits: data.logins.is_none(), ..Over::default() }
}

fn joins(on: &On<Billing>, vendor: &Vendor, account: Option<&AgentProgram>) -> Vec<Item<Billing>> {
    let (data, language) = (on.data, on.language);
    let by_key = vendor.api.is_some() && (account.is_none() || data.by_key);
    let mut items = Vec::new();
    if account.is_some() && vendor.api.is_some() {
        let way = |words: &str, key: bool| Key::new(words, Act::set(move |data: &mut Billing| data.by_key = key)).lit(by_key == key);
        items.push(Item::Choice(String::new(), vec![way(language.by_account(), false), way(language.by_key(), true)]));
    }
    match (&vendor.api, account) {
        (Some(api), _) if by_key => {
            // Each vendor's own field: a key written for one is never sent to another.
            let (id, name, label) = (vendor.id.clone(), format!("{SECRET}|{}", vendor.id), &vendor.label);
            let (secret, field) = (on.field(&name), name.clone());
            let going = on.going("key");
            let send = if secret.is_empty() || going {
                Act::Rest
            } else {
                Act::send("key", move |errand: Errand<Billing>| {
                    let kept = errand.reads.write::<Value>(&["providers", &id, "keys"], Body::Json(json!({ "secret": errand.field(&name) })));
                    let name = name.clone();
                    Box::pin(async move { kept.await.map(|_| After::act(close()).clears(&[&name, FIND])) })
                })
            };
            let hint = vendor.plans.as_deref().filter(|_| api.plan).map(|plans| fill(language.key_plan(), plans));
            items.extend(hint.map(|hint| Item::Words(Word::quiet(hint))));
            items.push(Item::Field(Field { writing: Writing::Secret, enter: send.clone(), ..Field::new(field, fill(language.key_of(), label), "") }));
            items.push(Item::Words(Word::quiet(fill(language.key_checked(), label))));
            let mut keys = vec![Key::new(if going { language.checking() } else { language.add_key() }, send).strong().off(secret.is_empty())];
            keys.extend((!api.console.is_empty()).then(|| Key::new(language.make_key(), Act::Out(api.console.clone())).icon(IconName::ExternalLink)));
            items.push(Item::Keys(keys));
        }
        (_, Some(program)) => items.push(Item::Keys(vec![Key::new(fill(language.connect_it(), &program.name), connects(data, &program.provider, "", None)).strong().icon(IconName::KeyRound)])),
        _ => {}
    }
    items
}

/// The sign-in he started: what its vendor's page asks, then the server's word.
fn signing(on: &On<Billing>, signing: &Signing) -> Over<Billing> {
    let (language, flow) = (on.language, &signing.flow);
    let mut items = Vec::new();
    match (flow.state.as_str(), &flow.code_page, &flow.user_code, &flow.authorize_url) {
        ("failed", ..) => {
            let again = Signing { flow: SignIn::default(), asks: false, ..signing.clone() };
            items.push(Item::Words(Word::of(Tone::Bad, flow.reason.clone().unwrap_or_else(|| language.sign_in_failed().into()))));
            items.push(Item::Keys(vec![Key::new(language.retry(), Act::send("sign-in", move |errand| started(&errand, again.clone()))).icon(IconName::RefreshCw)]));
        }
        ("waiting", Some(page), Some(code), _) => {
            items.push(Item::Words(Word::quiet(fill(language.enter_code(), &signing.name))));
            items.push(Item::Code(code.clone(), String::new()));
            items.push(Item::Keys(vec![Key::new(language.open_page(), Act::Out(page.clone())).icon(IconName::ExternalLink), Key::new(language.copy_code(), Act::Copy(code.clone())).icon(IconName::Copy)]));
            items.push(Item::Words(Word::quiet(fill(language.waiting_code(), &signing.name))));
        }
        ("waiting", _, _, Some(link)) if !signing.asks => {
            let id = flow.flow_id.clone();
            let send = if on.field(CODE).is_empty() {
                Act::Rest
            } else {
                Act::send("code", move |errand: Errand<Billing>| {
                    let sent = errand.reads.write::<SignIn>(&["held-logins", "flows", &id, "code"], Body::Json(json!({ "code": errand.field(CODE) })));
                    Box::pin(async move { sent.await.map(|flow| After::put(move |data: &mut Billing| if let Some(signing) = &mut data.signing { (signing.flow, signing.asks) = (flow, true) }).clears(&[CODE])) })
                })
            };
            let said = if signing.email.is_empty() { fill(language.open_link(), &signing.name) } else { fill(language.open_link_as(), &signing.email) };
            items.push(Item::Words(Word::quiet(said)));
            // Copied, never opened by itself: the account open in this browser is not always the one he wants.
            items.push(Item::Keys(vec![Key::new(language.copy_link(), Act::Copy(link.clone())).icon(IconName::Copy)]));
            items.push(Item::Field(Field { enter: send.clone(), ..Field::new(CODE, language.code(), "") }));
            items.push(Item::Keys(vec![Key::new(language.send(), send).strong().off(on.field(CODE).is_empty())]));
        }
        _ => items.push(Item::Words(Word::quiet(language.checking()))),
    }
    Over { title: fill(language.connect_it(), &signing.name), items, close: Act::set(|data: &mut Billing| data.signing = None), ..Over::default() }
}

fn accounts_page(on: &On<Billing>, page: &mut Page<Billing>) {
    let (data, language) = (on.data, on.language);
    page.keys.push(Key::new(language.add(), Act::go(format!("{SUBSCRIPTIONS}?add="))).icon(IconName::Plus).strong());
    let cards = data.cards();
    let agents = billing::agent_keys(data.logins.as_deref().unwrap_or_default());
    // A program signed in by key is its key's row.
    let by_key = |card: &&Card| data.program(&card.provider).sign_in.flow == "api_key" && card.lead().is_some();
    let mut all: Vec<One> = cards.iter().filter(|card| !by_key(card)).map(|card| account(on, card, &cards)).collect();
    all.extend(data.logins.iter().flatten().flat_map(|login| login.keys.iter().map(|key| key_of(on, login, key, agents.contains(&key.connection.id)))));
    let waits = data.subscriptions.is_none() && data.logins.is_none() && !on.errors.contains_key("subscriptions");
    let items = all.iter().map(|one| Item::Line(row(on, one))).collect();
    let hint = if all.is_empty() && data.subscriptions.is_some() && data.logins.is_some() { language.none() } else { "" };
    page.over = match (&data.signing, on.said("add"), on.said("show")) {
        (Some(started), ..) => Some(signing(on, started)),
        (_, Some(chosen), _) => Some(adding(on, &chosen)),
        (_, _, Some(key)) => all.iter().position(|one| one.key == key).map(|at| card(on, all.swap_remove(at))),
        _ => None,
    };
    page.parts.push(Part { icon: Some(IconName::Bot), title: language.here_yours().into(), hint: hint.into(), items, waits, ..Part::default() });
    page.parts.extend(rule(on, &cards));
    page.parts.extend(families(on));
}

/// Each key a model runs on, on its own: pressed, it opens among his subscriptions, the one place a key is added or removed.
fn models_page(on: &On<Billing>) -> Page<Billing> {
    let (data, language) = (on.data, on.language);
    let mut page = Page { face: Face::Icon(IconName::Cpu), title: language.model_keys().into(), note: vec![Word::quiet(language.model_keys_mean())], above: vec![Key::new(language.organisation(), Act::go(super::organisation::COMPANY))], ..Page::default() };
    page.keys.push(Key::new(language.add_model_key(), Act::go(format!("{SUBSCRIPTIONS}?add="))).icon(IconName::Plus).strong());
    let mut keys: Vec<One> = data.logins.iter().flatten().flat_map(|login| login.keys.iter().map(|key| key_of(on, login, key, false))).collect();
    keys.sort_by_key(|one| galaius_ui_core::words::plain(&one.title));
    let items: Vec<_> = keys.iter().map(|one| Item::Line(row(on, one))).collect();
    let hint = if items.is_empty() && data.logins.is_some() { language.no_model_key() } else { "" };
    page.parts.push(Part { hint: hint.into(), items, waits: data.logins.is_none() && !on.errors.keys().any(|key| key.starts_with("providers")), ..Part::default() });
    page.parts.push(Part { items: vec![Item::Keys(vec![Key::new(language.credits(), Act::go(CREDITS)).icon(IconName::Wallet), Key::new(language.see_pcs(), Act::go(super::pcs::PCS)).icon(IconName::Monitor)])], shape: Shape::Plain, ..Part::default() });
    page
}

// ---- the month's money ------------------------------------------------------------------------------------------------

fn this_month(on: &On<Billing>, month: &Month) -> Part<Billing> {
    let language = on.language;
    let part = if month.cap_usd > 0.0 { (month.spent_usd / month.cap_usd) as f32 } else { 0.0 };
    let mut items = vec![Item::Meter(Meter { name: usd(month.spent_usd, language), part, words: fill(language.spent_of(), usd(month.cap_usd, language)), tone: if part >= 1.0 { Tone::Bad } else { Tone::Quiet } })];
    if on.data.covered.equivalent_cost_usd > 0.0 {
        items.push(Item::Words(Word::quiet(fill(language.covered(), usd(on.data.covered.equivalent_cost_usd, language)))));
    }
    items.push(Item::Head(language.by_day().into()));
    if month.days.is_empty() {
        items.push(Item::Words(Word::quiet(language.nothing_paid())));
    }
    for day in &month.days {
        items.push(Item::Head(format!("{} · {}", day.day.format(if language == Language::French { "%d/%m" } else { "%b %-d" }), usd(day.amount_usd, language))));
        items.extend(day.rows.iter().map(|row| {
            let what = if language == Language::French && !row.what_fr.is_empty() { &row.what_fr } else { &row.what };
            let project = row.project.clone().unwrap_or_else(|| language.here_no_project().into());
            let act = row.link.clone().map_or(Act::Rest, Act::go);
            Item::Line(Line { title: what.clone(), words: vec![Word::quiet(format!("{} · {project}", row.at.with_timezone(&Local).format("%H:%M")))], aside: vec![Word::quiet(usd(row.amount_usd(), language))], act, ..Line::default() })
        }));
    }
    if month.unpriced > 0 {
        items.push(Item::Words(Word::quiet(fill(language.unpriced(), month.unpriced))));
    }
    Part { icon: Some(IconName::Wallet), title: language.this_month().into(), items, ..Part::default() }
}

fn vendor_paid(on: &On<Billing>, paid: &PaidUse, charge: &Charge) -> Line<Billing> {
    let (data, language) = (on.data, on.language);
    let label = data.logins.iter().flatten().map(|login| &login.provider).find(|vendor| vendor.id == charge.provider).map_or_else(|| window_name(&charge.provider.replace('_', " "), language), |vendor| vendor.label.clone());
    let kind = match charge.charge.as_str() {
        "subscription" => language.by_plan(),
        "local" => language.at_home(),
        _ => language.by_use(),
    };
    // Beside an account that covers it, only a key of his is paid per use.
    let has_key = data.logins.iter().flatten().any(|login| login.provider.id == charge.provider && !login.keys.is_empty());
    let metered = charge.charge == "metered_api" || (has_key && paid.metered(&charge.provider));
    let on_now = paid.on(&charge.provider);
    let mut words = vec![Word::quiet(kind)];
    words.extend(charge.spent_usd.filter(|_| metered).map(|spent| Word::quiet(format!("· {}", fill(language.spent(), usd(spent, language))))));
    let keys = if metered { vec![Key::switch(language.paid_use(), on_now, paid_use(data, &charge.provider, !on_now))] } else { Vec::new() };
    let aside = if metered { Vec::new() } else { vec![Word::quiet(language.nothing_to_switch())] };
    Line { face: Face::Service(charge.provider.clone(), label.clone()), title: label, words, aside, keys, ..Line::default() }
}

/// The one limit of the month, and the vendors it holds.
fn limit(on: &On<Billing>, paid: &PaidUse) -> Part<Billing> {
    let language = on.language;
    let set = paid.policy.monthly_cap_usd;
    let first = set.map(|cap| cap.to_string()).unwrap_or_default();
    let typed = on.fields.get(CAP).map_or(first.as_str(), |typed| typed.trim());
    let wanted = if typed.is_empty() { Some(None) } else { typed.replace(',', ".").parse::<f64>().ok().filter(|cap| cap.is_finite() && *cap >= 0.0).map(Some) };
    let keep = match wanted {
        Some(cap) if cap != set => {
            let sessions = on.data.sessions().unwrap_or_default();
            Act::send("cap", move |errand: Errand<Billing>| {
                let at = format!("{}?sessions={}", errand.reads.under(&["billing", "paid-use", "cap"]), encode(&sessions));
                done(errand.reads.ask(Plain::<PaidUse>::write(at, Body::Put(json!({ "monthly_cap_usd": cap })))))
            })
        }
        _ => Act::Rest,
    };
    let mut items = vec![
        Item::Field(Field { first: first.clone(), wide: 240.0, problem: if wanted.is_none() { language.cap_wrong().into() } else { String::new() }, enter: keep.clone(), ..Field::new(CAP, language.cap_field(), "") }),
        Item::Words(Word::quiet(fill(language.cap_empty(), usd(paid.spend.cap_usd, language)))),
    ];
    if matches!(keep, Act::Send(_)) {
        items.push(Item::Keys(vec![Key::new(language.cap_save(), keep)]));
    }
    if !paid.providers.is_empty() {
        items.push(Item::Words(Word::quiet(language.keys_count())));
        items.extend(paid.providers.iter().map(|charge| Item::Line(vendor_paid(on, paid, charge))));
    }
    Part { title: language.cap().into(), about: language.cap_about().into(), items, ..Part::default() }
}

fn money_page(on: &On<Billing>, page: &mut Page<Billing>) {
    let (data, language) = (on.data, on.language);
    if on.errors.get("month").or(on.errors.get("purse")).is_some_and(|error| error.status() == Some(403)) {
        page.parts.push(Part { items: vec![Item::Words(Word::quiet(language.not_for_you()))], ..Part::default() });
        return;
    }
    let card = data.terms.payments == "live";
    if let Some(purse) = data.purse.as_ref().filter(|purse| purse.balance_usd_micros < 0) {
        let owed = fill(language.owed(), usd(purse.balance_usd_micros.unsigned_abs() as f64 / 1e6, language));
        let mut items = vec![Item::Words(Word::of(if card { Tone::Bad } else { Tone::Asks }, owed)), Item::Words(Word::quiet(language.owed_why()))];
        items.extend((!card).then(|| Item::Words(Word::quiet(language.card_closed()))));
        page.parts.push(Part { items, ..Part::default() });
    }
    page.parts.push(data.month.as_ref().map_or_else(|| Part { title: language.this_month().into(), waits: !on.errors.contains_key("month"), ..Part::default() }, |month| this_month(on, month)));
    page.parts.extend(data.paid.as_ref().map(|paid| limit(on, paid)));
    // A card is paid on its own secured page, which the platform opens.
    let pays = Key::new(if card { language.add_credits() } else { language.open() }, Act::web(CREDITS)).icon(IconName::ExternalLink);
    let mut items = Vec::new();
    if let Some(purse) = &data.purse {
        let aside = if purse.balance_usd_micros <= 0 { Some(Word::framed(Tone::Quiet, language.empty())) } else { purse.low_balance.then(|| Word::framed(Tone::Asks, language.low())) };
        items.push(Item::Line(Line { title: language.balance().into(), words: vec![Word::quiet(usd(purse.balance_usd_micros.max(0) as f64 / 1e6, language))], aside: aside.into_iter().collect(), keys: vec![pays], ..Line::default() }));
    }
    if data.pricing.monthly_subscription_usd > 0.0 {
        items.push(Item::Line(Line { title: language.here_plan().into(), words: vec![Word::quiet(fill(language.plan_price(), usd(data.pricing.monthly_subscription_usd, language)))], keys: vec![Key::new(language.open(), Act::web(CREDITS)).icon(IconName::ExternalLink)], ..Line::default() }));
        items.push(Item::Line(Line { title: language.api_models().into(), words: vec![Word::quiet(fill(language.price_plus(), (data.pricing.fee_rate * 100.0).round()))], ..Line::default() }));
    }
    page.parts.push(Part { title: language.payment().into(), items, ..Part::default() });
}

impl Place for Billing {
    type Data = Self;

    fn draws(address: &str) -> bool {
        // Back from a card's payment, the platform's own page says how it went.
        ([SUBSCRIPTIONS, MODELS].contains(&page_of(address)) || address == CREDITS) && galaius_ui_core::client::said_of(address, "checkout").is_none()
    }

    fn reads(on: &On<Self>) -> Vec<Read<Self>> {
        let (data, turn) = (on.data, on.data.joined);
        let mut reads = vec![
            Read::of(format!("providers|{turn}"), |reads| reads.get(&["providers"], ""), |data: &mut Self, all| data.logins = Some(all)).every(60),
            Read::of("pcs", |reads| reads.get(&["machines"], ""), |data: &mut Self, all| data.pcs = Some(all)),
            Read::maybe("runtimes", |reads| reads.ask(Plain::read("/agent-runtimes".into())), |data: &mut Self, all| data.runtimes = Some(all)),
        ];
        if let Some(sessions) = data.sessions() {
            reads.push(Read::of(format!("paid|{sessions}"), move |reads| reads.get(&["billing", "paid-use"], &format!("?sessions={}", encode(&sessions))), |data: &mut Self, paid| data.paid = Some(paid)));
        }
        if page_of(on.address) == CREDITS {
            reads.extend([
                Read::of("month", |reads| reads.get(&["billing", "month"], ""), |data: &mut Self, month| data.month = Some(month)).every(60),
                Read::maybe("covered", |reads| { let of = encode(reads.workspace()); reads.ask(Plain::read(format!("/agent-runs/usage?workspace={of}"))) }, |data: &mut Self, covered| data.covered = covered),
                Read::of("purse", |reads| reads.get(&["billing", "wallet"], ""), |data: &mut Self, purse| data.purse = Some(purse)),
                Read::of("terms", |reads| reads.get(&["billing", "terms"], ""), |data: &mut Self, terms| data.terms = terms),
                Read::of("pricing", |reads| reads.get(&["platform-pricing"], ""), |data: &mut Self, pricing| data.pricing = pricing),
            ]);
            return reads;
        }
        if page_of(on.address) == MODELS {
            return reads;
        }
        let asked = data.accounts.iter().flatten().any(|account| account.usage_reading);
        reads.extend([
            Read::of("subscriptions", |reads| reads.get(&["subscriptions"], ""), |data: &mut Self, all| data.subscriptions = Some(all)).every(60),
            // Its vendor being asked now, its figure is moments away.
            Read::of(format!("accounts|{turn}|{asked}"), |reads| reads.get(&["subscriptions", "accounts"], ""), |data: &mut Self, all| data.accounts = Some(all)).every(if asked { 3 } else { 60 }),
            Read::of("policy", |reads| reads.get(&["subscriptions", "policy"], ""), |data: &mut Self, policy| data.policy = Some(policy)),
            Read::maybe("pools", |reads| reads.get(&["subscriptions", "model-limits"], ""), |data: &mut Self, pools| data.pools = pools),
            Read::of("off", |reads| reads.get(&["agent-programs"], ""), |data: &mut Self, all| data.programs = all),
        ]);
        if let Some(flow) = data.signing.as_ref().filter(|signing| signing.asks && signing.flow.state != "failed").map(|signing| signing.flow.flow_id.clone()) {
            let answered = |data: &mut Self, flow: SignIn| {
                if flow.state == "connected" {
                    (data.signing, data.joined) = (None, data.joined + 1);
                } else if let Some(signing) = data.signing.as_mut().filter(|signing| signing.flow.flow_id == flow.flow_id) {
                    signing.flow = SignIn { code_page: flow.code_page.or(signing.flow.code_page.take()), user_code: flow.user_code.or(signing.flow.user_code.take()), ..flow };
                }
            };
            reads.push(Read::of(format!("flow|{flow}"), move |reads| reads.get(&["held-logins", "flows", &flow], ""), answered).every(1));
        }
        reads
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let language = on.language;
        if page_of(on.address) == MODELS {
            return models_page(on);
        }
        let money = page_of(on.address) == CREDITS;
        let tabs = vec![Key::new(language.subscriptions(), Act::go(SUBSCRIPTIONS)).icon(IconName::CreditCard).lit(!money), Key::new(language.credits(), Act::go(CREDITS)).icon(IconName::Wallet).lit(money)];
        let mut page = Page { face: Face::Icon(IconName::Wallet), title: language.billing().into(), note: vec![Word::quiet(language.about())], tabs, ..Page::default() };
        if money { money_page(on, &mut page) } else { accounts_page(on, &mut page) }
        page
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn money_reads_as_money() {
        let said = |value| (usd(value, Language::English), usd(value, Language::French));
        assert_eq!(said(18268.169), ("$18,268.17".into(), "18\u{202f}268,17\u{a0}$".into()));
        assert_eq!(said(0.0), ("$0.00".into(), "0,00\u{a0}$".into()));
        assert_eq!(said(0.0021), ("< $0.01".into(), "< 0,01\u{a0}$".into()), "spent, never nothing");
        assert_eq!(said(-3.5).0, "−$3.50");
    }
}
