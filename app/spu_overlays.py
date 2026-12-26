"""SPU audio/job overlay lift stage.

Titles stream extra SPU code at runtime (FMOD codec plugins, WWS job
modules) into local store; the embedded-image lift never sees it, so
dispatch branches into unlifted LS and the job ends (device log
2026-12-26: img=1 branched into unlifted LS 0x32D98, draws=0).
Upstream Bakugan builds therefore also link spu_audio_overlays.c.

This stage produces that registry in the private lift dir:
  1. engine-embedded C0DEC0DE modules in EBOOT.elf -> lift_jobmods
     --engine-elf (verified streamed regions keyed by source EA)
  2. SDATA archives in USRDIR -> extract_jobmods + lift_jobmods
     --jobmods (content-signature residency)
  3. neither -> empty registry, logged honestly (interpreter still
     covers unlifted code via SPU_INTERP_UNLIFTED=1)

Generated overlay code is game-derived: private lift dir only,
never committed. Tools are the bundled pinned ps3recomp checkout;
missing overlay tools degrade to the empty registry with a warning
instead of failing a build that previously worked.
"""
from __future__ import annotations

import hashlib
import re
import shlex
import shutil
import struct
import subprocess
import sys
from pathlib import Path

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
OVERLAY_TOOLS = ["extract_jobmods.py", "lift_jobmods.py",
                 "spu_lifter.py", "wrap_spu_elf.py"]
REGISTRY_NAME = "spu_audio_overlays.c"
TITLE_ID_RE = re.compile(r"[A-Z]{4}[0-9]{5}")  # fullmatch


def _check_title_id(title_id: str) -> str:
    # title_id becomes a C symbol prefix; anything else is code
    # injection into the generated registry, not a title.
    if not TITLE_ID_RE.fullmatch(str(title_id)):
        raise ValueError(f"invalid title id: {title_id!r}")
    return title_id


def find_engine_modules(elf: bytes) -> list[tuple[int, int]]:
    """(ea, size) of C0DEC0DE job modules embedded in PT_LOADs."""
    if len(elf) < 0x40 or elf[:4] != b"\x7fELF" or elf[4] != 2 or elf[5] != 2:
        return []
    phoff = struct.unpack_from(">Q", elf, 0x20)[0]
    phentsize, phnum = struct.unpack_from(">HH", elf, 0x36)
    if phentsize < 0x38 or phnum > 1024 or phoff > len(elf):
        return []
    out = []
    for i in range(phnum):
        at = phoff + i * phentsize
        if at + 0x38 > len(elf):
            break
        p_type, _flags, off, vaddr, _paddr, filesz = struct.unpack_from(
            ">IIQQQQ", elf, at)
        if p_type != 1 or not filesz or off > len(elf) \
                or filesz > len(elf) - off:
            continue
        blob = elf[off:off + filesz]
        idx = blob.find(b"\xc0\xde\xc0\xde")
        while idx != -1:
            h = idx - 0x20
            if h >= 0 and h % 16 == 0 and h + 0x2C <= len(blob) \
                    and struct.unpack_from(">I", blob, h + 0x28)[0] == 0x4000:
                entry_off, image = struct.unpack_from(">II", blob, h + 0x10)
                size = image - 32
                if 0x30 <= entry_off < size <= 0x40000 - 0x4000 \
                        and h + size <= len(blob):
                    out.append((vaddr + h, size))
            idx = blob.find(b"\xc0\xde\xc0\xde", idx + 4)
    # Dedupe identical/overlapping hits (same module in two PT_LOADs
    # would register twice).
    uniq = []
    for ea, size in sorted(set(out)):
        if any(ea < e2 + s2 and e2 < ea + size for e2, s2 in uniq):
            continue
        uniq.append((ea, size))
    return uniq


def sdata_archives(usrdir: Path) -> list[Path]:
    if not usrdir.is_dir():
        return []
    return sorted(p for p in usrdir.iterdir()
                  if p.is_file() and p.suffix.lower() == ".sdat")


def _hash_file(h, path: Path) -> None:
    h.update(path.name.encode())
    if not path.is_file():
        h.update(b"missing")
        return
    h.update(str(path.stat().st_size).encode())
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)


def overlay_fingerprint(elf: Path, usrdir: Path,
                        tools_root: Path | None,
                        title_id: str = "") -> str:
    """Content fingerprint of every overlay input.

    Name+size alone let a same-size replacement archive/ELF keep a
    stale registry; contents are hashed (streaming, so a multi-GB
    PAA archive costs seconds of sequential read, not memory).
    """
    h = hashlib.sha256()
    h.update(f"overlay-v2:{title_id}\0".encode())
    _hash_file(h, elf)
    for arc in sdata_archives(usrdir):
        _hash_file(h, arc)
    for idx, arc in paa_archives(usrdir):
        _hash_file(h, idx)
        _hash_file(h, arc)
    for name in OVERLAY_TOOLS:
        h.update(name.encode())
        if tools_root is None:
            h.update(b"no-tools-root")
        else:
            _hash_file(h, tools_root / "tools" / name)
    return h.hexdigest()


def empty_registry(title_id: str) -> str:
    fn = f"ps3native_{_check_title_id(title_id).lower()}_jobmods_register_all"
    return (
        "/* Generated by PS3Native: no SPU overlay modules found in\n"
        " * EBOOT.elf or USRDIR SDATA for this title; runtime-streamed\n"
        " * SPU code falls back to the interpreter. */\n"
        f"void {fn}(void) {{}}\n")


def _run(argv, log, cancel_token=None) -> subprocess.CompletedProcess:
    log("[lift:spu-overlays] " + shlex.join(str(a) for a in argv))
    if cancel_token is not None:
        return cancel_token.run([str(a) for a in argv])
    return subprocess.run([str(a) for a in argv], capture_output=True,
                          text=True, encoding="utf-8",
                          errors="replace", creationflags=_NO_WINDOW)


def _swap_dir(staged: Path, dest: Path) -> Path | None:
    """Replace dest with staged; return backup of old dest (or None).

    Caller deletes the backup once the whole update (dir + registry)
    has landed, or rolls back with _rollback_dir on failure -- the
    old code deleted the backup immediately, so a crash/failure
    between dir swap and registry replace left a mismatched pair.
    """
    old = dest.with_name(dest.name + ".old")
    if old.is_symlink() or old.is_file():
        old.unlink()
    else:
        shutil.rmtree(old, ignore_errors=True)
    backup = None
    if dest.exists() or dest.is_symlink():
        dest.replace(old)
        backup = old
    try:
        staged.replace(dest)
    except BaseException:
        if backup is not None:
            backup.replace(dest)
        raise
    return backup


def _rollback_dir(dest: Path, backup: Path | None) -> None:
    shutil.rmtree(dest, ignore_errors=True)
    if dest.is_symlink() or dest.is_file():
        dest.unlink(missing_ok=True)
    if backup is not None and backup.exists():
        backup.replace(dest)


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.new")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _valid_jobmod(raw: bytes) -> bool:
    if not 0x30 <= len(raw) <= 0x40000:
        return False
    if raw[0x20:0x24] != b"\xc0\xde\xc0\xde":
        return False
    entry_off, image = struct.unpack_from(">II", raw, 0x10)
    base = struct.unpack_from(">I", raw, 0x28)[0]
    return (0x30 <= entry_off < len(raw)
            and image - 32 == len(raw)
            and base % 16 == 0 and 0 < base
            and base + len(raw) <= 0x40000)


def lift_overlays(tools_root: Path | None, elf: Path, usrdir: Path,
                  lift_dir: Path, title_id: str, log=print,
                  cancel_token=None) -> dict:
    """Produce spu/spu_audio_overlays.c + lifted overlay sources.

    Engine-embedded, PAA-archive and SDATA modules are ALL lifted
    (the old elif chain let engine modules shadow archive/SDATA
    ones) into per-mode subdirs with distinct symbol prefixes; the
    registry wrapper calls each mode's register function.

    Lifts stage into a fresh tree and swap in only when every mode
    validates (registry defines the expected symbol, sources exist
    and are non-empty): a failed re-lift preserves the previous good
    registry + TUs instead of silently overwriting them with an
    empty/partial registry.
    """
    _check_title_id(title_id)
    lift_dir = Path(lift_dir)
    spu_dir = lift_dir / "spu"
    spu_dir.mkdir(parents=True, exist_ok=True)
    registry = spu_dir / REGISTRY_NAME
    prefix = f"ps3native_{title_id.lower()}"
    if elf.is_file() and elf.stat().st_size <= 256 * 1024 * 1024:
        modules = find_engine_modules(elf.read_bytes())
    else:
        if elf.is_file():
            log("[lift:spu-overlays] WARNING EBOOT.elf over 256 MiB; "
                "skipping engine-module scan")
        modules = []
    archives = sdata_archives(usrdir)
    arc_mods = archive_modules(usrdir)
    if paa_archives(usrdir):
        log(f"[lift:spu-overlays] PAA archive scan: "
            f"{len(arc_mods)} job module(s) inside archive entries")
    info = {"modules": 0, "source": "none", "registry": str(registry)}
    tools_ok = tools_root is not None and all(
        (tools_root / "tools" / n).is_file()
        and not (tools_root / "tools" / n).is_symlink()
        for n in OVERLAY_TOOLS)
    has_modules = bool(modules or archives or arc_mods)

    if not has_modules:
        log("[lift:spu-overlays] no engine/SDATA overlay modules; "
            "empty registry (interpreter fallback)")
        shutil.rmtree(lift_dir / "spu-overlays", ignore_errors=True)
        _write_atomic(registry, empty_registry(title_id))
        return info
    if not tools_ok:
        log("[lift:spu-overlays] WARNING overlay modules present but "
            "bundled ps3recomp overlay tools missing "
            f"({', '.join(OVERLAY_TOOLS)}); interpreter fallback only")
        return _preserve_or_empty(registry, title_id, info, log)

    staged_root = lift_dir / "spu-overlays.new"
    shutil.rmtree(staged_root, ignore_errors=True)
    staged_root.mkdir(parents=True)
    staged_jobmods = lift_dir / "jobmods.new"
    modes: list[tuple[str, int]] = []  # (mode, module count)
    failures: list[str] = []

    def run_lift(mode: str, extra_args, count: int) -> bool:
        out = staged_root / mode
        reg = staged_root / f"{mode}-register.c"
        mode_prefix = f"{prefix}_{mode}"
        proc = _run([sys.executable,
                     tools_root / "tools" / "lift_jobmods.py",
                     *extra_args, "--out", out,
                     "--register", reg,
                     "--symbol-prefix", mode_prefix], log, cancel_token)
        ok = proc.returncode == 0 and reg.is_file() and not reg.is_symlink()
        if ok:
            text = reg.read_text(encoding="utf-8", errors="replace")
            srcs = sorted(out.glob("*/spu_recomp.c")) if out.is_dir() else []
            ok = (f"void {mode_prefix}_jobmods_register_all" in text
                  and bool(srcs)
                  and all(s.is_file() and not s.is_symlink()
                          and s.stat().st_size > 0 for s in srcs))
            manifest = out / "jobmods_manifest.json"
            if ok and manifest.is_file():
                try:
                    import json as _json
                    entries = _json.loads(manifest.read_text(
                        encoding="utf-8", errors="replace"))
                    ok = isinstance(entries, list) and bool(entries)
                except ValueError:
                    ok = False
        if not ok:
            failures.append(mode)
            log(f"[lift:spu-overlays] WARNING {mode} overlay lift "
                f"failed/invalid:\n"
                f"{(proc.stderr or proc.stdout or '')[-2000:]}")
            return False
        modes.append((mode, count))
        return True

    try:
        if modules:
            run_lift("engine", ["--engine-elf", elf], len(modules))
        if arc_mods:
            shutil.rmtree(staged_jobmods, ignore_errors=True)
            staged_jobmods.mkdir(parents=True)
            for raw in arc_mods:
                entry_off = struct.unpack_from(">I", raw, 0x10)[0]
                name = (f"jobmod_{hashlib.sha1(raw).hexdigest()[:12]}"
                        f"_e{entry_off:04X}.bin")
                (staged_jobmods / name).write_bytes(raw)
            run_lift("paa", ["--jobmods", staged_jobmods], len(arc_mods))
            shutil.rmtree(staged_jobmods, ignore_errors=True)
        if archives:
            shutil.rmtree(staged_jobmods, ignore_errors=True)
            proc = _run([sys.executable,
                         tools_root / "tools" / "extract_jobmods.py",
                         "--usrdir", usrdir, "--out", staged_jobmods],
                        log, cancel_token)
            bins = sorted(staged_jobmods.glob("*.bin")) \
                if staged_jobmods.is_dir() else []
            valid = []
            for b in bins:
                if b.is_symlink() or not b.is_file() \
                        or b.stat().st_size > 0x40000:
                    log(f"[lift:spu-overlays] WARNING ignoring "
                        f"invalid extracted jobmod {b.name}")
                    continue
                if _valid_jobmod(b.read_bytes()):
                    valid.append(b)
                else:
                    log(f"[lift:spu-overlays] WARNING ignoring "
                        f"non-jobmod extract {b.name}")
                    b.unlink()
            if proc.returncode == 0 and valid:
                run_lift("sdata", ["--jobmods", staged_jobmods],
                         len(valid))
            else:
                failures.append("sdata")
                log("[lift:spu-overlays] WARNING SDATA overlay "
                    "extraction produced no valid lifted modules")
            shutil.rmtree(staged_jobmods, ignore_errors=True)
    except BaseException:
        shutil.rmtree(staged_root, ignore_errors=True)
        shutil.rmtree(staged_jobmods, ignore_errors=True)
        raise

    if failures or not modes:
        # Partial success would silently drop the failed mode's
        # modules; preserve the previous complete set instead.
        shutil.rmtree(staged_root, ignore_errors=True)
        return _preserve_or_empty(registry, title_id, info, log)

    wrapper = ["/* Generated by PS3Native: overlay registry wrapper. */"]
    for mode, _count in modes:
        wrapper.append(
            f"void {prefix}_{mode}_jobmods_register_all(void);")
    wrapper.append(f"void {prefix}_jobmods_register_all(void) {{")
    for mode, _count in modes:
        wrapper.append(f"    {prefix}_{mode}_jobmods_register_all();")
    wrapper.append("}")
    # Mode register TUs live inside the swapped tree; move them to
    # <mode>/register.c so overlay_sources picks them up.
    for mode, _count in modes:
        (staged_root / f"{mode}-register.c").replace(
            staged_root / mode / "register.c")
    backup = _swap_dir(staged_root, lift_dir / "spu-overlays")
    try:
        _write_atomic(registry, "\n".join(wrapper) + "\n")
    except BaseException:
        _rollback_dir(lift_dir / "spu-overlays", backup)
        raise
    if backup is not None:
        shutil.rmtree(backup, ignore_errors=True)
    info["modules"] = sum(c for _m, c in modes)
    info["source"] = "+".join(
        {"engine": "engine-elf", "paa": "paa-archive"}.get(m, m)
        for m, _c in modes)
    log(f"[lift:spu-overlays] {info['modules']} module(s) lifted "
        f"({info['source']}) -> {REGISTRY_NAME}")
    return info


def _preserve_or_empty(registry: Path, title_id: str, info: dict,
                       log) -> dict:
    if registry.is_file() and not registry.is_symlink() \
            and registry.stat().st_size <= 16 * 1024 * 1024 \
            and registry.read_text(encoding="utf-8", errors="replace") \
            != empty_registry(title_id):
        info["source"] = "preserved-existing"
        log("[lift:spu-overlays] WARNING keeping previous overlay "
            "registry; fix the failure above and rebuild to refresh it")
        return info
    _write_atomic(registry, empty_registry(title_id))
    return info


def overlay_sources(lift_dir: Path) -> list[Path]:
    """Lifted overlay TUs + per-mode register TUs + wrapper registry."""
    out = Path(lift_dir) / "spu-overlays"
    srcs: list[Path] = []
    if out.is_dir():
        srcs = sorted(out.glob("*/*/spu_recomp.c"))
        srcs += sorted(out.glob("*/register.c"))
        if not srcs:  # pre-v2 layout (preserved existing tree)
            srcs = sorted(out.glob("*/spu_recomp.c"))
    registry = Path(lift_dir) / "spu" / REGISTRY_NAME
    return srcs + ([registry] if registry.is_file() else [])


# --- PAA archive pairs (Bakugan D00.BIN index + D00.ARC data) -------
# Index: "PAA\0", BE version, count, header size, offsets-table offset,
# then count 16-byte records {name_off, size, link, link}, count BE u32
# data offsets, then NUL-terminated names. Archive entries are stored
# plain at those offsets (verified: MP4 ftyp / PNG magic at entry 0 /
# ICON0). Bakugan's archive contains no C0DEC0DE/ELF/FMOD module --
# its gate was the truncated multi-extent extraction, not overlays --
# but other PAA titles may stream job modules from the archive, so
# scan generically and lift whatever is actually there.

MAX_PAA_INDEX_BYTES = 64 * 1024 * 1024
MAX_PAA_ENTRIES = 1_000_000
MAX_ARCHIVE_MODULES = 4096


def parse_paa_index(data: bytes) -> list[tuple[str, int, int]]:
    """[(name, size, archive_offset)] or [] if not a PAA index."""
    if len(data) < 0x20 or len(data) > MAX_PAA_INDEX_BYTES \
            or data[:4] != b"PAA\x00":
        return []
    _ver, count, header, offsets_at = struct.unpack_from(">IIII", data, 4)
    if not count or count > MAX_PAA_ENTRIES or header < 0x20 \
            or offsets_at < header + count * 16 \
            or offsets_at + count * 4 > len(data):
        return []
    names_at = offsets_at + count * 4
    out = []
    seen_names = set()
    for i in range(count):
        name_off, size = struct.unpack_from(">II", data, header + i * 16)
        offset = struct.unpack_from(">I", data, offsets_at + i * 4)[0]
        if name_off < names_at or name_off >= len(data) \
                or size > 0x40000000:
            return []
        end = data.find(b"\x00", name_off, min(len(data), name_off + 512))
        if end < 0 or end == name_off:
            return []
        try:
            name = data[name_off:end].decode("ascii")
        except UnicodeDecodeError:
            return []
        if name in seen_names or "\\" in name \
                or any(part in ("", ".", "..") for part in name.split("/")) \
                or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
            return []
        seen_names.add(name)
        out.append((name, size, offset))
    return out


def _read_paa_index(path: Path) -> list[tuple[str, int, int]]:
    """Capped index read: magic checked before reading the file.

    USRDIR .BIN files can be gigabytes (EBOOT.BIN!); read_bytes()
    on every one, repeatedly, was an unbounded allocation.
    """
    try:
        if path.is_symlink() or not path.is_file() \
                or path.stat().st_size > MAX_PAA_INDEX_BYTES:
            return []
        with path.open("rb") as handle:
            if handle.read(4) != b"PAA\x00":
                return []
            handle.seek(0)
            return parse_paa_index(handle.read(MAX_PAA_INDEX_BYTES + 1))
    except OSError:
        return []


def _paa_pairs(usrdir: Path):
    """[(index, archive, entries)] parsed once per call."""
    if not usrdir.is_dir():
        return []
    pairs = []
    for idx in sorted(usrdir.iterdir()):
        if idx.is_file() and idx.suffix.lower() == ".bin":
            arc = idx.with_suffix(".ARC")
            if not arc.is_file():
                arc = idx.with_suffix(".arc")
            if arc.is_file() and not arc.is_symlink():
                entries = _read_paa_index(idx)
                if entries:
                    pairs.append((idx, arc, entries))
    return pairs


def paa_archives(usrdir: Path) -> list[tuple[Path, Path]]:
    """(index, archive) pairs: X.BIN with PAA magic + sibling X.ARC."""
    return [(idx, arc) for idx, arc, _e in _paa_pairs(usrdir)]


def archive_modules(usrdir: Path) -> list[bytes]:
    """C0DEC0DE job-module images stored inside PAA archive entries."""
    mods = []
    seen = set()
    for _idx, arc, entries in _paa_pairs(usrdir):
        with arc.open("rb") as handle:
            arc_size = arc.stat().st_size
            for _name, size, offset in entries:
                if len(mods) >= MAX_ARCHIVE_MODULES:
                    return mods
                if size < 0x30 or size > 0x40000 \
                        or offset > arc_size or size > arc_size - offset:
                    continue
                handle.seek(offset)
                blob = handle.read(size)
                if len(blob) != size:
                    continue
                at = blob.find(b"\xc0\xde\xc0\xde")
                while at != -1 and len(mods) < MAX_ARCHIVE_MODULES:
                    h = at - 0x20
                    if h >= 0 and h % 16 == 0 and h + 0x2C <= len(blob):
                        entry_off, image = struct.unpack_from(
                            ">II", blob, h + 0x10)
                        mod_size = image - 32
                        if 0x30 <= mod_size <= 0x40000 \
                                and h + mod_size <= len(blob):
                            raw = blob[h:h + mod_size]
                            if _valid_jobmod(raw):
                                digest = hashlib.sha1(raw).digest()
                                if digest not in seen:
                                    seen.add(digest)
                                    mods.append(raw)
                    at = blob.find(b"\xc0\xde\xc0\xde", at + 4)
    return mods
