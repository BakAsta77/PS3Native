/* Host harness for app/guest_present.c (stage 3 present backend).
 *
 * Links the real backend plus upstream rsx_vertex_fetch.c and
 * rsx_texture_layout.c against a fake guest memory, then drives the
 * rsx_backend vtable the way rsx_commands.c does: clear, textured
 * quad (DXT1, CPU-decoded), indexed triangle, publish, and checks
 * the BGRA front buffer the shell would blit.  Built and run by
 * tests/test_guest_present.py; not part of the guest dylib.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "guest_present.h"
#include "rsx_commands.h"
#include "rsx_vertex_fetch.h"

/* --- stubs for the runtime symbols guest_present.c references --- */
u8 *vm_base;
static rsx_backend *s_backend;
void rsx_set_backend(rsx_backend *backend) { s_backend = backend; }
u32 cellGcmResolveOffset(u32 offset) { return offset; }
u32 cellGcmResolveLocated(int location, u32 offset)
{
    (void)location;
    return offset;
}
/* Fake scanout registry: test sets these to simulate NV3089 blit
 * landing in guest display buffer. */
static u32 s_scan_off, s_scan_pitch, s_scan_w, s_scan_h;
int cellGcm_current_scanout(u32 *off, u32 *pitch, u32 *w, u32 *h)
{
    if (!s_scan_w) return 0;
    *off = s_scan_off; *pitch = s_scan_pitch; *w = s_scan_w; *h = s_scan_h;
    return 1;
}

static int failures;
#define CHECK(cond, ...) do {                                   \
        if (!(cond)) {                                          \
            printf("FAIL %s:%d: ", __FILE__, __LINE__);         \
            printf(__VA_ARGS__);                                \
            printf("\n");                                       \
            failures++;                                         \
        }                                                       \
    } while (0)

static void put_bef(u32 off, float v)
{
    u32 w;
    memcpy(&w, &v, 4);
    vm_base[off]     = (u8)(w >> 24);
    vm_base[off + 1] = (u8)(w >> 16);
    vm_base[off + 2] = (u8)(w >> 8);
    vm_base[off + 3] = (u8)w;
}

static void put_vec4(u32 off, float x, float y, float z, float w)
{
    put_bef(off, x); put_bef(off + 4, y);
    put_bef(off + 8, z); put_bef(off + 12, w);
}

static u32 pixel_at(u32 x, u32 y)
{
    const u32 *fb = (const u32 *)ps3native_guest_frame_pixels();
    return fb[y * ps3native_guest_frame_width() + x];
}

int main(void)
{
    vm_base = (u8 *)calloc(1, 1u << 20);
    if (!vm_base) return 2;

    CHECK(ps3native_guest_frame_counter() == 0,
          "counter not 0 before init");
    CHECK(ps3native_guest_presented() == 0 &&
          ps3native_guest_draws() == 0, "stats not 0 before init");
    CHECK(ps3native_present_init(64, 64) == 0, "present_init failed");
    CHECK(s_backend != NULL, "backend not registered");
    CHECK(ps3native_guest_frame_width() == 64 &&
          ps3native_guest_frame_height() == 64, "frame size wrong");
    /* Waiting frame published by init: counter>=1, distinct dark
     * slate (not black), presented counts it, no draws yet. */
    CHECK(ps3native_guest_frame_counter() == 1,
          "waiting frame not published at init, counter=%llu",
          (unsigned long long)ps3native_guest_frame_counter());
    CHECK(pixel_at(32, 32) == 0xFF1B2431u,
          "waiting centre = %08X, want dark slate", pixel_at(32, 32));
    CHECK(ps3native_guest_presented() == 1, "presented after init");
    CHECK(ps3native_guest_draws() == 0, "draws after init");

    rsx_state st;
    memset(&st, 0, sizeof st);
    for (int i = 0; i < RSX_MAX_VERTEX_ATTRIBS; i++)
        st.vertex_data4f[i][3] = 1.0f;
    st.color_mask = 0x01010101u;
    s_backend->set_render_target(s_backend->userdata, &st);

    /* Clear to blue, publish: shell-visible BGRA centre = blue. */
    s_backend->clear(s_backend->userdata, 0xF1, 0xFF0000FFu, 1.0f, 0);
    ps3native_present_frame();
    CHECK(ps3native_guest_frame_counter() == 2, "counter after clear");
    CHECK(ps3native_guest_presented() == 2, "presented after clear");
    CHECK(pixel_at(32, 32) == 0xFF0000FFu,
          "centre after blue clear = %08X", pixel_at(32, 32));
    /* Clean flip: counter is pixels-version, must NOT advance
     * (shell would re-upload unchanged frame / inflate FPS). */
    ps3native_present_frame();
    CHECK(ps3native_guest_frame_counter() == 2,
          "clean flip advanced counter");
    CHECK(ps3native_guest_presented() == 2,
          "empty flip counted as presented-with-pixels");
    CHECK(pixel_at(32, 32) == 0xFF0000FFu,
          "empty flip changed pixels: %08X", pixel_at(32, 32));

    /* Guest memory layout (offsets into vm_base):
     *   0x1000 positions (4 x float4 BE), 0x1100 colours,
     *   0x1200 texcoords, 0x2000 DXT1 texture, 0x8000 indices. */
    /* Left-half quad as a triangle strip: BL, BR, TL, TR in NDC. */
    put_vec4(0x1000, -1, -1, 0, 1);
    put_vec4(0x1010,  0, -1, 0, 1);
    put_vec4(0x1020, -1,  1, 0, 1);
    put_vec4(0x1030,  0,  1, 0, 1);
    for (int i = 0; i < 4; i++) put_vec4(0x1100 + i * 16, 1, 1, 1, 1);
    put_vec4(0x1200, 0, 1, 0, 1);
    put_vec4(0x1210, 1, 1, 0, 1);
    put_vec4(0x1220, 0, 0, 0, 1);
    put_vec4(0x1230, 1, 0, 0, 1);
    /* DXT1 4x4: c0 = red (0xF800 LE), c1 = blue, all indices 0. */
    vm_base[0x2000] = 0x00; vm_base[0x2001] = 0xF8;
    vm_base[0x2002] = 0x1F; vm_base[0x2003] = 0x00;

    st.vertex_attribs[0] = (rsx_vertex_attrib){
        .offset = 0x1000, .stride = 16, .size = 4, .type = 2, .enabled = 1 };
    st.vertex_attribs[3] = (rsx_vertex_attrib){
        .offset = 0x1100, .stride = 16, .size = 4, .type = 2, .enabled = 1 };
    st.vertex_attribs[8] = (rsx_vertex_attrib){
        .offset = 0x1200, .stride = 16, .size = 4, .type = 2, .enabled = 1 };
    st.textures[0].offset = 0x2000;
    st.textures[0].format = 1u | (0x86u << 8);  /* local, DXT1 */
    st.textures[0].control0 = 0x80000000u;      /* enabled */
    st.textures[0].image_rect = (4u << 16) | 4u;

    s_backend->draw_arrays(s_backend->userdata,
                           RSX_PRIMITIVE_TRIANGLE_STRIP, 0, 4);
    ps3native_present_frame();
    CHECK(ps3native_guest_frame_counter() == 3, "counter after quad");
    CHECK(ps3native_guest_presented() == 3, "presented after quad");
    CHECK(ps3native_guest_draws() == 1, "draws after quad");
    u32 left = pixel_at(16, 32), right = pixel_at(48, 32);
    CHECK(((left >> 16) & 0xFFu) > 200 && (left & 0xFFu) < 60,
          "left half should be DXT red, got %08X", left);
    CHECK(right == 0xFF0000FFu,
          "right half should stay clear blue, got %08X", right);

    /* Indexed green triangle over the right half: colour from the
     * constant register, texture unit disabled. */
    put_vec4(0x1040, 0, -1, 0, 1);
    put_vec4(0x1050, 1, -1, 0, 1);
    put_vec4(0x1060, 1,  1, 0, 1);
    /* u16 BE indices 4,5,6 at 0x8000.  Format lives in
     * index_array_dma: location [3:0]=0 local, type [7:4]=1 u16. */
    vm_base[0x8001] = 4; vm_base[0x8003] = 5; vm_base[0x8005] = 6;
    st.index_array_offset = 0x8000u;
    st.index_array_dma = 0x10u;
    st.vertex_attribs[3].enabled = 0;
    st.vertex_attribs[8].enabled = 0;
    st.vertex_data4f[3][0] = 0; st.vertex_data4f[3][1] = 1;
    st.vertex_data4f[3][2] = 0; st.vertex_data4f[3][3] = 1;
    st.textures[0].control0 = 0;
    s_backend->draw_indexed(s_backend->userdata,
                            RSX_PRIMITIVE_TRIANGLES, 0, 3);
    ps3native_present_frame();
    u32 green = pixel_at(56, 48);
    CHECK(((green >> 8) & 0xFFu) > 200 && ((green >> 16) & 0xFFu) < 60,
          "indexed triangle should be green, got %08X", green);
    /* Previous frame carried forward where nothing redrew. */
    CHECK(((pixel_at(16, 32) >> 16) & 0xFFu) > 200,
          "left half lost across publish: %08X", pixel_at(16, 32));

    /* MVP heuristic: constant rows scale 0.5 -> the same quad now
     * covers only the centre-left; far left keeps the old image
     * only where the scaled quad does not reach after a clear. */
    s_backend->clear(s_backend->userdata, 0xF1, 0xFF000000u, 1.0f, 0);
    st.vertex_constants[0][0] = 0.5f;
    st.vertex_constants[1][1] = 0.5f;
    st.vertex_constants[2][2] = 1.0f;
    st.vertex_constants[3][3] = 1.0f;
    st.vertex_attribs[3].enabled = 1;
    st.vertex_attribs[8].enabled = 1;
    st.textures[0].control0 = 0x80000000u;
    s_backend->draw_arrays(s_backend->userdata,
                           RSX_PRIMITIVE_TRIANGLE_STRIP, 0, 4);
    ps3native_present_frame();
    CHECK(((pixel_at(24, 32) >> 16) & 0xFFu) > 200,
          "scaled quad centre-left should be red, got %08X",
          pixel_at(24, 32));
    CHECK(pixel_at(4, 32) == 0xFF000000u,
          "scaled quad should not reach x=4, got %08X", pixel_at(4, 32));

    CHECK(ps3native_guest_draws() == 3,
          "total draws = %llu, want 3",
          (unsigned long long)ps3native_guest_draws());
    CHECK(ps3native_guest_presented() == 5,
          "total presented = %llu, want 5 (waiting+clear+3 draws)",
          (unsigned long long)ps3native_guest_presented());

    /* Scanout/blit gate: clear black, no draws, guest display
     * buffer holds magenta (A,R,G,B bytes) -> present must copy
     * scanout, not publish black. */
    s_backend->clear(s_backend->userdata, 0xF1, 0xFF000000u, 1.0f, 0);
    ps3native_present_frame();
    CHECK(pixel_at(32, 32) == 0xFF000000u, "pre-scanout black");
    s_scan_off = 0x40000; s_scan_pitch = 64 * 4; s_scan_w = 64; s_scan_h = 64;
    for (int i = 0; i < 64 * 64; i++) {
        vm_base[0x40000 + i * 4 + 0] = 0xFF;
        vm_base[0x40000 + i * 4 + 1] = 0xFF;
        vm_base[0x40000 + i * 4 + 2] = 0x00;
        vm_base[0x40000 + i * 4 + 3] = 0xFF;
    }
    ps3native_present_frame();
    CHECK(pixel_at(32, 32) == 0xFFFF00FFu,
          "scanout magenta not presented: %08X", pixel_at(32, 32));
    CHECK(ps3native_guest_blits() >= 1, "blits counter");
    CHECK(ps3native_guest_nonzero() > 0, "nonzero counter");
    CHECK(ps3native_guest_clears() >= 1, "clears counter");

    /* Textured draw with default black vertex colour (attr3
     * disabled, reset 0,0,0,1) must not multiply texture black. */
    s_scan_w = 0;
    memset(&st.vertex_constants, 0, sizeof st.vertex_constants);
    st.vertex_attribs[3].enabled = 0;
    st.vertex_data4f[3][0] = st.vertex_data4f[3][1] =
        st.vertex_data4f[3][2] = 0; st.vertex_data4f[3][3] = 1;
    st.vertex_attribs[8].enabled = 1;
    st.textures[0].control0 = 0x80000000u;
    s_backend->clear(s_backend->userdata, 0xF1, 0xFF000000u, 1.0f, 0);
    s_backend->draw_arrays(s_backend->userdata,
                           RSX_PRIMITIVE_TRIANGLE_STRIP, 0, 4);
    ps3native_present_frame();
    CHECK(((pixel_at(16, 32) >> 16) & 0xFFu) > 200,
          "black-attr textured quad should be red: %08X", pixel_at(16, 32));

    /* Mirror: draw into named guest surface, guest bytes get
     * A,R,G,B pixel (NV3089 source). */
    st.surface_color_offset[0] = 0x50000;
    st.surface_color_pitch[0] = 64 * 4;
    st.surface_clip_w = 64; st.surface_clip_h = 64;
    s_backend->draw_arrays(s_backend->userdata,
                           RSX_PRIMITIVE_TRIANGLE_STRIP, 0, 4);
    ps3native_present_frame();
    {
        const u8 *px = vm_base + 0x50000 + (32 * 64 + 16) * 4;
        CHECK(px[1] > 200 && px[3] < 60,
              "mirrored guest surface pixel A=%u R=%u G=%u B=%u",
              px[0], px[1], px[2], px[3]);
    }
    st.surface_color_offset[0] = 0;

    /* Clear RB order: R-only partial clear (0x10) over blue keeps
     * B, adds R -> magenta; B-only (0x40) over red keeps R. */
    s_backend->clear(s_backend->userdata, 0xF1, 0xFF0000FFu, 1.0f, 0);
    s_backend->clear(s_backend->userdata, 0x11, 0xFFFF0000u, 1.0f, 0);
    ps3native_present_frame();
    CHECK(pixel_at(32, 32) == 0xFFFF00FFu,
          "R-only clear = %08X, want magenta", pixel_at(32, 32));

    /* color_mask=0 writes nothing (depth-only pass). */
    st.color_mask = 0;
    st.vertex_attribs[3].enabled = 1;
    s_backend->draw_arrays(s_backend->userdata,
                           RSX_PRIMITIVE_TRIANGLE_STRIP, 0, 4);
    ps3native_present_frame();
    CHECK(pixel_at(16, 32) == 0xFFFF00FFu,
          "color_mask=0 leaked colour: %08X", pixel_at(16, 32));
    st.color_mask = 0x01010101u;

    /* force_identity: garbage MVP constants (scale 100) make every
     * vertex fail; identity retry must still draw the quad. */
    s_backend->clear(s_backend->userdata, 0xF1, 0xFF000000u, 1.0f, 0);
    st.vertex_constants[0][0] = 100.0f;
    st.vertex_constants[1][1] = 100.0f;
    st.vertex_constants[2][2] = 1.0f;
    st.vertex_constants[3][3] = 1.0f;
    s_backend->draw_arrays(s_backend->userdata,
                           RSX_PRIMITIVE_TRIANGLE_STRIP, 0, 4);
    ps3native_present_frame();
    CHECK(((pixel_at(16, 32) >> 16) & 0xFFu) > 200,
          "force_identity retry did not draw: %08X", pixel_at(16, 32));
    memset(&st.vertex_constants, 0, sizeof st.vertex_constants);

    /* Scanout stale/unchanged: magenta scanout wins over a black
     * clear, again after a second black clear (unchanged checksum
     * must not publish the clear), and disappears when the display
     * buffer goes black instead of lingering forever. */
    s_scan_off = 0x40000; s_scan_pitch = 64 * 4; s_scan_w = 64; s_scan_h = 64;
    for (int i = 0; i < 64 * 64; i++) {
        vm_base[0x40000 + i * 4 + 0] = 0xFF;
        vm_base[0x40000 + i * 4 + 1] = 0xFF;
        vm_base[0x40000 + i * 4 + 2] = 0x00;
        vm_base[0x40000 + i * 4 + 3] = 0xFF;
    }
    s_backend->clear(s_backend->userdata, 0xF1, 0xFF000000u, 1.0f, 0);
    ps3native_present_frame();
    CHECK(pixel_at(32, 32) == 0xFFFF00FFu,
          "scanout after black clear = %08X", pixel_at(32, 32));
    s_backend->clear(s_backend->userdata, 0xF1, 0xFF000000u, 1.0f, 0);
    ps3native_present_frame();
    CHECK(pixel_at(32, 32) == 0xFFFF00FFu,
          "unchanged scanout lost after 2nd clear = %08X",
          pixel_at(32, 32));
    memset(vm_base + 0x40000, 0, 64 * 64 * 4);
    ps3native_present_frame();
    CHECK(pixel_at(32, 32) == 0xFF000000u,
          "stale scanout kept after going black = %08X",
          pixel_at(32, 32));
    s_scan_w = 0;

    /* Texture EA cap: a wrapped/huge texture offset must be refused
     * (untextured white quad), not read out of the guest arena. */
    st.vertex_attribs[3].enabled = 1;
    st.vertex_attribs[8].enabled = 1;
    st.textures[0].control0 = 0x80000000u;
    st.textures[0].offset = 0xFFFFFFF0u;
    s_backend->clear(s_backend->userdata, 0xF1, 0xFF000000u, 1.0f, 0);
    s_backend->draw_arrays(s_backend->userdata,
                           RSX_PRIMITIVE_TRIANGLE_STRIP, 0, 4);
    ps3native_present_frame();
    CHECK(pixel_at(16, 32) == 0xFFFFFFFFu,
          "huge-EA texture not refused: %08X", pixel_at(16, 32));
    st.textures[0].offset = 0x2000;

    /* Pitch is part of the texture identity: same offset/format,
     * pitch 16 (tight red rows) then pitch 32 (rows land on blue). */
    for (int i = 0; i < 256; i++) {
        u8 *px = vm_base + 0x3000 + i * 4;
        px[0] = 0xFF; px[1] = 0xFF; px[2] = 0; px[3] = 0; /* red */
    }
    for (int r = 2; r < 4; r++)
        for (int i = 0; i < 4; i++) {
            u8 *px = vm_base + 0x3000 + r * 32 + i * 4;
            px[0] = 0xFF; px[1] = 0; px[2] = 0; px[3] = 0xFF; /* blue */
        }
    st.textures[0].offset = 0x3000;
    st.textures[0].format = 1u | (0xA5u << 8); /* local, linear A8R8G8B8 */
    st.textures[0].control3 = 16;
    s_backend->clear(s_backend->userdata, 0xF1, 0xFF000000u, 1.0f, 0);
    s_backend->draw_arrays(s_backend->userdata,
                           RSX_PRIMITIVE_TRIANGLE_STRIP, 0, 4);
    ps3native_present_frame();
    CHECK(((pixel_at(16, 8) >> 16) & 0xFFu) > 200,
          "pitch16 texture should be red: %08X", pixel_at(16, 8));
    st.textures[0].control3 = 32;
    s_backend->clear(s_backend->userdata, 0xF1, 0xFF000000u, 1.0f, 0);
    s_backend->draw_arrays(s_backend->userdata,
                           RSX_PRIMITIVE_TRIANGLE_STRIP, 0, 4);
    ps3native_present_frame();
    CHECK((pixel_at(16, 56) & 0xFFu) > 200 &&
          ((pixel_at(16, 56) >> 16) & 0xFFu) < 60,
          "pitch32 texture bottom should be blue: %08X",
          pixel_at(16, 56));
    st.textures[0].offset = 0x2000;
    st.textures[0].format = 1u | (0x86u << 8);
    st.textures[0].control3 = 0;

    /* NaN vertex colour must not reach a float->int cast (UB) or
     * poison the framebuffer. */
    st.vertex_attribs[3].enabled = 0;
    st.vertex_attribs[8].enabled = 0;
    {
        u32 nan_bits = 0x7FC00000u;
        memcpy(&st.vertex_data4f[3][0], &nan_bits, 4);
    }
    st.vertex_data4f[3][1] = 0; st.vertex_data4f[3][2] = 0;
    st.vertex_data4f[3][3] = 1;
    s_backend->clear(s_backend->userdata, 0xF1, 0xFF000000u, 1.0f, 0);
    s_backend->draw_arrays(s_backend->userdata,
                           RSX_PRIMITIVE_TRIANGLE_STRIP, 0, 4);
    ps3native_present_frame();
    CHECK(pixel_at(16, 32) == 0xFF000000u,
          "NaN colour frame = %08X, want opaque black",
          pixel_at(16, 32));

    /* Alpha-discarded pixels must not write depth: red alpha-0 quad
     * at z=0, then green alpha-1 quad at the same z must still pass
     * LESS against the cleared depth. */
    st.depth_test_enable = 1; st.depth_func = 0x0201; st.depth_mask = 1;
    st.alpha_test_enable = 1; st.alpha_func = 0x0204; st.alpha_ref = 128;
    s_backend->clear(s_backend->userdata, 0xF1, 0xFF000000u, 1.0f, 0);
    st.vertex_data4f[3][0] = 1; st.vertex_data4f[3][1] = 0;
    st.vertex_data4f[3][2] = 0; st.vertex_data4f[3][3] = 0;
    s_backend->draw_arrays(s_backend->userdata,
                           RSX_PRIMITIVE_TRIANGLE_STRIP, 0, 4);
    st.vertex_data4f[3][0] = 0; st.vertex_data4f[3][1] = 1;
    st.vertex_data4f[3][3] = 1;
    s_backend->draw_arrays(s_backend->userdata,
                           RSX_PRIMITIVE_TRIANGLE_STRIP, 0, 4);
    ps3native_present_frame();
    CHECK(((pixel_at(16, 32) >> 8) & 0xFFu) > 200,
          "alpha-discarded draw stamped depth: %08X",
          pixel_at(16, 32));
    st.depth_test_enable = 0; st.alpha_test_enable = 0;

    if (failures) {
        printf("guest_present harness: %d failure(s)\n", failures);
        return 1;
    }
    printf("guest_present harness: all checks passed\n");
    return 0;
}
