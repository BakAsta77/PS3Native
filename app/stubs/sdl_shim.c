/*
 * PS3Native SDL2 shim -- honest no-device backend.  See
 * app/stubs/include/SDL2/SDL.h for why this exists.
 *
 * PLACEHOLDER: upstream cellPad/cellAudio require SDL2 off Windows;
 * until the iOS shell bridges GameController/touch input and
 * CoreAudio output into the guest, this file answers as SDL2 would
 * on a machine with no controller and no audio device:
 *
 *   - subsystem init succeeds (the subsystems exist; devices don't),
 *   - SDL_NumJoysticks() == 0 and controller opens fail,
 *   - SDL_OpenAudioDevice() fails, so cellAudio logs the failure and
 *     continues silently -- its mixer thread still runs and paces
 *     guest audio blocks on the monotonic clock, so titles that wait
 *     on audio events keep making progress without sound,
 *   - no events are ever queued, no keyboard focus, no keys down.
 *
 * Nothing here fabricates input or pretends audio was played:
 * queued audio is dropped with an error return, rumble fails, and
 * SDL_GetError() says plainly that the shim has no device.
 */
#include <SDL2/SDL.h>

/* No SDK headers in the guest build (see SDL.h); declare the one
 * libSystem call SDL_Delay needs.  struct timespec on arm64 iOS is
 * { long tv_sec; long tv_nsec; }. */
struct ps3native_timespec {
    long tv_sec;
    long tv_nsec;
};
extern int nanosleep(const struct ps3native_timespec *req,
                     struct ps3native_timespec *rem);

/* Last-error string for SDL_GetError().  Written from whichever
 * guest thread hit the failure; a torn/overwritten message under a
 * race is acceptable for a diagnostic string. */
static char s_error[128] =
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

/* --- subsystem init ------------------------------------------------ */

static Uint32 s_initialized = 0;

int SDL_InitSubSystem(Uint32 flags)
{
    /* Real SDL implies the joystick subsystem when the game
     * controller subsystem is requested. */
    if (flags & SDL_INIT_GAMECONTROLLER)
        flags |= SDL_INIT_JOYSTICK;
    s_initialized |= flags;
    return 0;
}

Uint32 SDL_WasInit(Uint32 flags)
{
    if (flags == 0)
        return s_initialized;
    return s_initialized & flags;
}

SDL_bool SDL_SetHint(const char *name, const char *value)
{
    /* Accepted and ignored: with no devices there is nothing for a
     * hint (button labels, background events, ...) to apply to.
     * Revisit when the shell bridge lands. */
    (void)name;
    (void)value;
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
    struct ps3native_timespec rem;
    while (nanosleep(&req, &rem) != 0)
        req = rem;
}

/* --- events / keyboard --------------------------------------------- */

int SDL_PeepEvents(SDL_Event *events, int numevents,
                   SDL_eventaction action, Uint32 minType, Uint32 maxType)
{
    (void)events;
    (void)action;
    (void)minType;
    (void)maxType;
    if (numevents < 0) {
        set_error("PS3Native SDL shim: SDL_PeepEvents numevents < 0");
        return -1;
    }
    return 0; /* no events, ever: no devices, no window */
}

SDL_Window *SDL_GetKeyboardFocus(void)
{
    return NULL; /* no SDL window in the guest; shell owns the UI */
}

const Uint8 *SDL_GetKeyboardState(int *numkeys)
{
    static const Uint8 no_keys[SDL_NUM_SCANCODES] = {0};
    if (numkeys != NULL)
        *numkeys = SDL_NUM_SCANCODES;
    return no_keys;
}

/* --- game controllers: none attached ------------------------------- */

int SDL_NumJoysticks(void)
{
    return 0;
}

SDL_bool SDL_IsGameController(int joystick_index)
{
    (void)joystick_index;
    return SDL_FALSE;
}

SDL_JoystickID SDL_JoystickGetDeviceInstanceID(int device_index)
{
    (void)device_index;
    set_error("PS3Native SDL shim: no joystick device "
              "(placeholder until shell GameController bridge)");
    return -1;
}

SDL_JoystickGUID SDL_JoystickGetDeviceGUID(int device_index)
{
    SDL_JoystickGUID guid = {{0}};
    (void)device_index;
    return guid;
}

SDL_GameController *SDL_GameControllerOpen(int joystick_index)
{
    (void)joystick_index;
    set_error("PS3Native SDL shim: no game controller "
              "(placeholder until shell GameController bridge)");
    return NULL;
}

void SDL_GameControllerClose(SDL_GameController *gamecontroller)
{
    (void)gamecontroller; /* never opened successfully; nothing to do */
}

const char *SDL_GameControllerName(SDL_GameController *gamecontroller)
{
    (void)gamecontroller;
    return NULL;
}

SDL_bool SDL_GameControllerGetAttached(SDL_GameController *gamecontroller)
{
    (void)gamecontroller;
    return SDL_FALSE;
}

SDL_bool SDL_GameControllerHasRumble(SDL_GameController *gamecontroller)
{
    (void)gamecontroller;
    return SDL_FALSE;
}

int SDL_GameControllerRumble(SDL_GameController *gamecontroller,
                             Uint16 low_frequency_rumble,
                             Uint16 high_frequency_rumble,
                             Uint32 duration_ms)
{
    (void)gamecontroller;
    (void)low_frequency_rumble;
    (void)high_frequency_rumble;
    (void)duration_ms;
    set_error("PS3Native SDL shim: no game controller to rumble");
    return -1;
}

void SDL_GameControllerUpdate(void)
{
    /* No devices to poll. */
}

Uint8 SDL_GameControllerGetButton(SDL_GameController *gamecontroller,
                                  SDL_GameControllerButton button)
{
    (void)gamecontroller;
    (void)button;
    return 0;
}

Sint16 SDL_GameControllerGetAxis(SDL_GameController *gamecontroller,
                                 SDL_GameControllerAxis axis)
{
    (void)gamecontroller;
    (void)axis;
    return 0; /* centred */
}

/* --- audio: no device ---------------------------------------------- */

SDL_AudioDeviceID SDL_OpenAudioDevice(const char *device, int iscapture,
                                      const SDL_AudioSpec *desired,
                                      SDL_AudioSpec *obtained,
                                      int allowed_changes)
{
    (void)device;
    (void)iscapture;
    (void)desired;
    (void)obtained;
    (void)allowed_changes;
    /* cellAudio treats this as "continue silently" and paces its
     * mixer on the clock, so guest audio timing still advances. */
    set_error("PS3Native SDL shim: no audio device "
              "(placeholder until shell CoreAudio bridge)");
    return 0;
}

void SDL_PauseAudioDevice(SDL_AudioDeviceID dev, int pause_on)
{
    (void)dev;
    (void)pause_on;
}

void SDL_CloseAudioDevice(SDL_AudioDeviceID dev)
{
    (void)dev; /* never opened successfully; nothing to do */
}

int SDL_QueueAudio(SDL_AudioDeviceID dev, const void *data, Uint32 len)
{
    (void)dev;
    (void)data;
    (void)len;
    /* Dropped, and said so: returning success would claim the
     * samples were queued for playback that will never happen.
     * (cellAudio never reaches here today -- it checks its device
     * id first, and open always fails.) */
    set_error("PS3Native SDL shim: no audio device, samples dropped");
    return -1;
}

Uint32 SDL_GetQueuedAudioSize(SDL_AudioDeviceID dev)
{
    (void)dev;
    return 0;
}
