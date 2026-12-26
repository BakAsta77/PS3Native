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


def load_profile(path: Path) -> dict:
    errors = validate(path)
    if errors:
        raise SystemExit("Invalid profile:\n" + "\n".join(f"- {e}" for e in errors))
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_game_path(game_dir: Path, profile_path: str) -> Path:
    """Accept either a dump root or the PS3_GAME folder itself."""
    candidate = game_dir / profile_path
    if candidate.exists():
        return candidate
    if game_dir.name == "PS3_GAME" and profile_path.startswith("PS3_GAME/"):
        return game_dir / profile_path.removeprefix("PS3_GAME/")
    return candidate


def inspect_title_id(game_dir: Path) -> str | None:
    for candidate in (game_dir / "PS3_GAME" / "PARAM.SFO", game_dir / "PARAM.SFO"):
        if candidate.is_file():
            data = candidate.read_bytes()[:1024 * 1024]
            for title_id in (b"BLES00758",):
                if title_id in data:
                    return title_id.decode()
            return "unknown"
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



def _iso_directory_records(handle, extent: int, size: int):
    handle.seek(extent * 2048)
    data = handle.read(size)
    offset = 0
    while offset < len(data):
        length = data[offset]
        if length == 0:
            offset = ((offset // 2048) + 1) * 2048
            continue
        record = data[offset:offset + length]
        if len(record) < 34:
            break
        child_extent = struct.unpack_from('<I', record, 2)[0]
        child_size = struct.unpack_from('<I', record, 10)[0]
        flags = record[25]
        name_length = record[32]
        raw_name = record[33:33 + name_length]
        if raw_name not in (b'\x00', b'\x01'):
            name = raw_name.decode('ascii', errors='ignore').split(';', 1)[0]
            yield name, child_extent, child_size, bool(flags & 2), bool(flags & 0x80)
        offset += length


def inspect_iso(path: Path) -> dict:
    """List a decrypted ISO9660 PS3 disc and hash key files without extracting it."""
    files = {}
    with path.open('rb') as handle:
        handle.seek(16 * 2048)
        pvd = handle.read(2048)
        if len(pvd) < 2048 or pvd[1:6] != b'CD001':
            raise ValueError('not an ISO9660 image with a primary volume descriptor')
        root = pvd[156:190]
        root_extent = struct.unpack_from('<I', root, 2)[0]
        root_size = struct.unpack_from('<I', root, 10)[0]

        def walk(extent, size, prefix=''):
            for name, child_extent, child_size, is_dir, _multi in _iso_directory_records(handle, extent, size):
                child_path = f'{prefix}{name}'
                if is_dir:
                    walk(child_extent, child_size, child_path + '/')
                else:
                    # ISO9660 multi-extent files (>~1 GiB, e.g. Bakugan
                    # D00.ARC) repeat the name per extent; concatenate
                    # in record order instead of overwriting.
                    entry = files.setdefault(child_path,
                                             {'extents': [], 'size': 0})
                    entry['extents'].append((child_extent, child_size))
                    entry['size'] += child_size

        walk(root_extent, root_size)
        result = {'iso': str(path), 'isoSize': path.stat().st_size, 'fileCount': len(files), 'files': {}}
        for wanted in ('PS3_GAME/PARAM.SFO', 'PS3_GAME/USRDIR/EBOOT.BIN', 'PS3_GAME/ICON0.PNG'):
            entry = files.get(wanted)
            if not entry:
                result['files'][wanted] = {'present': False}
                continue
            digest = hashlib.sha256()
            title_found = False
            for extent, extent_size in entry['extents']:
                handle.seek(extent * 2048)
                remaining = extent_size
                while remaining:
                    chunk = handle.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    digest.update(chunk)
                    if b'BLES00758' in chunk:
                        title_found = True
                    remaining -= len(chunk)
            result['files'][wanted] = {
                'present': True,
                'size': entry['size'],
                'sha256': digest.hexdigest(),
                'containsBLES00758': title_found,
            }
        param = result['files'].get('PS3_GAME/PARAM.SFO', {})
        eboot = result['files'].get('PS3_GAME/USRDIR/EBOOT.BIN', {})
        result['detectedTitleId'] = 'BLES00758' if param.get('containsBLES00758') else None
        result['readyForProfileHashing'] = bool(param.get('present') and eboot.get('present') and result['detectedTitleId'])
        return result


def command_inspect_iso(args: argparse.Namespace) -> int:
    try:
        result = inspect_iso(Path(args.iso))
    except (OSError, ValueError) as exc:
        print(f'ISO inspection failed: {exc}')
        return 1
    print(json.dumps(result, indent=2))
    return 0 if result['readyForProfileHashing'] else 1


def _iso_files(handle):
    handle.seek(16 * 2048)
    pvd = handle.read(2048)
    if len(pvd) < 2048 or pvd[1:6] != b'CD001':
        raise ValueError('not an ISO9660 image with a primary volume descriptor')
    root = pvd[156:190]
    files = {}
    def walk(extent, size, prefix=''):
        for name, child_extent, child_size, is_dir, _multi in _iso_directory_records(handle, extent, size):
            child_path = f'{prefix}{name}'
            if is_dir:
                walk(child_extent, child_size, child_path + '/')
            else:
                entry = files.setdefault(child_path,
                                         {'extents': [], 'size': 0})
                entry['extents'].append((child_extent, child_size))
                entry['size'] += child_size
    walk(struct.unpack_from('<I', root, 2)[0], struct.unpack_from('<I', root, 10)[0])
    return files


def iso_file_sizes(path: Path) -> dict:
    """{path: total size} with multi-extent files summed."""
    with path.open('rb') as handle:
        return {rel: e['size'] for rel, e in _iso_files(handle).items()}


def extract_iso(path: Path, out_dir: Path) -> dict:
    """Extract a decrypted ISO9660 PS3 disc below out_dir, refusing escapes."""
    out_dir.mkdir(parents=True, exist_ok=True)
    root = out_dir.resolve()
    extracted = skipped = total_bytes = 0
    executables = []
    with path.open('rb') as handle:
        files = _iso_files(handle)
        for rel, entry in sorted(files.items()):
            parts = Path(rel).parts
            if not parts or any(part in ('', '.', '..') for part in parts):
                raise ValueError(f'unsafe ISO path: {rel!r}')
            dest = root.joinpath(*parts)
            if root not in dest.resolve().parents and dest.resolve() != root:
                raise ValueError(f'ISO path escapes output: {rel!r}')
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.is_file() and dest.stat().st_size == entry['size']:
                skipped += 1
            else:
                with dest.open('wb') as out:
                    for extent, extent_size in entry['extents']:
                        handle.seek(extent * 2048)
                        remaining = extent_size
                        while remaining:
                            chunk = handle.read(min(1024 * 1024, remaining))
                            if not chunk:
                                raise ValueError(f'truncated ISO file: {rel}')
                            out.write(chunk)
                            remaining -= len(chunk)
                extracted += 1
            total_bytes += entry['size']
            if Path(rel).suffix.upper() in ('.BIN', '.SELF', '.SPRX', '.PRX', '.ELF'):
                executables.append({'path': rel, 'size': entry['size'], 'sha256': sha256_file(dest)})
    return {'iso': str(path), 'outDir': str(out_dir), 'fileCount': len(files),
            'extracted': extracted, 'skippedSameSize': skipped,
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
        tail = log_path.read_text(encoding='utf-8', errors='ignore')[-4000:]
        raise RuntimeError(f'{name} failed with exit {returncode}:\n{tail}')


def lift_game(ps3recomp: Path, elf: Path, title_id: str, out: Path,
              log=print, cancel_token=None) -> dict:
    """Run pinned ps3recomp PPU/SPU lifters; raise on any failure.

    Generated guest code is game-derived: it stays in the private build
    directory and must never be committed to the public engine repo.
    """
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
    out = Path(out)
    loader, recompiled = out / 'loader', out / 'recompiled'
    spu_images, spu = out / 'spu-images', out / 'spu'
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
    for name, argv in stages:
        if cancel_token is not None:
            cancel_token.check()
        log(f'[lift:{name}] ' + ' '.join(argv))
        _run_stage(name, argv, out / f'{name}.log',
                   cancel_token=cancel_token)
    manifest = {
        'titleId': title_id,
        'elf': str(elf),
        'elfSha256': sha256_file(elf),
        'ppuChunks': sorted(path.name
                            for path in recompiled.glob('ppu_recomp_*.cpp')),
        'spuImages': sorted(path.name for path in spu_images.glob('*.elf')),
        'privateGuestCode': True,
    }
    (out / 'lift-manifest.json').write_text(
        json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    return manifest


def command_lift(args: argparse.Namespace) -> int:
    try:
        manifest = lift_game(Path(args.ps3recomp), Path(args.elf),
                             args.title_id, Path(args.out))
    except (OSError, RuntimeError) as exc:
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
    profile = load_profile(Path(args.profile))
    results = inspect_game(profile, Path(args.game_dir))
    detected_title_id = inspect_title_id(Path(args.game_dir))
    print(json.dumps({"profile": profile, "detectedTitleId": detected_title_id, "executables": results}, indent=2))
    title_matches = detected_title_id in (None, profile["titleId"])
    return 0 if title_matches and all(item["matches"] for item in results) else 1


def command_plan(args: argparse.Namespace) -> int:
    profile = load_profile(Path(args.profile))
    game_dir = Path(args.game_dir)
    results = inspect_game(profile, game_dir)
    title_id = profile["titleId"]
    output = Path(args.out) / title_id
    data_dir = output / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "dev_hdd0").mkdir(exist_ok=True)
    (data_dir / "savedata").mkdir(exist_ok=True)

    manifest = {
        "builder": "PS3Native desktop builder",
        "builderHost": platform.system(),
        "titleId": title_id,
        "region": profile["region"],
        "appVersion": profile["appVersion"],
        "format": profile["format"],
        "profileStatus": profile["status"],
        "detectedTitleId": inspect_title_id(game_dir),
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
        "outputs": {
            "ipa": f"{title_id}-PS3Native.ipa",
            "data": "data/",
        },
        "readyToCompile": inspect_title_id(game_dir) in (None, title_id) and all(item["matches"] for item in results),
    }
    (output / "build-manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    (output / "INSTALL.txt").write_text(
        "PS3Native output\n"
        "================\n\n"
        f"1. Sign and install {title_id}-PS3Native.ipa on the iPhone.\n"
        "2. Copy the data folder to the app's Documents folder.\n"
        "3. Launch the game app; do not rename the data folder.\n",
        encoding="utf-8",
    )
    print(f"Output layout prepared: {output}")
    print(f"Ready to compile: {manifest['readyToCompile']}")
    if not manifest["readyToCompile"]:
        print("Executable hashes do not match the profile; compilation is blocked.")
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
