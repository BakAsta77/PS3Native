#!/usr/bin/env python3
"""PS3Native desktop builder.

Runs on Windows, Linux, or macOS. The builder is the engine-facing tool:
it identifies a user-supplied PS3 game, verifies the exact profile, plans the
PPU/SPU recompilation, and prepares the final output layout:

    output/<TITLE_ID>/
        <TITLE_ID>-PS3Native.ipa   (produced by the packaging stage)
        data/                      (game data copied to the iPhone)
        build-manifest.json
        INSTALL.txt

The iPhone never runs the builder. It only installs the generated per-game
IPA and receives the matching data folder.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import shutil
import subprocess
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from validate_profile import validate  # noqa: E402


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class ProfileError(ValueError):
    """Invalid profile.  ValueError (not SystemExit): library callers
    (GUI worker thread, pipeline) catch Exception/ValueError; a
    SystemExit there killed the worker silently with no error shown."""


def load_profile(path: Path) -> dict:
    errors = validate(Path(path))
    if errors:
        raise ProfileError(
            "Invalid profile:\n" + "\n".join(f"- {e}" for e in errors))
    return json.loads(Path(path).read_text(encoding="utf-8"))


def resolve_game_path(game_dir: Path, profile_path: str) -> Path:
    """Accept either a dump root or the PS3_GAME folder itself."""
    parts = str(profile_path).split("/")
    if (not parts or any(part in ("", ".", "..") for part in parts)
            or "\\" in str(profile_path) or ":" in str(profile_path)
            or any(ord(ch) < 0x20 or ord(ch) == 0x7F
                   for ch in str(profile_path))
            or Path(profile_path).is_absolute()):
        raise ValueError(f"unsafe profile path: {profile_path!r}")
    candidate = game_dir / profile_path
    if candidate.exists():
        return candidate
    if game_dir.name == "PS3_GAME" and profile_path.startswith("PS3_GAME/"):
        return game_dir / profile_path.removeprefix("PS3_GAME/")
    return candidate


TITLE_ID_RE = re.compile(r"[A-Z]{4}[0-9]{5}")  # fullmatch: "$" allows trailing \n
_TITLE_ID_BYTES = re.compile(rb"(?<![A-Z0-9])[A-Z]{4}[0-9]{5}(?![0-9])")


def parse_sfo_title_id(data: bytes) -> str | None:
    """TITLE_ID from a PARAM.SFO (PSF) blob, bounds-checked.

    Falls back to a title-id-shaped token search for malformed or
    synthetic PARAM.SFO files (test fixtures carry the bare ID); a
    well-formed SFO always wins, so other fields cannot spoof it.
    """
    if len(data) >= 20 and data[:4] == b"\x00PSF":
        key_table, data_table, count = struct.unpack_from("<III", data, 8)
        for i in range(min(count, 512)):
            entry = 20 + i * 16
            if entry + 16 > len(data):
                break
            key_off, fmt, length, _max, data_off = struct.unpack_from(
                "<HHIII", data, entry)
            if fmt not in (0x0200, 0x0204):
                continue
            k = key_table + key_off
            end = data.find(b"\x00", k, min(len(data), k + 64))
            if end < 0 or data[k:end] != b"TITLE_ID":
                continue
            start = data_table + data_off
            if start + length > len(data):
                return None
            value = data[start:start + length].split(b"\x00")[0]
            try:
                text = value.decode("ascii")
            except UnicodeDecodeError:
                return None
            return text if TITLE_ID_RE.fullmatch(text) else None
    match = _TITLE_ID_BYTES.search(data)
    return match.group(0).decode() if match else None


def inspect_title_id(game_dir: Path) -> str | None:
    for candidate in (game_dir / "PS3_GAME" / "PARAM.SFO",
                      game_dir / "PARAM.SFO"):
        if candidate.is_file():
            with candidate.open("rb") as handle:
                data = handle.read(1024 * 1024)
            return parse_sfo_title_id(data) or "unknown"
    return None


def inspect_game(profile: dict, game_dir: Path) -> list[dict]:
    results = []
    for executable in profile["executables"]:
        candidate = resolve_game_path(game_dir, executable["path"])
        entry = {
            "path": executable["path"],
            "expected_sha256": executable["sha256"],
            "present": candidate.is_file(),
            "actual_sha256": None,
            "matches": False,
        }
        if candidate.is_file():
            entry["actual_sha256"] = sha256_file(candidate)
            entry["matches"] = entry["actual_sha256"] == executable["sha256"]
        results.append(entry)
    return results



# ISO9660 safety caps: a crafted image must not be able to make the
# builder recurse forever, allocate unbounded directory buffers, or
# write outside the output tree on any host OS (Windows included).
_ISO_SECTOR = 2048
_ISO_MAX_DIR_BYTES = 64 * 1024 * 1024
_ISO_MAX_DEPTH = 32
_ISO_MAX_ENTRIES = 1_000_000
_ISO_BAD_NAME_CHARS = set('\\/:*?"<>|')
_WINDOWS_RESERVED = (
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)})


def _iso_check_name(name: str) -> str:
    """One ISO9660 path component, safe on POSIX and Windows.

    Rejects separators in either form (``a/b``, ``a\\b``, ``C:\\x``,
    ``\\\\server\\share``), drive/ADS colons, wildcards, control
    characters, and dot components.  A trailing dot (the ISO9660
    ``FILE.;1`` form) is normalised away instead of being silently
    stripped by Windows into a colliding name.
    """
    if name.endswith(".") and name not in (".", ".."):
        name = name.rstrip(".")
    if (not name or name in (".", "..")
            or any(ch in _ISO_BAD_NAME_CHARS or ord(ch) < 0x20
                   or ord(ch) == 0x7F for ch in name)
            or name != name.strip()):
        raise ValueError(f"unsafe ISO path component: {name!r}")
    return name


def _iso_directory_records(handle, extent: int, size: int,
                           file_size: int):
    if size > _ISO_MAX_DIR_BYTES:
        raise ValueError(f"ISO directory too large: {size} bytes")
    if extent * _ISO_SECTOR + size > file_size:
        raise ValueError("ISO directory extent outside image")
    handle.seek(extent * _ISO_SECTOR)
    data = handle.read(size)
    if len(data) != size:
        raise ValueError("truncated ISO directory")
    offset = 0
    while offset < len(data):
        length = data[offset]
        if length == 0:
            offset = ((offset // _ISO_SECTOR) + 1) * _ISO_SECTOR
            continue
        if length < 34 or offset + length > len(data) \
                or (offset % _ISO_SECTOR) + length > _ISO_SECTOR:
            raise ValueError("malformed ISO directory record")
        record = data[offset:offset + length]
        child_extent = struct.unpack_from('<I', record, 2)[0]
        child_size = struct.unpack_from('<I', record, 10)[0]
        flags = record[25]
        name_length = record[32]
        if name_length == 0 or 33 + name_length > length:
            raise ValueError("malformed ISO directory record name")
        raw_name = record[33:33 + name_length]
        if raw_name not in (b'\x00', b'\x01'):
            try:
                name = raw_name.decode('ascii')
            except UnicodeDecodeError as exc:
                raise ValueError(
                    f"non-ASCII ISO name: {raw_name!r}") from exc
            name = _iso_check_name(name.split(';', 1)[0])
            if child_extent * _ISO_SECTOR + child_size > file_size:
                raise ValueError(f"ISO extent outside image: {name}")
            yield name, child_extent, child_size, bool(flags & 2), \
                bool(flags & 0x80)
        offset += length


def _iso_entries(handle):
    """(files, dirs): dirs includes empty directories."""
    """{path: {extents, size}} for a decrypted ISO9660 image.

    Iterative walk with depth/entry caps and a visited-directory
    set, so a cyclic or self-referential directory tree terminates
    with an error instead of recursing until the stack blows.
    Multi-extent files (>~1 GiB, e.g. Bakugan D00.ARC) repeat the
    name per extent and are concatenated in record order; a repeat
    name that is not a multi-extent continuation, and any
    case-insensitive path collision (Windows/macOS filesystems),
    is an error rather than a silent overwrite.
    """
    handle.seek(0, 2)
    file_size = handle.tell()
    if file_size < 17 * _ISO_SECTOR:
        raise ValueError('not an ISO9660 image (too small)')
    handle.seek(16 * _ISO_SECTOR)
    pvd = handle.read(_ISO_SECTOR)
    if len(pvd) < _ISO_SECTOR or pvd[1:6] != b'CD001':
        raise ValueError('not an ISO9660 image with a primary volume descriptor')
    root = pvd[156:190]
    root_extent = struct.unpack_from('<I', root, 2)[0]
    root_size = struct.unpack_from('<I', root, 10)[0]

    files: dict = {}
    dirs: list = []
    seen_paths: set = set()
    visited_dirs: set = set()
    entries = 0
    # (extent, size, prefix, depth)
    stack = [(root_extent, root_size, '', 0)]
    while stack:
        extent, size, prefix, depth = stack.pop()
        if depth > _ISO_MAX_DEPTH:
            raise ValueError('ISO directory nesting too deep')
        if size == 0:
            continue  # empty directory: no records, extent may be 0
        if (extent, size) in visited_dirs:
            raise ValueError('cyclic ISO directory tree')
        visited_dirs.add((extent, size))
        subdirs = []
        for name, child_extent, child_size, is_dir, multi in \
                _iso_directory_records(handle, extent, size, file_size):
            entries += 1
            if entries > _ISO_MAX_ENTRIES:
                raise ValueError('too many ISO entries')
            child_path = f'{prefix}{name}'
            folded = child_path.casefold()
            if is_dir:
                if folded in seen_paths:
                    raise ValueError(f'duplicate ISO path: {child_path}')
                seen_paths.add(folded)
                dirs.append(child_path)
                subdirs.append((child_extent, child_size,
                                child_path + '/', depth + 1))
                continue
            existing = files.get(child_path)
            if existing is not None:
                if not existing['multi']:
                    raise ValueError(f'duplicate ISO file: {child_path}')
                existing['extents'].append((child_extent, child_size))
                existing['size'] += child_size
                existing['multi'] = multi
                continue
            if folded in seen_paths:
                raise ValueError(
                    f'ISO path collides case-insensitively: {child_path}')
            seen_paths.add(folded)
            files[child_path] = {'extents': [(child_extent, child_size)],
                                 'size': child_size, 'multi': multi}
        stack.extend(reversed(subdirs))
    for entry in files.values():
        entry.pop('multi', None)
    return files, dirs


def _iso_files(handle):
    return _iso_entries(handle)[0]


def iso_directories(path: Path) -> list:
    """All ISO directory paths, empty ones included."""
    with Path(path).open('rb') as handle:
        return _iso_entries(handle)[1]


def _iso_hash_entry(handle, entry) -> str:
    digest = hashlib.sha256()
    for extent, extent_size in entry['extents']:
        handle.seek(extent * _ISO_SECTOR)
        remaining = extent_size
        while remaining:
            chunk = handle.read(min(1024 * 1024, remaining))
            if not chunk:
                raise ValueError('truncated ISO file')
            digest.update(chunk)
            remaining -= len(chunk)
    return digest.hexdigest()


def _iso_read_entry(handle, entry, cap: int) -> bytes:
    """First `cap` bytes across all extents (multi-extent safe)."""
    out = bytearray()
    for extent, extent_size in entry['extents']:
        if len(out) >= cap:
            break
        handle.seek(extent * _ISO_SECTOR)
        want = min(extent_size, cap - len(out))
        chunk = handle.read(want)
        if len(chunk) != want:
            raise ValueError('truncated ISO file')
        out += chunk
    return bytes(out)


def iso_file_hashes(path: Path) -> dict:
    """{path: sha256} for every ISO file (content, not size)."""
    with Path(path).open('rb') as handle:
        return {rel: _iso_hash_entry(handle, e)
                for rel, e in _iso_files(handle).items()}


def inspect_iso(path: Path) -> dict:
    """List a decrypted ISO9660 PS3 disc and hash key files without extracting it."""
    with path.open('rb') as handle:
        files, dirs = _iso_entries(handle)
        result = {'iso': str(path), 'isoSize': path.stat().st_size,
                  'fileCount': len(files), 'directoryCount': len(dirs),
                  'directories': dirs, 'files': {}}
        detected = None
        for wanted in ('PS3_GAME/PARAM.SFO', 'PS3_GAME/USRDIR/EBOOT.BIN',
                       'PS3_GAME/ICON0.PNG'):
            entry = files.get(wanted)
            if not entry:
                result['files'][wanted] = {'present': False}
                continue
            info = {'present': True, 'size': entry['size'],
                    'sha256': _iso_hash_entry(handle, entry)}
            if wanted == 'PS3_GAME/PARAM.SFO':
                # Title ID from the SFO itself (any title, not one
                # hardcoded ID); read is capped, SFOs are ~2 KiB.
                data = _iso_read_entry(handle, entry, 1024 * 1024)
                detected = parse_sfo_title_id(data)
                # Back-compat field for existing consumers.
                info['containsBLES00758'] = b'BLES00758' in data
            result['files'][wanted] = info
        param = result['files'].get('PS3_GAME/PARAM.SFO', {})
        eboot = result['files'].get('PS3_GAME/USRDIR/EBOOT.BIN', {})
        result['detectedTitleId'] = detected
        result['readyForProfileHashing'] = bool(
            param.get('present') and eboot.get('present') and detected)
        return result


def command_inspect_iso(args: argparse.Namespace) -> int:
    try:
        result = inspect_iso(Path(args.iso))
    except (OSError, ValueError) as exc:
        print(f'ISO inspection failed: {exc}')
        return 1
    print(json.dumps(result, indent=2))
    return 0 if result['readyForProfileHashing'] else 1


def iso_file_sizes(path: Path) -> dict:
    """{path: total size} with multi-extent files summed."""
    with path.open('rb') as handle:
        return {rel: e['size'] for rel, e in _iso_files(handle).items()}


def extract_iso(path: Path, out_dir: Path) -> dict:
    """Extract a decrypted ISO9660 PS3 disc below out_dir, refusing escapes.

    A same-size file already on disk is skipped only after its
    SHA-256 matches the ISO entry (size alone let a stale or
    truncated-then-padded file pass).  Writes go to a temp file in
    the destination directory and are renamed into place, so a
    failed/cancelled extract never leaves a half-written file that
    a later run might mistake for complete.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    root = out_dir.resolve()
    extracted = skipped = total_bytes = 0
    executables = []
    with path.open('rb') as handle:
        files, dirs = _iso_entries(handle)
        for rel in dirs:
            parts = rel.split('/')
            for part in parts:
                _iso_check_name(part)
                if len(part) > 255 or part.split('.')[0].upper() \
                        in _WINDOWS_RESERVED:
                    raise ValueError(f'unsafe ISO path: {rel!r}')
            dest = root.joinpath(*parts)
            if dest.is_symlink():
                dest.unlink()
            # No symlinked ancestor may redirect the create outside.
            cur = root
            for part in parts:
                cur = cur / part
                if cur.is_symlink():
                    raise ValueError(f'ISO path escapes output: {rel!r}')
            dest.mkdir(parents=True, exist_ok=True)
            if root not in dest.resolve().parents \
                    and dest.resolve() != root:
                raise ValueError(f'ISO path escapes output: {rel!r}')
        for rel, entry in sorted(files.items()):
            parts = rel.split('/')
            for part in parts:
                _iso_check_name(part)
                if len(part) > 255 or part.split('.')[0].upper() \
                        in _WINDOWS_RESERVED:
                    raise ValueError(f'unsafe ISO path: {rel!r}')
            dest = root.joinpath(*parts)
            resolved = dest.resolve()
            if root not in resolved.parents:
                raise ValueError(f'ISO path escapes output: {rel!r}')
            cur = root
            for part in parts[:-1]:
                cur = cur / part
                if cur.is_symlink():
                    raise ValueError(f'ISO path escapes output: {rel!r}')
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.parent.resolve() != root.joinpath(*parts[:-1]).resolve():
                raise ValueError(f'ISO path escapes output: {rel!r}')
            if dest.is_symlink():
                dest.unlink()  # never write through a planted link
            if dest.is_file() and dest.stat().st_size == entry['size'] \
                    and sha256_file(dest) == _iso_hash_entry(handle, entry):
                skipped += 1
            else:
                tmp = dest.parent / (
                    f".{dest.name}.ps3native-part"
                    if len(dest.name) < 200 else ".ps3native-part")
                if tmp.is_symlink():
                    tmp.unlink()
                try:
                    with tmp.open('wb') as out:
                        for extent, extent_size in entry['extents']:
                            handle.seek(extent * _ISO_SECTOR)
                            remaining = extent_size
                            while remaining:
                                chunk = handle.read(
                                    min(1024 * 1024, remaining))
                                if not chunk:
                                    raise ValueError(
                                        f'truncated ISO file: {rel}')
                                out.write(chunk)
                                remaining -= len(chunk)
                    tmp.replace(dest)
                except BaseException:
                    tmp.unlink(missing_ok=True)
                    raise
                extracted += 1
            total_bytes += entry['size']
            if Path(rel).suffix.upper() in ('.BIN', '.SELF', '.SPRX',
                                            '.PRX', '.ELF'):
                executables.append({'path': rel, 'size': entry['size'],
                                    'sha256': sha256_file(dest)})
    return {'iso': str(path), 'outDir': str(out_dir),
            'fileCount': len(files), 'directoryCount': len(dirs),
            'extracted': extracted,
            'skippedSameSize': skipped, 'skippedVerified': skipped,
            'totalBytes': total_bytes, 'executables': executables}


def command_extract_iso(args: argparse.Namespace) -> int:
    try:
        result = extract_iso(Path(args.iso), Path(args.out))
    except (OSError, ValueError) as exc:
        print(f'ISO extraction failed: {exc}')
        return 1
    print(json.dumps(result, indent=2))
    return 0


def _run_stage(name: str, argv: list[str], log_path: Path,
               cancel_token=None) -> None:
    with log_path.open('w', encoding='utf-8') as log:
        if cancel_token is None:
            result = subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT, check=False, creationflags=_NO_WINDOW)
            returncode = result.returncode
        else:
            # Duck-typed CancelToken (app/cancel.py): registered so
            # Cancel kills the lifter tree; raises BuildCancelled.
            import time as _time
            proc = cancel_token.popen(argv, stdout=log,
                                      stderr=subprocess.STDOUT)
            cancelled_at = None
            try:
                while proc.poll() is None:
                    if cancel_token.cancelled:
                        if cancelled_at is None:
                            cancelled_at = _time.monotonic()
                            cancel_token.kill(proc)
                        elif _time.monotonic() - cancelled_at > 1.0:
                            cancel_token.kill(proc, force=True)
                    _time.sleep(0.1)
            finally:
                cancel_token.unregister(proc)
            cancel_token.check()
            returncode = proc.returncode
    if returncode != 0:
        tail = log_path.read_text(encoding='utf-8', errors='replace')[-4000:]
        raise RuntimeError(f'{name} failed with exit {returncode}:\n{tail}')


def ps3recomp_commit(tools_root: Path) -> str | None:
    """Commit of a ps3recomp checkout, or None if undiscoverable.

    Reads .git directly (no git binary needed on the user's machine;
    bundled zips may instead carry a .ps3native-commit marker written
    at packaging time).  Handles detached HEAD, branch refs, packed
    refs, and .git-file worktrees.
    """
    root = Path(tools_root)
    for marker in (".ps3native-commit", "PS3RECOMP_COMMIT"):
        f = root / marker
        if f.is_file() and not f.is_symlink():
            text = f.read_text(encoding="utf-8", errors="replace").strip()
            if re.fullmatch(r"[0-9a-f]{7,64}", text):
                return text
    git = root / ".git"
    if git.is_file():
        text = git.read_text(encoding="utf-8", errors="replace").strip()
        if text.startswith("gitdir:"):
            git = (root / text[7:].strip()).resolve()
    head = git / "HEAD"
    if not head.is_file():
        return None
    text = head.read_text(encoding="utf-8", errors="replace").strip()
    if re.fullmatch(r"[0-9a-f]{40,64}", text):
        return text
    if text.startswith("ref:"):
        ref = text[4:].strip()
        if ".." in ref.split("/") or ref.startswith("/"):
            return None
        ref_file = git / ref
        if ref_file.is_file():
            value = ref_file.read_text(
                encoding="utf-8", errors="replace").strip()
            return value if re.fullmatch(r"[0-9a-f]{40,64}", value) else None
        packed = git / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(
                    encoding="utf-8", errors="replace").splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1] == ref and \
                        re.fullmatch(r"[0-9a-f]{40,64}", parts[0]):
                    return parts[0]
    return None


def verify_ps3recomp_commit(tools_root: Path,
                            expected: str | None) -> str | None:
    """Raise if the checkout's known commit != profile pin.

    Returns the discovered commit (None when the tree carries no
    commit metadata -- caller fingerprints tool contents instead and
    warns; a *known* mismatch is never silently accepted).
    """
    found = ps3recomp_commit(tools_root)
    if expected and found and not (
            found.startswith(expected) or expected.startswith(found)):
        raise RuntimeError(
            f"ps3recomp checkout at {tools_root} is commit {found}, "
            f"profile pins {expected}; refusing to lift/link with a "
            "different revision than the profile was verified against")
    return found


def lift_game(ps3recomp: Path, elf: Path, title_id: str, out: Path,
              log=print, cancel_token=None,
              expected_commit: str | None = None) -> dict:
    """Run pinned ps3recomp PPU/SPU lifters; raise on any failure.

    Generated guest code is game-derived: it stays in the private build
    directory and must never be committed to the public engine repo.
    """
    if not TITLE_ID_RE.fullmatch(str(title_id)):
        raise ValueError(f'invalid title id: {title_id!r}')
    tools = Path(ps3recomp) / 'tools'
    required = ['ppu_loader.py', 'ppu_lifter.py', 'gen_hle_nids.py',
                'extract_spu_images.py', 'build_spu_workloads.py',
                'extract_jobmods.py', 'lift_jobmods.py',
                'spu_lifter.py', 'wrap_spu_elf.py']
    missing = [name for name in required if not (tools / name).is_file()]
    if missing:
        raise RuntimeError(
            f'ps3recomp tools missing under {tools}: {", ".join(missing)}')
    elf = Path(elf)
    if not elf.is_file():
        raise RuntimeError(f'Not a decrypted ELF: {elf}')
    with elf.open('rb') as handle:  # header only; ELF can be many MB
        magic = handle.read(4)
    if magic != b'\x7fELF':
        raise RuntimeError(f'Not a decrypted ELF: {elf}')
    verify_ps3recomp_commit(Path(ps3recomp), expected_commit)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    # Stage into a fresh dir and swap in only on success: re-lifting
    # a new revision over an old lift used to leave stale chunks/SPU
    # images from the previous revision mixed into the new sources,
    # and a failed lift destroyed the previous good lift.
    staging = out / '.lift-staging'
    shutil.rmtree(staging, ignore_errors=True)
    loader, recompiled = staging / 'loader', staging / 'recompiled'
    spu_images, spu = staging / 'spu-images', staging / 'spu'
    for directory in (loader, recompiled, spu_images, spu):
        directory.mkdir(parents=True, exist_ok=True)
    py = sys.executable
    stages = [
        ('ppu-loader', [py, str(tools / 'ppu_loader.py'), str(elf),
                        '-o', str(loader)]),
        ('ppu-lift', [py, str(tools / 'ppu_lifter.py'), str(elf),
                      '--functions', str(loader / 'EBOOT.functions.json'),
                      '--hle-stubs', str(loader / 'EBOOT.imports.json'),
                      '--output', str(recompiled)]),
        ('hle-nids', [py, str(tools / 'gen_hle_nids.py'), '--all',
                      '--out', str(recompiled / 'ppu_hle_nids.cpp')]),
        ('spu-extract', [py, str(tools / 'extract_spu_images.py'), str(elf),
                         '-o', str(spu_images)]),
        ('spu-lift', [py, str(tools / 'build_spu_workloads.py'),
                      '--images', str(spu_images), '--lifted', str(spu),
                      '--out', str(spu / 'spu_workloads.c'),
                      '--register-fn',
                      f'ps3native_{title_id.lower()}_spu_register_all',
                      '--constructor', '--title', title_id]),
    ]
    import shlex as _shlex
    try:
        for name, argv in stages:
            if cancel_token is not None:
                cancel_token.check()
            log(f'[lift:{name}] ' + _shlex.join(argv))
            _run_stage(name, argv, staging / f'{name}.log',
                       cancel_token=cancel_token)
        if not any(recompiled.glob('ppu_recomp_*.cpp')):
            raise RuntimeError('lift produced no PPU chunks')
        manifest = {
            'titleId': title_id,
            'elf': str(elf),
            'elfSha256': sha256_file(elf),
            'ps3recompCommit': ps3recomp_commit(Path(ps3recomp)),
            'ppuChunks': sorted(
                path.name for path in recompiled.glob('ppu_recomp_*.cpp')),
            'spuImages': sorted(
                path.name for path in spu_images.glob('*.elf')),
            'privateGuestCode': True,
        }
        (staging / 'lift-manifest.json').write_text(
            json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    # Swap staged subdirs in (same filesystem); keep backups until
    # every swap lands so a failure mid-swap can roll back.
    backups = []
    try:
        for name in ('loader', 'recompiled', 'spu-images', 'spu'):
            dest, staged = out / name, staging / name
            backup = out / f'.{name}.old'
            shutil.rmtree(backup, ignore_errors=True)
            if dest.exists() or dest.is_symlink():
                dest.replace(backup)
                backups.append((dest, backup))
            staged.replace(dest)
        for name, _argv in stages:
            src = staging / f'{name}.log'
            if src.is_file():
                src.replace(out / f'{name}.log')
        (staging / 'lift-manifest.json').replace(
            out / 'lift-manifest.json')
    except BaseException:
        for dest, backup in backups:
            if backup.exists():
                shutil.rmtree(dest, ignore_errors=True)
                backup.replace(dest)
        raise
    finally:
        for _dest, backup in backups:
            shutil.rmtree(backup, ignore_errors=True)
        shutil.rmtree(staging, ignore_errors=True)
    return manifest


def command_lift(args: argparse.Namespace) -> int:
    try:
        manifest = lift_game(Path(args.ps3recomp), Path(args.elf),
                             args.title_id, Path(args.out))
    except (OSError, RuntimeError, ValueError) as exc:
        print(exc)
        return 1
    print(json.dumps(manifest, indent=2))
    return 0


def command_doctor(_args: argparse.Namespace) -> int:
    system = platform.system()
    tools = {
        "cmake": shutil.which("cmake"),
        "clang": shutil.which("clang"),
        "clang++": shutil.which("clang++"),
        "ninja": shutil.which("ninja"),
        "xcodebuild": shutil.which("xcodebuild"),
        "ld64.lld": shutil.which("ld64.lld"),
    }
    print(f"PS3Native builder host: {system} {platform.machine()}")
    print(f"Python: {platform.python_version()}")
    for name, path in tools.items():
        print(f"{name}: {path or 'not found'}")
    if system == "Darwin":
        print("IPA packaging route: Xcode/iPhoneOS SDK")
    elif system == "Linux":
        print("IPA packaging route: cross Clang/LLD + iPhoneOS SDK/toolchain")
    elif system == "Windows":
        print("IPA packaging route: cross toolchain or prebuilt iOS runtime template")
    else:
        print("IPA packaging route: unsupported host")
    return 0


def command_inspect(args: argparse.Namespace) -> int:
    try:
        profile = load_profile(Path(args.profile))
    except (ProfileError, OSError) as exc:
        print(f'Invalid profile: {exc}')
        return 1
    results = inspect_game(profile, Path(args.game_dir))
    detected_title_id = inspect_title_id(Path(args.game_dir))
    print(json.dumps({"profile": profile, "detectedTitleId": detected_title_id, "executables": results}, indent=2))
    title_matches = detected_title_id == profile["titleId"]
    return 0 if title_matches and all(item["matches"] for item in results) else 1


def command_plan(args: argparse.Namespace) -> int:
    """Prepare output layout + a *plan* manifest.

    Never writes build-manifest.json/INSTALL.txt: those belong to a
    real pipeline build, and plan used to clobber them with a manifest
    claiming an IPA that was never produced.
    """
    try:
        profile = load_profile(Path(args.profile))
    except (ProfileError, OSError) as exc:
        print(f'Invalid profile: {exc}')
        return 1
    game_dir = Path(args.game_dir)
    results = inspect_game(profile, game_dir)
    title_id = profile["titleId"]
    detected = inspect_title_id(game_dir)
    output = Path(args.out) / title_id
    data_dir = output / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "dev_hdd0").mkdir(exist_ok=True)
    (data_dir / "savedata").mkdir(exist_ok=True)
    ready = detected == title_id and all(
        item["matches"] for item in results)
    manifest = {
        "builder": "PS3Native desktop builder (plan only)",
        "builderHost": platform.system(),
        "titleId": title_id,
        "region": profile["region"],
        "appVersion": profile["appVersion"],
        "format": profile["format"],
        "profileStatus": profile["status"],
        "detectedTitleId": detected,
        "executables": results,
        "stages": [
            "identify-and-verify-dump",
            "extract-eboot-prx-spu",
            "lift-ppu-to-cpp",
            "lift-spu-to-cpp",
            "apply-profile-patches",
            "compile-arm64-guest-and-runtime",
            "package-unsigned-ipa",
            "prepare-data-folder",
        ],
        "plannedOutputs": {
            "ipa": f"{title_id}-PS3Native.ipa",
            "data": "data/",
        },
        "ipa": None,
        "readyToCompile": ready,
    }
    (output / "plan-manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (output / "PLAN.txt").write_text(
        "PS3Native plan (no IPA built yet)\n"
        "=================================\n\n"
        f"Planned IPA: {title_id}-PS3Native.ipa (not produced by plan).\n"
        "Run the app Build to produce the IPA + data folder, then sign "
        "with your external signing app.\n",
        encoding="utf-8")
    print(f"Output layout prepared: {output}")
    print(f"Ready to compile: {ready}")
    if not ready:
        print("Title/executable hashes do not match the profile; "
              "compilation is blocked.")
        return 1
    return 0

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ps3native-builder")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("doctor", help="check desktop builder tools")

    inspect_parser = subparsers.add_parser("inspect", help="verify a game against a profile")
    inspect_parser.add_argument("--profile", required=True)
    inspect_parser.add_argument("--game-dir", required=True)

    plan_parser = subparsers.add_parser("plan", help="prepare IPA + data output layout")
    plan_parser.add_argument("--profile", required=True)
    plan_parser.add_argument("--game-dir", required=True)
    plan_parser.add_argument("--out", required=True)

    iso_parser = subparsers.add_parser("inspect-iso", help="verify a decrypted PS3 ISO")
    iso_parser.add_argument("--iso", required=True)

    extract_parser = subparsers.add_parser("extract-iso", help="extract a decrypted PS3 ISO")
    extract_parser.add_argument("--iso", required=True)
    extract_parser.add_argument("--out", required=True)

    lift_parser = subparsers.add_parser("lift", help="lift PPU/SPU code with ps3recomp")
    lift_parser.add_argument("--ps3recomp", required=True, help="pinned ps3recomp checkout")
    lift_parser.add_argument("--elf", required=True, help="decrypted EBOOT.elf")
    lift_parser.add_argument("--title-id", required=True)
    lift_parser.add_argument("--out", required=True, help="private build directory")

    args = parser.parse_args(argv)
    if args.command == "doctor":
        return command_doctor(args)
    if args.command == "inspect":
        return command_inspect(args)
    if args.command == "plan":
        return command_plan(args)
    if args.command == "inspect-iso":
        return command_inspect_iso(args)
    if args.command == "extract-iso":
        return command_extract_iso(args)
    if args.command == "lift":
        return command_lift(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
