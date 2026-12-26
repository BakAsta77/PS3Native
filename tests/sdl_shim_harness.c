/* Host harness for app/stubs/sdl_shim.c (audit 2026-12-26):
 * audio lock/flush/atomics, controller refcount + foreign-handle
 * rejection, event synthesis, honest no-device behaviour.
 * Build (see CMakeLists non-iOS tests):
 *   cc -Iapp/stubs/include tests/sdl_shim_harness.c app/stubs/sdl_shim.c
 * The shim declares nanosleep/__error itself; on the Linux host
 * __error is provided below (glibc name is __errno_location). */
#define _POSIX_C_SOURCE 200809L
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#include <SDL2/SDL.h>
#include <ps3native_host_bridge.h>

extern Ps3NativeHostBridge ps3native_host_bridge;
static _Thread_local int host_errno;
int *__error(void) { return &host_errno; }

static int failures;
#define CHECK(cond, ...) do { \
    if (!(cond)) { failures++; \
        fprintf(stderr, "FAIL %s:%d: ", __FILE__, __LINE__); \
        fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } \
} while (0)

/* Simulated shell: applies audio flushes like HostBridge does. */
static volatile int shell_run;
static void *shell_thread(void *arg)
{
    (void)arg;
    unsigned seen_flush = 0;
    while (shell_run) {
        unsigned seq = __atomic_load_n(
            &ps3native_host_bridge.audio_flush_seq, __ATOMIC_ACQUIRE);
        if (seq != seen_flush) {
            seen_flush = seq;
            unsigned write = __atomic_load_n(
                &ps3native_host_bridge.audio_write_frames,
                __ATOMIC_ACQUIRE);
            __atomic_store_n(&ps3native_host_bridge.audio_read_frames,
                             write, __ATOMIC_RELEASE);
        }
        struct timespec ts = {0, 200000};
        nanosleep(&ts, NULL);
    }
    return NULL;
}

static SDL_AudioSpec spec(void)
{
    SDL_AudioSpec s;
    memset(&s, 0, sizeof(s));
    s.freq = 48000; s.format = AUDIO_F32SYS; s.channels = 2;
    s.samples = 256;
    return s;
}

int main(void)
{
    /* Honest no-device behaviour before attach. */
    CHECK(SDL_NumJoysticks() == 0, "joysticks before attach");
    CHECK(SDL_InitSubSystem(SDL_INIT_VIDEO) == -1,
          "unsupported subsystem claimed");
    CHECK(SDL_InitSubSystem(SDL_INIT_GAMECONTROLLER) == 0, "init gc");
    CHECK((SDL_WasInit(0) & SDL_INIT_JOYSTICK) != 0, "gc implies joy");
    CHECK(SDL_SetHint(NULL, "1") == SDL_FALSE, "NULL hint accepted");
    SDL_AudioSpec want = spec(), got;
    CHECK(SDL_OpenAudioDevice(NULL, 0, &want, &got, 0) == 0,
          "audio opened before attach");

    /* Attach: pad 0 connected, audio ready. */
    ps3native_host_bridge.pads[0].connected = 1;
    ps3native_host_bridge.pads[0].buttons = 1u << SDL_CONTROLLER_BUTTON_A;
    ps3native_host_bridge.pads[0].axes[SDL_CONTROLLER_AXIS_LEFTX] = 1234;
    memcpy(ps3native_host_bridge.pads[0].name, "Pad", 4);
    __atomic_store_n(&ps3native_host_bridge.attached, 1u,
                     __ATOMIC_RELEASE);
    __atomic_store_n(&ps3native_host_bridge.audio_ready, 1u,
                     __ATOMIC_RELEASE);
    CHECK(SDL_NumJoysticks() == 1, "joysticks after attach");
    SDL_JoystickGUID bad = SDL_JoystickGetDeviceGUID(3);
    int zero = 1;
    for (int i = 0; i < 16; i++) zero &= bad.data[i] == 0;
    CHECK(zero, "invalid index GUID not zero");

    /* Events: added once, peek does not consume, bad ranges fail. */
    SDL_Event ev[4];
    memset(ev, 0xAA, sizeof(ev));
    CHECK(SDL_PeepEvents(ev, 4, SDL_PEEKEVENT, 0, 0xFFFF) == 1 &&
          ev[0].type == SDL_CONTROLLERDEVICEADDED &&
          ((int32_t *)&ev[0])[2] == 1, "peek added event");
    CHECK(SDL_PeepEvents(ev, 4, SDL_GETEVENT, 0, 0xFFFF) == 1,
          "get added event");
    CHECK(SDL_PeepEvents(ev, 4, SDL_GETEVENT, 0, 0xFFFF) == 0,
          "added event repeated");
    CHECK(SDL_PeepEvents(ev, 4, SDL_GETEVENT, 10, 5) == -1,
          "inverted event range accepted");
    CHECK(SDL_PeepEvents(ev, 4, SDL_ADDEVENT, 0, 0xFFFF) == -1,
          "ADDEVENT silently dropped");

    /* Controller refcount + foreign handle. */
    SDL_GameController *pad = SDL_GameControllerOpen(0);
    SDL_GameController *pad2 = SDL_GameControllerOpen(0);
    CHECK(pad != NULL && pad == pad2, "open pad");
    CHECK(SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_A) == 1,
          "button A");
    CHECK(SDL_GameControllerGetAxis(pad, SDL_CONTROLLER_AXIS_LEFTX) == 1234,
          "axis");
    SDL_GameControllerClose(pad);
    CHECK(SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_A) == 1,
          "close dropped a still-open handle");
    SDL_GameControllerClose(pad);
    CHECK(SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_A) == 0,
          "closed pad still reports buttons");
    int foreign = 0;
    CHECK(SDL_GameControllerGetAttached(
              (SDL_GameController *)&foreign) == SDL_FALSE,
          "foreign handle accepted");

    /* Audio: open waits for flush, queued audio survives it. */
    shell_run = 1;
    pthread_t shell;
    pthread_create(&shell, NULL, shell_thread, NULL);
    float block[512];
    for (int i = 0; i < 512; i++) block[i] = 0.25f;
    SDL_AudioDeviceID dev = SDL_OpenAudioDevice(NULL, 0, &want, &got, 0);
    CHECK(dev != 0, "audio open after attach");
    CHECK(got.size == 256u * 8u, "obtained size %u", got.size);
    CHECK(SDL_OpenAudioDevice(NULL, 0, &want, &got, 0) == 0,
          "second open accepted");
    SDL_PauseAudioDevice(dev, 0);
    CHECK(SDL_QueueAudio(dev, block, sizeof(block)) == 0, "queue");
    CHECK(SDL_GetQueuedAudioSize(dev) == sizeof(block),
          "queued size %u", SDL_GetQueuedAudioSize(dev));
    SDL_ClearQueuedAudio(dev);
    CHECK(SDL_GetQueuedAudioSize(dev) == 0, "clear left audio queued");
    CHECK(SDL_QueueAudio(dev, block, sizeof(block)) == 0,
          "queue after clear");
    CHECK(SDL_GetQueuedAudioSize(dev) == sizeof(block),
          "post-clear audio was flushed away");
    /* Partial frame is an error and counted as dropped. */
    unsigned dropped_before = ps3native_host_bridge.audio_dropped_frames;
    CHECK(SDL_QueueAudio(dev, block, 12) == -1, "partial frame ok'd");
    CHECK(ps3native_host_bridge.audio_dropped_frames > dropped_before,
          "partial frame not counted dropped");
    SDL_CloseAudioDevice(dev);
    CHECK(SDL_QueueAudio(dev, block, sizeof(block)) == -1,
          "queue after close");
    /* Reopen: previous queue must not leak into the new session. */
    dev = SDL_OpenAudioDevice(NULL, 0, &want, &got, 0);
    CHECK(dev != 0, "reopen");
    CHECK(SDL_GetQueuedAudioSize(dev) == 0, "stale audio after reopen");
    SDL_CloseAudioDevice(dev);
    shell_run = 0;
    pthread_join(shell, NULL);

    if (failures) {
        fprintf(stderr, "sdl_shim harness: %d failures\n", failures);
        return 1;
    }
    printf("sdl_shim harness: all checks passed\n");
    return 0;
}
