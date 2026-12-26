/*
 * PS3Native host bridge -- shared-memory contract between the iOS
 * shell (Swift: GameController + touch HUD + AVAudioEngine) and the
 * guest dylib (app/stubs/sdl_shim.c, serving cellPad/cellAudio).
 *
 * Design choice (stage 3): ONE exported struct, no callbacks.
 * The guest is dlopen'd into the shell process, so the shell dlsyms
 * `ps3native_host_bridge`, verifies magic/version, and then:
 *   - writes pad state (merged physical controller + touch HUD,
 *     slot 0) whenever input changes / on a display-link tick,
 *   - pulls interleaved stereo float32 audio from the ring in its
 *     AVAudioSourceNode render block.
 * The guest shim reads pad state in SDL_GameControllerGetButton/Axis
 * and pushes audio in SDL_QueueAudio.  No callback lifetime or
 * reentrancy hazards: if the shell never attaches (old shell, demo
 * guest), `attached` stays 0 and the shim keeps its previous honest
 * no-device behaviour (0 joysticks, audio open fails, cellAudio
 * paces silently on the clock).
 *
 * Concurrency: single-producer/single-consumer per field group.
 *   - pad fields: shell writes, guest reads (aligned 32/16-bit
 *     accesses; a torn snapshot across fields is one frame of
 *     mixed input at worst, same as real SDL polling).
 *   - audio ring: guest is the only writer of audio_write_frames,
 *     shell the only writer of audio_read_frames; both are monotonic
 *     frame counters (wrap at 2^32 frames = ~24.8 h at 48 kHz, and
 *     unsigned subtraction stays correct across the wrap).
 *     Guest publishes samples then release-stores the write counter;
 *     shell reads the counter then the samples.
 *   - rumble_*: guest writes + bumps rumble_seq; shell polls seq.
 *   - audio_flush_seq: guest bumps on open/close/clear and waits
 *     (bounded, producers locked out) for the shell to set
 *     read = write (discard queued audio) before publishing open --
 *     keeps read counter single-writer and stops the flush from
 *     discarding audio queued after the open.
 *
 * The Swift side does NOT mirror this struct: it reads pad_offset /
 * ring_offset / ring_capacity_frames out of the header and accesses
 * fields by the byte offsets documented below, verifying magic,
 * version and struct_size first.  Bump PS3NATIVE_BRIDGE_VERSION on
 * any layout change; old shells then refuse to attach instead of
 * corrupting memory.
 */
#ifndef PS3NATIVE_HOST_BRIDGE_H
#define PS3NATIVE_HOST_BRIDGE_H

#include <stddef.h>

#define PS3NATIVE_BRIDGE_MAGIC   0x50534E42u /* "PSNB" */
#define PS3NATIVE_BRIDGE_VERSION 1u
#define PS3NATIVE_BRIDGE_PADS    4u
/* 16384 stereo frames = ~341 ms at 48 kHz.  cellAudio's room check
 * keeps at most 4 blocks (1024 frames) queued, so the ring is mostly
 * headroom for shell scheduling stalls, not latency. */
#define PS3NATIVE_BRIDGE_RING_FRAMES 16384u

/* Button bitmask indexes match SDL_GameControllerButton (SDL.h):
 * A=0 B=1 X=2 Y=3 BACK=4 GUIDE=5 START=6 LEFTSTICK=7 RIGHTSTICK=8
 * LEFTSHOULDER=9 RIGHTSHOULDER=10 DPAD_UP=11 DPAD_DOWN=12
 * DPAD_LEFT=13 DPAD_RIGHT=14.  Face buttons are POSITIONAL (A =
 * bottom = Cross, B = right = Circle, X = left = Square, Y = top =
 * Triangle), matching cellPad's mapping.  Axes match
 * SDL_GameControllerAxis: LEFTX=0 LEFTY=1 RIGHTX=2 RIGHTY=3
 * TRIGGERLEFT=4 TRIGGERRIGHT=5, sticks -32768..32767 with +Y DOWN
 * (SDL convention; cellPad converts), triggers 0..32767. */
typedef struct Ps3NativeBridgePad {
    unsigned int connected;      /* +0  shell: 1 = device present   */
    unsigned int buttons;        /* +4  shell: bitmask, see above   */
    short        axes[6];        /* +8  shell: SDL axis order       */
    char         name[64];       /* +20 shell: NUL-terminated label */
} Ps3NativeBridgePad;            /* 84 bytes                        */

typedef struct Ps3NativeHostBridge {
    unsigned int magic;          /* +0  guest init: PS3NATIVE_BRIDGE_MAGIC */
    unsigned int version;        /* +4  guest init: PS3NATIVE_BRIDGE_VERSION */
    unsigned int struct_size;    /* +8  guest init: sizeof(this struct) */
    unsigned int attached;       /* +12 shell: 1 once bridge is live */
    unsigned int audio_ready;    /* +16 shell: 1 = engine running, ring drained */
    unsigned int audio_open;     /* +20 guest: SDL_OpenAudioDevice succeeded */
    unsigned int audio_paused;   /* +24 guest: SDL_PauseAudioDevice state */
    unsigned int audio_flush_seq;/* +28 guest: bump = discard queued */
    unsigned int audio_write_frames; /* +32 guest-only writer */
    unsigned int audio_read_frames;  /* +36 shell-only writer */
    unsigned int audio_dropped_frames;  /* +40 guest: ring-full drops */
    unsigned int audio_underrun_frames; /* +44 shell: silence filled */
    unsigned int rumble_supported;   /* +48 shell: 1 = rumble applied */
    unsigned int rumble_seq;     /* +52 guest: bump per rumble cmd */
    unsigned int rumble_lo;      /* +56 guest: 0..65535 */
    unsigned int rumble_hi;      /* +60 guest: 0..65535 */
    unsigned int rumble_duration_ms; /* +64 guest */
    unsigned int ring_capacity_frames; /* +68 guest init */
    unsigned int pad_offset;     /* +72 guest init: offsetof(pads) */
    unsigned int ring_offset;    /* +76 guest init: offsetof(ring) */
    Ps3NativeBridgePad pads[PS3NATIVE_BRIDGE_PADS]; /* +80 */
    float ring[PS3NATIVE_BRIDGE_RING_FRAMES * 2u];  /* interleaved L,R */
} Ps3NativeHostBridge;

/* The one exported symbol.  Defined in sdl_shim.c with magic/version/
 * sizes pre-initialised; everything else starts zeroed (detached). */
extern Ps3NativeHostBridge ps3native_host_bridge;

#endif /* PS3NATIVE_HOST_BRIDGE_H */
