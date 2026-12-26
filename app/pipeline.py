"""Real game build pipeline: ISO -> IPA + guest.dylib + data folder.

Stages (each logged via callback, resumable via a state file):
  inspect -> extract -> verify profile hash -> decrypt SELF (if needed)
  -> lift (ps3recomp tools) -> compile guest (parallel) -> package

Safety rules:
- The user's dump/ISO is only ever read, never modified or deleted.
- Extracted/lifted game code stays in the private work/output dirs;
  nothing game-derived is written into the engine repo tree.
- No signing: output guest.dylib carries an ad-hoc signature that an
  external signing app replaces. This app never handles Apple IDs.
"""
from __future__ import annotations

import hashlib
import json
import os
import plistlib
import struct
import re
import shutil
import subprocess
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
import sys
import time
import zipfile
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parent
for _p in (APP_DIR, ROOT / "builder"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import guest_build  # noqa: E402
import png_icon  # noqa: E402
import runtime_link  # noqa: E402
import spu_overlays  # noqa: E402
from cancel import BuildCancelled, CancelToken  # noqa: E402,F401
import ps3native_builder as builder  # noqa: E402

LIFT_TOOLS = ["ppu_loader.py", "ppu_lifter.py", "gen_hle_nids.py",
              "extract_spu_images.py", "build_spu_workloads.py",
              "extract_jobmods.py", "lift_jobmods.py",
              "spu_lifter.py", "wrap_spu_elf.py"]


def _is_elf(path: Path) -> bool:
    if not path.is_file():
        return False
    with path.open("rb") as handle:
        return handle.read(4) == b"\x7fELF"


class PipelineBlocked(RuntimeError):
    """A stage cannot run yet; message tells the user exactly what to add.
    State is saved first, so re-running resumes instead of restarting."""


def find_ps3recomp(explicit: Path | None = None) -> Path | None:
    """Locate a ps3recomp checkout (bundled tools/ or env override)."""
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    if os.environ.get("PS3NATIVE_PS3RECOMP"):
        candidates.append(Path(os.environ["PS3NATIVE_PS3RECOMP"]))
    candidates += [APP_DIR / "tools" / "ps3recomp",
                   ROOT / "tools" / "ps3recomp",
                   ROOT.parent / "upstream" / "ps3recomp"]
    for cand in candidates:
        if all((cand / "tools" / name).is_file() for name in LIFT_TOOLS):
            return cand
    return None


def find_self_decryptor(explicit: Path | None = None) -> Path | None:
    """Locate a SELF decryptor script (docs/self.mjs style, run by node)."""
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    if os.environ.get("PS3NATIVE_SELF_DECRYPTOR"):
        candidates.append(Path(os.environ["PS3NATIVE_SELF_DECRYPTOR"]))
    candidates += [APP_DIR / "tools" / "self.mjs",
                   ROOT / "tools" / "self.mjs",
                   ROOT.parent / "upstream" / "bakugan-ios" / "docs" / "self.mjs"]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


SHELL_IPA_NAME = "PS3Native-shell.ipa"


def find_shell_ipa(explicit: Path | None = None) -> Path | None:
    """Locate the prebuilt unsigned shell IPA bundled with the app.

    The shell is built once in macOS CI and shipped in the app zip at
    app/shell/PS3Native-shell.ipa; the user's machine never builds it.
    Returns None when absent (package stage then outputs guest+data
    only, with a clear warning) instead of failing the whole build."""
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    if os.environ.get("PS3NATIVE_SHELL_IPA"):
        candidates.append(Path(os.environ["PS3NATIVE_SHELL_IPA"]))
    candidates.append(APP_DIR / "shell" / SHELL_IPA_NAME)
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def parse_param_sfo(data: bytes) -> dict:
    """String fields from PARAM.SFO (PSF), bounds-checked."""
    if len(data) < 20 or data[:4] != b"\x00PSF":
        return {}
    key_table, data_table, count = struct.unpack_from("<III", data, 8)
    fields = {}
    for i in range(min(count, 512)):
        entry = 20 + i * 16
        if entry + 16 > len(data):
            break
        key_off, fmt, length, _max, data_off = struct.unpack_from(
            "<HHIII", data, entry)
        if fmt not in (0x0200, 0x0204):
            continue
        k = key_table + key_off
        end = data.find(b"\x00", k)
        if end < 0:
            continue
        key = data[k:end].decode("ascii", "ignore")
        start = data_table + data_off
        value = data[start:start + length].split(b"\x00")[0]
        if key and value:
            fields[key] = value.decode("utf-8", "ignore")
    return fields


def game_display_title(fields: dict, title_id: str) -> str:
    title = fields.get("TITLE") or next(
        (fields[k] for k in sorted(fields)
         if k.startswith("TITLE_") and k != "TITLE_ID"), "")
    title = title.replace("\u2122", "").replace("\u00ae", "").strip()
    return title or title_id


def ipa_filename(title: str, title_id: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-")
    return f"{stem or title_id}.ipa"



def _package_ipa(shell_ipa: Path, guest: Path, output: Path,
                 title_id: str, log, cancel_token=None,
                 game_title: str | None = None,
                 icon_png: bytes | None = None) -> Path:
    """Insert guest.dylib into shell IPA -> <Game-Name>.ipa.

    Per-game identity (nxnative-style): CFBundleDisplayName/Name =
    game title, AppIcon sizes generated from the game's ICON0.PNG.
    Engine icon remains only as shell fallback when no game icon.

    Copies only Payload/<App>.app entries, preserving entry order,
    compression type and unix permissions (the app binary's executable
    bit must survive). An existing guest.dylib entry is replaced in
    place. No signing: the external signer signs the finished IPA.
    Written to a temp file and atomically renamed, so a cancelled or
    failed package never leaves a half-written IPA behind.
    Raises ValueError/BadZipFile/OSError on an unusable shell."""
    display = game_title or title_id
    final = output / ipa_filename(display, title_id)
    tmp = output / f".{final.name}.tmp"
    icons = {}
    if icon_png:
        try:
            icons = png_icon.icon_set(icon_png)
        except ValueError as exc:
            log(f"[package] WARNING game icon unusable ({exc}); "
                "keeping engine icon")
    with zipfile.ZipFile(shell_ipa) as zin:
        infos = zin.infolist()
        app_roots = set()
        for info in infos:
            parts = info.filename.split("/")
            if len(parts) >= 2 and parts[0] == "Payload" \
                    and parts[1].endswith(".app"):
                app_roots.add(parts[1])
        if len(app_roots) != 1:
            raise ValueError(
                f"shell IPA must contain exactly one Payload/*.app, "
                f"found {sorted(app_roots) or 'none'}")
        app = app_roots.pop()
        guest_entry = f"Payload/{app}/guest.dylib"
        plist_entry = f"Payload/{app}/Info.plist"
        icon_entries = {f"Payload/{app}/{name}": data
                        for name, data in icons.items()}
        written_icons = set()
        prefix = f"Payload/{app}/"
        guest_written = False
        seen: set[str] = set()
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
                for info in infos:
                    if cancel_token is not None:
                        cancel_token.check()
                    name = info.filename
                    if not (name in ("Payload/", prefix.rstrip("/"))
                            or name.startswith(prefix)):
                        continue  # drop iTunesMetadata, __MACOSX, etc.
                    if name in seen:
                        continue  # duplicate entry: first copy wins
                    seen.add(name)
                    parts = name.split("/")
                    if name.startswith("/") or ".." in parts \
                            or "\\" in name:
                        raise ValueError(f"unsafe entry in shell IPA: {name!r}")
                    # Preserve order/compression/permissions; drop extra
                    # fields (stale zip64 sizes) and comments.
                    entry = zipfile.ZipInfo(name, date_time=info.date_time)
                    entry.compress_type = info.compress_type
                    entry.external_attr = info.external_attr
                    entry.internal_attr = info.internal_attr
                    entry.create_system = info.create_system
                    if name == plist_entry:
                        entry.compress_type = zipfile.ZIP_DEFLATED
                        if info.file_size > 4 * 1024 * 1024:
                            raise ValueError("shell Info.plist too large")
                        info_plist = plistlib.loads(zin.read(info)) or {}
                        if not isinstance(info_plist, dict):
                            raise ValueError("shell Info.plist not a dict")
                        info_plist["CFBundleDisplayName"] = display
                        info_plist["CFBundleName"] = display
                        if icons:
                            names = [n[:-4] for n in icons]
                            for key in ("CFBundleIcons",
                                        "CFBundleIcons~ipad"):
                                info_plist[key] = {
                                    "CFBundlePrimaryIcon": {
                                        "CFBundleIconFiles": names,
                                        "UIPrerenderedIcon": False}}
                        zout.writestr(entry, plistlib.dumps(info_plist))
                    elif name in icon_entries:
                        entry.compress_type = zipfile.ZIP_DEFLATED
                        zout.writestr(entry, icon_entries[name])
                        written_icons.add(name)
                    elif name == guest_entry:
                        entry.compress_type = zipfile.ZIP_DEFLATED
                        with guest.open("rb") as src, \
                                zout.open(entry, "w") as dst:
                            shutil.copyfileobj(src, dst, 1024 * 1024)
                        guest_written = True
                    elif name.endswith("/"):
                        zout.writestr(entry, b"")
                    else:
                        with zin.open(info) as src, \
                                zout.open(entry, "w") as dst:
                            shutil.copyfileobj(src, dst, 1024 * 1024)
                for name, data in icon_entries.items():
                    if name not in written_icons:
                        entry = zipfile.ZipInfo(name)
                        entry.compress_type = zipfile.ZIP_DEFLATED
                        entry.external_attr = 0o644 << 16
                        entry.create_system = 3
                        zout.writestr(entry, data)
                if not guest_written:
                    entry = zipfile.ZipInfo(guest_entry)
                    entry.compress_type = zipfile.ZIP_DEFLATED
                    entry.external_attr = 0o755 << 16
                    entry.create_system = 3
                    with guest.open("rb") as src, \
                            zout.open(entry, "w") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    with zipfile.ZipFile(tmp) as zcheck:
        names = set(zcheck.namelist())
        if guest_entry not in names or plist_entry not in names:
            tmp.unlink(missing_ok=True)
            raise ValueError("packaged IPA missing guest/plist entry")
        if icons and not all(n in names for n in icon_entries):
            tmp.unlink(missing_ok=True)
            raise ValueError("packaged IPA missing icon entries")
    tmp.replace(final)
    log(f"[package] IPA: {final} "
        f"({final.stat().st_size / 2**20:.1f} MiB, guest inside {app}, "
        f"name '{display}', icons {len(icons) or 'engine'})")
    return final


def _install_text(title_id: str, ipa_name: str | None) -> str:
    if ipa_name:
        return (
            f"PS3Native output — {title_id}\n"
            "==========================\n\n"
            f"1. Sign {ipa_name} with your external signing app "
            "(Impactor, Sideloadly, AltStore/SideStore, ESign), "
            "preserving the extended-virtual-addressing and "
            "increased-memory-limit entitlements. PS3Native itself "
            "never signs and never handles Apple IDs.\n"
            "2. Install the signed IPA on your iPhone/iPad.\n"
            "3. Copy the CONTENTS of the data folder (PS3_GAME, "
            "dev_hdd0, savedata) into the app's folder in Files "
            "(On My iPhone -> PS3Native). Do not rename anything.\n"
            "4. Launch the game from the shell launcher.\n")
    return (
        f"PS3Native output — {title_id}\n"
        "==========================\n\n"
        "No IPA was produced: the prebuilt shell was missing "
        "(app/shell/PS3Native-shell.ipa). guest.dylib + data/ are "
        "complete. Add the shell IPA there and run Build again — "
        "completed stages are skipped, only packaging re-runs.\n\n"
        "Then: sign the IPA with your external signing app "
        "(Impactor, Sideloadly, AltStore/SideStore, ESign) preserving "
        "the extended-virtual-addressing and increased-memory-limit "
        "entitlements, install it, copy the CONTENTS of data/ "
        "(PS3_GAME, dev_hdd0, savedata) into the app's folder in "
        "Files (On My iPhone -> PS3Native), and launch.\n")


class _State:
    """JSON stage markers keyed by input fingerprint, for resume."""

    def __init__(self, path: Path, fingerprint: str):
        self.path = path
        self.fingerprint = fingerprint
        self.done: dict[str, dict] = {}
        if path.is_file():
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(saved, dict) and \
                        saved.get("fingerprint") == fingerprint and \
                        isinstance(saved.get("done"), dict):
                    self.done = {k: v for k, v in saved["done"].items()
                                 if isinstance(v, dict)}
            except (ValueError, OSError):
                self.done = {}  # corrupt state: redo stages, never crash

    def has(self, stage: str) -> bool:
        return stage in self.done

    def mark(self, stage: str, info: dict) -> None:
        self.done[stage] = {**info, "at": int(time.time())}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(
            {"fingerprint": self.fingerprint, "done": self.done}, indent=2),
            encoding="utf-8")
        tmp.replace(self.path)  # atomic: a crash mid-write keeps old state


def _copy_tree_resumable(src: Path, dst: Path, log,
                         cancel_token=None) -> int:
    """Copy src->dst skipping same-size files; returns files copied."""
    copied = 0
    for path in sorted(src.rglob("*")):
        if cancel_token is not None:
            cancel_token.check()
        if path.is_dir():
            continue
        target = dst / path.relative_to(src)
        if target.is_file() and not target.is_symlink():
            ts, ps = target.stat(), path.stat()
            if ts.st_size == ps.st_size and \
                    ts.st_mtime_ns == ps.st_mtime_ns:
                continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied += 1
    log(f"[package] data: {copied} file(s) copied, rest already present")
    return copied

def entry_shim(title_id: str = "BLES00758") -> str:
    if not re.fullmatch(r"[A-Z]{4}[0-9]{5}", title_id or ""):
        raise ValueError(f"invalid title id for C symbols: {title_id!r}")
    """Generated guest entry: stage2/3 boot.

    Runtime init (proven env knobs first -- SPU_INTERP_UNLIFTED=1,
    GCM_HANDLER_THREAD=1 -- then arena, settings env, ELF,
    PARAM.SFO title, HLE/lv2/SPU registration), then frame-clock
    thread (60Hz vblank/flip + FIFO drain, upstream boot_main
    cadence), watchdog heartbeat (last HLE, inflight, flips,
    presented/draws, main ctx cia/lr), and ppu_run(entry,
    0x0FF00000) on a dedicated 256MB-stack guest thread (Bakugan
    iOS proven size; was 64MB). PLAY dispatches async and returns
    0 immediately; the shell polls ps3native_guest_state/flips/
    last_hle/rc (0 idle, 1 running, 2 exited) instead of treating
    that 0 as "entry finished". Second PLAY while running is a
    no-op log; after guest exit it reports rc (relaunch to reboot).
    """
    spu_register = f"ps3native_{title_id.lower()}_spu_register_all"
    return r"""/* Generated by PS3Native pipeline: guest entry + host symbols.
 * Stage 2/3: runtime init, frame clock, watchdog, ppu_run boot on a
 * dedicated guest thread (mirror of upstream boot_main sequence). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include <pthread.h>
#include <time.h>

/* TLS objects lifted code references are defined by linked runtime
 * TUs -- defining them here is duplicate-symbol (verified). */
uint8_t *vm_base = 0;
typedef void (*ps3_guest_caller_fn)(uint32_t, uint64_t, uint64_t, uint64_t,
                                    uint64_t, uint64_t, uint64_t, uint64_t,
                                    uint64_t);
uint64_t ppu_guest_call(uint32_t, uint64_t, uint64_t, uint64_t, uint64_t,
                        uint64_t, uint64_t, uint64_t, uint64_t);
static void ps3native_guest_caller(uint32_t opd, uint64_t a0, uint64_t a1,
                                   uint64_t a2, uint64_t a3, uint64_t a4,
                                   uint64_t a5, uint64_t a6, uint64_t a7) {
    ppu_guest_call(opd, a0, a1, a2, a3, a4, a5, a6, a7);
}
extern ps3_guest_caller_fn g_ps3_guest_caller;
void ps3_load_prx_modules(void) { /* no lifted PRX modules in this build */ }
extern const char *ppu_vfs_root;

uint32_t ppu_load_elf(const char *path);
void ppu_recomp_register(void);
void ppu_hle_init(void);
void ppu_sysprx_register(void);
void ppu_fs_register(void);
void lv2_init_syscalls(void);
int ppu_run(uint32_t entry_opd, uint32_t stack_top);
void cellGame_init_from_paramsfo(const char *sfo_path);
void __SPU_REGISTER__(void);
void __JOBMODS_REGISTER__(void);
/* Frame clock (libs/video/cellGcmSys.c): ticks mark vblank/flip
 * pending; guest threads deliver handlers via ppu_gcm_pump. */
void cellGcmTickVBlank(void);
void cellGcmTickFlip(void);
void cellGcm_rsx_process_fifo(void);
void cellGcm_fifo_kick_wait(unsigned ms);
int cellGcm_take_flip_pending(void);
/* Software present backend (app/guest_present.c): shell blits the
 * published BGRA framebuffer; replaces null-backend vtable. */
int ps3native_present_init(uint32_t width, uint32_t height);
void ps3native_present_frame(void);
/* Present diagnostics (app/guest_present.c, always linked): frames
 * published with new pixels + backend draw calls, for heartbeat. */
uint64_t ps3native_guest_presented(void);
uint64_t ps3native_guest_clears(void);
uint64_t ps3native_guest_blits(void);
uint64_t ps3native_guest_nonzero(void);
uint64_t ps3native_guest_draws(void);
unsigned cellGcm_flip_request_count(void);
/* Watchdog breadcrumbs (runtime/ppu/ppu_hle.cpp). */
extern uint32_t g_last_hle_nid;
extern const char *g_last_hle_name;
extern const char *g_hle_inflight[64];
extern int g_sys_process_exit_called;
extern int32_t g_sys_process_exit_code;
/* Main guest ctx (ppu_loader.cpp); layout mirrors ppu_context.h:
 * gpr[32] fpr[32] vr[32]x16 cr lr ctr xer fpscr vscr cia ... */
struct ps3n_ctx_head {
    uint64_t gpr[32]; double fpr[32]; uint8_t vr[32][16];
    uint32_t cr; uint32_t _pad0; uint64_t lr; uint64_t ctr;
    uint32_t xer; uint32_t fpscr; uint32_t vscr; uint32_t _pad1;
    uint64_t cia;
};
extern struct ps3n_ctx_head *volatile g_ppu_main_ctx;

#define PS3N_VM_SIZE 0x100010000ull
#define PS3N_STACK_TOP 0x0FF00000u /* boot_main STACK_TOP */
static int ps3native_alloc_arena(void) {
    if (vm_base) return 0;
    size_t want = (size_t)PS3N_VM_SIZE;
    uint8_t *raw = mmap(0, want * 2, PROT_READ | PROT_WRITE,
                        MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (raw == MAP_FAILED) return -1;
    uint8_t *aligned = (uint8_t *)(((uintptr_t)raw + 0xFFFFFFFFull)
                                   & ~0xFFFFFFFFull);
    if (aligned > raw) munmap(raw, (size_t)(aligned - raw));
    if (raw + want * 2 > aligned + want)
        munmap(aligned + want, (size_t)((raw + want * 2) - (aligned + want)));
    vm_base = aligned;
    return 0;
}

static uint64_t ps3n_now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000ull + (uint64_t)ts.tv_nsec / 1000000ull;
}
static void ps3n_log(const char *msg) {
    printf("[ps3native] %s\n", msg);
    fflush(stdout);
}

/* ---- settings: Documents/ps3native-settings.json (shell writes) ----
 * Mapped to real upstream env knobs where they exist; anything the
 * backend cannot honor is logged not-applied, never faked. */
static int ps3n_json_bool(const char *buf, const char *key, int dflt) {
    char pat[64]; snprintf(pat, sizeof pat, "\"%s\"", key);
    const char *p = strstr(buf, pat);
    if (!p) return dflt;
    p = strchr(p + strlen(pat), ':');
    if (!p) return dflt;
    p++;
    while (*p == ' ' || *p == '\t') p++;
    if (!strncmp(p, "true", 4)) return 1;
    if (!strncmp(p, "false", 5)) return 0;
    return dflt;
}
static double ps3n_json_num(const char *buf, const char *key, double dflt) {
    char pat[64]; snprintf(pat, sizeof pat, "\"%s\"", key);
    const char *p = strstr(buf, pat);
    if (!p) return dflt;
    p = strchr(p + strlen(pat), ':');
    if (!p) return dflt;
    return strtod(p + 1, 0);
}
static int ps3n_json_str(const char *buf, const char *key,
                         char *out, size_t cap) {
    char pat[64]; snprintf(pat, sizeof pat, "\"%s\"", key);
    const char *p = strstr(buf, pat);
    if (!p) return 0;
    p = strchr(p + strlen(pat), ':');
    if (!p) return 0;
    p = strchr(p, '"');
    if (!p) return 0;
    p++;
    size_t n = 0;
    while (p[n] && p[n] != '"' && n + 1 < cap) { out[n] = p[n]; n++; }
    out[n] = 0;
    return 1;
}
static void ps3n_apply_settings(const char *home) {
    char path[1200];
    snprintf(path, sizeof path, "%s/Documents/ps3native-settings.json", home);
    FILE *f = fopen(path, "rb");
    if (!f) { ps3n_log("settings: none (defaults 720p, FXAA off)"); return; }
    static char buf[8192];
    size_t n = fread(buf, 1, sizeof buf - 1, f);
    fclose(f);
    buf[n] = 0;
    char val[64], env[64];
    if (ps3n_json_str(buf, "internalResolution", val, sizeof val)) {
        int w = 1280, h = 720;
        if (!strcmp(val, "1080p") || !strcmp(val, "1.5x")) { w = 1920; h = 1080; }
        else if (!strcmp(val, "1440p") || !strcmp(val, "2x")) { w = 2560; h = 1440; }
        else if (!strcmp(val, "2160p") || !strcmp(val, "4k") || !strcmp(val, "3x")) { w = 3840; h = 2160; }
        else if (!strcmp(val, "540p") || !strcmp(val, "0.75x")) { w = 960; h = 540; }
        snprintf(env, sizeof env, "%d", w); setenv("RSX_W", env, 1);
        snprintf(env, sizeof env, "%d", h); setenv("RSX_H", env, 1);
        printf("[ps3native] settings internalResolution=%s -> RSX %dx%d\n",
               val, w, h);
    }
    if (ps3n_json_bool(buf, "fxaa", 0)) {
        setenv("PS3_AA", "fxaa", 1);
        ps3n_log("settings fxaa=on -> PS3_AA=fxaa (Metal backend)");
    }
    double sharp = ps3n_json_num(buf, "sharpnessCAS", 0.0);
    if (sharp > 0.0) {
        if (sharp > 1.0) sharp /= 100.0; /* shell slider is 0-100 */
        snprintf(env, sizeof env, "%.3f", sharp);
        setenv("PS3_SHARPEN", env, 1);
        printf("[ps3native] settings sharpnessCAS=%.3f -> PS3_SHARPEN\n", sharp);
    }
    double aniso = ps3n_json_num(buf, "anisotropicFiltering", 0.0);
    if (aniso > 0.0) {
        snprintf(env, sizeof env, "%d", (int)aniso);
        setenv("PS3_ANISO", env, 1);
        printf("[ps3native] settings anisotropic=%d -> PS3_ANISO\n", (int)aniso);
    }
    if (ps3n_json_str(buf, "upscaling", val, sizeof val) &&
        strcmp(val, "off") && strcmp(val, "none")) {
        setenv("PS3_UPSCALE", "metalfx", 1);
        printf("[ps3native] settings upscaling=%s -> PS3_UPSCALE=metalfx "
               "(applies if MetalFX available on device)\n", val);
    }
    if (ps3n_json_str(buf, "colorProfile", val, sizeof val) &&
        strcmp(val, "default"))
        printf("[ps3native] settings colorProfile=%s NOT APPLIED "
               "(no backend color-profile path yet)\n", val);
    if (ps3n_json_bool(buf, "hdTextures", 0))
        ps3n_log("settings hdTextures=on NOT APPLIED "
                 "(no HD texture pack installed for this title)");
    fflush(stdout);
}

/* ---- stage2 threads ---- */
static volatile int s_guest_running = 0;
static volatile int s_guest_done = 0;
static volatile int s_guest_rc = 0;
static volatile unsigned s_frames = 0;
static uint32_t s_entry_opd = 0;
static uint64_t s_boot_ms = 0;

/* ---- guest state ABI (shell polls this; entry returns 0 async) ----
 * 0 idle (never dispatched / sync init failure), 1 running,
 * 2 exited (rc valid).  Without this the shell saw entry return 0
 * and dropped out of .running, killing HUD/status while the guest
 * was still booting, and a guest death was invisible. */
int ps3native_guest_state(void) {
    if (s_guest_done) return 2;
    if (s_guest_running) return 1;
    return 0;
}
unsigned ps3native_guest_flips(void) {
    return cellGcm_flip_request_count();
}
const char *ps3native_guest_last_hle(void) {
    return g_last_hle_name ? g_last_hle_name : "";
}
int ps3native_guest_rc(void) { return s_guest_rc; }

static void *ps3n_frame_clock(void *arg) {
    (void)arg;
    ps3n_log("frame clock thread up (60Hz vblank/flip + FIFO drain)");
    uint64_t next_tick = ps3n_now_ms();
    unsigned last_flip_count = 0;
    while (!s_guest_done) {
        cellGcm_fifo_kick_wait(4);
        uint64_t now = ps3n_now_ms();
        int fired = 0;
        while ((int64_t)(now - next_tick) >= 0 && fired < 240) {
            cellGcmTickVBlank();
            cellGcmTickFlip();
            if (cellGcm_take_flip_pending()) {
                s_frames++;
                ps3native_present_frame();
            }
            cellGcm_rsx_process_fifo();
            next_tick += 16; /* ~60Hz, boot_main cadence */
            fired++;
        }
        if (fired >= 240) next_tick = now;
        if (cellGcm_take_flip_pending()) {
            s_frames++;
            ps3native_present_frame();
        }
        cellGcm_rsx_process_fifo();
        /* PrepareFlip titles never set flip_pending (upstream
         * template fallback): present on flip-count change, and
         * freely before first flip. Dirty gate makes extra calls
         * cheap; empty flip still advances counter. */
        unsigned flip_count = cellGcm_flip_request_count();
        if (flip_count != last_flip_count || flip_count == 0) {
            if (flip_count) {
                s_frames++;
                ps3native_present_frame();
            }
            last_flip_count = flip_count;
        }
    }
    printf("[ps3native] frame clock stop: %u flips presented\n", s_frames);
    fflush(stdout);
    return 0;
}

static void *ps3n_watchdog(void *arg) {
    (void)arg;
    unsigned last_flips = 0;
    while (!s_guest_done) {
        struct timespec ts = {2, 0};
        nanosleep(&ts, 0);
        if (s_guest_done) break;
        int inflight = 0;
        const char *in_name = "";
        for (int i = 0; i < 64; i++)
            if (g_hle_inflight[i]) { inflight++; in_name = g_hle_inflight[i]; }
        uint32_t cia = 0, lr = 0;
        struct ps3n_ctx_head *ctx = g_ppu_main_ctx;
        if (ctx) { cia = (uint32_t)ctx->cia; lr = (uint32_t)ctx->lr; }
        unsigned flips = cellGcm_flip_request_count();
        printf("[ps3native] heartbeat t=%llus flips=%u (+%u) "
               "presented=%llu draws=%llu clears=%llu blits=%llu nonzero=%llu "
               "lastHLE=0x%08X %s inflight=%d%s%s cia=0x%08X lr=0x%08X\n",
               (unsigned long long)((ps3n_now_ms() - s_boot_ms) / 1000),
               flips, flips - last_flips,
               (unsigned long long)ps3native_guest_presented(),
               (unsigned long long)ps3native_guest_draws(),
               (unsigned long long)ps3native_guest_clears(),
               (unsigned long long)ps3native_guest_blits(),
               (unsigned long long)ps3native_guest_nonzero(),
               g_last_hle_nid,
               g_last_hle_name ? g_last_hle_name : "", inflight,
               inflight ? " in " : "", in_name, cia, lr);
        fflush(stdout);
        last_flips = flips;
    }
    return 0;
}

static void *ps3n_guest_thread(void *arg) {
    (void)arg;
    printf("[ps3native] guest thread: ppu_run entry OPD 0x%08X "
           "stack top 0x%08X host stack 256MB\n",
           s_entry_opd, PS3N_STACK_TOP);
    fflush(stdout);
    int rc = ppu_run(s_entry_opd, PS3N_STACK_TOP);
    s_guest_rc = g_sys_process_exit_called ? g_sys_process_exit_code : rc;
    printf("[ps3native] ppu_run returned %d (guest rc %d, flips %u, "
           "presented %llu, draws %llu, lastHLE %s)\n",
           rc, s_guest_rc, cellGcm_flip_request_count(),
           (unsigned long long)ps3native_guest_presented(),
           (unsigned long long)ps3native_guest_draws(),
           g_last_hle_name ? g_last_hle_name : "");
    fflush(stdout);
    /* rc is set before done flips state to 2 (exited) for the shell. */
    s_guest_done = 1;
    s_guest_running = 0;
    return 0;
}

static int ps3n_spawn(void *(*fn)(void *), size_t stack, const char *name) {
    pthread_attr_t attr;
    pthread_t th;
    if (pthread_attr_init(&attr) != 0) return -1;
    if (stack) pthread_attr_setstacksize(&attr, stack);
    int rc = pthread_create(&th, &attr, fn, 0);
    pthread_attr_destroy(&attr);
    if (rc != 0) {
        printf("[ps3native] ERROR spawn %s failed rc=%d\n", name, rc);
        fflush(stdout);
        return -1;
    }
    pthread_detach(th);
    return 0;
}

static int s_init_done = 0;
int ps3native_guest_entry(void) {
    if (s_guest_running) {
        ps3n_log("PLAY: guest already running");
        return 0;
    }
    if (s_guest_done) {
        printf("[ps3native] guest already finished rc=%d "
               "(relaunch app to boot again)\n", s_guest_rc);
        fflush(stdout);
        return s_guest_rc;
    }
    if (!s_init_done) {
        ps3n_log("guest entry: runtime init + boot");
        /* Proven/candidate runtime knobs, set before any HLE/lv2/
         * SPU/GCM registration: both are lazily cached on first
         * read upstream (spu_channels.c / cellGcmSys.c), so setting
         * them later would silently not apply.
         * SPU_INTERP_UNLIFTED=1: Bakugan iOS proven -- unlifted SPU
         * code runs via interpreter instead of dying.
         * GCM_HANDLER_THREAD=1: candidate -- vblank/flip handlers
         * delivered on a dedicated interrupt thread. */
        setenv("SPU_INTERP_UNLIFTED", "1", 1);
        setenv("GCM_HANDLER_THREAD", "1", 1);
        /* Bakugan iOS proven present knobs: accumulate full frame
         * before present, full-frame FIFO pacing, 720p internal. */
        /* Upstream Bakugan boot parity (main.m): language + fps cap
         * the title's stream/state machine expects.  Dead knobs
         * RSX_ACCUM_FRAME/GCM_FULL_FRAMES/PS3_INTERNAL removed:
         * audit showed only the excluded D3D12 backend reads them,
         * our software present backend never did. */
        setenv("PS3_LANG", "en", 1);
        setenv("PS3_FPS_CAP", "30", 1);
        setenv("GCM_FLIPCB_ONTICK", "1", 1);
        setenv("SPU_OVL_DIAG", "1", 1);
        ps3n_log("env SPU_INTERP_UNLIFTED=1 GCM_HANDLER_THREAD=1 "
                 "(set before registration)");
        g_ps3_guest_caller = ps3native_guest_caller;
        if (ps3native_alloc_arena() != 0) {
            ps3n_log("ERROR guest arena mmap failed");
            return 3;
        }
        printf("[ps3native] guest arena %p (4GB aligned)\n", (void *)vm_base);
        static char s_root[1024];
        static char s_elf[1200];
        const char *home = getenv("HOME");
        if (!home || !*home) home = ".";
        ps3n_apply_settings(home);
        const char *subs[3] = {"game", "data", ""};
        s_elf[0] = 0;
        for (int i = 0; i < 3; i++) {
            if (subs[i][0])
                snprintf(s_root, sizeof s_root, "%s/Documents/%s", home, subs[i]);
            else
                snprintf(s_root, sizeof s_root, "%s/Documents", home);
            snprintf(s_elf, sizeof s_elf, "%s/PS3_GAME/USRDIR/EBOOT.elf", s_root);
            if (access(s_elf, 0) == 0) break;
            s_elf[0] = 0;
        }
        if (!s_elf[0]) {
            snprintf(s_root, sizeof s_root, "%s/Documents/game", home);
            snprintf(s_elf, sizeof s_elf, "%s/PS3_GAME/USRDIR/EBOOT.elf", s_root);
        }
        printf("[ps3native] data root %s\n", s_root);
        fflush(stdout);
        ppu_vfs_root = s_root;
        /* Authoritative VFS/save roots (shell sets same values;
         * entry wins so layout cannot desync). */
        static char s_hdd0[1200], s_hdd1[1200];
        snprintf(s_hdd0, sizeof s_hdd0, "%s/dev_hdd0", s_root);
        snprintf(s_hdd1, sizeof s_hdd1, "%s/dev_hdd1", s_root);
        setenv("PS3_VFS_ROOT", s_root, 1);
        setenv("PS3_GAMEDATA_ROOT", s_root, 1);
        setenv("PS3_HDD0_ROOT", s_hdd0, 1);
        setenv("PS3_HDD1_ROOT", s_hdd1, 1);
        /* Writable save roots (cellSaveData/cellGame build under
         * dev_hdd0/game/<TITLE_ID> via VFS; create parents early). */
        char dir[1200];
        const char *mk[7] = {"dev_hdd0", "dev_hdd0/game",
                             "dev_hdd0/home", "dev_hdd0/home/00000001",
                             "dev_hdd0/home/00000001/savedata",
                             "dev_hdd1", "savedata"};
        for (int i = 0; i < 7; i++) {
            snprintf(dir, sizeof dir, "%s/%s", s_root, mk[i]);
            mkdir(dir, 0755);
        }
        s_entry_opd = ppu_load_elf(s_elf);
        if (s_entry_opd)
            printf("[ps3native] EBOOT.elf loaded, entry OPD 0x%08X\n",
                   s_entry_opd);
        else
            printf("[ps3native] EBOOT.elf not loaded from %s\n", s_elf);
        fflush(stdout);
        /* Real title id/name from PARAM.SFO (boot_main order). */
        char sfo[1200];
        snprintf(sfo, sizeof sfo, "%s/PS3_GAME/PARAM.SFO", s_root);
        cellGame_init_from_paramsfo(sfo);
        ppu_recomp_register();
        ps3_load_prx_modules();
        ppu_hle_init();
        ppu_sysprx_register();
        ppu_fs_register();
        lv2_init_syscalls();
        __SPU_REGISTER__();
        __JOBMODS_REGISTER__();
        s_init_done = 1;
        ps3n_log("init OK: vm+HLE+lv2+SPU registered");
    }
    if (!s_entry_opd) return 2;
    if (ps3native_present_init(1280, 720) == 0)
        ps3n_log("present backend up: 1280x720 BGRA (shell blit)");
    else
        ps3n_log("present backend init FAILED (headless boot)");
    s_boot_ms = ps3n_now_ms();
    s_guest_running = 1;
    /* Guest host stack 256MB (Bakugan iOS proven), not 64MB: deep
     * lifted call chains + HLE run on this thread.  Virtual until
     * touched, so the reservation itself costs no resident memory. */
    if (ps3n_spawn(ps3n_frame_clock, 4u * 1024 * 1024, "frame-clock") != 0 ||
        ps3n_spawn(ps3n_watchdog, 1024 * 1024, "watchdog") != 0 ||
        ps3n_spawn(ps3n_guest_thread, 256u * 1024 * 1024, "guest") != 0) {
        s_guest_running = 0;
        s_guest_rc = 4;
        s_guest_done = 1;
        return 4;
    }
    ps3n_log("boot dispatched: guest thread running, watch heartbeat");
    /* Async dispatch: 0 means "booting", not "finished".  Shell
     * polls ps3native_guest_state() for running/exited + rc. */
    ps3n_log("entry returning 0 (async; guest state=running)");
    return 0;
}
const char *ps3native_guest_name(void) { return "PS3Native guest"; }
""".replace("__SPU_REGISTER__", spu_register).replace(
        "__JOBMODS_REGISTER__",
        f"ps3native_{title_id.lower()}_jobmods_register_all")


ENTRY_SHIM = entry_shim()


_FUNC_DECL = re.compile(r"void\s+(func_[0-9A-F]{8})\s*\(")
_FUNC_DEF = re.compile(r"^void\s+(func_[0-9A-F]{8})\s*\(", re.M)


def halt_stubs_text(recompiled: Path) -> str:
    """Trap stubs for lifted functions declared but never defined.

    The lifter emits ``void func_XXXXXXXX(ppu_context*); /* external */``
    declarations for addresses it could not lift (halt/data region;
    Bakugan BLES00758: 43 in 0x0055xxxx-0x0056xxxx) and other chunks
    reference them, so dyld refuses the whole guest at dlopen
    (``symbol not found in flat namespace '__Z13func_0055F05C...'``,
    device 2026-12-26) even though stage-1 entry never calls them.
    A stub per missing function lets the guest load; if execution
    ever reaches one it logs the guest address and aborts loudly
    instead of silently pretending the function ran.

    Declaration scan requires the ``void func_...`` form: a bare
    ``func_[0-9A-F]{8}`` scan also matches comment mentions
    (ppu_recomp.h cites inFamous's func_0041CF98) and would stub
    functions this title never declared."""
    header = recompiled / "ppu_recomp.h"
    declared: set[str] = set()
    if header.is_file():
        declared = set(_FUNC_DECL.findall(
            header.read_text(encoding="utf-8", errors="ignore")))
    defined: set[str] = set()
    for chunk in sorted(recompiled.glob("ppu_recomp_*.cpp")):
        defined |= set(_FUNC_DEF.findall(
            chunk.read_text(encoding="utf-8", errors="ignore")))
    missing = sorted(declared - defined)
    lines = [
        "/* Generated by PS3Native pipeline: trap stubs for lifted",
        " * functions declared in ppu_recomp.h but defined in no chunk",
        " * (lifter halt/data region). Without these, dyld refuses the",
        " * whole guest at dlopen. Reaching one is a lift gap: log the",
        " * guest address and abort, never fake a return. */",
        "#include <stdio.h>",
        "#include <stdlib.h>",
        "",
        "struct ppu_context;",
        "",
    ]
    for name in missing:
        lines += [
            f"void {name}(ppu_context*) {{",
            f'    printf("[ps3native] HALT: unlifted guest function '
            f'{name} (0x{name[5:]}) reached; aborting\\n");',
            "    fflush(stdout);",
            "    abort();",
            "}",
            "",
        ]
    if not missing:
        lines.append("/* No missing lifted functions in this build. */")
    return "\n".join(lines) + "\n"


def _write_if_changed(path: Path, text: str) -> None:
    """Write only on content change: mtime-stable for object cache."""
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def patched_sys_fs_text(original: str, source_dir: Path) -> str:
    """sys_fs.c with case-insensitive resolution hooked into
    ps3_vfs_ps3game_fallback -- the one function all three path
    translators (sys_fs, cellFs, ppu_fs) call last.  Disc trees
    carry uppercase names (D00.BIN, *.PAST); titles open lowercase
    (d00.bin); iOS container APFS is case-sensitive, so without
    this the archive open fails ENOENT and the title clear-blacks
    with draws=0.  Relative quote-includes are made absolute so the
    patched copy can live in the private lift dir."""
    anchor = "void ps3_vfs_ps3game_fallback(char* path, size_t cap)\n{"
    if anchor not in original:
        raise PipelineBlocked(
            "ps3recomp sys_fs.c changed shape (fallback anchor "
            "missing); case-insensitive path patch needs updating "
            "before building, refusing to build a guest that "
            "cannot open lowercase paths on iOS.")
    text = original.replace(
        anchor,
        "static void ps3_vfs_ps3game_fallback_orig"
        "(char* path, size_t cap)\n{", 1)
    def absolutise(match):
        inc = match.group(1)
        if inc.startswith(("/", ".")):
            return f'#include "{(source_dir / inc).resolve()}"'
        return match.group(0)
    text = re.sub(r'#include\s+"([^"]+)"', absolutise, text)
    text = ("extern int ps3native_case_resolve(char* path, "
            "unsigned long cap);\n"
            "void ps3_vfs_ps3game_fallback(char* path, "
            "unsigned long cap);\n" + text)
    text += """
/* PS3Native: after upstream layout fallbacks, resolve casing. */
void ps3_vfs_ps3game_fallback(char* path, size_t cap)
{
    struct stat st;
    ps3_vfs_ps3game_fallback_orig(path, cap);
    if (path && *path && stat(path, &st) != 0)
        ps3native_case_resolve(path, cap);
}
"""
    return text


def _patched_sys_fs(tools_root: Path, lift_dir: Path) -> Path:
    src = tools_root / "runtime" / "syscalls" / "sys_fs.c"
    if not src.is_file():
        raise PipelineBlocked(
            f"ps3recomp runtime/syscalls/sys_fs.c missing under "
            f"{tools_root}; bundle the pinned ps3recomp checkout, "
            "then run Build again.")
    out = lift_dir / "ps3native_sys_fs.c"
    _write_if_changed(
        out, patched_sys_fs_text(
            src.read_text(encoding="utf-8", errors="replace"),
            src.parent))
    return out


def _absolutise_includes(text: str, source_dir: Path) -> str:
    def absolutise(match):
        inc = match.group(1)
        if inc.startswith(("/", ".")):
            return f'#include "{(source_dir / inc).resolve()}"'
        return match.group(0)
    return re.sub(r'#include\s+"([^"]+)"', absolutise, text)


def patched_lv2_register_text(original: str, source_dir: Path) -> str:
    """Mailbox FIFO fix (upstream Bakugan toolkit, MIT): the SPU
    inbound mailbox is 4-deep hardware FIFO.  The stock handler
    waited for the single slot to drain before every write, so a
    two-word MultiStream message (descriptor EA, then command
    0x39) was split across a worker job boundary; the worker then
    treated 0x39 as a descriptor EA (MFC GET ea=0x39 size=144,
    rejected) and never streamed.  Queue up to hardware depth,
    wait only when full, wake after publish."""
    start = "        if (spu_channel_has_data(&c->ch_in_mbox)) {"
    end = "        spu_channel_write(&c->ch_in_mbox, val);\n        spu_ch_wake(c);"
    if start not in original or end not in original:
        raise PipelineBlocked(
            "ps3recomp lv2_register.c changed shape (mailbox anchor "
            "missing); FIFO mailbox patch needs updating before "
            "building, refusing to build a guest whose MultiStream "
            "descriptor messages get split.")
    head, rest = original.split(start, 1)
    _old, tail = rest.split(end, 1)
    fifo = """        /* PS3Native: 4-deep hardware FIFO (see pipeline patch). */
        {
            int waited = 0;
            for (;;) {
                int queued = 0;
                SPU_CH_LOCK(&c->ch_in_mbox);
                if (c->ch_in_mbox.count < 4u) {
                    c->ch_in_mbox.q[(c->ch_in_mbox.head +
                                     c->ch_in_mbox.count) %
                                    SPU_CHANNEL_CAP] = val;
                    c->ch_in_mbox.value =
                        c->ch_in_mbox.q[c->ch_in_mbox.head];
                    c->ch_in_mbox.count++;
                    queued = 1;
                }
                SPU_CH_UNLOCK(&c->ch_in_mbox);
                if (queued) break;
                spu_ch_wake(c);
                if (waited >= 250) {
                    ctx->gpr[3] =
                        (uint64_t)(int64_t)(int32_t)CELL_EBUSY;
                    return (int64_t)(int32_t)CELL_EBUSY;
                }
#ifdef _WIN32
                Sleep(1);
#else
                { struct timespec ts = {0, 1000000};
                  nanosleep(&ts, 0); }
#endif
                waited++;
            }
        }
        spu_ch_wake(c);"""
    return _absolutise_includes(head + fifo + tail, source_dir)


def patched_spu_channels_text(original: str, source_dir: Path) -> str:
    """CPU spin fix (upstream Bakugan toolkit, MIT): the two
    MultiStream RCHCNT loops retry until a command arrives,
    pinning a core (226% CPU on device).  Park 2 ms when the
    inbox is empty at those PCs; other RCHCNT callers unchanged."""
    anchor = ("        return (uint32_t)ctx->rcv_evt_n + "
              "ctx->ch_in_mbox.count;           /* readable */")
    if anchor not in original:
        raise PipelineBlocked(
            "ps3recomp spu_channels.c changed shape (RCHCNT anchor "
            "missing); MultiStream park patch needs updating.")
    park = """        /* PS3Native: park MultiStream RCHCNT retry loops. */
        if (ctx->image_id == 1 && ctx->ch_in_mbox.count == 0 &&
            ctx->rcv_evt_n == 0 &&
            ((ctx->pc & 0x3FFFFu) == 0x1764u ||
             (ctx->pc & 0x3FFFFu) == 0x112E0u)) {
#ifndef _WIN32
            struct timespec ts = {0, 2000000};
            nanosleep(&ts, 0);
#endif
        }
""" + anchor
    return _absolutise_includes(original.replace(anchor, park, 1),
                                 source_dir)


# Runtime sources replaced by pipeline-patched copies (name -> fn).
PATCHED_RUNTIME = {
    "sys_fs.c": ("runtime/syscalls/sys_fs.c", None),  # special-cased
    "lv2_register.c": ("runtime/syscalls/lv2_register.c",
                       patched_lv2_register_text),
    "spu_channels.c": ("runtime/spu/spu_channels.c",
                       patched_spu_channels_text),
}


def _patched_runtime_sources(tools_root: Path, lift_dir: Path,
                             runtime_srcs: list[Path]) -> list[Path]:
    out = []
    for src in runtime_srcs:
        spec = PATCHED_RUNTIME.get(src.name)
        if spec is None:
            out.append(src)
            continue
        rel, fn = spec
        orig = tools_root / rel
        if fn is None:
            out.append(_patched_sys_fs(tools_root, lift_dir))
            continue
        if not orig.is_file():
            raise PipelineBlocked(
                f"ps3recomp {rel} missing under {tools_root}; "
                "bundle the pinned ps3recomp checkout, then Build.")
        patched = lift_dir / f"ps3native_{src.name}"
        _write_if_changed(patched, fn(
            orig.read_text(encoding="utf-8", errors="replace"),
            orig.parent))
        out.append(patched)
    return out


def _guest_sources(recompiled: Path, spu_dir: Path, lift_dir: Path,
                   title_id: str = "BLES00758") -> list[Path]:
    """All guest sources: PPU chunks + HLE NIDs + lifted SPU images
    (in spu_*/ subfolders!) + SPU workload registry + entry shim +
    halt stubs. Missing the SPU subfolder sources was a real bug:
    spu_workloads.c references spu_*_recomp_register symbols defined
    only there. Halt stubs come last (after the entry shim) so
    existing object indices/cache stay stable."""
    shim = lift_dir / "ps3native_entry.c"
    _write_if_changed(shim, entry_shim(title_id))
    halt = lift_dir / "ps3native_halt_stubs.cpp"
    _write_if_changed(halt, halt_stubs_text(recompiled))
    return (sorted(recompiled.glob("ppu_recomp_*.cpp"))
            + sorted(recompiled.glob("ppu_hle_nids.cpp"))
            + sorted(spu_dir.glob("spu_*/spu_recomp.c"))
            + sorted(spu_dir.glob("*.c"))
            + [shim, halt])


def build_game(iso: Path, profile_path: Path, work_dir: Path,
               out_root: Path, log=print,
               ps3recomp: Path | None = None,
               self_decryptor: Path | None = None,
               shell_ipa: Path | None = None,
               cancel_token=None) -> dict:
    """Run the full pipeline. Returns manifest dict. Raises
    PipelineBlocked with a user-actionable message when a tool/input
    is missing; completed stages are skipped on the next run."""
    def check_cancel() -> None:
        if cancel_token is not None:
            cancel_token.check()

    check_cancel()
    iso, profile_path = Path(iso), Path(profile_path)
    work_dir, out_root = Path(work_dir), Path(out_root)
    if not iso.is_file():
        raise PipelineBlocked(f"ISO not found: {iso}")
    profile = builder.load_profile(profile_path)
    title_id = profile["titleId"]

    # --- inspect -----------------------------------------------------
    log(f"[inspect] {iso.name}")
    info = builder.inspect_iso(iso)
    if not info["readyForProfileHashing"]:
        raise PipelineBlocked(
            "ISO does not look like a supported decrypted PS3 disc "
            f"(detectedTitleId={info['detectedTitleId']!r}). "
            "Bring your own decrypted dump of a supported title.")
    if info["detectedTitleId"] != title_id:
        raise PipelineBlocked(
            f"ISO title {info['detectedTitleId']} does not match profile "
            f"{title_id}; refusing to build with the wrong profile.")
    eboot_iso = info["files"].get("PS3_GAME/USRDIR/EBOOT.BIN", {})
    fingerprint = "|".join([
        str(iso.resolve()), str(info["isoSize"]),
        str(eboot_iso.get("sha256")), builder.sha256_file(profile_path)])
    state = _State(work_dir / title_id / ".ps3native-state.json", fingerprint)
    extracted = work_dir / title_id / "extracted"
    lift_dir = work_dir / title_id / "lift"
    output = out_root / title_id
    log(f"[inspect] {title_id}, {info['fileCount']} files in ISO")

    check_cancel()
    # --- extract -----------------------------------------------------
    stale = []
    if state.has("extract") and (extracted / "PS3_GAME").is_dir():
        # A truncated multi-extent file (old extractor kept only the
        # last ISO9660 extent of D00.ARC) must re-extract, not skip.
        for rel, size in builder.iso_file_sizes(iso).items():
            dest = extracted.joinpath(*Path(rel).parts)
            if not dest.is_file() or dest.stat().st_size != size:
                stale.append(rel)
    if state.has("extract") and (extracted / "PS3_GAME").is_dir() \
            and not stale:
        log("[extract] already done, skipping")
    else:
        if stale:
            log(f"[extract] re-extracting, {len(stale)} file(s) "
                f"missing/truncated (e.g. {stale[0]})")
        log("[extract] extracting ISO (your ISO is not modified)…")
        report = builder.extract_iso(iso, extracted)
        log(f"[extract] {report['fileCount']} files, "
            f"{report['totalBytes'] / 2**30:.2f} GiB")
        state.mark("extract", {"fileCount": report["fileCount"]})

    check_cancel()
    # --- verify profile hash ----------------------------------------
    results = builder.inspect_game(profile, extracted)
    bad = [r for r in results if not r["matches"]]
    if bad:
        detail = "; ".join(
            f"{r['path']} expected {r['expected_sha256'][:12]}… "
            f"got {(r['actual_sha256'] or 'missing')[:12]}…" for r in bad)
        raise PipelineBlocked(
            f"Executable hash mismatch for {title_id} ({detail}). "
            "Wrong region/revision dump; patches are never guessed "
            "across revisions.")
    log("[verify] profile executable hash(es) match")
    state.mark("verify", {"executables": [r["path"] for r in results]})

    check_cancel()
    # --- decrypt SELF -> EBOOT.elf -----------------------------------
    usrdir = extracted / "PS3_GAME" / "USRDIR"
    elf = usrdir / "EBOOT.elf"
    # ISO9660 names are uppercase; a decrypted ELF on disc extracts as
    # EBOOT.ELF on case-sensitive filesystems.
    if not elf.is_file() and (usrdir / "EBOOT.ELF").is_file():
        elf = usrdir / "EBOOT.ELF"
    if not _is_elf(elf):
        decryptor = find_self_decryptor(self_decryptor)
        node = shutil.which("node")
        if decryptor and node:
            log(f"[decrypt] running {decryptor.name} via node…")
            argv = [node, str(decryptor), str(usrdir / "EBOOT.BIN"),
                    str(elf)]
            if cancel_token is not None:
                proc = cancel_token.run(argv)
            else:
                proc = subprocess.run(argv, capture_output=True, text=True,
                                      creationflags=_NO_WINDOW)
            if proc.returncode != 0 or not elf.is_file():
                raise PipelineBlocked(
                    "SELF decryption failed:\n"
                    + (proc.stderr or proc.stdout)[-2000:])
        else:
            raise PipelineBlocked(
                "EBOOT.BIN is an encrypted SELF and no decryptor is "
                "available. Add the decryptor script as app/tools/self.mjs "
                "(with Node.js installed), or place a decrypted EBOOT.elf "
                f"next to EBOOT.BIN in {usrdir}, then run Build again — "
                "completed stages will be skipped.")
        if not _is_elf(elf):
            raise PipelineBlocked(f"Decryptor output is not an ELF: {elf}")
    log("[decrypt] EBOOT.elf ready")
    state.mark("decrypt", {"elfSha256": builder.sha256_file(elf)})

    check_cancel()
    # --- lift ---------------------------------------------------------
    recompiled = lift_dir / "recompiled"
    spu_dir = lift_dir / "spu"
    sources = _guest_sources(recompiled, spu_dir, lift_dir, title_id)
    # Generated entry/halt files always exist, so lift-done must key
    # on real lifted chunks, not source count.
    has_chunks = any(recompiled.glob("ppu_recomp_*.cpp"))
    if state.has("lift") and has_chunks:
        log(f"[lift] already done ({len(sources)} guest sources), skipping")
    else:
        tools_root = find_ps3recomp(ps3recomp)
        if tools_root is None:
            raise PipelineBlocked(
                "ps3recomp lift tools not found. Bundle the pinned "
                f"ps3recomp checkout (commit "
                f"{profile['engine'].get('ps3recompCommit', '?')}) as "
                "app/tools/ps3recomp, or set PS3NATIVE_PS3RECOMP to its "
                "path, then run Build again — completed stages will be "
                "skipped. Lifted guest code stays in your private work "
                "folder and is never uploaded.")
        log(f"[lift] lifting PPU/SPU with {tools_root} (this takes a while)…")
        builder.lift_game(tools_root, elf, title_id, lift_dir, log=log,
                          cancel_token=cancel_token)
        sources = _guest_sources(recompiled, spu_dir, lift_dir, title_id)
        if not any(recompiled.glob("ppu_recomp_*.cpp")):
            raise PipelineBlocked("Lift produced no guest sources; see lift logs.")
        state.mark("lift", {"sources": len(sources)})
        log(f"[lift] {len(sources)} guest source file(s)")

    check_cancel()
    # --- SPU audio/job overlays (runtime-streamed SPU code) ----------
    # Separate fingerprint: existing lifts gain overlays without a
    # full PPU/SPU relift; only overlay TUs + registry compile.
    overlay_fp = spu_overlays.overlay_fingerprint(
        elf, usrdir, find_ps3recomp(ps3recomp))
    if state.done.get("spu-overlays", {}).get("fingerprint") == overlay_fp \
            and (spu_dir / spu_overlays.REGISTRY_NAME).is_file():
        overlay_info = state.done["spu-overlays"]
        log("[lift:spu-overlays] already done, skipping")
    else:
        overlay_info = spu_overlays.lift_overlays(
            find_ps3recomp(ps3recomp), elf, usrdir, lift_dir,
            title_id, log=log, cancel_token=cancel_token)
        state.mark("spu-overlays",
                   {**overlay_info, "fingerprint": overlay_fp})
    sources = _guest_sources(recompiled, spu_dir, lift_dir, title_id) \
        + [s for s in spu_overlays.overlay_sources(lift_dir)
           if s.name != spu_overlays.REGISTRY_NAME]
    # --- compile guest (parallel, cached) ---------------------------
    output.mkdir(parents=True, exist_ok=True)
    guest = output / "guest.dylib"
    # Runtime linking (stage 1): ps3recomp runtime+libs+scaffold are
    # compiled INTO guest.dylib after the lifted sources, so dlopen
    # resolves vm_*/HLE/lv2/SPU instead of failing flat-namespace.
    # Appended after guest sources: object indices (and Banana's
    # cached lifted objects) stay stable.
    tools_root = find_ps3recomp(ps3recomp)
    if tools_root is None:
        raise PipelineBlocked(
            "ps3recomp runtime not found for guest linking. Bundle "
            "app/tools/ps3recomp or set PS3NATIVE_PS3RECOMP, then run "
            "Build again — completed stages will be skipped.")
    runtime_srcs = runtime_link.runtime_sources(tools_root)
    runtime_srcs = _patched_runtime_sources(
        tools_root, lift_dir, runtime_srcs)
    sdl_shim = APP_DIR / "stubs" / "sdl_shim.c"
    all_sources = sources + runtime_srcs + ([sdl_shim] if sdl_shim.is_file() else [])
    newest_src = max(s.stat().st_mtime for s in all_sources)
    src_fingerprint = "|".join(
        f"{s}:{s.stat().st_size}:{s.stat().st_mtime_ns}"
        for s in all_sources)
    # Generated halt stubs: same stub count = same size even if the
    # missing set changed, so cover content, not just name:size.
    for patched in runtime_srcs:
        if patched.name.startswith("ps3native_"):
            src_fingerprint += f"|{patched.name}:" + hashlib.sha256(
                patched.read_bytes()).hexdigest()
    halt = lift_dir / "ps3native_halt_stubs.cpp"
    if halt.is_file():
        src_fingerprint += "|halt:" + hashlib.sha256(
            halt.read_bytes()).hexdigest()
    registry = spu_dir / spu_overlays.REGISTRY_NAME
    if registry.is_file():
        src_fingerprint += "|overlays:" + hashlib.sha256(
            registry.read_bytes()).hexdigest()
    if state.has("compile") and guest.is_file() \
            and guest.stat().st_mtime >= newest_src \
            and state.done.get("compile", {}).get("sources") == src_fingerprint:
        log("[compile] guest.dylib up to date, skipping")
    else:
        include_dirs = runtime_link.runtime_include_dirs(tools_root)
        # recompiled/ holds ppu_recomp.h the scaffold includes.
        include_dirs = [recompiled] + include_dirs
        defines = [f"-D{d}" for d in runtime_link.RUNTIME_DEFINES]
        source_flags = {src: defines for src in runtime_srcs}
        # SPU lifted TUs + dispatch: musttail indirect-branch path.
        for src in sources:
            if "spu" in src.parts or src.name == "spu_workloads.c":
                source_flags[src] = ["-DSPU_USE_DISPATCH_MT"]
        log(f"[compile] {len(all_sources)} source(s) "
            f"({len(sources)} guest + {len(runtime_srcs)} runtime), "
            "parallel -O1…")
        guest_build.compile_guest(all_sources, guest,
                                  include_dirs=include_dirs,
                                  source_flags=source_flags, log=log,
                                  cancel_token=cancel_token)
        state.mark("compile", {"guestBytes": guest.stat().st_size,
                               "sources": src_fingerprint})

    check_cancel()
    # --- package -------------------------------------------------------
    data_dir = output / "data"
    _copy_tree_resumable(extracted / "PS3_GAME", data_dir / "PS3_GAME",
                         log, cancel_token=cancel_token)
    (data_dir / "dev_hdd0").mkdir(parents=True, exist_ok=True)
    (data_dir / "savedata").mkdir(parents=True, exist_ok=True)
    # One Build = IPA + data: insert the guest into the prebuilt shell
    # bundled with the app. Missing/broken shell must not waste the
    # compile: warn clearly, keep guest+data, drop any stale IPA from
    # an earlier run so an old guest is never installed by mistake.
    sfo_path = extracted / "PS3_GAME" / "PARAM.SFO"
    sfo_fields = (parse_param_sfo(sfo_path.read_bytes())
                  if sfo_path.is_file() else {})
    game_title = game_display_title(sfo_fields, title_id)
    icon_path = extracted / "PS3_GAME" / "ICON0.PNG"
    game_icon = icon_path.read_bytes() if icon_path.is_file() else None
    ipa_final = output / ipa_filename(game_title, title_id)
    ipa_name: str | None = None
    ipa_error: str | None = None
    shell = find_shell_ipa(shell_ipa)
    if shell is None:
        ipa_error = "shell IPA missing"
        log("[package] WARNING: prebuilt shell not found at "
            f"app/shell/{SHELL_IPA_NAME} — outputting guest.dylib + "
            "data only, no IPA. Add the shell there and Build again; "
            "compile is cached, only packaging re-runs.")
    else:
        try:
            _package_ipa(shell, guest, output, title_id, log,
                         cancel_token=cancel_token, game_title=game_title, icon_png=game_icon)
            ipa_name = ipa_final.name
        except BuildCancelled:
            raise  # cancel is not a packaging failure; never swallow it
        except (OSError, ValueError, zipfile.BadZipFile,
                zipfile.LargeZipFile) as exc:
            ipa_error = f"shell IPA unusable: {exc}"
            log(f"[package] WARNING: could not package IPA from "
                f"{shell}: {exc} — guest.dylib + data are complete; "
                "replace the shell and Build again (compile cached).")
    for stale in output.glob("*.ipa"):
        if stale.name != ipa_name:
            stale.unlink()
            log(f"[package] removed stale IPA {stale.name}")
    manifest = {
        "builder": "PS3Native desktop app pipeline",
        "titleId": title_id,
        "gameTitle": game_title,
        "region": profile["region"],
        "appVersion": profile["appVersion"],
        "profileStatus": profile["status"],
        "executables": results,
        "ipa": ipa_name,
        "ipaBytes": ipa_final.stat().st_size if ipa_name else None,
        "ipaSha256": builder.sha256_file(ipa_final) if ipa_name else None,
        "guestDylib": "guest.dylib",
        "guestBytes": guest.stat().st_size,
        "guestSha256": builder.sha256_file(guest),
        "spuOverlays": {"modules": overlay_info.get("modules", 0),
                        "source": overlay_info.get("source", "none")},
        "data": "data/",
        "signing": "external app (Impactor/Sideloadly/AltStore/ESign); "
                   "PS3Native never signs",
        "stagesDone": sorted(set(state.done) | {"package"}),
    }
    if ipa_error:
        manifest["ipaError"] = ipa_error
    (output / "build-manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (output / "INSTALL.txt").write_text(
        _install_text(title_id, ipa_name), encoding="utf-8")
    state.mark("package", {"output": str(output), "ipa": ipa_name})
    log(f"[package] done: {output}"
        + (f" ({ipa_name} + data/)" if ipa_name else " (guest + data/)"))
    return manifest
