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
import queue
import os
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
from cancel import BuildCancelled, CancelToken  # noqa: E402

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
DANGER = "#c0392b"      # cancel pill fill
DANGER_HOVER = "#e74c3c"
AMBER = "#fbbf24"
BLUE = "#7dd3fc"

STAGES = ["inspect", "extract", "verify", "decrypt", "lift",
          "compile", "package"]
STAGE_LABELS = {s: s.capitalize() for s in STAGES}
# Log fragments that mean "this stage just finished" even before the
# next stage's first line arrives.
# Exact completion phrases only: bare "match"/"ready" marked a
# stage done on "hash mismatch"/"not ready" lines.
_DONE_HINTS = ("already done", "up to date", "hash(es) match",
               "EBOOT.elf ready", "guest source file(s)", "done:",
               "files,")
_STAGE_RE = re.compile(r"^\[(\w+)(?::[^\]]*)?\]")


def parse_stage(line: str) -> str | None:
    """Pipeline stage named by a log line prefix, or None."""
    m = _STAGE_RE.match(line.strip())
    if m and m.group(1) in STAGES:
        return m.group(1)
    return None


def classify_line(line: str) -> str:
    """Log colour class: blocked/error/success/command/stage/info."""
    s = line.strip()
    if s.startswith("BLOCKED") or s.startswith("[cancel]"):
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
        self.cancelled = False

    def feed(self, line: str) -> dict[str, str]:
        kind = classify_line(line)
        if line.strip().startswith("[cancel]"):
            self.cancelled = True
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
        if line.strip().startswith("[cancel]"):
            target = self.current or self._first_unfinished()
            if target:
                self.states[target] = "blocked"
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
                encoding="utf-8", errors="replace",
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
        return ("#3a2c14" if pulse_on else CARD), ACCENT, ACCENT, "dot"
    if state == "blocked":
        return RED, RED, "#1a0505", "bang"
    return "#2a241c", "#6a5c42", "#b8b0a0", None  # pending


def render_node_rows(state: str, index: int, pulse_on: bool = True,
                     size: int = _NODE_SIZE,
                     ss: int = _NODE_SS,
                     bg=CARD) -> list[list[str]]:
    """Supersampled AA node as rows of #rrggbb, blended over bg.

    bg may be a hex colour or callable(px, py) -> (r, g, b) so nodes
    blend into the gradient scene behind them."""
    fill, ring, gcol, glyph = node_colours(state, pulse_on)
    glyph = glyph or str(index + 1)
    bg_c = None if callable(bg) else _rgb(bg)
    fill_c, ring_c, glyph_c = _rgb(fill), _rgb(ring), _rgb(gcol)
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
                        c = bg(px, py) if callable(bg) else bg_c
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


def profile_choices(profiles_dir: Path | None = None) -> list[Path]:
    """Valid profile JSONs available to pick from."""
    profiles_dir = Path(profiles_dir) if profiles_dir else ROOT / "profiles"
    if not profiles_dir.is_dir():
        return []
    out = []
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        from validate_profile import validate as _validate
    except Exception:
        return sorted(profiles_dir.glob("*.json"))
    for path in sorted(profiles_dir.glob("*.json")):
        if path.is_file() and not path.is_symlink() and not _validate(path):
            out.append(path)
    return out


def profile_for_title(title_id: str,
                      profiles_dir: Path | None = None) -> Path | None:
    """The single profile matching title_id, or None."""
    matches = []
    for path in profile_choices(profiles_dir):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("titleId") == title_id:
            matches.append(path)
    return matches[0] if len(matches) == 1 else None


def run_cli(argv: list[str]) -> int:
    if argv and argv[0] == "doctor":
        if len(argv) > 1:
            print("usage: ps3native_app.py doctor")
            return 2
        print(json.dumps(guest_build.doctor(), indent=2))
        return 0
    if argv and argv[0] == "build":
        # build <iso> [profile.json | --profile profile.json]
        args = argv[1:]
        profile = None
        if "--profile" in args:
            at = args.index("--profile")
            if at + 1 >= len(args):
                print("usage: ps3native_app.py build <game.iso> "
                      "[profile.json | --profile profile.json]")
                return 2
            profile = Path(args[at + 1])
            args = args[:at] + args[at + 2:]
        if len(args) < 1 or len(args) > 2 or (profile and len(args) > 1):
            print("usage: ps3native_app.py build <game.iso> "
                  "[profile.json | --profile profile.json]")
            return 2
        if profile is None and len(args) == 2:
            profile = Path(args[1])
        if profile is not None and not profile.is_file():
            print(f"ERROR: profile not found: {profile}")
            return 2
        import pipeline
        if profile is None:
            # Pick by the ISO's own title ID instead of assuming one
            # hardcoded title; ambiguous/none is an explicit error.
            try:
                import ps3native_builder as _b
                title = _b.inspect_iso(Path(args[0])).get(
                    "detectedTitleId")
            except Exception as exc:
                print(f"BLOCKED: ISO inspection failed: {exc}")
                return 1
            profile = profile_for_title(title) if title else None
            if profile is None:
                print(f"BLOCKED: no unique profile for title "
                      f"{title!r}; pass one: build <iso> <profile.json>")
                return 1
        try:
            manifest = pipeline.build_game(
                Path(args[0]), profile,
                APP_DIR / "work", APP_DIR / "output")
        except pipeline.PipelineBlocked as exc:
            print(f"BLOCKED: {exc}")
            return 1
        except (ValueError, OSError, RuntimeError) as exc:
            print(f"ERROR: {exc}")
            return 1
        print(json.dumps(manifest, indent=2))
        return 0
    if argv and argv[0] == "demo":
        if len(argv) > 2:
            print("usage: ps3native_app.py demo [output.dylib]")
            return 2
        out = Path(argv[1]) if len(argv) > 1 else APP_DIR / "output" / "guest.dylib"
        try:
            guest_build.compile_guest(
                [APP_DIR / "demo" / "guest_demo.c"], out)
        except (ValueError, OSError, RuntimeError) as exc:
            print(f"ERROR: {exc}")
            return 1
        return 0
    if argv:
        print("usage: ps3native_app.py [doctor | demo [out] | "
              "build <game.iso> [profile.json]]")
        return 2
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


# --- Liquid Glass scene (mockup D) ------------------------------------
# Whole window background rendered as one bitmap: warm gold glow shows
# THROUGH translucent panels. Design space 1280x800, scaled to window.
DESIGN_W, DESIGN_H = 1280, 800
PANELS = {  # x0, y0, x1, y1 in design space
    "hero": (42, 88, 740, 500),
    "pipe": (762, 88, 1238, 330),
    "tools": (762, 346, 1238, 500),
    "log": (42, 516, 1238, 722),
}
PANEL_R = 28


def compute_layout(w, h):
    """Responsive design space filling the whole window (no letterbox).

    Wide windows grow design width (hero stretches, right column
    anchors right); tall windows grow design height (log stretches).
    Returns (scale, design_w, design_h, panels dict)."""
    if w <= 0 or h <= 0:
        raise ValueError("compute_layout: window size must be positive")
    if w / h >= DESIGN_W / DESIGN_H:
        scale = h / DESIGN_H
        dw, dh = w / scale, float(DESIGN_H)
    else:
        scale = w / DESIGN_W
        dw, dh = float(DESIGN_W), h / scale
    pipe_x = dw - 518
    panels = {
        "hero": (42, 88, pipe_x - 22, 500),
        "pipe": (pipe_x, 88, dw - 42, 330),
        "tools": (pipe_x, 346, dw - 42, 500),
        "log": (42, 516, dw - 42, dh - 78),
    }
    return scale, dw, dh, panels


# current scene config (updated by layout on resize)
_SCENE = {"w": float(DESIGN_W), "h": float(DESIGN_H), "panels": PANELS}


def _base_colour(x, y, dw=None, dh=None):
    """After-dark base + gold glows at design-space point x, y."""
    dw = dw or _SCENE["w"]; dh = dh or _SCENE["h"]
    u, v = x / dw, y / dh
    t = min(1.0, u * 0.5 + v * 0.8)
    c1, c2, c3 = (7, 8, 15), (23, 16, 28), (28, 18, 6)
    base = _blend(c1, c2, t * 1.7) if t < 0.55 else \
        _blend(c2, c3, (t - 0.55) / 0.45)
    # gold glow top-right (mockup signature), amber bottom-left
    d2 = ((x - (dw - 120)) / 780.0) ** 2 + ((y + 90) / 780.0) ** 2
    if d2 < 1.0:
        base = _blend(base, (168, 124, 46), (1.0 - d2) ** 1.4 * 0.66)
    d2 = ((x + 70) / 680.0) ** 2 + ((y - (dh + 70)) / 680.0) ** 2
    if d2 < 1.0:
        base = _blend(base, (122, 77, 20), (1.0 - d2) ** 1.4 * 0.55)
    return base


def _panel_sdf(x, y, rect, r=PANEL_R):
    """Signed distance to rounded rect (negative inside)."""
    x0, y0, x1, y1 = rect
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    qx = abs(x - cx) - ((x1 - x0) / 2.0 - r)
    qy = abs(y - cy) - ((y1 - y0) / 2.0 - r)
    ax, ay = max(qx, 0.0), max(qy, 0.0)
    return (ax * ax + ay * ay) ** 0.5 + min(max(qx, qy), 0.0) - r


def scene_colour(x, y):
    """Final background colour at design point: glow + glass panels."""
    base = _base_colour(x, y)
    for name, rect in _SCENE["panels"].items():
        if rect[0] - 2 <= x <= rect[2] + 2 and \
                rect[1] - 2 <= y <= rect[3] + 2:
            d = _panel_sdf(x, y, rect)
            if d < 1.0:
                # translucent glass: warm white wash, stronger at top,
                # glow underneath stays visible
                v = (y - rect[1]) / max(rect[3] - rect[1], 1)
                glass = _blend(base, (255, 242, 216), 0.11 - 0.06 * v)
                glass = _blend(glass, (10, 8, 14), 0.10)
                if name == "log":  # log panel: near-uniform glass
                    glass = _blend(glass, (51, 41, 29), 0.62)
                # specular falloff inside top edge (light from above)
                top = y - rect[1]
                if top < 16:
                    glass = _blend(glass, (255, 248, 230),
                                   (1.0 - top / 16.0) ** 2 * 0.12)
                # soft inner shadow opposite the light (bottom)
                bot = rect[3] - y
                if bot < 20:
                    glass = _blend(glass, (0, 0, 0),
                                   (1.0 - bot / 20.0) ** 2 * 0.18)
                if d > -1.2:  # bezel rim: bright top, dim counter-rim
                    a = max(0.0, min(1.0, (d + 1.2) / 2.2))
                    topness = max(-1.0, min(1.0,
                        ((rect[1] + rect[3]) / 2.0 - y)
                        / max((rect[3] - rect[1]) / 2.0, 1)))
                    edge = _blend(base, (255, 244, 218),
                                  0.34 + 0.30 * topness)
                    glass = _blend(glass, edge, a)
                n = _NOISE_TILE[int(y) & 255][int(x) & 255]
                return tuple(max(0, min(255, c + n)) for c in glass)
    n = _NOISE_TILE[int(y) & 255][int(x) & 255]
    return tuple(max(0, min(255, c + n)) for c in base)


_GLOW_LUT = [((1.0 - i / 1024.0) ** 1.4) if i < 1024 else 0.0
             for i in range(1025)]
# Liquid-glass grain (skill: liquid_glass_design): deterministic
# +/-3 noise kills gradient banding without visible texture.
import random as _random
_rng = _random.Random(42)
_NOISE_TILE = [[_rng.randint(-2, 2) for _ in range(256)]
               for _ in range(256)]


SCENE_VERSION = 3


def _scene_bytes(w, h):
    """Scene RGB bytes at w x h. Inlined scene_colour, glow LUT,
    panel SDF only near corners; no hex-string round-trip."""
    dw, dh = _SCENE["w"], _SCENE["h"]
    sx, sy = dw / w, dh / h
    panels = list(_SCENE["panels"].items())
    lut = _GLOW_LUT
    noise = _NOISE_TILE
    # per-column precompute: base-gradient t part + glow dx^2
    col_t = [((px + 0.5) * sx) / dw * 0.5 for px in range(w)]
    col_g1 = [(((px + 0.5) * sx - (dw - 120)) / 780.0) ** 2 for px in range(w)]
    col_g2 = [(((px + 0.5) * sx + 70) / 680.0) ** 2 for px in range(w)]
    col_x = [(px + 0.5) * sx for px in range(w)]
    body = bytearray(w * h * 3)
    i = 0
    for py in range(h):
        y = (py + 0.5) * sy
        v = y / dh
        gy1 = ((y + 90) / 780.0) ** 2
        gy2 = ((y - (dh + 70)) / 680.0) ** 2
        active = [(n, r) for n, r in panels if r[1] - 2 <= y <= r[3] + 2]
        nrow = noise[py & 255]
        vt = v * 0.8
        for px in range(w):
            x = col_x[px]
            t = col_t[px] + vt
            if t > 1.0:
                t = 1.0
            if t < 0.55:
                k = t * 1.7
                r_ = 7 + 16 * k; g_ = 8 + 8 * k; b_ = 15 + 13 * k
            else:
                k = (t - 0.55) / 0.45
                r_ = 23 + 5 * k; g_ = 16 + 2 * k; b_ = 28 - 22 * k
            d2 = col_g1[px] + gy1
            if d2 < 1.0:
                k = lut[int(d2 * 1024)] * 0.66
                r_ += (168 - r_) * k; g_ += (124 - g_) * k
                b_ += (46 - b_) * k
            d2 = col_g2[px] + gy2
            if d2 < 1.0:
                k = lut[int(d2 * 1024)] * 0.55
                r_ += (122 - r_) * k; g_ += (77 - g_) * k
                b_ += (20 - b_) * k
            for _name, rect in active:
                if rect[0] - 2 <= x <= rect[2] + 2:
                    if rect[0] + 2 < x < rect[2] - 2 and \
                            rect[1] + 18 < y < rect[3] - 22 and \
                            (rect[0] + PANEL_R < x < rect[2] - PANEL_R
                             or rect[1] + PANEL_R < y
                             < rect[3] - PANEL_R):
                        d = -3.0
                    else:
                        d = _panel_sdf(x, y, rect)
                    if d < 1.0:
                        pv = (y - rect[1]) / (rect[3] - rect[1])
                        k = 0.11 - 0.06 * pv
                        r_ += (255 - r_) * k; g_ += (242 - g_) * k
                        b_ += (216 - b_) * k
                        r_ += (10 - r_) * 0.10; g_ += (8 - g_) * 0.10
                        b_ += (14 - b_) * 0.10
                        if _name == "log":
                            r_ += (51 - r_) * 0.62
                            g_ += (41 - g_) * 0.62
                            b_ += (29 - b_) * 0.62
                        top = y - rect[1]
                        if top < 16:
                            k = (1.0 - top / 16.0) ** 2 * 0.12
                            r_ += (255 - r_) * k; g_ += (248 - g_) * k
                            b_ += (230 - b_) * k
                        bot = rect[3] - y
                        if bot < 20:
                            k = (1.0 - bot / 20.0) ** 2 * 0.18
                            r_ -= r_ * k; g_ -= g_ * k; b_ -= b_ * k
                        if d > -1.2:
                            a = (d + 1.2) / 2.2
                            if a > 1.0:
                                a = 1.0
                            tn = ((rect[1] + rect[3]) * 0.5 - y) / \
                                ((rect[3] - rect[1]) * 0.5)
                            if tn > 1.0:
                                tn = 1.0
                            elif tn < -1.0:
                                tn = -1.0
                            ek = 0.34 + 0.30 * tn
                            er = r_ + (255 - r_) * ek
                            eg = g_ + (244 - g_) * ek
                            eb = b_ + (218 - b_) * ek
                            r_ += (er - r_) * a; g_ += (eg - g_) * a
                            b_ += (eb - b_) * a
                    break
            n = nrow[px & 255]
            body[i] = max(0, min(255, int(r_) + n))
            body[i + 1] = max(0, min(255, int(g_) + n))
            body[i + 2] = max(0, min(255, int(b_) + n))
            i += 3
    return bytes(body)


def scene_rows(w=1280, h=800):
    """Scene bitmap rows of #rrggbb at w x h."""
    body = _scene_bytes(w, h)
    rows = []
    i = 0
    for _y in range(h):
        row = []
        for _x in range(w):
            row.append("#%02x%02x%02x" % (body[i], body[i + 1],
                                          body[i + 2]))
            i += 3
        rows.append(row)
    return rows


def scene_ppm(w=1280, h=800):
    """Scene as PPM bytes for PhotoImage(data=)."""
    return b"P6\n%d %d\n255\n" % (w, h) + _scene_bytes(w, h)


_CACHE_MAX_BYTES = 64 * 1024 * 1024
_CACHE_MAX_FILES = 128


def _prune_cache(cache_dir: Path) -> None:
    """Bound disk cache: oldest PPMs out beyond file/byte caps."""
    try:
        files = sorted(
            (f for f in cache_dir.glob("*.ppm") if f.is_file()),
            key=lambda f: f.stat().st_mtime)
    except OSError:
        return
    total = sum(f.stat().st_size for f in files)
    while files and (len(files) > _CACHE_MAX_FILES
                     or total > _CACHE_MAX_BYTES):
        victim = files.pop(0)
        total -= victim.stat().st_size
        victim.unlink(missing_ok=True)


def _read_cache_file(path: Path, expected_len: int | None = None):
    try:
        if path.is_symlink() or not path.is_file():
            return None
        size = path.stat().st_size
        if size > _CACHE_MAX_BYTES:
            return None
        if expected_len is not None and size != expected_len:
            return None
        return path.read_bytes()
    except OSError:
        return None


def scene_ppm_cached(w, h, cache_dir=None):
    """Scene PPM, disk-cached in app/.cache keyed by size+version.

    First launch renders (half-res in layout, <1s); later launches
    load the PPM from disk in milliseconds. Cache failures are
    non-fatal -- fall back to rendering."""
    if not (1 <= w <= 8192 and 1 <= h <= 8192):
        raise ValueError(f"scene size out of range: {w}x{h}")
    cache_dir = Path(cache_dir) if cache_dir else APP_DIR / ".cache"
    # Key includes design-space size: same pixel size at a different
    # aspect/panel layout is a different scene.
    path = cache_dir / (f"scene-v{SCENE_VERSION}-{w}x{h}-"
                        f"{round(_SCENE['w'])}x{round(_SCENE['h'])}.ppm")
    header = b"P6\n%d %d\n255\n" % (w, h)
    data = _read_cache_file(path, len(header) + w * h * 3)
    if data is not None and data.startswith(header):
        return data
    data = scene_ppm(w, h)
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        _prune_cache(cache_dir)
    except OSError:
        pass
    return data


def cached_ppm(name: str, render, cache_dir=None) -> bytes:
    """PPM bytes disk-cached in app/.cache; render() on miss.

    Pill/node bitmaps are pure functions of their key, so caching
    across launches skips the pure-Python pixel loops at startup.
    Cache failures are non-fatal."""
    cache_dir = Path(cache_dir) if cache_dir else APP_DIR / ".cache"
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip(".") or "cache"
    path = cache_dir / f"v{SCENE_VERSION}-{safe}.ppm"
    try:
        data = _read_cache_file(path)
        if data is None:
            raise OSError("cache miss")
        head, _, body = data.partition(b"255\n")
        dims = head.split()
        if len(dims) == 3 and dims[0] == b"P6":
            cw, ch = int(dims[1]), int(dims[2])
            if 1 <= cw <= 8192 and 1 <= ch <= 8192 and \
                    len(body) == cw * ch * 3:
                return data
    except (OSError, ValueError):
        pass  # corrupt cache: re-render below
    data = render()
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        _prune_cache(cache_dir)
    except OSError:
        pass
    return data


def _pill_pixels(w, h, fill, edge, bg_fn, sheen=None):
    """Yield (r,g,b) per pixel, row-major. Smooth specular (per-row)
    + smooth diagonal sheen (per-column factor, cosine falloff --
    no quantization bands/stripes). Analytic capsule AA coverage;
    bg_fn only sampled near/outside the edge (fast interior)."""
    fill_c = _rgb(fill) if fill else None
    edge_c = _rgb(edge)
    r = h / 2.0
    # sheen factor per column: smooth raised-cosine, width 0.44
    sheen_col = None
    if sheen is not None:
        import math
        sheen_col = []
        for px in range(w):
            sd = (px + 0.5) / w - sheen
            sheen_col.append(
                0.5 * (1.0 + math.cos(math.pi * sd / 0.22))
                if abs(sd) < 0.22 else 0.0)
    for py in range(h):
        y = py + 0.5
        spec = max(0.0, 1.0 - y / (h * 0.55)) ** 2
        spec_k = spec * (0.20 if fill_c else 0.12)
        # row base colour (fill + specular); ghost handled per-pixel
        if fill_c:
            base = _blend(fill_c, (255, 250, 235), spec_k)
        dy = y - r
        for px in range(w):
            x = px + 0.5
            cx = r if x < r else (w - r if x > w - r else x)
            dx = x - cx
            d = (dx * dx + dy * dy) ** 0.5 - r
            if d < -1.5:
                c = base if fill_c else None
                if c is None:
                    bg = bg_fn(px, py)
                    c = _blend(_blend(bg, (255, 242, 216), 0.06),
                               (255, 250, 235), spec_k)
                if sheen_col is not None and sheen_col[px] > 0:
                    # diagonal tilt: shift sheen centre by row
                    k = sheen_col[px] * 0.20
                    c = _blend(c, (255, 252, 240), k)
                yield c
                continue
            bg = bg_fn(px, py)
            inside = base if fill_c else _blend(
                _blend(bg, (255, 242, 216), 0.06),
                (255, 250, 235), spec_k)
            if sheen_col is not None and sheen_col[px] > 0:
                inside = _blend(inside, (255, 252, 240),
                                sheen_col[px] * 0.20)
            if d < -0.6:
                c = _blend(inside, edge_c,
                           max(0.0, (d + 1.5) / 0.9) * 0.55)
            elif d < 0.6:
                c = _blend(inside, edge_c,
                           0.55 + 0.45 * (d + 0.6) / 1.2)
            elif d < 1.6:
                c = _blend(edge_c, bg, (d - 0.6) / 1.0)
            else:
                c = bg
            yield c


def pill_rows(w, h, fill, edge, bg_fn, sheen=None):
    """AA capsule bitmap rows; bg_fn(px, py) -> (r,g,b) behind it.
    fill may be None for ghost pills (scene shows through)."""
    pxs = _pill_pixels(w, h, fill, edge, bg_fn, sheen)
    return [["#%02x%02x%02x" % next(pxs) for _ in range(w)]
            for _ in range(h)]


def pill_ppm(w, h, fill, edge, bg_fn, sheen=None):
    """Pill as PPM bytes -- PhotoImage(data=) avoids put() banding
    seen on Windows and loads faster."""
    body = bytearray(w * h * 3)
    i = 0
    for c in _pill_pixels(w, h, fill, edge, bg_fn, sheen):
        body[i] = c[0]; body[i + 1] = c[1]; body[i + 2] = c[2]
        i += 3
    return b"P6\n%d %d\n255\n" % (w, h) + bytes(body)


def node_ppm(state, index, pulse_on=True, size=_NODE_SIZE, bg=CARD):
    rows = render_node_rows(state, index, pulse_on, size=size, bg=bg)
    body = bytearray()
    for row in rows:
        for px in row:
            body += bytes.fromhex(px[1:])
    return b"P6\n%d %d\n255\n" % (size, size) + bytes(body)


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
    try:
        _icon = tk.PhotoImage(
            file=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "icon.png"))
        root.iconphoto(True, _icon)
        root._ps3native_icon = _icon  # keep reference alive
    except Exception:
        pass
    _geometry = os.environ.get("PS3NATIVE_GEOMETRY", "1280x800")
    root.geometry(_geometry if re.fullmatch(
        r"\d{3,5}x\d{3,5}([+-]\d+)?([+-]\d+)?", _geometry)
        else "1280x800")
    root.minsize(1040, 650)
    root.configure(bg="#0a0a10")

    families = set(tkfont.families(root))
    ui = next((f for f in ("Segoe UI", "DejaVu Sans", "Helvetica")
               if f in families), "TkDefaultFont")
    mono = next((f for f in ("Consolas", "DejaVu Sans Mono", "Menlo")
                 if f in families), "TkFixedFont")
    light = next((f for f in ("Segoe UI Light", "Segoe UI",
                              "DejaVu Sans") if f in families), ui)

    tracker = StageTracker()
    busy = threading.Lock()
    pulse = {"on": True}
    state = {"busy": False, "building": False, "cancelling": False,
             "token": None, "status": "Ready", "tools": None,
             "scale": 1.0, "ox": 0.0, "oy": 0.0, "size": (0, 0),
             "dw": 1280.0, "dh": 800.0, "panels": PANELS}
    images: dict = {}   # keep PhotoImage references alive

    canvas = tk.Canvas(root, bg="#0a0a10", highlightthickness=0)
    canvas.pack(fill="both", expand=True)

    # Log widget sits directly on the log-panel gradient: borderless,
    # background sampled from the scene at the panel centre so the
    # rectangle disappears into the glass (Tk Text has no alpha).
    _samples = [scene_colour(x, y) for x in range(120, 1180, 120)
                for y in range(580, 700, 30)]
    log_bg = "#%02x%02x%02x" % tuple(
        round(sum(c[i] for c in _samples) / len(_samples))
        for i in range(3))
    log = tk.Text(root, bg=log_bg, fg="#d8d0bf",
                  insertbackground=TEXT, font=(mono, -14), relief="flat",
                  borderwidth=0, highlightthickness=0, wrap="word",
                  padx=0, pady=0, state="disabled",
                  selectbackground="#5a4a28")
    for tag, colour in [("blocked", AMBER), ("error", RED),
                        ("success", GREEN), ("command", "#8d8574"),
                        ("stage", "#e8c476"), ("done", GREEN),
                        ("info", "#d8d0bf")]:
        log.tag_configure(tag, foreground=colour, spacing3=7)
    scroll = tk.Scrollbar(root, orient="vertical", command=log.yview,
                          width=8, troughcolor=log_bg, bg="#4a4238",
                          activebackground="#6a5c42",
                          highlightthickness=0, borderwidth=0)
    log.configure(yscrollcommand=scroll.set)

    def F(px, weight="normal", slant="roman", family=None):
        # negative size = pixels in Tk; scaled to window
        return (family or ui, -max(8, round(px * state["scale"])),
                weight, slant)

    def X(dx):
        return state["ox"] + dx * state["scale"]

    def Y(dy):
        return state["oy"] + dy * state["scale"]

    def text(dx, dy, s, font, fill, anchor="nw", tag=None):
        return canvas.create_text(X(dx), Y(dy), text=s, font=font,
                                  fill=fill, anchor=anchor, tags=tag)

    def clickable(tag, command, hover_fill=ACCENT_HOVER, enabled=True):
        # Tk tag bindings survive canvas.delete("all"): a redrawn
        # disabled control must explicitly unbind, or the previous
        # layout's command still fires on click.
        if not enabled:
            for seq in ("<Button-1>", "<Enter>", "<Leave>", "<Motion>"):
                canvas.tag_unbind(tag, seq)
            return
        canvas.tag_bind(tag, "<Button-1>", lambda _e: command())
        canvas.tag_bind(tag, "<Enter>", lambda _e: (
            canvas.configure(cursor="hand2"),
            canvas.itemconfigure(tag, fill=hover_fill)
            if canvas.type(tag) == "text" else None))
        canvas.tag_bind(tag, "<Leave>", lambda _e:
                        canvas.configure(cursor=""))

    def pill_image(key, dx, dy, w, h, fill, edge, sheen=None):
        """Capsule bitmap blended over the scene at design dx,dy."""
        s = state["scale"]
        pw, ph = max(8, round(w * s)), max(8, round(h * s))
        img = images.get((key, pw, ph, round(state["dw"])))
        if img is None:
            def bg_fn(px, py):
                return scene_colour(dx + px / s, dy + py / s)
            img = tk.PhotoImage(data=cached_ppm(
                f"pill-{key}-{pw}x{ph}-{round(state['dw'])}x"
                f"{round(state['dh'])}-{round(dx)}-{round(dy)}-{sheen}",
                lambda: pill_ppm(pw, ph, fill, edge, bg_fn, sheen)))
            images[(key, pw, ph, round(state["dw"]))] = img
        return img

    def draw_button(tag, dx, dy, w, h, label, primary, command,
                    danger=False, enabled=None):
        disabled = state["busy"] if enabled is None else not enabled
        if danger:
            fill = "#6e2a22" if disabled else DANGER
            edge = fill
            ink = "#d8a49c" if disabled else "#ffffff"
        elif primary:
            fill = "#7a6234" if disabled else ACCENT
            edge = fill
            ink = "#2a1e08" if disabled else ACCENT_INK
        else:
            fill, edge, ink = None, "#9a8d76", TEXT
            if disabled:
                ink = "#8d8574"
        img = pill_image(f"{tag}-{fill}-{edge}", dx, dy, w, h, fill, edge)
        canvas.create_image(X(dx), Y(dy), image=img, anchor="nw",
                            tags=tag)
        text(dx + w / 2, dy + h / 2, label,
             F(19 if primary else 17, "bold"), ink, anchor="center",
             tag=tag)
        if not disabled:
            def hover(_e, on=True):
                canvas.configure(cursor="hand2" if on else "")
                if primary or danger:
                    hov_fill = DANGER_HOVER if danger else ACCENT_HOVER
                    hov = pill_image(f"{tag}-hov", dx, dy, w, h,
                                     hov_fill, hov_fill)
                    base = pill_image(f"{tag}-{fill}-{edge}", dx, dy,
                                      w, h, fill, edge)
                    for item in canvas.find_withtag(tag):
                        if canvas.type(item) == "image":
                            canvas.itemconfigure(
                                item, image=hov if on else base)
            canvas.tag_bind(tag, "<Enter>", lambda e: hover(e, True))
            canvas.tag_bind(tag, "<Leave>", lambda e: hover(e, False))
            canvas.tag_bind(tag, "<Button-1>", lambda _e: command())
            if primary and not danger:
                sheen_state = {"q": -1, "t": 0.0}
                def sheen_motion(e):
                    import time as _time
                    now = _time.monotonic()
                    if now - sheen_state["t"] < 0.06:
                        return
                    s_ = state["scale"]
                    frac = ((e.x - state["ox"]) / s_ - dx) / w
                    q = max(0, min(7, int(frac * 8)))
                    if q == sheen_state["q"]:
                        return
                    sheen_state["q"] = q
                    sheen_state["t"] = now
                    img = pill_image(f"{tag}-sheen{q}", dx, dy, w, h,
                                     ACCENT_HOVER, ACCENT_HOVER,
                                     sheen=(q + 0.5) / 8)
                    for item in canvas.find_withtag(tag):
                        if canvas.type(item) == "image":
                            canvas.itemconfigure(item, image=img)
                canvas.tag_bind(tag, "<Motion>", sheen_motion)
        else:
            for seq in ("<Button-1>", "<Enter>", "<Leave>", "<Motion>"):
                canvas.tag_unbind(tag, seq)
            canvas.configure(cursor="")

    def draw_tracker():
        canvas.delete("tracker")
        for i, stage in enumerate(STAGES):
            st = tracker.states[stage]
            dy = 140 + i * 27
            s = state["scale"]
            size = max(14, round(27 * s))
            key = ("node", st, i, pulse["on"], size, round(state["dw"]))
            img = images.get(key)
            if img is None:
                nx = state["panels"]["pipe"][0] + 38
                def bg_fn(px, py, dy=dy, s=s, nx=nx):
                    return scene_colour(nx + px / s, dy - 13 + py / s)
                img = tk.PhotoImage(data=cached_ppm(
                    f"node-{st}-{i}-{pulse['on']}-{size}-"
                    f"{round(state['dw'])}x{round(state['dh'])}-"
                    f"{round(nx)}-{round(dy)}",
                    lambda: node_ppm(st, i, pulse["on"], size=size,
                                     bg=bg_fn)))
                images[key] = img
            canvas.create_image(X(state["panels"]["pipe"][0] + 38), Y(dy), image=img,
                                anchor="center", tags="tracker")
            suffix = " — parallel" if stage == "compile" and \
                st == "active" else " — cancelled" if \
                st == "blocked" and tracker.cancelled else ""
            text(state["panels"]["pipe"][0] + 70, dy, STAGE_LABELS[stage] + suffix,
                 F(16, "bold" if st in ("active", "blocked")
                   else "normal"),
                 TEXT if st in ("done", "active") else
                 RED if st == "blocked" else "#a39a88",
                 anchor="w", tag="tracker")

    def draw_tools():
        canvas.delete("tools")
        rows = state["tools"] or []
        labels = [("Python", "Python"), ("clang + ld64.lld", None),
                  ("Node", "Node")]
        by_name = {n: (ok, d) for n, ok, d in rows}
        for i, (label, key) in enumerate(labels):
            dy = 402 + i * 28
            if key == "Python" and key in by_name:
                label = f"Python {by_name[key][1]}"
                ok = by_name[key][0]
            elif key == "Node" and key in by_name:
                ok, detail = by_name[key]
                label = f"Node {detail}" if ok else "Node"
            elif key is None:
                ok = by_name.get("clang", (False,))[0] and \
                    by_name.get("lld", (False,))[0]
            else:
                ok = False
            text(state["panels"]["pipe"][0] + 38, dy, label, F(15), "#e8e2d2", anchor="w",
                 tag="tools")
            text(state["dw"] - 80, dy, "● ready" if ok else "○ missing", F(14),
                 GREEN if ok else RED, anchor="e", tag="tools")

    def layout():
        w, h = root.winfo_width(), root.winfo_height()
        if w < 100 or h < 100 or (w, h) == state["size"]:
            return
        if state["size"] != (0, 0) and \
                abs(w - state["size"][0]) <= 8 and \
                abs(h - state["size"][1]) <= 8:
            return  # minor resize: scene stays, no re-render
        state["size"] = (w, h)
        s, dw_d, dh_d, panels = compute_layout(w, h)
        state["scale"] = s
        state["ox"] = state["oy"] = 0.0   # fill window, no letterbox
        state["dw"], state["dh"] = dw_d, dh_d
        state["panels"] = panels
        _SCENE.update(w=dw_d, h=dh_d, panels=panels)
        canvas.delete("all")
        if len(images) > 256:  # bound PhotoImage cache across resizes
            images.clear()
        # scene at half resolution, zoomed 2x: glow/gradient stay
        # smooth, render ~4x faster; disk-cached for instant relaunch
        dw, dh = w, h
        img = images.get(("scene", dw, dh))
        if img is None:
            hw, hh = max(1, (dw + 1) // 2), max(1, (dh + 1) // 2)
            img = tk.PhotoImage(data=scene_ppm_cached(hw, hh))
            if dw > hw:
                img = img.zoom(2, 2)
            images[("scene", dw, dh)] = img
        canvas.create_image(0, 0, image=img,
                            anchor="nw")
        # header
        text(42, 30, "PS3", F(26, "bold"), ACCENT)
        text(108, 30, "N A T I V E", F(26, family=light), TEXT)
        text(state["dw"] - 42, 44, "sign externally  •  no Apple ID inside",
             F(13), "#b8b0a0", anchor="e")
        # hero
        text(80, 122, "PS3  →  NATIVE iOS ENGINE", F(13, "bold"),
             ACCENT)
        text(78, 148, "Your PS3 dump,", F(64, family=light), TEXT)
        text(78, 222, "native on iPhone.", F(58, "bold", "italic"),
             TEXT)
        text(80, 306, "Recompiled ahead of time into a native ARM64 "
                      "guest for iPhone.", F(17), "#cfc9bb")
        text(80, 332, "Quietly, exactly, no emulator, no JIT.",
             F(17), "#cfc9bb")
        cx = 80
        for chip in ("Exact profiles", "Bring your own dump",
                     "iOS 17+"):
            cw = 34 + len(chip) * 9.2
            img = pill_image(f"chip-{chip}", cx, 368, cw, 38,
                             None, "#8a7f6d")
            canvas.create_image(X(cx), Y(368), image=img, anchor="nw")
            text(cx + cw / 2, 387, chip, F(14), "#e8e2d2",
                 anchor="center")
            cx += cw + 12
        if state["building"]:
            draw_button("cancel", 80, 420, 330, 64,
                        "■  CANCELLING…" if state["cancelling"]
                        else "■  CANCEL BUILD", True, cancel_build,
                        danger=True,
                        enabled=not state["cancelling"])
        else:
            draw_button("build", 80, 420, 330, 64, "▶  BUILD GAME",
                        True, do_build_game)
        draw_button("inspect", 428, 420, 220, 64, "Inspect ISO",
                    False, do_inspect_iso)
        # pipeline + tools titles
        px = state["panels"]["pipe"][0] + 38
        text(px, 112, "B U I L D   P I P E L I N E", F(12, "bold"),
             "#c9bfa8", anchor="w")
        text(px, 372, "T O O L S", F(12, "bold"), "#c9bfa8",
             anchor="w")
        text(state["dw"] - 80, 372, "Check tools", F(14, "bold"), ACCENT,
             anchor="e", tag="check")
        clickable("check", lambda: work(do_doctor, "Checking tools…"),
                  enabled=not state["busy"])
        draw_tracker()
        draw_tools()
        # log header + actions
        text(80, 542, "L O G", F(12, "bold"), "#c9bfa8")
        text(150, 542, state["status"], F(13), "#a39a88")
        text(state["dw"] - 80, 542, "Export log", F(15, "bold"), ACCENT,
             anchor="e", tag="export")
        clickable("export", export_log, enabled=not state["busy"])
        text(state["dw"] - 265, 542, "Copy", F(13), "#b8b0a0", anchor="e",
             tag="copy")
        clickable("copy", copy_log, hover_fill=TEXT,
                  enabled=not state["busy"])
        text(state["dw"] - 210, 542, "Clear", F(13), "#b8b0a0", anchor="e",
             tag="clear")
        clickable("clear", clear_log, hover_fill=TEXT,
                  enabled=not state["busy"])
        text(42, state["dh"] - 58, "Unsigned guest + data folder out — signing "
                      "stays in your external app.", F(13), "#8d8574")
        # log widget over panel
        log_h = state["panels"]["log"][3] - 572 - 18
        canvas.create_window(X(80), Y(572), anchor="nw", window=log,
                             width=round((state["dw"] - 170) * s),
                             height=round(log_h * s))
        canvas.create_window(X(state["dw"] - 84), Y(572), anchor="nw",
                             window=scroll, width=8,
                             height=round(log_h * s))
        log.configure(font=(mono, -max(10, round(14 * s))))

    resize_job = {"id": None}

    def on_resize(_e):
        if resize_job["id"]:
            root.after_cancel(resize_job["id"])
        resize_job["id"] = root.after(250, layout)
    root.bind("<Configure>", on_resize)

    pulse_job = {"id": None}

    def tick():
        pulse_job["id"] = None
        if "active" not in tracker.states.values():
            pulse["on"] = True
            return
        pulse["on"] = not pulse["on"]
        draw_tracker()
        pulse_job["id"] = root.after(600, tick)

    def ensure_pulse():
        if pulse_job["id"] is None and \
                "active" in tracker.states.values():
            pulse_job["id"] = root.after(600, tick)

    def refresh_status():
        def check():
            tools = tool_status()  # node subprocess: keep off UI thread
            def apply():
                state["tools"] = tools
                draw_tools()
            post_ui(apply)
        threading.Thread(target=check, daemon=True).start()

    # Worker threads never touch Tk: say()/post_ui() only enqueue;
    # poll_queues() on the main thread drains both every 50 ms.
    # Bounded: a chatty compile must not grow memory without limit
    # if the UI thread stalls; oldest log lines drop first.
    log_queue: queue.Queue = queue.Queue(maxsize=4000)
    ui_queue: queue.Queue = queue.Queue(maxsize=256)
    LOG_CAP = 2000  # lines kept; oldest dropped (export before cap)
    dropped = {"n": 0}

    def post_ui(fn) -> None:
        try:
            ui_queue.put_nowait(fn)
        except queue.Full:
            pass  # stale UI refresh; next layout supersedes it

    def say(msg: str) -> None:
        try:
            log_queue.put_nowait(str(msg))
        except queue.Full:
            try:
                log_queue.get_nowait()
                dropped["n"] += 1
            except queue.Empty:
                pass
            try:
                log_queue.put_nowait(str(msg))
            except queue.Full:
                dropped["n"] += 1

    def flush_log() -> None:
        lines = []
        while True:
            try:
                lines.append(log_queue.get_nowait())
            except queue.Empty:
                break
        if dropped["n"]:
            lines.insert(0, f"[log] {dropped['n']} line(s) dropped "
                            "(UI busy)")
            dropped["n"] = 0
        if not lines:
            return
        for msg in lines:
            tracker.feed(msg)
        draw_tracker()
        ensure_pulse()
        log.configure(state="normal")
        for msg in lines:
            kind = classify_line(msg)
            if kind == "stage" and any(h in msg for h in _DONE_HINTS):
                kind = "done"
            log.insert("end", msg + "\n", kind)
        total = int(log.index("end-1c").split(".")[0])
        if total > LOG_CAP:
            log.delete("1.0", f"{total - LOG_CAP + 1}.0")
        log.see("end")
        log.configure(state="disabled")

    def poll_queues() -> None:
        try:
            while True:
                try:
                    fn = ui_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    fn()
                except Exception:
                    pass  # one bad UI callback must not kill polling
            try:
                flush_log()
            except Exception:
                pass
        finally:
            root.after(50, poll_queues)

    def copy_log():
        flush_log()
        root.clipboard_clear()
        root.clipboard_append(log.get("1.0", "end"))
        state["status"] = "Log copied"
        state["size"] = (0, 0)
        layout()

    def export_log():
        flush_log()
        path = filedialog.asksaveasfilename(
            title="Export log", defaultextension=".log",
            initialfile="ps3native.log",
            filetypes=[("Log", "*.log"), ("Text", "*.txt"),
                       ("All", "*.*")])
        if not path:
            return
        try:
            Path(path).write_text(log.get("1.0", "end"),
                                  encoding="utf-8")
        except OSError as exc:
            state["status"] = f"Log export failed: {exc}"
            state["size"] = (0, 0)
            layout()
            return
        state["status"] = f"Log exported: {path}"
        state["size"] = (0, 0)
        layout()

    def clear_log():
        log.configure(state="normal")
        log.delete("1.0", "end")
        log.configure(state="disabled")

    # --- work plumbing (busy-lock preserved) ---------------------------
    def set_busy(on: bool, label: str = "Ready"):
        state["busy"] = on
        state["status"] = label
        state["size"] = (0, 0)
        layout()

    def work(fn, label="Working…", building=False, token=None) -> None:
        if not busy.acquire(blocking=False):
            say("Already working — wait for the current job to finish.")
            return
        state["building"] = building
        state["cancelling"] = False
        state["token"] = token
        post_ui(lambda: set_busy(True, label))

        def run() -> None:
            try:
                _guard(fn)
            finally:
                busy.release()
                state["building"] = False
                state["cancelling"] = False
                state["token"] = None
                post_ui(lambda: (set_busy(False), refresh_status()))
        threading.Thread(target=run, daemon=True).start()

    def cancel_build() -> None:
        """One click, no dialog: kill subprocess trees, stop pipeline.
        Cached objects/work stay, so Build again resumes."""
        token = state["token"]
        if not state["building"] or token is None or \
                state["cancelling"]:
            return
        state["cancelling"] = True
        state["status"] = "Cancelling build…"
        state["size"] = (0, 0)
        layout()
        threading.Thread(target=token.cancel, daemon=True).start()

    def _guard(fn) -> None:
        try:
            fn()
        except SystemExit as exc:
            # Library code must not SystemExit (load_profile used to);
            # if it does, surface it instead of dying silently.
            say(f"ERROR: {exc.code or exc}")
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
            say(json.dumps(b.inspect_iso(Path(path)), indent=2,
                           default=str))
        work(run, "Inspecting ISO…")

    def do_build_game() -> None:
        path = pick_iso()
        if not path:
            return
        # Profile by the ISO's title ID; picker when ambiguous/none
        # (was: hardcoded BLES00758 for every game).
        profile = None
        try:
            import ps3native_builder as _b
            title = _b.inspect_iso(Path(path)).get("detectedTitleId")
            profile = profile_for_title(title) if title else None
        except Exception:
            profile = None
        if profile is None:
            picked = filedialog.askopenfilename(
                title="Choose game profile",
                initialdir=str(ROOT / "profiles"),
                filetypes=[("Profile JSON", "*.json"), ("All", "*.*")])
            if not picked:
                say("Build cancelled: no profile selected.")
                return
            profile = Path(picked)
        tracker.reset()
        draw_tracker()
        token = CancelToken()

        def run() -> None:
            import pipeline
            try:
                manifest = pipeline.build_game(
                    Path(path), profile,
                    APP_DIR / "work", APP_DIR / "output", log=say,
                    cancel_token=token)
            except BuildCancelled:
                say("[cancel] build cancelled by user — cached "
                    "objects and work preserved; Build again resumes.")
                return
            except pipeline.PipelineBlocked as exc:
                say(f"BLOCKED: {exc}")
                return
            if manifest.get("ipa"):
                say(f"Build complete: {manifest['ipa']} + data folder "
                    f"in {APP_DIR / 'output' / manifest['titleId']}")
            else:
                say(f"Build complete: {manifest['titleId']} guest.dylib "
                    f"({manifest['guestBytes']} bytes) + data folder in "
                    f"{APP_DIR / 'output' / manifest['titleId']} "
                    "(no IPA — see warning above)")
            say("Sign/install with your external signing app — "
                "see INSTALL.txt.")
        work(run, "Building game…", building=True, token=token)

    if os.environ.get("PS3NATIVE_DEMO_BUILDING"):
        # Screenshot hook only: show mid-build UI with Cancel pill.
        state["busy"] = state["building"] = True
        state["status"] = "Building game…"
        for _s in STAGES[:5]:
            tracker.states[_s] = "done"
        tracker.states["compile"] = "active"
        tracker.current = "compile"
    root.update_idletasks()
    layout()  # first paint before any tool subprocess runs
    root.after(50, poll_queues)
    root.after(50, refresh_status)
    say("Welcome. Build game from ISO runs inspect → extract → verify "
        "→ decrypt → lift → compile → package (resumable).")
    say("Supported profiles: see profiles/. Bring your own dump.")
    if os.environ.get("PS3NATIVE_DEMO_BUILDING"):
        for _line in ("[verify] profile executable hash(es) match",
                      "[lift] already done (18 guest sources), skipping",
                      "[compile] 18 source(s), -O1, 3 parallel job(s)",
                      "[compile] \u25b6 3/18 ppu_recomp_002.cpp \u2026",
                      "[compile] \u25b6 4/18 ppu_recomp_003.cpp \u2026",
                      "[compile] \u2713 1/18 ppu_recomp_000.cpp (42s)"):
            say(_line)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(sys.argv[1:]))
