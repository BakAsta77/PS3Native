#!/usr/bin/env python3
"""Validate a PS3Native game profile without third-party dependencies."""

import json
import re
import sys
from pathlib import Path

TITLE_ID = re.compile(r"^[A-Z]{4}[0-9]{5}$")
SHA256 = re.compile(r"^[a-f0-9]{64}$")
STATUSES = {"research", "boots", "menus", "gameplay", "playable", "complete"}
FORMATS = {"disc", "psn"}


def validate(path: Path) -> list[str]:
    errors: list[str] = []
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - CLI should report parse failures plainly
        return [f"invalid JSON: {exc}"]

    if not isinstance(profile, dict):
        return ["profile root must be an object"]

    required = ["schemaVersion", "titleId", "region", "appVersion", "format", "executables", "engine", "status"]
    for key in required:
        if key not in profile:
            errors.append(f"missing required field: {key}")

    if profile.get("schemaVersion") != 1:
        errors.append("schemaVersion must be 1")
    if not TITLE_ID.match(str(profile.get("titleId", ""))):
        errors.append("titleId must look like BLES00758")
    if profile.get("format") not in FORMATS:
        errors.append(f"format must be one of {sorted(FORMATS)}")
    if profile.get("status") not in STATUSES:
        errors.append(f"status must be one of {sorted(STATUSES)}")

    executables = profile.get("executables")
    if not isinstance(executables, list) or not executables:
        errors.append("executables must be a non-empty array")
    else:
        for index, executable in enumerate(executables):
            if not isinstance(executable, dict):
                errors.append(f"executables[{index}] must be an object")
                continue
            if not executable.get("path"):
                errors.append(f"executables[{index}].path is required")
            if not SHA256.match(str(executable.get("sha256", ""))):
                errors.append(f"executables[{index}].sha256 must be lowercase SHA-256")

    engine = profile.get("engine")
    if not isinstance(engine, dict):
        errors.append("engine must be an object")
    else:
        if not isinstance(engine.get("abi"), int) or engine["abi"] < 1:
            errors.append("engine.abi must be a positive integer")
        if not engine.get("ps3recompCommit"):
            errors.append("engine.ps3recompCommit is required")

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
