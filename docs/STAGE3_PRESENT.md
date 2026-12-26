# Stage 3 present: game screen on device (2026-12-26)

Goal: ONE candidate for the next device test where the game screen
shows. Decision: **shell-side present** — the guest renders into a
BGRA8 framebuffer it owns (`app/guest_present.c`, a software
`rsx_backend`), the shell blits the front buffer
(`templates/ios-app/GameScreenView.swift`). The upstream Metal
backend is not usable on iOS as-is; audit below.

## Audit: upstream `rsx_metal_backend.m` (5,557 lines) on iOS

- Init API is `rsx_metal_backend_init(u32 w, u32 h, const char *title)`
  / `rsx_metal_backend_present(void)` / `pump_messages` — same shape
  as the null/D3D12 backends, driven by the host frame clock.
- **No external layer.** On `TARGET_OS_IPHONE` init forces
  `s_headless = 1` and renders to an offscreen `MTLTexture`; there
  is no API to hand it the shell's `CAMetalLayer`. Windowed mode is
  AppKit (`NSWindow`/`NSApplication`, `#if !TARGET_OS_IPHONE`), the
  host-surface mode is macOS bootstrap/IOSurface IPC. One
  `static NSWindow *s_window` is not even guarded.
- **BC textures abort on A14.** `texfmt_to_metal()` and
  `eng_pixel_format()` return `MTLPixelFormatBC1/2/3_RGBA`
  unconditionally for DXT1/3/5. A14 (Apple7) has no BC sampling
  (iOS BC starts at A17 Pro / Apple9); descriptor validation aborts
  the process — the known upstream shell crash. No ASTC path, no
  CPU DXT decode in the backend.
- **No guest shaders without glslang + spirv-cross.**
  `rsx_shader_msl.cpp` compiles to a stub unless
  `PS3RECOMP_HAVE_MSL_TRANSLATION`; then
  `rsx_hlsl_to_msl_available()` is 0, `s_guest_shaders` is 0, and
  the draw engine's `eng_pipeline_create()` returns 0 for every
  draw (engine is the Metal backend's default) — black screen.
  `PS3RECOMP_RSX_ENGINE=vtable` falls back to a built-in
  fixed-function shader: MVP from vertex-constant rows 0..3,
  diffuse colour only, textures bound only on the guest-shader
  path.
- **Cannot compile here.** The guest build is clang + stub headers,
  no Apple SDK. The `.m` needs Metal/QuartzCore/Foundation/dispatch/
  IOSurface declarations with exact enum values and ObjC runtime
  linkage; hand-writing that stub SDK is large and silently wrong
  if any value drifts. It also needs source patches (external
  layer, BC gate, NSWindow guard) — i.e. a forked copy to maintain.

Future Metal route, when guest shaders are the goal: build
glslang + spirv-cross for arm64 iOS (or translate HLSL→MSL
directly), patch/fork the backend for an external `CAMetalLayer`
(or upstream that API), gate BC behind a device check with
DXT→ASTC transcode (planner in `TextureFormats.swift`), and compile
the `.m` where a real SDK exists. The frame ABI below is the seam
it plugs into.

## What shipped instead

`app/guest_present.c` registers the `rsx_backend` vtable and
rasterises on CPU into a triple-buffered 1280×720 BGRA8
framebuffer:

- clear (per-channel), depth test/mask, colour mask, alpha test,
  scissor, blending (GL factor/equation enums);
- position = attribute 0 × vertex-constant rows 0..3 (identity if
  zero — same MVP heuristic as the Metal built-in shader), then
  RSX viewport scale/offset rescaled to the framebuffer;
- colour = attribute 3 interpolated (perspective-correct);
- texture = lowest enabled unit, texcoord0, modulated by colour.
  Uncompressed via upstream `rsx_texture_decode` (deswizzle,
  channel order, CONTROL1 crossbar); DXT1/3/5 CPU-decoded here.
  8-entry decode cache keyed by offset/format/rect/crossbar +
  sampled checksum (animated textures re-decode);
- indexed draws (u16/u32 index array, Metal backend's decoding),
  all primitive types incl. lines/points;
- per-frame pixel budget (9×720p) so a heavy frame drops draws
  instead of wedging the FIFO/frame-clock thread;
- publish = rotate buffers + bump counter; no-op when nothing was
  drawn, so flip-path and host-present calls can both fire.
  Periodic `[present] frame N draws … centre BGRA …` log line.

Shell: `GuestLoader` dlsyms `ps3native_guest_frame_*`;
`GameScreenView` uploads the front buffer to a shared
`bgra8Unorm` texture only when the counter moves and letterboxes
it. Panel appears in `ContentView` when the guest exports the ABI.

Wiring: `runtime_link.runtime_sources()` appends
`app/guest_present.c` (no pipeline change needed for sources).
The entry shim / frame clock must call, in `app/pipeline.py`
(parent-owned):

```c
int  ps3native_present_init(uint32_t width, uint32_t height);
void ps3native_present_frame(void);
```

`ps3native_present_init(1280, 720)` once before the frame clock
drains the FIFO (after or instead of `rsx_null_backend_init` — it
replaces the vtable registration), and `ps3native_present_frame()`
at each flip boundary where `rsx_null_backend_present()` would be
called. Both are safe to call redundantly.

## Proven here vs device-only

Proven on this machine:

- Host harness (`tests/guest_present_harness.c`) linking the real
  backend + upstream vertex-fetch/texture-layout: blue clear,
  DXT1 textured quad, indexed green triangle, MVP scaling, publish
  counter/no-op publish, frame carry-forward — all pass.
- `guest_present.c` compiles for `arm64-apple-ios17.0` with the
  guest stub headers and runtime include dirs.
- Runtime-link selection tests updated; present source appended.

Device-only (next test checklist):

1. PLAY → game screen panel appears; `[present] software RSX
   backend up` + `[present] frame 1 …` in the log.
2. Clear colour / menu geometry visible, letterboxed 16:9, not
   stretched; textured areas recognisable (DXT decode).
3. Frame counter advancing (log every 300 frames); no wedge when
   the game reaches 3D (pixel-budget drops are logged, not fatal).
4. Swift shell compiles in CI (`shell-ios.yml`) — Swift cannot be
   compiled on the builder; GameScreenView/GuestLoader/
   TextureFormats changes are static-audited only.

Known limits: no guest VP/FP (fixed-function only — geometry whose
vertex program does more than an MVP in constants 0..3 will be
misplaced), one texture unit, no stencil/culling, nearest sampling,
720p fixed framebuffer, software fill rate. All are Metal-backend
territory once the shader translator exists.
