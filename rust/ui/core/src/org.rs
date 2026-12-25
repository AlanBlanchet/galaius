//! The organisation: its groups, its people and its agents (`GET …/org`).

use serde::Deserialize;

use crate::words::Language;

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Chart {
    #[serde(default)]
    pub groups: Vec<Group>,
    #[serde(default)]
    pub people: Vec<Person>,
    #[serde(default)]
    pub agents: Vec<Agent>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Group {
    pub id: String,
    pub name: String,
    /// `company`: the root, one for all; `department`: one that may hold others; `group`: its owners.
    pub kind: String,
}

impl Group {
    pub fn root(&self) -> bool {
        self.kind == "company"
    }
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Person {
    pub id: String,
    pub email: String,
    #[serde(default)]
    pub name: Option<String>,
}

impl Person {
    pub fn called(&self) -> &str {
        self.name.as_deref().map(str::trim).filter(|name| !name.is_empty()).unwrap_or(&self.email)
    }
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Agent {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub name_fr: String,
    #[serde(default)]
    pub role_key: Option<String>,
}

impl Agent {
    pub fn called(&self, language: Language) -> &str {
        if language == Language::French && !self.name_fr.is_empty() { &self.name_fr } else { &self.name }
    }
}
