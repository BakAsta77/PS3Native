"""Compile lifted guest C/C++ into an arm64 iOS guest.dylib.

Uses bundled/system LLVM clang + lld (darwin flavor) with small .tbd
stubs, so Windows/Linux need no Apple SDK or Xcode. The dylib carries
an ad-hoc signature (lld -adhoc_codesign); external signing apps
(Impactor, Sideloadly, AltStore, ESign) replace it with the user's
team signature. PS3Native itself never signs or handles Apple IDs.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait as _wait_futures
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
        proc = subprocess.run(argv, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              creationflags=_NO_WINDOW)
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


def hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


_HEADER_SUFFIXES = {".h", ".hh", ".hpp", ".hxx", ".inl", ".inc", ".def"}


def headers_fingerprint(include_dirs) -> str:
    """Content hash of every header reachable from include dirs.

    A same-size header edit (struct layout!) previously kept cached
    objects because only source size+mtime were keyed.  Extensionless
    files count too (C++ stdlib stub headers: <algorithm>, <string>).
    """
    h = hashlib.sha256()
    seen = set()
    for base in include_dirs or []:
        base = Path(base)
        h.update(f"dir:{base}\0".encode())
        if not base.is_dir():
            h.update(b"missing\0")
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            if path.suffix.lower() not in _HEADER_SUFFIXES and path.suffix:
                continue
            rel = path.relative_to(base).as_posix()
            if (str(base), rel) in seen:
                continue
            seen.add((str(base), rel))
            h.update(rel.encode() + b"\0")
            h.update(hash_file(path).encode() + b"\0")
    return h.hexdigest()


_TOOLCHAIN_CACHE: dict = {}


def toolchain_fingerprint(info: dict | None = None) -> str:
    """clang/lld identity: path + --version + size/mtime.

    Upgrading LLVM previously reused objects built by the old
    compiler.  Version output is cached per process.
    """
    info = info or doctor()
    key = (info.get("clang"), info.get("lld"))
    if key in _TOOLCHAIN_CACHE:
        return _TOOLCHAIN_CACHE[key]
    h = hashlib.sha256()
    for tool in key:
        h.update(f"{tool}\0".encode())
        if not tool:
            continue
        try:
            st = Path(tool).stat()
            h.update(f"{st.st_size}:{st.st_mtime_ns}\0".encode())
        except OSError:
            pass
        try:
            proc = subprocess.run(
                [tool, "--version"], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=15,
                creationflags=_NO_WINDOW)
            h.update((proc.stdout or proc.stderr or "").encode())
        except Exception:
            pass
    _TOOLCHAIN_CACHE[key] = h.hexdigest()
    return _TOOLCHAIN_CACHE[key]


def compile_fingerprint(sources, include_dirs, source_flags,
                        opt="-O1", min_ios="17.0", info=None) -> str:
    """Everything that can change guest.dylib bytes.

    Source *contents* (not size/mtime), headers, per-source defines,
    include order, stub libraries, and toolchain identity.
    """
    h = hashlib.sha256()
    h.update(f"opt={opt} ios={min_ios}\0".encode())
    h.update(toolchain_fingerprint(info).encode() + b"\0")
    inc = [APP_DIR / "stubs" / "include"] + [Path(d) for d in
                                             (include_dirs or [])]
    h.update(headers_fingerprint(inc).encode() + b"\0")
    for stub in STUBS:
        h.update(f"stub:{stub.name}:".encode())
        h.update((hash_file(stub) if stub.is_file()
                  else "missing").encode() + b"\0")
    extra = {str(Path(k).resolve()): list(v)
             for k, v in (source_flags or {}).items()}
    for src in sources:
        src = Path(src)
        h.update(f"src:{src.resolve()}\0".encode())
        h.update((hash_file(src) if src.is_file()
                  else "missing").encode() + b"\0")
        h.update(json.dumps(extra.get(str(src.resolve()), []))
                 .encode() + b"\0")
    return h.hexdigest()


def compile_guest(sources: list[Path], out_dylib: Path,
                  min_ios: str = "17.0", jobs: int | None = None,
                  opt: str = "-O1",
                  include_dirs: list[Path] | None = None,
                  source_flags: dict | None = None,
                  log=print, cancel_token=None) -> Path:
    """Compile sources in parallel (auto jobs, RAM-guarded) and link
    guest.dylib with ad-hoc signature area for external signers.
    Default -O1 for fast iteration; pass opt="-O2" for final builds.
    Objects are cached by content: source/header/define/stub/
    toolchain fingerprint in the compile stamp, so resumes only
    rebuild what actually changed (same-size edits included)."""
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
    # Lifted/runtime code type-puns guest memory (strict-aliasing
    # UB), relies on signed wraparound, and guest FP must not be
    # FMA-contracted: all three change semantics under -O1+.
    flags = ["-target", f"arm64-apple-ios{min_ios}", opt,
             "-fno-exceptions", "-fno-rtti", "-fno-strict-aliasing",
             "-fwrapv", "-ffp-contract=off", "-w", *includes]
    # Cache identity is content, not timestamps: source bytes,
    # headers, defines, stubs and toolchain (compile_fingerprint).
    # Fresh zip extraction changing mtimes no longer invalidates,
    # and a same-size source/header edit no longer slips through.
    extra = {str(Path(k).resolve()): list(v)
             for k, v in (source_flags or {}).items()}
    global_fp = compile_fingerprint(
        [], include_dirs, {}, opt=opt, min_ios=min_ios, info=info)
    stamp_path = obj_dir / "compile-stamp.json"
    try:
        stamp = json.loads(stamp_path.read_text(encoding="utf-8"))
    except Exception:
        stamp = {}
    if not isinstance(stamp, dict) \
            or not isinstance(stamp.get("entries"), dict):
        stamp = {"entries": {}}
    entries = stamp["entries"] if stamp.get("fingerprint") == global_fp \
        else {}
    entries = {k: v for k, v in entries.items() if isinstance(v, dict)}

    def write_stamp() -> None:
        tmp = stamp_path.with_name(
            f".compile-stamp.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(
            {"version": 2, "fingerprint": global_fp, "flags": flags,
             "entries": entries}, indent=2), encoding="utf-8")
        tmp.replace(stamp_path)

    plan = []  # (index, src, obj, cached, src_sha)
    for index, src in enumerate(sources):
        obj = obj_dir / f"{index:04d}-{src.stem}.o"
        src_sha = hash_file(src)
        entry = entries.get(obj.name, {})
        cached = (obj.is_file() and not obj.is_symlink()
                  and obj.stat().st_size > 0
                  and entry.get("src") == str(src)
                  and entry.get("src_sha256") == src_sha
                  and entry.get("extra", []) == extra.get(str(src), [])
                  and entry.get("obj_sha256") == hash_file(obj))
        plan.append((index, src, obj, cached, src_sha))
    # Prune stamp entries for objects no longer in the plan.
    entries = {obj.name: entries[obj.name]
               for _i, _s, obj, cached, _h in plan
               if cached and obj.name in entries}
    todo = [item for item in plan if not item[3]]
    skipped = len(plan) - len(todo)
    log(f"[compile] {len(sources)} source(s), {opt}, {jobs} parallel job(s)"
        + (f", {skipped} cached object(s) skipped" if skipped else ""))
    objects = [obj for _, _, obj, _, _ in plan]
    if todo:
        started = time.monotonic()
        # Internal token: first compile failure kills the other
        # in-flight clangs (fail-fast) instead of letting every
        # queued chunk run to completion before reporting.
        internal = CancelToken()

        def build_one(item):
            index, src, obj, _, _sha = item
            if cancel_token is not None:
                cancel_token.check()
            internal.check()
            log(f"[compile] \u25b6 {index + 1}/{len(sources)} {src.name} \u2026")
            tmp_obj = obj.with_name(f".{obj.name}.{os.getpid()}.tmp")
            argv = [info["clang"], *flags, *extra.get(str(src), []),
                    "-c", str(src), "-o", str(tmp_obj)]
            try:
                proc = internal.run(argv)
                if proc.returncode != 0:
                    tail = (proc.stderr or proc.stdout or "").strip()[-4000:]
                    raise RuntimeError(
                        f"compile failed ({proc.returncode}): "
                        f"{src.name}\n{tail}")
                tmp_obj.replace(obj)
            except BaseException:
                tmp_obj.unlink(missing_ok=True)
                raise
            return item

        pool = ThreadPoolExecutor(max_workers=min(jobs, len(todo)))
        futures = {pool.submit(build_one, item): item for item in todo}
        pending = set(futures)
        try:
            while pending:
                if cancel_token is not None and cancel_token.cancelled:
                    internal.cancel()
                    raise BuildCancelled("build cancelled by user")
                done, pending = _wait_futures(pending, timeout=0.2)
                for fut in done:
                    index, src, obj, _, src_sha = fut.result()
                    entries[obj.name] = {
                        "src": str(src), "src_sha256": src_sha,
                        "obj_sha256": hash_file(obj),
                        "extra": extra.get(str(src), [])}
                    log(f"[compile] \u2713 {index + 1}/"
                        f"{len(sources)} {src.name} "
                        f"({time.monotonic() - started:.0f}s)")
        except BaseException:
            internal.cancel()  # kill in-flight, not just pending
            for fut in futures:
                fut.cancel()
            # Record any chunk that did finish before the failure.
            for fut, item in futures.items():
                if fut.done() and not fut.cancelled() \
                        and fut.exception() is None:
                    _i, src, obj, _c, src_sha = item
                    if obj.is_file():
                        entries[obj.name] = {
                            "src": str(src), "src_sha256": src_sha,
                            "obj_sha256": hash_file(obj),
                            "extra": extra.get(str(src), [])}
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
            # Persist completed chunks even on cancel/failure.
            try:
                write_stamp()
            except OSError:
                pass  # cache is an optimisation; never mask the error
    else:
        try:
            write_stamp()
        except OSError:
            pass
    lld = info["lld"]
    argv = ([] if "ld64" in Path(lld).name else ["-flavor", "darwin"])
    tmp_out = out_dylib.with_name(f".{out_dylib.name}.{os.getpid()}.tmp")
    argv = [lld, *argv, "-dylib", "-arch", "arm64",
            "-platform_version", "ios", min_ios, min_ios,
            "-adhoc_codesign", "-undefined", "dynamic_lookup",
            "-install_name", "@rpath/guest.dylib",
            "-o", str(tmp_out),
            *[str(o) for o in objects],
            *[str(s) for s in STUBS]]
    if cancel_token is not None:
        cancel_token.check()
    try:
        _run(argv, log, cancel_token=cancel_token)
        tmp_out.replace(out_dylib)
    except BaseException:
        tmp_out.unlink(missing_ok=True)
        raise
    log(f"guest.dylib: {out_dylib} ({out_dylib.stat().st_size} bytes)")
    return out_dylib

if __name__ == "__main__":
    demo = APP_DIR / "demo" / "guest_demo.c"
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else APP_DIR / "output" / "guest.dylib"
    print(doctor())
    compile_guest([demo], out)
