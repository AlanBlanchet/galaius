"""`scripts/authenticode.py` with `scripts/desktop.py windows`: with a signing backend, every Windows program file the desktop
installer carries (the program, the NSIS plugins it unpacks, its uninstaller, the installer itself) is signed where it is
built, and `check` finds none left unsigned; without one, nothing is signed, nothing fails, and `check` names each.

The backend here is a throwaway self-signed certificate (PKCS12) made by this test. Needs NSIS 3.08+ (makensis, or
NSISDIR beside it), 7-Zip, Java, the jsign jar (`GALAIUS_JSIGN_JAR`, else ~/.cache/galaius-tests/jsign-7.6.jar) and
DigiCert's public timestamp server; `osslsigncode`, when present, verifies each signature against that certificate."""

import importlib.util
import os
import shutil
import struct
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.request import urlopen

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from tests.support.paths import REPO


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


authenticode = _load("authenticode")
desktop = _load("desktop")
AT = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
JSIGN = Path(os.environ.get("GALAIUS_JSIGN_JAR", Path.home() / ".cache" / "galaius-tests" / "jsign-7.6.jar"))


def windows_program(payload: bytes = b"galaius") -> bytes:
    """The smallest PE32 jsign signs: DOS stub, COFF header, optional header (16 data directories), one section."""
    dos = b"MZ" + b"\0" * 58 + struct.pack("<I", 0x40)
    coff = b"PE\0\0" + struct.pack("<HHIIIHH", 0x14C, 1, 0, 0, 0, 0xE0, 0x0102)
    optional = struct.pack("<HBBIIIIIIIIIHHHHHHIIIIHHIIIIII", 0x10B, 1, 0, 0x200, 0, 0, 0x1000, 0x1000, 0x2000, 0x400000, 0x1000, 0x200,
                           4, 0, 0, 0, 4, 0, 0, 0x2000, 0x200, 0, 2, 0, 0x100000, 0x1000, 0x100000, 0x1000, 0, 16) + b"\0" * 128
    section = struct.pack("<8sIIIIIIHHI", b".text", 0x200, 0x1000, 0x200, 0x200, 0, 0, 0, 0, 0x60000020)
    head = dos + coff + optional + section
    return head + b"\0" * (0x200 - len(head)) + payload.ljust(0x200, b"\0")


def test_a_program_file_is_read_by_content_and_unsigned_until_its_certificate_table_holds_a_signature():
    program = windows_program()
    assert authenticode.portable(program) and not authenticode.signed(program)
    assert not authenticode.portable(b"MZ not a program" + b"\0" * 100) and not authenticode.portable(b"#!/bin/sh\n")


def test_a_backend_named_without_its_credential_or_jar_is_refused_never_quietly_unsigned(tmp_path):
    assert authenticode.Signer.from_environment({}).config == {}
    assert authenticode.Signer.from_environment({"GALAIUS_SIGN_STORETYPE": "none"}).backend == "NONE"
    with pytest.raises(authenticode.Refused, match="STOREPASS"):
        authenticode.Signer.from_environment({"GALAIUS_SIGN_STORETYPE": "TRUSTEDSIGNING"})
    with pytest.raises(authenticode.Refused, match="jsign jar"):
        authenticode.Signer.from_environment({"GALAIUS_SIGN_STORETYPE": "ESIGNER", "GALAIUS_SIGN_STOREPASS": "x",
                                              "GALAIUS_JSIGN_JAR": str(tmp_path / "missing.jar")})


def _makensis() -> str:
    makensis = shutil.which("makensis")
    if makensis is None or authenticode._seven_zip() is None:
        pytest.skip("needs makensis (NSIS 3.08+) and 7-Zip")
    return makensis


@pytest.fixture(scope="module")
def jsign() -> Path:
    if not JSIGN.is_file() or not shutil.which("java"):
        pytest.skip(f"needs java and the jsign jar at {JSIGN} (GALAIUS_JSIGN_JAR)")
    try:
        urlopen(authenticode.TIMESTAMP, timeout=5)
    except OSError as error:
        if not hasattr(error, "code"):  # any HTTP answer means reachable
            pytest.skip(f"the timestamp server {authenticode.TIMESTAMP} is unreachable")
    return JSIGN


@pytest.fixture
def credential(tmp_path: Path) -> tuple[dict[str, str], Path]:
    """A throwaway code-signing certificate as the PKCS12 backend's environment, and its certificate (PEM)."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Galaius test signer")])
    now = datetime.now(UTC)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=2))
                   .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CODE_SIGNING]), critical=False).sign(key, hashes.SHA256()))
    store = tmp_path / "signer.p12"
    store.write_bytes(pkcs12.serialize_key_and_certificates(b"test", key, certificate, None, serialization.BestAvailableEncryption(b"secret")))
    pem = tmp_path / "signer.pem"
    pem.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    return {"GALAIUS_SIGN_STORETYPE": "PKCS12", "GALAIUS_SIGN_KEYSTORE": str(store), "GALAIUS_SIGN_STOREPASS": "secret",
            "GALAIUS_SIGN_ALIAS": "test", "GALAIUS_JSIGN_JAR": str(JSIGN)}, pem


def test_without_a_backend_the_installer_builds_unsigned_and_check_names_every_program_file_in_it(tmp_path):
    program = tmp_path / "galaius-window.exe"
    program.write_bytes(windows_program())
    built = desktop.windows(program, REPO / "LICENSE", AT, tmp_path / "out", _makensis(), authenticode.Signer({}))
    missing = authenticode.unsigned([built])
    assert str(built) in missing and f"{built}!galaius-desktop.exe" in missing
    assert any(line.startswith(f"{built}!$PLUGINSDIR/") for line in missing), "the plugins the installer unpacks"


class KeepingSigner(authenticode.Signer):
    """The configured signer, whose NSIS hook also copies each file it signed into `GALAIUS_TEST_KEEP` (the uninstaller
    NSIS writes exists only there: 7-Zip lists it empty)."""

    def command(self) -> list[str]:
        hook = Path(os.environ["GALAIUS_TEST_KEEP"]).with_name("keep.py")
        hook.write_text(f"import shutil, sys\nsys.path.insert(0, {str(REPO / 'scripts')!r})\nimport authenticode\n"
                        "code = authenticode.main(['sign', sys.argv[2]])\nshutil.copy(sys.argv[2], sys.argv[1])\nsys.exit(code)\n")
        return [*authenticode.Signer.command(self)[:1], str(hook), os.environ["GALAIUS_TEST_KEEP"]]


def test_with_a_backend_every_program_file_in_the_installer_is_signed_its_uninstaller_too(tmp_path, jsign, credential, monkeypatch):
    environment, pem = credential
    for key, value in {**environment, "GALAIUS_TEST_KEEP": str(tmp_path / "uninstaller.exe")}.items():
        monkeypatch.setenv(key, value)
    program = tmp_path / "galaius-window.exe"
    program.write_bytes(windows_program())
    configured = authenticode.Signer.from_environment()
    built = desktop.windows(program, REPO / "LICENSE", AT, tmp_path / "out", _makensis(), KeepingSigner(configured.config, configured.jar))
    assert program.read_bytes() == windows_program(), "the built program stays as built (and attested): its copy is signed"
    assert authenticode.unsigned([built]) == [], "the installer, its program, its plugins"
    inside = tmp_path / "inside"
    subprocess.run([authenticode._seven_zip(), "x", "-y", f"-o{inside}", str(built)], check=True, stdout=subprocess.DEVNULL)
    files = {str(path.relative_to(inside)) for path in authenticode.programs(inside)}
    assert {"galaius-desktop.exe", "$PLUGINSDIR/nsDialogs.dll", "$PLUGINSDIR/System.dll"} <= files
    uninstaller = tmp_path / "uninstaller.exe"
    assert authenticode.signed(uninstaller.read_bytes()), "NSIS packed the uninstaller signed by its !uninstfinalize hook"
    osslsigncode = shutil.which("osslsigncode")
    for path in [built, uninstaller, *authenticode.programs(inside)] if osslsigncode else []:
        done = subprocess.run([osslsigncode, "verify", "-CAfile", str(pem), "-in", str(path)], check=False, capture_output=True, text=True)
        assert done.returncode == 0 and "Signature verification: ok" in done.stdout, (path, done.stdout[-400:])


def test_a_hook_that_fails_to_sign_fails_the_build_never_an_unsigned_uninstaller_packed(tmp_path, monkeypatch):
    monkeypatch.setenv("GALAIUS_SIGN_STORETYPE", "PKCS12")    # the hook reads a backend it cannot use: no credential
    program = tmp_path / "galaius-window.exe"
    program.write_bytes(windows_program())
    nothing_else = authenticode.Signer({"STORETYPE": "PKCS12"}, tmp_path / "jsign.jar")
    monkeypatch.setattr(authenticode.Signer, "sign", lambda self, files: list(files))   # plugins and program "signed" by no one
    with pytest.raises(subprocess.CalledProcessError):
        desktop.windows(program, REPO / "LICENSE", AT, tmp_path / "out", _makensis(), nothing_else)
