//! A document an agent of his wants signed (`…/signature-asks`): as its record says it stands, what he may do about it, and
//! the presses that do it. A record is read by the person it was asked for alone.

use serde::Deserialize;

use crate::client::{encode, Body};
use crate::lists::{Joined, Listed};

/// Who signs it.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Signer {
    pub name: String,
    #[serde(default)]
    pub email: String,
}

/// The service he signs in to so that it leaves from here.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Joins {
    pub key: String,
    pub name: String,
}

/// The mail his own signed document goes with.
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize)]
pub struct Carried {
    #[serde(default)]
    pub to: String,
    #[serde(default)]
    state: String,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Signature {
    pub id: String,
    state: String,
    /// How it leaves: `redirect`, he opens the service himself; else the service takes it from here.
    #[serde(default)]
    pub route: String,
    pub service: String,
    /// What is signed there binds nobody.
    #[serde(default)]
    pub test: bool,
    #[serde(default)]
    pub note: Option<String>,
    pub document: Joined,
    #[serde(default)]
    pub signers: Vec<Signer>,
    #[serde(default)]
    pub signed: Option<Joined>,
    /// Where the service starts a new envelope.
    #[serde(default)]
    pub open_url: Option<String>,
    #[serde(default)]
    pub connect: Option<Joins>,
    /// He signs it himself, before it goes to anyone.
    #[serde(default)]
    pub own: bool,
    #[serde(default)]
    pub mail: Option<Carried>,
}

impl Listed for Signature {
    type Page = Vec<Self>;
    const PATH: &'static str = "signature-asks";

    fn id(&self) -> &str {
        &self.id
    }
}

/// Where it stands, for him.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Step {
    /// He signs it at the service, then gives the signed file here.
    Yours,
    /// He signs in to the service first; or opens it himself.
    Joins,
    /// He opens the service himself.
    Opens,
    /// The service takes it from here at his press.
    Sends,
    /// It waits for his own signature, the others after him.
    YoursFirst,
    /// It waits for the others.
    Others,
    /// Said signed, its file still to come from his hands.
    FileMissing,
    Signed,
    /// Signed by his word alone: nothing in the file proved it.
    Taken,
    Refused,
    Expired,
    Stopped,
}

impl Step {
    /// The signed file may be given.
    pub fn takes_file(self) -> bool {
        matches!(self, Self::Yours | Self::Others | Self::FileMissing)
    }

    /// Nothing more is asked of anyone.
    pub fn over(self) -> bool {
        matches!(self, Self::Signed | Self::Taken | Self::Refused | Self::Expired | Self::Stopped)
    }
}

/// One press about it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Deed {
    /// It leaves; or he opened the service himself.
    Send,
    /// He signs before the others, on the service's page.
    SignFirst,
    /// He places the signature himself, on the service's page.
    Place,
    /// The service's signing page again.
    SignNow,
    Stop,
}

/// What the server answers a press with.
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize)]
pub struct Went {
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub open_url: Option<String>,
    /// How it went otherwise than asked.
    #[serde(default)]
    pub note: Option<String>,
}

impl Went {
    /// The page to open next, when the service gave a web page.
    pub fn page(&self) -> Option<&str> {
        self.open_url.as_deref().filter(|page| web(page))
    }
}

/// Whether `address` is a web page: nothing else is handed to his browser.
pub fn web(address: &str) -> bool {
    ["https://", "http://"].iter().any(|scheme| address.starts_with(scheme))
}

impl Signature {
    pub fn step(&self) -> Step {
        match (self.state.as_str(), &self.signed) {
            ("signed", Some(_)) if self.note.as_deref() == Some("taken_by_hand") => Step::Taken,
            ("signed", Some(_)) => Step::Signed,
            ("signed", None) => Step::FileMissing,
            ("refused", _) => Step::Refused,
            ("expired", _) => Step::Expired,
            ("stopped", _) => Step::Stopped,
            _ if self.own => Step::Yours,
            ("to_send", _) if self.route != "redirect" => Step::Sends,
            ("to_send", _) if self.connect.is_some() => Step::Joins,
            ("to_send", _) => Step::Opens,
            _ if self.note.as_deref() == Some("signs_first") => Step::YoursFirst,
            _ => Step::Others,
        }
    }

    /// It was not opened at the service yet.
    pub fn unsent(&self) -> bool {
        self.state == "to_send"
    }

    /// The mail it goes with waits for it.
    pub fn mail_waits(&self) -> Option<&Carried> {
        self.mail.as_ref().filter(|mail| mail.state == "waiting" && !mail.to.is_empty())
    }

    /// The file to read: the signed one once it is there.
    pub fn file(&self) -> &Joined {
        self.signed.as_ref().unwrap_or(&self.document)
    }

    fn at(&self, workspace: &str, last: &str) -> String {
        format!("/workspaces/{}/signature-asks/{}/{last}", encode(workspace), encode(&self.id))
    }

    /// Where `deed` is written, and with what.
    pub fn deed(&self, workspace: &str, deed: Deed) -> (String, Body) {
        let sent = |place: bool, first: bool| {
            let route = if place || first { "docusign" } else { &self.route };
            (self.at(workspace, "sent"), Body::Json(serde_json::json!({ "place": place, "first": first, "route": if self.own { "redirect" } else { route } })))
        };
        match deed {
            Deed::Send => sent(false, false),
            Deed::SignFirst => sent(false, true),
            Deed::Place => sent(true, false),
            Deed::SignNow => (self.at(workspace, "signing-page"), Body::Json(serde_json::json!({}))),
            Deed::Stop => (self.at(workspace, "stopped"), Body::Json(serde_json::json!({}))),
        }
    }

    /// Where the signed file `pdf` is given; `anyway`: though the document's words were not found in it.
    pub fn given(&self, workspace: &str, pdf: Vec<u8>, anyway: bool) -> (String, Body) {
        (self.at(workspace, if anyway { "signed?anyway=1" } else { "signed" }), Body::File(pdf))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn asked(said: serde_json::Value) -> Signature {
        let mut whole = serde_json::json!({"id": "s1", "state": "to_send", "route": "docusign", "service": "DocuSign", "note": null, "document": {"name": "Offer.pdf", "size": 12, "url": "/v1/workspaces/w/signature-asks/s/document"}, "signed": null, "own": false, "mail": null});
        said.as_object().unwrap().iter().for_each(|(key, value)| whole[key] = value.clone());
        serde_json::from_value(whole).unwrap()
    }

    #[test]
    fn a_document_stands_where_its_record_says_and_asks_only_what_he_can_do() {
        let signed = serde_json::json!({"name": "Offer signed.pdf", "url": "/v1/x"});
        let rows = [
            (serde_json::json!({}), Step::Sends),
            (serde_json::json!({"route": "redirect"}), Step::Opens),
            (serde_json::json!({"route": "redirect", "connect": {"key": "docusign", "name": "DocuSign"}}), Step::Joins),
            (serde_json::json!({"route": "redirect", "own": true}), Step::Yours),
            (serde_json::json!({"state": "waiting", "own": true}), Step::Yours),
            (serde_json::json!({"state": "waiting", "note": "signs_first"}), Step::YoursFirst),
            (serde_json::json!({"state": "waiting"}), Step::Others),
            (serde_json::json!({"state": "signed"}), Step::FileMissing),
            (serde_json::json!({"state": "signed", "signed": signed}), Step::Signed),
            (serde_json::json!({"state": "signed", "signed": signed, "note": "taken_by_hand"}), Step::Taken),
            (serde_json::json!({"state": "stopped", "own": true}), Step::Stopped),
        ];
        rows.into_iter().for_each(|(said, step)| assert_eq!(asked(said.clone()).step(), step, "{said}"));
        // What he reads is the signed file once there is one.
        assert_eq!((asked(serde_json::json!({})).file().name.as_str(), asked(serde_json::json!({"state": "signed", "signed": signed})).file().name.as_str()), ("Offer.pdf", "Offer signed.pdf"));
    }

    #[test]
    fn each_press_is_written_at_its_record_and_only_a_web_page_is_opened() {
        let one = asked(serde_json::json!({}));
        assert_eq!(one.deed("w", Deed::SignFirst), ("/workspaces/w/signature-asks/s1/sent".into(), Body::Json(serde_json::json!({"place": false, "first": true, "route": "docusign"}))));
        assert_eq!(asked(serde_json::json!({"own": true, "route": "docusign"})).deed("w", Deed::Send).1, Body::Json(serde_json::json!({"place": false, "first": false, "route": "redirect"})));
        assert_eq!(one.given("w", vec![1], true), ("/workspaces/w/signature-asks/s1/signed?anyway=1".into(), Body::File(vec![1])));
        let went = |page: &str| Went { open_url: Some(page.into()), ..Went::default() };
        assert_eq!((went("https://sign.example/1").page(), went("file:///etc/hosts").page()), (Some("https://sign.example/1"), None));
    }
}
