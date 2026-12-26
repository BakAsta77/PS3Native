/* PS3Native guest present backend (stage 3): software RSX -> framebuffer.
 *
 * Implements the rsx_backend vtable (rsx_commands.h) on the CPU and
 * publishes BGRA8 frames for the iOS shell to blit (guest_present.h).
 * This is the "shell-side present" path: the guest owns the surface,
 * the shell only uploads and letterboxes it.  A future Metal backend
 * fills the same surface on the GPU; nothing in the shell changes.
 *
 * Fixed-function model, mirroring what the Metal backend's built-in
 * shader does when no guest program can be translated (there is no
 * glslang/spirv-cross in this build, so guest VP/FP cannot run):
 *   - position: attribute 0 transformed by vertex-constant rows 0..3
 *     (the MVP slot convention real titles use; identity if zero),
 *     then the RSX viewport scale/offset;
 *   - colour: attribute 3, interpolated, alpha-blended per state;
 *   - texture: lowest enabled unit sampled with texcoord0
 *     (attribute 8), modulated by colour.  Uncompressed formats go
 *     through upstream rsx_texture_decode (deswizzle + channel
 *     order); DXT1/3/5 are CPU-decoded here because A14 has no BC
 *     sampling (handing BC to Metal aborts -- TextureFormats.swift).
 * Indexed draws, depth test/mask, colour mask, alpha test and
 * scissor are honoured.  No stencil, no culling (both faces draw:
 * visibility over correctness for a first game screen), no guest
 * shaders, one texture unit.  A per-frame pixel budget caps the
 * rasteriser so a heavy 3D frame cannot wedge the FIFO walker
 * thread the frame clock drives this from.
 *
 * Threading: backend callbacks and ps3native_present_frame() run on
 * the frame-clock/FIFO thread; the shell reads the front buffer from
 * its render thread.  Triple buffering + an atomic front index keep
 * that race to at most a torn frame, never a freed/resized buffer.
 */
#include "guest_present.h"
#if !__has_include("rsx_commands.h")
/* Tools tree without RSX headers (synthetic test fixture): present
 * ABI exists, init reports unavailable, boot stays headless. Real
 * packages bundle libs/video headers and take the full path below. */
#include <stdio.h>
int ps3native_present_init(uint32_t w, uint32_t h) {
    (void)w; (void)h;
    printf("[present] RSX headers missing, headless\n");
    return -1;
}
void ps3native_present_frame(void) {}
const void *ps3native_guest_frame_pixels(void) { return 0; }
uint32_t ps3native_guest_frame_width(void) { return 0; }
uint32_t ps3native_guest_frame_height(void) { return 0; }
uint64_t ps3native_guest_frame_counter(void) { return 0; }
uint64_t ps3native_guest_presented(void) { return 0; }
uint64_t ps3native_guest_draws(void) { return 0; }
uint64_t ps3native_guest_clears(void) { return 0; }
uint64_t ps3native_guest_blits(void) { return 0; }
uint64_t ps3native_guest_nonzero(void) { return 0; }
#else

#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "rsx_commands.h"
#include "rsx_texture_layout.h"
#include "rsx_vertex_fetch.h"

/* cellGcmSys display-buffer registry (upstream): current flip's
 * scanout in RSX local memory.  NV3089 blits / CPU rendering land
 * there, never in this backend's framebuffer. */
int cellGcm_current_scanout(u32 *offset, u32 *pitch, u32 *width, u32 *height);

/* ------------------------------------------------------------------ */
/* State                                                               */

#define PRESENT_BUFFERS 3
#define PRESENT_MAX_DIM 1920u
/* ~9 full 720p screens of fill per frame, then draws are dropped
 * (counted + logged) instead of stalling the guest. */
#define PRESENT_PIXEL_BUDGET (9u * 1280u * 720u)
#define TEX_CACHE_ENTRIES 8
/* Guest EA ceiling: main RAM + IO mappings live below the RSX local
 * window (0xC0000000, 249 MiB retail) and nothing legitimate the
 * present backend touches reaches 0xE0000000.  Every guest-memory
 * extent below is checked END-inclusive against this, not just its
 * start: a texture/surface/scanout starting under the cap with a
 * huge pitch*height used to walk off the 4 GiB arena into unmapped
 * pages.  (Exact per-region bounds need a VM-size export upstream;
 * this is the coarse cap the rest of the file already assumed.) */
#define PRESENT_EA_LIMIT 0xE0000000u
/* Decoded-texture caps: 4096x4096 RGBA8 is 64 MiB per cache slot and
 * there are 8 slots; bound pixels and source bytes so a corrupt
 * image_rect/pitch cannot allocate/read hundreds of MiB per draw. */
#define PRESENT_TEX_MAX_PIXELS (8u * 1024u * 1024u)
#define PRESENT_TEX_MAX_SRC_BYTES (128u * 1024u * 1024u)
/* Initial waiting frame: opaque dark slate, deliberately not the
 * black a guest clear produces, so "present is up, guest has not
 * drawn yet" is distinguishable on device from a black game frame.
 * BGRA8 as u32 0xAARRGGBB in LE memory: R=0x1B G=0x24 B=0x31. */
#define PRESENT_WAITING_ARGB 0xFF1B2431u

typedef struct {
    u32 key_offset, key_format, key_rect, key_control1, key_checksum;
    u32 key_control3;       /* row pitch: same offset, new pitch = new image */
    u32 key_ea;             /* resolved EA: IO remap can move the bytes */
    u8 *rgba;               /* tex_w * tex_h * 4, R,G,B,A */
    u32 tex_w, tex_h;
    u64 last_use;
    int valid;
} TexEntry;

typedef struct {
    u32 *fb[PRESENT_BUFFERS];   /* BGRA8 as u32: 0xAARRGGBB in LE mem */
    float *depth;
    u32 width, height;
    atomic_int front;           /* index the shell reads */
    int back;                   /* index being drawn (FIFO thread) */
    int dirty;                  /* cleared/drawn since last publish */
    atomic_ullong counter;
    const rsx_state *state;
    u32 clear_argb;
    /* frames = published-with-new-pixels (waiting frame included);
     * read cross-thread by shell/heartbeat via the getters below. */
    atomic_ullong frames, draws;
    atomic_ullong clears_a, blits_a, nonzero_a;
    u64 clears, textured_draws, dropped_draws;
    u64 draws_since_publish, clears_since_publish;
    u64 scanout_copies, scanout_checksum;
    u32 scanout_off, scanout_pitch, scanout_w, scanout_h;
    int fb_scanout[PRESENT_BUFFERS]; /* buffer content came from scanout */
    atomic_flag lock;       /* serialises init/clear/draw/publish */
    int force_identity;
    u64 pixels_this_frame;
    TexEntry tex[TEX_CACHE_ENTRIES];
    u64 tex_clock;
    int logged_stencil, logged_budget;
} Present;

static Present s_p;

/* Backend callbacks are documented FIFO-thread, but the header also
 * allows ps3native_present_frame() from both the flip path and the
 * host present path for one flip -- two threads then raced
 * front/back/dirty and could publish the buffer being drawn into.
 * Serialise the mutating entry points; the shell getters stay
 * lock-free (atomic front/counter, immutable dims after init). */
static void present_lock(void)
{
    while (atomic_flag_test_and_set_explicit(&s_p.lock,
                                             memory_order_acquire)) {
    }
}
static void present_unlock(void)
{
    atomic_flag_clear_explicit(&s_p.lock, memory_order_release);
}

/* Whole guest extent [ea, ea+bytes) inside the EA ceiling. */
static int ea_range_ok(u32 ea, size_t bytes)
{
    return bytes != 0 && ea < PRESENT_EA_LIMIT &&
           bytes <= (size_t)(PRESENT_EA_LIMIT - ea);
}

/* ------------------------------------------------------------------ */
/* Small helpers                                                       */

/* NaN must not reach the (u8) cast in to_u8 (UB): !(v > 0) catches
 * NaN and negatives; +Inf clamps to 1. */
static float clamp01(float v)
{
    if (!(v > 0.0f)) return 0.0f;
    return v > 1.0f ? 1.0f : v;
}
static float finite_or(float v, float fallback)
{
    return (v == v && v < 1e30f && v > -1e30f) ? v : fallback;
}
static u8 to_u8(float v) { return (u8)(clamp01(v) * 255.0f + 0.5f); }
static float fabsf_(float v) { return v < 0.0f ? -v : v; }

static int depth_passes(u32 func, float src, float dst)
{
    switch (func) {
    case 0x0200: return 0;              /* NEVER    */
    case 0x0201: return src <  dst;     /* LESS     */
    case 0x0202: return src == dst;     /* EQUAL    */
    case 0x0203: return src <= dst;     /* LEQUAL   */
    case 0x0204: return src >  dst;     /* GREATER  */
    case 0x0205: return src != dst;     /* NOTEQUAL */
    case 0x0206: return src >= dst;     /* GEQUAL   */
    default:     return 1;              /* ALWAYS / unset */
    }
}

static int alpha_passes(u32 func, float a, float ref)
{
    switch (func) {
    case 0x0200: return 0;
    case 0x0201: return a <  ref;
    case 0x0202: return a == ref;
    case 0x0203: return a <= ref;
    case 0x0204: return a >  ref;
    case 0x0205: return a != ref;
    case 0x0206: return a >= ref;
    default:     return 1;
    }
}

/* GL blend factor enum -> multiplier for one channel. */
static float blend_factor(u32 f, float src_c, float dst_c,
                          float src_a, float dst_a)
{
    switch (f) {
    case 0x0000: return 0.0f;                       /* ZERO */
    case 0x0001: return 1.0f;                       /* ONE */
    case 0x0300: return src_c;                      /* SRC_COLOR */
    case 0x0301: return 1.0f - src_c;
    case 0x0302: return src_a;                      /* SRC_ALPHA */
    case 0x0303: return 1.0f - src_a;
    case 0x0304: return dst_a;                      /* DST_ALPHA */
    case 0x0305: return 1.0f - dst_a;
    case 0x0306: return dst_c;                      /* DST_COLOR */
    case 0x0307: return 1.0f - dst_c;
    case 0x0308: {                                 /* SRC_ALPHA_SATURATE */
        float m = 1.0f - dst_a;
        return src_a < m ? src_a : m;
    }
    default:     return 1.0f;
    }
}

/* ------------------------------------------------------------------ */
/* Texture decode (unit sampled with texcoord0)                        */

/* BC1/2/3 (DXT1/3/5) block decode to RGBA8.  Payload layout is the
 * standard little-endian BC layout: upstream copies it verbatim into
 * a Metal BC texture on macOS, so guest bytes need no swapping. */
static void bc_color(u16 c, u8 rgb[3])
{
    rgb[0] = (u8)(((c >> 11) & 31u) * 255u / 31u);
    rgb[1] = (u8)(((c >> 5) & 63u) * 255u / 63u);
    rgb[2] = (u8)((c & 31u) * 255u / 31u);
}

static void decode_bc(const u8 *src, u32 w, u32 h, int kind, u8 *dst)
{
    const u32 block_bytes = (kind == 1) ? 8u : 16u;
    const u32 bw = (w + 3u) / 4u, bh = (h + 3u) / 4u;
    for (u32 by = 0; by < bh; by++)
        for (u32 bx = 0; bx < bw; bx++) {
            const u8 *blk = src + ((size_t)by * bw + bx) * block_bytes;
            const u8 *col = blk + (kind == 1 ? 0 : 8);
            u16 c0 = (u16)(col[0] | (col[1] << 8));
            u16 c1 = (u16)(col[2] | (col[3] << 8));
            u32 bits = (u32)col[4] | ((u32)col[5] << 8) |
                       ((u32)col[6] << 16) | ((u32)col[7] << 24);
            u8 pal[4][4];
            bc_color(c0, pal[0]); pal[0][3] = 255;
            bc_color(c1, pal[1]); pal[1][3] = 255;
            if (c0 > c1 || kind != 1) {
                for (int k = 0; k < 3; k++) {
                    pal[2][k] = (u8)((2u * pal[0][k] + pal[1][k]) / 3u);
                    pal[3][k] = (u8)((pal[0][k] + 2u * pal[1][k]) / 3u);
                }
                pal[2][3] = pal[3][3] = 255;
            } else {
                for (int k = 0; k < 3; k++)
                    pal[2][k] = (u8)(((u32)pal[0][k] + pal[1][k]) / 2u);
                pal[2][3] = 255;
                pal[3][0] = pal[3][1] = pal[3][2] = pal[3][3] = 0;
            }
            /* BC3 alpha: two endpoints + 3-bit indices. */
            u8 alpha_pal[8];
            if (kind == 3) {
                u32 a0 = blk[0], a1 = blk[1];
                alpha_pal[0] = (u8)a0; alpha_pal[1] = (u8)a1;
                if (a0 > a1)
                    for (int i = 1; i < 7; i++)
                        alpha_pal[1 + i] = (u8)(((7u - (u32)i) * a0 +
                                                 (u32)i * a1) / 7u);
                else {
                    for (int i = 1; i < 5; i++)
                        alpha_pal[1 + i] = (u8)(((5u - (u32)i) * a0 +
                                                 (u32)i * a1) / 5u);
                    alpha_pal[6] = 0; alpha_pal[7] = 255;
                }
            }
            for (u32 y = 0; y < 4; y++)
                for (u32 x = 0; x < 4; x++) {
                    u32 px = bx * 4u + x, py = by * 4u + y;
                    if (px >= w || py >= h) continue;
                    u32 idx = (bits >> (2u * (y * 4u + x))) & 3u;
                    u8 *d = dst + ((size_t)py * w + px) * 4u;
                    d[0] = pal[idx][0]; d[1] = pal[idx][1];
                    d[2] = pal[idx][2]; d[3] = pal[idx][3];
                    if (kind == 2) {        /* BC2: explicit 4-bit alpha */
                        u8 nib = (x & 1u) ? (u8)(blk[y * 2u + x / 2u] >> 4)
                                          : (u8)(blk[y * 2u + x / 2u] & 15u);
                        d[3] = (u8)(nib * 17u);
                    } else if (kind == 3) {
                        u32 bit = 16u + 3u * (y * 4u + x);
                        u32 abits = (u32)blk[bit / 8u] |
                                    ((u32)blk[bit / 8u + 1u] << 8);
                        d[3] = alpha_pal[(abits >> (bit % 8u)) & 7u];
                    }
                }
        }
}

static float half_to_float(u16 hbits)
{
    u32 sgn = (hbits >> 15) & 1u, exp = (hbits >> 10) & 31u;
    u32 man = hbits & 1023u, f;
    if (exp == 0) {     /* subnormal half: value = man/1024 * 2^-14 */
        float v = (float)man / 1024.0f * (1.0f / 16384.0f);
        return sgn ? -v : v;
    }
    else if (exp == 31) f = (sgn << 31) | 0x7F800000u | (man << 13);
    else f = (sgn << 31) | ((exp - 15u + 127u) << 23) | (man << 13);
    float out; memcpy(&out, &f, 4); return out;
}

/* Decoded (non-BC) rows -> RGBA8, whatever width rsx_texture_decode
 * produced.  Float/depth formats clamp to [0,1] -- a first-screen
 * approximation, never a crash. */
static void splay_to_rgba(const u8 *src, u32 w, u32 h,
                          const rsx_tex_layout *tl, u8 *dst)
{
    const u32 dbpp = tl->dst_bytes_per_texel;
    for (u32 i = 0; i < w * h; i++) {
        const u8 *sp = src + (size_t)i * dbpp;
        u8 *dp = dst + (size_t)i * 4u;
        switch (tl->fmt) {
        case RSX_TEXFMT_R8G8B8A8:
            dp[0] = sp[0]; dp[1] = sp[1]; dp[2] = sp[2]; dp[3] = sp[3];
            break;
        case RSX_TEXFMT_R8G8:
            dp[0] = sp[0]; dp[1] = sp[1]; dp[2] = 0; dp[3] = 255;
            break;
        case RSX_TEXFMT_R16: {
            u16 v = (u16)(sp[0] | (sp[1] << 8));
            dp[0] = (u8)(v >> 8); dp[1] = dp[2] = 0; dp[3] = 255;
            break;
        }
        case RSX_TEXFMT_R16G16: {
            dp[0] = sp[1]; dp[1] = sp[3]; dp[2] = 0; dp[3] = 255;
            break;
        }
        case RSX_TEXFMT_R16G16F: case RSX_TEXFMT_R16G16B16A16F: {
            u32 n = dbpp / 2u;
            for (u32 k = 0; k < 4; k++) {
                if (k < n) {
                    u16 v = (u16)(sp[k * 2u] | (sp[k * 2u + 1u] << 8));
                    dp[k] = to_u8(half_to_float(v));
                } else dp[k] = (k == 3) ? 255 : 0;
            }
            break;
        }
        case RSX_TEXFMT_R32F: case RSX_TEXFMT_R32G32B32A32F: {
            u32 n = dbpp / 4u;
            for (u32 k = 0; k < 4; k++) {
                if (k < n) {
                    float v; memcpy(&v, sp + k * 4u, 4);
                    dp[k] = to_u8(v);
                } else dp[k] = (k == 3) ? 255 : 0;
            }
            break;
        }
        default: /* R8 */
            dp[0] = sp[0]; dp[1] = dp[2] = 0; dp[3] = 255;
            break;
        }
    }
}

static u32 tex_checksum(const u8 *p, size_t bytes)
{
    /* Sampled FNV-1a: catches animated/video textures reusing an
     * offset without hashing megabytes per draw. */
    u32 h = 2166136261u;
    /* 16 spread spots: 3 spots missed animated textures whose middle
     * rows changed while head/tail stayed put. */
    for (int s = 0; s < 16; s++) {
        size_t spot = bytes > 64 ? (bytes - 64) * (size_t)s / 15u : 0;
        size_t n = bytes - spot < 64 ? bytes - spot : 64;
        for (size_t i = 0; i < n; i++) {
            h ^= p[spot + i];
            h *= 16777619u;
        }
    }
    return h;
}

/* Lowest enabled texture unit, decoded (cached), or NULL. */
static const TexEntry *sampled_texture(const rsx_state *st)
{
    if (!st || !vm_base) return NULL;
    const rsx_texture_state *t = NULL;
    for (u32 i = 0; i < RSX_MAX_TEXTURES; i++) {
        const rsx_texture_state *cand = &st->textures[i];
        if ((cand->control0 & 0x80000000u) && cand->offset) { t = cand; break; }
    }
    if (!t) return NULL;
    u32 w = (t->image_rect >> 16) & 0xFFFFu;
    u32 h = t->image_rect & 0xFFFFu;
    if (!w || !h || w > 4096u || h > 4096u ||
        (u64)w * h > PRESENT_TEX_MAX_PIXELS) return NULL;
    u32 ea = cellGcmResolveLocated((t->format & 3u) == 1u, t->offset);
    const u32 fmt = (t->format >> 8) & 0xFFu;

    rsx_tex_layout tl;
    rsx_texture_layout_pitched(fmt, w, h, t->control3 & 0xFFFFFu, &tl);
    /* Validate the layout before trusting any extent derived from
     * it, then bound the WHOLE source extent: the old code checked
     * only ea != 0xFFFFFFFF, so a texture at a wrapped/huge EA (or
     * with a 1 MiB pitch) read straight out of the guest arena. */
    if (tl.compressed) {
        if ((tl.block_bytes != 8u && tl.block_bytes != 16u) ||
            tl.rows != (h + 3u) / 4u ||
            tl.row_bytes != ((w + 3u) / 4u) * tl.block_bytes)
            return NULL;
    } else {
        if (!tl.bytes_per_texel || tl.bytes_per_texel > 16u ||
            !tl.dst_bytes_per_texel || tl.dst_bytes_per_texel > 16u ||
            tl.row_bytes < w * tl.bytes_per_texel ||
            tl.dst_row_bytes != w * tl.dst_bytes_per_texel)
            return NULL;
    }
    size_t src_bytes = tl.compressed
        ? (size_t)tl.row_bytes * tl.rows
        : (size_t)(tl.swizzled ? (size_t)tl.row_bytes * h
                               : (size_t)tl.row_bytes * (h - 1u) +
                                     (size_t)w * tl.bytes_per_texel);
    if (src_bytes > PRESENT_TEX_MAX_SRC_BYTES ||
        !ea_range_ok(ea, src_bytes))
        return NULL;
    const u8 *src = vm_base + ea;
    u32 csum = tex_checksum(src, src_bytes);

    TexEntry *slot = NULL, *oldest = NULL;
    for (int i = 0; i < TEX_CACHE_ENTRIES; i++) {
        TexEntry *e = &s_p.tex[i];
        if (e->valid && e->key_offset == t->offset &&
            e->key_format == t->format && e->key_rect == t->image_rect &&
            e->key_control1 == t->control1 &&
            e->key_control3 == t->control3 && e->key_ea == ea &&
            e->key_checksum == csum) {
            e->last_use = ++s_p.tex_clock;
            return e;
        }
        if (!e->valid && !slot) slot = e;
        if (!oldest || e->last_use < oldest->last_use) oldest = e;
    }
    if (!slot) slot = oldest;

    /* Invalidate before realloc: if a later step fails, the slot
     * must not keep old tex_w/tex_h over a resized buffer. */
    slot->valid = 0;
    u8 *rgba = (u8 *)realloc(slot->rgba, (size_t)w * h * 4u);
    if (!rgba) return NULL;
    slot->rgba = rgba;

    if (tl.compressed) {
        int kind = tl.fmt == RSX_TEXFMT_BC1 ? 1
                 : tl.fmt == RSX_TEXFMT_BC2 ? 2 : 3;
        decode_bc(src, w, h, kind, rgba);
    } else if (tl.fmt == RSX_TEXFMT_R8G8B8A8) {
        rsx_texture_decode(rgba, w * 4u, src, w, h, &tl,
                           rsx_texture_argb_is_rgba());
    } else {
        u8 *tmp = (u8 *)malloc((size_t)tl.dst_row_bytes * h);
        if (!tmp) return NULL;
        rsx_texture_decode(tmp, tl.dst_row_bytes, src, w, h, &tl, 0);
        splay_to_rgba(tmp, w, h, &tl, rgba);
        free(tmp);
    }

    /* TEXTURE_CONTROL1 crossbar: selectors for A,R,G,B outputs into
     * the decoded R,G,B,A lanes (or forced 0/1). */
    u8 sel[4];
    rsx_texture_component_remap(t->control1, fmt & 0x9Fu, sel);
    static const u8 identity[4] = {3, 0, 1, 2};
    if (memcmp(sel, identity, 4) != 0) {
        for (u32 i = 0; i < w * h; i++) {
            u8 in[4] = {rgba[i * 4u], rgba[i * 4u + 1u],
                        rgba[i * 4u + 2u], rgba[i * 4u + 3u]};
            u8 out[4];
            for (int k = 0; k < 4; k++) {
                u8 s = sel[k];
                out[k] = s < 4 ? in[s] : (s == RSX_REMAP_ONE ? 255 : 0);
            }
            rgba[i * 4u]     = out[1];  /* R */
            rgba[i * 4u + 1u] = out[2]; /* G */
            rgba[i * 4u + 2u] = out[3]; /* B */
            rgba[i * 4u + 3u] = out[0]; /* A */
        }
    }

    slot->key_offset = t->offset;
    slot->key_format = t->format;
    slot->key_rect = t->image_rect;
    slot->key_control1 = t->control1;
    slot->key_control3 = t->control3;
    slot->key_ea = ea;
    slot->key_checksum = csum;
    slot->tex_w = w; slot->tex_h = h;
    slot->valid = 1;
    slot->last_use = ++s_p.tex_clock;
    return slot;
}

/* ------------------------------------------------------------------ */
/* Rasteriser                                                          */

typedef struct {
    float x, y, z;      /* screen pixels + window z */
    float invw;
    float r, g, b, a;   /* premultiplied by invw at fill time */
    float u, v;
} Vertex;

static int make_vertex(const rsx_state *st, u32 vi, Vertex *out)
{
    float pos[4], col[4], tc[4];
    rsx_fetch_attrib(st, 0, vi, pos);
    rsx_fetch_attrib(st, 3, vi, col);
    rsx_fetch_attrib(st, 8, vi, tc);

    /* MVP heuristic, same as the Metal built-in shader: constant
     * rows 0..3, identity when all zero. */
    float m[4][4];
    int nonzero = 0;
    for (int r = 0; r < 4; r++)
        for (int c = 0; c < 4; c++) {
            m[r][c] = st->vertex_constants[r][c];
            if (m[r][c] != 0.0f) nonzero = 1;
        }
    /* force_identity must win over nonzero constants: the old code
     * set nonzero=-1 first, then the scan set it back to 1, so the
     * identity retry never actually engaged. */
    if (s_p.force_identity) nonzero = 0;
    float clip[4];
    if (nonzero > 0) {
        for (int r = 0; r < 4; r++)
            clip[r] = m[r][0] * pos[0] + m[r][1] * pos[1] +
                      m[r][2] * pos[2] + m[r][3] * pos[3];
    } else {
        clip[0] = pos[0]; clip[1] = pos[1];
        clip[2] = pos[2]; clip[3] = pos[3];
    }
    if (!(clip[3] > 1e-6f)) return 0;   /* behind / degenerate w */
    float invw = 1.0f / clip[3];
    float ndcx = clip[0] * invw, ndcy = clip[1] * invw;
    float ndcz = clip[2] * invw;
    /* !(x <= limit) also rejects NaN, which would otherwise reach
     * (long) casts in the rasteriser -- undefined behaviour. */
    if (!(fabsf_(ndcx) <= 16.0f) || !(fabsf_(ndcy) <= 16.0f) ||
        !(fabsf_(ndcz) <= 16.0f))
        return 0;

    /* RSX viewport: window = ndc * scale + offset (pixels, y down
     * via negative scale), rescaled when the surface the guest
     * named differs from our fixed framebuffer.  Unset (zero scale)
     * means full-target. */
    float sx, sy, sz;
    if (st->viewport_scale[0] != 0.0f && st->viewport_scale[1] != 0.0f) {
        float rx = st->surface_clip_w
            ? (float)s_p.width / (float)st->surface_clip_w : 1.0f;
        float ry = st->surface_clip_h
            ? (float)s_p.height / (float)st->surface_clip_h : 1.0f;
        sx = (ndcx * st->viewport_scale[0] + st->viewport_offset[0]) * rx;
        sy = (ndcy * st->viewport_scale[1] + st->viewport_offset[1]) * ry;
        sz = st->viewport_scale[2] != 0.0f
            ? ndcz * st->viewport_scale[2] + st->viewport_offset[2]
            : ndcz;
    } else {
        sx = (ndcx * 0.5f + 0.5f) * (float)s_p.width;
        sy = (-ndcy * 0.5f + 0.5f) * (float)s_p.height;
        sz = ndcz;
    }
    if (!(fabsf_(sx) <= 32768.0f) || !(fabsf_(sy) <= 32768.0f))
        return 0;
    /* NaN/Inf colour or z would poison interpolation and the depth
     * buffer for every later draw; sanitise at the vertex.  Colour
     * is clamped to a sane HDR-ish range, not [0,1] (blend factors
     * may legitimately exceed 1 before the final clamp). */
    sz = finite_or(sz, 1.0f);
    if (sz < -16.0f) sz = -16.0f;
    if (sz > 16.0f) sz = 16.0f;
    out->x = sx; out->y = sy; out->z = sz; out->invw = invw;
    out->r = finite_or(col[0], 0.0f); out->g = finite_or(col[1], 0.0f);
    out->b = finite_or(col[2], 0.0f); out->a = finite_or(col[3], 1.0f);
    /* Clamp texcoords so u*tex_w can never overflow the (long)
     * cast in plot_pixel; wrapping makes the clamp invisible. */
    out->u = tc[0] < -1024.0f ? -1024.0f
           : (tc[0] > 1024.0f ? 1024.0f : tc[0]);
    out->v = tc[1] < -1024.0f ? -1024.0f
           : (tc[1] > 1024.0f ? 1024.0f : tc[1]);
    if (out->u != out->u) out->u = 0.0f;   /* NaN */
    if (out->v != out->v) out->v = 0.0f;
    return 1;
}

static void mirror_pixel(const rsx_state *st, long x, long y, u32 argb);
static void plot_pixel(const rsx_state *st, const TexEntry *tex,
                       long x, long y, float z,
                       float r, float g, float b, float a,
                       float u, float v)
{
    if (x < 0 || y < 0 || x >= (long)s_p.width || y >= (long)s_p.height)
        return;
    if (st->scissor_w && st->scissor_h) {
        /* Scissor is in surface pixels; scale like the viewport. */
        float rx = st->surface_clip_w
            ? (float)s_p.width / (float)st->surface_clip_w : 1.0f;
        float ry = st->surface_clip_h
            ? (float)s_p.height / (float)st->surface_clip_h : 1.0f;
        /* Clamp in float space first: scissor fields are raw guest
         * u32s and the scaled value must stay a sane long. */
        float fx0 = (float)st->scissor_x * rx, fy0 = (float)st->scissor_y * ry;
        float fx1 = fx0 + (float)st->scissor_w * rx;
        float fy1 = fy0 + (float)st->scissor_h * ry;
        if (!(fx0 < (float)s_p.width) || !(fy0 < (float)s_p.height) ||
            !(fx1 > 0.0f) || !(fy1 > 0.0f))
            return;
        long sx0 = fx0 <= 0.0f ? 0 : (long)fx0;
        long sy0 = fy0 <= 0.0f ? 0 : (long)fy0;
        long sx1 = fx1 >= (float)s_p.width ? (long)s_p.width : (long)fx1;
        long sy1 = fy1 >= (float)s_p.height ? (long)s_p.height : (long)fy1;
        if (x < sx0 || y < sy0 || x >= sx1 || y >= sy1) return;
    }
    size_t idx = (size_t)y * s_p.width + (size_t)x;
    z = finite_or(z, 1.0f);
    /* Depth TEST early (cheap reject), depth WRITE only after the
     * alpha test below: an alpha-discarded pixel must not stamp
     * depth and occlude everything drawn behind it afterwards. */
    if (st->depth_test_enable && s_p.depth &&
        !depth_passes(st->depth_func, z, s_p.depth[idx]))
        return;

    float sr = r, sg = g, sb = b, sa = a;
    if (tex && sr == 0.0f && sg == 0.0f && sb == 0.0f) {
        /* Attr3 reset value is (0,0,0,1): titles whose FP computes
         * colour from texture/lighting never set it.  Multiplying
         * texture by black = black screen; treat as white. */
        sr = sg = sb = 1.0f;
        if (sa == 0.0f) sa = 1.0f;
    }
    if (tex) {
        /* Nearest, wrapping: menus/video land inside [0,1) anyway. */
        long tx = (long)(u * (float)tex->tex_w);
        long ty = (long)(v * (float)tex->tex_h);
        tx %= (long)tex->tex_w; if (tx < 0) tx += (long)tex->tex_w;
        ty %= (long)tex->tex_h; if (ty < 0) ty += (long)tex->tex_h;
        const u8 *px = tex->rgba + ((size_t)ty * tex->tex_w + (size_t)tx) * 4u;
        sr *= px[0] / 255.0f; sg *= px[1] / 255.0f;
        sb *= px[2] / 255.0f; sa *= px[3] / 255.0f;
    }
    sr = finite_or(sr, 0.0f); sg = finite_or(sg, 0.0f);
    sb = finite_or(sb, 0.0f); sa = finite_or(sa, 0.0f);
    if (st->alpha_test_enable &&
        !alpha_passes(st->alpha_func, sa,
                      (st->alpha_ref & 0xFFu) / 255.0f))
        return;
    if (st->depth_test_enable && s_p.depth && st->depth_mask)
        s_p.depth[idx] = z;

    u32 dst = s_p.fb[s_p.back][idx];
    float dr = ((dst >> 16) & 0xFFu) / 255.0f;
    float dg = ((dst >> 8) & 0xFFu) / 255.0f;
    float db = (dst & 0xFFu) / 255.0f;
    float da = ((dst >> 24) & 0xFFu) / 255.0f;

    float orr = sr, og = sg, ob = sb, oa = sa;
    if (st->blend_enable) {
        float sf_r = blend_factor(st->blend_sfactor, sr, dr, sa, da);
        float sf_g = blend_factor(st->blend_sfactor, sg, dg, sa, da);
        float sf_b = blend_factor(st->blend_sfactor, sb, db, sa, da);
        float sf_a = blend_factor(st->blend_sfactor, sa, da, sa, da);
        float df_r = blend_factor(st->blend_dfactor, sr, dr, sa, da);
        float df_g = blend_factor(st->blend_dfactor, sg, dg, sa, da);
        float df_b = blend_factor(st->blend_dfactor, sb, db, sa, da);
        float df_a = blend_factor(st->blend_dfactor, sa, da, sa, da);
        switch (st->blend_equation) {
        case 0x8008: /* MIN */
            orr = sr < dr ? sr : dr; og = sg < dg ? sg : dg;
            ob = sb < db ? sb : db; oa = sa < da ? sa : da;
            break;
        case 0x8007: /* MAX */
            orr = sr > dr ? sr : dr; og = sg > dg ? sg : dg;
            ob = sb > db ? sb : db; oa = sa > da ? sa : da;
            break;
        case 0x800A: /* SUBTRACT */
            orr = sr * sf_r - dr * df_r; og = sg * sf_g - dg * df_g;
            ob = sb * sf_b - db * df_b; oa = sa * sf_a - da * df_a;
            break;
        case 0x800B: /* REVERSE_SUBTRACT */
            orr = dr * df_r - sr * sf_r; og = dg * df_g - sg * sf_g;
            ob = db * df_b - sb * sf_b; oa = da * df_a - sa * sf_a;
            break;
        default:     /* ADD */
            orr = sr * sf_r + dr * df_r; og = sg * sf_g + dg * df_g;
            ob = sb * sf_b + db * df_b; oa = sa * sf_a + da * df_a;
            break;
        }
    }

    /* Colour mask bytes: [0] B, [8] G, [16] R, [24] A; a nonzero
     * byte enables that channel.  Zero word = write NOTHING
     * (depth-only passes set it; rsx_state_init seeds 0x01010101).
     * Treating zero as all-on leaked colour into depth passes. */
    u32 mask = st->color_mask;
    u32 out = dst;
    if (mask & 0x00FF0000u) out = (out & ~0x00FF0000u) | ((u32)to_u8(orr) << 16);
    if (mask & 0x0000FF00u) out = (out & ~0x0000FF00u) | ((u32)to_u8(og) << 8);
    if (mask & 0x000000FFu) out = (out & ~0x000000FFu) | (u32)to_u8(ob);
    if (mask & 0xFF000000u) out = (out & ~0xFF000000u) | ((u32)to_u8(oa) << 24);
    s_p.fb[s_p.back][idx] = out;
    mirror_pixel(st, x, y, out);
}

/* Mirror one plotted pixel into the guest render surface so a
 * later NV3089 blit to the display buffer (and render-to-texture
 * sampling) sees our draws -- upstream CPU blit copies guest
 * memory, which otherwise stays black.  Guest pixels are A,R,G,B
 * bytes (big-endian ARGB).  Bounds-checked; no-op without a sane
 * surface. */
static void mirror_pixel(const rsx_state *st, long x, long y, u32 argb)
{
    if (!vm_base || !st->surface_color_offset[0]) return;
    u32 pitch = st->surface_color_pitch[0];
    u32 cw = st->surface_clip_w, ch = st->surface_clip_h;
    if (!cw || !ch || cw > 4096u || ch > 4096u) return;
    if (pitch < cw * 4u || pitch > 32768u) return;
    long gx = x * (long)cw / (long)s_p.width;
    long gy = y * (long)ch / (long)s_p.height;
    if (gx < 0 || gy < 0 || gx >= (long)cw || gy >= (long)ch) return;
    u32 ea = cellGcmResolveLocated(1, st->surface_color_offset[0]);
    if (!ea_range_ok(ea, (size_t)(ch - 1u) * pitch + (size_t)cw * 4u))
        return;
    u8 *d = vm_base + ea + (size_t)gy * pitch + (size_t)gx * 4u;
    d[0] = (u8)(argb >> 24); d[1] = (u8)(argb >> 16);
    d[2] = (u8)(argb >> 8);  d[3] = (u8)argb;
}

static void fill_triangle(const rsx_state *st, const TexEntry *tex,
                          const Vertex *a, const Vertex *b, const Vertex *c)
{
    float area = (b->x - a->x) * (c->y - a->y) -
                 (b->y - a->y) * (c->x - a->x);
    if (area == 0.0f) return;
    float inv_area = 1.0f / area;

    float lox = a->x < b->x ? (a->x < c->x ? a->x : c->x)
                            : (b->x < c->x ? b->x : c->x);
    float hix = a->x > b->x ? (a->x > c->x ? a->x : c->x)
                            : (b->x > c->x ? b->x : c->x);
    float loy = a->y < b->y ? (a->y < c->y ? a->y : c->y)
                            : (b->y < c->y ? b->y : c->y);
    float hiy = a->y > b->y ? (a->y > c->y ? a->y : c->y)
                            : (b->y > c->y ? b->y : c->y);
    long x0 = (long)lox, y0 = (long)loy;
    long x1 = (long)hix + 1, y1 = (long)hiy + 1;
    if (x0 < 0) x0 = 0;
    if (y0 < 0) y0 = 0;
    if (x1 > (long)s_p.width) x1 = (long)s_p.width;
    if (y1 > (long)s_p.height) y1 = (long)s_p.height;
    if (x1 <= x0 || y1 <= y0) return;

    u64 bbox = (u64)(x1 - x0) * (u64)(y1 - y0);
    if (s_p.pixels_this_frame + bbox > PRESENT_PIXEL_BUDGET) {
        s_p.dropped_draws++;
        if (!s_p.logged_budget) {
            s_p.logged_budget = 1;
            fprintf(stderr, "[present] pixel budget hit; dropping "
                            "draws this frame (software raster)\n");
            fflush(stderr);
        }
        return;
    }
    s_p.pixels_this_frame += bbox;

    for (long y = y0; y < y1; y++)
        for (long x = x0; x < x1; x++) {
            float px = (float)x + 0.5f, py = (float)y + 0.5f;
            float w0 = (b->x - a->x) * (py - a->y) -
                       (b->y - a->y) * (px - a->x);
            float w1 = (c->x - b->x) * (py - b->y) -
                       (c->y - b->y) * (px - b->x);
            float w2 = (a->x - c->x) * (py - c->y) -
                       (a->y - c->y) * (px - c->x);
            int neg = (w0 < 0) || (w1 < 0) || (w2 < 0);
            int pos = (w0 > 0) || (w1 > 0) || (w2 > 0);
            if (neg && pos) continue;
            float la = w1 * inv_area, lb = w2 * inv_area, lc = w0 * inv_area;
            /* Perspective-correct: interpolate attr/w and 1/w. */
            float iw = la * a->invw + lb * b->invw + lc * c->invw;
            if (!(iw > 0.0f)) continue;
            float wa = la * a->invw / iw, wb = lb * b->invw / iw;
            float wc = lc * c->invw / iw;
            plot_pixel(st, tex, x, y,
                       la * a->z + lb * b->z + lc * c->z,
                       wa * a->r + wb * b->r + wc * c->r,
                       wa * a->g + wb * b->g + wc * c->g,
                       wa * a->b + wb * b->b + wc * c->b,
                       wa * a->a + wb * b->a + wc * c->a,
                       wa * a->u + wb * b->u + wc * c->u,
                       wa * a->v + wb * b->v + wc * c->v);
        }
}

static void draw_line(const rsx_state *st, const TexEntry *tex,
                      const Vertex *a, const Vertex *b)
{
    float dx = b->x - a->x, dy = b->y - a->y;
    float adx = fabsf_(dx), ady = fabsf_(dy);
    if (!(adx <= 65536.0f) || !(ady <= 65536.0f)) return;
    long steps = (long)(adx > ady ? adx : ady);
    if (steps <= 0) steps = 1;
    if (steps > 8192) steps = 8192;
    /* Lines/points bypassed the pixel budget entirely: a stream of
     * long lines could wedge the FIFO thread like a huge fill. */
    if (s_p.pixels_this_frame + (u64)steps + 1u > PRESENT_PIXEL_BUDGET) {
        s_p.dropped_draws++;
        return;
    }
    s_p.pixels_this_frame += (u64)steps + 1u;
    for (long i = 0; i <= steps; i++) {
        float t = (float)i / (float)steps;
        plot_pixel(st, tex,
                   (long)(a->x + dx * t), (long)(a->y + dy * t),
                   a->z + (b->z - a->z) * t,
                   a->r + (b->r - a->r) * t, a->g + (b->g - a->g) * t,
                   a->b + (b->b - a->b) * t, a->a + (b->a - a->a) * t,
                   a->u + (b->u - a->u) * t, a->v + (b->v - a->v) * t);
    }
}

/* Expand one primitive stream.  resolve(seq) -> guest vertex index. */
typedef u32 (*IndexFn)(const rsx_state *st, u32 seq, u32 base);

static u32 resolve_linear(const rsx_state *st, u32 seq, u32 base)
{
    (void)st; return base + seq;
}

static u32 resolve_indexed(const rsx_state *st, u32 seq, u32 base)
{
    /* index_array_dma carries the format, NOT the offset:
     * bits [3:0] location (0 = local VRAM, else main memory),
     * bits [7:4] type (1 = u16, else u32).  The old decode read
     * type from offset bits and masked the offset, so indexed
     * draws fetched indices from the wrong place/type. */
    if (!vm_base) return 0;
    int u16type = ((st->index_array_dma >> 4) & 0xFu) == 1;
    int local = (st->index_array_dma & 0xFu) == 0;
    /* 64-bit arithmetic: (base + seq) * 4 wrapped u32 for corrupt
     * FIFO counts and fetched indices from a wrapped EA. */
    u64 ea64 = (u64)cellGcmResolveLocated(local, st->index_array_offset) +
               ((u64)base + seq) * (u16type ? 2u : 4u);
    if (ea64 >= PRESENT_EA_LIMIT ||
        !ea_range_ok((u32)ea64, u16type ? 2u : 4u))
        return 0;
    u32 ea = (u32)ea64;
    const u8 *p = vm_base + ea;
    return u16type ? (u32)((p[0] << 8) | p[1])
                   : (u32)(((u32)p[0] << 24) | ((u32)p[1] << 16) |
                           ((u32)p[2] << 8) | p[3]);
}

static void draw_stream_inner(u32 prim, u32 base, u32 count, IndexFn resolve)
{
    const rsx_state *st = s_p.state;
    if (!st || !s_p.fb[s_p.back] || count == 0) return;
    if (st->stencil_test_enable && !s_p.logged_stencil) {
        s_p.logged_stencil = 1;
        fprintf(stderr, "[present] stencil test on; ignored "
                        "(software backend has no stencil)\n");
        fflush(stderr);
    }
    const TexEntry *tex = st->vertex_attribs[8].enabled
        ? sampled_texture(st) : NULL;
    s_p.fb_scanout[s_p.back] = 0;
    s_p.draws++;
    s_p.draws_since_publish++;
    if (tex) s_p.textured_draws++;
    s_p.dirty = 1;

#define VERT(seq, out) make_vertex(st, resolve(st, (seq), base), (out))
#define TRI(s0, s1, s2) do {                                            \
        Vertex va, vb, vc;                                              \
        if (VERT(s0, &va) && VERT(s1, &vb) && VERT(s2, &vc))            \
            fill_triangle(st, tex, &va, &vb, &vc);                      \
    } while (0)

    switch (prim) {
    case RSX_PRIMITIVE_POINTS:
        if (s_p.pixels_this_frame + count > PRESENT_PIXEL_BUDGET) {
            s_p.dropped_draws++;
            break;
        }
        s_p.pixels_this_frame += count;
        for (u32 i = 0; i < count; i++) {
            Vertex v;
            if (VERT(i, &v))
                plot_pixel(st, tex, (long)v.x, (long)v.y, v.z,
                           v.r, v.g, v.b, v.a, v.u, v.v);
        }
        break;
    case RSX_PRIMITIVE_LINES:
        for (u32 i = 0; i + 1 < count; i += 2) {
            Vertex va, vb;
            if (VERT(i, &va) && VERT(i + 1, &vb)) draw_line(st, tex, &va, &vb);
        }
        break;
    case RSX_PRIMITIVE_LINE_STRIP:
    case RSX_PRIMITIVE_LINE_LOOP: {
        u32 n = prim == RSX_PRIMITIVE_LINE_LOOP ? count : count - 1;
        for (u32 i = 0; i < n; i++) {
            Vertex va, vb;
            if (VERT(i, &va) && VERT((i + 1) % count, &vb))
                draw_line(st, tex, &va, &vb);
        }
        break;
    }
    case RSX_PRIMITIVE_TRIANGLES:
        for (u32 i = 0; i + 2 < count; i += 3) TRI(i, i + 1, i + 2);
        break;
    case RSX_PRIMITIVE_TRIANGLE_STRIP:
        for (u32 i = 0; i + 2 < count; i++) TRI(i, i + 1, i + 2);
        break;
    case RSX_PRIMITIVE_TRIANGLE_FAN:
    case RSX_PRIMITIVE_POLYGON:
        for (u32 i = 1; i + 1 < count; i++) TRI(0, i, i + 1);
        break;
    case RSX_PRIMITIVE_QUADS:
        for (u32 i = 0; i + 3 < count; i += 4) {
            TRI(i, i + 1, i + 2); TRI(i, i + 2, i + 3);
        }
        break;
    case RSX_PRIMITIVE_QUAD_STRIP:
        for (u32 i = 0; i + 3 < count; i += 2) {
            TRI(i, i + 1, i + 3); TRI(i, i + 3, i + 2);
        }
        break;
    default:
        break;
    }
#undef TRI
#undef VERT
}

static void draw_stream(u32 prim, u32 base, u32 count, IndexFn resolve)
{
    /* A corrupt FIFO count must not wedge the frame thread in a
     * billions-long vertex loop (pixel budget only caps fill). */
    if (count > 4194304u) count = 4194304u;
    /* base+count must not wrap the vertex/index space. */
    if (base > 0xFFFFFFFFu - count) return;
    /* If constant rows 0..3 are not an MVP for this title, every
     * vertex fails the w/NDC gate and the frame stays clear-black.
     * Detect a draw where no vertex survives and retry identity. */
    const rsx_state *st = s_p.state;
    if (st && count) {
        Vertex probe;
        int any = 0;
        u32 n = count < 64u ? count : 64u;
        for (u32 i = 0; i < n && !any; i++)
            any = make_vertex(st, resolve(st, i, base), &probe);
        if (!any) {
            s_p.force_identity = 1;
            draw_stream_inner(prim, base, count, resolve);
            s_p.force_identity = 0;
            return;
        }
    }
    draw_stream_inner(prim, base, count, resolve);
}

/* ------------------------------------------------------------------ */
/* rsx_backend vtable                                                  */

static void present_clear_locked(u32 flags, u32 color, float depth,
                                 u8 stencil);
static void present_clear(void *ud, u32 flags, u32 color, float depth,
                          u8 stencil)
{
    (void)ud;
    present_lock();
    present_clear_locked(flags, color, depth, stencil);
    present_unlock();
}
static void present_clear_locked(u32 flags, u32 color, float depth,
                                 u8 stencil)
{
    (void)stencil;
    depth = finite_or(depth, 1.0f);
    if (depth < 0.0f) depth = 0.0f;
    if (depth > 1.0f) depth = 1.0f;
    s_p.clear_argb = color;
    s_p.clears++;
    s_p.clears_since_publish++;
    atomic_fetch_add(&s_p.clears_a, 1);
    s_p.dirty = 1;
    u32 n = s_p.width * s_p.height;
    if (s_p.depth && (flags & 0x01u))
        for (u32 i = 0; i < n; i++) s_p.depth[i] = depth;
    if (!s_p.fb[s_p.back] || !(flags & 0xF0u)) return;
    s_p.fb_scanout[s_p.back] = 0;
    /* CLEAR_SURFACE colour bits 0x10/0x20/0x40/0x80 = R/G/B/A
     * (CELL_GCM_CLEAR_R/G/B/A).  R and B were swapped here, so a
     * partial clear wrote the wrong channel. */
    u32 *fb = s_p.fb[s_p.back];
    u32 keep = 0, fill = 0;
    if (flags & 0x10u) fill |= color & 0x00FF0000u; else keep |= 0x00FF0000u;
    if (flags & 0x20u) fill |= color & 0x0000FF00u; else keep |= 0x0000FF00u;
    if (flags & 0x40u) fill |= color & 0x000000FFu; else keep |= 0x000000FFu;
    if (flags & 0x80u) fill |= color & 0xFF000000u; else keep |= 0xFF000000u;
    if (!keep) {
        for (u32 i = 0; i < n; i++) fb[i] = fill;
    } else {
        for (u32 i = 0; i < n; i++) fb[i] = (fb[i] & keep) | fill;
    }
    /* Mirror clear into guest surface (NV3089 source), sampled
     * rows only for speed when surface == fb size it is exact. */
    if (s_p.state && vm_base && s_p.state->surface_color_offset[0]) {
        const rsx_state *st = s_p.state;
        u32 pitch = st->surface_color_pitch[0];
        u32 cw = st->surface_clip_w, ch = st->surface_clip_h;
        if (cw && ch && cw <= 4096u && ch <= 4096u &&
            pitch >= cw * 4u && pitch <= 32768u) {
            u32 ea = cellGcmResolveLocated(1, st->surface_color_offset[0]);
            if (ea_range_ok(ea, (size_t)(ch - 1u) * pitch +
                                    (size_t)cw * 4u)) {
                u32 val = fill | (keep & 0xFF000000u ? 0xFF000000u : 0u);
                for (u32 yy = 0; yy < ch; yy++) {
                    u8 *row = vm_base + ea + (size_t)yy * pitch;
                    for (u32 xx = 0; xx < cw; xx++) {
                        u8 *d = row + (size_t)xx * 4u;
                        if (flags & 0x80u) d[0] = (u8)(val >> 24);
                        if (flags & 0x10u) d[1] = (u8)(val >> 16);
                        if (flags & 0x20u) d[2] = (u8)(val >> 8);
                        if (flags & 0x40u) d[3] = (u8)val;
                    }
                }
            }
        }
    }
}

static void present_state(void *ud, const rsx_state *state)
{
    (void)ud;
    present_lock();
    s_p.state = state;
    present_unlock();
}

static void present_draw_arrays(void *ud, u32 prim, u32 first, u32 count)
{
    (void)ud;
    present_lock();
    draw_stream(prim, first, count, resolve_linear);
    present_unlock();
}

static void present_draw_indexed(void *ud, u32 prim, u32 offset, u32 count)
{
    (void)ud;
    present_lock();
    draw_stream(prim, offset, count, resolve_indexed);
    present_unlock();
}

static void present_publish(void *ud, u32 buffer_id)
{
    (void)ud; (void)buffer_id;
    ps3native_present_frame();
}

static rsx_backend s_present_backend = {
    .userdata          = &s_p,
    .present           = present_publish,
    .set_render_target = present_state,
    .set_viewport      = present_state,
    .set_vertex_attribs = present_state,
    .clear             = present_clear,
    .draw_arrays       = present_draw_arrays,
    .draw_indexed      = present_draw_indexed,
    /* bind_texture: sampled lazily at draw time from live state,
     * so texture registers written after BEGIN_END still count. */
};

/* ------------------------------------------------------------------ */
/* Public ABI                                                          */

int ps3native_present_init(uint32_t width, uint32_t height)
{
    present_lock();
    if (s_p.fb[0]) {            /* idempotent; keep buffers */
        if ((width && width != s_p.width) ||
            (height && height != s_p.height))
            fprintf(stderr, "[present] re-init %ux%u ignored; "
                            "keeping %ux%u\n",
                    width, height, s_p.width, s_p.height);
        rsx_set_backend(&s_present_backend);
        present_unlock();
        return 0;
    }
    if (!width) width = 1280;
    if (!height) height = 720;
    if (width > PRESENT_MAX_DIM) width = PRESENT_MAX_DIM;
    if (height > PRESENT_MAX_DIM) height = PRESENT_MAX_DIM;
    s_p.width = width;
    s_p.height = height;
    size_t pixels = (size_t)width * height;
    for (int i = 0; i < PRESENT_BUFFERS; i++) {
        s_p.fb[i] = (u32 *)calloc(pixels, sizeof(u32));
        if (!s_p.fb[i]) goto oom;
        /* Dark waiting colour until the guest's first clear/draw. */
        for (size_t k = 0; k < pixels; k++)
            s_p.fb[i][k] = PRESENT_WAITING_ARGB;
    }
    s_p.depth = (float *)malloc(pixels * sizeof(float));
    if (!s_p.depth) goto oom;
    for (size_t k = 0; k < pixels; k++) s_p.depth[k] = 1.0f;
    atomic_store(&s_p.front, 0);
    s_p.back = 1;
    atomic_store(&s_p.counter, 0);
    atomic_store(&s_p.frames, 0);
    atomic_store(&s_p.draws, 0);
    atomic_store(&s_p.clears_a, 0);
    atomic_store(&s_p.blits_a, 0);
    atomic_store(&s_p.nonzero_a, 0);
    rsx_set_backend(&s_present_backend);
    fprintf(stderr, "[present] software RSX backend up %ux%u BGRA8 "
                    "(shell blits front buffer; DXT CPU-decoded)\n",
            width, height);
    fflush(stderr);
    /* Publish the waiting frame now: shell gets pixels + counter>=1
     * immediately, before any guest clear/draw/flip. */
    s_p.dirty = 1;
    present_unlock();
    ps3native_present_frame();
    return 0;
oom:
    /* Leave no half-allocated state a retry would mistake for up. */
    for (int i = 0; i < PRESENT_BUFFERS; i++) {
        free(s_p.fb[i]);
        s_p.fb[i] = NULL;
    }
    free(s_p.depth);
    s_p.depth = NULL;
    s_p.width = s_p.height = 0;
    present_unlock();
    return -1;
}

/* Nonzero-RGB pixel count, sampled every 4th pixel (diagnostic +
 * scanout-vs-backend arbitration). */
static u64 fb_nonzero(const u32 *fb)
{
    u64 nz = 0;
    size_t n = (size_t)s_p.width * s_p.height;
    for (size_t i = 0; i < n; i += 4)
        if (fb[i] & 0x00FFFFFFu) nz++;
    return nz;
}

/* Copy current guest display buffer (NV3089 blit destination /
 * CPU-rendered scanout) into back fb, nearest-scaled.  Returns
 * nonzero sampled pixels copied, 0 if no scanout / all black /
 * unchanged checksum.  Guest bytes A,R,G,B -> fb ARGB u32. */
/* Returns 1 when copied, 0 when a nonzero scanout is present but
 * unchanged (and not forced), -1 when there is no usable scanout
 * (absent, out of bounds, or all black).  The -1 case matters: the
 * caller must not keep showing the previous scanout frame after the
 * guest's display buffer goes black / is unregistered. */
static int scanout_copy(int force)
{
    if (!vm_base) return -1;
    u32 off = 0, pitch = 0, gw = 0, gh = 0;
    if (!cellGcm_current_scanout(&off, &pitch, &gw, &gh)) return -1;
    if (!gw || !gh || gw > 4096u || gh > 4096u ||
        pitch < gw * 4u || pitch > 32768u) return -1;
    u32 ea = cellGcmResolveLocated(1, off);
    if (!ea_range_ok(ea, (size_t)(gh - 1u) * pitch + (size_t)gw * 4u))
        return -1;
    const u8 *src = vm_base + ea;
    u64 nz = 0, csum = 1469598103934665603ull;
    /* Geometry is part of the identity: the same sampled pixels at a
     * different offset/pitch/size are a different frame, and alpha
     * counts too (the old checksum ignored all four). */
    csum ^= (u64)off << 32 | pitch;
    csum *= 1099511628211ull;
    csum ^= (u64)gw << 32 | gh;
    csum *= 1099511628211ull;
    for (u32 y = 0; y < gh; y += 2) {
        const u8 *row = src + (size_t)y * pitch;
        for (u32 x = 0; x < gw; x += 2) {
            const u8 *px = row + (size_t)x * 4u;
            if (px[1] | px[2] | px[3]) nz++;
            csum ^= (u64)px[0] << 24 | (u64)px[1] << 16 |
                    (u64)px[2] << 8 | px[3];
            csum *= 1099511628211ull;
        }
    }
    if (!nz) {
        s_p.scanout_checksum = 0;
        return -1;
    }
    if (!force && csum == s_p.scanout_checksum &&
        off == s_p.scanout_off && pitch == s_p.scanout_pitch &&
        gw == s_p.scanout_w && gh == s_p.scanout_h)
        return 0;
    u32 *fb = s_p.fb[s_p.back];
    for (u32 y = 0; y < s_p.height; y++) {
        const u8 *row = src + (size_t)((u64)y * gh / s_p.height) * pitch;
        u32 *dst = fb + (size_t)y * s_p.width;
        for (u32 x = 0; x < s_p.width; x++) {
            const u8 *px = row + (size_t)((u64)x * gw / s_p.width) * 4u;
            dst[x] = 0xFF000000u | ((u32)px[1] << 16) |
                     ((u32)px[2] << 8) | px[3];
        }
    }
    s_p.scanout_checksum = csum;
    s_p.scanout_off = off; s_p.scanout_pitch = pitch;
    s_p.scanout_w = gw; s_p.scanout_h = gh;
    s_p.scanout_copies++;
    atomic_fetch_add(&s_p.blits_a, 1);
    return 1;
}

static void present_frame_locked(void);
void ps3native_present_frame(void)
{
    present_lock();
    present_frame_locked();
    present_unlock();
}
static void present_frame_locked(void)
{
    if (!s_p.fb[0]) return;
    /* Arbitration: backend draws are authoritative when they
     * produced visible pixels.  When this flip had no draws, or
     * backend frame is (near-)black while guest scanout (NV3089
     * blit / CPU render) has content, scanout wins -- that was
     * the black-fullscreen gate: blitted frames never entered
     * this framebuffer at all. */
    {
        u64 backend_nz = fb_nonzero(s_p.fb[s_p.back]);
        size_t sampled = (size_t)s_p.width * s_p.height / 4u;
        int backend_black = backend_nz * 1000u < sampled; /* <0.1% */
        if (!s_p.draws_since_publish || backend_black) {
            /* Force the copy when the back buffer does not already
             * hold this scanout (e.g. it was just cleared black):
             * the unchanged-checksum shortcut used to publish that
             * black clear instead of the still-current scanout. */
            int force = backend_black || !s_p.fb_scanout[s_p.back];
            int scan = scanout_copy(force);
            if (scan > 0) {
                s_p.fb_scanout[s_p.back] = 1;
                s_p.dirty = 1;
            } else if (scan < 0 && s_p.fb_scanout[s_p.back] &&
                       !s_p.draws_since_publish) {
                /* Scanout went black/gone: drop the stale copy
                 * instead of presenting it forever. */
                u32 *fb = s_p.fb[s_p.back];
                size_t n = (size_t)s_p.width * s_p.height;
                for (size_t i = 0; i < n; i++) fb[i] = 0xFF000000u;
                s_p.fb_scanout[s_p.back] = 0;
                s_p.dirty = 1;
            }
        }
        atomic_store(&s_p.nonzero_a,
                     fb_nonzero(s_p.fb[s_p.back]));
    }
    if (!s_p.dirty) {
        /* Counter is the shell's pixels-version: advancing it on a
         * clean flip made the shell re-upload an unchanged frame
         * every tick and inflated FPS.  Keep since-publish counts
         * for the next real publish instead of discarding them. */
        s_p.pixels_this_frame = 0;
        s_p.logged_budget = 0;
        return;
    }
    s_p.dirty = 0;
    int old_front = atomic_load(&s_p.front);
    atomic_store(&s_p.front, s_p.back);
    s_p.back = (0 + 1 + 2) - old_front - atomic_load(&s_p.front);
    if (s_p.back < 0 || s_p.back >= PRESENT_BUFFERS ||
        s_p.back == atomic_load(&s_p.front))
        s_p.back = (atomic_load(&s_p.front) + 1) % PRESENT_BUFFERS;
    memcpy(s_p.fb[s_p.back], s_p.fb[atomic_load(&s_p.front)],
           (size_t)s_p.width * s_p.height * sizeof(u32));
    s_p.fb_scanout[s_p.back] = s_p.fb_scanout[atomic_load(&s_p.front)];
    unsigned long long frames =
        atomic_fetch_add(&s_p.frames, 1) + 1;
    atomic_fetch_add(&s_p.counter, 1);
    s_p.pixels_this_frame = 0;
    s_p.logged_budget = 0;
    if (frames <= 3 || frames % 60 == 0) {
        u32 centre = s_p.fb[atomic_load(&s_p.front)]
            [(size_t)(s_p.height / 2) * s_p.width + s_p.width / 2];
        fprintf(stderr, "[present] frame %llu draws %llu (+%llu) "
                        "(textured %llu, dropped %llu) clears %llu (+%llu) "
                        "scanout_copies %llu nonzero %llu centre BGRA %08X "
                        "clear %08X\n",
                frames,
                (unsigned long long)atomic_load(&s_p.draws),
                (unsigned long long)s_p.draws_since_publish,
                (unsigned long long)s_p.textured_draws,
                (unsigned long long)s_p.dropped_draws,
                (unsigned long long)s_p.clears,
                (unsigned long long)s_p.clears_since_publish,
                (unsigned long long)s_p.scanout_copies,
                (unsigned long long)atomic_load(&s_p.nonzero_a),
                centre, s_p.clear_argb);
        fflush(stderr);
    }
    s_p.draws_since_publish = 0;
    s_p.clears_since_publish = 0;
}

const void *ps3native_guest_frame_pixels(void)
{
    if (!s_p.fb[0]) return NULL;
    int front = atomic_load(&s_p.front);
    if (front < 0 || front >= PRESENT_BUFFERS) return NULL;
    return s_p.fb[front];
}

uint32_t ps3native_guest_frame_width(void)
{
    return s_p.fb[0] ? s_p.width : 0;
}
uint32_t ps3native_guest_frame_height(void)
{
    return s_p.fb[0] ? s_p.height : 0;
}

uint64_t ps3native_guest_frame_counter(void)
{
    return (uint64_t)atomic_load(&s_p.counter);
}

uint64_t ps3native_guest_presented(void)
{
    return (uint64_t)atomic_load(&s_p.frames);
}

uint64_t ps3native_guest_draws(void)
{
    return (uint64_t)atomic_load(&s_p.draws);
}

uint64_t ps3native_guest_clears(void)
{
    return (uint64_t)atomic_load(&s_p.clears_a);
}

uint64_t ps3native_guest_blits(void)
{
    return (uint64_t)atomic_load(&s_p.blits_a);
}

uint64_t ps3native_guest_nonzero(void)
{
    return (uint64_t)atomic_load(&s_p.nonzero_a);
}
#endif /* rsx_commands.h present */
