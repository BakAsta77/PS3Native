/* PS3Native guest present ABI (stage 3): guest framebuffer -> shell.
 *
 * The guest dylib renders into a host-memory BGRA8 framebuffer it owns
 * (app/guest_present.c, a software rsx_backend) and the iOS shell
 * blits the front buffer into its Metal view.  This header is the
 * contract between the three parties that touch it:
 *
 *   - the generated entry shim / frame clock (app/pipeline.py):
 *     ps3native_present_init() once before the frame clock starts
 *     draining the FIFO, ps3native_present_frame() at each guest flip
 *     boundary (where rsx_null_backend_present() would be called);
 *   - the shell (templates/ios-app/GuestLoader.swift +
 *     GameScreenView.swift): dlsym the ps3native_guest_frame_* symbols
 *     and upload ps3native_guest_frame_pixels() whenever
 *     ps3native_guest_frame_counter() changes;
 *   - a future Metal backend: same frame ABI, GPU-filled buffer.
 *
 * Why not upstream rsx_metal_backend.m in the guest (audit 2026-12-26)?
 * It is not usable on iOS as-is: init forces headless offscreen on
 * TARGET_OS_IPHONE (no external CAMetalLayer API), s_window is an
 * unguarded NSWindow*, texfmt_to_metal/eng_pixel_format hand BC1/2/3
 * to Metal unconditionally (validation abort on A14, the known
 * upstream shell crash), the draw-engine path drops every draw when
 * the glslang/spirv-cross translator is absent
 * (eng_pipeline_create returns 0 without guest shaders), and this
 * build has no Apple SDK, so compiling the .m would need hand-written
 * Metal/Foundation/QuartzCore stub headers with exact enum values.
 * The software backend below needs none of that, compiles and is
 * testable on the builder, and shows clear colour + fixed-function
 * textured geometry -- the game-screen candidate for the next device
 * test.  See docs/STAGE3_PRESENT.md.
 */
#ifndef PS3NATIVE_GUEST_PRESENT_H
#define PS3NATIVE_GUEST_PRESENT_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Register the present backend with the RSX command processor and
 * allocate the framebuffers (width/height 0 = 1280x720).  Replaces
 * any previously registered vtable backend (e.g. rsx_null_backend),
 * so call it after -- or instead of -- rsx_null_backend_init().
 * Idempotent: a second call keeps the existing buffers (a
 * different requested size is logged and ignored).  Returns 0
 * on success, -1 on allocation failure (no backend registered).
 *
 * On success it immediately publishes an initial dark "waiting"
 * frame (distinct slate, not black), so the shell has a visible
 * frame and frame_counter() >= 1 before the guest's first
 * clear/draw/flip -- a black screen then means the guest really
 * presented black, not that present never ran. */
int ps3native_present_init(uint32_t width, uint32_t height);

/* Publish at a guest flip boundary.  When something was
 * cleared/drawn (or a changed scanout was copied) since the last
 * publish, rotate the triple buffer and advance the counter.  A
 * clean flip does NOT advance it: the counter is the shell's
 * pixels-version, and bumping it on unchanged frames made the
 * shell re-upload the same frame every tick and inflated FPS.
 * Liveness of a static title is visible via guest flips/state,
 * not this counter.  Safe to call from both the flip path and the
 * host present path for one flip (serialised internally; the
 * second call is a clean no-op). */
void ps3native_present_frame(void);

/* --- shell frame ABI (dlsym'd by GuestLoader) ---------------------- */

/* Front buffer: width*height BGRA8 pixels, row stride width*4,
 * top row first.  NULL before ps3native_present_init().  The pointer
 * stays valid for the life of the process (buffers are never freed
 * or resized); contents change only at ps3native_present_frame(),
 * and the triple buffer means the shell's copy races at most with a
 * frame two publishes later. */
const void *ps3native_guest_frame_pixels(void);
uint32_t ps3native_guest_frame_width(void);
uint32_t ps3native_guest_frame_height(void);
/* Monotonic published-frame count; 0 = present not initialised,
 * >= 1 once ps3native_present_init() published the waiting frame,
 * then +1 per publish with new pixels (clean flips do not count). */
uint64_t ps3native_guest_frame_counter(void);
/* Boot diagnostics for the shell status line / entry heartbeat:
 * frames actually published with new pixels (waiting frame
 * included) and total backend draw calls seen.  Both 0 before
 * init; safe to call from any thread. */
uint64_t ps3native_guest_presented(void);
uint64_t ps3native_guest_draws(void);
uint64_t ps3native_guest_clears(void);
/* Scanout (NV3089 blit / CPU display-buffer) copies published. */
uint64_t ps3native_guest_blits(void);
/* Sampled nonzero-RGB pixels in last published back buffer. */
uint64_t ps3native_guest_nonzero(void);

#ifdef __cplusplus
}
#endif
#endif /* PS3NATIVE_GUEST_PRESENT_H */
