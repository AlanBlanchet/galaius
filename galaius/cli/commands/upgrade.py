"""`galaius upgrade`: what runs, what is installed, and the local controls over automatic upgrades."""

import sys
import time
from pathlib import Path

from cyclopts import App

from galaius.config.user import UserConfig
from galaius.upgrade.check import UpgradeCheck
from galaius.upgrade.desktop_app import DesktopApp
from galaius.upgrade.extension import EditorExtension
from galaius.upgrade.native import NativeProgram
from galaius.upgrade.store import Runtime, RuntimeStore

upgrade_app = App(name="upgrade", help="Automatic upgrades: status, check now, pin, turn off, go back.")


@upgrade_app.default
def upgrade_status() -> None:
    """Which runtime every long-lived process follows, what is installed, and the last events."""
    check = UpgradeCheck.configured()
    store, config = check.store, check.config
    pointer = store.pointer()
    print(f"Active runtime:   {store.active().label()}  ({store.active().path})")
    if pointer.previous is not None:
        print(f"Previous runtime: {Runtime(path=pointer.previous).label()}")
    if pointer.floor is not None:
        print(f"Newest ever run:  {pointer.floor.label()} (older releases are refused)")
    state = "on" if config.auto_upgrade else "off"
    pin = config.upgrade_pin.strip()
    held = "" if not pin else f", holding build {pin}" if UpgradeCheck.pin_pattern.fullmatch(pin) else f", pin {pin!r} ignored (not a commit)"
    print(f"Automatic:        {state}" + held + f", every {config.upgrade_check_seconds} s from {UpgradeCheck.server() or ('GitHub' if config.upgrade_github else 'no server')}")
    wait = store.next_check() - time.time()
    print(f"Next check:       {'due now' if wait <= 0 else f'in {wait:.0f} s'}")
    if pointer.failed:
        print(f"Failed builds:    {len(pointer.failed)} (never tried again)")
    for event in store.events(8):
        print(f"  {event.at:%Y-%m-%d %H:%M:%S} {event.kind:<11} {event.text}")


@upgrade_app.command(name="check")
def upgrade_check(background: bool = False) -> None:
    """Check for a newer signed release now; install and activate it when there is one."""
    check = UpgradeCheck.configured()
    outcome = check.run()
    if not background:
        print(outcome)
        return
    # Compiling takes minutes: the unattended check does it, never one a person is waiting on.
    NativeProgram(store=check.store, enabled=check.config.native_build, server=UpgradeCheck.server()).ensure()
    check.store.follow(check.store.active())   # the native program just built, or `native_commands` changed since
    # The desktop app, where there is one: its later version, proven here, set up in the person's own folder.
    DesktopApp(store=check.store, server=UpgradeCheck.server()).ensure()
    # The editor's extension, where there is one: the active release's, in place of an older one (`galaius upgrade off` stops it).
    EditorExtension(store=check.store, enabled=check.config.auto_upgrade, server=UpgradeCheck.server()).ensure()


@upgrade_app.command(name="desktop")
def upgrade_desktop() -> None:
    """Set up the desktop app's later version now, when the server offers one that proves itself (no password)."""
    check = UpgradeCheck.configured()
    said = DesktopApp(store=check.store, server=UpgradeCheck.server()).ensure()
    print(said or "The desktop app is current here, or this computer has none.")
    if said is not None and " set up in " not in said:
        sys.exit(1)


@upgrade_app.command(name="extension")
def upgrade_extension() -> None:
    """Put this release's VS Code extension in place of an older one now, when the server offers one that proves itself."""
    check = UpgradeCheck.configured()
    said = EditorExtension(store=check.store, server=UpgradeCheck.server()).ensure()
    print(said or "The VS Code extension is at this version here, or this computer's editor has none.")
    if said is not None and " installée dans " not in said:
        sys.exit(1)


@upgrade_app.command(name="use")
def upgrade_use(runtime: Path | None = None) -> None:
    """Make an installed runtime active and hold it (older ones too: your choice, recorded;
    `galaius upgrade pin` with no argument lets releases move it again). No argument: list them."""
    store = RuntimeStore.default()
    installed = sorted((path for path in store.root.iterdir() if Runtime(path=path).receipt() is not None), key=lambda path: path.name) if store.root.is_dir() else []
    if runtime is None:
        for path in installed:
            print(f"{'*' if path == store.active().path else ' '} {Runtime(path=path).label():<40} {path}")
        return
    chosen = Runtime(path=runtime.expanduser().resolve())
    if not chosen.usable() or not (chosen.path.is_relative_to(store.root.resolve()) or chosen.path == Runtime.own().path):
        print(f"{chosen.path} is not a runtime of this computer's store (run: galaius upgrade use)", file=sys.stderr)
        raise SystemExit(1)
    store.activate(chosen, explicit=True)
    build = chosen.order()
    if build is not None:
        UserConfig.set("GALAIUS_UPGRADE_PIN", build.commit)
    print(f"{chosen.label()} is active" + (f" and held (pin {build.commit[:7]})" if build is not None else "") + "; running processes move to it at their next quiet moment")


@upgrade_app.command(name="off")
def upgrade_off() -> None:
    """Stop checking for releases on this computer (what is installed keeps running)."""
    UserConfig.set("GALAIUS_AUTO_UPGRADE", "false")
    print("Automatic upgrades are off on this computer.")


@upgrade_app.command(name="on")
def upgrade_on() -> None:
    UserConfig.set("GALAIUS_AUTO_UPGRADE", "true")
    RuntimeStore.default().schedule(0)
    print("Automatic upgrades are on; checking within a few seconds.")


@upgrade_app.command(name="pin")
def upgrade_pin(commit: str | None = None) -> None:
    """Hold this computer on one build, named by its commit (7+ hex characters, shown by
    `galaius upgrade`): installed when the server offers it, older than what ran here too (your
    choice, recorded); until then the running build stays. No argument: unpin."""
    if commit:
        if not UpgradeCheck.pin_pattern.fullmatch(commit):
            print(f"{commit!r} is not a commit: 7 to 40 lowercase hex characters, as `galaius upgrade` shows them", file=sys.stderr)
            raise SystemExit(2)
        UserConfig.set("GALAIUS_UPGRADE_PIN", commit)
    else:
        UserConfig.unset("GALAIUS_UPGRADE_PIN")
    RuntimeStore.default().schedule(0)
    print(f"Pinned to {commit}." if commit else "Unpinned: the newest signed release is used.")
