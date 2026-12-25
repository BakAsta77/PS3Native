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

    args = parser.parse_args(argv)
    if args.command == "doctor":
        return command_doctor(args)
    if args.command == "inspect":
        return command_inspect(args)
    if args.command == "plan":
        return command_plan(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
