"""PS3Native desktop app (Windows/Linux/macOS, Python + Tkinter).

Builds per-game guest.dylib + data folder from a supported PS3 dump.
Signing/installing is done by external apps (Impactor, Sideloadly,
AltStore/SideStore, ESign) -- this app never handles Apple IDs.

Design D "Liquid Glass After-Dark" (Banana pick): editorial hero,
vertical glowing pipeline, gold luminescent accent, faked-static
glass panels over a generated gradient+glow background (Tkinter has
no backdrop blur). Pure-stdlib Tkinter; stage parsing below is pure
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
BG = "#0a0c14"        # deep navy-black hero background
BG2 = "#0b0f1a"       # panel wash
CARD = "#211d26"      # card surface
CARD_HOVER = "#1a2236"
BORDER = "#232d45"
TEXT = "#f5f1e8"
MUTED = "#b8b0a0"
FAINT = "#9d968a"
ACCENT = "#e8b34b"    # gold, the one sharp accent
ACCENT_HOVER = "#f2c465"
ACCENT_INK = "#191204"
GREEN = "#9fe8b4"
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
                     ss: int = _NODE_SS,
                     bg: str = CARD) -> list[list[str]]:
    """Supersampled AA node as rows of #rrggbb, blended over bg."""
    fill, ring, gcol, glyph = node_colours(state, pulse_on)
    glyph = glyph or str(index + 1)
    bg, fill_c, ring_c, glyph_c = (_rgb(bg), _rgb(fill),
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


def _blend(a, b, t):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def background_rows(w=590, h=380):
    """After-dark gradient + gold glows, pure Python (no PIL).

    Rendered at half size and zoomed 2x by Tk; gradients stay smooth.
    Colours mirror mockup D: linear #0a0c14 -> #14101c -> #1c1206,
    gold radial top-right, amber radial bottom-left.
    """
    c1, c2, c3 = _rgb("#0a0c14"), _rgb("#14101c"), _rgb("#1c1206")
    gold, amber = _rgb(ACCENT), _rgb("#784814")
    rows = []
    for y in range(h):
        row = []
        v = y / max(h - 1, 1)
        for x in range(w):
            u = x / max(w - 1, 1)
            t = min(1.0, (u * 0.55 + v * 0.75))
            base = _blend(c1, c2, t * 1.6) if t < 0.55 else \
                _blend(c2, c3, (t - 0.55) / 0.45)
            d1 = ((u - 0.88) ** 2 + (v + 0.12) ** 2) ** 0.5
            base = _blend(base, gold, max(0.0, 0.34 - d1 * 0.42))
            d2 = ((u + 0.08) ** 2 + (v - 1.08) ** 2) ** 0.5
            base = _blend(base, amber, max(0.0, 0.30 - d2 * 0.36))
            row.append("#%02x%02x%02x" % base)
        rows.append(row)
    return rows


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
    root.geometry("1240x800")
    root.minsize(1040, 680)
    root.configure(bg=BG)

    families = set(tkfont.families(root))
    ui = next((f for f in ("Segoe UI", "DejaVu Sans", "Helvetica")
               if f in families), "TkDefaultFont")
    mono = next((f for f in ("Consolas", "DejaVu Sans Mono", "Menlo")
                 if f in families), "TkFixedFont")
    light = next((f for f in ("Segoe UI Light", "Segoe UI",
                              "DejaVu Sans") if f in families), ui)

    def F(size, weight="normal", slant="roman", family=None):
        return (family or ui, size, weight, slant)

    tracker = StageTracker()
    busy = threading.Lock()
    pulse = {"on": True}
    pills = []          # pill buttons, for busy-lock disabling
    keep_images = []    # Tk images must keep Python references

    # --- after-dark background bitmap (faked glass base) --------------
    bg_img = tk.PhotoImage(width=590, height=380)
    bg_img.put(background_rows())
    bg_img = bg_img.zoom(2, 2)
    keep_images.append(bg_img)
    bg_lbl = tk.Label(root, image=bg_img, borderwidth=0)
    bg_lbl.place(x=0, y=0, relwidth=1, relheight=1)

    # Glass panels: solid colours pre-blended to look translucent over
    # the glow (Tkinter has no backdrop blur), 1px light border,
    # rounded corners drawn on a canvas behind an inner frame.
    GLASS = "#211d26"       # hero, over dark violet
    GLASS_R = "#2b2317"     # right panels, over gold glow
    GLASS_LOG = "#1e1a20"
    EDGE = "#4a4238"

    def glass_panel(parent, fill):
        holder = tk.Frame(parent, bg="#17121a")
        canvas = tk.Canvas(holder, bg="#17121a", highlightthickness=0)
        canvas.place(x=0, y=0, relwidth=1, relheight=1)
        inner = tk.Frame(holder, bg=fill)
        inner.pack(fill="both", expand=True, padx=10, pady=10)

        def draw(_e=None):
            w, h = holder.winfo_width(), holder.winfo_height()
            if w < 20 or h < 20:
                return
            canvas.delete("all")
            r = 24
            canvas.create_arc(1, 1, 2 * r, 2 * r, start=90, extent=90,
                              fill=fill, outline=EDGE)
            canvas.create_arc(w - 2 * r, 1, w - 1, 2 * r, start=0,
                              extent=90, fill=fill, outline=EDGE)
            canvas.create_arc(1, h - 2 * r, 2 * r, h - 1, start=180,
                              extent=90, fill=fill, outline=EDGE)
            canvas.create_arc(w - 2 * r, h - 2 * r, w - 1, h - 1,
                              start=270, extent=90, fill=fill,
                              outline=EDGE)
            canvas.create_rectangle(r, 1, w - r, h - 1, fill=fill,
                                    outline="")
            canvas.create_rectangle(1, r, w - 1, h - r, fill=fill,
                                    outline="")
            canvas.create_line(r, 1, w - r, 1, fill=EDGE)
            canvas.create_line(r, h - 1, w - r, h - 1, fill=EDGE)
            canvas.create_line(1, r, 1, h - r, fill=EDGE)
            canvas.create_line(w - 1, r, w - 1, h - r, fill=EDGE)
        holder.bind("<Configure>", draw)
        return holder, inner

    def pill(parent, text, command, primary=False, width=230):
        """Supersampled pill button (rounded, gold or ghost)."""
        h = 56
        cv = tk.Canvas(parent, width=width, height=h, bg=GLASS,
                       highlightthickness=0, cursor="hand2")
        state = {"hover": False, "disabled": False}

        def render():
            cv.delete("all")
            fill = ACCENT if primary else GLASS
            if primary and state["hover"] and not state["disabled"]:
                fill = ACCENT_HOVER
            if state["disabled"]:
                fill = "#6b5a33" if primary else GLASS
            edge = ACCENT if primary else "#8a7f6d"
            r = h // 2
            cv.create_arc(1, 1, h - 1, h - 1, start=90, extent=180,
                          fill=fill, outline=edge, width=1, style="pieslice")
            cv.create_arc(width - h + 1, 1, width - 1, h - 1, start=270,
                          extent=180, fill=fill, outline=edge, width=1, style="pieslice")
            cv.create_rectangle(r, 2, width - r + 2, h - 2, fill=fill,
                                outline="")
            cv.create_line(r, 1, width - r, 1, fill=edge)
            cv.create_line(r, h - 1, width - r, h - 1, fill=edge)
            cv.create_text(width / 2, h / 2, text=text,
                           font=F(14 if primary else 12, "bold"),
                           fill=ACCENT_INK if primary else TEXT)
        render()
        cv.bind("<Enter>", lambda _e: (state.update(hover=True), render()))
        cv.bind("<Leave>", lambda _e: (state.update(hover=False), render()))
        cv.bind("<Button-1>",
                lambda _e: None if state["disabled"] else command())
        pills.append(state)
        return cv

    # --- header --------------------------------------------------------
    header = tk.Frame(root, bg="#0d0b13")
    root.columnconfigure(0, weight=1)
    root.rowconfigure(1, weight=1)
    header.grid(row=0, column=0, sticky="ew", padx=42, pady=(26, 0))
    logo = tk.Frame(header, bg="#0d0b13")
    logo.pack(side="left")
    tk.Label(logo, text="PS3", font=F(20, "bold"), fg=ACCENT,
             bg="#0d0b13").pack(side="left")
    tk.Label(logo, text="N A T I V E", font=(light, 20), fg=TEXT,
             bg="#0d0b13").pack(side="left")
    tk.Label(header, text="sign externally  •  no Apple ID inside",
             font=F(9), fg=MUTED, bg="#0d0b13").pack(side="right", pady=8)

    # --- main row: hero left, pipeline+tools right --------------------
    main = tk.Frame(root, bg="#17121a")
    main.grid(row=1, column=0, sticky="nsew", padx=42, pady=(20, 0))
    main.columnconfigure(0, weight=58)
    main.columnconfigure(1, weight=42)
    main.rowconfigure(0, weight=1)

    hero_holder, hero = glass_panel(main, GLASS)
    hero_holder.grid(row=0, column=0, sticky="nsew", padx=(0, 22))
    tk.Label(hero, text="PS3  →  NATIVE iOS ENGINE",
             font=F(9, "bold"), fg=ACCENT, bg=GLASS).pack(
        anchor="w", padx=38, pady=(26, 8))
    tk.Label(hero, text="Your PS3 dump,", font=(light, 44), fg=TEXT,
             bg=GLASS).pack(anchor="w", padx=38)
    tk.Label(hero, text="native on iPhone.",
             font=F(38, "bold", "italic"), fg=TEXT,
             bg=GLASS).pack(anchor="w", padx=38)
    tk.Label(hero, text="Recompiled ahead of time into a native ARM64 guest "
                        "for iPhone. Quietly, exactly, no emulator, no JIT.",
             font=F(13), fg="#cfc9bb", bg=GLASS, wraplength=500,
             justify="left").pack(anchor="w", padx=38, pady=(16, 0))
    meta = tk.Frame(hero, bg=GLASS)
    meta.pack(anchor="w", padx=38, pady=(18, 20))
    for chip_text in ("Exact profiles", "Bring your own dump", "iOS 17+"):
        chip = tk.Label(meta, text=f"  {chip_text}  ", font=F(10),
                        fg="#e8e2d2", bg=GLASS,
                        highlightbackground="#6a6055",
                        highlightthickness=1, padx=8, pady=5)
        chip.pack(side="left", padx=(0, 10))
    actions = tk.Frame(hero, bg=GLASS)
    actions.pack(anchor="w", padx=38, pady=(0, 26))
    build_pill = pill(actions, "▶  BUILD GAME", lambda: do_build_game(),
                      primary=True, width=300)
    build_pill.pack(side="left")
    inspect_pill = pill(actions, "Inspect ISO",
                        lambda: do_inspect_iso(), width=190)
    inspect_pill.pack(side="left", padx=(14, 0))

    right = tk.Frame(main, bg="#17121a")
    right.grid(row=0, column=1, sticky="nsew")
    pipe_holder, pipe = glass_panel(right, GLASS_R)
    pipe_holder.pack(fill="x")
    tk.Label(pipe, text="B U I L D   P I P E L I N E", font=F(9, "bold"),
             fg="#b8b0a0", bg=GLASS_R).pack(anchor="w", padx=30,
                                            pady=(18, 8))
    stage_rows = {}
    node_images: dict = {}
    for i, stage in enumerate(STAGES):
        row = tk.Frame(pipe, bg=GLASS_R)
        row.pack(fill="x", padx=30, pady=1)
        node_lbl = tk.Label(row, bg=GLASS_R, borderwidth=0)
        node_lbl.pack(side="left")
        name_lbl = tk.Label(row, text=STAGE_LABELS[stage], font=F(13),
                            fg="#9d968a", bg=GLASS_R)
        name_lbl.pack(side="left", padx=(14, 0))
        stage_rows[stage] = (node_lbl, name_lbl)
    tk.Frame(pipe, bg=GLASS_R, height=18).pack()

    tools_holder, tools = glass_panel(right, GLASS_R)
    tools_holder.pack(fill="x", pady=(16, 0))
    tools_head = tk.Frame(tools, bg=GLASS_R)
    tools_head.pack(fill="x", padx=30, pady=(16, 6))
    tk.Label(tools_head, text="T O O L S", font=F(9, "bold"),
             fg="#b8b0a0", bg=GLASS_R).pack(side="left")
    check_lbl = tk.Label(tools_head, text="Check tools", font=F(10, "bold"),
                         fg=ACCENT, bg=GLASS_R, cursor="hand2")
    check_lbl.pack(side="right")
    check_lbl.bind("<Button-1>",
                   lambda _e: work(do_doctor, "Checking tools…"))
    tool_rows = {}
    for key in ("Python", "clang + ld64.lld", "Node"):
        row = tk.Frame(tools, bg=GLASS_R)
        row.pack(fill="x", padx=30, pady=3)
        name = tk.Label(row, text=key, font=F(12), fg="#e8e2d2",
                        bg=GLASS_R)
        name.pack(side="left")
        state_lbl = tk.Label(row, text="● ready", font=F(11), fg=GREEN,
                             bg=GLASS_R)
        state_lbl.pack(side="right")
        tool_rows[key] = (name, state_lbl)
    tk.Frame(tools, bg=GLASS_R, height=18).pack()

    # --- log panel ------------------------------------------------------
    log_holder, log_panel = glass_panel(root, GLASS_LOG)
    log_holder.grid(row=2, column=0, sticky="ew", padx=42, pady=(22, 30))
    log_head = tk.Frame(log_panel, bg=GLASS_LOG)
    log_head.pack(fill="x", padx=30, pady=(18, 6))
    tk.Label(log_head, text="L O G", font=F(9, "bold"), fg="#b8b0a0",
             bg=GLASS_LOG).pack(side="left")
    status_lbl = tk.Label(log_head, text="Ready", font=F(9), fg=MUTED,
                          bg=GLASS_LOG)
    status_lbl.pack(side="left", padx=14)
    log = tk.Text(log_panel, bg=GLASS_LOG, fg="#c9d4ea",
                  insertbackground=TEXT, font=(mono, 10), relief="flat",
                  wrap="word", padx=30, pady=8, height=5,
                  state="disabled")
    log.pack(fill="both", expand=True, pady=(0, 14))
    for tag, colour in [("blocked", AMBER), ("error", RED),
                        ("success", GREEN), ("command", FAINT),
                        ("stage", BLUE), ("info", "#c9d4ea")]:
        log.tag_configure(tag, foreground=colour)

    def draw_tracker():
        for i, stage in enumerate(STAGES):
            state = tracker.states[stage]
            key = (state, i, pulse["on"])
            img = node_images.get(key)
            if img is None:
                img = tk.PhotoImage(width=28, height=28)
                img.put(render_node_rows(state, i, pulse["on"],
                                         size=28, bg=GLASS_R))
                node_images[key] = img
            node_lbl, name_lbl = stage_rows[stage]
            node_lbl.configure(image=img)
            suffix = ""
            if stage == "compile" and state == "active":
                suffix = " — serial"
            name_lbl.configure(
                text=STAGE_LABELS[stage] + suffix,
                font=F(13, "bold" if state in ("active", "blocked")
                       else "normal"),
                fg=TEXT if state in ("done", "active") else
                RED if state == "blocked" else "#9d968a")
    draw_tracker()

    def tick():
        pulse["on"] = not pulse["on"]
        if "active" in tracker.states.values():
            draw_tracker()
        root.after(600, tick)
    root.after(600, tick)

    def refresh_status():
        rows = {name: (ok, detail)
                for name, ok, detail in tool_status()}
        py_ok, py_detail = rows["Python"]
        tool_rows["Python"][0].configure(text=f"Python {py_detail}")
        tool_rows["Python"][1].configure(
            text="● ready" if py_ok else "○ missing",
            fg=GREEN if py_ok else RED)
        llvm_ok = rows["clang"][0] and rows["lld"][0]
        tool_rows["clang + ld64.lld"][1].configure(
            text="● ready" if llvm_ok else "○ missing",
            fg=GREEN if llvm_ok else RED)
        node_ok, node_detail = rows["Node"]
        tool_rows["Node"][0].configure(
            text=f"Node {node_detail}" if node_ok else "Node")
        tool_rows["Node"][1].configure(
            text="● ready" if node_ok else "○ missing",
            fg=GREEN if node_ok else RED)
    refresh_status()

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

    for label, fn in [("Clear", clear_log), ("Copy log", copy_log),
                      ("Export log", export_log)]:
        b = tk.Label(log_head, text=label, font=F(10, "bold"),
                     fg=ACCENT if label == "Export log" else MUTED,
                     bg=GLASS_LOG, cursor="hand2")
        b.pack(side="right", padx=(18, 0))
        b.bind("<Button-1>", lambda _e, f=fn: f())

    # --- work plumbing (busy-lock preserved) ---------------------------
    def set_busy(on: bool, label: str = "Ready"):
        for state in pills:
            state["disabled"] = on
        build_pill.event_generate("<Leave>")
        inspect_pill.event_generate("<Leave>")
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

    say("Welcome. Build game from ISO runs inspect → extract → verify → "
        "decrypt → lift → compile → package (resumable).")
    say("Supported profiles: see profiles/. Bring your own dump.")
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(sys.argv[1:]))
