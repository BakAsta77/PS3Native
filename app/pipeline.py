"""Real game build pipeline: ISO -> guest.dylib + data folder.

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

import json
import os
import shutil
import subprocess
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
import sys
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parent
for _p in (APP_DIR, ROOT / "builder"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import guest_build  # noqa: E402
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


def build_game(iso: Path, profile_path: Path, work_dir: Path,
               out_root: Path, log=print,
               ps3recomp: Path | None = None,
               self_decryptor: Path | None = None,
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
    sources = sorted(recompiled.glob("ppu_recomp_*.cpp")) + \
        sorted(recompiled.glob("ppu_hle_nids.cpp")) + \
        sorted(spu_dir.glob("*.c"))
    if state.has("lift") and sources:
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
        sources = sorted(recompiled.glob("ppu_recomp_*.cpp")) + \
            sorted(recompiled.glob("ppu_hle_nids.cpp")) + \
            sorted(spu_dir.glob("*.c"))
        if not sources:
            raise PipelineBlocked("Lift produced no guest sources; see lift logs.")
        state.mark("lift", {"sources": len(sources)})
        log(f"[lift] {len(sources)} guest source file(s)")

    check_cancel()
    # --- compile guest (parallel, cached) ---------------------------
    output.mkdir(parents=True, exist_ok=True)
    guest = output / "guest.dylib"
    newest_src = max(s.stat().st_mtime for s in sources)
    if state.has("compile") and guest.is_file() \
            and guest.stat().st_mtime >= newest_src:
        log("[compile] guest.dylib up to date, skipping")
    else:
        tools_root = find_ps3recomp(ps3recomp)
        include_dirs = []
        if tools_root:
            include_dirs = [d for d in (tools_root / "runtime" / "ppu",
                                        tools_root / "runtime",
                                        tools_root / "runtime" / "spu",
                                        tools_root / "include")
                            if d.is_dir()]
        log(f"[compile] {len(sources)} source(s), parallel -O1…")
        guest_build.compile_guest(sources, guest,
                                  include_dirs=include_dirs, log=log,
                                  cancel_token=cancel_token)
        state.mark("compile", {"guestBytes": guest.stat().st_size})

    check_cancel()
    # --- package -------------------------------------------------------
    data_dir = output / "data"
    _copy_tree_resumable(extracted / "PS3_GAME", data_dir / "PS3_GAME",
                         log, cancel_token=cancel_token)
    (data_dir / "dev_hdd0").mkdir(parents=True, exist_ok=True)
    (data_dir / "savedata").mkdir(parents=True, exist_ok=True)
    manifest = {
        "builder": "PS3Native desktop app pipeline",
        "titleId": title_id,
        "region": profile["region"],
        "appVersion": profile["appVersion"],
        "profileStatus": profile["status"],
        "executables": results,
        "guestDylib": "guest.dylib",
        "guestBytes": guest.stat().st_size,
        "guestSha256": builder.sha256_file(guest),
        "data": "data/",
        "signing": "external app (Impactor/Sideloadly/AltStore/ESign); "
                   "PS3Native never signs",
        "stagesDone": sorted(state.done),
    }
    (output / "build-manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (output / "INSTALL.txt").write_text(
        f"PS3Native output — {title_id}\n"
        "==========================\n\n"
        "1. Put guest.dylib into the PS3Native shell app package.\n"
        "2. Sign and install with your external signing app "
        "(Impactor, Sideloadly, AltStore/SideStore, ESign), preserving "
        "the extended-virtual-addressing and increased-memory-limit "
        "entitlements. PS3Native itself never signs.\n"
        "3. Copy the data folder to the app's Documents folder; "
        "do not rename it.\n"
        "4. Launch the game from the shell launcher.\n",
        encoding="utf-8")
    state.mark("package", {"output": str(output)})
    log(f"[package] done: {output}")
    return manifest
