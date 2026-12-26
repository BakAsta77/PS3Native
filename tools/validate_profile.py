#!/usr/bin/env python3
"""Validate a PS3Native game profile without third-party dependencies."""

import json
import re
import sys
from pathlib import Path

TITLE_ID = re.compile(r"[A-Z]{4}[0-9]{5}")
SHA256 = re.compile(r"[a-f0-9]{64}")
STATUSES = {"research", "boots", "menus", "gameplay", "playable", "complete"}
FORMATS = {"disc", "psn"}
COMMIT = re.compile(r"[0-9a-f]{7,64}")
WINDOWS_RESERVED = ({"CON", "PRN", "AUX", "NUL"}
                    | {f"COM{i}" for i in range(1, 10)}
                    | {f"LPT{i}" for i in range(1, 10)})


def _is_int(value) -> bool:
    # bool is an int subclass: True must not pass as schemaVersion/abi.
    return isinstance(value, int) and not isinstance(value, bool)


def _safe_rel_path(value) -> bool:
    # fullmatch-style checks throughout: a "$"-anchored regex would
    # accept a trailing newline ("BLES00758\n"), and a path component
    # must be safe on Windows too (drive/ADS colon, wildcards, <>|"?*,
    # trailing dot/space, reserved device names, control chars).
    if not isinstance(value, str) or not value or len(value) > 1024 \
            or "\\" in value or value.startswith("/") \
            or ":" in value:
        return False
    parts = value.split("/")
    return all(part and part not in (".", "..") and len(part) <= 255
               and part == part.strip() and not part.endswith(".")
               and part.split(".")[0].upper() not in WINDOWS_RESERVED
               and not any(ord(ch) < 0x20 or ord(ch) == 0x7F
                           or ch in '<>:"|?*' for ch in part)
               for part in parts)


def validate(path: Path) -> list[str]:
    errors: list[str] = []
    try:
        if path.stat().st_size > 1024 * 1024:
            return ["profile file too large (>1 MiB)"]
        profile = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - CLI should report parse failures plainly
        return [f"invalid JSON: {exc}"]

    if not isinstance(profile, dict):
        return ["profile root must be an object"]

    required = ["schemaVersion", "titleId", "region", "appVersion", "format", "executables", "engine", "status"]
    for key in required:
        if key not in profile:
            errors.append(f"missing required field: {key}")

    if not _is_int(profile.get("schemaVersion")) \
            or profile.get("schemaVersion") != 1:
        errors.append("schemaVersion must be 1")
    if not isinstance(profile.get("titleId"), str) \
            or not TITLE_ID.fullmatch(profile["titleId"]):
        errors.append("titleId must look like BLES00758")
    for key in ("region", "appVersion"):
        value = profile.get(key)
        if not isinstance(value, str) or not value.strip() \
                or len(value) > 64 \
                or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
            errors.append(f"{key} must be a short non-empty string")
    if profile.get("format") not in FORMATS:
        errors.append(f"format must be one of {sorted(FORMATS)}")
    if profile.get("status") not in STATUSES:
        errors.append(f"status must be one of {sorted(STATUSES)}")

    executables = profile.get("executables")
    if not isinstance(executables, list) or not executables:
        errors.append("executables must be a non-empty array")
    else:
        seen_paths = set()
        for index, executable in enumerate(executables):
            if not isinstance(executable, dict):
                errors.append(f"executables[{index}] must be an object")
                continue
            if not _safe_rel_path(executable.get("path")):
                errors.append(
                    f"executables[{index}].path must be a safe relative "
                    "path (no absolute, drive, backslash, or .. parts)")
            elif executable["path"].casefold() in seen_paths:
                errors.append(f"executables[{index}].path is duplicated")
            else:
                seen_paths.add(executable["path"].casefold())
            if not isinstance(executable.get("sha256"), str) \
                    or not SHA256.fullmatch(executable["sha256"]):
                errors.append(f"executables[{index}].sha256 must be lowercase SHA-256")

    engine = profile.get("engine")
    if not isinstance(engine, dict):
        errors.append("engine must be an object")
    else:
        if not _is_int(engine.get("abi")) or engine["abi"] < 1:
            errors.append("engine.abi must be a positive integer")
        if not isinstance(engine.get("ps3recompCommit"), str) \
                or not COMMIT.fullmatch(engine["ps3recompCommit"]):
            errors.append(
                "engine.ps3recompCommit must be a hex commit id")

    settings = profile.get("settings")
    if settings is not None:
        if not isinstance(settings, dict):
            errors.append("settings must be an object")
        else:
            cap = settings.get("frameCap")
            if cap is not None and (not _is_int(cap)
                                    or not 1 <= cap <= 240):
                errors.append("settings.frameCap must be an int 1..240")
            res = settings.get("internalResolution")
            if res is not None and res not in (
                    "540p", "720p", "1080p", "1440p", "2160p",
                    "0.75x", "1x", "1.5x", "2x", "3x", "4k"):
                errors.append(
                    "settings.internalResolution must be a known "
                    "resolution (540p/720p/1080p/1440p/2160p)")

    return errors


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(f"usage: {argv[0]} PROFILE.json", file=sys.stderr)
        return 2
    path = Path(argv[1])
    errors = validate(path)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"Profile valid: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
