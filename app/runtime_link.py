"""Select the ps3recomp runtime sources linked into guest.dylib (stage 1).

The guest dylib currently contains only lifted PPU/SPU code, so every
runtime symbol it references (vm_*, ps3_hle_call, lv2_syscall, spu_*,
cell*, sceNp*, sys*, ...) is undefined at dlopen.  This module is the
single place that decides which upstream translation units join the
lifted code in the one arm64 iOS dylib.  It only *lists* files; the
caller compiles them (guest_build.compile_guest).

Selection mirrors upstream's own build (ps3recomp CMakeLists.txt
``ps3recomp_runtime`` static library + templates/project per-game
scaffold), with the iOS deviations documented below.  ``tools_root``
is the pinned ps3recomp checkout root (the directory containing
``libs/``, ``runtime/`` and ``include/``), as returned by
pipeline.find_ps3recomp().

Included, mirroring upstream CMake:

* HLE libraries: ``libs/{system,filesystem,input,audio,video,network,
  spurs,sync,codec,font,misc,hardware}/**/*.c`` (GLOB_RECURSE, so e.g.
  libs/network/psnr/psnr.c is in), plus ``runtime/diag/**/*.c``.
* Runtime core: ``runtime/**/*.c`` and ``runtime/**/*.cpp``.
* Explicit additions upstream makes outside the globs:
  ``libs/video/rsx_shader_msl.cpp`` (compiles to a stub without
  PS3RECOMP_HAVE_MSL_TRANSLATION, i.e. no glslang/spirv-cross needed)
  and ``third_party/at3_stub/at3_stub.c`` (the ATRAC stub selected by
  PS3RECOMP_ATRAC_LGPL=OFF; the LGPL at3_standalone decoder is never
  selected).
* Per-game scaffold (templates/project/CMakeLists.txt), compiled
  against this game's lifted ppu_recomp.h:
  ``runtime/ppu/{ppu_loader,ppu_hle,ppu_fs,ppu_sysprx}.cpp``.
* ``runtime/spu/spu_dispatch_mt.c``: excluded from upstream's runtime
  library because its __attribute__((musttail)) dispatch must be built
  by clang inside the game build; our guest build is that build.
  Lifted SPU TUs additionally need SPU_RUNTIME_DEFINES (below).

Excluded, with reasons:

* ``**/tests/**`` -- test harnesses; they define their own main() and
  include per-game generated headers a plain library build lacks.
* ``runtime/host/**`` and any ``host_*`` source -- desktop host
  programs (host_main/host_posix/host_stubs: window, present loop,
  backend selection) and host_fiber_aarch64.c, which is only valid
  paired with its .S assembly under the opt-in
  PS3RECOMP_FIBER_BACKEND=aarch64.  The iOS shell is the host; stage 1
  keeps cellFiber on its default ucontext path.  (Whether iOS
  libSystem's ucontext routines are usable is a later-stage question;
  if not, host_fiber_aarch64.c+.S come back as a pair with
  PS3RECOMP_FIBER_HOST_AARCH64=1.)
* ``libs/video/rsx_d3d12*`` -- Windows D3D12 backend.  Off Windows the
  file is only four stub entry points, referenced solely by the
  excluded runtime/host/host_main.c, so dropping it leaves no dangling
  reference from the included set.
* ``libs/video/rsx_vulkan*`` and ``libs/video/rsx_shader_spirv.cpp``
  -- opt-in Vulkan backend (upstream filters it out of the library
  unless PS3RECOMP_RSX_VULKAN=ON); needs Vulkan headers and a window.
  Its entry points are referenced only by excluded host code.
* ``libs/video/rsx_metal_backend.m`` -- Objective-C Metal backend,
  added by upstream only on Apple hosts.  Audited for iOS
  2026-12-26 (docs/STAGE3_PRESENT.md): not usable as-is -- init
  forces headless offscreen on TARGET_OS_IPHONE (no external
  CAMetalLayer API), an unguarded ``NSWindow*`` and AppKit import,
  BC1/2/3 handed to Metal unconditionally (validation abort on
  A14), every draw-engine draw dropped without the
  glslang/spirv-cross translator, and no Apple SDK in this build to
  compile the .m against.  Stage 3 instead links our own software
  present backend (``app/guest_present.c``, appended by
  runtime_sources() below): it registers the rsx_backend vtable,
  rasterises fixed-function + DXT-decoded textures into a BGRA8
  framebuffer, and the shell blits the front buffer.  The null
  backend stays included as the headless fallback the entry shim
  may still init first; present_init replaces its registration.
* ``runtime/ppu/**`` other than the four scaffold files -- same
  per-game/generated-header reason as tests.

Kept despite the name: ``runtime/platform/win32_compat.c``.  Its whole
body is ``#ifndef _WIN32``: it is the POSIX implementation of the
Win32-shaped API the runtime is written against (threads, events,
VirtualAlloc/VirtualProtect, exception-filter dispatcher) and upstream
compiles it on every POSIX host.  Excluding it would reintroduce
undefined symbols, not remove Windows code.  Likewise
libs/codec/{ffmpeg_runtime,vdec_ffmpeg}.c and
libs/misc/osk_{native,headless}.c stay: without
PS3RECOMP_FFMPEG_RUNTIME / PS3RECOMP_NATIVE_OSK they compile to their
upstream stub/empty forms, which other included files reference.

SDL: off Windows, cellPad/cellAudio select their SDL2 backends
unconditionally, and iOS has no SDL2 in this build.  Our own no-device
shim (app/stubs/sdl_shim.c, header app/stubs/include/SDL2/SDL.h) is
NOT part of runtime_sources() -- it is not upstream code -- but the
caller must link it too, or the SDL_* symbols are undefined again.
Use runtime_sources_with_shim() for the complete list.  Stage 3:
the shim is backed by the shell host bridge
(app/stubs/include/ps3native_host_bridge.h) -- GameController +
touch HUD in, AVAudioEngine audio ring out.  Until the shell
attaches it keeps the honest no-device fallback: no controllers,
audio open fails (cellAudio then continues silently and its mixer
paces on the clock), no events, no keyboard.
"""
from __future__ import annotations

from pathlib import Path

APP_DIR = Path(__file__).resolve().parent

# Our SDL2 shell-bridge shim; see module docstring.  Its header lives in
# app/stubs/include/SDL2/SDL.h, reached via runtime_include_dirs().
SDL_SHIM_SOURCE = APP_DIR / "stubs" / "sdl_shim.c"
STUB_INCLUDE_DIR = APP_DIR / "stubs" / "include"

# Our stage-3 present backend (app/guest_present.c/.h): software
# rsx_backend + BGRA8 framebuffer the shell blits.  Not upstream
# code, but runtime_sources() appends it so the pipeline's existing
# source list picks it up with no pipeline change; the entry shim
# only has to call ps3native_present_init/frame (guest_present.h).
PRESENT_SOURCE = APP_DIR / "guest_present.c"

# Our case-insensitive path resolver (app/guest_casefs.c/.h): disc
# trees carry uppercase names (D00.BIN), titles open lowercase
# (d00.bin), iOS container APFS is case-sensitive.  Hooked from the
# pipeline-patched sys_fs.c fallback all three translators call.
CASEFS_SOURCE = APP_DIR / "guest_casefs.c"

# HLE library directories, in upstream CMake order.
HLE_LIB_DIRS = (
    "system", "filesystem", "input", "audio", "video", "network",
    "spurs", "sync", "codec", "font", "misc", "hardware",
)

# Files upstream adds explicitly rather than globbing, plus the
# per-game scaffold and the musttail SPU dispatcher.  All must exist:
# a missing one means the pinned tree is not what this selection was
# written against, and silently linking without it would surface as
# undefined symbols on device instead of an error here.
EXPLICIT_SOURCES = (
    "libs/video/rsx_shader_msl.cpp",
    "third_party/at3_stub/at3_stub.c",
    "runtime/ppu/ppu_loader.cpp",
    "runtime/ppu/ppu_hle.cpp",
    "runtime/ppu/ppu_fs.cpp",
    "runtime/ppu/ppu_sysprx.cpp",
    "runtime/spu/spu_dispatch_mt.c",
)

# (basename prefix, reason) for sources the globs would otherwise take.
EXCLUDED_BASENAME_PREFIXES = (
    ("rsx_d3d12", "Windows D3D12 backend; off-Windows stub entry "
                  "points are referenced only by excluded host code"),
    ("rsx_vulkan", "opt-in Vulkan backend; needs Vulkan headers/window"),
    ("rsx_metal_backend", "Objective-C Metal backend; shell stage"),
    ("host_", "desktop host program / opt-in host-fiber pair; "
              "the iOS shell is the host"),
)
EXCLUDED_BASENAMES = {
    "rsx_shader_spirv.cpp": "HLSL->SPIR-V companion of the excluded "
                            "Vulkan backend",
}

# Preprocessor defines for every runtime TU, as bare NAME[=value]
# strings (the caller prefixes "-D").  Deliberately NOT defined:
# PS3RECOMP_HAVE_MSL_TRANSLATION (rsx_shader_msl.cpp stays a stub),
# PS3RECOMP_FFMPEG_RUNTIME (no FFmpeg headers/library on iOS),
# PS3RECOMP_NATIVE_OSK[_HEADLESS] (no native OSK host yet),
# PS3RECOMP_RSX_VULKAN, PS3RECOMP_FIBER_HOST_AARCH64 (see host_*
# exclusion above).
RUNTIME_DEFINES = [
    # Upstream CMake defines this on every non-Windows host: dladdr /
    # Dl_info and friends are hidden without it on glibc, and it is
    # what upstream's Apple builds are compiled with too.
    "_GNU_SOURCE",
    # cellPad's keyboard source: on __APPLE__ it defaults to the macOS
    # CGEventSourceKeyState + NSApplication.isActive path, neither of
    # which exists on iOS.  This selects the SDL keyboard source
    # instead, which our shim answers honestly: no focus, no keys.
    "PS3RECOMP_PAD_KEYBOARD_SDL=1",
]

# Extra defines for lifted SPU translation units only (upstream
# templates/project scopes SPU_USE_DISPATCH_MT to SPU_SOURCES): routes
# SPU indirect-branch dispatch in the generated spu_recomp.h through
# spu_indirect_branch_mt (runtime/spu/spu_dispatch_mt.c, included
# above) so guest loops do not grow the host stack per iteration.
SPU_RUNTIME_DEFINES = [
    "SPU_USE_DISPATCH_MT",
]


def _validate_root(tools_root: Path) -> Path:
    root = Path(tools_root)
    if not root.is_dir():
        raise FileNotFoundError(
            f"ps3recomp tools root not found: {root} "
            "(expected the pinned ps3recomp checkout containing "
            "libs/, runtime/ and include/)")
    missing = [rel for rel in
               ("include", "runtime", "runtime/diag", "runtime/ppu",
                "runtime/spu", "runtime/memory", "runtime/syscalls",
                "runtime/platform", "runtime/prx",
                "third_party/at3_stub")
               + tuple(f"libs/{d}" for d in HLE_LIB_DIRS)
               if not (root / rel).is_dir()]
    if missing:
        raise FileNotFoundError(
            f"ps3recomp tools root {root} is missing expected "
            f"directories: {', '.join(missing)}")
    return root


def _excluded(rel: Path) -> bool:
    """True if a globbed source is excluded (reasons in docstring)."""
    parts = rel.parts
    if "tests" in parts:
        return True
    if parts[:2] == ("runtime", "host"):
        return True
    # runtime/ppu is per-game scaffold territory; the four scaffold
    # files come back through EXPLICIT_SOURCES.
    if parts[:2] == ("runtime", "ppu"):
        return True
    # spu_dispatch_mt.c is excluded from the runtime-core glob exactly
    # as upstream excludes it from the library, then added back
    # explicitly as part of the game (guest) build.
    if rel.as_posix() == "runtime/spu/spu_dispatch_mt.c":
        return True
    if rel.name in EXCLUDED_BASENAMES:
        return True
    return any(rel.name.startswith(prefix)
               for prefix, _reason in EXCLUDED_BASENAME_PREFIXES)


def runtime_sources(tools_root: Path) -> list[Path]:
    """Upstream runtime sources for guest.dylib, deterministically
    sorted by path relative to tools_root, plus our stage-3 present
    backend (PRESENT_SOURCE) appended last so upstream object
    indices stay stable.  Does not include our SDL shim; see
    runtime_sources_with_shim()."""
    root = _validate_root(tools_root)
    selected: set[Path] = set()

    root_resolved = root.resolve()

    def add_glob(base: Path, patterns: tuple[str, ...]) -> None:
        for pattern in patterns:
            for path in base.rglob(pattern):
                if path.is_symlink():
                    # A symlinked TU silently links code from outside
                    # the pinned tree; refuse rather than follow.
                    raise FileNotFoundError(
                        f"ps3recomp runtime source is a symlink: {path}")
                if path.is_file():
                    if root_resolved not in path.resolve().parents:
                        raise FileNotFoundError(
                            f"ps3recomp runtime source escapes tree: {path}")
                    rel = path.relative_to(root)
                    if not _excluded(rel):
                        selected.add(rel)

    for lib in HLE_LIB_DIRS:
        add_glob(root / "libs" / lib, ("*.c",))
    add_glob(root / "runtime" / "diag", ("*.c",))
    add_glob(root / "runtime", ("*.c", "*.cpp"))

    missing = [rel for rel in EXPLICIT_SOURCES
               if not (root / rel).is_file()
               or (root / rel).is_symlink()]
    if missing:
        raise FileNotFoundError(
            f"ps3recomp tools root {root} is missing expected "
            f"runtime sources: {', '.join(missing)}")
    selected.update(Path(rel) for rel in EXPLICIT_SOURCES)

    if not PRESENT_SOURCE.is_file():
        raise FileNotFoundError(
            f"present backend missing: {PRESENT_SOURCE}")
    if not CASEFS_SOURCE.is_file():
        raise FileNotFoundError(
            f"casefs resolver missing: {CASEFS_SOURCE}")
    return [root / rel
            for rel in sorted(selected, key=lambda p: p.as_posix())] \
        + [PRESENT_SOURCE, CASEFS_SOURCE]


def runtime_sources_with_shim(tools_root: Path) -> list[Path]:
    """runtime_sources() plus our SDL2 no-device shim -- the complete
    runtime list to compile into guest.dylib alongside lifted code."""
    if not SDL_SHIM_SOURCE.is_file():
        raise FileNotFoundError(f"SDL shim missing: {SDL_SHIM_SOURCE}")
    return runtime_sources(tools_root) + [SDL_SHIM_SOURCE]


def runtime_include_dirs(tools_root: Path) -> list[Path]:
    """Include directories for compiling the runtime (and lifted code
    against it), in search order.  The caller adds the per-game
    recompiled directory (ppu_recomp.h / spu_recomp.h) itself.

    Mirrors upstream: the runtime library's PRIVATE dirs (libs/*,
    runtime/spu, include) plus the per-game template's dirs
    (runtime/{ppu,memory,syscalls,platform}, libs/video).  Two
    additions: our stub include dir first (SDL2/SDL.h shim header and
    the minimal libc headers must win -- there is no Apple SDK in
    this build), and libs/hardware + runtime + runtime/diag +
    runtime/prx, which upstream omits only because its TUs reach
    those headers by relative quote-include; bare-name includes from
    other TUs (e.g. lifted code) need them on the path.  No header
    basename collisions exist across these dirs in the pinned tree
    (the only duplicate, spu_recomp.h, lives under tests/)."""
    root = _validate_root(tools_root)
    rel_dirs = (
        ["include"]
        + [f"libs/{d}" for d in HLE_LIB_DIRS]
        + ["runtime/spu", "runtime/ppu", "runtime/memory",
           "runtime/syscalls", "runtime/platform", "runtime/diag",
           "runtime/prx", "runtime"]
    )
    dirs = [STUB_INCLUDE_DIR]
    seen = {STUB_INCLUDE_DIR}
    for rel in rel_dirs:
        path = root / rel
        if not path.is_dir():
            # Silently dropping an include dir turns a wrong/incomplete
            # tree into confusing missing-header compile errors (or,
            # worse, a same-named stub header winning).
            raise FileNotFoundError(
                f"ps3recomp include dir missing: {path}")
        if path not in seen:
            seen.add(path)
            dirs.append(path)
    return dirs
