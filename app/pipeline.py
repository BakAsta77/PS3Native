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
import runtime_link  # noqa: E402
from cancel import BuildCancelled, CancelToken  # noqa: E402,F401
import ps3native_builder as builder  # noqa: E402

LIFT_TOOLS = ["ppu_loader.py", "ppu_lifter.py", "gen_hle_nids.py",
              "extract_spu_images.py", "build_spu_workloads.py"]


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


def _package_ipa(shell_ipa: Path, guest: Path, output: Path,
                 title_id: str, log, cancel_token=None) -> Path:
    """Insert guest.dylib into the shell IPA -> <TITLE>-PS3Native.ipa.

    Copies only Payload/<App>.app entries, preserving entry order,
    compression type and unix permissions (the app binary's executable
    bit must survive). An existing guest.dylib entry is replaced in
    place. No signing: the external signer signs the finished IPA.
    Written to a temp file and atomically renamed, so a cancelled or
    failed package never leaves a half-written IPA behind.
    Raises ValueError/BadZipFile/OSError on an unusable shell."""
    final = output / f"{title_id}-PS3Native.ipa"
    tmp = output / f".{title_id}-PS3Native.ipa.tmp"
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
                    if name == guest_entry:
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
    tmp.replace(final)
    log(f"[package] IPA: {final} "
        f"({final.stat().st_size / 2**20:.1f} MiB, guest inside {app})")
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
                if saved.get("fingerprint") == fingerprint:
                    self.done = saved.get("done", {})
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
        if target.is_file() and target.stat().st_size == path.stat().st_size:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied += 1
    log(f"[package] data: {copied} file(s) copied, rest already present")
    return copied

def entry_shim(title_id: str = "BLES00758") -> str:
    """Generated guest entry: real runtime init, stage 1.

    Defines the host-provided symbols the scaffold/runtime expect
    (vm_base, g_ps3_guest_caller, ps3_load_prx_modules, TLS objects
    not defined by the scaffold), maps the 4 GB-aligned guest arena,
    registers lifted/HLE/sysprx/fs/lv2/SPU, loads EBOOT.elf from the
    app Documents data folder when present, and reports status.
    Stage 1 deliberately does not ppu_run yet: dlopen + init proof
    first, boot dispatch is stage 2 (frame clock + RSX backend)."""
    spu_register = f"ps3native_{title_id.lower()}_spu_register_all"
    return r"""/* Generated by PS3Native pipeline: guest entry + host symbols. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <sys/mman.h>
#include <unistd.h>

/* TLS objects lifted code references (g_trampoline_fn,
 * g_spu_trampoline_fn, g_spu_pch*, g_spurs_pm_*, g_wws_batch_gets,
 * g_active_ctx) are defined by the linked runtime TUs
 * (ppu_loader/spu_drain/spurs_policy) -- defining them here again
 * is a duplicate-symbol link error (verified 2026-12-26). */

/* Host-provided runtime symbols (template main.cpp equivalents). */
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
/* Defined (NULL) by libs/system/cellSysutil.c; assigned in entry. */
extern ps3_guest_caller_fn g_ps3_guest_caller;
void ps3_load_prx_modules(void) { /* no lifted PRX modules in this build */ }
extern const char *ppu_vfs_root;

/* Scaffold / runtime registration (runtime/ppu, runtime/syscalls). */
uint32_t ppu_load_elf(const char *path);
void ppu_recomp_register(void);
void ppu_hle_init(void);
void ppu_sysprx_register(void);
void ppu_fs_register(void);
void lv2_init_syscalls(void);
void __SPU_REGISTER__(void);

#define PS3N_VM_SIZE 0x100010000ull /* full 32-bit space + 64K guard */
static int ps3native_alloc_arena(void) {
    if (vm_base) return 0;
    /* Over-map 8 GB, keep the 4 GB-aligned window, trim head/tail.
     * Alignment is load-bearing: HLE recovers guest addresses by
     * truncating host pointers to 32 bits. Pages are lazy; only
     * touched guest pages cost RAM. Needs extended-virtual-addressing
     * entitlement (shell ships it, signer must preserve it). */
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

static int s_stage1_done = 0;
static uint32_t s_entry_opd = 0;
int ps3native_guest_entry(void) {
    if (s_stage1_done) {
        printf("[ps3native] stage1 already done, entry OPD 0x%08X\n",
               s_entry_opd);
        fflush(stdout);
        return s_entry_opd ? 0 : 2;
    }
    printf("[ps3native] guest entry: runtime stage1 init\n");
    g_ps3_guest_caller = ps3native_guest_caller;
    if (ps3native_alloc_arena() != 0) {
        printf("[ps3native] ERROR guest arena mmap failed\n");
        fflush(stdout);
        return 3;
    }
    printf("[ps3native] guest arena %p (4GB aligned)\n", (void *)vm_base);
    /* Data folder: shell Files dir = $HOME/Documents, holding
     * PS3_GAME/, dev_hdd0/, savedata/ copied by the user. */
    static char s_root[1024];
    static char s_elf[1200];
    const char *home = getenv("HOME");
    if (!home || !*home) home = ".";
    /* No file moving for the user: cover Documents/game/PS3_GAME
     * (Banana layout), Documents/data/PS3_GAME (builder data folder
     * copied as-is), and Documents/PS3_GAME (contents copied). */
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
    ppu_vfs_root = s_root;
    s_entry_opd = ppu_load_elf(s_elf);
    if (s_entry_opd)
        printf("[ps3native] EBOOT.elf loaded, entry OPD 0x%08X\n",
               s_entry_opd);
    else
        printf("[ps3native] EBOOT.elf not loaded from %s "
               "(copy data folder contents to Files)\n", s_elf);
    ppu_recomp_register();
    ps3_load_prx_modules();
    ppu_hle_init();
    ppu_sysprx_register();
    ppu_fs_register();
    lv2_init_syscalls();
    __SPU_REGISTER__();
    s_stage1_done = 1;
    printf("[ps3native] stage1 OK: vm+HLE+lv2+SPU registered, "
           "boot dispatch is stage2\n");
    fflush(stdout);
    return s_entry_opd ? 0 : 2;
}
const char *ps3native_guest_name(void) { return "PS3Native guest"; }
""".replace("__SPU_REGISTER__", spu_register)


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
    if state.has("extract") and (extracted / "PS3_GAME").is_dir():
        log("[extract] already done, skipping")
    else:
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
    sdl_shim = APP_DIR / "stubs" / "sdl_shim.c"
    all_sources = sources + runtime_srcs + ([sdl_shim] if sdl_shim.is_file() else [])
    newest_src = max(s.stat().st_mtime for s in all_sources)
    src_fingerprint = "|".join(
        f"{s.name}:{s.stat().st_size}" for s in all_sources)
    # Generated halt stubs: same stub count = same size even if the
    # missing set changed, so cover content, not just name:size.
    halt = lift_dir / "ps3native_halt_stubs.cpp"
    if halt.is_file():
        src_fingerprint += "|halt:" + hashlib.sha256(
            halt.read_bytes()).hexdigest()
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
    ipa_final = output / f"{title_id}-PS3Native.ipa"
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
                         cancel_token=cancel_token)
            ipa_name = ipa_final.name
        except BuildCancelled:
            raise  # cancel is not a packaging failure; never swallow it
        except (OSError, ValueError, zipfile.BadZipFile,
                zipfile.LargeZipFile) as exc:
            ipa_error = f"shell IPA unusable: {exc}"
            log(f"[package] WARNING: could not package IPA from "
                f"{shell}: {exc} — guest.dylib + data are complete; "
                "replace the shell and Build again (compile cached).")
    if ipa_name is None and ipa_final.is_file():
        ipa_final.unlink()
        log("[package] removed stale IPA from an earlier run")
    manifest = {
        "builder": "PS3Native desktop app pipeline",
        "titleId": title_id,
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
