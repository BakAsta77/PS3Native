"""Compile lifted guest C/C++ into an arm64 iOS guest.dylib.

Uses bundled/system LLVM clang + lld (darwin flavor) with small .tbd
stubs, so Windows/Linux need no Apple SDK or Xcode. The dylib carries
an ad-hoc signature (lld -adhoc_codesign); external signing apps
(Impactor, Sideloadly, AltStore, ESign) replace it with the user's
team signature. PS3Native itself never signs or handles Apple IDs.
"""
from __future__ import annotations

import shutil
import subprocess
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
STUBS = [APP_DIR / "stubs" / "libSystem.tbd", APP_DIR / "stubs" / "libc++.tbd"]


def find_tool(names: list[str]) -> str | None:
    for name in names:
        hit = shutil.which(name)
        if hit:
            return hit
        for cand in (APP_DIR / "tools" / name, APP_DIR / "tools" / f"{name}.exe",
                     Path(r"C:\Program Files\LLVM\bin") / f"{name}.exe",
                     Path(r"C:\Program Files (x86)\LLVM\bin") / f"{name}.exe"):
            if cand.is_file():
                return str(cand)
    return None


def doctor() -> dict:
    clang = find_tool(["clang"])
    lld = find_tool(["ld64.lld", "lld"])
    return {
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "clang": clang,
        "lld": lld,
        "ready": bool(clang and lld),
        "hint": None if clang and lld else
        "Install LLVM: Windows run  winget install LLVM.LLVM  then reopen. "
        "Linux: sudo apt install clang lld. No Apple software needed.",
    }


def _run(argv: list[str], log) -> None:
    log("$ " + " ".join(argv))
    proc = subprocess.run(argv, capture_output=True, text=True, creationflags=_NO_WINDOW)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-4000:]
        raise RuntimeError(
            f"command failed ({proc.returncode}): {argv[0]}\n{tail}")


def compile_guest(sources: list[Path], out_dylib: Path,
                  min_ios: str = "17.0", jobs: int = 1,
                  include_dirs: list[Path] | None = None,
                  log=print) -> Path:
    """Compile sources (serial: guest chunks are memory-heavy, parallel
    clang OOM-killed on 6 GB) and link guest.dylib with ad-hoc signature
    area for external signers. `jobs` is accepted for API stability;
    values >1 are clamped to serial until chunk sizes shrink."""
    if not sources:
        raise ValueError("compile_guest: no sources given")
    missing = [str(s) for s in sources if not Path(s).is_file()]
    if missing:
        raise ValueError(f"compile_guest: missing source(s): {missing}")
    if jobs != 1:
        log(f"[compile] jobs={jobs} requested; staying serial (low memory)")
    info = doctor()
    if not info["ready"]:
        raise RuntimeError(info["hint"])
    out_dylib.parent.mkdir(parents=True, exist_ok=True)
    obj_dir = out_dylib.parent / "obj"
    obj_dir.mkdir(parents=True, exist_ok=True)
    includes = [f"-I{APP_DIR / 'stubs' / 'include'}"] + [f"-I{d}" for d in (include_dirs or [])]
    objects: list[Path] = []
    for index, src in enumerate(sources):
        # Index prefix: lifted chunks in different dirs can share a stem;
        # stem-only names silently overwrote each other's objects.
        obj = obj_dir / f"{index:04d}-{src.stem}.o"
        argv = [info["clang"], "-target", f"arm64-apple-ios{min_ios}",
                "-O2", *includes, "-c", str(src), "-o", str(obj)]
        _run(argv, log)
        objects.append(obj)
    lld = info["lld"]
    argv = ([] if "ld64" in Path(lld).name else ["-flavor", "darwin"])
    argv = [lld, *argv, "-dylib", "-arch", "arm64",
            "-platform_version", "ios", min_ios, min_ios,
            "-adhoc_codesign", "-install_name", "@rpath/guest.dylib",
            "-o", str(out_dylib),
            *[str(o) for o in objects],
            *[str(s) for s in STUBS]]
    _run(argv, log)
    log(f"guest.dylib: {out_dylib} ({out_dylib.stat().st_size} bytes)")
    return out_dylib


if __name__ == "__main__":
    demo = APP_DIR / "demo" / "guest_demo.c"
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else APP_DIR / "output" / "guest.dylib"
    print(doctor())
    compile_guest([demo], out)
