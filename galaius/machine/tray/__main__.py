"""`python -m galaius.machine.tray`: the tray icon process (`TrayApp`), apart from the CLI: it loads only what it shows."""

from galaius.machine.tray.native import NativeTray

if __name__ == "__main__":
    NativeTray.begin()
    from galaius.machine.tray.app import TrayApp

    raise SystemExit(TrayApp.main())
