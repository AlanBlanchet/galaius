//! Who may hand this app a program to run: the release signer alone. The server that offers an installer cannot vouch
//! for it (whoever answers for that server would then choose what runs here), so each offer carries the release
//! signer's ed25519 signature over what it is: the app's name, the system, the version and the file's sha256. The
//! public keys are the client's own (`galaius/data/release-keys`), built into this program; a key that folder retires
//! signs nothing here. An offer with no signature, or one no key made, is never fetched.

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use sha2::{Digest, Sha256};

// `KEYS`: each `*.pub` of the release keys folder (PEM); `RETIRED`: its `retired.txt`. Written by build.rs.
include!(concat!(env!("OUT_DIR"), "/release_keys.rs"));

/// The first bytes of an ed25519 public key's DER (SubjectPublicKeyInfo); its 32 bytes follow.
const DER_PREFIX: [u8; 12] = [0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00];

/// What the signer signs for one installer, byte for byte: four lines, each ended by a line feed.
pub fn statement(system: &str, version: &str, sha256: &str) -> String {
    format!("galaius-desktop\n{system}\n{version}\n{}\n", sha256.to_ascii_lowercase())
}

/// The raw key a PEM public key holds, unless `retired` lists its fingerprint (`sha256:` + the DER's sha256, as the
/// client writes it). None for anything that is not an ed25519 public key.
fn key(pem: &str, retired: &str) -> Option<[u8; 32]> {
    let body: String = pem.lines().filter(|line| !line.starts_with("-----")).collect();
    let der = STANDARD.decode(body.trim()).ok()?;
    let raw: [u8; 32] = der.strip_prefix(&DER_PREFIX)?.try_into().ok()?;
    let fingerprint = format!("sha256:{}", Sha256::digest(&der).iter().map(|byte| format!("{byte:02x}")).collect::<String>());
    (!retired.lines().any(|line| line.split_whitespace().next() == Some(fingerprint.as_str()))).then_some(raw)
}

/// Whether one of `keys` (PEM) signed exactly `statement`; `signature` is base64, as the index carries it.
fn signed_by(keys: &[&str], retired: &str, statement: &str, signature: &str) -> bool {
    let Ok(signature) = STANDARD.decode(signature.trim()) else { return false };
    keys.iter()
        .filter_map(|pem| key(pem, retired))
        .any(|raw| ring::signature::UnparsedPublicKey::new(&ring::signature::ED25519, raw).verify(statement.as_bytes(), &signature).is_ok())
}

/// Whether the release signer signed this installer: this system, this version, these bytes.
pub fn by_release_signer(system: &str, version: &str, sha256: &str, signature: &str) -> bool {
    signed_by(KEYS, RETIRED, &statement(system, version, sha256), signature)
}

#[cfg(test)]
mod tests {
    use super::*;

    // A throwaway key (made from the bytes 0..32) and a signature made with the Python `cryptography`
    // library, the release signer's: the two sides agree on the statement and on the encodings.
    const PEM: &str = "-----BEGIN PUBLIC KEY-----\nMCowBQYDK2VwAyEAA6EHv/POEL4dcN0Y50vAmWfk1jCbpQ1fHdyGZBJVMbg=\n-----END PUBLIC KEY-----\n";
    const SIGNATURE: &str = "JgbclryCmm3yBCKzTAKMEaaGroDWmfY2U4zbJoyTB0qvW+gTIbIz14cVjMOD+za8km6H793JssvbSX2/OnvSAQ==";
    const VERSION: &str = "0.2.0+20261220120000";

    fn sha() -> String {
        "ab".repeat(32)
    }

    #[test]
    fn the_signers_signature_over_this_system_version_and_file_is_taken() {
        assert_eq!(statement("linux", VERSION, &sha().to_uppercase()), format!("galaius-desktop\nlinux\n{VERSION}\n{}\n", sha()));
        assert!(signed_by(&[PEM], "", &statement("linux", VERSION, &sha()), SIGNATURE));
        assert!(signed_by(&["not a key", PEM], "", &statement("linux", VERSION, &sha()), &format!("{SIGNATURE}\n")));
    }

    #[test]
    fn another_file_version_or_system_under_the_same_signature_is_refused() {
        let other = "cd".repeat(32);
        // An older build offered under a later name, the same file for another system, other bytes: none was signed.
        assert!(!signed_by(&[PEM], "", &statement("linux", "0.3.0+20270101000000", &sha()), SIGNATURE));
        assert!(!signed_by(&[PEM], "", &statement("windows", VERSION, &sha()), SIGNATURE));
        assert!(!signed_by(&[PEM], "", &statement("linux", VERSION, &other), SIGNATURE));
        assert!(!signed_by(&[PEM], "", &statement("linux", VERSION, &sha()), ""));
        assert!(!signed_by(&[PEM], "", &statement("linux", VERSION, &sha()), "not base64 !"));
        assert!(!signed_by(&[], "", &statement("linux", VERSION, &sha()), SIGNATURE));
    }

    #[test]
    fn a_retired_key_signs_nothing() {
        let der = STANDARD.decode("MCowBQYDK2VwAyEAA6EHv/POEL4dcN0Y50vAmWfk1jCbpQ1fHdyGZBJVMbg=").unwrap();
        let retired =
            format!("# retired keys\nsha256:{} leaked in a test\n", Sha256::digest(&der).iter().map(|byte| format!("{byte:02x}")).collect::<String>());
        assert!(key(PEM, "").is_some() && key(PEM, &retired).is_none());
        assert!(!signed_by(&[PEM], &retired, &statement("linux", VERSION, &sha()), SIGNATURE));
    }

    #[test]
    fn this_program_holds_the_clients_release_keys_and_refuses_what_they_did_not_sign() {
        assert!(KEYS.iter().any(|pem| key(pem, RETIRED).is_some()), "no usable release key is built in: the app could never update itself");
        assert!(KEYS.iter().all(|pem| key(pem, "").is_some()), "a file of the release keys folder is not an ed25519 public key");
        assert!(!by_release_signer("linux", VERSION, &sha(), SIGNATURE), "the test's throwaway key is not a release key");
    }
}
