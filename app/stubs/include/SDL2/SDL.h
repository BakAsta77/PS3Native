/*
 * PS3Native SDL2 shim header -- NOT SDL2, and not a general SDL2 API.
 *
 * Why this exists: upstream ps3recomp's cellPad and cellAudio select
 * their SDL2 backends unconditionally off Windows, so linking the
 * runtime into the iOS guest.dylib needs SDL2 symbols.  There is no
 * SDL2 in the guest build (no Apple SDK, no bundled SDL), so
 * app/stubs/sdl_shim.c provides exactly the slice of the SDL2 API
 * those two files use, backed by the shell host bridge
 * (ps3native_host_bridge.h): GameController + touch HUD input and
 * an AVAudioEngine-drained audio ring, presented as one virtual
 * controller and one queue-mode audio device.  Until the shell
 * attaches, behaviour is the honest no-device fallback:
 *
 *   - no game controllers (SDL_NumJoysticks() == 0, opens fail),
 *   - no audio device (SDL_OpenAudioDevice() fails; cellAudio logs
 *     it and continues silently, pacing its mixer on the clock),
 *   - no events, no keyboard focus, no keys pressed.
 * Do not grow this into a fake SDL2: add a declaration here only when
 * an included runtime file actually references it, and keep the
 * behaviour truthful about the missing device.
 *
 * Types, enum values and struct layouts match real SDL2 for the
 * declared slice, so the runtime code compiles and behaves as it
 * would against SDL2 with nothing plugged in.  Self-contained on
 * purpose: the guest build has no Apple SDK, and clang's stdint.h
 * chains to a system header that is not there for the iOS target,
 * so the fixed-width types below are spelled with builtin types
 * (sizes static-asserted) and only stddef.h -- a clang builtin
 * header -- is included.
 */
#ifndef PS3NATIVE_SDL2_SHIM_H
#define PS3NATIVE_SDL2_SHIM_H

#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef unsigned char      Uint8;
typedef signed char        Sint8;
typedef unsigned short     Uint16;
typedef short              Sint16;
typedef unsigned int       Uint32;
typedef int                Sint32;
typedef unsigned long long Uint64;
typedef long long          Sint64;

#ifdef __cplusplus
static_assert(sizeof(Uint8) == 1 && sizeof(Uint16) == 2 &&
              sizeof(Uint32) == 4 && sizeof(Uint64) == 8,
              "SDL shim fixed-width types have unexpected sizes");
#else
_Static_assert(sizeof(Uint8) == 1 && sizeof(Uint16) == 2 &&
               sizeof(Uint32) == 4 && sizeof(Uint64) == 8,
               "SDL shim fixed-width types have unexpected sizes");
#endif

typedef enum SDL_bool { SDL_FALSE = 0, SDL_TRUE = 1 } SDL_bool;

/* --- subsystem init (cellPad: gamecontroller, cellAudio: audio) --- */
#define SDL_INIT_TIMER          0x00000001u
#define SDL_INIT_AUDIO          0x00000010u
#define SDL_INIT_VIDEO          0x00000020u
#define SDL_INIT_JOYSTICK       0x00000200u
#define SDL_INIT_HAPTIC         0x00001000u
#define SDL_INIT_GAMECONTROLLER 0x00002000u
#define SDL_INIT_EVENTS         0x00004000u
#define SDL_INIT_SENSOR         0x00008000u

int    SDL_InitSubSystem(Uint32 flags);
Uint32 SDL_WasInit(Uint32 flags);
const char *SDL_GetError(void);
SDL_bool SDL_SetHint(const char *name, const char *value);
void   SDL_Delay(Uint32 ms);

#define SDL_HINT_GAMECONTROLLER_USE_BUTTON_LABELS \
    "SDL_GAMECONTROLLER_USE_BUTTON_LABELS"
#define SDL_HINT_JOYSTICK_ALLOW_BACKGROUND_EVENTS \
    "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS"

/* --- events (cellPad drains joystick/controller device events) --- */
#define SDL_JOYAXISMOTION          0x600u
#define SDL_JOYDEVICEADDED         0x605u
#define SDL_JOYDEVICEREMOVED       0x606u
#define SDL_CONTROLLERAXISMOTION   0x650u
#define SDL_CONTROLLERBUTTONDOWN   0x651u
#define SDL_CONTROLLERBUTTONUP     0x652u
#define SDL_CONTROLLERDEVICEADDED  0x653u
#define SDL_CONTROLLERDEVICEREMOVED 0x654u

typedef enum SDL_eventaction {
    SDL_ADDEVENT = 0,
    SDL_PEEKEVENT = 1,
    SDL_GETEVENT = 2
} SDL_eventaction;

/* Real SDL_Event is a 56-byte union; cellPad reads only .type. */
typedef union SDL_Event {
    Uint32 type;
    Uint8  padding[56];
} SDL_Event;

int SDL_PeepEvents(SDL_Event *events, int numevents,
                   SDL_eventaction action, Uint32 minType, Uint32 maxType);

/* --- keyboard (cellPad fallback pad; shim: never focused/pressed) - */
typedef struct SDL_Window SDL_Window;
SDL_Window *SDL_GetKeyboardFocus(void);

typedef enum SDL_Scancode {
    SDL_SCANCODE_UNKNOWN = 0,
    SDL_SCANCODE_A = 4,
    SDL_SCANCODE_B = 5,
    SDL_SCANCODE_C = 6,
    SDL_SCANCODE_D = 7,
    SDL_SCANCODE_E = 8,
    SDL_SCANCODE_F = 9,
    SDL_SCANCODE_G = 10,
    SDL_SCANCODE_H = 11,
    SDL_SCANCODE_I = 12,
    SDL_SCANCODE_J = 13,
    SDL_SCANCODE_K = 14,
    SDL_SCANCODE_L = 15,
    SDL_SCANCODE_M = 16,
    SDL_SCANCODE_N = 17,
    SDL_SCANCODE_O = 18,
    SDL_SCANCODE_P = 19,
    SDL_SCANCODE_Q = 20,
    SDL_SCANCODE_R = 21,
    SDL_SCANCODE_S = 22,
    SDL_SCANCODE_T = 23,
    SDL_SCANCODE_U = 24,
    SDL_SCANCODE_V = 25,
    SDL_SCANCODE_W = 26,
    SDL_SCANCODE_X = 27,
    SDL_SCANCODE_Y = 28,
    SDL_SCANCODE_Z = 29,
    SDL_SCANCODE_1 = 30,
    SDL_SCANCODE_2 = 31,
    SDL_SCANCODE_RETURN = 40,
    SDL_SCANCODE_TAB = 43,
    SDL_SCANCODE_RIGHT = 79,
    SDL_SCANCODE_LEFT = 80,
    SDL_SCANCODE_DOWN = 81,
    SDL_SCANCODE_UP = 82,
    SDL_NUM_SCANCODES = 512
} SDL_Scancode;

const Uint8 *SDL_GetKeyboardState(int *numkeys);

/* --- game controllers (cellPad; bridge slots) ------------------- */
typedef struct SDL_GameController SDL_GameController;
typedef Sint32 SDL_JoystickID;

typedef struct SDL_JoystickGUID {
    Uint8 data[16];
} SDL_JoystickGUID;

typedef enum SDL_GameControllerButton {
    SDL_CONTROLLER_BUTTON_INVALID = -1,
    SDL_CONTROLLER_BUTTON_A = 0,
    SDL_CONTROLLER_BUTTON_B = 1,
    SDL_CONTROLLER_BUTTON_X = 2,
    SDL_CONTROLLER_BUTTON_Y = 3,
    SDL_CONTROLLER_BUTTON_BACK = 4,
    SDL_CONTROLLER_BUTTON_GUIDE = 5,
    SDL_CONTROLLER_BUTTON_START = 6,
    SDL_CONTROLLER_BUTTON_LEFTSTICK = 7,
    SDL_CONTROLLER_BUTTON_RIGHTSTICK = 8,
    SDL_CONTROLLER_BUTTON_LEFTSHOULDER = 9,
    SDL_CONTROLLER_BUTTON_RIGHTSHOULDER = 10,
    SDL_CONTROLLER_BUTTON_DPAD_UP = 11,
    SDL_CONTROLLER_BUTTON_DPAD_DOWN = 12,
    SDL_CONTROLLER_BUTTON_DPAD_LEFT = 13,
    SDL_CONTROLLER_BUTTON_DPAD_RIGHT = 14,
    SDL_CONTROLLER_BUTTON_MAX = 15
} SDL_GameControllerButton;

typedef enum SDL_GameControllerAxis {
    SDL_CONTROLLER_AXIS_INVALID = -1,
    SDL_CONTROLLER_AXIS_LEFTX = 0,
    SDL_CONTROLLER_AXIS_LEFTY = 1,
    SDL_CONTROLLER_AXIS_RIGHTX = 2,
    SDL_CONTROLLER_AXIS_RIGHTY = 3,
    SDL_CONTROLLER_AXIS_TRIGGERLEFT = 4,
    SDL_CONTROLLER_AXIS_TRIGGERRIGHT = 5,
    SDL_CONTROLLER_AXIS_MAX = 6
} SDL_GameControllerAxis;

int    SDL_NumJoysticks(void);
SDL_bool SDL_IsGameController(int joystick_index);
SDL_JoystickID SDL_JoystickGetDeviceInstanceID(int device_index);
SDL_JoystickGUID SDL_JoystickGetDeviceGUID(int device_index);

SDL_GameController *SDL_GameControllerOpen(int joystick_index);
void   SDL_GameControllerClose(SDL_GameController *gamecontroller);
const char *SDL_GameControllerName(SDL_GameController *gamecontroller);
SDL_bool SDL_GameControllerGetAttached(SDL_GameController *gamecontroller);
SDL_bool SDL_GameControllerHasRumble(SDL_GameController *gamecontroller);
int    SDL_GameControllerRumble(SDL_GameController *gamecontroller,
                                Uint16 low_frequency_rumble,
                                Uint16 high_frequency_rumble,
                                Uint32 duration_ms);
void   SDL_GameControllerUpdate(void);
Uint8  SDL_GameControllerGetButton(SDL_GameController *gamecontroller,
                                   SDL_GameControllerButton button);
Sint16 SDL_GameControllerGetAxis(SDL_GameController *gamecontroller,
                                 SDL_GameControllerAxis axis);

/* --- audio (cellAudio; bridge ring, queue mode) ------------------ */
typedef Uint32 SDL_AudioDeviceID;
typedef Uint16 SDL_AudioFormat;

#define AUDIO_F32LSB 0x8120u
#define AUDIO_F32MSB 0x9120u
/* arm64 iOS is little-endian. */
#define AUDIO_F32SYS AUDIO_F32LSB
#define AUDIO_F32    AUDIO_F32LSB

typedef void (*SDL_AudioCallback)(void *userdata, Uint8 *stream, int len);

typedef struct SDL_AudioSpec {
    int freq;
    SDL_AudioFormat format;
    Uint8 channels;
    Uint8 silence;
    Uint16 samples;
    Uint16 padding;
    Uint32 size;
    SDL_AudioCallback callback;
    void *userdata;
} SDL_AudioSpec;

SDL_AudioDeviceID SDL_OpenAudioDevice(const char *device, int iscapture,
                                      const SDL_AudioSpec *desired,
                                      SDL_AudioSpec *obtained,
                                      int allowed_changes);
void   SDL_PauseAudioDevice(SDL_AudioDeviceID dev, int pause_on);
void   SDL_CloseAudioDevice(SDL_AudioDeviceID dev);
int    SDL_QueueAudio(SDL_AudioDeviceID dev, const void *data, Uint32 len);
Uint32 SDL_GetQueuedAudioSize(SDL_AudioDeviceID dev);
void   SDL_ClearQueuedAudio(SDL_AudioDeviceID dev);

#ifdef __cplusplus
}
#endif

#endif /* PS3NATIVE_SDL2_SHIM_H */
