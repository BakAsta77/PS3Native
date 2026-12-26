"""PS3Native desktop app (Windows/Linux/macOS, Python + Tkinter).

Builds per-game guest.dylib + data folder from a supported PS3 dump.
Signing/installing is done by external apps (Impactor, Sideloadly,
AltStore/SideStore, ESign) -- this app never handles Apple IDs.
"""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parent
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(ROOT / "builder"))

import guest_build  # noqa: E402

BG, CARD, TEXT, MUTED, ACCENT = "#0b0e14", "#151a24", "#f2f4f8", "#9aa4b2", "#e8b34b"


def run_cli(argv: list[str]) -> int:
    if argv and argv[0] == "doctor":
        print(json.dumps(guest_build.doctor(), indent=2))
        return 0
    if argv and argv[0] == "build":
        # build <iso> [profile] -- full pipeline, resumable
        if len(argv) < 2:
            print("usage: ps3native_app.py build <game.iso> [profile.json]")
            return 2
        import pipeline
        profile = Path(argv[2]) if len(argv) > 2 else ROOT / "profiles" / "BLES00758.json"
        try:
            manifest = pipeline.build_game(
                Path(argv[1]), profile,
                APP_DIR / "work", APP_DIR / "output")
        except pipeline.PipelineBlocked as exc:
            print(f"BLOCKED: {exc}")
            return 1
        print(json.dumps(manifest, indent=2))
        return 0
    if argv and argv[0] == "demo":
        out = Path(argv[1]) if len(argv) > 1 else APP_DIR / "output" / "guest.dylib"
        guest_build.compile_guest([APP_DIR / "demo" / "guest_demo.c"], out)
        return 0
    return gui()


def gui() -> int:
    import tkinter as tk
    from tkinter import filedialog, scrolledtext

    root = tk.Tk()
    root.title("PS3Native")
    root.geometry("860x560")
    root.configure(bg=BG)

    tk.Label(root, text="PS3Native", font=("Segoe UI", 30, "bold"),
             fg=TEXT, bg=BG).pack(anchor="w", padx=28, pady=(24, 0))
    tk.Label(root, text="PS3 games → native iOS  •  guest.dylib + data folder  •  sign with your favourite external app",
             font=("Segoe UI", 11), fg=MUTED, bg=BG).pack(anchor="w", padx=28, pady=(2, 16))

    log = scrolledtext.ScrolledText(root, bg=CARD, fg=TEXT, insertbackground=TEXT,
                                    font=("Consolas", 10), relief="flat", height=16)
    log.pack(fill="both", expand=True, padx=28, pady=(0, 16))

    def say(msg: str) -> None:
        root.after(0, lambda: (log.insert("end", msg + "\n"), log.see("end")))

    busy = threading.Lock()

    def work(fn) -> None:
        # One job at a time: parallel builds would fight over the same
        # work/output dirs and double-compile memory-heavy guest chunks.
        if not busy.acquire(blocking=False):
            say("Already working — wait for the current job to finish.")
            return
        def run() -> None:
            try:
                _guard(fn)
            finally:
                busy.release()
        threading.Thread(target=run, daemon=True).start()

    def _guard(fn) -> None:
        try:
            fn()
        except Exception as exc:  # surface, never crash the window
            say(f"ERROR: {exc}")

    def do_doctor() -> None:
        say(json.dumps(guest_build.doctor(), indent=2))

    def do_demo() -> None:
        out = APP_DIR / "output" / "guest.dylib"
        guest_build.compile_guest([APP_DIR / "demo" / "guest_demo.c"], out, log=say)
        say("Demo guest.dylib built. This proves clang+lld → arm64 iOS dylib "
            "on this machine, no Apple SDK.")

    def do_inspect_iso() -> None:
        path = filedialog.askopenfilename(title="Choose decrypted PS3 ISO",
                                          filetypes=[("PS3 ISO", "*.iso"), ("All", "*.*")])
        if not path:
            return
        def run() -> None:
            import ps3native_builder as b
            say(json.dumps(b.inspect_iso(Path(path)), indent=2, default=str))
        work(run)

    def do_build_game() -> None:
        path = filedialog.askopenfilename(title="Choose decrypted PS3 ISO",
                                          filetypes=[("PS3 ISO", "*.iso"), ("All", "*.*")])
        if not path:
            return
        def run() -> None:
            import pipeline
            try:
                manifest = pipeline.build_game(
                    Path(path), ROOT / "profiles" / "BLES00758.json",
                    APP_DIR / "work", APP_DIR / "output", log=say)
            except pipeline.PipelineBlocked as exc:
                say(f"BLOCKED: {exc}")
                return
            say(f"Build complete: {manifest['titleId']} guest.dylib "
                f"({manifest['guestBytes']} bytes) + data folder in "
                f"{APP_DIR / 'output' / manifest['titleId']}")
            say("Sign/install with your external signing app — see INSTALL.txt.")
        work(run)

    bar = tk.Frame(root, bg=BG)
    bar.pack(fill="x", padx=28, pady=(0, 24))
    for label, fn, primary in [
        ("▶  Build game from ISO…", do_build_game, True),
        ("Build demo guest.dylib", lambda: work(do_demo), False),
        ("Check tools (doctor)", lambda: work(do_doctor), False),
        ("Inspect PS3 ISO…", do_inspect_iso, False),
    ]:
        tk.Button(bar, text=label, command=fn, relief="flat", cursor="hand2",
                  font=("Segoe UI", 12, "bold" if primary else "normal"),
                  bg=ACCENT if primary else CARD,
                  fg="#14100a" if primary else TEXT,
                  activebackground=ACCENT, padx=18, pady=10).pack(side="left", padx=(0, 10))

    say("Welcome. Build game from ISO runs inspect → extract → verify → lift → compile → package (resumable).")
    say("Supported proof title: Bakugan BLES00758 (Europe). Bring your own dump.")
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(sys.argv[1:]))
