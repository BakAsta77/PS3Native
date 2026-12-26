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


def _explicit_candidate(explicit, env_name, what):
    """Explicit/env path: honoured exactly or an error.

    Silently falling back to a bundled copy when the user pointed at
    a specific (wrong/incomplete) tree builds with a different
    revision than they asked for.
    """
    if explicit:
        return Path(explicit), f"explicit {what} path"
    if os.environ.get(env_name):
        return Path(os.environ[env_name]), f"${env_name}"
    return None, None


def find_ps3recomp(explicit: Path | None = None) -> Path | None:
    """Locate a ps3recomp checkout (bundled tools/ or env override)."""
    cand, origin = _explicit_candidate(
        explicit, "PS3NATIVE_PS3RECOMP", "ps3recomp")
    if cand is not None:
        missing = [n for n in LIFT_TOOLS
                   if not (cand / "tools" / n).is_file()]
        if missing:
            raise PipelineBlocked(
                f"{origin} {cand} is not a ps3recomp checkout "
                f"(missing tools/{', tools/'.join(missing)}); fix the "
                "path or unset it to use the bundled checkout")
        return cand
    for cand in (APP_DIR / "tools" / "ps3recomp",
                 ROOT / "tools" / "ps3recomp",
                 ROOT.parent / "upstream" / "ps3recomp"):
        if all((cand / "tools" / name).is_file() for name in LIFT_TOOLS):
            return cand
    return None


def find_self_decryptor(explicit: Path | None = None) -> Path | None:
    """Locate a SELF decryptor script (docs/self.mjs style, run by node)."""
    cand, origin = _explicit_candidate(
        explicit, "PS3NATIVE_SELF_DECRYPTOR", "SELF decryptor")
    if cand is not None:
        if not cand.is_file():
            raise PipelineBlocked(
                f"{origin} {cand} does not exist; fix the path or "
                "unset it to use the bundled decryptor")
        return cand
    for cand in (APP_DIR / "tools" / "self.mjs",
                 ROOT / "tools" / "self.mjs",
                 ROOT.parent / "upstream" / "bakugan-ios" / "docs" / "self.mjs"):
        if cand.is_file():
            return cand
    return None


SHELL_IPA_NAME = "PS3Native-shell.ipa"


def find_shell_ipa(explicit: Path | None = None) -> Path | None:
    """Locate the prebuilt unsigned shell IPA bundled with the app.

    Returns None only when no shell was specified and none is
    bundled (package stage then outputs guest+data with a warning).
    An explicit/env shell path that does not exist is an error, not
    a silent fallback to a different shell.
    """
    cand, origin = _explicit_candidate(
        explicit, "PS3NATIVE_SHELL_IPA", "shell IPA")
    if cand is not None:
        if not cand.is_file():
            raise PipelineBlocked(
                f"{origin} {cand} does not exist; fix the path or "
                "unset it to use the bundled shell")
        return cand
    cand = APP_DIR / "shell" / SHELL_IPA_NAME
    return cand if cand.is_file() else None


def parse_param_sfo(data: bytes) -> dict:
    """String fields from PARAM.SFO (PSF), bounds-checked.

    Key/value slices are bounded by the key/data tables (a crafted
    SFO previously read past both), duplicate keys keep the first
    value, and non-ASCII keys are dropped instead of mangled.
    """
    if len(data) < 20 or data[:4] != b"\x00PSF":
        return {}
    key_table, data_table, count = struct.unpack_from("<III", data, 8)
    if count > 512 or key_table > data_table or data_table > len(data) \
            or 20 + count * 16 > key_table:
        return {}
    fields = {}
    for i in range(count):
        entry = 20 + i * 16
        key_off, fmt, length, max_len, data_off = struct.unpack_from(
            "<HHIII", data, entry)
        if fmt not in (0x0200, 0x0204) or length > max_len:
            continue
        k = key_table + key_off
        if k >= data_table:
            continue
        end = data.find(b"\x00", k, data_table)
        if end < 0 or end == k or end - k > 64:
            continue
        try:
            key = data[k:end].decode("ascii")
        except UnicodeDecodeError:
            continue
        start = data_table + data_off
        if start > len(data) or length > len(data) - start:
            continue
        value = data[start:start + length].split(b"\x00")[0]
        if key and value and key not in fields:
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
    if not guest.is_file() or guest.stat().st_size == 0:
        raise ValueError(f"guest.dylib missing/empty: {guest}")
    output.mkdir(parents=True, exist_ok=True)
    display = game_title or title_id
    final = output / ipa_filename(display, title_id)
    tmp = output / f".{final.name}.{os.getpid()}.tmp"
    tmp.unlink(missing_ok=True)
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
        if "/" in app or "\\" in app or app in (".app", "..app"):
            raise ValueError(f"unsafe app bundle name in shell IPA: {app!r}")
        guest_entry = f"Payload/{app}/guest.dylib"
        plist_entry = f"Payload/{app}/Info.plist"
        icon_entries = {f"Payload/{app}/{name}": data
                        for name, data in icons.items()}
        written_icons = set()
        prefix = f"Payload/{app}/"
        guest_written = False
        plist_seen = False
        executable_name = None
        entry_modes = {}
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
                            or "\\" in name or ":" in parts[0] \
                            or any(ord(ch) < 0x20 or ord(ch) == 0x7F
                                   for ch in name) \
                            or (info.create_system == 3
                                and (info.external_attr >> 16) & 0o170000
                                == 0o120000):
                        raise ValueError(
                            f"unsafe/symlink entry in shell IPA: {name!r}")
                    if info.compress_type not in (
                            zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                        raise ValueError(
                            f"unsupported compression in shell IPA: "
                            f"{name!r} ({info.compress_type})")
                    entry_modes[name] = (info.external_attr >> 16) & 0o7777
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
                        try:
                            info_plist = plistlib.loads(zin.read(info))
                        except Exception as exc:
                            raise ValueError(
                                f"shell Info.plist unparseable: {exc}"
                            ) from exc
                        if not isinstance(info_plist, dict):
                            raise ValueError("shell Info.plist not a dict")
                        plist_seen = True
                        executable_name = info_plist.get(
                            "CFBundleExecutable")
                        if not isinstance(executable_name, str) \
                                or not executable_name \
                                or "/" in executable_name \
                                or "\\" in executable_name \
                                or executable_name in (".", "..",
                                                       "guest.dylib"):
                            raise ValueError(
                                "shell Info.plist CFBundleExecutable "
                                f"missing/unsafe: {executable_name!r}")
                        info_plist["CFBundleDisplayName"] = display
                        info_plist["CFBundleName"] = display
                        # Per-title bundle ID: two ported games must
                        # install side by side, not overwrite each
                        # other's container/saves.
                        info_plist["CFBundleIdentifier"] = \
                            f"com.banana.ps3native.{title_id.lower()}"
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
    try:
        with zipfile.ZipFile(tmp) as zcheck:
            names = set(zcheck.namelist())
            if guest_entry not in names or plist_entry not in names \
                    or not plist_seen:
                raise ValueError("packaged IPA missing guest/plist entry")
            exe_entry = f"Payload/{app}/{executable_name}"
            if exe_entry not in names:
                raise ValueError(
                    f"shell CFBundleExecutable {executable_name!r} "
                    "not present in IPA; app would not launch")
            if not entry_modes.get(exe_entry, 0) & 0o111:
                raise ValueError(
                    f"shell executable {executable_name!r} lacks "
                    "executable permission in IPA")
            if icons and not all(n in names for n in icon_entries):
                raise ValueError("packaged IPA missing icon entries")
            bad = zcheck.testzip()
            if bad is not None:
                raise ValueError(f"packaged IPA corrupt entry: {bad}")
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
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
    """JSON stage markers keyed by input fingerprint, for resume.

    On fingerprint change the previous done-map is kept as
    `previous` so stale-artifact checks (ELF from an older revision)
    can still see what the last build recorded.
    """

    def __init__(self, path: Path, fingerprint: str):
        self.path = path
        self.fingerprint = fingerprint
        self.done: dict[str, dict] = {}
        self.previous: dict[str, dict] = {}
        if path.is_file() and not path.is_symlink():
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(saved, dict) \
                        and isinstance(saved.get("done"), dict):
                    done = {k: v for k, v in saved["done"].items()
                            if isinstance(k, str) and isinstance(v, dict)}
                    if saved.get("fingerprint") == fingerprint:
                        self.done = done
                    else:
                        self.previous = done
            except (ValueError, OSError):
                self.done = {}  # corrupt state: redo stages, never crash

    def has(self, stage: str) -> bool:
        return stage in self.done

    def mark(self, stage: str, info: dict) -> None:
        self.done[stage] = {**info, "at": int(time.time())}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(
            {"fingerprint": self.fingerprint, "done": self.done}, indent=2),
            encoding="utf-8")
        tmp.replace(self.path)  # atomic: a crash mid-write keeps old state


def _copy_tree_resumable(src: Path, dst: Path, log,
                         cancel_token=None) -> int:
    """Copy src->dst, hash-verified skip, prune stale, symlink-safe.

    Same-size+same-mtime skip let a stale/corrupt data file survive
    a revision change; skip now requires SHA-256 equality.  Files in
    dst that no longer exist in src are pruned (a removed game file
    must not ship), empty directories are mirrored, symlinks are
    never followed on either side (a planted link must not redirect
    a copy outside dst, and a source link must not pull host files
    into the data folder).  Writes are temp+rename.
    Returns files copied.
    """
    src, dst = Path(src), Path(dst)
    if src.is_symlink() or not src.is_dir():
        raise ValueError(f"data source is not a real directory: {src}")
    dst.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink():
        raise ValueError(f"data destination is a symlink: {dst}")
    copied = pruned = 0
    wanted_files: set[Path] = set()
    wanted_dirs: set[Path] = set()
    for path in sorted(src.rglob("*")):
        if cancel_token is not None:
            cancel_token.check()
        rel = path.relative_to(src)
        if path.is_symlink():
            log(f"[package] WARNING skipping symlink in data: {rel}")
            continue
        target = dst / rel
        # No symlinked ancestor in dst may redirect the write.
        cur = dst
        for part in rel.parts[:-1]:
            cur = cur / part
            if cur.is_symlink():
                cur.unlink()
        if path.is_dir():
            wanted_dirs.add(rel)
            if target.is_symlink() or (target.exists()
                                       and not target.is_dir()):
                target.unlink()
            target.mkdir(parents=True, exist_ok=True)
            continue
        if not path.is_file():
            continue
        wanted_files.add(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink():
            target.unlink()
        if target.is_dir():
            shutil.rmtree(target)
        if target.is_file() \
                and target.stat().st_size == path.stat().st_size \
                and builder.sha256_file(target) == builder.sha256_file(path):
            continue
        tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        try:
            shutil.copy2(path, tmp)
            tmp.replace(target)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        copied += 1
    # Prune stale dst entries (deepest first).
    for path in sorted(dst.rglob("*"), reverse=True):
        if cancel_token is not None:
            cancel_token.check()
        rel = path.relative_to(dst)
        if path.is_symlink() or path.is_file():
            if rel not in wanted_files:
                path.unlink()
                pruned += 1
        elif path.is_dir() and rel not in wanted_dirs:
            try:
                path.rmdir()  # only when empty after file pruning
                pruned += 1
            except OSError:
                pass
    log(f"[package] data: {copied} file(s) copied, "
        f"{pruned} stale pruned, rest hash-verified present")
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
        /* Dedupe: three triggers (tick flip-pending, post-loop
         * flip-pending, flip-count change) used to present up to
         * 3x per iteration for one guest flip.  Collect triggers,
         * present once. */
        int want_present = 0;
        while ((int64_t)(now - next_tick) >= 0 && fired < 240) {
            cellGcmTickVBlank();
            cellGcmTickFlip();
            if (cellGcm_take_flip_pending()) want_present = 1;
            cellGcm_rsx_process_fifo();
            next_tick += 16; /* ~60Hz, boot_main cadence */
            fired++;
        }
        if (fired >= 240) next_tick = now;
        if (cellGcm_take_flip_pending()) want_present = 1;
        cellGcm_rsx_process_fifo();
        /* PrepareFlip titles never set flip_pending (upstream
         * template fallback): present on flip-count change. */
        unsigned flip_count = cellGcm_flip_request_count();
        if (flip_count != last_flip_count) {
            if (flip_count) want_present = 1;
            last_flip_count = flip_count;
        }
        if (want_present) {
            s_frames++;
            ps3native_present_frame();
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
    /* Present dims follow the settings resolution (RSX_W/RSX_H set
     * by ps3n_apply_settings); hardcoding 1280x720 silently
     * downscaled every non-720p setting.  Clamp to sane bounds. */
    {
        int pw = 1280, ph = 720;
        const char *ew = getenv("RSX_W"), *eh = getenv("RSX_H");
        if (ew && *ew) pw = atoi(ew);
        if (eh && *eh) ph = atoi(eh);
        if (pw < 320) pw = 320; if (pw > 3840) pw = 3840;
        if (ph < 180) ph = 180; if (ph > 2160) ph = 2160;
        if (ps3native_present_init((uint32_t)pw, (uint32_t)ph) == 0)
            printf("[ps3native] present backend up: %dx%d BGRA "
                   "(shell blit)\n", pw, ph);
        else
            ps3n_log("present backend init FAILED (headless boot)");
        fflush(stdout);
    }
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


_FUNC_DECL = re.compile(
    r"(?:extern\s+\"C\"\s+)?void\s+(func_[0-9A-Fa-f]{8})\s*\(")
_FUNC_DEF = re.compile(
    r"(?:extern\s+\"C\"\s+)?void\s+(func_[0-9A-Fa-f]{8})\s*\("
    r"[^;{}]*\)\s*(?:const\s*)?\{")
_COMMENT_OR_STRING = re.compile(
    r"/\*.*?\*/|//[^\n]*|\"(?:\\.|[^\"\\])*\""
    r"|'(?:\\.|[^'\\])*'", re.S)


def _strip_comments_strings(text: str) -> str:
    """Blank comments/strings (keeping newlines) so mentions inside
    them neither declare nor define a lifted function."""
    def blank(m):
        return "".join("\n" if ch == "\n" else " " for ch in m.group(0))
    return _COMMENT_OR_STRING.sub(blank, text)


def _scan_funcs(path: Path, pattern) -> set[str]:
    """Streamed regex scan (chunks can be tens of MB; never load a
    whole 662 MB lift into memory).  Overlap keeps matches that
    straddle a chunk boundary."""
    found: set[str] = set()
    tail = ""
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            text = tail + chunk
            found |= set(pattern.findall(_strip_comments_strings(text)))
            tail = text[-4096:]
    return found


def halt_stubs_text(recompiled: Path) -> str:
    """Trap stubs for lifted functions declared but never defined.

    Declaration scan requires the ``void func_...`` form and strips
    comments/strings first: a bare scan also matches comment
    mentions (ppu_recomp.h cites another title's func) and would
    stub functions this title never declared; a definition scan
    that counted a *call* or comment as a definition would leave a
    real missing symbol to kill dlopen on device.
    """
    recompiled = Path(recompiled)
    declared: set[str] = set()
    for header in sorted(recompiled.glob("ppu_recomp*.h")):
        if header.is_file() and not header.is_symlink():
            declared |= _scan_funcs(header, _FUNC_DECL)
    defined: set[str] = set()
    for pattern in ("ppu_recomp_*.cpp", "ppu_recomp_*.cc",
                    "ppu_recomp_*.c", "ppu_hle_nids.cpp"):
        for chunk in sorted(recompiled.glob(pattern)):
            if chunk.is_file() and not chunk.is_symlink():
                defined |= _scan_funcs(chunk, _FUNC_DEF)
    # A definition in the header itself is not missing.
    for header in sorted(recompiled.glob("ppu_recomp*.h")):
        if header.is_file() and not header.is_symlink():
            defined |= _scan_funcs(header, _FUNC_DEF)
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
    """Write only on content change: mtime-stable for object cache.
    Atomic temp+rename; a symlinked target is replaced, not followed."""
    path = Path(path)
    if path.is_file() and not path.is_symlink():
        try:
            if path.read_text(encoding="utf-8", errors="replace") == text:
                return
        except OSError:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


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
    if original.count(anchor) != 1:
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
    # Every anchor exactly once: a missing ack site silently left
    # syscall acks queued behind PPU words, and a duplicated anchor
    # would patch the wrong (or both) sites.
    acks = ("if (code == 128) spu_channel_write(&spu->ch_in_mbox, result);",
            "if (code < 64) spu_channel_write(&spu->ch_in_mbox, result);")
    if original.count(start) != 1 or original.count(end) != 1 \
            or original.index(start) > original.index(end) \
            or any(original.count(a) != 1 for a in acks) \
            or "spu_channel" not in original \
            or "ch_in_mbox" not in original:
        raise PipelineBlocked(
            "ps3recomp lv2_register.c changed shape (mailbox/ack "
            "anchor missing or duplicated); FIFO mailbox patch needs "
            "updating before building, refusing to build a guest "
            "whose MultiStream descriptor messages get split.")
    head, rest = original.split(start, 1)
    _old, tail = rest.split(end, 1)
    fifo = """        /* PS3Native: hardware-depth FIFO (see pipeline patch).
         * Reserve+publish atomically via try_write so concurrent
         * PPU writers cannot both claim the final slot; wait only
         * when all SPU_IN_MBOX_HW_DEPTH slots are full. */
        {
            int waited = 0;
            while (!ps3native_spu_channel_try_write(
                       &c->ch_in_mbox, val, SPU_IN_MBOX_HW_DEPTH)) {
                spu_ch_wake(c);
                if (waited >= 250) {
                    static int _n = 0;
                    if (PS3_LOG_FIRST(_n, 8))
                        fprintf(stderr, "[SPU] write_spu_mb tid=0x%X "
                                "val=0x%08X -> BUSY after %d ms "
                                "(mailbox still full)\\n",
                                tid, val, waited);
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
            if (waited) {
                static int _n = 0;
                if (PS3_LOG_FIRST(_n, 8))
                    fprintf(stderr, "[SPU] write_spu_mb tid=0x%X: "
                            "waited %d ms for the mailbox to drain\\n",
                            tid, waited);
            }
        }
        { static int _n = 0;
          if (PS3_LOG_FIRST(_n, 32))
              fprintf(stderr, "[SPU] write_spu_mb tid=0x%X "
                      "val=0x%08X -> live worker\\n", tid, val); }
        spu_ch_wake(c);"""
    text = head + fifo + tail
    # Synchronous SPU-thread syscall acks must jump ahead of queued
    # PPU mailbox words (upstream toolkit push_front), else a
    # MultiStream descriptor queued in between is consumed as ack.
    text = text.replace(
        "if (code == 128) spu_channel_write(&spu->ch_in_mbox, result);",
        "if (code == 128) ps3native_spu_channel_push_front("
        "&spu->ch_in_mbox, result);")
    text = text.replace(
        "if (code < 64) spu_channel_write(&spu->ch_in_mbox, result);",
        "if (code < 64) ps3native_spu_channel_push_front("
        "&spu->ch_in_mbox, result);")
    helpers = """
/* PS3Native mailbox helpers (upstream Bakugan toolkit, MIT):
 * capacity-checked publish + prepend for syscall acks.  Prefixed
 * names: the pinned spu_context.h has neither helper yet, and a
 * future upstream addition must not duplicate-symbol. */
static inline int ps3native_spu_channel_try_write(
    spu_channel* ch, uint32_t val, uint32_t capacity)
{
    if (capacity > SPU_CHANNEL_CAP) capacity = SPU_CHANNEL_CAP;
    SPU_CH_LOCK(ch);
    if (ch->count >= capacity) {
        SPU_CH_UNLOCK(ch);
        return 0;
    }
    ch->q[(ch->head + ch->count) % SPU_CHANNEL_CAP] = val;
    ch->value = ch->q[ch->head];
    ch->count++;
    SPU_CH_UNLOCK(ch);
    return 1;
}
static inline int ps3native_spu_channel_push_front(
    spu_channel* ch, uint32_t val)
{
    SPU_CH_LOCK(ch);
    if (ch->count >= SPU_CHANNEL_CAP) {
        SPU_CH_UNLOCK(ch);
        return 0;
    }
    ch->head = (ch->head + SPU_CHANNEL_CAP - 1u) % SPU_CHANNEL_CAP;
    ch->q[ch->head] = val;
    ch->value = val;
    ch->count++;
    SPU_CH_UNLOCK(ch);
    return 1;
}
"""
    anchor = '#include "ps3emu/log_first.h"'
    if text.count(anchor) == 1:
        text = text.replace(anchor, anchor + "\n" + helpers, 1)
    else:
        # Helpers use spu_channel/SPU_CH_LOCK: they must land after
        # the includes, never at the top of the file.
        includes = list(re.finditer(r"^#include[^\n]*\n", text, re.M))
        if not includes:
            raise PipelineBlocked(
                "ps3recomp lv2_register.c has no #include block; "
                "mailbox helper insertion point unknown")
        at = includes[-1].end()
        text = text[:at] + helpers + text[at:]
    return _absolutise_includes(text, source_dir)


def patched_spu_channels_text(original: str, source_dir: Path) -> str:
    """CPU spin fix (upstream Bakugan toolkit, MIT): the two
    MultiStream RCHCNT loops retry until a command arrives,
    pinning a core (226% CPU on device).  Park 2 ms when the
    inbox is empty at those PCs; other RCHCNT callers unchanged."""
    anchor = ("        return (uint32_t)ctx->rcv_evt_n + "
              "ctx->ch_in_mbox.count;           /* readable */")
    if original.count(anchor) != 1:
        raise PipelineBlocked(
            "ps3recomp spu_channels.c changed shape (RCHCNT anchor "
            "missing/duplicated); MultiStream park patch needs updating.")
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
    srcs = (sorted(recompiled.glob("ppu_recomp_*.cpp"))
            + sorted(recompiled.glob("ppu_hle_nids.cpp"))
            + sorted(spu_dir.glob("spu_*/spu_recomp.c"))
            + sorted(spu_dir.glob("*.c")))
    linked = [str(s) for s in srcs if s.is_symlink()]
    if linked:
        raise PipelineBlocked(
            f"lifted source(s) are symlinks, refusing to compile "
            f"outside the lift dir: {linked}")
    return srcs + [shim, halt]


def _source_flags(sources, runtime_srcs) -> dict:
    """Per-source defines: runtime defines for runtime TUs, SPU
    musttail define for every lifted SPU TU incl. overlays."""
    defines = [f"-D{d}" for d in runtime_link.RUNTIME_DEFINES]
    spu_defines = [f"-D{d}" for d in runtime_link.SPU_RUNTIME_DEFINES]
    flags = {src: defines for src in runtime_srcs}
    for src in sources:
        if "spu" in src.parts or "spu-overlays" in src.parts \
                or src.name in ("spu_workloads.c",
                                spu_overlays.REGISTRY_NAME):
            flags[src] = spu_defines
    return flags


def _remove_stale_ipas(output: Path, log) -> None:
    """Remove every IPA in output (any case), files/symlinks only."""
    if not output.is_dir():
        return
    for stale in sorted(output.iterdir()):
        if stale.suffix.lower() == ".ipa" \
                and (stale.is_file() or stale.is_symlink()):
            stale.unlink()
            log(f"[package] removed stale IPA {stale.name}")



def _tools_fingerprint(tools_root: Path | None) -> str:
    """Content fingerprint of lift tools (revision identity when the
    checkout carries no commit metadata)."""
    if tools_root is None:
        return "none"
    h = hashlib.sha256()
    commit = builder.ps3recomp_commit(tools_root)
    h.update(f"commit:{commit}\0".encode())
    for name in LIFT_TOOLS:
        path = tools_root / "tools" / name
        h.update(name.encode() + b"\0")
        h.update((builder.sha256_file(path) if path.is_file()
                  else "missing").encode() + b"\0")
    return h.hexdigest()


def build_game(iso: Path, profile_path: Path, work_dir: Path,
               out_root: Path, log=print,
               ps3recomp: Path | None = None,
               self_decryptor: Path | None = None,
               shell_ipa: Path | None = None,
               cancel_token=None) -> dict:
    """Run the full pipeline. Returns manifest dict. Raises
    PipelineBlocked with a user-actionable message when a tool/input
    is missing; completed stages are skipped on the next run only
    when their recorded inputs (ELF/tools/source contents) still
    match -- a revision change never reuses stale lift/compile."""
    def check_cancel() -> None:
        if cancel_token is not None:
            cancel_token.check()

    check_cancel()
    iso, profile_path = Path(iso), Path(profile_path)
    work_dir, out_root = Path(work_dir), Path(out_root)
    if not iso.is_file():
        raise PipelineBlocked(f"ISO not found: {iso}")
    try:
        profile = builder.load_profile(profile_path)
    except (ValueError, OSError) as exc:
        raise PipelineBlocked(str(exc)) from exc
    title_id = profile["titleId"]
    expected_commit = profile.get("engine", {}).get("ps3recompCommit")

    # --- inspect -----------------------------------------------------
    log(f"[inspect] {iso.name}")
    try:
        info = builder.inspect_iso(iso)
    except (OSError, ValueError) as exc:
        raise PipelineBlocked(f"ISO inspection failed: {exc}") from exc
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
    eboot_sha = eboot_iso.get("sha256")
    fingerprint = "|".join([
        str(iso.resolve()), str(info["isoSize"]), str(eboot_sha),
        str(info["files"].get("PS3_GAME/PARAM.SFO", {}).get("sha256")),
        builder.sha256_file(profile_path)])
    state = _State(work_dir / title_id / ".ps3native-state.json", fingerprint)
    extracted = work_dir / title_id / "extracted"
    lift_dir = work_dir / title_id / "lift"
    output = out_root / title_id
    log(f"[inspect] {title_id}, {info['fileCount']} files in ISO")

    check_cancel()
    # --- extract (hash-verified; same-size stale never skips) -------
    # extract_iso itself SHA-verifies every same-size file against
    # the ISO entry, so always running it is the verification; the
    # old size-only pre-check let a same-size stale file through.
    iso_hashes = builder.iso_file_hashes(iso)
    stale = []
    if extracted.is_dir():
        for rel, sha in iso_hashes.items():
            dest = extracted.joinpath(*Path(rel).parts)
            if dest.is_symlink() or not dest.is_file() \
                    or builder.sha256_file(dest) != sha:
                stale.append(rel)
        # Prune extracted files the ISO no longer contains (except a
        # generated/manually placed decrypted ELF, handled below).
        keep = {Path(rel) for rel in iso_hashes}
        keep_dirs = {Path(rel) for rel in builder.iso_directories(iso)}
        keep |= {Path("PS3_GAME/USRDIR/EBOOT.elf"),
                 Path("PS3_GAME/USRDIR/EBOOT.ELF")}
        for path in sorted(extracted.rglob("*"), reverse=True):
            rel = path.relative_to(extracted)
            if path.is_symlink() or path.is_file():
                if rel not in keep:
                    path.unlink()
            elif path.is_dir() and rel not in keep_dirs:
                try:
                    path.rmdir()
                except OSError:
                    pass
    if state.has("extract") and not stale \
            and (extracted / "PS3_GAME").is_dir():
        log("[extract] already done (hash-verified), skipping")
    else:
        if stale:
            log(f"[extract] re-extracting, {len(stale)} file(s) "
                f"missing/stale (e.g. {stale[0]})")
        log("[extract] extracting ISO (your ISO is not modified)…")
        report = builder.extract_iso(iso, extracted)
        log(f"[extract] {report['fileCount']} files, "
            f"{report['totalBytes'] / 2**30:.2f} GiB")
        state.mark("extract", {"fileCount": report["fileCount"],
                               "ebootSha256": eboot_sha})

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
    if not elf.is_file() and (usrdir / "EBOOT.ELF").is_file():
        elf = usrdir / "EBOOT.ELF"
    elf_in_iso = ("PS3_GAME/USRDIR/EBOOT.elf" in iso_hashes
                  or "PS3_GAME/USRDIR/EBOOT.ELF" in iso_hashes)
    if elf.is_symlink():
        elf.unlink()
    if _is_elf(elf):
        elf_sha = builder.sha256_file(elf)
        recorded = state.done.get("decrypt", {})
        previous = state.previous.get("decrypt", {})
        stale_elf = False
        if elf_in_iso:
            want = iso_hashes.get("PS3_GAME/USRDIR/EBOOT.elf") \
                or iso_hashes.get("PS3_GAME/USRDIR/EBOOT.ELF")
            stale_elf = elf_sha != want
        elif recorded.get("elfSha256") \
                and recorded.get("ebootSha256") == eboot_sha:
            stale_elf = elf_sha != recorded["elfSha256"]
        elif previous.get("elfSha256") == elf_sha \
                and previous.get("ebootSha256") not in (None, eboot_sha):
            # Same ELF the last (different-revision) build recorded:
            # it decrypts the old EBOOT.BIN, not this one.
            stale_elf = True
        if stale_elf:
            log("[decrypt] EBOOT.elf is stale for this EBOOT.BIN "
                "revision; re-decrypting from verified EBOOT.BIN")
            elf.unlink()
    if not _is_elf(elf):
        if elf.exists() and not elf_in_iso:
            elf.unlink()  # partial decrypt output, never lift it
        decryptor = find_self_decryptor(self_decryptor)
        node = shutil.which("node")
        if decryptor and node:
            log(f"[decrypt] running {decryptor.name} via node…")
            tmp_elf = usrdir / f".EBOOT.elf.{os.getpid()}.tmp"
            argv = [node, str(decryptor), str(usrdir / "EBOOT.BIN"),
                    str(tmp_elf)]
            try:
                if cancel_token is not None:
                    proc = cancel_token.run(argv)
                else:
                    proc = subprocess.run(
                        argv, capture_output=True, text=True,
                        encoding="utf-8", errors="replace",
                        creationflags=_NO_WINDOW)
                if proc.returncode != 0 or not _is_elf(tmp_elf):
                    raise PipelineBlocked(
                        "SELF decryption failed:\n"
                        + (proc.stderr or proc.stdout or "")[-2000:])
                tmp_elf.replace(elf)
            except BaseException:
                tmp_elf.unlink(missing_ok=True)
                raise
        else:
            raise PipelineBlocked(
                "EBOOT.BIN is an encrypted SELF and no decryptor is "
                "available. Add the decryptor script as app/tools/self.mjs "
                "(with Node.js installed), or place a decrypted EBOOT.elf "
                f"next to EBOOT.BIN in {usrdir}, then run Build again — "
                "completed stages will be skipped.")
    log("[decrypt] EBOOT.elf ready")
    elf_sha = builder.sha256_file(elf)
    state.mark("decrypt", {"elfSha256": elf_sha,
                           "ebootSha256": eboot_sha})

    check_cancel()
    # --- ps3recomp revision ------------------------------------------
    tools_root = find_ps3recomp(ps3recomp)
    tools_fp = _tools_fingerprint(tools_root)
    if tools_root is not None:
        try:
            found_commit = builder.verify_ps3recomp_commit(
                tools_root, expected_commit)
        except RuntimeError as exc:
            raise PipelineBlocked(str(exc)) from exc
        if expected_commit and not found_commit:
            log("[lift] WARNING ps3recomp checkout carries no commit "
                f"metadata; cannot verify pin {expected_commit} "
                "(tool contents are fingerprinted for resume)")

    # --- lift (keyed by ELF + tools revision) ------------------------
    recompiled = lift_dir / "recompiled"
    spu_dir = lift_dir / "spu"
    lift_record = state.done.get("lift", {})
    lift_current = (
        lift_record.get("elfSha256") == elf_sha
        and lift_record.get("toolsFingerprint") == tools_fp
        and lift_record.get("titleId") == title_id
        and any(recompiled.glob("ppu_recomp_*.cpp"))
        and (recompiled / "ppu_hle_nids.cpp").is_file()
        and (spu_dir / "spu_workloads.c").is_file())
    if lift_current:
        sources = _guest_sources(recompiled, spu_dir, lift_dir, title_id)
        log(f"[lift] already done ({len(sources)} guest sources), skipping")
    else:
        if tools_root is None:
            raise PipelineBlocked(
                "ps3recomp lift tools not found. Bundle the pinned "
                f"ps3recomp checkout (commit {expected_commit or '?'}) "
                "as app/tools/ps3recomp, or set PS3NATIVE_PS3RECOMP "
                "to its path, then run Build again — completed stages "
                "will be skipped. Lifted guest code stays in your "
                "private work folder and is never uploaded.")
        log(f"[lift] lifting PPU/SPU with {tools_root} (this takes a while)…")
        try:
            builder.lift_game(
                tools_root, elf, title_id, lift_dir, log=log,
                cancel_token=cancel_token,
                expected_commit=expected_commit)
        except RuntimeError as exc:
            raise PipelineBlocked(str(exc)) from exc
        sources = _guest_sources(recompiled, spu_dir, lift_dir, title_id)
        if not any(recompiled.glob("ppu_recomp_*.cpp")):
            raise PipelineBlocked(
                "Lift produced no guest sources; see lift logs.")
        state.mark("lift", {"sources": len(sources),
                            "elfSha256": elf_sha,
                            "toolsFingerprint": tools_fp,
                            "titleId": title_id})
        # Overlay registry lived under spu/ (swapped by lift): force
        # overlay stage to re-run against the fresh lift.
        state.done.pop("spu-overlays", None)
        log(f"[lift] {len(sources)} guest source file(s)")

    check_cancel()
    # --- SPU audio/job overlays --------------------------------------
    overlay_fp = spu_overlays.overlay_fingerprint(
        elf, usrdir, tools_root, title_id=title_id)
    overlay_srcs = spu_overlays.overlay_sources(lift_dir)
    if state.done.get("spu-overlays", {}).get("fingerprint") == overlay_fp \
            and (spu_dir / spu_overlays.REGISTRY_NAME).is_file() \
            and all(s.is_file() for s in overlay_srcs):
        overlay_info = state.done["spu-overlays"]
        log("[lift:spu-overlays] already done, skipping")
    else:
        overlay_info = spu_overlays.lift_overlays(
            tools_root, elf, usrdir, lift_dir, title_id, log=log,
            cancel_token=cancel_token)
        state.mark("spu-overlays",
                   {**overlay_info, "fingerprint": overlay_fp})
    sources = _guest_sources(recompiled, spu_dir, lift_dir, title_id) \
        + [s for s in spu_overlays.overlay_sources(lift_dir)
           if s.name != spu_overlays.REGISTRY_NAME]

    # --- compile guest (content-fingerprinted) -----------------------
    output.mkdir(parents=True, exist_ok=True)
    guest = output / "guest.dylib"
    if tools_root is None:
        raise PipelineBlocked(
            "ps3recomp runtime not found for guest linking. Bundle "
            "app/tools/ps3recomp or set PS3NATIVE_PS3RECOMP, then run "
            "Build again — completed stages will be skipped.")
    try:
        runtime_srcs = runtime_link.runtime_sources(tools_root)
        include_dirs = [recompiled] + \
            runtime_link.runtime_include_dirs(tools_root)
    except FileNotFoundError as exc:
        raise PipelineBlocked(str(exc)) from exc
    runtime_srcs = _patched_runtime_sources(
        tools_root, lift_dir, runtime_srcs)
    sdl_shim = APP_DIR / "stubs" / "sdl_shim.c"
    all_sources = sources + runtime_srcs + \
        ([sdl_shim] if sdl_shim.is_file() else [])
    # Overlay TUs under spu-overlays/ get the SPU define too (the
    # old "spu" in parts test missed them).
    source_flags = _source_flags(sources, runtime_srcs)
    src_fingerprint = guest_build.compile_fingerprint(
        all_sources, include_dirs, source_flags)
    recorded_guest_sha = state.done.get("compile", {}).get("guestSha256")
    guest_sha_ok = (guest.is_file() and not guest.is_symlink()
                    and recorded_guest_sha
                    and builder.sha256_file(guest) == recorded_guest_sha)
    if state.has("compile") and guest_sha_ok \
            and state.done.get("compile", {}).get("sources") \
            == src_fingerprint:
        log("[compile] guest.dylib up to date (SHA verified), skipping")
    else:
        log(f"[compile] {len(all_sources)} source(s) "
            f"({len(sources)} guest + {len(runtime_srcs)} runtime), "
            "parallel -O1…")
        guest_build.compile_guest(
            all_sources, guest, include_dirs=include_dirs,
            source_flags=source_flags, log=log,
            cancel_token=cancel_token)
        state.mark("compile", {"guestBytes": guest.stat().st_size,
                               "guestSha256": builder.sha256_file(guest),
                               "sources": src_fingerprint})

    check_cancel()
    # --- package -------------------------------------------------------
    data_dir = output / "data"
    _copy_tree_resumable(extracted / "PS3_GAME", data_dir / "PS3_GAME",
                         log, cancel_token=cancel_token)
    (data_dir / "dev_hdd0").mkdir(parents=True, exist_ok=True)
    (data_dir / "savedata").mkdir(parents=True, exist_ok=True)
    sfo_path = extracted / "PS3_GAME" / "PARAM.SFO"
    sfo_fields = {}
    if sfo_path.is_file() and sfo_path.stat().st_size <= 1024 * 1024:
        sfo_fields = parse_param_sfo(sfo_path.read_bytes())
    game_title = game_display_title(sfo_fields, title_id)
    icon_path = extracted / "PS3_GAME" / "ICON0.PNG"
    game_icon = None
    if icon_path.is_file() \
            and icon_path.stat().st_size <= png_icon.MAX_PNG_BYTES:
        game_icon = icon_path.read_bytes()
    ipa_final = output / ipa_filename(game_title, title_id)
    ipa_name: str | None = None
    ipa_error: str | None = None
    # Remove every stale IPA *before* packaging: a failed/cancelled
    # package must never leave an old guest installable by mistake.
    _remove_stale_ipas(output, log)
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
                         cancel_token=cancel_token,
                         game_title=game_title, icon_png=game_icon)
            ipa_name = ipa_final.name
        except BuildCancelled:
            raise
        except Exception as exc:  # zip/plist/zlib/struct/OS errors
            ipa_error = f"shell IPA unusable: {exc}"
            log(f"[package] WARNING: could not package IPA from "
                f"{shell}: {exc} — guest.dylib + data are complete; "
                "replace the shell and Build again (compile cached).")
    manifest = {
        "builder": "PS3Native desktop app pipeline",
        "titleId": title_id,
        "gameTitle": game_title,
        "bundleId": f"com.banana.ps3native.{title_id.lower()}",
        "region": profile["region"],
        "appVersion": profile["appVersion"],
        "profileStatus": profile["status"],
        "ps3recompCommit": builder.ps3recomp_commit(tools_root),
        "ps3recompPinnedCommit": expected_commit,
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
    _write_if_changed(output / "build-manifest.json",
                      json.dumps(manifest, indent=2) + "\n")
    _write_if_changed(output / "INSTALL.txt",
                      _install_text(title_id, ipa_name))
    state.mark("package", {"output": str(output), "ipa": ipa_name})
    log(f"[package] done: {output}"
        + (f" ({ipa_name} + data/)" if ipa_name else " (guest + data/)"))
    return manifest
