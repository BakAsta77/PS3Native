"""Compile lifted guest C/C++ into an arm64 iOS guest.dylib.

Uses bundled/system LLVM clang + lld (darwin flavor) with small .tbd
stubs, so Windows/Linux need no Apple SDK or Xcode. The dylib carries
an ad-hoc signature (lld -adhoc_codesign); external signing apps
(Impactor, Sideloadly, AltStore, ESign) replace it with the user's
team signature. PS3Native itself never signs or handles Apple IDs.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
import sys as _sys
if str(APP_DIR) not in _sys.path:
    _sys.path.insert(0, str(APP_DIR))
from cancel import BuildCancelled, CancelToken  # noqa: E402,F401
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


def _run(argv: list[str], log, cancel_token=None) -> None:
    log("$ " + shlex.join(argv))
    if cancel_token is not None:
        proc = cancel_token.run(argv)
    else:
        proc = subprocess.run(argv, capture_output=True, text=True, creationflags=_NO_WINDOW)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-4000:]
        raise RuntimeError(
            f"command failed ({proc.returncode}): {argv[0]}\n{tail}")


def _available_ram_gb() -> float | None:
    """Available RAM in GiB, or None if undetectable."""
    try:
        if os.name == "nt":
            class _MemStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong),
                            ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            status = _MemStatus(dwLength=ctypes.sizeof(_MemStatus))
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return status.ullAvailPhys / 2**30
            return None
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 2**20  # kB -> GiB
    except Exception:
        return None
    return None


def auto_jobs() -> int:
    """Parallel clang jobs: cores-1 capped at 8, ~1.2 GiB RAM per job."""
    jobs = min(max((os.cpu_count() or 2) - 1, 1), 8)
    ram = _available_ram_gb()
    if ram is not None:
        jobs = min(jobs, max(int(ram // 1.2), 1))
    return max(jobs, 1)


def compile_guest(sources: list[Path], out_dylib: Path,
                  min_ios: str = "17.0", jobs: int | None = None,
                  opt: str = "-O1",
                  include_dirs: list[Path] | None = None,
                  source_flags: dict | None = None,
                  log=print, cancel_token=None) -> Path:
    """Compile sources in parallel (auto jobs, RAM-guarded) and link
    guest.dylib with ad-hoc signature area for external signers.
    Default -O1 for fast iteration; pass opt="-O2" for final builds.
    Objects are cached: a source is skipped when its .o is newer than
    the source and the compile stamp (opt/flags/source size+mtime)
    matches, so resumes only rebuild what changed."""
    if cancel_token is not None:
        cancel_token.check()
    # Flag-injection guards: opt/min_ios/source_flags reach clang
    # argv directly; an opt like "-Xclang" + plugin or a source flag
    # like "-o<path>" must never be honoured from config/profile data.
    if opt not in ("-O0", "-O1", "-O2", "-O3", "-Os", "-Oz"):
        raise ValueError(f"compile_guest: unsupported opt {opt!r}")
    if not re.fullmatch(r"\d+\.\d+", str(min_ios)):
        raise ValueError(f"compile_guest: bad min_ios {min_ios!r}")
    for flags_for_src in (source_flags or {}).values():
        for flag in flags_for_src:
            if not re.fullmatch(
                    r"-D[A-Za-z_]\w*(=[A-Za-z0-9_.\-+/]*)?"
                    r"|-U[A-Za-z_]\w*"
                    r"|-std=(c|gnu)(\+\+)?[0-9a-z]+"
                    r"|-f(no-)?[a-z0-9][a-z0-9-]*", str(flag)):
                raise ValueError(
                    f"compile_guest: unsupported source flag {flag!r}")
    # Dedupe (same TU twice = duplicate symbols at link) and make
    # every path absolute so a source/object named "-something"
    # can never be parsed as a clang/lld flag.
    seen_src: set = set()
    unique_sources = []
    for src in sources:
        resolved = Path(src).resolve()
        if resolved not in seen_src:
            seen_src.add(resolved)
            unique_sources.append(resolved)
    sources = unique_sources
    out_dylib = Path(out_dylib).resolve()
    if not sources:
        raise ValueError("compile_guest: no sources given")
    missing = [str(s) for s in sources if not Path(s).is_file()]
    if missing:
        raise ValueError(f"compile_guest: missing source(s): {missing}")
    info = doctor()
    if not info["ready"]:
        raise RuntimeError(info["hint"])
    if jobs is None:
        jobs = auto_jobs()
    if isinstance(jobs, bool):
        raise ValueError("compile_guest: jobs must be an int")
    jobs = min(max(int(jobs), 1), 64)
    out_dylib.parent.mkdir(parents=True, exist_ok=True)
    obj_dir = out_dylib.parent / "obj"
    obj_dir.mkdir(parents=True, exist_ok=True)
    includes = [f"-I{APP_DIR / 'stubs' / 'include'}"] + [
        f"-I{Path(d).resolve()}" for d in (include_dirs or [])]
    missing_stubs = [str(t) for t in STUBS if not t.is_file()]
    if missing_stubs:
        raise RuntimeError(f"guest stub libraries missing: {missing_stubs}")
    # Lifted guest code uses no exceptions/RTTI (verified syntax-
    # check on real PPU/SPU chunks); -w silences warning spam.
    flags = ["-target", f"arm64-apple-ios{min_ios}", opt,
             "-fno-exceptions", "-fno-rtti", "-w", *includes]
    # NOTE: no header-mtime cache invalidation. Fresh zip extraction
    # gives bundled headers new mtimes, which used to invalidate every
    # cached object and force a full recompile. Source size+mtime in
    # the stamp entries is the cache key.
    stamp_path = obj_dir / "compile-stamp.json"
    try:
        stamp = json.loads(stamp_path.read_text(encoding="utf-8"))
    except Exception:
        stamp = {}
    if not isinstance(stamp, dict) \
            or not isinstance(stamp.get("entries"), dict) \
            or not isinstance(stamp.get("flags"), list):
        stamp = {"entries": {}, "flags": []}
    core_flags = [f for f in flags if not f.startswith("-I")]
    entries = stamp["entries"] if [f for f in stamp["flags"] if isinstance(f, str) and not f.startswith("-I")] == core_flags else {}

    # Per-source extra flags (runtime defines, SPU musttail): kept out
    # of core_flags so adding runtime sources does not invalidate the
    # cached lifted-guest objects; each stamp entry records its own.
    extra = {str(Path(k).resolve()): list(v)
             for k, v in (source_flags or {}).items()}
    plan = []  # (index, src, obj, cached)
    for index, src in enumerate(sources):
        obj = obj_dir / f"{index:04d}-{src.stem}.o"
        st = src.stat()
        entry = entries.get(obj.name, {})
        # Cache identity is the source itself (resolved path +
        # size + mtime_ns), not just index/stem: swapping in a
        # different same-stem source of the same size/mtime used
        # to reuse the wrong object.
        cached = (obj.is_file() and obj.stat().st_size > 0
                  and entry.get("obj_size") == obj.stat().st_size
                  and entry.get("src") == str(Path(src))
                  and entry.get("size") == st.st_size
                  and entry.get("mtime_ns") == st.st_mtime_ns
                  and entry.get("extra", []) == extra.get(str(Path(src)), []))
        plan.append((index, Path(src), obj, cached))
    todo = [item for item in plan if not item[3]]
    skipped = len(plan) - len(todo)
    log(f"[compile] {len(sources)} source(s), {opt}, {jobs} parallel job(s)"
        + (f", {skipped} cached object(s) skipped" if skipped else ""))
    objects = [obj for _, _, obj, _ in plan]
    if todo:
        started = time.monotonic()
        done_count = skipped

        def build_one(item):
            index, src, obj, _ = item
            if cancel_token is not None:
                cancel_token.check()
            log(f"[compile] \u25b6 {index + 1}/{len(sources)} {src.name} \u2026")
            argv = [info["clang"], *flags, *extra.get(str(src), []),
                    "-c", str(src), "-o", str(obj)]
            if cancel_token is not None:
                proc = cancel_token.run(argv)  # raises BuildCancelled
            else:
                proc = subprocess.run(argv, capture_output=True, text=True,
                                      creationflags=_NO_WINDOW)
            if proc.returncode != 0:
                tail = (proc.stderr or proc.stdout or "").strip()[-4000:]
                raise RuntimeError(
                    f"compile failed ({proc.returncode}): {src.name}\n{tail}")
            return item

        try:
            with ThreadPoolExecutor(
                    max_workers=min(jobs, len(todo))) as pool:
                futures = {pool.submit(build_one, item): item
                           for item in todo}
                try:
                    for fut in as_completed(futures):
                        index, src, obj, _ = fut.result()
                        done_count += 1
                        st = src.stat()
                        # Entries mutated only on this thread, so
                        # the stamp write below never races a worker.
                        entries[obj.name] = {
                            "src": str(src), "size": st.st_size,
                            "mtime_ns": st.st_mtime_ns,
                            "obj_size": obj.stat().st_size,
                            "extra": extra.get(str(src), [])}
                        log(f"[compile] \u2713 {index + 1}/"
                            f"{len(sources)} {src.name} "
                            f"({time.monotonic() - started:.0f}s)")
                except BaseException:
                    for fut in futures:
                        fut.cancel()  # pending never start
                    raise
        finally:
            # Persist completed chunks even on cancel/failure so a
            # resume skips them; atomic replace so a crash mid-write
            # cannot corrupt the cache index.
            stamp_tmp = stamp_path.with_suffix(".tmp")
            stamp_tmp.write_text(json.dumps(
                {"flags": flags, "entries": entries}, indent=2),
                encoding="utf-8")
            stamp_tmp.replace(stamp_path)
    lld = info["lld"]
    argv = ([] if "ld64" in Path(lld).name else ["-flavor", "darwin"])
    argv = [lld, *argv, "-dylib", "-arch", "arm64",
            "-platform_version", "ios", min_ios, min_ios,
            "-adhoc_codesign", "-undefined", "dynamic_lookup",
            "-install_name", "@rpath/guest.dylib",
            "-o", str(out_dylib),
            *[str(o) for o in objects],
            *[str(s) for s in STUBS]]
    if cancel_token is not None:
        cancel_token.check()
    _run(argv, log, cancel_token=cancel_token)
    log(f"guest.dylib: {out_dylib} ({out_dylib.stat().st_size} bytes)")
    return out_dylib


if __name__ == "__main__":
    demo = APP_DIR / "demo" / "guest_demo.c"
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else APP_DIR / "output" / "guest.dylib"
    print(doctor())
    compile_guest([demo], out)
