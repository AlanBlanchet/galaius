"""The question itself: one small window on this computer's own screen, with a button that does it and one that does not.

Standard library ONLY, run by its path (`ScreenQuestion`), like the badge beside it (`badge.py`): any Python whose tkinter
can draw on this desktop runs it. It changes nothing: its parent acts on `PRESSED`, and every other end (the other button,
Escape, the window closed, nobody there, a crash) means no.

    python card.py '{"title": …, "said": …, "yes": …, "no": …, "wait_ms": …, "gone_ms": …}'
"""

import json
import sys

#: Exit codes the parent reads (`ScreenQuestion`): the button that does it, no toolkit or display to draw with.
PRESSED, NO_TOOLKIT = 4, 2

GROUND, INK, QUIET, ACCENT, PALE = "#ffffff", "#1b1530", "#5a5470", "#6d28d9", "#ece8f6"


def card(asked: dict) -> int:
    try:
        import tkinter as tk
    except ImportError:
        return NO_TOOLKIT
    try:
        root = tk.Tk()
    except tk.TclError:
        return NO_TOOLKIT
    pressed = [False]

    def press() -> None:
        pressed[0] = True
        root.destroy()

    root.title("Galaius")
    root.resizable(False, False)
    root.attributes("-topmost", True)
    root.configure(background=GROUND, padx=24, pady=20)
    tk.Label(root, text=asked["title"], fg=INK, bg=GROUND, font=("TkDefaultFont", 14, "bold"), justify="left", wraplength=360).pack(anchor="w")
    tk.Label(root, text=asked["said"], fg=QUIET, bg=GROUND, font=("TkDefaultFont", 11), justify="left", wraplength=360).pack(anchor="w", pady=(8, 20))
    row = tk.Frame(root, bg=GROUND)
    row.pack(anchor="e")
    shape = {"font": ("TkDefaultFont", 11, "bold"), "padx": 16, "pady": 8, "relief": "flat", "bd": 0, "highlightthickness": 2, "highlightbackground": GROUND}
    no = tk.Button(row, text=asked["no"], command=root.destroy, fg=INK, bg=PALE, activebackground="#ddd6f0", highlightcolor=ACCENT, **shape)
    no.pack(side="left", padx=(0, 8))
    # Drawn at rest, pressable only once it was there to be read: a click or a key meant for what was under it does nothing.
    yes = tk.Button(row, text=asked["yes"], command=press, state="disabled", fg="#ffffff", bg=ACCENT, disabledforeground="#cdbbee",
                    activeforeground="#ffffff", activebackground="#5b21b6", highlightcolor=INK, **shape)
    yes.pack(side="left")
    root.bind("<Escape>", lambda _event: root.destroy())
    for button in (no, yes):
        button.bind("<Return>", lambda event: event.widget.invoke())
    root.update_idletasks()
    width, height = root.winfo_reqwidth(), root.winfo_reqheight()
    root.geometry(f"+{max((root.winfo_screenwidth() - width) // 2, 0)}+{max((root.winfo_screenheight() - height) // 3, 0)}")
    no.focus_set()  # the button that changes nothing
    root.after(int(asked["wait_ms"]), lambda: yes.configure(state="normal"))
    root.after(int(asked["gone_ms"]), root.destroy)

    def keep_above() -> None:
        root.attributes("-topmost", True)
        root.lift()
        root.after(1000, keep_above)

    keep_above()
    root.update()
    print("up", flush=True)
    root.mainloop()
    return PRESSED if pressed[0] else 0


if __name__ == "__main__":
    sys.exit(card(json.loads(sys.argv[1])))
