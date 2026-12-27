"""Who may watch this computer, decided on it (`galaius.desktop.screen.trust`).

Threat review 2026-10-23 (binding): « Each session = an offer signed by that passkey … The runner
checks the signature itself and ignores the server's say-so. » These pin it with a software
passkey that builds the exact bytes a browser's authenticator signs (WebAuthn authenticator data +
client data JSON, ECDSA P-256): an offer opens only under a passkey this computer trusts, every
way the server could bend one is refused, and both ends derive the same session keys — so what the
server relays it can neither read, forge nor replay.
"""

import contextlib
import hashlib
import threading
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from galaius_core import (
    SCREEN_PROOF_LABEL,
    ScreenAssertion,
    ScreenOffer,
    ScreenSealed,
    b64url,
    unb64url,
)

from galaius.desktop.screen.switch import ScreenSwitch
from galaius.desktop.screen.trust import (
    ScreenEnd,
    ScreenGate,
    ScreenIdentity,
    ScreenRefused,
    ScreenTrustFile,
    new_nonce,
)
from tests.support.screen import MACHINE, ORIGIN, SoftPasskey, Viewer


@pytest.fixture
def gate(tmp_path) -> ScreenGate:
    return ScreenGate(MACHINE, f"{ORIGIN}/plateform", ScreenTrustFile(tmp_path / "screen-passkeys.json"))


def test_a_trusted_passkey_opens_and_both_ends_hold_the_same_keys_that_refuse_a_replay(gate, tmp_path) -> None:
    phone, viewer = SoftPasskey(), Viewer()
    gate.trust.pin(phone.passkey)
    text = viewer.offer()
    admitted = gate.admit(text, phone.assert_(text), switch_on=True)
    assert admitted.passkey.credential_id == phone.credential_id

    from_pc, to_pc = viewer.keys(b64url(admitted.keys.pc_key), ScreenOffer.challenge(text))
    frame = admitted.keys.seal(b"\x01picture")
    assert from_pc.decrypt(frame.iv("pc"), frame.data, admitted.session.bytes) == b"\x01picture"
    act = ScreenSealed(session=admitted.session, seq=1, data=b"")
    act = act.model_copy(update={"data": to_pc.encrypt(act.iv("viewer"), b'{"ack":1}', admitted.session.bytes)})
    assert admitted.keys.open(act) == b'{"ack":1}'
    with pytest.raises(ScreenRefused, match="replayed"):
        admitted.keys.open(act)
    forged = ScreenSealed(session=admitted.session, seq=2, data=act.data)
    with pytest.raises(ScreenRefused, match="not sealed"):
        admitted.keys.open(forged)
    # Threat review r2: a relay that drops ONE act (an Escape before typed text) must not go unseen.
    skipped = ScreenSealed(session=admitted.session, seq=3, data=b"")
    skipped = skipped.model_copy(update={"data": to_pc.encrypt(skipped.iv("viewer"), b'{"ack":2}', admitted.session.bytes)})
    with pytest.raises(ScreenEnd, match="lost on the way") as ended:
        admitted.keys.open(skipped)
    assert ended.value.refusal == "message_lost"

    # The browser pins `identity` and checks the proof as WebCrypto does (raw r||s).
    identity = ScreenIdentity(tmp_path / "screen-identity.pem")
    proof = unb64url(identity.prove(admitted.challenge, admitted.keys.pc_key, admitted.session))
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64url(identity.public))
    public.verify(encode_dss_signature(int.from_bytes(proof[:32], "big"), int.from_bytes(proof[32:], "big")),
                  SCREEN_PROOF_LABEL + admitted.challenge + admitted.keys.pc_key + admitted.session.bytes, ec.ECDSA(hashes.SHA256()))
    assert ScreenIdentity(tmp_path / "screen-identity.pem").public == identity.public  # kept, never re-made
    # What `galaius screen on` prints and the browser shows at its first pin, so he compares them once.
    assert identity.fingerprint == " ".join(hashlib.sha256(unb64url(identity.public)).hexdigest()[i:i + 4] for i in range(0, 32, 4))


def _bent(case: str, phone: SoftPasskey, viewer: Viewer) -> tuple[str, ScreenAssertion, bool]:
    """One way an offer reaching this computer differs from what its owner's passkey signed."""
    if case == "switch off":
        text = viewer.offer()
        return text, phone.assert_(text), False
    if case == "another computer":
        text = viewer.offer(machine=uuid4())
        return text, phone.assert_(text), True
    if case == "another page":
        text = viewer.offer(origin="https://evil.example")
        return text, phone.assert_(text, origin="https://evil.example"), True
    if case == "longer than 30 minutes":
        text = viewer.offer(minutes=90)
        return text, phone.assert_(text), True
    if case == "expired":
        text = viewer.offer(minutes=-1)
        return text, phone.assert_(text), True
    if case == "offer changed after signing":
        signed = viewer.offer()
        return signed.replace('"view"', '"control"'), phone.assert_(signed), True
    if case == "not verified on the device":
        text = viewer.offer()
        return text, phone.assert_(text, flags=0x01), True
    if case == "another site's passkey":
        other = SoftPasskey(rp_id="evil.example")
        other.key, other.credential_id = phone.key, phone.credential_id
        text = viewer.offer()
        return text, other.assert_(text), True
    if case == "unknown passkey":
        stranger = SoftPasskey()
        text = viewer.offer()
        return text, stranger.assert_(text, new=True), True
    raise AssertionError(case)


@pytest.mark.parametrize("case", ["switch off", "another computer", "another page", "longer than 30 minutes", "expired",
                                  "offer changed after signing", "not verified on the device", "another site's passkey", "unknown passkey"])
def test_an_offer_the_owner_did_not_sign_for_this_computer_now_is_refused(gate, case) -> None:
    phone = SoftPasskey()
    gate.trust.pin(phone.passkey)
    text, assertion, switch_on = _bent(case, phone, Viewer())
    with pytest.raises(ScreenRefused):
        gate.admit(text, assertion, switch_on=switch_on)
    assert [key.credential_id for key in gate.trust.read().trusted] == [phone.credential_id]


def test_one_press_opens_one_session_and_a_new_passkey_waits_for_the_owner_here(gate) -> None:
    phone, laptop, viewer = SoftPasskey(), SoftPasskey(), Viewer()
    gate.trust.pin(phone.passkey)
    text = viewer.offer(nonce=new_nonce())
    gate.admit(text, phone.assert_(text), switch_on=True)
    with pytest.raises(ScreenRefused, match="already used"):
        gate.admit(text, phone.assert_(text), switch_on=True)

    text = viewer.offer()
    with pytest.raises(ScreenRefused, match="galaius screen trust"):
        gate.admit(text, laptop.assert_(text, new=True), switch_on=True)
    assert [key.credential_id for key in gate.trust.read().pending] == [laptop.credential_id]
    gate.trust.trust(laptop.credential_id[:6])
    text = viewer.offer()
    assert gate.admit(text, laptop.assert_(text), switch_on=True).passkey.credential_id == laptop.credential_id


def _spoiled(path, how: str) -> None:
    """One way a list that held a device stops reading as one."""
    if how == "cut short":
        path.write_text(path.read_text()[:20])
    elif how == "empty":
        path.write_text("")
    elif how == "not a list of devices":
        path.write_text('{"trusted": "all"}')
    elif how == "readable by others":
        path.chmod(0o644)
    elif how == "a link":
        path.symlink_to(path.rename(path.with_name("elsewhere.json")))


@pytest.mark.parametrize("how", ["cut short", "empty", "not a list of devices", "readable by others", "a link"])
def test_a_list_that_does_not_read_lets_nobody_in_and_is_left_as_it_is(gate, how) -> None:
    """An unreadable list refuses every device and every change, and keeps its bytes."""
    phone, stranger, viewer = SoftPasskey(), SoftPasskey(), Viewer()
    gate.trust.pin(phone.passkey)
    _spoiled(gate.trust.path, how)
    left = gate.trust.path.lstat(), gate.trust.path.read_bytes()
    for key in (stranger, phone):
        text = viewer.offer()
        with pytest.raises(ScreenRefused, match="cannot be read"):
            gate.admit(text, key.assert_(text, new=True), switch_on=True)
    for change in (lambda: gate.trust.pin(stranger.passkey), lambda: gate.trust.offered(stranger.passkey),
                   lambda: gate.trust.trust(phone.credential_id), lambda: gate.trust.forget(phone.credential_id), lambda: gate.trust.counted(phone.credential_id, 7)):
        with pytest.raises(ScreenRefused, match="cannot be read"):
            change()
    after = gate.trust.path.lstat()
    assert (after.st_ino, after.st_mtime_ns, after.st_mode) == (left[0].st_ino, left[0].st_mtime_ns, left[0].st_mode) and gate.trust.path.read_bytes() == left[1]


@pytest.mark.parametrize("before", ["never one", "list gone", "all forgotten"])
def test_with_no_device_trusted_the_next_one_waits_for_the_owner_here(gate, before) -> None:
    phone, stranger, viewer = SoftPasskey(), SoftPasskey(), Viewer()
    if before != "never one":
        gate.trust.pin(phone.passkey)
        gate.trust.path.unlink() if before == "list gone" else gate.trust.forget(phone.credential_id)
    text = viewer.offer()
    with pytest.raises(ScreenRefused, match="galaius screen trust"):
        gate.admit(text, stranger.assert_(text, new=True), switch_on=True)
    listed = gate.trust.read()
    assert not listed.trusted and [key.credential_id for key in listed.pending] == [stranger.credential_id]
    gate.trust.trust(stranger.credential_id[:12])
    text = viewer.offer()
    gate.admit(text, stranger.assert_(text), switch_on=True)


def test_a_passkey_whose_signature_does_not_verify_never_waits(gate) -> None:
    phone, forger, viewer = SoftPasskey(), SoftPasskey(), Viewer()
    text = viewer.offer()
    forged = forger.assert_(text).model_copy(update={"credential_id": phone.credential_id, "passkey": phone.passkey})
    with pytest.raises(ScreenRefused, match="does not verify"):
        gate.admit(text, forged, switch_on=True)
    assert not gate.trust.path.exists()


def test_the_commands_say_the_list_cannot_be_read_and_name_the_file(gate, monkeypatch, capsys) -> None:
    from galaius.cli.commands import screen

    gate.trust.pin(SoftPasskey().passkey)
    gate.trust.path.write_text("{")
    folder = gate.trust.path.parent
    monkeypatch.setattr(screen, "ScreenTrustFile", lambda: gate.trust)
    monkeypatch.setattr(screen, "ScreenSwitch", lambda: ScreenSwitch(folder / "screen.json"))
    monkeypatch.setattr(screen, "ScreenIdentity", lambda: ScreenIdentity(folder / "id.pem"))
    screen.screen_status()
    said = capsys.readouterr().out
    assert "cannot be read, so nobody is let in" in said and str(gate.trust.path) in said and "none yet" not in said
    for command in (screen.screen_trust, screen.screen_forget):
        with pytest.raises(SystemExit, match="cannot be read"):
            command("abc")
    assert gate.trust.path.read_text() == "{"



@pytest.mark.parametrize("asks", ["its own offer", "another device's offer"])
def test_a_device_being_forgotten_never_comes_back(gate, monkeypatch, asks) -> None:
    """`forget` runs here while an offer is between its read of the list and its write: whichever is first, the device is out."""
    phone, laptop, viewer = SoftPasskey(), SoftPasskey(), Viewer()
    gate.trust.pin(phone.passkey)
    gate.trust.pin(laptop.passkey)
    asking = phone if asks == "its own offer" else SoftPasskey()
    here = ScreenTrustFile(gate.trust.path)   # the command's own process
    forgetting = threading.Thread(target=here.forget, args=(phone.credential_id,))
    write = ScreenTrustFile.write

    def slow(self, trust):
        if self is gate.trust and not forgetting.ident:
            forgetting.start()
            forgetting.join(0.5)   # it lands now, or waits for this write
        return write(self, trust)
    monkeypatch.setattr(ScreenTrustFile, "write", slow)
    text = viewer.offer()
    with contextlib.suppress(ScreenRefused):
        gate.admit(text, asking.assert_(text, new=True, counter=5), switch_on=True)
    assert forgetting.ident
    forgetting.join(10)
    assert [key.credential_id for key in gate.trust.read().trusted] == [laptop.credential_id]


def test_a_device_forgotten_while_its_offer_is_checked_opens_nothing(gate, monkeypatch) -> None:
    phone, viewer = SoftPasskey(), Viewer()
    gate.trust.pin(phone.passkey)
    verify = ScreenGate._verify

    def forgotten_meanwhile(self, *asked):
        counter = verify(self, *asked)
        gate.trust.forget(phone.credential_id)
        return counter
    monkeypatch.setattr(ScreenGate, "_verify", forgotten_meanwhile)
    text = viewer.offer()
    with pytest.raises(ScreenRefused) as refused:
        gate.admit(text, phone.assert_(text), switch_on=True)
    assert refused.value.refusal.reason == "passkey_unknown" and not gate.trust.read().trusted
