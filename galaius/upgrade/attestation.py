"""GitHub's build provenance of a native wheel (`actions/attest-build-provenance`: one Sigstore bundle), checked on this
computer with nothing but the pinned Sigstore root (`galaius/data/sigstore-root.json`) and `cryptography`: Fulcio's
certificate chains to that root and names the `native` workflow of public galaius main; its key signed the in-toto
statement (DSSE) whose subject is exactly the file; Rekor logged that signature while the certificate was valid (its signed
entry timestamp, and the entry's inclusion proof up to a checkpoint Rekor signed). Any doubt refuses."""

import base64
import hashlib
import json
import re
from datetime import UTC, datetime
from importlib.resources import files
from typing import ClassVar

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_der_public_key
from pydantic import BaseModel, ConfigDict

from galaius.upgrade.release import ReleaseRefused


class AttestationRefused(ReleaseRefused):
    pass


def der_utf8(value: bytes) -> str:
    """The text of one DER UTF8String (tag 12): how Fulcio's newer extensions carry their value."""
    if len(value) < 2 or value[0] != 0x0C:
        raise AttestationRefused("a certificate extension is not a UTF8String")
    length, start = value[1], 2
    if length & 0x80:
        count = length & 0x7F
        length, start = int.from_bytes(value[2:2 + count], "big"), 2 + count
    if start + length != len(value):
        raise AttestationRefused("a certificate extension's length is not its content's")
    return value[start:].decode()


class Attestation(BaseModel):
    model_config = ConfigDict(frozen=True)
    bundle: dict
    root: dict

    #: The one workflow whose builds this computer runs: public galaius main's `native` workflow, as GitHub's OIDC token
    #: names its run in the certificate Fulcio issued for it.
    repository: ClassVar[str] = "https://github.com/AlanBlanchet/galaius"
    ref: ClassVar[str] = "refs/heads/main"
    identity: ClassVar[str] = f"{repository}/.github/workflows/native.yml@{ref}"
    issuer: ClassVar[str] = "https://token.actions.githubusercontent.com"
    #: The file beside each wheel: `<wheel>` + this.
    suffix: ClassVar[str] = ".sigstore.jsonl"
    #: Fulcio's certificate extensions (github.com/sigstore/fulcio docs/oid-info.md).
    OID_ISSUER: ClassVar[str] = "1.3.6.1.4.1.57264.1.8"
    OID_WORKFLOW_SHA: ClassVar[str] = "1.3.6.1.4.1.57264.1.3"
    OID_SOURCE_URI: ClassVar[str] = "1.3.6.1.4.1.57264.1.12"
    OID_SOURCE_DIGEST: ClassVar[str] = "1.3.6.1.4.1.57264.1.13"
    OID_SOURCE_REF: ClassVar[str] = "1.3.6.1.4.1.57264.1.14"
    SHA: ClassVar[re.Pattern[str]] = re.compile(r"[0-9a-f]{40}")

    @classmethod
    def read(cls, content: bytes, root: bytes | None = None) -> "Attestation":
        lines = [line for line in content.decode().splitlines() if line.strip()]
        if len(lines) != 1:
            raise AttestationRefused(f"the attestation holds {len(lines)} bundles, not one")
        pinned = root if root is not None else files("galaius.data").joinpath("sigstore-root.json").read_bytes()
        try:
            return cls(bundle=json.loads(lines[0]), root=json.loads(pinned))
        except ValueError as error:
            raise AttestationRefused(f"the attestation is not readable: {error}") from None

    @staticmethod
    def instant(text: str) -> datetime:
        return datetime.fromisoformat(text).astimezone(UTC)

    @classmethod
    def valid_at(cls, window: dict, at: datetime) -> bool:
        return cls.instant(window["start"]) <= at and ("end" not in window or at <= cls.instant(window["end"]))

    def verify(self, name: str, digest: str) -> str:
        """The galaius commit whose `native` run built the file `name` of sha256 `digest`."""
        try:
            return self._verify(name, digest)
        except (KeyError, IndexError, TypeError, ValueError, x509.ExtensionNotFound) as error:
            raise AttestationRefused(f"the attestation is malformed ({type(error).__name__}: {error})") from None

    def _verify(self, name: str, digest: str) -> str:
        if not str(self.bundle.get("mediaType", "")).startswith("application/vnd.dev.sigstore.bundle"):
            raise AttestationRefused("not a Sigstore bundle")
        material, envelope = self.bundle["verificationMaterial"], self.bundle["dsseEnvelope"]
        raw = material["certificate"]["rawBytes"] if "certificate" in material else material["x509CertificateChain"]["certificates"][0]["rawBytes"]
        leaf = x509.load_der_x509_certificate(base64.b64decode(raw))
        entries = [entry for entry in material.get("tlogEntries", []) if entry.get("kindVersion") == {"kind": "dsse", "version": "0.0.1"}]
        if len(entries) != 1:
            raise AttestationRefused("the bundle carries no Rekor entry of its DSSE signature")
        entry = entries[0]
        logged = datetime.fromtimestamp(int(entry["integratedTime"]), UTC)

        def check(key, signature: bytes, data: bytes, what: str) -> None:
            try:
                key.verify(signature, data, ec.ECDSA(hashes.SHA384() if key.curve.key_size > 256 else hashes.SHA256()))
            except (InvalidSignature, AttributeError, TypeError):
                raise AttestationRefused(f"{what}: the signature does not verify") from None

        # Rekor: the log the bundle names, its key pinned and valid when it logged the entry.
        log_id = base64.b64decode(entry["logId"]["keyId"])
        log = next((log for log in self.root["tlogs"] if base64.b64decode(log["logId"]["keyId"]) == log_id), None)
        if log is None or not self.valid_at(log["publicKey"]["validFor"], logged):
            raise AttestationRefused("the bundle's transparency log is not one the pinned Sigstore root trusts at its time")
        rekor = load_der_public_key(base64.b64decode(log["publicKey"]["rawBytes"]))
        body = base64.b64decode(entry["canonicalizedBody"])
        promise = json.dumps({"body": entry["canonicalizedBody"], "integratedTime": int(entry["integratedTime"]),
                              "logID": log_id.hex(), "logIndex": int(entry["logIndex"])}, sort_keys=True, separators=(",", ":")).encode()
        check(rekor, base64.b64decode(entry["inclusionPromise"]["signedEntryTimestamp"]), promise, "Rekor's signed entry timestamp")
        self.check_inclusion(entry["inclusionProof"], body, rekor, check)

        # What Rekor logged is this envelope's signature, by this certificate.
        logged_body = json.loads(body)["spec"]
        payload = base64.b64decode(envelope["payload"])
        signatures = envelope["signatures"]
        if len(signatures) != 1 or hashlib.sha256(payload).hexdigest() != logged_body["payloadHash"]["value"]:
            raise AttestationRefused("Rekor's entry is not of this statement")
        pems = [base64.b64decode(item["verifier"]) for item in logged_body["signatures"] if item["signature"] == signatures[0]["sig"]]
        if len(pems) != 1 or x509.load_pem_x509_certificate(pems[0]) != leaf:
            raise AttestationRefused("Rekor's entry is not this signature by this certificate")

        # Fulcio: the certificate chains to the pinned root and was valid when logged.
        if not leaf.not_valid_before_utc <= logged <= leaf.not_valid_after_utc:
            raise AttestationRefused("Rekor logged the signature outside the certificate's validity")
        for authority in self.root["certificateAuthorities"]:
            chain = [x509.load_der_x509_certificate(base64.b64decode(item["rawBytes"])) for item in authority["certChain"]["certificates"]]
            if not self.valid_at(authority["validFor"], logged):
                continue
            try:
                for child, parent in zip([leaf, *chain], chain):
                    child.verify_directly_issued_by(parent)
                break
            except (ValueError, TypeError, InvalidSignature):
                continue
        else:
            raise AttestationRefused("the certificate does not chain to the pinned Sigstore root")
        usage = leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        if x509.oid.ExtendedKeyUsageOID.CODE_SIGNING not in usage:
            raise AttestationRefused("the certificate is not for code signing")

        # Who: the `native` workflow of public galaius main, through GitHub's token issuer.
        names = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.UniformResourceIdentifier)
        extensions = {extension.oid.dotted_string: extension.value.value for extension in leaf.extensions
                      if isinstance(extension.value, x509.UnrecognizedExtension)}
        if names != [self.identity]:
            raise AttestationRefused(f"the certificate names {names}, not {self.identity}")
        if der_utf8(extensions.get(self.OID_ISSUER, b"")) != self.issuer:
            raise AttestationRefused("the certificate's identity is not GitHub Actions'")
        if der_utf8(extensions.get(self.OID_SOURCE_URI, b"")) != self.repository or der_utf8(extensions.get(self.OID_SOURCE_REF, b"")) != self.ref:
            raise AttestationRefused("the certificate's source is not public galaius main")
        commit = extensions.get(self.OID_WORKFLOW_SHA, b"").decode()
        if not self.SHA.fullmatch(commit) or der_utf8(extensions.get(self.OID_SOURCE_DIGEST, b"")) != commit:
            raise AttestationRefused("the certificate names no single source commit")

        # What: the statement this key signed (DSSE) is about this file, and only it.
        if envelope.get("payloadType") != "application/vnd.in-toto+json":
            raise AttestationRefused("the signed payload is not an in-toto statement")
        kind = envelope["payloadType"].encode()
        authenticated = b"DSSEv1 %d %s %d %s" % (len(kind), kind, len(payload), payload)
        check(leaf.public_key(), base64.b64decode(signatures[0]["sig"]), authenticated, "the statement")
        statement = json.loads(payload)
        if statement.get("_type") != "https://in-toto.io/Statement/v1" or statement.get("predicateType") != "https://slsa.dev/provenance/v1":
            raise AttestationRefused("the statement is not a build provenance")
        if statement.get("subject") != [{"name": name, "digest": {"sha256": digest}}]:
            raise AttestationRefused(f"the statement is about {[item.get('name') for item in statement.get('subject', [])]}, not {name} with these bytes")
        return commit

    @staticmethod
    def check_inclusion(proof: dict, body: bytes, rekor, check) -> None:
        """The entry is in Rekor's tree (RFC 6962 audit path) whose root Rekor signed in its checkpoint (a signed note)."""
        index, size = int(proof["logIndex"]), int(proof["treeSize"])
        node = hashlib.sha256(b"\x00" + body).digest()
        if not 0 <= index < size:
            raise AttestationRefused("the inclusion proof's index is outside its tree")
        last = size - 1
        for sibling in (base64.b64decode(item) for item in proof["hashes"]):
            if last == 0:
                raise AttestationRefused("the inclusion proof is longer than its tree")
            if index % 2 == 1 or index == last:
                node = hashlib.sha256(b"\x01" + sibling + node).digest()
                while index % 2 == 0 and index != 0:
                    index, last = index >> 1, last >> 1
            else:
                node = hashlib.sha256(b"\x01" + node + sibling).digest()
            index, last = index >> 1, last >> 1
        if last != 0 or node != base64.b64decode(proof["rootHash"]):
            raise AttestationRefused("the inclusion proof does not reach its root")
        text, _, signed = proof["checkpoint"]["envelope"].partition("\n\n")
        lines = text.split("\n")
        if len(lines) < 3 or lines[1] != str(size) or lines[2] != proof["rootHash"]:
            raise AttestationRefused("Rekor's checkpoint is not of this tree")
        origin = lines[0].split(" ")[0]
        found = [line.split(" ")[2] for line in signed.splitlines() if line.startswith(f"— {origin} ")]
        if not found:
            raise AttestationRefused("Rekor's checkpoint carries no signature of its own")
        check(rekor, base64.b64decode(found[0])[4:], f"{text}\n".encode(), "Rekor's checkpoint")
