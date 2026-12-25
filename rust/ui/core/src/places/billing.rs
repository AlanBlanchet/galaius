//! What his agents run on and what it costs, as the server says it: his accounts at each vendor, his keys, how much of each is
//! used, the month's money. No figure is made here: only which of the server's figures counts now.

use std::collections::{HashMap, HashSet};

use chrono::{DateTime, NaiveDate, Utc};
use serde::{Deserialize, Serialize};
use serde_json::Value;

/// One period a vendor counts an account's use over.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Window {
    pub window: String,
    pub used_percent: f64,
    #[serde(default)]
    pub resets_at: Option<DateTime<Utc>>,
    #[serde(default)]
    pub observed_at: Option<DateTime<Utc>>,
}

/// The account's own periods, in the order they are shown; every other one is a family of models' own.
pub const ACCOUNT_WINDOWS: [&str; 3] = ["five_hour", "weekly", "monthly"];

impl Window {
    /// A family of models' own share: at its end only that family stops, the account goes on.
    pub fn family(&self) -> bool {
        !ACCOUNT_WINDOWS.contains(&self.window.as_str())
    }

    /// Not a reading of a period that ended.
    pub fn counts(&self, now: DateTime<Utc>) -> bool {
        self.resets_at.is_none_or(|at| at > now)
    }
}

/// The fullest of `windows` that counts now, among the account's own or the families'.
pub fn fullest(windows: &[Window], family: bool, now: DateTime<Utc>) -> Option<&Window> {
    windows.iter().filter(|one| one.family() == family && one.counts(now)).max_by(|one, other| one.used_percent.total_cmp(&other.used_percent))
}

/// Where he stops an account himself: written back whole, what this app does not know included.
#[derive(Debug, Clone, Default, PartialEq, Deserialize, Serialize)]
pub struct Limits {
    #[serde(default)]
    pub five_hour_percent: Option<f64>,
    #[serde(default)]
    pub weekly_percent: Option<f64>,
    #[serde(flatten)]
    pub rest: serde_json::Map<String, Value>,
}

impl Limits {
    fn of(&self, window: &str) -> Option<f64> {
        match window {
            "five_hour" => self.five_hour_percent,
            "weekly" => self.weekly_percent,
            _ => None,
        }
    }
}

/// A computer an account is on.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Placed {
    pub machine_id: String,
    pub pc: String,
    pub online: bool,
    pub signed_in: bool,
}

/// What the last call through it answered.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Tried {
    pub outcome: String,
    pub at: Option<DateTime<Utc>>,
    pub seconds: Option<f64>,
    pub machine_id: Option<String>,
    pub pc: String,
    pub resets_at: Option<DateTime<Utc>>,
    pub model: Option<String>,
    pub fix_machine_id: Option<String>,
    pub detail: String,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Subscription {
    pub id: String,
    pub provider: String,
    pub email: String,
    pub position: i64,
    pub created_at: String,
    /// Its sign-in never ended: no account of his.
    pub attempt: bool,
    pub limits: Limits,
    pub capped: Option<Value>,
    pub pcs: Vec<Placed>,
    pub tried: Option<Tried>,
    pub unusable: Option<String>,
    pub unusable_pcs: Vec<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Count {
    pub calls: u64,
    pub cost_usd: f64,
}

/// What one agent sent through a login (None: his own conversations).
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct UsedBy {
    pub agent: Option<String>,
    pub count: Count,
}

/// What went through one login this month.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Sent {
    pub own: Count,
    pub used_by: Vec<UsedBy>,
}

/// One account of his at a vendor, however many of his logins reach it.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Account {
    pub provider: String,
    pub email: String,
    pub subscriptions: Vec<String>,
    /// The computers whose own login it is.
    pub pcs: Vec<String>,
    pub connected: bool,
    pub usage: Vec<Window>,
    /// Why its vendor gave no figure.
    pub usage_unread: Option<String>,
    /// Its vendor is being asked now.
    pub usage_reading: bool,
    /// Its logins its vendor refused.
    pub refused: Vec<String>,
    pub sent: Option<Sent>,
    pub unusable: Option<String>,
    pub unusable_pcs: Vec<String>,
}

fn same(provider: &str, email: &str) -> String {
    format!("{provider}:{}", email.trim().to_lowercase())
}

/// One row of his accounts.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Card {
    pub key: String,
    pub provider: String,
    pub email: String,
    /// His subscriptions signed in as it, in his order: the first is the row's. None: only a computer's own login reaches it.
    pub held: Vec<Subscription>,
    /// What the server says of the account (None: it knows none by that name).
    pub account: Option<Account>,
    /// His accounts were read.
    pub read: bool,
}

impl Card {
    pub fn lead(&self) -> Option<&Subscription> {
        self.held.first()
    }

    pub fn usage(&self) -> &[Window] {
        self.account.as_ref().map_or(&[], |account| &account.usage)
    }

    pub fn connected(&self) -> bool {
        self.account.as_ref().is_some_and(|account| account.connected)
    }

    /// Its vendor refused one of its logins.
    pub fn refused(&self) -> bool {
        self.account.as_ref().is_some_and(|account| account.usage_unread.as_deref() == Some("refused"))
    }

    /// The computers to switch on: every one that could run it is off.
    fn off_pcs(&self) -> &[String] {
        let (unusable, pcs) = match (self.lead(), &self.account) {
            (Some(lead), _) => (&lead.unusable, &lead.unusable_pcs),
            (None, Some(account)) => (&account.unusable, &account.unusable_pcs),
            (None, None) => return &[],
        };
        if unusable.as_deref() == Some("pc_off") { pcs } else { &[] }
    }

    /// The login signed in again: one its vendor refused, else its first.
    pub fn again(&self) -> Option<&str> {
        self.account.as_ref().and_then(|account| account.refused.first()).or(self.lead().map(|held| &held.id)).map(String::as_str)
    }
}

/// His accounts, one row each: by `providers`' order, then his own, the ones only a computer reaches last. `accounts` None: not
/// read yet.
pub fn cards(accounts: Option<&[Account]>, subscriptions: &[Subscription], providers: &[String]) -> Vec<Card> {
    let (known, read) = (accounts.unwrap_or_default(), accounts.is_some());
    let mut ordered: Vec<&Subscription> = subscriptions.iter().filter(|one| !one.attempt).collect();
    ordered.sort_by(|one, other| (one.position, &one.created_at).cmp(&(other.position, &other.created_at)));
    let mut cards: Vec<Card> = Vec::new();
    for one in ordered {
        let account = known.iter().find(|account| account.subscriptions.contains(&one.id));
        let email = account.map_or_else(|| one.email.split(" · ").next().unwrap_or_default().trim().to_owned(), |account| account.email.clone());
        let key = if email.is_empty() { format!("{}:subscription:{}", one.provider, one.id) } else { same(&one.provider, &email) };
        match cards.iter_mut().find(|card| card.key == key) {
            Some(card) => card.held.push(one.clone()),
            None => cards.push(Card { account: known.iter().find(|account| same(&account.provider, &account.email) == key).cloned(), key, provider: one.provider.clone(), email, held: vec![one.clone()], read }),
        }
    }
    for account in known.iter().filter(|account| !account.pcs.is_empty()) {
        let key = same(&account.provider, &account.email);
        if !cards.iter().any(|card| card.key == key) {
            cards.push(Card { key, provider: account.provider.clone(), email: account.email.clone(), held: Vec::new(), account: Some(account.clone()), read });
        }
    }
    let place = |provider: &str| providers.iter().position(|one| one == provider).unwrap_or(providers.len());
    cards.sort_by_key(|card| place(&card.provider));
    cards
}

/// When his runs go on to another account by themselves.
#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
pub struct Policy {
    pub auto: bool,
    pub session_pct: f64,
    pub weekly_pct: f64,
    pub monthly_pct: f64,
}

impl Policy {
    pub fn of(&self, window: &str) -> Option<f64> {
        match window {
            "five_hour" => Some(self.session_pct),
            "weekly" => Some(self.weekly_pct),
            "monthly" => Some(self.monthly_pct),
            _ => None,
        }
    }

    /// The same with `window` at `percent`; a rule once turned off is on again.
    pub fn with(&self, window: &str, percent: f64) -> Self {
        let mut policy = Self { auto: true, ..self.clone() };
        match window {
            "five_hour" => policy.session_pct = percent,
            "monthly" => policy.monthly_pct = percent,
            _ => policy.weekly_pct = percent,
        }
        policy
    }

    fn past(&self, usage: &[Window], now: DateTime<Utc>) -> bool {
        usage.iter().any(|one| one.counts(now) && self.of(&one.window).is_some_and(|at| one.used_percent >= at))
    }
}

/// A percent he typed: whole, 1 to 100.
pub fn percent(typed: &str) -> Option<f64> {
    typed.trim().trim_end_matches('%').trim().parse::<u8>().ok().filter(|value| (1..=100).contains(value)).map(f64::from)
}

/// His own stop typed: a percent, nothing for none (Some(None)); None: neither.
pub fn stop(typed: &str) -> Option<Option<f64>> {
    if typed.trim().is_empty() { Some(None) } else { percent(typed).map(Some) }
}

fn full(usage: &[Window], now: DateTime<Utc>) -> bool {
    usage.iter().any(|one| !one.family() && one.counts(now) && one.used_percent >= 100.0)
}

// ---- the one state a row says --------------------------------------------------------------------------------------

/// Why a call its vendor answered failed, by the code it answered.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Why {
    KeyRefused,
    AccessRefused,
    PlanNeeded,
    NoModel,
    LimitReached,
    TheirService,
    Unsaid,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Stands {
    /// Not read yet.
    Reading,
    Ready,
    /// Its last call answered: in this many seconds, else a turn at that time.
    Works(Option<f64>, Option<DateTime<Utc>>),
    Trying,
    /// No login reaches it.
    NotConnected,
    LoginRefused,
    /// At its limit: which period (None: its vendor named none), until when.
    Limit(Option<String>, Option<DateTime<Utc>>),
    /// He stops it there himself.
    Held,
    /// His runs go on another account meanwhile.
    Aside,
    /// These computers are to be switched on.
    PcsOff(Vec<String>),
    ProgramOff,
    OnNoPc,
    PcOutdated(String),
    PaidOff,
    Refused(Why),
    NoAnswer,
}

/// What a press does about it, beside trying it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Fix {
    Connect,
    TurnOn,
    Update,
}

impl Stands {
    pub fn fix(&self) -> Option<Fix> {
        match self {
            Self::NotConnected | Self::LoginRefused | Self::OnNoPc => Some(Fix::Connect),
            Self::ProgramOff | Self::PaidOff => Some(Fix::TurnOn),
            Self::PcOutdated(_) => Some(Fix::Update),
            _ => None,
        }
    }

    /// His agents run on it now.
    pub fn runs(&self) -> bool {
        matches!(self, Self::Ready | Self::Works(..) | Self::Trying)
    }
}

impl Tried {
    /// Galaius itself did not start it: it says nothing of the account.
    fn never_left(&self) -> bool {
        let detail = self.detail.trim_start().to_lowercase();
        self.outcome == "failed" && ["tool intent:", "touch intent:", "approval intent:", "sandbox intent:"].iter().any(|start| detail.starts_with(start))
    }

    fn why(&self) -> Option<Why> {
        let detail = self.detail.trim();
        let code: String = detail.strip_prefix("HTTP").unwrap_or(detail).trim_start().chars().take_while(char::is_ascii_digit).collect();
        match code.as_str() {
            "401" => Some(Why::KeyRefused),
            "402" => Some(Why::PlanNeeded),
            "403" => Some(Why::AccessRefused),
            "404" => Some(Why::NoModel),
            "429" => Some(Why::LimitReached),
            code if code.len() == 3 && code.starts_with('5') => Some(Why::TheirService),
            code if code.len() == 3 && code.starts_with('4') => Some(Why::Unsaid),
            _ => None,
        }
    }

    pub fn stands(&self) -> Stands {
        match self.outcome.as_str() {
            "works" => Stands::Works(self.seconds, self.at),
            "running" => Stands::Trying,
            "login_refused" => Stands::LoginRefused,
            "limit_reached" => Stands::Limit(None, self.resets_at),
            "pc_offline" => Stands::PcsOff(vec![self.pc.clone()]),
            "program_off" => Stands::ProgramOff,
            "not_placed" => Stands::OnNoPc,
            "pc_outdated" => Stands::PcOutdated(self.pc.clone()),
            "paid_off" => Stands::PaidOff,
            _ => self.why().map_or(Stands::NoAnswer, Stands::Refused),
        }
    }

    /// The limit it met is over: past its date, or its account read since under every limit.
    fn over(&self, usage: &[Window], now: DateTime<Utc>) -> bool {
        let own: Vec<&Window> = usage.iter().filter(|one| !one.family() && one.counts(now)).collect();
        self.resets_at.is_some_and(|at| at <= now) || (own.iter().any(|one| one.observed_at > self.at) && own.iter().all(|one| one.used_percent < 100.0))
    }
}

/// Which limit is reached: the account's own before a family's, the one that reopens last.
fn reached(usage: &[Window], now: DateTime<Utc>) -> Option<Stands> {
    let last = |family: bool| usage.iter().filter(|one| one.used_percent >= 100.0 && one.counts(now) && one.family() == family).max_by_key(|one| one.resets_at);
    last(false).or_else(|| last(true)).map(|one| Stands::Limit(Some(one.window.clone()), one.resets_at))
}

/// How `card` stands by its account alone, whatever its last call said.
fn rests(card: &Card, cards: &[Card], policy: Option<&Policy>, off: &[String], now: DateTime<Utc>) -> Stands {
    let (usage, lead) = (card.usage(), card.lead());
    let open = |policy: &Policy, usage: &[Window]| !policy.past(usage, now) && !full(usage, now);
    let elsewhere = |policy: &Policy| policy.auto && policy.past(usage, now) && cards.iter().any(|other| other.key != card.key && other.provider == card.provider && other.connected() && open(policy, other.usage()));
    let stopped = |limits: &Limits| usage.iter().any(|one| one.counts(now) && limits.of(&one.window).is_some_and(|at| one.used_percent >= at));
    if !card.read {
        Stands::Reading
    } else if !card.connected() {
        Stands::NotConnected
    } else if off.contains(&card.provider) {
        Stands::ProgramOff
    } else if lead.is_some_and(|lead| lead.capped.is_some()) || full(usage, now) {
        reached(usage, now).unwrap_or(Stands::Limit(None, None))
    } else if lead.is_some_and(|lead| stopped(&lead.limits)) {
        Stands::Held
    } else if policy.is_some_and(elsewhere) {
        Stands::Aside
    } else if !card.off_pcs().is_empty() {
        Stands::PcsOff(card.off_pcs().to_vec())
    } else {
        Stands::Ready
    }
}

/// How `card` stands among `cards`: what its last call said, unless its limits, his own stop or his rule send new turns
/// elsewhere. `off`: the programs switched off everywhere; `online`: its program is signed in from here.
pub fn stands(card: &Card, cards: &[Card], policy: Option<&Policy>, off: &[String], online: bool, now: DateTime<Utc>) -> Stands {
    let (usage, lead) = (card.usage(), card.lead());
    let rest = rests(card, cards, policy, off, now);
    let limited = |stands: Stands| reached(usage, now).unwrap_or(stands);
    let Some(tried) = lead.and_then(|lead| lead.tried.as_ref()).filter(|tried| !tried.never_left()) else {
        return if rest == Stands::Ready { limited(rest) } else { rest };
    };
    let gone = lead.is_some_and(|lead| lead.pcs.iter().any(|pc| Some(&pc.machine_id) == tried.machine_id.as_ref() && !pc.online));
    match (tried.outcome.as_str(), &rest) {
        // Signed out where it can sign in from here: what a run said before no longer helps.
        (outcome, Stands::NotConnected) if online && !["login_refused", "running"].contains(&outcome) => rest,
        ("limit_reached", Stands::Limit(..)) => rest,
        // The limit it met is over: another may be reached.
        ("limit_reached", Stands::Ready) if tried.over(usage, now) => limited(rest),
        ("limit_reached", _) if tried.over(usage, now) => rest,
        ("works", Stands::Ready) => limited(if gone { rest } else { tried.stands() }),
        ("works", _) => rest,
        _ => tried.stands(),
    }
}

// ---- how a vendor is joined, and his keys --------------------------------------------------------------------------

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Flow {
    pub flow: String,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct HeldBy {
    pub online: Option<Value>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct AgentProgram {
    pub provider: String,
    pub name: String,
    pub short: String,
    pub sign_in: Flow,
    pub held: Option<HeldBy>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct KeyLogin {
    /// Where a key is made.
    pub console: String,
    /// It spends a plan's included use, not each call's price.
    pub plan: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Vendor {
    pub id: String,
    pub label: String,
    pub plans: Option<String>,
    pub program: Option<AgentProgram>,
    pub api: Option<KeyLogin>,
}

impl Vendor {
    /// It is reached with a key of his, never with a program signed in: of no program the server names, or of one that asks a key.
    fn by_key(&self) -> bool {
        self.program.as_ref().is_none_or(|program| program.sign_in.flow == "api_key")
    }

    /// The program it signs in as (a vendor of none: its own name).
    fn runs(&self) -> &str {
        self.program.as_ref().map_or(self.id.as_str(), |program| program.provider.as_str())
    }

    /// Its account is signed in from here, no computer needed.
    pub fn online(&self) -> bool {
        self.program.as_ref().and_then(|program| program.held.as_ref()).and_then(|held| held.online.as_ref()).is_some_and(|online| *online != Value::Bool(false))
    }

    /// Its account is kept by Galaius, wherever it signs in.
    pub fn kept(&self) -> bool {
        self.program.as_ref().is_some_and(|program| program.held.is_some())
    }
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Connection {
    pub id: String,
    pub name: String,
}

/// A key as its vendor described it.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Reading {
    pub kind: String,
    pub plan: Option<String>,
    pub usage: Vec<Window>,
    pub usage_unread: Option<String>,
    pub account: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct HeldKey {
    pub connection: Connection,
    pub reading: Option<Reading>,
    pub sent: Sent,
    pub tried: Option<Tried>,
    pub agent_models: Vec<String>,
}

impl HeldKey {
    /// How it stands; `paid_off`: its vendor is paid per use and he has not switched that on (None: not read yet).
    pub fn stands(&self, paid_off: Option<bool>) -> Stands {
        match paid_off {
            None => Stands::Reading,
            Some(true) => Stands::PaidOff,
            Some(false) => self.tried.as_ref().filter(|tried| tried.outcome != "paid_off" && !tried.never_left()).map_or(Stands::Ready, Tried::stands),
        }
    }
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Login {
    pub provider: Vendor,
    pub keys: Vec<HeldKey>,
}

/// The keys his agents run on: of a program signed in by key, its plans' ones, else every one its vendor takes.
pub fn agent_keys(logins: &[Login]) -> HashSet<String> {
    let keyed = |login: &&Login| login.provider.program.as_ref().is_some_and(|program| program.sign_in.flow == "api_key");
    let mut found = HashSet::new();
    for login in logins.iter().filter(keyed) {
        let usable: Vec<(&HeldKey, &Reading)> = login.keys.iter().filter_map(|key| key.reading.as_ref().map(|reading| (key, reading))).filter(|(_, reading)| reading.usage_unread.as_deref() != Some("refused")).collect();
        let plans = usable.iter().any(|(_, reading)| reading.kind == "subscription");
        found.extend(usable.iter().filter(|(_, reading)| !plans || reading.kind == "subscription").map(|(key, _)| key.connection.id.clone()));
    }
    found
}

/// A sign-in under way on the server.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct SignIn {
    pub flow_id: String,
    pub state: String,
    pub authorize_url: Option<String>,
    /// The vendor's page, and the code to write there.
    pub code_page: Option<String>,
    pub user_code: Option<String>,
    pub reason: Option<String>,
}

/// A family of models' share of the week, across his accounts.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Pool {
    pub pool: String,
    pub state: String,
    pub used_percent: f64,
    pub resets_at: Option<DateTime<Utc>>,
    pub accounts_open: u32,
    pub accounts_out: u32,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Pools {
    pub pools: Vec<Pool>,
}

// ---- the money -------------------------------------------------------------------------------------------------------

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Paying {
    pub provider: String,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct PaidPolicy {
    pub providers: Vec<Paying>,
    pub monthly_cap_usd: Option<f64>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Spend {
    pub spent_usd: f64,
    pub cap_usd: f64,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Charge {
    pub provider: String,
    pub charge: String,
    pub allowed: bool,
    pub spent_usd: Option<f64>,
}

/// What may cost money, vendor by vendor, under one limit.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct PaidUse {
    pub policy: PaidPolicy,
    pub spend: Spend,
    pub providers: Vec<Charge>,
}

/// The vendors with keys paid per use beside the account a program signs in to.
const BESIDE: [&str; 3] = ["anthropic", "openai", "chatgpt"];

fn plain(provider: &str) -> String {
    provider.chars().filter(char::is_ascii_alphanumeric).map(|letter| letter.to_ascii_lowercase()).collect()
}

impl PaidUse {
    pub fn on(&self, provider: &str) -> bool {
        self.policy.providers.iter().any(|one| plain(&one.provider) == plain(provider))
    }

    /// Its key is paid per use, whatever an account of his covers beside it.
    pub fn metered(&self, provider: &str) -> bool {
        let provider = plain(provider);
        self.providers.iter().find(|one| plain(&one.provider) == provider).is_some_and(|one| one.charge == "metered_api" || (one.charge == "subscription" && BESIDE.contains(&provider.as_str())))
    }

    /// Paid per use, and not switched on: nothing runs on its keys.
    pub fn off(&self, provider: &str) -> bool {
        self.metered(provider) && !self.on(provider)
    }
}

/// One paid call.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Paid {
    pub at: DateTime<Utc>,
    pub what: String,
    pub what_fr: String,
    pub project: Option<String>,
    pub cost_usd: f64,
    pub fee_usd: f64,
    pub link: Option<String>,
}

impl Paid {
    /// What it took, the platform's fee included: the figure a day's total adds up.
    pub fn amount_usd(&self) -> f64 {
        self.cost_usd + self.fee_usd
    }
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Day {
    pub day: NaiveDate,
    pub amount_usd: f64,
    pub rows: Vec<Paid>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Month {
    pub spent_usd: f64,
    pub cap_usd: f64,
    pub days: Vec<Day>,
    /// Calls with no known price, in no figure.
    pub unpriced: u64,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Purse {
    pub balance_usd_micros: i64,
    pub low_balance: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Terms {
    /// « live »: a card can pay.
    pub payments: String,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Pricing {
    pub monthly_subscription_usd: f64,
    pub fee_rate: f64,
}

/// What his accounts covered this month, at the price of the calls.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Covered {
    pub equivalent_cost_usd: f64,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Runtime {
    pub id: String,
    pub status: String,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Runtimes {
    pub runtimes: Vec<Runtime>,
}

/// `cards` without the ones whose vendor is reached by key: their keys have their own rows (one a computer of his is signed in
/// with stays).
pub fn signed_in(mut cards: Vec<Card>, logins: &[Login]) -> Vec<Card> {
    cards.retain(|card| card.held.is_empty() || !logins.iter().any(|login| login.provider.runs() == card.provider && login.provider.by_key()));
    cards
}

/// The programs signed in on a plan somewhere, said to the server when it is asked what costs: it asks no computer itself.
pub fn on_plan<'a>(running: impl IntoIterator<Item = &'a str>, logins: &[Login]) -> Vec<String> {
    let vendors: HashMap<&str, &Vendor> = logins.iter().map(|login| (login.provider.runs(), &login.provider)).collect();
    let by_key = |vendor: &Vendor| vendor.by_key() && !vendor.api.as_ref().is_some_and(|api| api.plan);
    let mut found: Vec<String> = running.into_iter().filter(|program| !vendors.get(program).is_some_and(|vendor| by_key(vendor))).map(str::to_owned).collect();
    found.sort();
    found.dedup();
    found
}
