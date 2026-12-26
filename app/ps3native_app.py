"""PS3Native desktop app (Windows/Linux/macOS, Python + Tkinter).

Builds per-game guest.dylib + data folder from a supported PS3 dump.
Signing/installing is done by external apps (Impactor, Sideloadly,
AltStore/SideStore, ESign) -- this app never handles Apple IDs.

Design: cinematic dark hero, one dominant gold accent, spacing tokens
(8/16/24/32), one huge primary Build action, stage tracker as the
signature element. Pure-stdlib Tkinter; stage parsing below is pure
functions so it is unit-testable without a display.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
import sys
import threading
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parent
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(ROOT / "builder"))

import guest_build  # noqa: E402

# --- design tokens ----------------------------------------------------
BG = "#070a12"        # deep navy-black hero background
BG2 = "#0b0f1a"       # panel wash
CARD = "#121826"      # card surface
CARD_HOVER = "#1a2236"
BORDER = "#232d45"
TEXT = "#f4f6fb"
MUTED = "#97a3ba"
FAINT = "#5d6a84"
ACCENT = "#e8b34b"    # gold, the one sharp accent
ACCENT_HOVER = "#f2c465"
ACCENT_INK = "#191204"
GREEN = "#4ade80"
RED = "#f87171"
AMBER = "#fbbf24"
BLUE = "#7dd3fc"

STAGES = ["inspect", "extract", "verify", "decrypt", "lift",
          "compile", "package"]
STAGE_LABELS = {s: s.capitalize() for s in STAGES}
# Log fragments that mean "this stage just finished" even before the
# next stage's first line arrives.
_DONE_HINTS = ("already done", "up to date", "skipping", "match",
               "ready", "files,", "source file(s)", "done:")
_STAGE_RE = re.compile(r"^\[(\w+)\]")


def parse_stage(line: str) -> str | None:
    """Pipeline stage named by a log line prefix, or None."""
    m = _STAGE_RE.match(line.strip())
    if m and m.group(1) in STAGES:
        return m.group(1)
    return None


def classify_line(line: str) -> str:
    """Log colour class: blocked/error/success/command/stage/info."""
    s = line.strip()
    if s.startswith("BLOCKED"):
        return "blocked"
    if s.startswith("ERROR") or "Traceback" in s:
        return "error"
    if s.startswith("Build complete") or s.startswith("[package] done"):
        return "success"
    if s.startswith("$ "):
        return "command"
    if parse_stage(s):
        return "stage"
    return "info"


class StageTracker:
    """pending/active/done/blocked per stage, driven by log lines."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.states = {s: "pending" for s in STAGES}
        self.current: str | None = None

    def feed(self, line: str) -> dict[str, str]:
        kind = classify_line(line)
        if kind in ("blocked", "error"):
            # Blame the active stage; if it already finished (e.g.
            # verify passed, decrypt blocked before logging), blame
            # the first unfinished stage instead of un-done-ing it.
            target = self.current
            if target is None or self.states[target] == "done":
                target = self._first_unfinished() or target
            if target:
                self.states[target] = "blocked"
            return dict(self.states)
        if kind == "success":
            self.states = {s: "done" for s in STAGES}
            self.current = None
            return dict(self.states)
        stage = parse_stage(line)
        if stage is None:
            return dict(self.states)
        idx = STAGES.index(stage)
        for earlier in STAGES[:idx]:        # reaching a stage proves
            if self.states[earlier] != "blocked":   # earlier ones ran
                self.states[earlier] = "done"
        self.current = stage
        done = any(h in line for h in _DONE_HINTS)
        # "[extract] extracting…" / "[lift] lifting…" are starts, not
        # finishes, even though they contain no done-hint; the summary
        # line that follows carries one.
        self.states[stage] = "done" if done else "active"
        if done:
            self.current = stage  # blocked next still blames this stage
        return dict(self.states)

    def _first_unfinished(self) -> str | None:
        for s in STAGES:
            if self.states[s] in ("pending", "active"):
                return s
        return None


def tool_status() -> list[tuple[str, bool, str]]:
    """(name, ok, detail) for the status bar; no Tk needed."""
    d = guest_build.doctor()
    node = shutil.which("node")
    node_ver = ""
    if node:
        try:
            node_ver = subprocess.run(
                [node, "--version"], capture_output=True, text=True,
                timeout=5, creationflags=_NO_WINDOW).stdout.strip()
        except Exception:
            node_ver = ""
    return [
        ("Python", True, d["python"]),
        ("clang", bool(d["clang"]), "LLVM" if d["clang"] else "missing"),
        ("lld", bool(d["lld"]), "LLVM" if d["lld"] else "missing"),
        ("Node", bool(node), node_ver or ("found" if node else "missing")),
    ]


# --- anti-aliased stage nodes -----------------------------------------
# Tk canvas ovals are aliased (jagged circles). Nodes are rendered in
# pure Python at 4x supersampling with distance-based coverage, then
# handed to a PhotoImage. Stdlib only -- no PIL needed on Windows.
_NODE_SS = 4          # supersampling factor
_NODE_SIZE = 34       # final node diameter+padding, px
_DIGITS = {           # 3x5 bitmap digits for pending nodes
    "1": ("010", "110", "010", "010", "111"),
    "2": ("111", "001", "111", "100", "111"),
    "3": ("111", "001", "111", "001", "111"),
    "4": ("101", "101", "111", "001", "001"),
    "5": ("111", "100", "111", "001", "111"),
    "6": ("111", "100", "111", "101", "111"),
    "7": ("111", "001", "010", "010", "010"),
}


def _rgb(hexcol: str) -> tuple[int, int, int]:
    h = hexcol.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _seg_dist(px, py, ax, ay, bx, by) -> float:
    """Distance from point to segment, for check-mark strokes."""
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy)
                     / (dx * dx + dy * dy or 1.0)))
    return ((px - (ax + t * dx)) ** 2 + (py - (ay + t * dy)) ** 2) ** 0.5


def _glyph_hit(glyph: str, x: float, y: float) -> bool:
    """x,y in node space, centre 0,0, radius 1. Glyph shapes."""
    if glyph == "check":
        return (_seg_dist(x, y, -0.42, 0.02, -0.13, 0.34) < 0.13
                or _seg_dist(x, y, -0.13, 0.34, 0.46, -0.36) < 0.13)
    if glyph == "dot":
        return x * x + y * y < 0.30 ** 2
    if glyph == "bang":
        return (abs(x) < 0.09 and -0.42 < y < 0.12) or \
            (x * x + (y - 0.34) ** 2 < 0.10 ** 2)
    rows = _DIGITS.get(glyph)
    if rows:  # bitmap digit, scaled to ~0.55 of radius tall
        col = int((x / 0.50 + 0.5) * 3)
        row = int((y / 0.80 + 0.5) * 5)
        return 0 <= col < 3 and 0 <= row < 5 and rows[row][col] == "1"
    return False


def node_colours(state: str, pulse_on: bool = True):
    """(fill, ring, glyph_colour, glyph_kind) per tracker state."""
    if state == "done":
        return ACCENT, ACCENT, ACCENT_INK, "check"
    if state == "active":
        return (ACCENT if pulse_on else CARD), ACCENT, \
            (ACCENT_INK if pulse_on else ACCENT), "dot"
    if state == "blocked":
        return RED, RED, "#1a0505", "bang"
    return CARD, BORDER, FAINT, None  # glyph = stage number


def render_node_rows(state: str, index: int, pulse_on: bool = True,
                     size: int = _NODE_SIZE,
                     ss: int = _NODE_SS) -> list[list[str]]:
    """Supersampled AA node as rows of #rrggbb, blended over CARD."""
    fill, ring, gcol, glyph = node_colours(state, pulse_on)
    glyph = glyph or str(index + 1)
    bg, fill_c, ring_c, glyph_c = (_rgb(CARD), _rgb(fill),
                                   _rgb(ring), _rgb(gcol))
    half = size / 2.0
    r_out = half - 2.0            # outer ring radius
    r_in = r_out - 2.0            # ring thickness 2px
    rows: list[list[str]] = []
    for py in range(size):
        row = []
        for px in range(size):
            acc = [0.0, 0.0, 0.0]
            for sy in range(ss):
                for sx in range(ss):
                    x = px + (sx + 0.5) / ss - half
                    y = py + (sy + 0.5) / ss - half
                    d = (x * x + y * y) ** 0.5
                    if d > r_out:
                        c = bg
                    elif d > r_in:
                        c = ring_c
                    elif _glyph_hit(glyph, x / r_in, y / r_in):
                        c = glyph_c
                    else:
                        c = fill_c
                    acc[0] += c[0]; acc[1] += c[1]; acc[2] += c[2]
            n = ss * ss
            row.append("#%02x%02x%02x" % tuple(round(a / n) for a in acc))
        rows.append(row)
    return rows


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
    from tkinter import filedialog, font as tkfont

    # Windows DPI awareness: without this Tkinter is bitmap-scaled by
    # Windows at 125/150% display scaling and looks blurry.
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor v1
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    root = tk.Tk()
    try:
        dpi = root.winfo_fpixels('1i')
        root.tk.call('tk', 'scaling', max(1.0, dpi / 72.0))
    except Exception:
        pass
    root.title("PS3Native — PS3 games, native on iPhone")
    root.geometry("1180x760")
    root.minsize(980, 640)
    root.configure(bg=BG)

    families = set(tkfont.families(root))
    ui = next((f for f in ("Segoe UI", "DejaVu Sans", "Helvetica")
               if f in families), "TkDefaultFont")
    mono = next((f for f in ("Consolas", "DejaVu Sans Mono", "Menlo")
                 if f in families), "TkFixedFont")

    def F(size, weight="normal"):
        return (ui, size, weight)

    tracker = StageTracker()
    busy = threading.Lock()
    pulse = {"on": True}

    # --- header hero --------------------------------------------------
    hero = tk.Frame(root, bg=BG)
    hero.pack(fill="x", padx=32, pady=(24, 0))
    title = tk.Frame(hero, bg=BG)
    title.pack(side="left")
    word = tk.Frame(title, bg=BG)
    word.pack(anchor="w")
    tk.Label(word, text="PS3", font=F(34, "bold"), fg=ACCENT,
             bg=BG).pack(side="left")
    tk.Label(word, text="Native", font=F(34, "bold"), fg=TEXT,
             bg=BG).pack(side="left")
    tk.Label(title, text="PS3 games → native iOS  •  guest.dylib + data "
                         "folder  •  sign with your favourite external app",
             font=F(11), fg=MUTED, bg=BG).pack(anchor="w", pady=(2, 0))

    chip = tk.Frame(hero, bg=CARD, highlightbackground=BORDER,
                    highlightthickness=1)
    chip.pack(side="right", pady=8)
    tk.Label(chip, text="●  SUPPORTED TITLE", font=F(8, "bold"),
             fg=ACCENT, bg=CARD).pack(anchor="w", padx=16, pady=(8, 0))
    tk.Label(chip, text="Bakugan: Battle Brawlers", font=F(12, "bold"),
             fg=TEXT, bg=CARD).pack(anchor="w", padx=16)
    tk.Label(chip, text="BLES00758  •  Europe  •  bring your own dump",
             font=F(9), fg=MUTED, bg=CARD).pack(anchor="w", padx=16,
                                                pady=(0, 8))
    tk.Frame(root, bg=BORDER, height=1).pack(fill="x", padx=32,
                                             pady=(16, 0))

    # --- body: actions left, tracker+log right ------------------------
    body = tk.Frame(root, bg=BG)
    body.pack(fill="both", expand=True, padx=32, pady=16)
    left = tk.Frame(body, bg=BG, width=320)
    left.pack(side="left", fill="y", padx=(0, 16))
    left.pack_propagate(False)
    right = tk.Frame(body, bg=BG)
    right.pack(side="left", fill="both", expand=True)

    buttons: list[tk.Button] = []

    def hover(btn, normal, over):
        btn.bind("<Enter>", lambda _e: btn.configure(bg=over))
        btn.bind("<Leave>", lambda _e: btn.configure(bg=normal))

    # primary build card with drop-zone feel
    card = tk.Frame(left, bg=CARD, highlightbackground=BORDER,
                    highlightthickness=1)
    card.pack(fill="x")
    tk.Label(card, text="BUILD A GAME", font=F(9, "bold"), fg=ACCENT,
             bg=CARD).pack(anchor="w", padx=20, pady=(16, 4))
    tk.Label(card, text="Turn your PS3 dump into a native iPhone guest + data folder.",
             font=F(13, "bold"), fg=TEXT, bg=CARD, wraplength=272,
             justify="left").pack(anchor="w", padx=20)
    drop = tk.Canvas(card, height=92, bg=BG2, highlightthickness=0,
                     cursor="hand2")
    drop.pack(fill="x", padx=20, pady=16)

    def draw_drop(_e=None):
        drop.delete("all")
        w, h = drop.winfo_width(), drop.winfo_height()
        if w < 10:
            return
        drop.create_rectangle(2, 2, w - 2, h - 2, outline=FAINT,
                              dash=(6, 4), width=1)
        drop.create_text(w / 2, h / 2 - 14, text="⬇", font=F(18),
                         fill=ACCENT)
        drop.create_text(w / 2, h / 2 + 12, text="Click to choose your ISO",
                         font=F(11, "bold"), fill=TEXT)
        drop.create_text(w / 2, h / 2 + 30,
                         text="decrypted .iso  •  resumable stages",
                         font=F(9), fill=MUTED)
    drop.bind("<Configure>", draw_drop)

    build_btn = tk.Button(card, text="▶   BUILD GAME FROM ISO",
                          relief="flat", cursor="hand2", font=F(13, "bold"),
                          bg=ACCENT, fg=ACCENT_INK,
                          activebackground=ACCENT_HOVER,
                          activeforeground=ACCENT_INK, pady=14)
    build_btn.pack(fill="x", padx=20, pady=(0, 20))
    hover(build_btn, ACCENT, ACCENT_HOVER)
    buttons.append(build_btn)

    # secondary actions
    tk.Label(left, text="TOOLS", font=F(9, "bold"), fg=FAINT,
             bg=BG).pack(anchor="w", pady=(20, 8))
    secondary = []
    for label, sub in [
            ("Inspect PS3 ISO", "Verify title, files and hashes"),
            ("Check tools", "Python, LLVM and Node readiness")]:
        b = tk.Button(left, text=f"{label}\n{sub}", relief="flat",
                      cursor="hand2", font=F(11, "bold"), bg=CARD, fg=TEXT,
                      activebackground=CARD_HOVER, activeforeground=TEXT,
                      anchor="w", justify="left", padx=16, pady=10)
        b.pack(fill="x", pady=(0, 8))
        hover(b, CARD, CARD_HOVER)
        secondary.append(b)
        buttons.append(b)

    tk.Label(left, text="No signing tool inside — external apps sign.\n"
                        "Your dump never leaves this machine.",
             font=F(9), fg=FAINT, bg=BG, justify="left").pack(
        anchor="w", pady=(12, 0))

    # stage tracker
    track_card = tk.Frame(right, bg=CARD, highlightbackground=BORDER,
                          highlightthickness=1)
    track_card.pack(fill="x", pady=(0, 16))
    tk.Label(track_card, text="BUILD PIPELINE", font=F(9, "bold"),
             fg=ACCENT, bg=CARD).pack(anchor="w", padx=20, pady=(12, 0))
    track = tk.Canvas(track_card, height=76, bg=CARD,
                      highlightthickness=0)
    track.pack(fill="x", padx=12, pady=(0, 8))

    node_images: dict = {}

    def draw_tracker(_e=None):
        track.delete("all")
        w = track.winfo_width()
        if w < 10:
            return
        n = len(STAGES)
        step = w / n
        cy = 30
        for i, stage in enumerate(STAGES):
            cx = step * i + step / 2
            state = tracker.states[stage]
            if i < n - 1:  # connector
                done = state == "done"
                track.create_line(cx + 18, cy, cx + step - 18, cy,
                                  fill=ACCENT if done else BORDER,
                                  width=2)
            # Supersampled AA node image (canvas ovals are jagged).
            key = (state, i, pulse["on"])
            img = node_images.get(key)
            if img is None:
                img = tk.PhotoImage(width=_NODE_SIZE, height=_NODE_SIZE)
                img.put(render_node_rows(state, i, pulse["on"]))
                node_images[key] = img  # keep ref: Tk images GC away
            track.create_image(cx, cy, image=img)
            track.create_text(cx, cy + 30, text=STAGE_LABELS[stage],
                              font=F(9, "bold" if state in
                                     ("active", "blocked") else "normal"),
                              fill=TEXT if state != "pending" else FAINT)
    track.bind("<Configure>", draw_tracker)

    def tick():
        pulse["on"] = not pulse["on"]
        if "active" in tracker.states.values():
            draw_tracker()
        root.after(600, tick)
    root.after(600, tick)

    # log panel
    log_card = tk.Frame(right, bg=CARD, highlightbackground=BORDER,
                        highlightthickness=1)
    log_card.pack(fill="both", expand=True)
    log_head = tk.Frame(log_card, bg=CARD)
    log_head.pack(fill="x", padx=20, pady=(12, 8))
    tk.Label(log_head, text="LOG", font=F(9, "bold"), fg=ACCENT,
             bg=CARD).pack(side="left")
    status_lbl = tk.Label(log_head, text="Ready", font=F(9), fg=MUTED,
                          bg=CARD)
    status_lbl.pack(side="left", padx=12)

    log = tk.Text(log_card, bg=BG2, fg=TEXT, insertbackground=TEXT,
                  font=(mono, 10), relief="flat", wrap="word",
                  padx=16, pady=12, state="disabled")
    log.pack(fill="both", expand=True, padx=1, pady=(0, 1))
    for tag, colour in [("blocked", AMBER), ("error", RED),
                        ("success", GREEN), ("command", FAINT),
                        ("stage", BLUE), ("info", TEXT)]:
        log.tag_configure(tag, foreground=colour)

    def say(msg: str) -> None:
        def append():
            tracker.feed(msg)
            draw_tracker()
            log.configure(state="normal")
            log.insert("end", msg + "\n", classify_line(msg))
            log.see("end")
            log.configure(state="disabled")
        root.after(0, append)

    def copy_log():
        root.clipboard_clear()
        root.clipboard_append(log.get("1.0", "end"))
        status_lbl.configure(text="Log copied")

    def export_log():
        path = filedialog.asksaveasfilename(
            title="Export log", defaultextension=".log",
            initialfile="ps3native.log",
            filetypes=[("Log", "*.log"), ("Text", "*.txt"), ("All", "*.*")])
        if not path:
            return
        Path(path).write_text(log.get("1.0", "end"), encoding="utf-8")
        status_lbl.configure(text=f"Log exported: {path}")

    def clear_log():
        log.configure(state="normal")
        log.delete("1.0", "end")
        log.configure(state="disabled")

    for label, fn in [("Export log", export_log), ("Copy log", copy_log), ("Clear", clear_log)]:
        b = tk.Button(log_head, text=label, command=fn, relief="flat",
                      cursor="hand2", font=F(9, "bold"), bg=BG2, fg=MUTED,
                      activebackground=CARD_HOVER, activeforeground=TEXT,
                      padx=12, pady=4)
        b.pack(side="right", padx=(8, 0))
        hover(b, BG2, CARD_HOVER)

    # status bar
    bar = tk.Frame(root, bg=BG2, highlightbackground=BORDER,
                   highlightthickness=1)
    # Pack order matters: expanding body was packed first and would
    # squeeze the status bar off-screen, so re-pack body after bar.
    body.pack_forget()
    bar.pack(fill="x", side="bottom")
    body.pack(fill="both", expand=True, padx=32, pady=16)
    status_items = []
    for name, ok, detail in tool_status():
        item = tk.Label(bar, text=f"{'●' if ok else '○'}  {name} {detail}",
                        font=F(9, "bold"), fg=GREEN if ok else RED, bg=BG2)
        item.pack(side="left", padx=(16, 0), pady=8)
        status_items.append(item)
    tk.Label(bar, text="external signing  •  no Apple ID handling",
             font=F(9), fg=FAINT, bg=BG2).pack(side="right", padx=16)

    def refresh_status():
        for item, (name, ok, detail) in zip(status_items, tool_status()):
            item.configure(text=f"{'●' if ok else '○'}  {name} {detail}",
                           fg=GREEN if ok else RED)

    # --- work plumbing (busy-lock preserved) ---------------------------
    def set_busy(on: bool, label: str = "Ready"):
        for b in buttons:
            b.configure(state="disabled" if on else "normal")
        status_lbl.configure(text=label)

    def work(fn, label="Working…") -> None:
        if not busy.acquire(blocking=False):
            say("Already working — wait for the current job to finish.")
            return
        root.after(0, lambda: set_busy(True, label))
        def run() -> None:
            try:
                _guard(fn)
            finally:
                busy.release()
                root.after(0, lambda: (set_busy(False), refresh_status()))
        threading.Thread(target=run, daemon=True).start()

    def _guard(fn) -> None:
        try:
            fn()
        except Exception as exc:  # surface, never crash the window
            say(f"ERROR: {exc}")

    def do_doctor() -> None:
        say(json.dumps(guest_build.doctor(), indent=2))

    def pick_iso():
        return filedialog.askopenfilename(
            title="Choose decrypted PS3 ISO",
            filetypes=[("PS3 ISO", "*.iso"), ("All", "*.*")])

    def do_inspect_iso() -> None:
        path = pick_iso()
        if not path:
            return
        def run() -> None:
            import ps3native_builder as b
            say(json.dumps(b.inspect_iso(Path(path)), indent=2, default=str))
        work(run, "Inspecting ISO…")

    def do_build_game() -> None:
        path = pick_iso()
        if not path:
            return
        tracker.reset()
        draw_tracker()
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
        work(run, "Building game…")

    build_btn.configure(command=do_build_game)
    drop.bind("<Button-1>", lambda _e: do_build_game())
    secondary[0].configure(command=do_inspect_iso)
    secondary[1].configure(command=lambda: work(do_doctor, "Checking tools…"))

    say("Welcome. Build game from ISO runs inspect → extract → verify → "
        "decrypt → lift → compile → package (resumable).")
    say("Supported proof title: Bakugan BLES00758 (Europe). "
        "Bring your own dump.")
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(sys.argv[1:]))
