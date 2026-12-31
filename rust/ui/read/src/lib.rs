//! `#[derive(Read)]` in the place of `#[derive(Deserialize)]`: the same `serde` attributes, a tenth of the code. What `serde`
//! writes for a type is a reader of its own, made to leave at every field; this one asks each field of an answer already
//! read, and says at the end whether one of them could not be (`galaius_ui_core::read`). The type is `Deserialize` still.

use proc_macro2::TokenStream;
use quote::quote;
use syn::{parse_macro_input, Data, DeriveInput, Error, Fields, Ident, LitStr, Path, Result, Token, Variant};

#[proc_macro_derive(Read, attributes(serde))]
pub fn read(input: proc_macro::TokenStream) -> proc_macro::TokenStream {
    let input = parse_macro_input!(input as DeriveInput);
    reads(&input).unwrap_or_else(|why| why.to_compile_error()).into()
}

/// What `#[serde(…)]` says of a type, a field or a word.
#[derive(Default)]
struct Said {
    default: Option<Option<Path>>,
    rename: Option<String>,
    alias: Vec<String>,
    rename_all: Option<String>,
    with: Option<Path>,
    other: bool,
    skip: bool,
}

fn said(attributes: &[syn::Attribute]) -> Result<Said> {
    let mut said = Said::default();
    for attribute in attributes.iter().filter(|attribute| attribute.path().is_ident("serde")) {
        attribute.parse_nested_meta(|meta| {
            let word = |meta: &syn::meta::ParseNestedMeta| meta.value()?.parse::<LitStr>();
            if meta.path.is_ident("default") {
                let of = if meta.input.peek(Token![=]) { Some(word(&meta)?.parse()?) } else { None };
                said.default = Some(of);
            } else if meta.path.is_ident("rename") {
                said.rename = Some(word(&meta)?.value());
            } else if meta.path.is_ident("alias") {
                said.alias.push(word(&meta)?.value());
            } else if meta.path.is_ident("rename_all") {
                said.rename_all = Some(word(&meta)?.value());
            } else if meta.path.is_ident("deserialize_with") {
                said.with = Some(word(&meta)?.parse()?);
            } else if meta.path.is_ident("other") {
                said.other = true;
            } else if meta.path.is_ident("skip") {
                said.skip = true;
            } else if meta.path.is_ident("skip_serializing_if") {
                // Of `Serialize` alone.
                word(&meta)?;
            } else {
                return Err(meta.error("not read by `Read`: derive `Deserialize`"));
            }
            Ok(())
        })?;
    }
    Ok(said)
}

fn reads(input: &DeriveInput) -> Result<TokenStream> {
    let refused = |why: &str| Err(Error::new_spanned(&input.ident, why));
    if !input.generics.params.is_empty() {
        return refused("`Read` is for a type without parameters");
    }
    let of = said(&input.attrs)?;
    let body = match &input.data {
        Data::Struct(data) => match &data.fields {
            Fields::Named(fields) => {
                let fields = fields.named.iter().map(|field| one(field, &of)).collect::<Result<Vec<_>>>()?;
                quote! { let of = ::galaius_ui_core::read::fields(from, bad); Self { #(#fields)* } }
            }
            Fields::Unnamed(fields) if fields.unnamed.len() == 1 => quote! { Self(::galaius_ui_core::read::Read::read(from, bad)) },
            _ => return refused("`Read` is for named fields, or one that is the whole"),
        },
        Data::Enum(data) => words(&data.variants.iter().collect::<Vec<_>>(), &of)?,
        Data::Union(_) => return refused("`Read` is for a record or a word"),
    };
    let name = &input.ident;
    Ok(quote! {
        impl ::galaius_ui_core::read::Read for #name {
            fn read(from: &::galaius_ui_core::read::Value, bad: &mut ::galaius_ui_core::read::Bad) -> Self { #body }
        }
        impl<'de> ::serde::Deserialize<'de> for #name {
            fn deserialize<D: ::serde::Deserializer<'de>>(from: D) -> ::std::result::Result<Self, D::Error> {
                ::galaius_ui_core::read::whole(from)
            }
        }
    })
}

/// A field: `name: what is read of it,`.
fn one(field: &syn::Field, of: &Said) -> Result<TokenStream> {
    let (name, said) = (field.ident.as_ref().expect("a named field"), said(&field.attrs)?);
    if matches!(of.default, Some(Some(_))) || of.rename_all.is_some() || !said.alias.is_empty() || said.other || said.rename_all.is_some() {
        return Err(Error::new_spanned(field, "not read by `Read`: derive `Deserialize`"));
    }
    if said.skip {
        return Ok(quote! { #name: ::std::default::Default::default(), });
    }
    let written = said.rename.unwrap_or_else(|| plain(name));
    // `default` on the whole type: each field's own (its `Default` is derived).
    let from = quote! { ::galaius_ui_core::read::one(of, #written, bad) };
    let read = match (said.with, said.default.or_else(|| of.default.clone())) {
        // It says itself what nothing reads as.
        (Some(with), _) => quote! { #with(#from, bad) },
        (None, None) => quote! { ::galaius_ui_core::read::Read::read(#from, bad) },
        (None, Some(None)) => quote! { ::galaius_ui_core::read::or_default(#from, bad) },
        (None, Some(Some(other))) => quote! { ::galaius_ui_core::read::or(#from, bad, #other) },
    };
    Ok(quote! { #name: #read, })
}

/// A word among those a type knows, each by its place in the list of them.
fn words(among: &[&Variant], of: &Said) -> Result<TokenStream> {
    let (mut names, mut arms, mut last) = (Vec::new(), Vec::new(), None);
    for variant in among {
        let (name, said) = (&variant.ident, said(&variant.attrs)?);
        if !matches!(variant.fields, Fields::Unit) {
            return Err(Error::new_spanned(variant, "`Read` is for bare words: derive `Deserialize`"));
        }
        if said.other {
            last = Some(quote! { _ => Self::#name });
            continue;
        }
        let own = said.rename.map_or_else(|| cased(&plain(name), of.rename_all.as_deref()), Ok).map_err(|why| Error::new_spanned(variant, why))?;
        for word in std::iter::once(own).chain(said.alias) {
            let at = names.len();
            names.push(word);
            arms.push(quote! { #at => Self::#name });
        }
    }
    let first = &among.first().ok_or_else(|| Error::new(proc_macro2::Span::call_site(), "a type without words"))?.ident;
    // None of them and no word for « another »: it could not be read.
    let last = last.unwrap_or_else(|| quote! { _ => { bad.fail(); Self::#first } });
    Ok(quote! { match ::galaius_ui_core::read::word(from, &[#(#names),*], bad) { #(#arms,)* #last } })
}

fn plain(name: &Ident) -> String {
    name.to_string().trim_start_matches("r#").to_owned()
}

fn cased(name: &str, case: Option<&str>) -> std::result::Result<String, String> {
    match case {
        None => Ok(name.to_owned()),
        Some("lowercase") => Ok(name.to_lowercase()),
        Some("snake_case") => Ok(name.char_indices().flat_map(|(at, letter)| (letter.is_uppercase() && at > 0).then_some('_').into_iter().chain(letter.to_lowercase())).collect()),
        Some(other) => Err(format!("`{other}` is not a case `Read` knows")),
    }
}
