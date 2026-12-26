/*
 * PS3Native SDL2 shim -- shell-bridged backend.  See
 * app/stubs/include/SDL2/SDL.h for why this exists and
 * app/stubs/include/ps3native_host_bridge.h for the shell contract.
 *
 * Stage 3: the iOS shell dlsyms `ps3native_host_bridge` after dlopen
 * and feeds it GameController + touch-HUD input (merged into pad
 * slot 0) while draining the audio ring with AVAudioEngine.  This
 * file presents that as the slice of SDL2 cellPad/cellAudio use:
 *
 *   - one virtual game controller per connected bridge slot
 *     (shell fills slot 0; slots 1-3 reserved), with stable instance
 *     ids and GUIDs so cellPad's hot-plug scan opens it once and
 *     keeps its port across reconnects,
 *   - device added/removed events synthesised on connected
 *     transitions (cellPad also rescans every second while a port
 *     is free, so events are a latency optimisation, not load-bearing),
 *   - SDL_QueueAudio copies cellAudio's 48 kHz stereo float32 blocks
 *     into the ring; SDL_GetQueuedAudioSize reports unplayed bytes,
 *     which is what paces cellAudio's mixer (~4 blocks ahead).
 *
 * Honesty rules kept from the no-device placeholder: until the shell
 * attaches (attached=1), and for audio until its engine is actually
 * running (audio_ready=1), behaviour is exactly the old placeholder:
 * SDL_NumJoysticks()==0, opens fail, SDL_OpenAudioDevice fails so
 * cellAudio continues silently pacing on the clock.  Nothing here
 * fabricates input or claims samples were played: ring-full drops
 * are counted in the bridge and reported as an error return.
 */
#include <stdint.h>
#include <SDL2/SDL.h>
#include <ps3native_host_bridge.h>

/* No SDK headers in the guest build (see SDL.h); declare the one
 * libSystem call SDL_Delay needs.  struct timespec on arm64 iOS is
 * { long tv_sec; long tv_nsec; }. */
struct ps3native_timespec {
    long tv_sec;
    long tv_nsec;
};
extern int nanosleep(const struct ps3native_timespec *req,
                     struct ps3native_timespec *rem);

/* The exported bridge.  Header fields pre-initialised so the shell
 * can validate before writing anything; the rest zero = detached. */
Ps3NativeHostBridge ps3native_host_bridge = {
    .magic = PS3NATIVE_BRIDGE_MAGIC,
    .version = PS3NATIVE_BRIDGE_VERSION,
    .struct_size = (unsigned int)sizeof(Ps3NativeHostBridge),
    .ring_capacity_frames = PS3NATIVE_BRIDGE_RING_FRAMES,
    .pad_offset = (unsigned int)offsetof(Ps3NativeHostBridge, pads),
    .ring_offset = (unsigned int)offsetof(Ps3NativeHostBridge, ring),
};

/* Last-error string for SDL_GetError(), per guest thread: a shared
 * buffer tore under concurrent failures (and SDL semantics are
 * thread-local).  The returned pointer is valid until the next
 * SDL call on the same thread. */
static _Thread_local char s_error[128] =
    "PS3Native SDL shim: no error recorded";

static void set_error(const char *message)
{
    size_t i = 0;
    while (message[i] != '\0' && i + 1 < sizeof(s_error)) {
        s_error[i] = message[i];
        i++;
    }
    s_error[i] = '\0';
}

const char *SDL_GetError(void)
{
    return s_error;
}

static int bridge_attached(void)
{
    return __atomic_load_n(&ps3native_host_bridge.attached,
                           __ATOMIC_ACQUIRE) != 0;
}

static int pad_connected(int slot)
{
    if (slot < 0 || slot >= (int)PS3NATIVE_BRIDGE_PADS)
        return 0;
    return bridge_attached() &&
           __atomic_load_n(&ps3native_host_bridge.pads[slot].connected,
                           __ATOMIC_ACQUIRE) != 0;
}

/* --- subsystem init ------------------------------------------------ */

static Uint32 s_initialized = 0; /* atomic access only */
#define SDL_INIT_SUPPORTED (SDL_INIT_AUDIO | SDL_INIT_JOYSTICK | \
                            SDL_INIT_GAMECONTROLLER | SDL_INIT_EVENTS)

int SDL_InitSubSystem(Uint32 flags)
{
    /* Refuse subsystems this shim does not provide instead of
     * claiming e.g. video/timer initialised. */
    if (flags & ~SDL_INIT_SUPPORTED) {
        set_error("PS3Native SDL shim: unsupported SDL subsystem");
        return -1;
    }
    /* Real SDL implies the joystick subsystem when the game
     * controller subsystem is requested. */
    if (flags & SDL_INIT_GAMECONTROLLER)
        flags |= SDL_INIT_JOYSTICK;
    __atomic_fetch_or(&s_initialized, flags, __ATOMIC_ACQ_REL);
    return 0;
}

Uint32 SDL_WasInit(Uint32 flags)
{
    Uint32 init = __atomic_load_n(&s_initialized, __ATOMIC_ACQUIRE);
    if (flags == 0)
        return init;
    return init & flags;
}

SDL_bool SDL_SetHint(const char *name, const char *value)
{
    /* Accepted and ignored: button labels are positional by bridge
     * contract (see ps3native_host_bridge.h), which is what
     * SDL_HINT_GAMECONTROLLER_USE_BUTTON_LABELS=0 asks for, and
     * background events are moot -- the shell owns input. */
    if (name == NULL || value == NULL)
        return SDL_FALSE;
    return SDL_TRUE;
}

void SDL_Delay(Uint32 ms)
{
    struct ps3native_timespec req;
    req.tv_sec = (long)(ms / 1000u);
    req.tv_nsec = (long)(ms % 1000u) * 1000000L;
    /* Retry with the remainder if a signal interrupts the sleep;
     * req is always a valid timespec, so nanosleep cannot fail
     * with EINVAL here. */
    struct ps3native_timespec rem = {0, 0};
    /* Only EINTR (4 on Darwin) leaves a valid remainder; any other
     * failure must not loop on an uninitialised rem. */
    while (nanosleep(&req, &rem) != 0) {
        extern int *__error(void);
        if (*__error() != 4)
            break;
        req = rem;
    }
}

/* --- events / keyboard --------------------------------------------- */

/* Synthesised device add/remove: cellPad drains these to trigger a
 * hot-plug scan immediately instead of waiting for its 1 s rescan.
 * Only slot 0 is ever filled by the shell today, but track all. */
static Uint32 s_event_reported_connected = 0; /* bitmask, atomic */
static volatile int s_event_lock = 0;
static void event_lock(void)
{
    while (__atomic_test_and_set(&s_event_lock, __ATOMIC_ACQUIRE)) {
    }
}
static void event_unlock(void)
{
    __atomic_clear(&s_event_lock, __ATOMIC_RELEASE);
}

int SDL_PeepEvents(SDL_Event *events, int numevents,
                   SDL_eventaction action, Uint32 minType, Uint32 maxType)
{
    if (numevents < 0 || minType > maxType) {
        set_error("PS3Native SDL shim: SDL_PeepEvents bad range");
        return -1;
    }
    if (action == SDL_ADDEVENT) {
        /* Silently dropping posted events hid caller bugs; this
         * shim has no event queue to add to. */
        set_error("PS3Native SDL shim: SDL_ADDEVENT unsupported");
        return -1;
    }
    if (events == NULL || numevents == 0)
        return 0;
    event_lock();
    Uint32 reported = __atomic_load_n(&s_event_reported_connected,
                                      __ATOMIC_RELAXED);
    int written = 0;
    for (int slot = 0; slot < (int)PS3NATIVE_BRIDGE_PADS &&
                        written < numevents; slot++) {
        int now = pad_connected(slot);
        int was = (reported >> slot) & 1u;
        if (now == was)
            continue;
        Uint32 type = now ? SDL_CONTROLLERDEVICEADDED
                          : SDL_CONTROLLERDEVICEREMOVED;
        if (type < minType || type > maxType)
            continue; /* leave pending for a matching drain */
        /* Zero the whole 56-byte event, then set type + the
         * controller-device `which` (instance id at +8 in real
         * SDL_ControllerDeviceEvent) so readers never see stack
         * garbage in the union tail. */
        for (size_t i = 0; i < sizeof(events[written]); i++)
            ((unsigned char *)&events[written])[i] = 0;
        events[written].type = type;
        ((Sint32 *)&events[written])[2] = slot + 1;
        written++;
        if (action == SDL_GETEVENT) {
            if (now)
                reported |= (1u << slot);
            else
                reported &= ~(1u << slot);
        }
    }
    if (action == SDL_GETEVENT)
        __atomic_store_n(&s_event_reported_connected, reported,
                         __ATOMIC_RELEASE);
    event_unlock();
    return written;
}

SDL_Window *SDL_GetKeyboardFocus(void)
{
    /* No SDL window in the guest; shell owns the UI.  Returning NULL
     * keeps cellPad's keyboard fallback released -- it only runs
     * when port 0 has no controller, and the bridge pad is port 0. */
    return NULL;
}

const Uint8 *SDL_GetKeyboardState(int *numkeys)
{
    static const Uint8 no_keys[SDL_NUM_SCANCODES] = {0};
    if (numkeys != NULL)
        *numkeys = SDL_NUM_SCANCODES;
    return no_keys;
}

/* --- game controllers: bridge slots -------------------------------- */

/* Opaque handle per slot; cellPad stores the pointer and passes it
 * back.  Static storage: open/close just flip s_open, so a stale
 * handle after close still resolves to its slot and reads
 * disconnected instead of dangling. */
struct SDL_GameController {
    int slot;
};
static struct SDL_GameController s_controllers[PS3NATIVE_BRIDGE_PADS] = {
    {0}, {1}, {2}, {3}
};
static int s_open[PS3NATIVE_BRIDGE_PADS]; /* refcount, atomic access */

/* A handle is only ever one of our static slots; anything else
 * (stale/foreign pointer) must not index s_open/pads. */
static int valid_controller(SDL_GameController *gamecontroller)
{
    /* Compare as integers: relational comparison of a foreign
     * pointer against our array is UB, and the slot field of a
     * foreign pointer must never be dereferenced. */
    uintptr_t p = (uintptr_t)gamecontroller;
    uintptr_t base = (uintptr_t)&s_controllers[0];
    if (p < base ||
        p >= base + sizeof(s_controllers) ||
        (p - base) % sizeof(s_controllers[0]) != 0)
        return 0;
    int slot = (int)((p - base) / sizeof(s_controllers[0]));
    return gamecontroller->slot == slot;
}
static int controller_open(int slot)
{
    return __atomic_load_n(&s_open[slot], __ATOMIC_ACQUIRE) > 0;
}

int SDL_NumJoysticks(void)
{
    /* cellPad walks indices 0..n-1; report one past the highest
     * connected slot so a lone slot 1 would still be seen. */
    int n = 0;
    for (int slot = 0; slot < (int)PS3NATIVE_BRIDGE_PADS; slot++)
        if (pad_connected(slot))
            n = slot + 1;
    return n;
}

SDL_bool SDL_IsGameController(int joystick_index)
{
    return pad_connected(joystick_index) ? SDL_TRUE : SDL_FALSE;
}

SDL_JoystickID SDL_JoystickGetDeviceInstanceID(int device_index)
{
    if (!pad_connected(device_index)) {
        set_error("PS3Native SDL shim: no joystick at that index");
        return -1;
    }
    /* Stable per slot: cellPad uses this to avoid reopening a pad
     * it already has, across its periodic rescans. */
    return device_index + 1;
}

SDL_JoystickGUID SDL_JoystickGetDeviceGUID(int device_index)
{
    /* Stable per slot so a reconnecting pad regains its PS3 port
     * (cellPad matches GUIDs).  "PS3Native" + slot in the last byte. */
    SDL_JoystickGUID guid = {{0}};
    if (!pad_connected(device_index))
        return guid; /* zero GUID: no device, not a fake slot 0 */
    guid = (SDL_JoystickGUID){{'P','S','3','N','a','t','i','v',
                               'e','B','r','i','d','g','e',0}};
    guid.data[15] = (Uint8)device_index;
    return guid;
}

SDL_GameController *SDL_GameControllerOpen(int joystick_index)
{
    if (!pad_connected(joystick_index)) {
        set_error("PS3Native SDL shim: no game controller at that index");
        return NULL;
    }
    __atomic_add_fetch(&s_open[joystick_index], 1, __ATOMIC_ACQ_REL);
    return &s_controllers[joystick_index];
}

void SDL_GameControllerClose(SDL_GameController *gamecontroller)
{
    if (valid_controller(gamecontroller)) {
        int prev = __atomic_sub_fetch(&s_open[gamecontroller->slot], 1,
                                      __ATOMIC_ACQ_REL);
        if (prev < 0) /* unmatched close: keep the count sane */
            __atomic_store_n(&s_open[gamecontroller->slot], 0,
                             __ATOMIC_RELEASE);
    }
}

const char *SDL_GameControllerName(SDL_GameController *gamecontroller)
{
    if (!valid_controller(gamecontroller) ||
        !controller_open(gamecontroller->slot) ||
        !pad_connected(gamecontroller->slot))
        return NULL;
    const char *name = ps3native_host_bridge.pads[gamecontroller->slot].name;
    /* Shell writes a NUL within 64 bytes; verify before handing a
     * possibly unterminated buffer to cellPad's string code. */
    for (int i = 0; i < 64; i++)
        if (name[i] == '\0')
            return i ? name : "PS3Native Touch + Controller";
    return "PS3Native Touch + Controller";
}

SDL_bool SDL_GameControllerGetAttached(SDL_GameController *gamecontroller)
{
    if (!valid_controller(gamecontroller))
        return SDL_FALSE;
    return pad_connected(gamecontroller->slot) ? SDL_TRUE : SDL_FALSE;
}

SDL_bool SDL_GameControllerHasRumble(SDL_GameController *gamecontroller)
{
    if (!valid_controller(gamecontroller) ||
        !controller_open(gamecontroller->slot) ||
        !pad_connected(gamecontroller->slot))
        return SDL_FALSE;
    return __atomic_load_n(&ps3native_host_bridge.rumble_supported,
                           __ATOMIC_ACQUIRE) ? SDL_TRUE : SDL_FALSE;
}

int SDL_GameControllerRumble(SDL_GameController *gamecontroller,
                             Uint16 low_frequency_rumble,
                             Uint16 high_frequency_rumble,
                             Uint32 duration_ms)
{
    if (!valid_controller(gamecontroller) ||
        !controller_open(gamecontroller->slot) ||
        !pad_connected(gamecontroller->slot)) {
        set_error("PS3Native SDL shim: no game controller to rumble");
        return -1;
    }
    /* Publish the command, then bump seq last (release) so the
     * shell never reads a half-written command.  If the shell has
     * no haptics it simply never acts on seq; cellPad renews the
     * command while the title holds rumble on. */
    if (duration_ms > 10000u) duration_ms = 10000u;
    __atomic_store_n(&ps3native_host_bridge.rumble_lo,
                     low_frequency_rumble, __ATOMIC_RELAXED);
    __atomic_store_n(&ps3native_host_bridge.rumble_hi,
                     high_frequency_rumble, __ATOMIC_RELAXED);
    __atomic_store_n(&ps3native_host_bridge.rumble_duration_ms,
                     duration_ms, __ATOMIC_RELAXED);
    __atomic_add_fetch(&ps3native_host_bridge.rumble_seq, 1u,
                       __ATOMIC_RELEASE);
    return 0;
}

void SDL_GameControllerUpdate(void)
{
    /* State is pushed by the shell into the bridge; nothing to poll. */
}

Uint8 SDL_GameControllerGetButton(SDL_GameController *gamecontroller,
                                  SDL_GameControllerButton button)
{
    if (!valid_controller(gamecontroller) || button < 0 ||
        button >= SDL_CONTROLLER_BUTTON_MAX ||
        !controller_open(gamecontroller->slot) ||
        !pad_connected(gamecontroller->slot))
        return 0;
    Uint32 buttons = __atomic_load_n(
        &ps3native_host_bridge.pads[gamecontroller->slot].buttons,
        __ATOMIC_ACQUIRE);
    return (buttons >> (unsigned int)button) & 1u ? 1 : 0;
}

Sint16 SDL_GameControllerGetAxis(SDL_GameController *gamecontroller,
                                 SDL_GameControllerAxis axis)
{
    if (!valid_controller(gamecontroller) || axis < 0 ||
        axis >= SDL_CONTROLLER_AXIS_MAX ||
        !controller_open(gamecontroller->slot) ||
        !pad_connected(gamecontroller->slot))
        return 0; /* centred / trigger released */
    return __atomic_load_n(
        &ps3native_host_bridge.pads[gamecontroller->slot].axes[axis],
        __ATOMIC_RELAXED);
}

/* --- audio: ring drained by the shell's AVAudioEngine -------------- */

/* Single device, id 1.  cellAudio opens once (48 kHz, AUDIO_F32SYS,
 * stereo, callback NULL = queue mode) and checks the id before
 * queueing; anything else is refused honestly rather than
 * resampled/converted badly. */
#define PS3NATIVE_AUDIO_DEVICE_ID 1u
static int s_audio_open = 0; /* atomic access only */
static int audio_is_open(void)
{
    return __atomic_load_n(&s_audio_open, __ATOMIC_ACQUIRE) != 0;
}
/* SDL_QueueAudio may be called from more than one guest thread;
 * the write counter is single-producer by bridge contract, so
 * serialise queue/open/close/pause/clear with a spinlock.  The old
 * comment claimed open/close were serialised; they were not, so an
 * open could flip s_audio_open/audio_paused mid-queue. */
static volatile int s_audio_lock = 0;
static void audio_lock(void)
{
    int spins = 0;
    while (__atomic_test_and_set(&s_audio_lock, __ATOMIC_ACQUIRE)) {
        if (++spins > 1000) { /* yield instead of burning a core */
            struct ps3native_timespec ts = {0, 100000};
            nanosleep(&ts, NULL);
            spins = 0;
        }
    }
}
static void audio_unlock(void)
{
    __atomic_clear(&s_audio_lock, __ATOMIC_RELEASE);
}

/* Bump the flush sequence and wait (bounded, audio lock held so no
 * producer can queue into the pre-flush window) for the shell to
 * apply it.  Without the wait, audio queued right after open was
 * discarded when the shell's render block later applied the flush
 * (read = write-at-that-moment).  The shell applies flushes in its
 * render callback without taking this lock, so waiting cannot
 * deadlock; on timeout we proceed and the residual risk is the old
 * behaviour, logged via dropped-frame accounting if it bites. */
static void flush_and_wait_locked(void)
{
    Uint32 write = __atomic_load_n(
        &ps3native_host_bridge.audio_write_frames, __ATOMIC_RELAXED);
    __atomic_add_fetch(&ps3native_host_bridge.audio_flush_seq, 1u,
                       __ATOMIC_RELEASE);
    for (int i = 0; i < 500; i++) { /* up to ~50 ms */
        Uint32 read = __atomic_load_n(
            &ps3native_host_bridge.audio_read_frames, __ATOMIC_ACQUIRE);
        if ((Sint32)(read - write) >= 0)
            return; /* shell caught up: flush applied */
        struct ps3native_timespec ts = {0, 100000};
        nanosleep(&ts, NULL);
    }
}

SDL_AudioDeviceID SDL_OpenAudioDevice(const char *device, int iscapture,
                                      const SDL_AudioSpec *desired,
                                      SDL_AudioSpec *obtained,
                                      int allowed_changes)
{
    (void)device;
    (void)allowed_changes;
    if (iscapture || desired == NULL || desired->callback != NULL) {
        set_error("PS3Native SDL shim: capture/callback audio unsupported");
        return 0;
    }
    if (!bridge_attached() ||
        !__atomic_load_n(&ps3native_host_bridge.audio_ready,
                         __ATOMIC_ACQUIRE)) {
        /* Old placeholder behaviour: cellAudio logs this and paces
         * its mixer silently on the clock. */
        set_error("PS3Native SDL shim: shell audio not ready");
        return 0;
    }
    if (desired->freq != 48000 || desired->format != AUDIO_F32SYS ||
        desired->channels != 2 || desired->samples == 0 ||
        desired->samples > 16384) {
        set_error("PS3Native SDL shim: only 48kHz float32 stereo");
        return 0;
    }
    audio_lock();
    if (audio_is_open()) {
        audio_unlock();
        set_error("PS3Native SDL shim: audio device already open");
        return 0;
    }
    if (obtained != NULL) {
        *obtained = *desired;
        obtained->silence = 0;
        obtained->size = (Uint32)desired->samples * 2u * 4u;
    }
    /* Discard anything queued by a previous open and wait for the
     * shell to apply it BEFORE publishing open, so the first queued
     * block cannot be flushed away.  Start paused, as SDL does:
     * cellAudio immediately unpauses. */
    __atomic_store_n(&ps3native_host_bridge.audio_paused, 1u,
                     __ATOMIC_RELEASE);
    flush_and_wait_locked();
    __atomic_store_n(&s_audio_open, 1, __ATOMIC_RELEASE);
    __atomic_store_n(&ps3native_host_bridge.audio_open, 1u,
                     __ATOMIC_RELEASE);
    audio_unlock();
    return PS3NATIVE_AUDIO_DEVICE_ID;
}

void SDL_PauseAudioDevice(SDL_AudioDeviceID dev, int pause_on)
{
    audio_lock();
    if (dev == PS3NATIVE_AUDIO_DEVICE_ID && audio_is_open())
        __atomic_store_n(&ps3native_host_bridge.audio_paused,
                         pause_on ? 1u : 0u, __ATOMIC_RELEASE);
    audio_unlock();
}

void SDL_CloseAudioDevice(SDL_AudioDeviceID dev)
{
    audio_lock();
    if (dev == PS3NATIVE_AUDIO_DEVICE_ID && audio_is_open()) {
        __atomic_store_n(&s_audio_open, 0, __ATOMIC_RELEASE);
        __atomic_store_n(&ps3native_host_bridge.audio_open, 0u,
                         __ATOMIC_RELEASE);
        flush_and_wait_locked();
    }
    audio_unlock();
}

void SDL_ClearQueuedAudio(SDL_AudioDeviceID dev)
{
    audio_lock();
    if (dev == PS3NATIVE_AUDIO_DEVICE_ID && audio_is_open())
        flush_and_wait_locked();
    audio_unlock();
}

static int queue_audio_locked(SDL_AudioDeviceID dev,
                              const void *data, Uint32 len)
{
    if (dev != PS3NATIVE_AUDIO_DEVICE_ID || !audio_is_open() ||
        data == NULL) {
        set_error("PS3Native SDL shim: audio device not open, "
                  "samples dropped");
        return -1;
    }
    /* Whole stereo float32 frames only; cellAudio always queues
     * block multiples.  A trailing partial frame is dropped+counted
     * via the error return rather than misaligning the ring. */
    Uint32 frames = len / (2u * 4u);
    const float *src = (const float *)data;
    Uint32 write = __atomic_load_n(
        &ps3native_host_bridge.audio_write_frames, __ATOMIC_RELAXED);
    Uint32 read = __atomic_load_n(
        &ps3native_host_bridge.audio_read_frames, __ATOMIC_ACQUIRE);
    Uint32 used = write - read;
    Uint32 capacity = PS3NATIVE_BRIDGE_RING_FRAMES;
    Uint32 room = used >= capacity ? 0 : capacity - used;
    Uint32 copy = frames < room ? frames : room;
    for (Uint32 i = 0; i < copy; i++) {
        Uint32 at = (write + i) & (capacity - 1u); /* capacity is 2^n */
        ps3native_host_bridge.ring[at * 2u]     = src[i * 2u];
        ps3native_host_bridge.ring[at * 2u + 1u] = src[i * 2u + 1u];
    }
    /* Publish after the samples are in place. */
    __atomic_store_n(&ps3native_host_bridge.audio_write_frames,
                     write + copy, __ATOMIC_RELEASE);
    if (copy < frames || (len % (2u * 4u)) != 0) {
        /* SDL's queue is unbounded; ours is not.  cellAudio's room
         * check keeps <=4 blocks queued, so this means the shell
         * stalled -- count it, say so, never claim playback. */
        __atomic_add_fetch(&ps3native_host_bridge.audio_dropped_frames,
                           (frames - copy) +
                               ((len % (2u * 4u)) != 0 ? 1u : 0u),
                           __ATOMIC_RELAXED);
        set_error("PS3Native SDL shim: audio ring full, samples dropped");
        return -1;
    }
    return 0;
}

int SDL_QueueAudio(SDL_AudioDeviceID dev, const void *data, Uint32 len)
{
    audio_lock();
    int rc = queue_audio_locked(dev, data, len);
    audio_unlock();
    return rc;
}

Uint32 SDL_GetQueuedAudioSize(SDL_AudioDeviceID dev)
{
    audio_lock();
    if (dev != PS3NATIVE_AUDIO_DEVICE_ID || !audio_is_open()) {
        audio_unlock();
        return 0;
    }
    Uint32 write = __atomic_load_n(
        &ps3native_host_bridge.audio_write_frames, __ATOMIC_ACQUIRE);
    Uint32 read = __atomic_load_n(
        &ps3native_host_bridge.audio_read_frames, __ATOMIC_ACQUIRE);
    Uint32 queued = write - read;
    if (queued > PS3NATIVE_BRIDGE_RING_FRAMES)
        queued = PS3NATIVE_BRIDGE_RING_FRAMES;
    audio_unlock();
    return queued * 2u * 4u; /* bytes: stereo float32 */
}
