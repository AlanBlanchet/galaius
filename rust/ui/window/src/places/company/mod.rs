//! What an organisation says it is: its name, its logo, and the company it is on paper.

pub(super) mod integrations;
pub(super) mod tokens;

use std::rc::Rc;

use galaius_ui_core::api::Bytes;
use galaius_ui_core::client::{address, encode, Body, Done};
use galaius_ui_core::links::{siret, Company, Known, Pictures, FILED};
use galaius_ui_core::org::Chart;
use gpui_kit::assets::IconName;
use serde_json::json;

use super::organisation::COMPANY;
use super::page_of;
use super::teams::PAUSE;
use crate::reader::File;
use crate::sheet::{done, Act, After, Errand, Face, Field, Item, Key, On, Page, Part, Place, Read, Shape, Word};
use crate::words::{fill, Language, Words as _};

pub const DETAILS: &str = "#company/details";
const NAME: &str = "organisation-name";
/// How wide its logo is drawn, at most.
const LOGO: u32 = 256;

galaius_ui_core::words! {
    trait CompanyWords {
        name_and_logo: "Nom et logo", "Name and logo";
        its_name: "Nom de l’organisation", "Name of the organisation";
        keep_name: "Enregistrer le nom", "Save the name";
        logo: "Logo", "Logo";
        logo_means: "PNG, JPEG ou WebP, 8 Mo au plus.", "PNG, JPEG or WebP, up to 8 MB.";
        choose_logo: "Choisir une image", "Choose a picture";
        no_logo: "Retirer le logo", "Remove the logo";
        cy_details: "Coordonnées de l’entreprise", "Company details";
        details_mean: "Le SIRET retrouve le nom et l’adresse dans le registre public.", "The SIRET finds the name and address in the public register.";
        siret: "SIRET", "SIRET";
        legal_name: "Raison sociale", "Legal name";
        postal_address: "Adresse", "Address";
        postal_code: "Code postal", "Postal code";
        town: "Ville", "City";
        country: "Pays", "Country";
        activity: "Code d’activité (NAF)", "Activity code (NAF)";
        siret_wrong: "Saisissez les 14 chiffres du SIRET.", "Enter the 14-digit SIRET.";
        unknown_company: "Aucun résultat public : saisissez les coordonnées vous-même.", "No public match: enter the details yourself.";
        fill_with: "Remplir avec {}", "Fill in with {}";
        keep_details: "Enregistrer", "Save";
        undo_details: "Annuler les modifications", "Discard changes";
    }
}

#[derive(Default)]
pub struct Filed {
    chart: Option<Chart>,
    company: Option<Company>,
    pictures: Pictures,
    /// What the public register says of the SIRET he wrote.
    known: Option<(String, Option<Company>)>,
}

/// Its fields are this saved version's: what another one saves is not written over by what he left there.
fn field(company: &Company, name: &str) -> String {
    format!("{name}|{}", company.revision)
}

fn label(name: &str, language: Language) -> &'static str {
    match name {
        "siret" => language.siret(),
        "legal_name" => language.legal_name(),
        "address" => language.postal_address(),
        "postal_code" => language.postal_code(),
        "city" => language.town(),
        "country_code" => language.country(),
        _ => language.activity(),
    }
}

/// The SIRET written, once it is one that is not saved already.
fn sought(on: &On<Filed>) -> Option<String> {
    let company = on.data.company.as_ref()?;
    siret(on.field(&field(company, "siret"))).filter(|written| written != company.of("siret"))
}

fn save(company: &Company, words: Rc<dyn Fn(&str) -> String>) -> Act<Filed> {
    let company = company.clone();
    Act::send("keep-details", move |errand: Errand<Filed>| {
        let sent = errand.reads.write::<Company>(&["company"], Body::Put(company.with(&*words)));
        Box::pin(async move { sent.await.map(|company| After::put(move |data: &mut Filed| (data.company, data.known) = (Some(company), None))) })
    })
}

fn named(on: &On<Filed>, page: &mut Page<Filed>) {
    let (data, language) = (on.data, on.language);
    let name = data.chart.as_ref().and_then(Chart::root).map(|root| root.name.clone()).unwrap_or_default();
    let held = format!("{NAME}|{name}");
    let written = on.fields.get(&held).map_or(name.as_str(), |words| words.trim()).to_owned();
    let changed = !written.is_empty() && written != name;
    let sent = held.clone();
    let rename = if changed {
        Act::send("rename", move |errand: Errand<Filed>| done(errand.reads.send::<Done>(errand.reads.under(&[]), Body::Patch(json!({ "name": errand.field(&sent) })))))
    } else {
        Act::Rest
    };
    let mut items = vec![Item::Field(Field { first: name.clone(), enter: rename.clone(), ..Field::new(held, language.its_name(), "") })];
    if changed {
        items.push(Item::Keys(vec![Key::new(language.keep_name(), rename).strong()]));
    }
    let at = ["images", "workspace", on.workspace];
    let picture = data.pictures.workspace.get(on.workspace);
    items.push(Item::Head(language.logo().into()));
    if let (Some(digest), Some(size)) = (picture, data.pictures.size(LOGO)) {
        let path = format!("{}/{size}?v={}", address(&at), encode(digest));
        items.push(Item::File(File { name: "logo.png".into(), bytes: Bytes::at(path), size: None, at: None, drawn: None }));
    }
    items.push(Item::Words(Word::quiet(language.logo_means())));
    let to: Rc<[String]> = at.iter().map(|part| (*part).to_owned()).collect();
    let path = move |to: &[String]| address(&to.iter().map(String::as_str).collect::<Vec<_>>());
    let put = to.clone();
    let choose = Act::given("logo", move |errand: Errand<Filed>| {
        let bytes = errand.given.clone().unwrap_or_default();
        done(errand.reads.send::<Done>(path(&put), Body::File(bytes)))
    });
    let mut keys = vec![Key::new(language.choose_logo(), choose).icon(IconName::Upload)];
    if picture.is_some() {
        keys.push(Key::new(language.no_logo(), Act::send("no-logo", move |errand: Errand<Filed>| done(errand.reads.send::<Done>(path(&to), Body::Delete)))).icon(IconName::Trash));
    }
    items.push(Item::Keys(keys));
    page.parts.push(Part { title: language.name_and_logo().into(), waits: data.chart.is_none() && !on.errors.contains_key("org"), items: if data.chart.is_some() { items } else { Vec::new() }, shape: Shape::Plain, ..Part::default() });
}

fn details(on: &On<Filed>, page: &mut Page<Filed>) {
    let (data, language) = (on.data, on.language);
    let Some(company) = &data.company else {
        page.parts.push(Part { title: language.cy_details().into(), waits: !on.errors.contains_key("company"), ..Part::default() });
        return;
    };
    let said = |name: &str| on.fields.get(&field(company, name)).map_or(company.of(name), |words| words.trim()).to_owned();
    let changed = FILED.iter().any(|name| said(name) != company.of(name));
    let number = said("siret");
    let wrong = !number.is_empty() && siret(&number).is_none();
    let mut items: Vec<Item<Filed>> = Vec::new();
    for name in FILED {
        let problem = if name == "siret" && wrong { language.siret_wrong().into() } else { String::new() };
        items.push(Item::Field(Field { first: company.of(name).to_owned(), problem, wide: 640.0, ..Field::new(field(company, name), label(name, language), "") }));
        // The register's answer stands under the number it answers.
        if let Some((_, known)) = data.known.as_ref().filter(|(asked, _)| name == "siret" && sought(on).as_ref() == Some(asked)) {
            items.push(match known {
                Some(found) => {
                    let taken = found.clone();
                    Item::Keys(vec![Key::new(fill(language.fill_with(), found.line()), save(company, Rc::new(move |name| taken.of(name).to_owned()))).icon(IconName::Building)])
                }
                None => Item::Words(Word::quiet(language.unknown_company())),
            });
        }
    }
    if changed {
        let words: std::collections::HashMap<&'static str, String> = FILED.into_iter().map(|name| (name, if name == "siret" { siret(&number).unwrap_or_default() } else { said(name) })).collect();
        let names: Vec<String> = FILED.iter().map(|name| field(company, name)).collect();
        let undo = Act::send("undo-details", move |_: Errand<Filed>| {
            let after = After { clears: names.clone(), ..After::default() };
            Box::pin(async move { Ok(after) })
        });
        let keep = save(company, Rc::new(move |name| words.get(name).cloned().unwrap_or_default()));
        items.push(Item::Keys(vec![Key::new(language.keep_details(), keep).strong().off(wrong), Key::new(language.undo_details(), undo)]));
    }
    page.parts.push(Part { title: language.cy_details().into(), hint: language.details_mean().into(), items, shape: Shape::Plain, ..Part::default() });
}

impl Place for Filed {
    type Data = Self;

    fn draws(address: &str) -> bool {
        page_of(address) == DETAILS
    }

    fn reads(on: &On<Self>) -> Vec<Read<Self>> {
        let mut all = vec![
            Read::of("org", |reads| reads.get(&["org"], ""), |data: &mut Self, chart: Chart| data.chart = Some(chart)),
            Read::of("company", |reads| reads.get(&["company"], ""), |data: &mut Self, company: Company| data.company = Some(company)),
            Read::maybe("pictures", |reads| reads.look(&["images"]), |data: &mut Self, pictures: Pictures| data.pictures = pictures),
        ];
        if let Some(number) = sought(on) {
            let (asked, held) = (number.clone(), number.clone());
            let ask = move |reads: crate::view::HisReads| -> galaius_ui_core::platform::Pending<Result<Vec<Known>, galaius_ui_core::client::Error>> {
                let query = format!("?query={asked}");
                Box::pin(async move {
                    reads.rest(PAUSE).await;
                    reads.get(&["company", "suggestions"], &query).await
                })
            };
            all.push(Read::of(format!("register|{number}"), ask, move |data: &mut Self, found: Vec<Known>| {
                let one = found.into_iter().map(|known| known.company).find(|company| company.of("siret") == held);
                data.known = Some((held.clone(), one));
            }));
        }
        all
    }

    fn page(on: &On<Self>) -> Page<Self> {
        let language = on.language;
        let mut page = Page { face: Face::Icon(IconName::Building), title: language.cy_details().into(), above: vec![Key::new(language.organisation(), Act::go(COMPANY))], ..Page::default() };
        named(on, &mut page);
        details(on, &mut page);
        page
    }
}
